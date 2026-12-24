"""Read and write the charge templates of the chargepoints (SPEC.md, section 8).

openWB takes a charge template only as one complete document. Whoever sends one
overwrites everything that was changed in the meantime. So all writes go through
the manager of the chargepoint, which knows

- the template that openWB sent last; entities show only this one,
- the changes that were sent but not confirmed yet. They are part of every
  document that is sent, so a quick second change does not undo the first.

The answer to an older change can arrive after a newer change was sent. It
confirms the older one only and is never sent back.
"""

import asyncio
from collections.abc import Callable, Iterable, Mapping
import copy
from dataclasses import dataclass, field
from datetime import datetime
import json
import logging
import math
from typing import Final

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later

from .commands import ForbiddenCommandError, check_command
from .connection import (
    CannotConnectError,
    Message,
    NotAuthorizedError,
    OpenWBConnection,
    OpenWBConnectionError,
)
from .const import (
    CONFIRM_TIMEOUT,
    TOPIC_ASSIGNED_TEMPLATES,
    TOPIC_TEMPLATES,
    TOPIC_TEMPORARY_TEMPLATES,
)
from .elements import parse_payload
from .errors import Failure

_LOGGER = logging.getLogger(__name__)

# Where a setting is: names of fields, and positions in lists
type TemplatePath = tuple[str | int, ...]
type TemplateValue = bool | int | float | str
type Template = dict[str, object]

# The target charging plan that is controlled (SPEC.md, D2)
PLAN: Final[TemplatePath] = ("chargemode", "scheduled_charging", "plans", 0)

# After a change of the vehicle, openWB usually sends the template of the new one
# at once. If both use the same one, it may send nothing.
SETTLE_TIMEOUT = 10.0

# If a vehicle gets another template, openWB replaces it at the chargepoints in its
# next control loop, usually every 10 seconds.
REPLACE_TIMEOUT = 20.0


class _Missing:
    """The type of MISSING."""


MISSING: Final = _Missing()


def get_in(template: object, path: TemplatePath) -> object:
    """Return the value at a path, MISSING if the path does not exist."""
    value = template
    for key in path:
        match value, key:
            case dict(), str() if key in value:
                value = value[key]
            case list(), int() if key < len(value):
                value = value[key]
            case _:
                return MISSING
    return value


def set_in(template: Template, path: TemplatePath, value: TemplateValue) -> None:
    """Change the value at a path that exists."""
    parent = get_in(template, path[:-1])
    # Lists only occur in the middle of our paths.
    assert isinstance(parent, dict)  # noqa: S101 - checked by the callers
    parent[path[-1]] = value


def is_same(first: object, second: object) -> bool:
    """Return whether two values mean the same, however they were written.

    6 and 6.0 are the same number, but true is not 1.
    """
    if isinstance(first, bool) or isinstance(second, bool):
        return first is second
    if isinstance(first, (int, float)) and isinstance(second, (int, float)):
        return math.isclose(first, second, rel_tol=1e-9, abs_tol=1e-12)
    return first == second


class _Caller:
    """Someone who waits until openWB has confirmed all of their changes."""

    def __init__(self, paths: Iterable[TemplatePath]) -> None:
        self._open = set(paths)
        # Gets None if everything was confirmed
        self.result: asyncio.Future[Failure | None] = (
            asyncio.get_running_loop().create_future()
        )

    def confirm(self, path: TemplatePath) -> None:
        self._open.discard(path)
        if not self._open:
            self._finish(None)

    def fail(self, reason: Failure) -> None:
        self._finish(reason)

    def _finish(self, result: Failure | None) -> None:
        # The caller may have been cancelled.
        if not self.result.done():
            self.result.set_result(result)


@dataclass(eq=False)
class _Change:
    """One changed setting that openWB has not confirmed yet."""

    path: TemplatePath
    value: TemplateValue
    # What it was sent with; all changes sent together expire together.
    publication: object
    # A caller whose change is replaced by a newer one waits for the newer one.
    callers: list[_Caller] = field(default_factory=list)
    # The value of a replaced change whose answer is still on its way. Until it
    # arrives, a matching value is older than this change and confirms nothing.
    replaced: object = MISSING


class ChargeTemplateManager:
    """Knows and changes the active charge template of one chargepoint."""

    def __init__(self, group: ChargeTemplates, chargepoint: int) -> None:
        """Start without a template; it arrives after subscribing."""
        self.template: Template | None = None
        self._group = group
        self._base = f"chargepoint/{chargepoint}"
        self._command = f"set/{self._base}/set/charge_template"
        self._chargepoint = chargepoint
        self._changes: list[_Change] = []
        self._timers: dict[object, CALLBACK_TYPE] = {}
        self._listeners: list[CALLBACK_TYPE] = []
        self._vehicle: int | None = None
        # Counts changes of the vehicle, so whoever waits notices all of them
        self._vehicle_changes = 0
        # Counts vehicles and templates, so a change never ends up in another one
        self._generation = 0
        # When a template with another ID arrived, perhaps before its vehicle
        self._switched = -math.inf
        # The ID of the template that openWB has announced but not sent yet. The
        # one that is still there must not be changed any more.
        self._expected: int | None = None
        # Not set while the template may still be that of the previous vehicle
        self._settled = asyncio.Event()
        self._settled.set()
        self._cancel_settling: CALLBACK_TYPE | None = None
        connection = group.connection
        self._unsubscribe = [
            connection.add_state_listener(self._connection_changed),
            connection.subscribe(f"{self._base}/config", self._config_received),
            connection.subscribe(
                f"{self._base}/set/charge_template", self._template_received
            ),
        ]

    # For the entities

    def get(self, path: TemplatePath) -> object:
        """Return a setting as confirmed by openWB, MISSING if there is none."""
        return get_in(self.template, path)

    @callback
    def async_add_listener(self, listener: CALLBACK_TYPE) -> Callable[[], None]:
        """Report every new template. Returns a function to stop that."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    async def async_set(self, values: Mapping[TemplatePath, TemplateValue]) -> None:
        """Change settings together and wait until openWB has confirmed them.

        Raises a HomeAssistantError if nothing was sent or nothing came back.
        """
        vehicle_changes = self._vehicle_changes
        while not self._settled.is_set():
            await self._settled.wait()
            if vehicle_changes != self._vehicle_changes:
                # The change was meant for a vehicle that is gone again.
                raise self._error(Failure.TEMPLATE_CHANGED)
        if self._expected is not None:
            raise self._error(Failure.TEMPLATE_CHANGED)
        generation = self._generation
        # Documents have to leave in the order in which they were made.
        async with self._group.lock:
            if self.template is None:
                raise self._error(Failure.TEMPLATE_MISSING)
            if generation != self._generation:
                raise self._error(Failure.TEMPLATE_CHANGED)
            if MISSING in map(self.get, values):
                raise self._error(Failure.SETTING_MISSING)
            if self._is_done(values):
                return
            document = copy.deepcopy(self.template)
            for change in self._changes:
                set_in(document, change.path, change.value)
            for path, value in values.items():
                set_in(document, path, value)

            caller = _Caller(values)
            publication = object()
            affected = self._group.sharing(self)
            for manager in affected:
                manager._remember(
                    values, publication, caller if manager is self else None
                )
            try:
                await self._group.connection.publish(
                    self._command, json.dumps(document, allow_nan=False)
                )
            except CannotConnectError:
                self._give_up(affected, publication, Failure.CONNECTION_LOST)
            except NotAuthorizedError:
                # Others can wait for the same settings, but were not refused.
                caller.fail(Failure.NOT_AUTHORIZED)
                self._give_up(affected, publication, Failure.NOT_CONFIRMED)
        if (failure := await caller.result) is not None:
            raise self._error(failure)

    @staticmethod
    def _give_up(
        managers: Iterable[ChargeTemplateManager], publication: object, reason: Failure
    ) -> None:
        """Drop what was sent with one document that did not arrive."""
        for manager in managers:
            manager._drop(reason, lambda change: change.publication is publication)

    def _error(self, failure: Failure) -> HomeAssistantError:
        """Return the error for a failed change."""
        return self._group.failed(failure, self._command)

    def _is_done(self, values: Mapping[TemplatePath, TemplateValue]) -> bool:
        """Return whether openWB already has all values and nothing is on its way."""
        return not any(change.path in values for change in self._changes) and all(
            is_same(self.get(path), value) for path, value in values.items()
        )

    # Changes that are not confirmed yet

    @callback
    def _remember(
        self,
        values: Mapping[TemplatePath, TemplateValue],
        publication: object,
        caller: _Caller | None,
    ) -> None:
        """Keep changes that are sent now until openWB confirms them."""
        for path, value in values.items():
            if self.get(path) is MISSING:
                # Another chargepoint, whose template is not up to date yet
                continue
            change = _Change(path, value, publication, [caller] if caller else [])
            for older in [change for change in self._changes if change.path == path]:
                change.callers += older.callers
                change.replaced = (
                    older.replaced if is_same(older.value, value) else older.value
                )
                self._changes.remove(older)
            self._changes.append(change)

        @callback
        def expire(_now: datetime) -> None:
            self._timers.pop(publication)
            self._expire(publication)

        self._timers[publication] = async_call_later(
            self._group.hass, CONFIRM_TIMEOUT, expire
        )
        self._cancel_unused_timers()

    @callback
    def _expire(self, publication: object) -> None:
        """Give up changes that openWB did not confirm in time."""
        for change in self._changes:
            if change.publication is publication and change.callers:
                _LOGGER.warning(
                    "openWB did not confirm the change of %s at chargepoint %s "
                    "within %g seconds",
                    ".".join(map(str, change.path)),
                    self._chargepoint,
                    CONFIRM_TIMEOUT,
                )
        self._drop(
            Failure.NOT_CONFIRMED, lambda change: change.publication is publication
        )

    @callback
    def _drop(
        self, reason: Failure, condition: Callable[[_Change], bool] = lambda _: True
    ) -> None:
        """Give up changes and tell those who wait for them."""
        dropped = [change for change in self._changes if condition(change)]
        for change in dropped:
            self._changes.remove(change)
            for caller in change.callers:
                caller.fail(reason)
        self._cancel_unused_timers()

    @callback
    def _cancel_unused_timers(self) -> None:
        used = {change.publication for change in self._changes}
        for publication in self._timers.keys() - used:
            self._timers.pop(publication)()

    @callback
    def _confirm(self, template: Template) -> None:
        """Forget the changes that a template from openWB contains."""
        for change in list(self._changes):
            current = get_in(template, change.path)
            if is_same(current, change.replaced):
                change.replaced = MISSING
            if change.replaced is MISSING and is_same(current, change.value):
                self._changes.remove(change)
                for caller in change.callers:
                    caller.confirm(change.path)
        self._drop(
            Failure.SETTING_MISSING,
            lambda change: get_in(template, change.path) is MISSING,
        )

    # What openWB sends

    @callback
    def _template_received(self, message: Message) -> None:
        """Take over the template that openWB uses now."""
        template = self._parse(message.payload)
        previous = self.template
        settled = self._settled.is_set()
        if template is None:
            self._changed_identity()
            settled = True
        elif previous is None:
            settled = True
        elif template["id"] == self._expected:
            self._changed_identity()
            settled = True
        elif template["id"] != previous["id"]:
            if settled:
                self._switched = asyncio.get_running_loop().time()
            self._changed_identity()
            # It can also belong to a vehicle that was there only for a moment.
            settled = settled or self._group.assigned_template(self._vehicle) in (
                None,
                template["id"],
            )
        elif get_in(template, (*PLAN, "id")) != get_in(previous, (*PLAN, "id")):
            # The first plan was deleted; the next one is not meant.
            self._drop(
                Failure.TEMPLATE_CHANGED,
                lambda change: change.path[: len(PLAN)] == PLAN,
            )
        self.template = template
        if template is not None and template["id"] == self._expected:
            self._expected = None
        if settled:
            # After a change of the vehicle, a template with the same ID can also be
            # the late answer to a change for the previous one, so that is no sign.
            self._settle()
        if template is not None:
            self._confirm(template)
        self._notify()

    def _parse(self, payload: str) -> Template | None:
        """Return a template that could also be sent, None if it is not usable."""
        try:
            check_command(self._command, payload)
        except ForbiddenCommandError:
            if payload:
                _LOGGER.warning(
                    "The charge template of chargepoint %s is not usable",
                    self._chargepoint,
                )
            return None
        content = parse_payload(payload)
        assert isinstance(content, dict)  # noqa: S101 - checked above
        return content

    @callback
    def _config_received(self, message: Message) -> None:
        """Notice another vehicle, which brings its own template."""
        content = parse_payload(message.payload)
        vehicle = content.get("ev") if isinstance(content, dict) else None
        if not isinstance(vehicle, int):
            return
        previous, self._vehicle = self._vehicle, vehicle
        if previous in (None, vehicle):
            return
        self._expected = None
        self._vehicle_changes += 1
        came_first = self._came_first(previous, vehicle)
        self._switched = -math.inf
        if came_first:
            return
        self._changed_identity()
        self._unsettle(SETTLE_TIMEOUT)

    @callback
    def async_assigned(self, vehicle: int, template: int) -> None:
        """Expect another template, because openWB gave the vehicle another one."""
        if vehicle != self._vehicle or self.template is None:
            return
        if self.template["id"] == template:
            # It was sent first, or the old one was selected again in time.
            if self._expected is not None:
                self._expected = None
                self._settle()
            return
        self._changed_identity()
        self._expected = template
        self._unsettle(REPLACE_TIMEOUT)

    def _came_first(self, previous: int | None, vehicle: int) -> bool:
        """Return whether openWB sent the template of a new vehicle before it.

        The previous vehicle can also have been given another template just now.
        """
        template = self.get(("id",))
        return (
            asyncio.get_running_loop().time() - self._switched < SETTLE_TIMEOUT
            and self._group.assigned_template(vehicle) == template
            and self._group.assigned_template(previous) != template
        )

    @callback
    def _connection_changed(
        self, connected: bool, _error: OpenWBConnectionError | None
    ) -> None:
        """Forget everything with the connection; openWB sends it again."""
        if not connected:
            self.async_reset()

    @callback
    def async_reset(self) -> None:
        """Forget the template and give up all changes."""
        self._drop(Failure.CONNECTION_LOST)
        self._changed_identity()
        self.template = None
        self._vehicle = None
        self._expected = None
        self._settle()
        self._notify()

    @callback
    def _changed_identity(self) -> None:
        """Give up changes that were meant for another vehicle or template."""
        self._generation += 1
        self._drop(Failure.TEMPLATE_CHANGED)

    @callback
    def _settling_ended(self, _now: datetime) -> None:
        # Both vehicles use the same template, or an expected one did not come.
        self._cancel_settling = None
        self._settle()

    @callback
    def _unsettle(self, seconds: float) -> None:
        """Let changes wait for the right template, but not for ever."""
        self._settle()
        self._settled.clear()
        self._cancel_settling = async_call_later(
            self._group.hass, seconds, self._settling_ended
        )

    @callback
    def _settle(self) -> None:
        """Go on, because the template belongs to the current vehicle."""
        if self._cancel_settling is not None:
            self._cancel_settling()
            self._cancel_settling = None
        self._settled.set()

    @property
    def settled(self) -> bool:
        """Return whether the template belongs to the current vehicle."""
        return self._settled.is_set() and self._expected is None

    @callback
    def _notify(self) -> None:
        for listener in list(self._listeners):
            listener()

    @callback
    def async_stop(self) -> None:
        """Stop for good."""
        for function in self._unsubscribe:
            function()
        self.async_reset()


class ChargeTemplates:
    """The managers of all chargepoints of one openWB.

    If template changes are permanent, openWB copies a template sent for one
    chargepoint to all others that use the same one. A change of another
    chargepoint would then overwrite one that is still on its way, so the
    managers tell each other about their changes.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        connection: OpenWBConnection,
        failed: Callable[[Failure, str], HomeAssistantError],
    ) -> None:
        """Start without chargepoints.

        ``failed`` returns the error for a failed change and the topic of its command.
        """
        self.hass = hass
        self.connection = connection
        self.failed = failed
        self.lock = asyncio.Lock()
        # Whether changes end when the vehicle leaves, None if openWB does not say
        self.temporary: bool | None = None
        # The names of all templates that openWB has sent on this connection
        self.names: dict[int, str] = {}
        self._listeners: list[CALLBACK_TYPE] = []
        # The IDs of the templates that the vehicles use, as far as known
        self._assigned: dict[int, int] = {}
        self._managers: dict[int, ChargeTemplateManager] = {}
        self._unsubscribe: list[Callable[[], None]] = [
            connection.subscribe(TOPIC_TEMPORARY_TEMPLATES, self._temporary_received),
            connection.subscribe(TOPIC_ASSIGNED_TEMPLATES, self._assigned_received),
            connection.subscribe(TOPIC_TEMPLATES, self._name_received),
            connection.add_state_listener(self._connection_changed),
        ]

    @callback
    def async_add_listener(self, listener: CALLBACK_TYPE) -> Callable[[], None]:
        """Report new, renamed and deleted templates.

        Returns a function to stop that.
        """
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def async_get(self, chargepoint: int) -> ChargeTemplateManager:
        """Return the manager of a chargepoint."""
        if chargepoint not in self._managers:
            self._managers[chargepoint] = ChargeTemplateManager(self, chargepoint)
        return self._managers[chargepoint]

    @callback
    def async_remove(self, chargepoint: int) -> None:
        """Forget a chargepoint that was deleted."""
        if manager := self._managers.pop(chargepoint, None):
            manager.async_stop()

    @callback
    def async_stop(self) -> None:
        """Stop everything."""
        for function in self._unsubscribe:
            function()
        for chargepoint in list(self._managers):
            self.async_remove(chargepoint)

    def assigned_template(self, vehicle: int | None) -> int | None:
        """Return the ID of the template that a vehicle uses, None if not known."""
        return None if vehicle is None else self._assigned.get(vehicle)

    def sharing(self, manager: ChargeTemplateManager) -> list[ChargeTemplateManager]:
        """Return a manager and all others that a change of it reaches."""
        if self.temporary is not False or manager.template is None:
            return [manager]
        return [manager] + [
            other
            for other in self._managers.values()
            if other is not manager
            and other.settled
            and other.template is not None
            and other.template["id"] == manager.template["id"]
        ]

    @callback
    def _temporary_received(self, message: Message) -> None:
        content = parse_payload(message.payload)
        self.temporary = content if isinstance(content, bool) else None

    @callback
    def _assigned_received(self, message: Message) -> None:
        vehicle = _last_id(message.topic.removesuffix("/charge_template"))
        template = parse_payload(message.payload)
        if vehicle is None:
            return
        if not isinstance(template, int):
            self._assigned.pop(vehicle, None)
            return
        previous = self._assigned.get(vehicle)
        self._assigned[vehicle] = template
        if previous not in (None, template):
            for manager in self._managers.values():
                manager.async_assigned(vehicle, template)

    @callback
    def _name_received(self, message: Message) -> None:
        """Remember which templates exist and how they are called."""
        if (template := _last_id(message.topic)) is None:
            return
        content = parse_payload(message.payload)
        names = dict(self.names)
        if isinstance(content, dict):
            name = content.get("name")
            names[template] = name.strip() if isinstance(name, str) else ""
        else:
            names.pop(template, None)
        self._set_names(names)

    @callback
    def _set_names(self, names: dict[int, str]) -> None:
        if names != self.names:
            self.names = names
            for listener in list(self._listeners):
                listener()

    @callback
    def _connection_changed(
        self, connected: bool, _error: OpenWBConnectionError | None
    ) -> None:
        if not connected:
            self._assigned.clear()
            self._set_names({})
            self.temporary = None


def _last_id(topic: str) -> int | None:
    """Return the ID at the end of a topic, None if there is none."""
    last = topic.rsplit("/", maxsplit=1)[-1]
    return int(last) if last.isascii() and last.isdigit() else None

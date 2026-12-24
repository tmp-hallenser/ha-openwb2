"""Search for updates of openWB and install them (SPEC.md, section 7.11).

openWB looks for updates only when it starts or is asked to. Installing one takes
minutes and ends with a restart of openWB. What is going on is stored, so it goes on
after a restart of Home Assistant.
"""

import asyncio
from collections.abc import Callable
import contextlib
from datetime import datetime
import logging
import random
import time
from typing import TYPE_CHECKING, Final, TypedDict

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .commands import FETCH_VERSIONS, UPDATE, SystemCommand
from .connection import (
    CannotConnectError,
    Message,
    NotAuthorizedError,
    OpenWBConnectionError,
)
from .const import (
    CONF_SEARCH_UPDATES,
    DOMAIN,
    TOPIC_AVAILABLE_BRANCHES,
    TOPIC_BOOT_DONE,
    TOPIC_CHARGE_STATES,
    TOPIC_CURRENT_BRANCH,
    TOPIC_CURRENT_COMMIT,
    TOPIC_HIERARCHY,
    TOPIC_LATEST_COMMIT,
    TOPIC_UPDATE_IN_PROGRESS,
)
from .elements import ElementKey, ElementKind, parse_payload
from .errors import Failure
from .issues import (
    async_report_failed_update,
    async_report_refused_search,
    async_search_not_refused,
    async_update_not_failed,
)
from .versions import (
    commit,
    commit_date,
    is_older,
    is_older_commit,
    is_same_commit,
    newest_version,
)

if TYPE_CHECKING:
    from .hub import OpenWBHub

_LOGGER = logging.getLogger(__name__)

# All in seconds. openWB fetches the versions from the internet before it answers.
SEARCH_TIMEOUT = 120.0
# How long openWB may take to begin. It could be busy with another command.
START_TIMEOUT = 60.0
# From the beginning to the end. openWB can make a backup in the cloud first, and
# installs what the new version needs after the restart.
INSTALL_TIMEOUT = 45 * 60.0
# Stored values arrive one after the other after a reconnect.
SETTLE = 5.0
# How long a new update waits for chargepoints that do not say whether they charge.
# openWB has all of them stored, so they usually arrive within a second.
CHARGE_STATE_TIMEOUT = 300.0

_HOUR: Final = 3600.0
# When to search: varying, so that not all systems ask at the same time
_FIRST_SEARCH: Final = (1 * _HOUR, 24 * _HOUR)
_NEXT_SEARCH: Final = (20 * _HOUR, 28 * _HOUR)
# If it was due while Home Assistant or openWB was not running
_LATE_SEARCH: Final = (60.0, 600.0)

_TOPICS: Final = (
    TOPIC_CURRENT_BRANCH,
    TOPIC_CURRENT_COMMIT,
    TOPIC_LATEST_COMMIT,
    TOPIC_AVAILABLE_BRANCHES,
    TOPIC_UPDATE_IN_PROGRESS,
    TOPIC_BOOT_DONE,
)


class Installation(TypedDict):
    """An update that was started from here."""

    # Commits before and, as expected, afterwards
    old: str
    new: str
    # What to show meanwhile
    installed_version: str
    latest_version: str
    started: float


class Result(TypedDict):
    """How the last search or installation ended."""

    # "ok" or a Failure
    result: str
    time: float


class Announcement(TypedDict):
    """An update that the entity has shown."""

    # Commits: an announcement counts only as long as the same one is installed.
    installed: str
    latest: str
    # The number or the date that was shown
    version: str


class _Stored(TypedDict):
    """What has to survive a restart."""

    search: bool
    next_search: float | None
    last_search: Result | None
    installation: Installation | None
    last_installation: Result | None
    announced: Announcement | None


def storage(hass: HomeAssistant, entry_id: str) -> Store[_Stored]:
    """Return where the data of an entry is stored, which contains nothing private."""
    return Store(hass, 1, f"{DOMAIN}.{entry_id}")


class Updates:
    """The updates of one openWB."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, hub: OpenWBHub) -> None:
        """Prepare everything; nothing happens before async_start()."""
        self._hass = hass
        self._entry = entry
        self._hub = hub
        self._store = storage(hass, entry.entry_id)
        self._data: _Stored = {
            "search": True,
            "next_search": None,
            "last_search": None,
            "installation": None,
            "last_installation": None,
            "announced": None,
        }
        # The content of the topics on the current connection
        self._values: dict[str, object] = {}
        self._charging: dict[ElementKey, bool] = {}
        # Runs while chargepoints may still tell for the first time whether they charge
        self._cancel_charge_states: CALLBACK_TYPE | None = None
        # Set at every change for whoever waits for one
        self._news = asyncio.Event()
        # Whether openWB has begun with the update
        self._begun = False
        self._waiting = 0
        # How often openWB has told the newest commit on its own accord
        self._answers = 0
        self._searching = asyncio.Lock()
        self._cancel_timer: CALLBACK_TYPE | None = None
        self._search_due = False
        self._unsubscribe: list[Callable[[], None]] = []
        self._listeners: list[CALLBACK_TYPE] = []

    async def async_start(self) -> None:
        """Go on with what was stored."""
        if stored := await self._store.async_load():
            # What came with a later version is missing in older files.
            self._data = {**self._data, **stored}
        else:
            self._data["search"] = self._entry.data.get(CONF_SEARCH_UPDATES, True)
        self._wait_for_charge_states()
        connection = self._hub.connection
        self._unsubscribe = [
            connection.add_state_listener(self._connection_changed),
            self._hub.async_add_availability_listener(self._availability_changed),
            connection.subscribe(TOPIC_CHARGE_STATES, self._charge_state_received),
            # It names the chargepoints to wait for. The hub reads it first.
            connection.subscribe(TOPIC_HIERARCHY, lambda _message: self._changed()),
            *(connection.subscribe(topic, self._received) for topic in _TOPICS),
        ]
        if (installation := self._data["installation"]) is not None:
            self._begun = True
            self._watch(installation)
        await self._async_plan_search()
        if CONF_SEARCH_UPDATES in self._entry.data:
            # It is stored now. From here on, only the switch decides.
            data = dict(self._entry.data)
            del data[CONF_SEARCH_UPDATES]
            self._hass.config_entries.async_update_entry(self._entry, data=data)

    @callback
    def async_stop(self) -> None:
        """Stop. An installation goes on in openWB and stays stored."""
        for function in self._unsubscribe:
            function()
        self._unsubscribe.clear()
        self._stop_timer()
        self._stop_waiting()

    @callback
    def async_add_listener(self, listener: CALLBACK_TYPE) -> Callable[[], None]:
        """Report every change. Returns a function to stop that."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def _changed(self) -> None:
        self._announce()
        self._news.set()
        for listener in list(self._listeners):
            listener()

    # What openWB says

    @callback
    def _received(self, message: Message) -> None:
        self._values[message.topic] = parse_payload(message.payload)
        if message.topic == TOPIC_LATEST_COMMIT and not message.retain:
            self._answers += 1
        if message.topic == TOPIC_UPDATE_IN_PROGRESS and self._is(message.topic, True):
            self._begun = True
        self._changed()

    @callback
    def _charge_state_received(self, message: Message) -> None:
        key = ElementKey(ElementKind.CHARGEPOINT, int(message.topic.split("/")[1]))
        state = parse_payload(message.payload)
        known = self._charging.get(key)
        if isinstance(state, bool):
            self._charging[key] = state
        else:
            self._charging.pop(key, None)
        # openWB repeats it all the time.
        if self._charging.get(key) is not known:
            self._changed()

    @callback
    def _connection_changed(
        self, connected: bool, _error: OpenWBConnectionError | None
    ) -> None:
        if connected:
            self._wait_for_charge_states()
        else:
            self._stop_waiting()
            self._values.clear()
            self._charging.clear()
            self._changed()

    @callback
    def _wait_for_charge_states(self) -> None:
        """Give all chargepoints some time to say whether they charge."""
        self._stop_waiting()
        self._cancel_charge_states = async_call_later(
            self._hass, CHARGE_STATE_TIMEOUT, self._waited_for_charge_states
        )

    @callback
    def _waited_for_charge_states(self, _now: datetime) -> None:
        """Go on without those that say nothing, perhaps for lack of a right."""
        self._cancel_charge_states = None
        self._changed()

    @callback
    def _stop_waiting(self) -> None:
        if self._cancel_charge_states is not None:
            self._cancel_charge_states()
            self._cancel_charge_states = None

    @callback
    def _availability_changed(self) -> None:
        self._changed()
        if self._hub.available and self._search_due:
            self._start_search()

    def _is(self, topic: str, value: bool) -> bool:
        """Return whether openWB says exactly this."""
        return self._values.get(topic) is value

    @property
    def _installed(self) -> str | None:
        return commit(self._values.get(TOPIC_CURRENT_COMMIT))

    @property
    def _latest(self) -> str | None:
        return commit(self._values.get(TOPIC_LATEST_COMMIT))

    @property
    def installing(self) -> bool:
        """Return whether an update is running, whoever started it."""
        return self._data["installation"] is not None or self._is(
            TOPIC_UPDATE_IN_PROGRESS, True
        )

    @property
    def installing_here(self) -> bool:
        """Return whether an update that was started from here is running."""
        return self._data["installation"] is not None

    @property
    def installed_version(self) -> str:
        """Return the version that is installed."""
        if (installation := self._data["installation"]) is not None:
            return installation["installed_version"]
        return self._hub.version

    @property
    def latest_version(self) -> str | None:
        """Return the newest version to show, the installed one if there is none.

        An update found while a vehicle charges is not shown before the end of
        charging. One that was shown before stays.
        """
        if (installation := self._data["installation"]) is not None:
            return installation["latest_version"]
        found, version = self._found_version, self._hub.version
        if found in (None, version) or self._is_announced:
            return found
        shown = self._data["announced"]
        if shown and is_same_commit(shown["installed"], self._installed or ""):
            # Something even newer waits.
            return shown["version"]
        return version

    @property
    def _is_announced(self) -> bool:
        """Return whether the entity has already shown what openWB has found."""
        announced = self._data["announced"]
        return (
            announced is not None
            and is_same_commit(announced["installed"], self._installed or "")
            and is_same_commit(announced["latest"], self._latest or "")
        )

    @property
    def held_back(self) -> bool:
        """Return whether there is an update that is not shown yet."""
        return (
            not self.installing_here
            and self._found_version not in (None, self._hub.version)
            and not self._is_announced
        )

    @property
    def charging(self) -> bool:
        """Return whether any chargepoint charges, also one without a device."""
        return any(self._charging.values())

    @property
    def _charge_states_missing(self) -> bool:
        """Return whether a chargepoint does not say whether it charges."""
        expected = self._hub.expected_chargepoints()
        return expected is None or bool(expected - self._charging.keys())

    @callback
    def _announce(self) -> None:
        """Show an update for the first time, unless a vehicle charges."""
        found, installed, latest = self._found_version, self._installed, self._latest
        if found in (None, self._hub.version) or self.installing:
            return
        assert found is not None  # noqa: S101 - just checked
        assert installed is not None  # noqa: S101 - otherwise nothing was found
        assert latest is not None  # noqa: S101 - same
        announced = self._data["announced"]
        if announced is not None and self._is_announced:
            # Its number can arrive later than its commit. That is not worth a save.
            if found != commit_date(latest):
                announced["version"] = found
            return
        waiting = self._cancel_charge_states is not None and self._charge_states_missing
        if not self._hub.available or self.charging or waiting:
            return
        self._data["announced"] = {
            "installed": installed,
            "latest": latest,
            "version": found,
        }
        self._entry.async_create_task(self._hass, self._store.async_save(self._data))

    @property
    def _found_version(self) -> str | None:
        """Return the newest version openWB knows, the installed one if that is it.

        It is a date if there is no number or openWB does not tell it, and None if
        nobody knows whether there is an update.
        """
        installed, latest = self._installed, self._latest
        if installed is None or latest is None:
            return None
        version = self._hub.version
        if is_same_commit(installed, latest):
            return version
        found = self._newest_version(latest)
        if found is None or found == version:
            # Without a number, only the date can tell that this would be a way back.
            older = is_older_commit(latest, installed)
            return version if older else commit_date(latest)
        # Whoever chose a newer version in openWB does not want to go back.
        return version if is_older(found, version) else found

    def _newest_version(self, latest: str) -> str | None:
        """Return the number of the newest version, if openWB tells it."""
        branches = self._values.get(TOPIC_AVAILABLE_BRANCHES)
        name = self._values.get(TOPIC_CURRENT_BRANCH)
        branch = (
            branches.get(name)
            if isinstance(branches, dict) and isinstance(name, str)
            else None
        )
        if not isinstance(branch, dict) or not isinstance(branch.get("tags"), dict):
            return None
        # A list from another search would have the wrong number.
        content = commit(branch.get("commit"))
        if content is None or not is_same_commit(content, latest):
            return None
        return newest_version(str(name), branch["tags"])

    def diagnostics(self) -> dict[str, object]:
        """Return what happened, without texts that openWB sent."""

        def told(result: Result | None) -> dict[str, str] | None:
            return result and {
                "result": result["result"],
                "time": iso_time(result["time"]),
            }

        planned = self._data["next_search"]
        return {
            "daily_search": self._data["search"],
            "next_search": planned and iso_time(planned),
            "last_search": told(self._data["last_search"]),
            "installing": self.installing,
            "installing_from_here": self.installing_here,
            "last_installation": told(self._data["last_installation"]),
            "charging": self.charging,
            "update_held_back": self.held_back,
        }

    # Searching

    @property
    def search_enabled(self) -> bool:
        """Return whether to search once a day."""
        return self._data["search"]

    @property
    def last_search(self) -> Result | None:
        """Return how the last search ended."""
        return self._data["last_search"]

    async def async_enable_search(self, enabled: bool) -> None:
        """Turn the daily search on or off."""
        if enabled != self._data["search"]:
            self._data["search"] = enabled
            self._data["next_search"] = None
            if not enabled:
                async_search_not_refused(self._hass, self._entry.entry_id)
            await self._async_plan_search()
            self._changed()

    async def _async_plan_search(self) -> None:
        """Wait for the next search, which does not depend on restarts."""
        self._stop_timer()
        self._search_due = False
        if not self._data["search"]:
            await self._store.async_save(self._data)
            return
        now = time.time()
        planned = self._data["next_search"]
        if planned is None:
            planned = now + _between(
                _NEXT_SEARCH if self._data["last_search"] else _FIRST_SEARCH
            )
            self._data["next_search"] = planned
        await self._store.async_save(self._data)
        delay = planned - now
        if delay <= 0:
            delay = _between(_LATE_SEARCH)
        # A clock that was wrong for a while must not stop the search for years.
        self._cancel_timer = async_call_later(
            self._hass, min(delay, _NEXT_SEARCH[1]), self._search_is_due
        )

    @callback
    def _stop_timer(self) -> None:
        if self._cancel_timer is not None:
            self._cancel_timer()
            self._cancel_timer = None

    @callback
    def _search_is_due(self, _now: datetime) -> None:
        self._cancel_timer = None
        self._search_due = True
        if self._hub.available:
            self._start_search()

    @callback
    def _start_search(self) -> None:
        self._search_due = False
        self._entry.async_create_background_task(
            self._hass, self._async_search_quietly(), "openwb2 search for updates"
        )

    async def _async_search_quietly(self) -> None:
        """Search without a user who waits for the result."""
        if (failure := await self._async_search()) is not None:
            _LOGGER.debug("Search for updates failed: %s", failure)
            error = self._hub.failed(failure, FETCH_VERSIONS.topic)
            if failure is Failure.NOT_AUTHORIZED and self._data["search"]:
                async_report_refused_search(self._hass, self._entry.entry_id, error)

    async def async_search(self) -> None:
        """Let openWB search now and wait until it is done."""
        if (failure := await self._async_search()) is not None:
            raise self._hub.failed(failure, FETCH_VERSIONS.topic)

    async def _async_search(self) -> Failure | None:
        async with self._searching:
            failure = await self._async_search_once()
            self._data["last_search"] = _result(failure)
            self._data["next_search"] = None
            await self._async_plan_search()
        return failure

    async def _async_search_once(self) -> Failure | None:
        if not self._hub.available:
            return Failure.NOT_AVAILABLE
        if self.installing:
            return Failure.UPDATE_RUNNING
        answers = self._answers
        try:
            async with asyncio.timeout(SEARCH_TIMEOUT):
                await self._async_send(FETCH_VERSIONS)
                async_search_not_refused(self._hass, self._entry.entry_id)
                # openWB sends it again after every search, also without a change.
                await self._until(lambda: self._answers > answers)
        except NotAuthorizedError:
            return Failure.NOT_AUTHORIZED
        except CannotConnectError:
            return Failure.CONNECTION_LOST
        except TimeoutError:
            return Failure.SEARCH_NOT_CONFIRMED
        return None

    # Installing

    @property
    def last_installation(self) -> Result | None:
        """Return how the last installation from here ended."""
        return self._data["last_installation"]

    def _obstacle(self) -> Failure | None:
        """Return why no update can be installed now."""
        if not self._hub.available:
            return Failure.NOT_AVAILABLE
        if self.installing:
            return Failure.UPDATE_RUNNING
        if self._found_version in (None, self.installed_version):
            return Failure.NO_UPDATE
        return self._charging_obstacle()

    def _charging_obstacle(self) -> Failure | None:
        """Return whether charging forbids an update."""
        if self.charging:
            return Failure.VEHICLE_CHARGING
        return Failure.CHARGING_UNKNOWN if self._charge_states_missing else None

    async def async_install(self) -> None:
        """Install the newest version and wait until openWB runs with it."""
        # openWB does one thing after the other. Without waiting for the search, it
        # would begin much later, when a vehicle may be charging.
        async with self._searching:
            if (failure := self._obstacle()) is not None:
                raise self._hub.failed(failure, UPDATE.topic)
            old, new = self._installed, self._latest
            assert old is not None  # noqa: S101 - otherwise there is no update
            assert new is not None  # noqa: S101 - same
            installation: Installation = {
                "old": old,
                "new": new,
                "installed_version": self.installed_version,
                "latest_version": self._found_version or "",
                "started": time.time(),
            }
            self._data["installation"] = installation
            self._begun = False
            self._changed()
            async_update_not_failed(self._hass, self._entry.entry_id)
            await self._store.async_save(self._data)
        self._waiting += 1
        try:
            task = self._watch(installation, send=True)
            # Whoever gives up waiting does not stop the update.
            await asyncio.wait([task])
        finally:
            self._waiting -= 1
        failure = Failure.UPDATE_UNWATCHED if task.cancelled() else task.result()
        if failure is not None:
            raise self._hub.failed(failure, UPDATE.topic)

    @callback
    def _watch(
        self, installation: Installation, *, send: bool = False
    ) -> asyncio.Task[Failure | None]:
        return self._entry.async_create_background_task(
            self._hass,
            self._async_watch(installation, send=send),
            "openwb2 installation of an update",
        )

    async def _async_watch(
        self, installation: Installation, *, send: bool
    ) -> Failure | None:
        """Wait for the end of an installation and return why it failed."""
        failure = await self._async_wait(installation, send=send)
        self._data["installation"] = None
        self._data["last_installation"] = _result(failure)
        await self._store.async_save(self._data)
        self._changed()
        if failure is None:
            _LOGGER.info("The update of openWB was installed")
        elif not self._waiting:
            async_report_failed_update(self._hass, self._entry.entry_id)
        return failure

    async def _async_wait(
        self, installation: Installation, *, send: bool
    ) -> Failure | None:
        if send:
            # Storing the installation took a moment. This is the last one to notice
            # that charging has begun; afterwards, only openWB could.
            if (failure := self._charging_obstacle()) is not None:
                return failure
            try:
                async with asyncio.timeout(START_TIMEOUT):
                    # If the connection is lost, it may have arrived nevertheless.
                    with contextlib.suppress(CannotConnectError):
                        await self._async_send(UPDATE)
                    await self._until(lambda: self._has_begun(installation))
            except NotAuthorizedError:
                return Failure.NOT_AUTHORIZED
            except TimeoutError:
                if self._hub.available:
                    return Failure.UPDATE_NOT_STARTED
        left = installation["started"] + INSTALL_TIMEOUT - time.time()
        try:
            async with asyncio.timeout(max(left, START_TIMEOUT)):
                while True:
                    await self._until(lambda: self._outcome(installation) is not None)
                    await asyncio.sleep(SETTLE)
                    if (outcome := self._outcome(installation)) is not None:
                        return None if outcome else Failure.UPDATE_FAILED
        except TimeoutError:
            return Failure.UPDATE_TIMEOUT

    def _has_begun(self, installation: Installation) -> bool:
        """Return whether openWB has started, also if the beginning was missed."""
        return (
            self._begun
            or self._is(TOPIC_BOOT_DONE, False)
            or self._outcome(installation) is True
        )

    def _outcome(self, installation: Installation) -> bool | None:
        """Return whether the update was successful, None if it is still running.

        Before the restart, openWB first says that it has not booted yet and then
        that no update is running any more. After a failure it only says the latter.
        """
        installed = self._installed
        if (
            not self._hub.available
            or installed is None
            or self._is(TOPIC_BOOT_DONE, False)
            or self._is(TOPIC_UPDATE_IN_PROGRESS, True)
        ):
            return None
        if is_same_commit(installed, installation["old"]):
            # A bridge may leave out these topics. Then only the time will tell.
            failed = self._is(TOPIC_BOOT_DONE, True) and self._is(
                TOPIC_UPDATE_IN_PROGRESS, False
            )
            return False if failed else None
        # Something newer may have been published since the last search.
        expected = (installation["new"], self._latest or "")
        return any(is_same_commit(installed, commit_) for commit_ in expected) or None

    async def _async_send(self, command: SystemCommand) -> None:
        await self._hub.connection.publish(command.topic, command.payload)

    async def _until(self, condition: Callable[[], bool]) -> None:
        """Wait until something is true."""
        while not condition():
            self._news.clear()
            await self._news.wait()


def iso_time(timestamp: float) -> str:
    """Return a time that people can read."""
    return dt_util.utc_from_timestamp(timestamp).isoformat(timespec="seconds")


def _between(limits: tuple[float, float]) -> float:
    return random.uniform(*limits)  # noqa: S311 - only to spread the load


def _result(failure: Failure | None) -> Result:
    return {"result": failure.value if failure else "ok", "time": time.time()}

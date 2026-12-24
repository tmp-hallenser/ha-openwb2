"""Whether a signal at an I/O device limits what openWB may draw (SPEC.md, 7.10).

In openWB, an "IO action" connects the inputs of an I/O device with a reaction. It
has no name or value of its own here; the I/O device shows whether one is active.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
import re

from homeassistant.core import CALLBACK_TYPE, callback

from .connection import Message, OpenWBConnection, OpenWBConnectionError
from .const import TOPIC_IO_ACTION_CONFIGS, TOPIC_IO_ACTION_TIMESTAMPS
from .elements import parse_payload
from .values import UnusableValueError, read, timestamp

# The actions that limit consumption and store since when. Not among them:
# "stepwise_control" limits generation and does not always clear its time, and
# "load_manager" stores none.
LIMITING_ACTIONS = ("dimming", "dimming_direct_control", "ripple_control_receiver")


@dataclass(frozen=True)
class Limit:
    """Whether consumption is limited, and since when.

    ``active`` is None if openWB does not say.
    """

    active: bool | None
    since: datetime | None


@dataclass(frozen=True)
class _Action:
    # The I/O device with the signal, None if this action is of no interest
    device: int | None = None
    # As sent by openWB: a time while it limits, null otherwise
    timestamp: str = ""


class IoActions:
    """The IO actions of one openWB."""

    def __init__(self, connection: OpenWBConnection) -> None:
        """Ask for all actions."""
        self._actions: dict[int, _Action] = {}
        self._listeners: list[CALLBACK_TYPE] = []
        self._unsubscribe = [
            connection.add_state_listener(self._connection_changed),
            connection.subscribe(TOPIC_IO_ACTION_CONFIGS, self._config_received),
            connection.subscribe(TOPIC_IO_ACTION_TIMESTAMPS, self._timestamp_received),
        ]

    @callback
    def async_stop(self) -> None:
        """Stop for good."""
        for function in self._unsubscribe:
            function()

    @callback
    def async_add_listener(self, listener: CALLBACK_TYPE) -> Callable[[], None]:
        """Report every change. Returns a function to stop that."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    def limit(self, device: int) -> Limit | None:
        """Return whether an I/O device limits consumption, None if it never can.

        It can have several actions. One that is active is enough.
        """
        payloads = [a.timestamp for a in self._actions.values() if a.device == device]
        if not payloads:
            return None
        unknown = False
        times = []
        for payload in payloads:
            try:
                time = read(timestamp, payload)
            except UnusableValueError:
                unknown = True
            else:
                if time is not None:
                    times.append(time)
        if times:
            return Limit(active=True, since=min(times))
        return Limit(active=None if unknown else False, since=None)

    @callback
    def _config_received(self, message: Message) -> None:
        """Add, change or remove an action."""
        if (number := _action_id(message.topic)) is None:
            return
        if not message.payload:
            self._actions.pop(number, None)
            self._notify()
            return
        known = self._actions.get(number, _Action())
        self._set(number, replace(known, device=limiting_device(message.payload)))

    @callback
    def _timestamp_received(self, message: Message) -> None:
        """Notice that an action begins or ends. It can come before the action."""
        if (number := _action_id(message.topic)) is not None:
            known = self._actions.get(number, _Action())
            self._set(number, replace(known, timestamp=message.payload))

    @callback
    def _set(self, number: int, action: _Action) -> None:
        self._actions[number] = action
        self._notify()

    @callback
    def _connection_changed(
        self, connected: bool, _error: OpenWBConnectionError | None
    ) -> None:
        """Keep the actions, but not whether they are active."""
        if not connected:
            self._actions = {
                number: replace(action, timestamp="")
                for number, action in self._actions.items()
            }
            self._notify()

    @callback
    def _notify(self) -> None:
        for listener in list(self._listeners):
            listener()


def limiting_device(payload: str) -> int | None:
    """Return the I/O device of an action, None if the action is of no interest."""
    content = parse_payload(payload)
    if not isinstance(content, dict) or content.get("type") not in LIMITING_ACTIONS:
        return None
    configuration = content.get("configuration")
    device = configuration.get("io_device") if isinstance(configuration, dict) else None
    return device if isinstance(device, int) else None


def _action_id(topic: str) -> int | None:
    match = re.fullmatch(r"io/action/(\d+)/\w+", topic, re.ASCII)
    return int(match[1]) if match else None

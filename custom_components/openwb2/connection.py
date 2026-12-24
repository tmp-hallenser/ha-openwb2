"""The interface between the integration and an MQTT connection.

Everything except the implementation in ``aiomqtt_connection.py`` uses only this
module, so another way to connect can be added later (SPEC.md, D1). Topics are
always relative to the prefix: ``system/version``, not ``openWB/system/version``.
"""

from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
import json
import logging
from typing import Any, Self, final, override

from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME

from .commands import check_command
from .const import CONF_CERTIFICATE, CONF_ENCRYPTION, CONF_PREFIX
from .elements import parse_payload

_LOGGER = logging.getLogger(__name__)

# These topics can contain logins, for example of a car manufacturer's service, or
# much that nobody needs. Only these fields are taken over from them; a/b means the
# field b in the object a.
_NEEDED_FIELDS = {
    "vehicle/+/soc_module/config": ("type",),
    # Nobody needs the content of the templates that no chargepoint uses.
    "vehicle/template/charge_template/+": ("name",),
    "consumer/+/module": ("name", "type"),
    "system/device/+/component/+/config": ("name", "type"),
    "system/io/+/config": ("name", "type", "input", "output"),
    "io/action/+/config": ("type", "configuration/io_device"),
}


class Encryption(StrEnum):
    """How the connection is protected."""

    # Accept only the certificate stored during setup
    PINNED = "tls_pinned"
    # Usual checks of host name and issuer
    VERIFIED = "tls_verified"
    NONE = "none"


@dataclass(frozen=True, kw_only=True)
class ConnectionSettings:
    """Everything needed to connect. Secrets do not show up in its repr."""

    host: str = field(repr=False)
    port: int
    encryption: Encryption
    prefix: str
    username: str | None = field(default=None, repr=False)
    password: str | None = field(default=None, repr=False)
    # PEM text, only for Encryption.PINNED
    certificate: str | None = field(default=None, repr=False)

    @classmethod
    def from_entry_data(cls, data: Mapping[str, Any]) -> Self:
        """Read the settings from the data of a config entry."""
        return cls(
            host=data[CONF_HOST],
            port=data[CONF_PORT],
            encryption=Encryption(data[CONF_ENCRYPTION]),
            prefix=data[CONF_PREFIX],
            username=data.get(CONF_USERNAME),
            password=data.get(CONF_PASSWORD),
            certificate=data.get(CONF_CERTIFICATE),
        )

    def as_entry_data(self) -> dict[str, Any]:
        """Return the data to store in a config entry, without empty fields."""
        data = {
            CONF_HOST: self.host,
            CONF_PORT: self.port,
            CONF_ENCRYPTION: self.encryption.value,
            CONF_PREFIX: self.prefix,
            CONF_USERNAME: self.username,
            CONF_PASSWORD: self.password,
            CONF_CERTIFICATE: self.certificate,
        }
        return {key: value for key, value in data.items() if value is not None}


@dataclass(frozen=True, slots=True)
class Message:
    """A received message. An empty payload means that the topic was cleared."""

    topic: str
    payload: str
    # True if the value was stored and not sent just now
    retain: bool


class OpenWBConnectionError(Exception):
    """The connection to the broker does not work."""


class CannotConnectError(OpenWBConnectionError):
    """The broker cannot be reached or does not answer properly."""


class InvalidAuthError(OpenWBConnectionError):
    """The broker rejects the login."""


class NotAuthorizedError(OpenWBConnectionError):
    """The broker says that the user may not send this. The connection works."""


class CertificateChangedError(OpenWBConnectionError):
    """The broker shows another certificate than the stored one."""

    def __init__(self, certificate: str) -> None:
        """Keep the certificate that was seen, as PEM text."""
        super().__init__("The certificate of the broker has changed")
        self.certificate = certificate


type MessageCallback = Callable[[Message], None]
# Called with True when connected and with False when the connection is lost.
# The error tells why connecting again failed; it can come several times.
type StateCallback = Callable[[bool, OpenWBConnectionError | None], None]


class OpenWBConnection(ABC):
    """A connection that restores itself and its subscriptions."""

    @property
    @abstractmethod
    def connected(self) -> bool:
        """Return whether the broker is connected right now."""

    @property
    @abstractmethod
    def mqtt_version(self) -> str:
        """Return the version of MQTT that is used, "5" or "3.1.1".

        Only with MQTT 5, publish() can notice a missing right.
        """

    @abstractmethod
    async def connect(self) -> None:
        """Connect once and stay connected from then on.

        Raises an OpenWBConnectionError if the first attempt fails; nothing is
        left running in that case.
        """

    @abstractmethod
    async def disconnect(self) -> None:
        """Disconnect and stop connecting again."""

    @abstractmethod
    def subscribe(self, topic: str, callback: MessageCallback) -> Callable[[], None]:
        """Subscribe to a topic, which may contain wildcards.

        Works before connecting too. Values already known are passed to the
        callback, possibly before this method returns. Values can arrive more
        than once. Returns a function that ends the subscription.
        """

    @abstractmethod
    async def publish(self, topic: str, payload: str) -> None:
        """Publish with QoS 1 and without retain.

        Raises CannotConnectError if the broker does not confirm it,
        NotAuthorizedError if it refuses it for certain, and ForbiddenCommandError
        for everything that is not in ``commands.py``.
        """

    @abstractmethod
    def add_state_listener(self, callback: StateCallback) -> Callable[[], None]:
        """Report changes of the connection. Returns a function to stop that."""


def topic_matches(topic_filter: str, topic: str) -> bool:
    """Return whether a topic matches a filter with the wildcards + and #."""
    filter_levels = topic_filter.split("/")
    levels = topic.split("/")
    for index, level in enumerate(filter_levels):
        if level == "#":
            return True
        if index >= len(levels) or level not in ("+", levels[index]):
            return False
    return len(filter_levels) == len(levels)


def _without_secrets(message: Message) -> Message:
    """Return a message without what may be secret and nobody needs."""
    for topic_filter, fields in _NEEDED_FIELDS.items():
        if message.payload and topic_matches(topic_filter, message.topic):
            content = parse_payload(message.payload)
            needed = _only(content, fields) if isinstance(content, dict) else None
            return replace(message, payload=json.dumps(needed))
    return message


def _only(content: dict[str, object], fields: Iterable[str]) -> dict[str, object]:
    """Return an object with only some of its fields."""
    result: dict[str, object] = {}
    for name in fields:
        outer, _, inner = name.partition("/")
        value = content.get(outer)
        if inner:
            if isinstance(value, dict):
                result[outer] = _only(value, (inner,))
        elif outer in content:
            result[outer] = value
    return result


class Subscriptions:
    """Who wants which topic, and the last value of each topic.

    A broker sends stored values only when a topic is subscribed for the first
    time. The values kept here serve subscribers that come later.
    """

    def __init__(self) -> None:
        """Start without subscribers."""
        self._callbacks: dict[str, list[MessageCallback]] = {}
        self._values: dict[str, Message] = {}
        # Filters the broker knows about on the current connection
        self._active: set[str] = set()

    def add(self, topic: str, callback: MessageCallback) -> None:
        """Add a subscriber and pass on the values already known."""
        self._callbacks.setdefault(topic, []).append(callback)
        if topic in self._active:
            for message in list(self._values.values()):
                if topic_matches(topic, message.topic):
                    _call(callback, message)

    def remove(self, topic: str, callback: MessageCallback) -> None:
        """Remove a subscriber."""
        callbacks = self._callbacks[topic]
        callbacks.remove(callback)
        if not callbacks:
            del self._callbacks[topic]

    def reset(self) -> None:
        """Forget all values, because a new connection sends them again."""
        self._active.clear()
        self._values.clear()

    def take_changes(self) -> tuple[list[str], list[str]]:
        """Return filters to subscribe and to unsubscribe, and count them as done."""
        wanted = set(self._callbacks)
        new, old = sorted(wanted - self._active), sorted(self._active - wanted)
        self._active = wanted
        if old:
            self._values = {
                topic: message
                for topic, message in self._values.items()
                if any(topic_matches(filter_, topic) for filter_ in wanted)
            }
        return new, old

    def dispatch(self, message: Message) -> None:
        """Keep a value and pass it to everyone who subscribed to it."""
        message = _without_secrets(message)
        if message.payload:
            # Whoever gets it later gets a stored value.
            self._values[message.topic] = replace(message, retain=True)
        else:
            self._values.pop(message.topic, None)
        for topic, callbacks in list(self._callbacks.items()):
            if topic_matches(topic, message.topic):
                for callback in list(callbacks):
                    _call(callback, message)


def _call(callback: MessageCallback, message: Message) -> None:
    """Call a subscriber. Its errors must not end the connection."""
    try:
        callback(message)
    except Exception:
        _LOGGER.exception("Error while processing the topic %s", message.topic)


class BaseConnection(OpenWBConnection):
    """What all implementations share: subscribers and state listeners."""

    def __init__(self) -> None:
        """Start disconnected."""
        self._subscriptions = Subscriptions()
        self._state_listeners: list[StateCallback] = []
        self._connected = False

    @property
    @override
    def connected(self) -> bool:
        return self._connected

    @override
    def subscribe(self, topic: str, callback: MessageCallback) -> Callable[[], None]:
        def unsubscribe() -> None:
            self._subscriptions.remove(topic, callback)
            self._subscriptions_changed()

        self._subscriptions.add(topic, callback)
        self._subscriptions_changed()
        return unsubscribe

    @final
    @override
    async def publish(self, topic: str, payload: str) -> None:
        # The only way out for all implementations
        check_command(topic, payload)
        await self._publish(topic, payload)

    @abstractmethod
    async def _publish(self, topic: str, payload: str) -> None:
        """Send something that has been checked."""

    @override
    def add_state_listener(self, callback: StateCallback) -> Callable[[], None]:
        self._state_listeners.append(callback)
        return lambda: self._state_listeners.remove(callback)

    def _set_state(
        self, connected: bool, error: OpenWBConnectionError | None = None
    ) -> None:
        """Store the state and tell the listeners."""
        self._connected = connected
        for listener in list(self._state_listeners):
            try:
                listener(connected, error)
            except Exception:
                # The connection has to go on.
                _LOGGER.exception("Error while processing a connection change")

    @abstractmethod
    def _subscriptions_changed(self) -> None:
        """Tell the broker about new and removed subscriptions soon."""

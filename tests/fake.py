"""A fake of the connection and of the broker behind it."""

import asyncio
from collections.abc import Callable, Collection
import ssl
from typing import override

from custom_components.openwb2.connection import (
    BaseConnection,
    CannotConnectError,
    CertificateChangedError,
    ConnectionSettings,
    Encryption,
    InvalidAuthError,
    Message,
    NotAuthorizedError,
    topic_matches,
)

HOST = "192.0.2.10"
USERNAME = "homeassistant"
PASSWORD = "example-password"  # noqa: S105 - made up


def certificate(content: str) -> str:
    """Return something that looks like a certificate."""
    return ssl.DER_cert_to_PEM_cert(content.encode())


CERTIFICATE = certificate("first")
OTHER_CERTIFICATE = certificate("second")


class FakeBroker:
    """Keeps retained messages in memory and serves the fake connections."""

    def __init__(self) -> None:
        """Start with both ports open and without accounts."""
        self.host = HOST
        self.ports = {8883: True, 1883: False}  # port: uses TLS
        self.online = True
        self.certificate = CERTIFICATE
        # None: everyone may connect
        self.accounts: dict[str, str] = {}
        self.allow_anonymous = True
        # Topics a client without a login gets, None: all
        self.anonymous_topics: Collection[str] | None = None
        self.retained: dict[str, str] = {}
        self.connections: list[FakeConnection] = []
        # Settings of every attempt to log in
        self.logins: list[ConnectionSettings] = []
        # Addresses that were asked for anything
        self.contacted: list[str] = []
        self.published: list[tuple[str, str]] = []
        # Topics, relative and with wildcards, that no client may write
        self.refused: Collection[str] = ()
        self.on_publish: Callable[[str, str], None] = lambda topic, payload: None

    def publish(self, topic: str, payload: str) -> None:
        """Publish a retained message, with the complete topic."""
        if payload:
            self.retained[topic] = payload
        else:
            self.retained.pop(topic, None)
        for connection in list(self.connections):
            connection.receive(topic, payload, retain=False)

    def check(self, settings: ConnectionSettings) -> None:
        """Raise the error a real connection would raise."""
        self.contacted.append(settings.host)
        tls = settings.encryption is not Encryption.NONE
        if (
            not self.online
            or settings.host != self.host
            or self.ports.get(settings.port) is not tls
        ):
            raise CannotConnectError("Not reachable")
        if settings.encryption is Encryption.VERIFIED:
            raise CannotConnectError("Self-signed certificate")
        if tls and settings.certificate != self.certificate:
            raise CertificateChangedError(self.certificate)
        self.logins.append(settings)
        if settings.username is None:
            if not self.allow_anonymous:
                raise InvalidAuthError("Not authorized")
        elif self.accounts.get(settings.username) != settings.password:
            raise InvalidAuthError("Wrong login")

    async def fetch_certificate(self, host: str, port: int) -> str:
        """Stand in for async_fetch_certificate."""
        self.contacted.append(host)
        if not self.online or host != self.host or not self.ports.get(port):
            raise CannotConnectError("Not reachable")
        return self.certificate

    def lose_connections(self) -> None:
        """Go offline."""
        self.online = False
        for connection in list(self.connections):
            connection.lose()

    def restore_connections(self) -> None:
        """Come back; every client tries to connect again."""
        self.online = True
        for connection in list(self.connections):
            connection.retry()


class FakeConnection(BaseConnection):
    """Behaves like the real connection, but talks to the fake broker."""

    def __init__(self, broker: FakeBroker, settings: ConnectionSettings) -> None:
        """Connect to the given broker instead of the network."""
        super().__init__()
        self._broker = broker
        self._settings = settings

    @property
    @override
    def mqtt_version(self) -> str:
        return "5"

    @override
    async def connect(self) -> None:
        self._broker.check(self._settings)
        self._broker.connections.append(self)
        self._begin()

    @override
    async def disconnect(self) -> None:
        self._connected = False
        if self in self._broker.connections:
            self._broker.connections.remove(self)

    @override
    async def _publish(self, topic: str, payload: str) -> None:
        if not self._connected:
            raise CannotConnectError("Not connected")
        complete = f"{self._settings.prefix}/{topic}"
        if any(topic_matches(refused, topic) for refused in self._broker.refused):
            raise NotAuthorizedError("Refused")
        self._broker.published.append((complete, payload))
        self._broker.on_publish(complete, payload)

    def lose(self) -> None:
        """Lose the connection."""
        self._set_state(False)

    def retry(self) -> None:
        """Try to connect again."""
        try:
            self._broker.check(self._settings)
        except (InvalidAuthError, CertificateChangedError) as err:
            self._set_state(False, err)
        else:
            self._begin()

    def _begin(self) -> None:
        self._subscriptions.reset()
        self._set_state(True)
        self._subscriptions_changed()

    def receive(self, topic: str, payload: str, *, retain: bool) -> None:
        """Deliver a message if the user may read it and wants it."""
        prefix = f"{self._settings.prefix}/"
        relative = topic.removeprefix(prefix)
        allowed = self._broker.anonymous_topics
        if (
            self._connected
            and topic.startswith(prefix)
            and (
                self._settings.username is not None
                or allowed is None
                or any(
                    topic_matches(topic_filter, relative) for topic_filter in allowed
                )
            )
        ):
            self._subscriptions.dispatch(Message(relative, payload, retain))

    @override
    def _subscriptions_changed(self) -> None:
        # Like the real one, this happens later and not within subscribe().
        asyncio.get_running_loop().call_soon(self._update_subscriptions)

    def _update_subscriptions(self) -> None:
        if not self._connected:
            return
        new, _old = self._subscriptions.take_changes()
        prefix = f"{self._settings.prefix}/"
        for topic, payload in list(self._broker.retained.items()):
            relative = topic.removeprefix(prefix)
            if any(topic_matches(topic_filter, relative) for topic_filter in new):
                self.receive(topic, payload, retain=True)

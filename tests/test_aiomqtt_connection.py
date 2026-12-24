"""Test the real connection with a fake of the MQTT library."""

import asyncio
from collections.abc import AsyncIterator, Iterator
import logging
from types import TracebackType
from typing import Any, Self
from unittest.mock import AsyncMock, patch

import aiomqtt
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.reasoncodes import ReasonCode
import pytest

from custom_components.openwb2 import aiomqtt_connection
from custom_components.openwb2.aiomqtt_connection import AiomqttConnection
from custom_components.openwb2.connection import (
    CannotConnectError,
    CertificateChangedError,
    ConnectionSettings,
    Encryption,
    InvalidAuthError,
    Message,
    OpenWBConnectionError,
)
from dev.broker import create_certificate

from .fake import CERTIFICATE, HOST, PASSWORD, USERNAME

MODULE = "custom_components.openwb2.aiomqtt_connection"
NOT_AUTHORIZED = ReasonCode(PacketTypes.CONNACK, "Not authorized")
PLAIN = ConnectionSettings(
    host=HOST, port=1883, encryption=Encryption.NONE, prefix="openWB"
)


class FakeClient:
    """Stands in for aiomqtt.Client. The tests control what happens."""

    def __init__(self, library: FakeLibrary, options: dict[str, Any]) -> None:
        """Remember the options."""
        self.library = library
        self.options = options
        self.queue: asyncio.Queue[aiomqtt.Message | Exception] = asyncio.Queue()
        self.subscribed: list[tuple[str, int]] = []
        self.unsubscribed: list[str] = []
        self.published: list[tuple[str, str]] = []
        self.closed = False

    async def __aenter__(self) -> Self:
        """Connect or fail, as the test wants it."""
        await self.library.gate.wait()
        if self.library.errors:
            raise self.library.errors.pop(0)
        self.library.connected.append(self)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Disconnect."""
        self.closed = True
        if self.library.close_error:
            raise self.library.close_error
        # Like the real one, whose messages end when it is disconnected
        self.lose()

    @property
    def messages(self) -> AsyncIterator[aiomqtt.Message]:
        """Return what the test sends."""
        return self._messages()

    async def _messages(self) -> AsyncIterator[aiomqtt.Message]:
        while True:
            item = await self.queue.get()
            if isinstance(item, Exception):
                raise item
            yield item

    async def subscribe(self, topics: list[tuple[str, int]]) -> None:
        """Remember the subscriptions."""
        if self.library.subscribe_errors:
            raise self.library.subscribe_errors.pop(0)
        self.subscribed += topics

    async def unsubscribe(self, topics: list[str]) -> None:
        """Remember what was unsubscribed."""
        self.unsubscribed += topics

    async def publish_checked(self, topic: str, payload: str) -> int:
        """Remember what was published."""
        if self.library.publish_error:
            raise self.library.publish_error
        self.published.append((topic, payload))
        return self.library.reason

    def send(self, topic: str, payload: bytes, *, retain: bool = False) -> None:
        """Let a message arrive."""
        self.queue.put_nowait(aiomqtt.Message(topic, payload, 0, retain, 1, None))

    def lose(self) -> None:
        """End the connection."""
        self.queue.put_nowait(aiomqtt.MqttError("Disconnected"))


class FakeLibrary:
    """Creates the clients and decides whether they can connect."""

    def __init__(self) -> None:
        """Let every attempt succeed."""
        self.gate = asyncio.Event()
        self.gate.set()
        self.errors: list[Exception] = []
        self.subscribe_errors: list[Exception] = []
        self.close_error: Exception | None = None
        self.publish_error: Exception | None = None
        self.reason = 0
        self.connected: list[FakeClient] = []
        self.delays: list[float] = []

    def client(self, host: str, port: int, **options: Any) -> FakeClient:  # noqa: ANN401 - passed on
        """Stand in for the constructor of the client."""
        return FakeClient(self, {"host": host, "port": port, **options})


def is_connected(connection: AiomqttConnection) -> bool:
    """Return the state."""
    return connection.connected


async def settle() -> None:
    """Let all tasks run until they wait for something."""
    for _ in range(200):
        await REAL_SLEEP(0)


REAL_SLEEP = asyncio.sleep


@pytest.fixture
async def library() -> AsyncIterator[FakeLibrary]:
    """Replace the MQTT library and the waiting between attempts."""
    fake = FakeLibrary()

    async def sleep(delay: float) -> None:
        fake.delays.append(delay)
        await REAL_SLEEP(0)

    with (
        patch(f"{MODULE}.Client", fake.client),
        patch(f"{MODULE}.asyncio.sleep", sleep),
    ):
        yield fake


@pytest.fixture
def fetch() -> Iterator[AsyncMock]:
    """Replace the look at the certificate."""
    with patch(f"{MODULE}.async_fetch_certificate") as mock:
        mock.return_value = CERTIFICATE
        yield mock


async def test_messages_and_publishing(library: FakeLibrary) -> None:
    """Topics are relative to the prefix, commands use QoS 1 without retain."""
    connection = AiomqttConnection(PLAIN)
    messages: list[Message] = []
    unsubscribe = connection.subscribe("system/+", messages.append)
    await connection.connect()
    assert is_connected(connection)
    await settle()
    (client,) = library.connected
    assert client.options["host"] == HOST
    assert client.options["tls_context"] is None
    assert client.subscribed == [("openWB/system/+", 0)]

    client.send("openWB/system/time", b"1", retain=True)
    client.send("openWB/system/broken", b"\xff")
    client.send("openWB/system/version", b"2")
    await settle()
    assert messages == [
        Message("system/time", "1", retain=True),
        Message("system/version", "2", retain=False),
    ]

    await connection.publish("set/chargepoint/2/set/manual_lock", "true")
    assert client.published == [("openWB/set/chargepoint/2/set/manual_lock", "true")]
    library.publish_error = aiomqtt.MqttError("no answer")
    with pytest.raises(CannotConnectError):
        await connection.publish("set/chargepoint/2/set/manual_lock", "true")

    unsubscribe()
    await settle()
    assert client.unsubscribed == ["openWB/system/+"]

    await connection.disconnect()
    assert client.closed
    assert not is_connected(connection)
    with pytest.raises(CannotConnectError):
        await connection.publish("set/chargepoint/2/set/manual_lock", "true")
    await connection.disconnect()


async def test_disconnect_at_once(library: FakeLibrary) -> None:
    """The connection is closed even if nothing happened in between."""
    connection = AiomqttConnection(PLAIN)
    await connection.connect()
    await connection.disconnect()
    assert library.connected[0].closed
    assert not is_connected(connection)


async def test_reconnect(
    library: FakeLibrary, caplog: pytest.LogCaptureFixture
) -> None:
    """The connection comes back by itself, with everything that was subscribed."""
    caplog.set_level(logging.INFO)
    connection = AiomqttConnection(PLAIN)
    states: list[bool] = []
    connection.add_state_listener(lambda connected, error: states.append(connected))
    connection.subscribe("system/time", lambda message: None)
    await connection.connect()
    await settle()
    library.errors = [aiomqtt.MqttError("no route")] * 8
    library.close_error = aiomqtt.MqttError("already closed")
    library.connected[0].lose()
    await settle()

    assert states == [True, False, True]
    assert library.delays == [1, 2, 4, 8, 16, 32, 60, 60, 60]
    assert library.connected[0].closed
    assert library.connected[1].subscribed == [("openWB/system/time", 0)]
    assert [record.message for record in caplog.records if record.levelno > 10] == [
        "Connection to openWB lost, trying to restore it",
        "Connection to openWB restored",
    ]
    await connection.disconnect()


async def test_lost_while_subscribing(library: FakeLibrary) -> None:
    """The reason of the loss is picked up, or asyncio would log an error."""
    connection = AiomqttConnection(PLAIN)
    connection.subscribe("system/time", lambda message: None)
    library.subscribe_errors = [aiomqtt.MqttError("no answer")]
    await connection.connect()
    await settle()
    lost, restored = library.connected
    assert lost.closed
    assert lost.queue.empty()
    assert restored.subscribed == [("openWB/system/time", 0)]
    await connection.disconnect()


async def test_refused_while_reconnecting(library: FakeLibrary) -> None:
    """Listeners learn why the broker refuses, and attempts become rare."""
    connection = AiomqttConnection(PLAIN)
    states: list[tuple[bool, OpenWBConnectionError | None]] = []
    connection.add_state_listener(lambda *state: states.append(state))
    await connection.connect()
    await settle()
    library.errors = [aiomqtt.MqttCodeError(NOT_AUTHORIZED)]
    library.connected[0].lose()
    await settle()

    assert [connected for connected, _error in states] == [True, False, False, True]
    assert isinstance(states[2][1], InvalidAuthError)
    assert library.delays == [1, 60]
    await connection.disconnect()


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (aiomqtt.MqttError("no route"), CannotConnectError),
        (aiomqtt.MqttCodeError(NOT_AUTHORIZED), InvalidAuthError),
        (
            aiomqtt.MqttCodeError(ReasonCode(PacketTypes.CONNACK, "Server busy")),
            CannotConnectError,
        ),
    ],
)
async def test_first_attempt_fails(
    library: FakeLibrary, error: Exception, expected: type[Exception]
) -> None:
    """The first attempt reports its error and leaves nothing running."""
    library.errors = [error]
    connection = AiomqttConnection(PLAIN)
    with pytest.raises(expected):
        await connection.connect()
    assert not is_connected(connection)
    assert library.connected == []


@pytest.mark.parametrize("encryption", Encryption)
@pytest.mark.parametrize("host", ["", "wall..box", "x" * 64])
async def test_impossible_host(
    monkeypatch: pytest.MonkeyPatch, host: str, encryption: Encryption
) -> None:
    """The real library has no error of its own for such a name."""
    # Like the real one, which is not available in tests
    monkeypatch.setattr("socket.getaddrinfo", lambda host, *_: host.encode("idna"))
    certificate, _key = create_certificate()
    settings = ConnectionSettings(
        host=host,
        port=8883,
        encryption=encryption,
        prefix="openWB",
        certificate=certificate,
    )
    connection = AiomqttConnection(settings)
    with pytest.raises(CannotConnectError):
        await connection.connect()
    assert not is_connected(connection)


async def test_pinned_certificate(library: FakeLibrary, fetch: AsyncMock) -> None:
    """If TLS fails, the certificate tells whether it is another one."""
    certificate, _key = create_certificate()
    settings = ConnectionSettings(
        host=HOST,
        port=8883,
        encryption=Encryption.PINNED,
        prefix="openWB",
        username=USERNAME,
        password=PASSWORD,
        certificate=certificate,
    )
    connection = AiomqttConnection(settings)
    library.errors = [aiomqtt.MqttError("TLS")] * 3

    with pytest.raises(CertificateChangedError) as changed:
        await connection.connect()
    assert changed.value.certificate == CERTIFICATE

    fetch.return_value = certificate
    with pytest.raises(CannotConnectError):
        await connection.connect()

    fetch.side_effect = CannotConnectError
    with pytest.raises(CannotConnectError):
        await connection.connect()

    await connection.connect()
    options = library.connected[0].options
    assert options["tls_context"].check_hostname is False
    assert options["username"] == USERNAME
    assert options["password"] == PASSWORD
    await connection.disconnect()


async def test_verified_certificate(library: FakeLibrary) -> None:
    """The usual checks include the host name."""
    settings = ConnectionSettings(
        host=HOST, port=8883, encryption=Encryption.VERIFIED, prefix="openWB"
    )
    connection = AiomqttConnection(settings)
    await connection.connect()
    assert library.connected[0].options["tls_context"].check_hostname is True
    await connection.disconnect()


async def test_no_stored_certificate(library: FakeLibrary) -> None:
    """Without a certificate there is no connection, encrypted or not."""
    settings = ConnectionSettings(
        host=HOST, port=8883, encryption=Encryption.PINNED, prefix="openWB"
    )
    with pytest.raises(CannotConnectError):
        await AiomqttConnection(settings).connect()
    assert library.connected == []


@pytest.mark.parametrize("errors", [[], [aiomqtt.MqttError("no route")]])
async def test_cancelled_while_connecting(
    library: FakeLibrary, errors: list[Exception]
) -> None:
    """An attempt that ends too late does not leave a connection open."""
    library.gate.clear()
    library.errors = errors
    attempt = asyncio.create_task(AiomqttConnection(PLAIN).connect())
    await settle()
    attempt.cancel()
    await settle()
    assert not attempt.done()
    library.gate.set()
    await settle()
    assert attempt.cancelled()
    assert all(client.closed for client in library.connected)


def test_library_is_quiet() -> None:
    """The library would log every lost connection as an error."""
    assert not logging.getLogger(f"{aiomqtt_connection.__name__}.library").isEnabledFor(
        logging.ERROR
    )

"""Test the real MQTT library against a tiny broker in this process.

The integration relies on details of the library that it does not promise. If a new
version fails here, look at ``Client`` in ``aiomqtt_connection.py``.
"""

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from unittest.mock import patch

import pytest

from custom_components.openwb2.aiomqtt_connection import AiomqttConnection
from custom_components.openwb2.connection import (
    CannotConnectError,
    ConnectionSettings,
    Encryption,
    InvalidAuthError,
    NotAuthorizedError,
)

pytestmark = pytest.mark.usefixtures("socket_enabled")

MODULE = "custom_components.openwb2.aiomqtt_connection"
LOCK = "set/chargepoint/2/set/manual_lock"
V311, V5 = 4, 5
CONNACK, PUBACK = 2, 4
SUCCESS, NO_SUBSCRIBERS, OTHER_REASON, REFUSED = 0x00, 0x10, 0x83, 0x87


@dataclass
class TinyBroker:
    """Answers just what a test wants. It knows only short packets."""

    # Answer to CONNECT for each version of MQTT, None: hang up without a word
    logins: dict[int, int | None] = field(
        default_factory=lambda: {V5: SUCCESS, V311: SUCCESS}
    )
    # Answers to messages, one after the other, None: no answer yet
    reasons: list[int | None] = field(default_factory=list)
    versions: list[int] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)
    port: int = 0

    async def serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Serve one client."""
        late: list[bytes] = []
        try:
            while True:
                kind, length = await reader.readexactly(2)
                packet = await reader.readexactly(length)
                match kind >> 4:
                    case 1:  # CONNECT
                        version = packet[6]
                        self.versions.append(version)
                        answer = self.logins[version]
                        if answer is None:
                            return
                        properties = b"\0" if version == V5 and answer != 1 else b""
                        body = bytes((0, answer)) + properties
                        writer.write(bytes((CONNACK << 4, len(body))) + body)
                    case 3:  # PUBLISH
                        size = int.from_bytes(packet[:2])
                        # QoS 1 and not to be retained
                        assert kind & 0x0F == 0b0010
                        self.topics.append(packet[2 : 2 + size].decode())
                        number = packet[2 + size : 4 + size]
                        reason = self.reasons.pop(0) if self.reasons else SUCCESS
                        if reason is None:
                            late.append(bytes((PUBACK << 4, 3)) + number + b"\x87")
                            continue
                        for answer_later in late:
                            writer.write(answer_later)
                        late.clear()
                        if self.versions[-1] == V311:
                            writer.write(bytes((PUBACK << 4, 2)) + number)
                        else:
                            writer.write(
                                bytes((PUBACK << 4, 3)) + number + bytes((reason,))
                            )
                    case 14:  # DISCONNECT
                        return
        except asyncio.IncompleteReadError:
            pass
        finally:
            writer.close()


@asynccontextmanager
async def running(broker: TinyBroker) -> AsyncIterator[AiomqttConnection]:
    """Run the broker and return a connection to it, not connected yet."""
    server = await asyncio.start_server(broker.serve, "127.0.0.1", 0)
    broker.port = server.sockets[0].getsockname()[1]
    connection = AiomqttConnection(
        ConnectionSettings(
            host="127.0.0.1",
            port=broker.port,
            encryption=Encryption.NONE,
            prefix="openWB",
        )
    )
    try:
        yield connection
    finally:
        await connection.disconnect()
        server.close()


@pytest.fixture(autouse=True)
def impatient() -> Iterator[None]:
    """Do not wait long for an answer that never comes."""
    with patch(f"{MODULE}.TIMEOUT", 0.3):
        yield


async def test_refused_message() -> None:
    """The broker's refusal gets through, and only for the message it means."""
    broker = TinyBroker(reasons=[SUCCESS, REFUSED, SUCCESS])
    async with running(broker) as connection:
        await connection.connect()
        assert connection.mqtt_version == "5"
        await connection.publish(LOCK, "true")
        with pytest.raises(NotAuthorizedError):
            await connection.publish(LOCK, "true")
        await connection.publish(LOCK, "true")
        assert connection.connected
    assert broker.topics == [f"openWB/{LOCK}"] * 3


async def test_messages_at_the_same_time() -> None:
    """Each one gets its own answer."""
    broker = TinyBroker(reasons=[SUCCESS, REFUSED, SUCCESS, REFUSED])
    async with running(broker) as connection:
        await connection.connect()
        results = await asyncio.gather(
            *(connection.publish(LOCK, "true") for _ in range(4)),
            return_exceptions=True,
        )
    assert [type(result) for result in results] == [
        type(None),
        NotAuthorizedError,
        type(None),
        NotAuthorizedError,
    ]


async def test_late_answer() -> None:
    """A refusal that comes too late is not taken for another message's answer."""
    broker = TinyBroker(reasons=[None, SUCCESS])
    async with running(broker) as connection:
        await connection.connect()
        with pytest.raises(CannotConnectError):
            await connection.publish(LOCK, "true")
        await connection.publish(LOCK, "true")


@pytest.mark.parametrize("reason", [NO_SUBSCRIBERS, OTHER_REASON])
async def test_other_reasons(reason: int) -> None:
    """Nothing else is taken for a missing right."""
    async with running(TinyBroker(reasons=[reason])) as connection:
        await connection.connect()
        await connection.publish(LOCK, "true")


# 1 is how a broker for MQTT 3 says that it does not know the version.
@pytest.mark.parametrize("answer", [1, 0x84, None])
async def test_older_broker(answer: int | None) -> None:
    """A broker without MQTT 5 is used with 3.1.1, which reports no refusal."""
    broker = TinyBroker(logins={V5: answer, V311: SUCCESS}, reasons=[REFUSED])
    async with running(broker) as connection:
        await connection.connect()
        assert connection.mqtt_version == "3.1.1"
        await connection.publish(LOCK, "true")
    assert broker.versions == [V5, V311]


@pytest.mark.parametrize(
    ("logins", "versions"),
    [
        ({V5: 0x86}, [V5]),
        ({V5: 0x87}, [V5]),
        ({V5: 1, V311: 4}, [V5, V311]),
        ({V5: 1, V311: 5}, [V5, V311]),
    ],
)
async def test_refused_login(
    logins: dict[int, int | None], versions: list[int]
) -> None:
    """A wrong login is recognised with both versions, and not tried again."""
    broker = TinyBroker(logins=logins)
    async with running(broker) as connection:
        with pytest.raises(InvalidAuthError):
            await connection.connect()
    assert broker.versions == versions


async def test_no_broker() -> None:
    """Without anyone who answers, there is no second attempt."""
    async with running(TinyBroker()) as connection:
        pass
    with (
        patch.object(connection, "_attempt", wraps=connection._attempt) as attempt,
        pytest.raises(CannotConnectError),
    ):
        await connection.connect()
    assert attempt.call_count == 1


async def test_silent_broker() -> None:
    """If nobody answers with either version, it is just not reachable."""
    broker = TinyBroker(logins={V5: None, V311: None})
    async with running(broker) as connection:
        with pytest.raises(CannotConnectError):
            await connection.connect()
    assert broker.versions == [V5, V311]

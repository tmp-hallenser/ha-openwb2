"""Test the live search for updates with fakes. It never runs against a real openWB."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.openwb2.aiomqtt_connection import AiomqttConnection
from custom_components.openwb2.commands import FETCH_VERSIONS, UPDATE
from custom_components.openwb2.connection import ConnectionSettings, Encryption
from dev.openwb import SimulatedOpenWB
from scripts import live_update_search
from scripts.live_update_search import FAILED, OK, REFUSED, SearchOnlyConnection, search

from .fake import CERTIFICATE, HOST, FakeBroker, FakeConnection

SETTINGS = ConnectionSettings(
    host=HOST,
    port=8883,
    encryption=Encryption.PINNED,
    prefix="openWB",
    certificate=CERTIFICATE,
)
SENT = [(f"openWB/{FETCH_VERSIONS.topic}", FETCH_VERSIONS.payload)]


async def run(
    broker: FakeBroker, openwb: SimulatedOpenWB, *, running: bool = True
) -> tuple[int, str]:
    """Search while openWB sends the time, or not."""
    task = asyncio.create_task(search(FakeConnection(broker, SETTINGS), 0.05, 0.05))
    await asyncio.sleep(0.01)
    if running:
        openwb.tick()
    return await task


@pytest.mark.parametrize(
    ("version", "expected"), [(None, "up to date"), ("2.5.0", "another one")]
)
async def test_search(
    broker: FakeBroker, openwb: SimulatedOpenWB, version: str | None, expected: str
) -> None:
    """Exactly one command is sent, and nothing is installed."""
    if version:
        openwb.release(version)
    code, text = await run(broker, openwb)
    assert code == OK
    assert expected in text
    assert broker.published == SENT
    assert broker.connections == []


@pytest.mark.parametrize("problem", ["no time", "booting", "updating"])
async def test_not_running(
    broker: FakeBroker, openwb: SimulatedOpenWB, problem: str
) -> None:
    """Nothing is sent to an openWB that is busy or switched off."""
    if problem == "updating":
        openwb._set("system/update_in_progress", True)
    openwb.tick()
    if problem == "booting":
        openwb._set("system/boot_done", False)
    code, _ = await run(broker, openwb, running=problem == "updating")
    assert code == REFUSED
    assert broker.published == []


async def test_no_answer(broker: FakeBroker, openwb: SimulatedOpenWB) -> None:
    """What was stored before is not an answer."""
    broker.on_publish = lambda topic, payload: None
    code, text = await run(broker, openwb)
    assert code == FAILED
    assert text.startswith("NOT CONFIRMED")


async def test_missing_right(broker: FakeBroker, openwb: SimulatedOpenWB) -> None:
    """A refusal by the broker is told."""
    broker.refused = [FETCH_VERSIONS.topic]
    code, text = await run(broker, openwb)
    assert code == FAILED
    assert text.startswith("NOT ALLOWED")


async def test_sends_nothing_else() -> None:
    """Not even an update can be sent by accident."""
    connection = SearchOnlyConnection(SETTINGS)
    with patch.object(AiomqttConnection, "_publish", AsyncMock()) as publish:
        with pytest.raises(PermissionError):
            await connection.publish(UPDATE.topic, UPDATE.payload)
        publish.assert_not_called()
        await connection.publish(FETCH_VERSIONS.topic, FETCH_VERSIONS.payload)
        publish.assert_called_once_with(FETCH_VERSIONS.topic, FETCH_VERSIONS.payload)


def test_needs_agreement(capsys: pytest.CaptureFixture[str]) -> None:
    """Without the owner's agreement, nothing happens."""
    with patch.object(live_update_search, "run") as run_:
        assert live_update_search.main([]) == REFUSED
    run_.assert_not_called()
    assert "Refused" in capsys.readouterr().err


def test_errors_say_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    """The text of an error could contain the address."""
    with (
        patch.object(live_update_search, "run", side_effect=OSError(f"{HOST} refused")),
        patch("logging.disable"),
    ):
        assert live_update_search.main(["--i-have-the-owners-agreement"]) == FAILED
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "The search failed: OSError\n"

"""Test the live discovery check with fakes. It never runs against a real openWB."""

from pathlib import Path
from unittest.mock import patch

import pytest

from dev.openwb import MAC_ADDRESS, SERIAL_NUMBER, SimulatedOpenWB
from scripts import live_discovery

from .fake import HOST, FakeBroker


async def test_openwb(openwb: SimulatedOpenWB, broker: FakeBroker) -> None:
    """An openWB is offered. Nothing private is printed and no login is sent."""
    text = await live_discovery.check(HOST)
    assert text == "Offered: an openWB 2.4.0 answers, with encryption."
    for secret in (HOST, SERIAL_NUMBER, MAC_ADDRESS):
        assert secret not in text
    assert {settings.username for settings in broker.logins} == {None}
    assert broker.published == []


async def test_other_device(broker: FakeBroker) -> None:
    """A device without a broker is not offered, whatever its name is."""
    broker.online = False
    assert (await live_discovery.check(HOST)).startswith("Not offered")
    assert broker.logins == []


@pytest.mark.parametrize(
    ("arguments", "expected"), [([], HOST), (["--host", "192.0.2.9"], "192.0.2.9")]
)
def test_address(tmp_path: Path, arguments: list[str], expected: str) -> None:
    """Without an address, it is that of the user's openWB."""
    file = tmp_path / "example"
    file.write_text(f"OPENWB_HOST={HOST}\n")
    with (
        patch("sys.argv", ["live_discovery.py", *arguments]),
        patch.object(live_discovery, "ENV_FILE", file),
        patch.object(live_discovery, "check", return_value="text") as check,
        patch("logging.disable"),
    ):
        assert live_discovery.main() == 0
    check.assert_called_once_with(expected)


def test_errors_say_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    """The text of an error could contain the address."""
    with (
        patch("sys.argv", ["live_discovery.py", "--host", HOST]),
        patch.object(live_discovery, "check", side_effect=OSError(f"{HOST} refused")),
        patch("logging.disable"),
    ):
        assert live_discovery.main() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "The check failed: OSError\n"

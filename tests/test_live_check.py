"""Test the live check with fakes. It never runs against a real openWB here."""

from pathlib import Path
import re
from unittest.mock import patch

import pytest

from dev.openwb import MAC_ADDRESS, SERIAL_NUMBER, SimulatedOpenWB
from scripts import live_check

from .fake import HOST, PASSWORD, USERNAME, FakeBroker, FakeConnection

SPEC = Path(__file__).parent.parent / "SPEC.md"


@pytest.fixture
def login(tmp_path: Path) -> Path:
    """Write a file with a made-up login."""
    file = tmp_path / "example"
    file.write_text(
        "# comment\n\n"
        f"OPENWB_HOST={HOST}\n"
        "OPENWB_PORT=8883\n"
        f"OPENWB_USERNAME='{USERNAME}'\n"
        f"OPENWB_PASSWORD={PASSWORD}\n"
    )
    return file


def test_topics_are_those_of_the_specification() -> None:
    """Every topic that SPEC.md writes out completely is in the list, and used."""
    text = SPEC.read_text(encoding="utf-8")
    start, end = text.index("\n## 5."), text.index("\n## 8.")
    named = {
        re.sub("<(id|area)>", "+", topic)
        for topic in re.findall(r"`openWB/([\w/<>+]+)`", text[start:end])
        if not topic.startswith("set/") and not topic.endswith("/")
    }
    assert named
    assert named <= set(live_check.TOPICS)
    assert not any("#" in topic for topic in live_check.TOPICS)


async def test_report(broker: FakeBroker, login: Path) -> None:
    """Only patterns and their presence are reported, nothing is written."""
    broker.accounts = {USERNAME: PASSWORD}
    openwb = SimulatedOpenWB(broker.publish, missing=["bat/#"])
    broker.on_publish = openwb.write
    with patch.object(live_check, "async_fetch_certificate", broker.fetch_certificate):
        text = await live_check.check(
            login, 0.05, lambda settings: FakeConnection(broker, settings)
        )
    lines = text.splitlines()
    assert "present  openWB/chargepoint/<id>/get/power" in lines
    assert "missing  openWB/bat/<id>/get/soc" in lines
    missing = [line for line in lines if line.startswith("missing")]
    # The I/O device of the simulated openWB has no analogue output, as the real one.
    assert "missing  openWB/io/states/<id>/get/analog_output" in missing
    assert len(missing) == 1 + sum(t.startswith("bat/") for t in live_check.TOPICS)
    pattern = r"(present|missing)  openWB/[a-z_/<>]+|\d+ of \d+ topics present"
    assert all(re.fullmatch(pattern, line) for line in lines)
    for secret in (HOST, USERNAME, PASSWORD, SERIAL_NUMBER, MAC_ADDRESS, "Example"):
        assert secret not in text
    assert broker.published == []
    assert broker.connections == []


async def test_never_writes(broker: FakeBroker, login: Path) -> None:
    """The connection of the check cannot publish."""
    with patch.object(live_check, "async_fetch_certificate", broker.fetch_certificate):
        settings = await live_check.find_settings(live_check.load_login(login))
    with pytest.raises(PermissionError):
        await live_check.ReadOnlyConnection(settings).publish(
            "set/chargepoint/2/set/manual_lock", "true"
        )


def test_quotation_mark_in_password(tmp_path: Path) -> None:
    """A password may contain a single quotation mark."""
    file = tmp_path / "example"
    file.write_text("OPENWB_PASSWORD=it's\n")
    assert live_check.load_login(file) == {"OPENWB_PASSWORD": "it's"}


def test_errors_say_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    """The text of an error could contain the address."""
    with (
        patch("sys.argv", ["live_check.py"]),
        patch.object(live_check, "check", side_effect=OSError(f"{HOST} refused")),
        patch("logging.disable"),
    ):
        assert live_check.main() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "The check failed: OSError\n"

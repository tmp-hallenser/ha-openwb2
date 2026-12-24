"""Test the comparison of our topics with what openWB forwards."""

import io
from unittest.mock import patch
from urllib.error import URLError

import pytest

from scripts import check_topics
from scripts.check_topics import FAILED, MISSING, OK, find_missing

READ = ("system/time", "example/+/get/power")
WRITTEN = ("set/example/+/config",)
# Made up, in the format of a Mosquitto bridge
FORWARDED = """
listener 1234 localhost
connection example
# topic openWB/comment/# both 2
topic openWB/system/time out 2
topic openWB/example/+/get/# out 2
  topic   openWB/set/#   both 2
topic openWB/set/other in
topic openWB/default
"""


def check(text: str) -> list[str]:
    """Compare the made-up topics with a list."""
    return find_missing(text, READ, WRITTEN)


def test_everything_is_forwarded() -> None:
    """Wildcards, spaces and other lines do not disturb."""
    assert check(FORWARDED) == []


@pytest.mark.parametrize(
    ("old", "new", "missing"),
    [
        ("openWB/system/time out", "openWB/system/clock out", ["openWB/system/time"]),
        ("openWB/system/time out", "openWB/system/time in", ["openWB/system/time"]),
        # Only one chargepoint is not enough.
        ("example/+/get/#", "example/1/get/#", ["openWB/example/+/get/power"]),
        ("example/+/get/#", "example/+/get", ["openWB/example/+/get/power"]),
        ("both 2\ntopic", "out 2\ntopic", ["openWB/set/example/+/config"]),
    ],
)
def test_missing_topics(old: str, new: str, missing: list[str]) -> None:
    """A topic that is renamed or goes in the wrong direction is found."""
    start, _, end = FORWARDED.rpartition(old)
    assert end
    assert check(f"{start}{new}{end}") == missing


@pytest.mark.parametrize(
    "text",
    [
        "",
        "listener 1234",
        "topic",
        "topic openWB/# sideways 2",
        "topic # both 2 local/ openWB/",
    ],
)
def test_unknown_format(text: str) -> None:
    """If the list looks different, nobody may believe that all is well."""
    with pytest.raises(ValueError, match="format"):
        check(text)


def test_command_line(capsys: pytest.CaptureFixture[str]) -> None:
    """The exit code tells a missing topic from a list that is not there."""
    with patch.object(check_topics, "urlopen") as fetch:
        fetch.return_value = io.BytesIO(b"topic openWB/# both 2\n")
        assert check_topics.main() == OK
        assert "topics are forwarded" in capsys.readouterr().out
        assert fetch.call_args.args[0].startswith("https://")

        fetch.return_value = io.BytesIO(b"topic openWB/# out 2\n")
        assert check_topics.main() == MISSING
        output = capsys.readouterr().out.splitlines()
        assert "NOT FORWARDED  openWB/set/chargepoint/+/set/manual_lock" in output
        assert not any("openWB/system" in line for line in output)

        fetch.return_value = io.BytesIO(b"<html>")
        assert check_topics.main() == FAILED
        fetch.side_effect = URLError("no route")
        assert check_topics.main() == FAILED
        assert "no route" in capsys.readouterr().err

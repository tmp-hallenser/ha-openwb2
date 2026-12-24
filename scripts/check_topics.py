"""Check that openWB still forwards all topics that the integration uses.

    .venv/bin/python scripts/check_topics.py

openWB has an internal broker and forwards only a fixed list of topics to the
outside and back (SPEC.md, section 12). The script fetches the current list from
openWB's public repository and compares it with our topics. It sends nothing and
connects to no openWB. A workflow runs it every week.
"""

from collections.abc import Iterable
from pathlib import Path
import sys
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).parent.parent))

from custom_components.openwb2.commands import (
    COMMANDS,
)
from custom_components.openwb2.connection import (
    topic_matches,
)
from scripts.live_check import TOPICS

URL = (
    "https://raw.githubusercontent.com/openWB/core/master/"
    "data/config/mosquitto/local/openwb_local.conf"
)
TIMEOUT = 30

# Exit codes
OK, MISSING, FAILED = range(3)


def parse(text: str) -> tuple[list[str], list[str]]:
    """Return what is forwarded to the outside and what is accepted from there.

    A line has the form ``topic <pattern> [out|in|both [<QoS>]]``.
    """
    outgoing: list[str] = []
    incoming: list[str] = []
    for line in text.splitlines():
        match line.split():
            case ["topic", pattern]:
                outgoing.append(pattern)
            case ["topic", pattern, ("out" | "in" | "both") as direction, *rest] if (
                len(rest) <= 1
            ):
                if direction != "in":
                    outgoing.append(pattern)
                if direction != "out":
                    incoming.append(pattern)
            case ["topic", *_]:
                raise ValueError(f"The format of a line is not known: {line}")
    if not outgoing:
        raise ValueError("The format of the list is not known, it has no topics")
    return outgoing, incoming


def find_missing(text: str, read: Iterable[str], written: Iterable[str]) -> list[str]:
    """Return the topics that do not get through. "+" stands for any ID."""
    outgoing, incoming = parse(text)
    return [
        f"openWB/{topic}"
        for topics, forwarded in ((read, outgoing), (written, incoming))
        for topic in topics
        if not any(topic_matches(pattern, f"openWB/{topic}") for pattern in forwarded)
    ]


def main() -> int:
    """Compare all topics and return the exit code."""
    written = [command.topic.replace("<id>", "+") for command in COMMANDS]
    try:
        with urlopen(URL, timeout=TIMEOUT) as answer:
            text = answer.read().decode()
        missing = find_missing(text, TOPICS, written)
    except (OSError, ValueError) as err:
        print(f"The list could not be checked: {err}", file=sys.stderr)
        return FAILED
    for topic in missing:
        print(f"NOT FORWARDED  {topic}")
    count = len(TOPICS) + len(written)
    print(f"{count - len(missing)} of {count} topics are forwarded")
    return MISSING if missing else OK


if __name__ == "__main__":
    sys.exit(main())

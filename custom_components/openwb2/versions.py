"""Versions of openWB's software, as openWB describes them (SPEC.md, section 7.11).

Two facts decide whether there is an update: the installed commit and the newest one
of the chosen channel. Version numbers are only names for them, because development
branches have none and not every user may read the list of versions.
"""

from collections.abc import Iterable
from datetime import datetime
import re
from typing import Final

# The channels whose versions are numbered. All others are branches, of which openWB
# always installs the last commit.
_CHANNELS: Final = {
    "Release": re.compile(r"(\d+)\.(\d+)\.(\d+)(?:-(Patch)\.(\d+))?", re.ASCII),
    "Beta": re.compile(
        r"(\d+)\.(\d+)\.(\d+)(?:-(Patch|Beta|RC)\.(\d+))?", re.ASCII | re.IGNORECASE
    ),
}
# A version without a suffix comes after its betas and before its patches.
_SUFFIXES: Final = {"beta": 0, "rc": 1, "": 2, "patch": 3}

# For example 2026-12-02 15:36:29 +0100 [abc123def]
_COMMIT: Final = re.compile(
    r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) ([+-]\d{4}) \[([0-9a-f]{4,40})\]", re.ASCII
)

type _Key = tuple[int, int, int, int, int]


def commit(content: object) -> str | None:
    """Return a commit as openWB writes it, None if it is something else."""
    if isinstance(content, str) and _COMMIT.fullmatch(content):
        return content
    return None


def commit_date(text: str) -> str:
    """Return when a commit was made, in its own time zone."""
    match = _COMMIT.fullmatch(text)
    return match[1] if match else ""


def is_same_commit(first: str, second: str) -> bool:
    """Compare two commits. openWB shortens their numbers, and not always equally."""
    numbers = [
        match[3] for text in (first, second) if (match := _COMMIT.fullmatch(text))
    ]
    return len(numbers) == 2 and (
        numbers[0].startswith(numbers[1]) or numbers[1].startswith(numbers[0])
    )


def is_older_commit(text: str, other: str) -> bool:
    """Return whether a commit was certainly made before another one."""
    first, second = _commit_time(text), _commit_time(other)
    return first is not None and second is not None and first < second


def _commit_time(text: str) -> datetime | None:
    if (match := _COMMIT.fullmatch(text)) is None:
        return None
    try:
        return datetime.strptime(match[1] + match[2], "%Y-%m-%d %H:%M:%S%z")
    except ValueError:
        return None


def _key(version: str, channel: str = "Beta") -> _Key | None:
    match = _CHANNELS[channel].fullmatch(version)
    if match is None:
        return None
    major, minor, patch, suffix, number = match.groups()
    order = _SUFFIXES[(suffix or "").lower()]
    return int(major), int(minor), int(patch), order, int(number or 0)


def is_older(version: str, other: str) -> bool:
    """Return whether a version is certainly older than another one."""
    first, second = _key(version), _key(other)
    return first is not None and second is not None and first < second


def newest_version(channel: str, versions: Iterable[str]) -> str | None:
    """Return the version that openWB would install, None if there is no number."""
    if channel not in _CHANNELS:
        return None
    keys = {v: key for v in versions if (key := _key(v, channel)) is not None}
    return max(keys, key=keys.__getitem__, default=None)

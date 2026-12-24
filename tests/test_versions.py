"""Test comparing versions and commits of openWB."""

import random

import pytest

from custom_components.openwb2.versions import (
    commit,
    commit_date,
    is_older,
    is_older_commit,
    is_same_commit,
    newest_version,
)

# As openWB orders them
BETA = [
    "2.4.0-Beta.2",
    "2.4.0-Beta.10",
    "2.4.0-RC.1",
    "2.4.0-rc.2",
    "2.4.0",
    "2.4.0-Patch.1",
    "2.4.0-Patch.12",
    "2.4.1-Beta.1",
    "2.10.0-Beta.1",
    "2.10.0",
    "10.0.0-RC.1",
]
OTHER = ["*HEAD*", "", "2.99", "v2.99.0", "2.99.0-Alpha.1", "2.99.0-Beta", "99.0.0 x"]


def test_order() -> None:
    """Every version is older than all that follow."""
    for index, version in enumerate(BETA):
        assert not is_older(version, version)
        for later in BETA[index + 1 :]:
            assert is_older(version, later)
            assert not is_older(later, version)
    for other in OTHER:
        assert not is_older(other, BETA[0])
        assert not is_older(BETA[0], other)


@pytest.mark.parametrize("count", range(1, len(BETA) + 1))
def test_newest(count: int) -> None:
    """The order of the list does not matter, nor do texts that are no version."""
    versions = [*BETA[:count], *OTHER]
    random.Random(count).shuffle(versions)  # noqa: S311 - only another order
    assert newest_version("Beta", versions) == BETA[count - 1]


def test_channels() -> None:
    """Betas are not offered to those who want releases; branches have no number."""
    assert newest_version("Release", BETA) == "2.10.0"
    assert newest_version("Release", ["2.4.0-Beta.1"]) is None
    assert newest_version("master", BETA) is None
    assert newest_version("Beta", []) is None


def test_commits() -> None:
    """Commits are the same if one number is the beginning of the other."""
    first = "2026-12-02 15:36:29 +0100 [abc123def]"
    longer = "2026-12-02 15:36:29 +0100 [abc123def01]"
    other = "2026-12-02 15:36:29 +0100 [abc123dee]"
    assert commit(first) == first
    assert commit_date(first) == "2026-12-02 15:36:29"
    assert is_same_commit(first, first)
    assert is_same_commit(first, longer)
    assert is_same_commit(longer, first)
    assert not is_same_commit(first, other)
    for unusable in (None, 5, "", "abc123def", "2026-12-02 [abc]", ["x"]):
        assert commit(unusable) is None
    assert not is_same_commit("", "")
    assert commit_date("") == ""


def test_older_commits() -> None:
    """The time zone counts, and nothing is certain about impossible texts."""
    earlier = "2026-12-02 12:30:00 +0200 [aaaabbbb]"
    later = "2026-12-02 12:00:00 +0100 [ccccdddd]"
    assert is_older_commit(earlier, later)
    assert not is_older_commit(later, earlier)
    assert not is_older_commit(later, later)
    for other in ("", "2026-13-45 12:00:00 +0100 [ccccdddd]"):
        assert not is_older_commit(other, later)
        assert not is_older_commit(earlier, other)

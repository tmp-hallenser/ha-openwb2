"""Test that every text exists in English and German."""

import json
from pathlib import Path
import re
from typing import Any

import pytest

from custom_components.openwb2.const import PLATFORMS
from custom_components.openwb2.errors import Failure
from custom_components.openwb2.select import CHARGE_MODES, SELECTS
from custom_components.openwb2.sensor import ACTIVE_MODES

from .common import BY_PLATFORM

INTEGRATION = Path(__file__).parent.parent / "custom_components" / "openwb2"
TRANSLATIONS = INTEGRATION / "translations"
LANGUAGES = {"de", "en"}


def flatten(node: object, path: str = "") -> dict[str, object]:
    """Return all texts by their path, e.g. ``config.error.unknown``.

    Empty objects are kept as entries, so they show up as a difference.
    """
    if not isinstance(node, dict) or not node:
        return {path: node}
    return {
        key: text
        for name, child in node.items()
        for key, text in flatten(child, f"{path}.{name}" if path else name).items()
    }


def find_problems(first: dict[str, Any], second: dict[str, Any]) -> list[str]:
    """Return what is missing, empty or has other placeholders in one language."""
    texts = flatten(first), flatten(second)
    problems = [
        f"{key}: only in one language" for key in sorted(texts[0].keys() ^ texts[1])
    ]
    for key in sorted(texts[0].keys() & texts[1]):
        pair = [side[key] for side in texts]
        filled = [text for text in pair if isinstance(text, str) and text.strip()]
        if len(filled) < len(pair):
            problems.append(f"{key}: empty or not a text")
        elif len({frozenset(re.findall(r"{(\w+)}", text)) for text in filled}) > 1:
            problems.append(f"{key}: different placeholders")
    return problems


def test_languages() -> None:
    """There is exactly one file per supported language."""
    assert {file.stem for file in TRANSLATIONS.iterdir()} == LANGUAGES


def test_every_text_in_both_languages() -> None:
    """English and German have the same texts with the same placeholders."""
    english, german = (
        json.loads((TRANSLATIONS / f"{language}.json").read_text(encoding="utf-8"))
        for language in ("en", "de")
    )
    assert find_problems(english, german) == []


DESCRIPTIONS = BY_PLATFORM


def test_entities_have_texts() -> None:
    """Every entity and every option has a name, and no name is left over."""
    texts = json.loads((TRANSLATIONS / "en.json").read_text(encoding="utf-8"))["entity"]
    assert set(texts) == set(DESCRIPTIONS) == set(PLATFORMS)
    for platform, descriptions in DESCRIPTIONS.items():
        assert set(texts[platform]) == {d.key for d in descriptions}
    assert set(texts["sensor"]["active_mode"]["state"]) == set(ACTIVE_MODES)
    for select in SELECTS:
        assert set(texts["select"][select.key]["state"]) == set(select.choices)


def test_names_are_unique() -> None:
    """Two entities of a device never have the same name in a language."""
    for language in LANGUAGES:
        file = TRANSLATIONS / f"{language}.json"
        texts = json.loads(file.read_text(encoding="utf-8"))["entity"]
        seen = set()
        for platform, descriptions in DESCRIPTIONS.items():
            for description in descriptions:
                name = texts[platform][description.key]["name"]
                if description.key != "problem":
                    assert (platform, description.kind, name) not in seen, name
                    seen.add((platform, description.kind, name))


def test_exceptions_have_texts() -> None:
    """Every error that the code raises has a text, and no text is left over."""
    texts = json.loads((TRANSLATIONS / "en.json").read_text(encoding="utf-8"))
    source = "".join(
        file.read_text(encoding="utf-8") for file in INTEGRATION.glob("*.py")
    )
    for key in texts["exceptions"]:
        assert f'"{key}"' in source, key
    raised = set(re.findall(r'translation_key="(\w+)"', source))
    assert raised <= {*texts["exceptions"], *texts["issues"]}
    assert set(Failure) | {"not_confirmed_bridge", "not_authorized_broker"} <= set(
        texts["exceptions"]
    )


def test_reasons_for_a_missing_confirmation() -> None:
    """A bridge that keeps the prefix is not recognised, so both texts name it."""
    for language, bridge in {"en": "bridge", "de": "Brücke"}.items():
        file = TRANSLATIONS / f"{language}.json"
        texts = json.loads(file.read_text(encoding="utf-8"))["exceptions"]
        for key in (
            "not_confirmed",
            "not_confirmed_bridge",
            "not_authorized",
            "not_authorized_broker",
        ):
            assert bridge in texts[key]["message"]
            assert "openWB/set/" in texts[key]["message"]


def test_icons() -> None:
    """Icons belong to an entity; those without a device class have one."""
    icons = json.loads((INTEGRATION / "icons.json").read_text(encoding="utf-8"))
    assert set(icons) == {"entity"}
    # The only one for updates has a device class.
    assert set(icons["entity"]) == {*DESCRIPTIONS} - {"update"}
    for platform, entities in icons["entity"].items():
        descriptions = DESCRIPTIONS[platform]
        assert set(entities) <= {d.key for d in descriptions}
        assert {d.key for d in descriptions if d.device_class is None} <= set(entities)
    assert set(icons["entity"]["sensor"]["active_mode"]["state"]) == set(ACTIVE_MODES)
    modes = set(icons["entity"]["select"]["charge_mode"]["state"])
    assert modes == set(CHARGE_MODES)
    for icon in flatten(icons).values():
        assert isinstance(icon, str)
        assert re.fullmatch(r"mdi:[a-z0-9-]+", icon)


@pytest.mark.parametrize(
    ("english", "german", "problems"),
    [
        ({"a": {"b": "x {n}"}}, {"a": {"b": "y {n}"}}, []),
        ({"a": {"b": "x", "c": "x"}}, {"a": {"b": "y"}}, ["a.c: only in one language"]),
        ({"a": "x"}, {"a": " "}, ["a: empty or not a text"]),
        ({"a": {}}, {"a": {}}, ["a: empty or not a text"]),
        ({"a": "{host}"}, {"a": "{hots}"}, ["a: different placeholders"]),
    ],
)
def test_find_problems(
    english: dict[str, Any], german: dict[str, Any], problems: list[str]
) -> None:
    """The comparison itself notices each kind of difference."""
    assert find_problems(english, german) == problems

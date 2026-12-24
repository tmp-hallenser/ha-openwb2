"""Test that the README says the same as the code."""

import json
from pathlib import Path
import re

from homeassistant.util import slugify
from homeassistant.util.yaml import parse_yaml
import pytest

from custom_components.openwb2.commands import COMMANDS
from custom_components.openwb2.connection import topic_matches
from custom_components.openwb2.const import (
    TOPIC_ACCESS,
    TOPIC_ASSIGNED_TEMPLATES,
    TOPIC_AVAILABLE_BRANCHES,
    TOPIC_BOOT_DONE,
    TOPIC_CHARGE_STATES,
    TOPIC_CURRENT_BRANCH,
    TOPIC_CURRENT_COMMIT,
    TOPIC_HIERARCHY,
    TOPIC_IO_ACTION_CONFIGS,
    TOPIC_IO_ACTION_TIMESTAMPS,
    TOPIC_LATEST_COMMIT,
    TOPIC_MAC_ADDRESS,
    TOPIC_SERIAL_NUMBER,
    TOPIC_TEMPLATES,
    TOPIC_TEMPORARY_TEMPLATES,
    TOPIC_TIME,
    TOPIC_UPDATE_IN_PROGRESS,
    TOPIC_USER_MANAGEMENT,
    TOPIC_VERSION,
)
from custom_components.openwb2.elements import BRANCHES, ELEMENT_TOPICS, ElementKind
from custom_components.openwb2.entity import OpenWBEntityDescription

from .common import ALL_DESCRIPTIONS, BY_PLATFORM

REPOSITORY = Path(__file__).parent.parent
README = (REPOSITORY / "README.md").read_text(encoding="utf-8")
HEADINGS: dict[str, ElementKind | None] = {
    "openWB": None,
    "Chargepoint (Ladepunkt)": ElementKind.CHARGEPOINT,
    "Counter (Zähler)": ElementKind.COUNTER,
    "Battery (Speicher)": ElementKind.BATTERY,
    "Inverter (Wechselrichter)": ElementKind.INVERTER,
    "Consumer (Verbraucher)": ElementKind.CONSUMER,
    "Vehicle (Fahrzeug)": ElementKind.VEHICLE,
    "I/O device (Ein-/Ausgänge)": ElementKind.IO,
}
PHASES = ", L2, L3"

type Row = tuple[ElementKind | None, str, str, str, str]


def test_name() -> None:
    """The name is the same everywhere, and the README says it is unofficial."""
    integration = REPOSITORY / "custom_components/openwb2"
    names = [
        json.loads(file.read_text(encoding="utf-8"))[key]
        for file, key in (
            (REPOSITORY / "hacs.json", "name"),
            (integration / "manifest.json", "name"),
            (integration / "translations/en.json", "title"),
            (integration / "translations/de.json", "title"),
        )
    ]
    assert set(names) == {"openWB2"}
    assert README.startswith("# openWB2\n\nAn unofficial ")
    assert "openWB (unofficial)" not in README


def test_disclaimer() -> None:
    """The owner's text is there word for word, and the top of the page leads to it."""
    text = (
        "This is a private, unofficial project. It is not made, supported or endorsed "
        "by openWB. It changes settings of a device that switches high currents and can "
        "start software updates on it. You use it at your own risk. To the extent "
        "permitted by law, the authors accept no liability for any damage or loss "
        "arising from its use, for example to the wallbox, vehicle, electrical "
        "installation or battery, or through electricity costs, lost data or a vehicle "
        "that was not charged. It is not a safety device and does not replace the "
        "protection built into your electrical installation."
    )
    section = README.split("\n## Disclaimer\n", 1)[1].split("\n## ", 1)[0]
    assert text in " ".join(section.split())
    assert "(#disclaimer)" in README.split("\n## ", 1)[0]


def names(language: str) -> dict[str, dict[str, dict[str, str]]]:
    """Return the texts of all entities in a language."""
    file = REPOSITORY / f"custom_components/openwb2/translations/{language}.json"
    texts: dict[str, dict[str, dict[str, str]]] = json.loads(
        file.read_text(encoding="utf-8")
    )["entity"]
    return texts


def described() -> dict[Row, OpenWBEntityDescription]:
    """Return a row for each entity that the code describes."""
    german, english = names("de"), names("en")
    platforms = BY_PLATFORM
    return {
        (
            description.kind,
            german[platform][description.key]["name"],
            english[platform][description.key]["name"],
            platform.replace("_", " "),
            "yes" if description.entity_registry_enabled_default else "no",
        ): description
        for platform, descriptions in platforms.items()
        for description in descriptions
    }


def documented(readme: str) -> dict[Row, str]:
    """Return the rows of the entity tables with their notes."""
    rows: dict[Row, str] = {}
    section = readme.split("\n## Entities\n")[1].split("\n## ", maxsplit=1)[0]
    for part in section.split("\n### ")[1:]:
        heading, _, content = part.partition("\n")
        for line in re.findall(r"^\| (?!German name|-)(.*) \|$", content, re.MULTILINE):
            german, english, platform, enabled, notes = (
                cell.strip() for cell in line.split("|")
            )
            # A row "Power L1, L2, L3" stands for three entities.
            for phase in ("L1", "L2", "L3") if PHASES in german else ("",):
                row = (
                    HEADINGS[heading],
                    german.replace(f"L1{PHASES}", phase),
                    english.replace(f"L1{PHASES}", phase),
                    platform,
                    enabled,
                )
                assert row not in rows, row
                rows[row] = notes
    return rows


def test_entity_tables() -> None:
    """Every entity is listed with both names, its type and whether it is on."""
    rows = documented(README)
    assert set(rows) == set(described())
    for row, description in described().items():
        if description.condition is not None:
            assert "nly" in rows[row], f"{row}: does not say when it exists"


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("| Ladeleistung |", "| Leistung beim Laden |"),
        ("| Imported today | sensor | yes |", "| Imported today | sensor | no |"),
        ("| Lädt | Charging | binary sensor | yes |  |\n", ""),
    ],
)
def test_comparison_notices_a_difference(old: str, new: str) -> None:
    """A changed or missing row is found."""
    assert README.count(old) == 1
    assert set(documented(README.replace(old, new))) != set(described())


def bridge_topics(direction: str) -> list[str]:
    """Return the topics in the example of a bridge."""
    return re.findall(
        rf"^topic (\S+) {direction} 1 home/openWB/ openWB/$", README, re.MULTILINE
    )


def used_topics() -> set[str]:
    """Return all topics that the integration reads, with 1 as every ID."""
    topics = {
        TOPIC_ACCESS,
        TOPIC_ASSIGNED_TEMPLATES,
        TOPIC_AVAILABLE_BRANCHES,
        TOPIC_BOOT_DONE,
        TOPIC_CHARGE_STATES,
        TOPIC_CURRENT_BRANCH,
        TOPIC_CURRENT_COMMIT,
        TOPIC_LATEST_COMMIT,
        TOPIC_UPDATE_IN_PROGRESS,
        TOPIC_HIERARCHY,
        TOPIC_IO_ACTION_CONFIGS,
        TOPIC_IO_ACTION_TIMESTAMPS,
        TOPIC_MAC_ADDRESS,
        TOPIC_SERIAL_NUMBER,
        TOPIC_TEMPLATES,
        TOPIC_TEMPORARY_TEMPLATES,
        TOPIC_TIME,
        TOPIC_USER_MANAGEMENT,
        TOPIC_VERSION,
        *ELEMENT_TOPICS,
    }
    for description in ALL_DESCRIPTIONS:
        base = f"{BRANCHES[description.kind]}/1" if description.kind else ""
        topics |= {f"{base}/{topic}".lstrip("/") for topic in description.topics}
        if description.condition is not None:
            topics.add(description.condition.topic.replace("{element}", base))
    return {topic.replace("+", "1") for topic in topics}


def test_bridge_forwards_what_is_needed() -> None:
    """The example of a bridge has all topics, and none that nobody reads."""
    forwarded = bridge_topics("in")
    used = used_topics()
    for topic in used:
        assert any(topic_matches(pattern, topic) for pattern in forwarded), topic
    for pattern in forwarded:
        assert any(topic_matches(pattern, topic) for topic in used), pattern
    (outgoing,) = bridge_topics("out")
    for command in COMMANDS:
        assert topic_matches(outgoing, command.topic.replace("<id>", "1"))


def test_examples_use_existing_entities() -> None:
    """The examples are YAML, and their placeholders end like real entity IDs."""
    existing = {
        (platform, slugify(texts["name"]))
        for platform, entities in names("en").items()
        for texts in entities.values()
    }
    examples = re.findall(r"^```yaml\n(.*?)^```$", README, re.MULTILINE | re.DOTALL)
    assert len(examples) == 4
    for example in examples:
        assert isinstance(automation := parse_yaml(example), dict)
        assert {"alias", "triggers", "actions"} <= set(automation)
        placeholders = re.findall(
            r"\b([a-z_]+)\.your_(?:chargepoint|grid_meter)_(\w+)", example
        )
        assert placeholders
        assert set(placeholders) <= existing
    assert not re.findall(r"entity_id: (?!\w+\.your_)\S", "".join(examples))


def anchors(markdown: str) -> set[str]:
    """Return the anchors that GitHub makes of the headings."""
    return {
        re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")
        for heading in re.findall(r"^#+ (.*)$", markdown, re.MULTILINE)
    }


@pytest.mark.parametrize("name", ["README.md", "docs/llm-setup.md"])
def test_links_inside_the_repository(name: str) -> None:
    """Links to files and headings lead somewhere."""
    file = REPOSITORY / name
    for link in re.findall(r"\]\(([^)]+)\)", file.read_text(encoding="utf-8")):
        if link.startswith("https://"):
            continue
        path, _, anchor = link.partition("#")
        target = (file.parent / path) if path else file
        assert target.exists(), link
        if anchor:
            assert anchor in anchors(target.read_text(encoding="utf-8")), link

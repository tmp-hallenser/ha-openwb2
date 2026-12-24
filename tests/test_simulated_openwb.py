"""Test that the simulated openWB accepts the writes of SPEC.md, section 7."""

import json
from typing import Any

import pytest

from dev.openwb import SimulatedOpenWB


@pytest.fixture
def published() -> dict[str, str]:
    """Collect what is published."""
    return {}


@pytest.fixture
def simulation(published: dict[str, str]) -> SimulatedOpenWB:
    """Return a simulated openWB."""
    return SimulatedOpenWB(published.__setitem__)


@pytest.mark.parametrize(
    ("topic", "value", "confirmed"),
    [
        ("chargepoint/2/set/manual_lock", True, None),
        ("counter/1/config/max_total_power", 5000, None),
        ("general/chargemode_config/bat/mode", "bat_mode", None),
        ("general/chargemode_config/bat/min_soc", 30, None),
        ("general/chargemode_config/bat/max_soc", 90, None),
        ("general/chargemode_config/bat/power_reserve", 1500, None),
        ("general/chargemode_config/bat/power_reserve", 1500.5, None),
        ("general/chargemode_config/bat/power_reserve_active", True, None),
        (
            "vehicle/0/soc_module/calculated_soc_state/manual_soc",
            71,
            "vehicle/0/get/soc",
        ),
    ],
)
def test_accepted(
    simulation: SimulatedOpenWB,
    published: dict[str, str],
    topic: str,
    value: object,
    confirmed: str | None,
) -> None:
    """A valid value is confirmed by publishing it."""
    simulation.write(f"openWB/set/{topic}", json.dumps(value))
    assert json.loads(published[f"openWB/{confirmed or topic}"]) == value


@pytest.mark.parametrize(
    ("topic", "payload"),
    [
        ("chargepoint/2/set/manual_lock", "5"),
        ("chargepoint/2/config/ev", "77"),
        ("chargepoint/77/set/manual_lock", "true"),
        ("counter/1/config/max_total_power", "-1"),
        ("counter/1/config/max_total_power", "1.5"),
        ("counter/1/config/max_currents", "[1, 1, 1]"),
        ("general/chargemode_config/bat/mode", '"other"'),
        ("general/chargemode_config/bat/min_soc", "101"),
        ("general/chargemode_config/bat/power_reserve", "-1"),
        ("general/chargemode_config/bat/power_reserve", "true"),
        ("general/chargemode_config/bat/power_reserve_active", "1"),
        ("vehicle/0/get/force_soc_update", "false"),
        ("vehicle/0/soc_module/calculated_soc_state/manual_soc", "101"),
        ("system/version", '"3.0.0"'),
        ("chargepoint/2/set/manual_lock", "no JSON"),
    ],
)
def test_ignored(
    simulation: SimulatedOpenWB, published: dict[str, str], topic: str, payload: str
) -> None:
    """Anything else is ignored without an answer."""
    before = dict(published)
    simulation.write(f"openWB/set/{topic}", payload)
    assert published == before
    assert simulation.writes == [(topic, payload)]


def test_vehicle(simulation: SimulatedOpenWB) -> None:
    """Selecting a vehicle brings its charge template with it."""
    simulation.write("openWB/set/chargepoint/2/config/ev", "1")
    values = simulation.values
    assert values["chargepoint/2/config"]["ev"] == 1
    assert values["chargepoint/2/set/charge_template"]["id"] == 1
    before = values["vehicle/1/get/soc_timestamp"]
    simulation.write("openWB/set/vehicle/1/get/force_soc_update", "true")
    assert values["vehicle/1/get/soc_timestamp"] >= before


@pytest.mark.parametrize("temporary", [True, False])
def test_charge_template(simulation: SimulatedOpenWB, *, temporary: bool) -> None:
    """A permanent change applies to all chargepoints with the same template."""
    other = simulation.add("cp", "Second chargepoint", parent=1)
    values = simulation.values
    values["general/temporary_charge_templates_active"] = temporary
    template = json.loads(json.dumps(values["chargepoint/2/set/charge_template"]))
    template["chargemode"]["selected"] = "stop"
    simulation.write(
        "openWB/set/chargepoint/2/set/charge_template", json.dumps(template)
    )

    def mode(topic: str) -> Any:  # noqa: ANN401 - content of a JSON document
        return values[topic]["chargemode"]["selected"]

    unchanged = "pv_charging" if temporary else "stop"
    assert mode("chargepoint/2/set/charge_template") == "stop"
    assert mode(f"chargepoint/{other}/set/charge_template") == unchanged
    assert mode("vehicle/template/charge_template/0") == unchanged
    assert values["chargepoint/2/get/connected_vehicle/config"]["chargemode"] == "stop"


def test_prefix_missing_topics_and_restart(published: dict[str, str]) -> None:
    """It can look like it does behind a bridge."""
    simulation = SimulatedOpenWB(
        published.__setitem__, prefix="home/openwb", missing=["chargepoint/#"]
    )
    assert all(topic.startswith("home/openwb/") for topic in published)
    assert not any("/chargepoint/" in topic for topic in published)
    before = published.copy()
    published.clear()
    simulation.publish_all()
    assert published.keys() == before.keys()


def test_remove_nested_element(
    simulation: SimulatedOpenWB, published: dict[str, str]
) -> None:
    """Every topic of a deleted element is cleared."""

    def left() -> list[str]:
        return [
            topic
            for topic, payload in published.items()
            if topic.startswith("openWB/chargepoint/2/") and payload
        ]

    assert left()
    simulation.remove(2)
    assert not left()
    assert '"cp"' not in published["openWB/counter/get/hierarchy"]

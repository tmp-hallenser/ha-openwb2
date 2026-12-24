"""Test every control with the data of the simulated openWB."""

import asyncio
from collections.abc import Callable
import copy
import json
import logging
from pathlib import Path
import re
from typing import Any
from unittest.mock import patch

from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.openwb2.commands import COMMANDS
from custom_components.openwb2.connection import CannotConnectError
from custom_components.openwb2.elements import Element, ElementKey, ElementKind
from custom_components.openwb2.number import OpenWBNumberDescription
from custom_components.openwb2.select import vehicle_options
from dev.openwb import SimulatedOpenWB

from .common import CONTROLS, SlowOpenWB, act, add_devices, entity_id, state_of
from .fake import PASSWORD, FakeBroker, FakeConnection

TEMPLATE_TOPIC = "openWB/set/chargepoint/2/set/charge_template"
CM = "chargemode"
PLAN = (CM, "scheduled_charging", "plans", 0)

# Name, state before, action, data, topic and payload
PLAIN: list[tuple[str, str, str, dict[str, object], str, str]] = [
    (
        "chargepoint_2_lock",
        "unlocked",
        "lock",
        {},
        "chargepoint/2/set/manual_lock",
        "true",
    ),
    (
        "chargepoint_2_vehicle",
        "Example car",
        "select_option",
        {"option": "Second car"},
        "chargepoint/2/config/ev",
        "1",
    ),
    (
        "battery_mode",
        "ev_mode",
        "select_option",
        {"option": "min_soc_bat_mode"},
        "general/chargemode_config/bat/mode",
        '"min_soc_bat_mode"',
    ),
    (
        "battery_min_soc",
        "20",
        "set_value",
        {"value": 30},
        "general/chargemode_config/bat/min_soc",
        "30",
    ),
    (
        "battery_max_soc",
        "80",
        "set_value",
        {"value": 100},
        "general/chargemode_config/bat/max_soc",
        "100",
    ),
    (
        "battery_power_reserve",
        "2000",
        "set_value",
        {"value": 1500},
        "general/chargemode_config/bat/power_reserve",
        "1500",
    ),
    (
        "battery_power_reserve_active",
        "off",
        "turn_on",
        {},
        "general/chargemode_config/bat/power_reserve_active",
        "true",
    ),
    (
        "counter_1_max_total_power",
        "11000",
        "set_value",
        {"value": 4200},
        "counter/1/config/max_total_power",
        "4200",
    ),
    (
        "vehicle_0_charge_template",
        "Example profile 0",
        "select_option",
        {"option": "Example profile 1"},
        "vehicle/0/charge_template",
        "1",
    ),
    (
        "vehicle_0_manual_soc",
        "50",
        "set_value",
        {"value": 71},
        "vehicle/0/soc_module/calculated_soc_state/manual_soc",
        "71",
    ),
]

type Place = tuple[str | int, ...]


def select(option: str) -> tuple[str, dict[str, object]]:
    """Return the action to choose an option."""
    return "select_option", {"option": option}


def number(value: float) -> tuple[str, dict[str, object]]:
    """Return the action to set a number."""
    return "set_value", {"value": value}


# Name, state before, action with data, path, value in openWB, state afterwards
TEMPLATE: list[tuple[str, str, tuple[str, dict[str, object]], Place, object, str]] = [
    *(
        ("charge_mode", "pv_charging", select(mode), (CM, "selected"), mode, mode)
        for mode in (
            "instant_charging",
            "eco_charging",
            "scheduled_charging",
            "stop",
        )
    ),
    ("time_charging", "off", ("turn_on", {}), ("time_charging", "active"), True, "on"),
    (
        "instant_current",
        "16",
        number(6),
        (CM, "instant_charging", "current"),
        6,
        "6",
    ),
    (
        "instant_phases",
        "3",
        select("1"),
        (CM, "instant_charging", "phases_to_use"),
        1,
        "1",
    ),
    ("pv_min_current", "0", number(6), (CM, "pv_charging", "min_current"), 6, "6"),
    ("pv_min_current", "0", number(16), (CM, "pv_charging", "min_current"), 16, "16"),
    (
        "pv_phases",
        "automatic",
        select("3"),
        (CM, "pv_charging", "phases_to_use"),
        3,
        "3",
    ),
    ("pv_min_soc", "0", number(40), (CM, "pv_charging", "min_soc"), 40, "40"),
    (
        "pv_min_soc_current",
        "10",
        number(16),
        (CM, "pv_charging", "min_soc_current"),
        16,
        "16",
    ),
    (
        "pv_min_soc_phases",
        "3",
        select("automatic"),
        (CM, "pv_charging", "phases_to_use_min_soc"),
        0,
        "automatic",
    ),
    ("eco_current", "10", number(7), (CM, "eco_charging", "current"), 7, "7"),
    (
        "eco_phases",
        "3",
        select("automatic"),
        (CM, "eco_charging", "phases_to_use"),
        0,
        "automatic",
    ),
    (
        "eco_max_price",
        "0.2",
        number(0.2934),
        (CM, "eco_charging", "max_price"),
        0.0002934,
        "0.2934",
    ),
    (
        "eco_max_price",
        "0.2",
        number(-0.05),
        (CM, "eco_charging", "max_price"),
        -0.00005,
        "-0.05",
    ),
    *(
        case
        for mode in ("instant", "pv", "eco")
        for case in (
            (
                f"{mode}_limit",
                "none",
                select("amount"),
                (CM, f"{mode}_charging", "limit", "selected"),
                "amount",
                "amount",
            ),
            (
                f"{mode}_limit_soc",
                "80",
                number(5),
                (CM, f"{mode}_charging", "limit", "soc"),
                5,
                "5",
            ),
            (
                f"{mode}_limit_energy",
                "10.0",
                number(50),
                (CM, f"{mode}_charging", "limit", "amount"),
                50000,
                "50.0",
            ),
        )
    ),
    ("plan_active", "off", ("turn_on", {}), (*PLAN, "active"), True, "on"),
    (
        "plan_limit",
        "soc",
        select("amount"),
        (*PLAN, "limit", "selected"),
        "amount",
        "amount",
    ),
    ("plan_target_soc", "80", number(70), (*PLAN, "limit", "soc_scheduled"), 70, "70"),
    ("plan_surplus_soc", "90", number(100), (*PLAN, "limit", "soc_limit"), 100, "100"),
    ("plan_energy", "10.0", number(12.5), (*PLAN, "limit", "amount"), 12500, "12.5"),
    ("plan_current", "14", number(16), (*PLAN, "current"), 16, "16"),
    ("plan_phases", "automatic", select("1"), (*PLAN, "phases_to_use"), 1, "1"),
    ("plan_phases_pv", "automatic", select("3"), (*PLAN, "phases_to_use_pv"), 3, "3"),
]


def with_change(template: object, path: Place, value: object) -> Any:  # noqa: ANN401 - JSON
    """Return a copy of a template with one change."""
    result: Any = copy.deepcopy(template)
    node = result
    for key in path[:-1]:
        node = node[key]
    assert path[-1] in node
    node[path[-1]] = value
    return result


def text(document: object) -> str:
    """Return a text in which 6 and 6.0 differ, unlike in Python."""
    return json.dumps(document, sort_keys=True)


def test_every_control_is_tested() -> None:
    """The tables have an example of each control."""
    names = {name for name, *_ in PLAIN} | {
        f"chargepoint_2_{row[0]}" for row in TEMPLATE
    }
    names = {re.sub(r"(_|^)\d+_", "_", name) for name in names}
    assert names | {"vehicle_update_soc", "chargepoint_plan_departure"} == {
        f"{d.kind}_{d.key}" if d.kind else d.key
        for descriptions in CONTROLS.values()
        for d in descriptions
    }


def spec_rows(section: str) -> list[list[str]]:
    """Return the cells of the tables in a section of SPEC.md."""
    text = (Path(__file__).parent.parent / "SPEC.md").read_text(encoding="utf-8")
    part = text.split(f"\n### {section} ")[1].split("\n#")[0]
    return [
        [cell.strip() for cell in line.strip("|").split("|")]
        for line in part.splitlines()
        if line.startswith("| `")
    ]


def test_specification() -> None:
    """The settings in the charge template are those in SPEC.md, 7.3 and 7.4."""
    specified: dict[str, tuple[str, str, str]] = {}
    for section, base in (
        ("7.3", ""),
        ("7.4", "chargemode.scheduled_charging.plans.0."),
    ):
        for key_cell, platform, path_cell, *more in spec_rows(section):
            keys = re.findall(r"`(.+?)`", key_cell)
            paths = re.findall(r"`(.+?)`", path_cell)
            for key, path in zip(keys, paths, strict=False):
                text = " ".join(more)
                full = re.sub(r"^cm\.", "chargemode.", f"{base}{path}")
                if "<mode>" not in key:
                    specified[key] = (platform, full, text)
                    continue
                for mode in ("instant", "pv", "eco"):
                    where = f"chargemode.{mode}_charging.limit.{path}"
                    specified[key.replace("<mode>", mode)] = (platform, where, text)
    # Not in the template
    assert specified.pop("lock")[0] == "lock"
    assert specified.pop("vehicle")[0] == "select"
    # The departure consists of several fields.
    assert specified.pop("plan_departure")[0] == "datetime"
    controls = {
        description.key: (platform, description)
        for platform, descriptions in CONTROLS.items()
        for description in descriptions
        if description.path and description.key != "plan_departure"
    }
    assert set(controls) == set(specified)
    for key, (platform, path, text) in specified.items():
        found, description = controls[key]
        assert found == platform, key
        assert ".".join(map(str, description.path or ())) == path, key
        if isinstance(description, OpenWBNumberDescription) and (
            limits := re.match(r"(\d+) to (\d+)(/32)? ", text)
        ):
            highest = description.native_max_value
            assert description.native_min_value == int(limits[1]), key
            assert highest == (None if limits[3] else int(limits[2])), key


@pytest.mark.usefixtures("all_entities_enabled", "loaded_entry")
@pytest.mark.parametrize(
    ("name", "before", "action", "data", "topic", "payload"),
    PLAIN,
    ids=[row[0] for row in PLAIN],
)
async def test_plain_topic(
    hass: HomeAssistant,
    *,
    broker: FakeBroker,
    name: str,
    before: str,
    action: str,
    data: dict[str, object],
    topic: str,
    payload: str,
) -> None:
    """One message to the right topic, and the state follows the answer."""
    assert state_of(hass, name) == before
    state = await act(hass, name, action, **data)
    assert broker.published == [(f"openWB/set/{topic}", payload)]
    assert state is not None
    expected = {"lock": "locked", "turn_on": "on"}.get(action) or str(
        data.get("option", data.get("value"))
    )
    assert state.state == expected


@pytest.mark.usefixtures("all_entities_enabled", "loaded_entry")
@pytest.mark.parametrize(
    ("name", "before", "action", "path", "value", "after"),
    TEMPLATE,
    ids=[f"{row[0]}-{row[5]}" for row in TEMPLATE],
)
async def test_template_setting(
    hass: HomeAssistant,
    *,
    openwb: SimulatedOpenWB,
    broker: FakeBroker,
    name: str,
    before: str,
    action: tuple[str, dict[str, object]],
    path: Place,
    value: object,
    after: str,
) -> None:
    """The complete template is sent once, with exactly one difference."""
    name = f"chargepoint_2_{name}"
    # A field of a newer openWB
    template = openwb.values["chargepoint/2/set/charge_template"]
    template = {**template, "later_added": {"a": [1, None, 2.5, "ä"]}}
    broker.publish("openWB/chargepoint/2/set/charge_template", json.dumps(template))
    await hass.async_block_till_done()
    assert state_of(hass, name) == before
    state = await act(hass, name, action[0], **action[1])
    ((topic, payload),) = broker.published
    assert topic == TEMPLATE_TOPIC
    assert text(json.loads(payload)) == text(with_change(template, path, value))
    assert state is not None
    assert state.state == after


@pytest.mark.usefixtures("loaded_entry")
async def test_switch_off_and_unlock(hass: HomeAssistant, broker: FakeBroker) -> None:
    """The other direction works too."""
    for name, on, off, state in (
        ("chargepoint_2_lock", "lock", "unlock", "unlocked"),
        ("chargepoint_2_time_charging", "turn_on", "turn_off", "off"),
        ("chargepoint_2_plan_active", "turn_on", "turn_off", "off"),
    ):
        await act(hass, name, on)
        after = await act(hass, name, off)
        assert after is not None
        assert after.state == state
    assert broker.published[1] == ("openWB/set/chargepoint/2/set/manual_lock", "false")


IMPOSSIBLE_NUMBERS: list[tuple[str, list[float], str]] = [
    ("battery_min_soc", [-1, 101], "out_of_range"),
    ("battery_max_soc", [-1, 101], "out_of_range"),
    ("battery_max_soc", [50.5], "not_whole"),
    ("battery_power_reserve", [-1, 100_001], "out_of_range"),
    ("battery_power_reserve", [1000.5], "not_whole"),
    ("chargepoint_2_instant_current", [0, 5, 16.5, 17, 32], "out_of_range"),
    ("chargepoint_2_instant_current", [6.5], "not_whole"),
    ("chargepoint_2_pv_min_current", [-1, 17, 32], "out_of_range"),
    ("chargepoint_2_pv_min_current", [1, 2, 3, 4, 5, 5.9], "current_too_low"),
    ("chargepoint_2_pv_min_soc", [-1, 101], "out_of_range"),
    ("chargepoint_2_pv_min_soc_current", [0, 5, 17], "out_of_range"),
    ("chargepoint_2_eco_current", [0, 5, 17], "out_of_range"),
    ("chargepoint_2_eco_max_price", [-1.1, 1.1], "out_of_range"),
    ("chargepoint_2_instant_limit_soc", [4, 101], "out_of_range"),
    ("chargepoint_2_pv_limit_soc", [4, 101], "out_of_range"),
    ("chargepoint_2_eco_limit_soc", [4, 101], "out_of_range"),
    ("chargepoint_2_instant_limit_energy", [0, 0.9, 51], "out_of_range"),
    ("chargepoint_2_instant_limit_energy", [1.00001], "not_whole"),
    ("chargepoint_2_pv_limit_energy", [0, 51], "out_of_range"),
    ("chargepoint_2_eco_limit_energy", [0, 51], "out_of_range"),
    ("chargepoint_2_plan_target_soc", [4, 101], "out_of_range"),
    ("chargepoint_2_plan_surplus_soc", [4, 101], "out_of_range"),
    ("chargepoint_2_plan_energy", [0, 51], "out_of_range"),
    ("chargepoint_2_plan_current", [0, 5, 17], "out_of_range"),
    ("counter_1_max_total_power", [0, 999, 1_000_001], "out_of_range"),
    ("counter_1_max_total_power", [1000.5], "not_whole"),
    ("vehicle_0_manual_soc", [-1, 0, 101], "out_of_range"),
]


@pytest.mark.usefixtures("all_entities_enabled", "loaded_entry")
async def test_refused_numbers(
    hass: HomeAssistant, broker: FakeBroker, subtests: pytest.Subtests
) -> None:
    """Impossible values are refused with a text, and nothing is sent."""
    for name, values, key in IMPOSSIBLE_NUMBERS:
        for value in (*values, float("nan"), float("inf")):
            with subtests.test(name=name, value=value):
                with pytest.raises(ServiceValidationError) as error:
                    await act(hass, name, "set_value", value=value)
                assert error.value.translation_key == key or value not in values
                assert error.value.translation_key is not None
                assert broker.published == []


@pytest.mark.usefixtures("loaded_entry")
async def test_refused_options(hass: HomeAssistant, broker: FakeBroker) -> None:
    """Options that do not exist are refused."""
    for name in ("charge_mode", "instant_phases", "vehicle"):
        with pytest.raises(ServiceValidationError):
            await act(
                hass, f"chargepoint_2_{name}", "select_option", option="automatic"
            )
    assert broker.published == []


@pytest.mark.usefixtures("loaded_entry")
@pytest.mark.parametrize(
    ("template", "states"),
    [
        # Values that are not among our options or not of the right type
        (
            {
                CM: {
                    "selected": "new_mode",
                    "instant_charging": {"phases_to_use": 0, "current": "16"},
                    "pv_charging": {"phases_to_use": True, "min_current": None},
                    "scheduled_charging": {"plans": []},
                },
                "time_charging": {"active": 1},
            },
            {
                "charge_mode": STATE_UNKNOWN,
                "instant_phases": STATE_UNKNOWN,
                "instant_current": STATE_UNKNOWN,
                "pv_phases": STATE_UNKNOWN,
                "pv_min_current": STATE_UNKNOWN,
                "time_charging": STATE_UNKNOWN,
                "eco_current": STATE_UNKNOWN,
                "plan_active": STATE_UNAVAILABLE,
                "plan_departure": STATE_UNAVAILABLE,
                "plan_limit": STATE_UNAVAILABLE,
                "plan_current": STATE_UNAVAILABLE,
            },
        ),
        # A value outside of our range is shown as it is.
        ({CM: {"instant_charging": {"current": 32}}}, {"instant_current": "32"}),
    ],
)
async def test_unusual_values(
    hass: HomeAssistant,
    broker: FakeBroker,
    template: dict[str, object],
    states: dict[str, str],
) -> None:
    """Entities show what openWB has, or nothing."""
    broker.publish(
        "openWB/chargepoint/2/set/charge_template", json.dumps({"id": 0, **template})
    )
    await hass.async_block_till_done()
    for name, state in states.items():
        assert state_of(hass, f"chargepoint_2_{name}") == state, name


async def test_plan(
    hass: HomeAssistant, openwb: SimulatedOpenWB, loaded_entry: MockConfigEntry
) -> None:
    """The entities of the plan carry its name."""
    for key in ("plan_active", "plan_departure", "plan_limit", "plan_current"):
        state = hass.states.get(entity_id(hass, f"chargepoint_2_{key}") or "")
        assert state is not None
        assert state.attributes["plan_name"] == "Example plan"
    state = hass.states.get(entity_id(hass, "chargepoint_2_charge_mode") or "")
    assert state is not None
    assert "plan_name" not in state.attributes


@pytest.mark.usefixtures("loaded_entry")
async def test_manual_soc_without_effect_yet(
    hass: HomeAssistant, broker: FakeBroker, openwb: SimulatedOpenWB
) -> None:
    """The entity shows the state of charge and not what was entered."""
    broker.on_publish = lambda _topic, payload: broker.publish(
        "openWB/vehicle/0/soc_module/calculated_soc_state",
        json.dumps({"manual_soc": json.loads(payload)}),
    )
    state = await act(hass, "vehicle_0_manual_soc", "set_value", value=70)
    assert state is not None
    assert state.state == "50"
    broker.publish("openWB/vehicle/0/get/soc", "70")
    assert state_of(hass, "vehicle_0_manual_soc") == "70"


async def test_manual_soc_exists_only_with_its_module(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """It follows the SoC module of the vehicle."""
    name = "vehicle_0_manual_soc"
    assert entity_id(hass, name)
    assert entity_id(hass, "vehicle_1_manual_soc") is None
    broker.publish("openWB/vehicle/0/soc_module/config", '{"type": null}')
    await hass.async_block_till_done()
    assert entity_id(hass, name) is None
    for _ in range(2):
        broker.publish("openWB/vehicle/0/soc_module/config", '{"type": "manual"}')
    await hass.async_block_till_done()
    assert state_of(hass, name) == "50"

    # The same ID again after deleting the vehicle
    openwb.remove_vehicle(0)
    await hass.async_block_till_done()
    assert entity_id(hass, name) is None
    openwb._next_vehicle = 0
    openwb.add_vehicle("New car")
    await add_devices(hass, loaded_entry, "vehicle_0")
    assert state_of(hass, name) == "50"


@pytest.mark.usefixtures("loaded_entry")
async def test_only_a_real_state_of_charge_is_one(hass: HomeAssistant) -> None:
    """Limits and targets are no level of a battery."""
    levels = {
        state.entity_id
        for state in hass.states.async_all("number")
        if state.attributes.get("device_class") == "battery"
    }
    assert levels == {entity_id(hass, "vehicle_0_manual_soc")}


async def test_login_of_a_car_service(
    hass: HomeAssistant,
    broker: FakeBroker,
    loaded_entry: MockConfigEntry,
) -> None:
    """It is not kept, and the entity still appears when it has to."""
    name = "vehicle_1_manual_soc"
    module = {"type": "example", "configuration": {"password": PASSWORD}}
    topic = "openWB/vehicle/1/soc_module/config"
    broker.publish(topic, json.dumps(module))
    (connection,) = broker.connections
    assert PASSWORD not in repr(vars(connection._subscriptions))
    broker.publish(topic, json.dumps({**module, "type": "manual"}))
    await hass.async_block_till_done()
    assert state_of(hass, name) == "50"
    assert PASSWORD not in repr(vars(connection._subscriptions))

    # The value kept is enough after a reload and for an entity enabled later.
    assert await hass.config_entries.async_reload(loaded_entry.entry_id)
    await hass.async_block_till_done()
    assert state_of(hass, name) == "50"


async def test_max_total_power_only_at_grid_meter(
    hass: HomeAssistant, broker: FakeBroker, loaded_entry: MockConfigEntry
) -> None:
    """It follows the first entry of the hierarchy."""
    assert entity_id(hass, "counter_3_max_total_power") is None
    broker.publish("openWB/counter/get/hierarchy", "[]")
    broker.publish(
        "openWB/counter/get/hierarchy",
        '[{"id": 3, "type": "counter", "children": [{"id": 1, "type": "counter"}]}]',
    )
    await hass.async_block_till_done()
    assert entity_id(hass, "counter_1_max_total_power") is None
    await act(hass, "counter_3_max_total_power", "set_value", value=5000)
    assert broker.published == [("openWB/set/counter/3/config/max_total_power", "5000")]
    broker.publish("openWB/counter/get/hierarchy", "null")
    await hass.async_block_till_done()
    assert entity_id(hass, "counter_3_max_total_power")


@pytest.mark.usefixtures("loaded_entry")
async def test_update_soc(hass: HomeAssistant, broker: FakeBroker) -> None:
    """The button sends its request and waits for nothing."""
    broker.on_publish = lambda topic, payload: None
    await act(hass, "vehicle_1_update_soc", "press")
    assert broker.published == [("openWB/set/vehicle/1/get/force_soc_update", "true")]
    with (
        patch.object(FakeConnection, "_publish", side_effect=CannotConnectError),
        pytest.raises(HomeAssistantError) as error,
    ):
        await act(hass, "vehicle_1_update_soc", "press")
    assert error.value.translation_key == "connection_lost"


# Answers that do not come


FAILING = [
    ("chargepoint_2_lock", "lock", {}, "unlocked"),
    ("chargepoint_2_vehicle", "select_option", {"option": "Second car"}, "Example car"),
    ("battery_mode", "select_option", {"option": "bat_mode"}, "ev_mode"),
    ("counter_1_max_total_power", "set_value", {"value": 5000}, "11000"),
    ("vehicle_0_manual_soc", "set_value", {"value": 5}, "50"),
    (
        "vehicle_0_charge_template",
        "select_option",
        {"option": "Example profile 1"},
        "Example profile 0",
    ),
    ("chargepoint_2_charge_mode", "select_option", {"option": "stop"}, "pv_charging"),
    ("chargepoint_2_instant_current", "set_value", {"value": 6}, "16"),
]
# One for each way a change takes: a topic of its own, the template of a vehicle, and
# a setting inside the template
TYPICAL = [
    row
    for row in FAILING
    if row[0]
    in (
        "chargepoint_2_lock",
        "vehicle_0_charge_template",
        "chargepoint_2_instant_current",
    )
]


@pytest.fixture
def impatient() -> Any:  # noqa: ANN401 - a fixture without a value
    """Do not wait 10 seconds for an answer that does not come."""
    package = "custom_components.openwb2"
    with (
        patch(f"{package}.control.CONFIRM_TIMEOUT", 0.05),
        patch(f"{package}.charge_template.CONFIRM_TIMEOUT", 0.05),
    ):
        yield


@pytest.mark.usefixtures("impatient", "openwb")
@pytest.mark.parametrize(
    ("prefix", "name", "action", "data", "before"),
    [
        *(("openWB", *row) for row in FAILING),
        *(("home/openwb", *row) for row in TYPICAL),
    ],
)
async def test_no_answer(
    hass: HomeAssistant,
    *,
    broker: FakeBroker,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    prefix: str,
    name: str,
    action: str,
    data: dict[str, object],
    before: str,
) -> None:
    """The action fails with a hint, and the state never shows the change."""
    SimulatedOpenWB(broker.publish, prefix=prefix)
    broker.on_publish = lambda topic, payload: None
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, "prefix": prefix}
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    with pytest.raises(HomeAssistantError) as error:
        await act(hass, name, action, **data)
    assert not isinstance(error.value, ServiceValidationError)
    bridged = prefix != "openWB"
    assert error.value.translation_key == (
        "not_confirmed_bridge" if bridged else "not_confirmed"
    )
    assert "bridge" in str(error.value)
    assert "right" in str(error.value)
    assert state_of(hass, name) == before
    assert len(broker.published) == 1
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len([r for r in warnings if "did not confirm" in r.message]) == 1
    await hass.config_entries.async_unload(config_entry.entry_id)


@pytest.mark.usefixtures("loaded_entry")
@pytest.mark.parametrize(("name", "action", "data", "before"), TYPICAL)
async def test_state_waits_for_answer(
    hass: HomeAssistant,
    *,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    name: str,
    action: str,
    data: dict[str, object],
    before: str,
) -> None:
    """While waiting, the old value is shown; the action ends with the answer."""
    slow = SlowOpenWB(broker, openwb)
    task = hass.async_create_task(act(hass, name, action, **data))
    await asyncio.sleep(0.01)
    assert state_of(hass, name) == before
    assert not task.done()
    # Something unrelated is no answer.
    openwb.tick()
    broker.publish("openWB/chargepoint/2/set/manual_lock", "false")
    await asyncio.sleep(0.01)
    assert not task.done()
    slow.answer()
    state = await task
    assert state is not None
    assert state.state != before


@pytest.mark.usefixtures("loaded_entry")
@pytest.mark.parametrize(("name", "action", "data", "before"), TYPICAL)
async def test_connection_lost_while_waiting(
    hass: HomeAssistant,
    *,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    name: str,
    action: str,
    data: dict[str, object],
    before: str,
) -> None:
    """The action ends at once and does not claim that nothing happened."""
    SlowOpenWB(broker, openwb)
    task = hass.async_create_task(act(hass, name, action, **data))
    await asyncio.sleep(0.01)
    broker.lose_connections()
    with pytest.raises(HomeAssistantError) as error:
        await task
    assert error.value.translation_key == "connection_lost"
    assert state_of(hass, name) == STATE_UNAVAILABLE
    broker.restore_connections()
    await hass.async_block_till_done()
    assert state_of(hass, name) == before


@pytest.mark.usefixtures("loaded_entry")
@pytest.mark.parametrize(("name", "action", "data", "before"), TYPICAL)
async def test_publishing_fails(
    hass: HomeAssistant,
    *,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    name: str,
    action: str,
    data: dict[str, object],
    before: str,
) -> None:
    """A broker that does not take the message is reported."""
    with (
        patch.object(FakeConnection, "_publish", side_effect=CannotConnectError),
        pytest.raises(HomeAssistantError) as error,
    ):
        await act(hass, name, action, **data)
    assert error.value.translation_key == "connection_lost"
    assert state_of(hass, name) == before
    # Nothing is left of it.
    await act(hass, "chargepoint_2_time_charging", "turn_on")
    template = json.loads(broker.published[-1][1])
    assert template[CM] == openwb.values["chargepoint/2/set/charge_template"][CM]
    assert template[CM]["selected"] == "pv_charging"
    assert template[CM]["instant_charging"]["current"] == 16


@pytest.mark.usefixtures("all_entities_enabled")
async def test_nothing_is_sent_to_a_stopped_openwb(
    hass: HomeAssistant, broker: FakeBroker, loaded_entry: MockConfigEntry
) -> None:
    """A bridge could deliver it much later."""
    loaded_entry.runtime_data._set_available(False)
    calls: list[Callable[[], Any]] = []
    for platform, action, data in (
        ("lock", "async_lock", ()),
        ("button", "async_press", ()),
        ("switch", "async_turn_on", ()),
        ("number", "async_set_native_value", (10,)),
        ("select", "async_select_option", ("stop",)),
    ):
        # Home Assistant skips unavailable entities, so ask the entities directly.
        component = hass.data["entity_components"][platform]
        calls += [
            lambda entity=entity, action=action, data=data: getattr(entity, action)(
                *data
            )
            for entity in component.entities
            # The daily search is a setting of Home Assistant.
            if (platform, entity.entity_description.key) != ("switch", "search_updates")
        ]
    assert len(calls) > 20
    for call in calls:
        with pytest.raises(HomeAssistantError):
            await call()
    assert broker.published == []


@pytest.mark.usefixtures("loaded_entry")
async def test_lock_and_unlock_quickly(
    hass: HomeAssistant, broker: FakeBroker, openwb: SimulatedOpenWB
) -> None:
    """Each action gets its own answer, and the last one wins."""
    slow = SlowOpenWB(broker, openwb)
    lock = hass.async_create_task(act(hass, "chargepoint_2_lock", "lock"))
    unlock = hass.async_create_task(act(hass, "chargepoint_2_lock", "unlock"))
    await asyncio.sleep(0.01)
    slow.answer(1)
    await lock
    assert state_of(hass, "chargepoint_2_lock") == "locked"
    await asyncio.sleep(0.01)
    assert not unlock.done()
    slow.answer()
    await unlock
    assert state_of(hass, "chargepoint_2_lock") == "unlocked"


# Vehicles


def vehicles(*names: str | None) -> list[Element]:
    """Return vehicles with these names."""
    return [
        Element(ElementKey(ElementKind.VEHICLE, number), name, "")
        for number, name in enumerate(names)
    ]


@pytest.mark.parametrize(
    ("names", "options"),
    [
        (("Car", "Bike"), ["Car", "Bike"]),
        (("Car", "Bike", "Car"), ["Car (0)", "Bike", "Car (2)"]),
        ((None, "Car", None), ["ID 0", "Car", "ID 2"]),
        # A name that looks like another one with its ID
        (("Car", "Car", "Car (0)"), ["Car (0)", "Car (1)", "Car (0) (2)"]),
        ((None, "ID 0"), ["ID 0", "ID 0 (1)"]),
        ((), []),
    ],
)
def test_vehicle_options(names: tuple[str | None, ...], options: list[str]) -> None:
    """Each option means exactly one vehicle."""
    assert vehicle_options(vehicles(*names)) == {
        option: number for number, option in enumerate(options)
    }


@pytest.mark.usefixtures("loaded_entry")
async def test_vehicles_come_and_go(
    hass: HomeAssistant, broker: FakeBroker, openwb: SimulatedOpenWB
) -> None:
    """The options follow openWB, and an old one cannot mean another vehicle.

    openWB can also assign a vehicle that has no device in Home Assistant.
    """

    def options() -> object:
        state = hass.states.get(entity_id(hass, "chargepoint_2_vehicle") or "")
        assert state is not None
        return state.attributes["options"]

    assert options() == ["Example car", "Second car"]
    twin = openwb.add_vehicle("Second car")
    await hass.async_block_till_done()
    assert options() == ["Example car", "Second car (1)", f"Second car ({twin})"]
    with pytest.raises(ServiceValidationError):
        await act(hass, "chargepoint_2_vehicle", "select_option", option="Second car")
    state = await act(
        hass,
        "chargepoint_2_vehicle",
        "select_option",
        option=f"Second car ({twin})",
    )
    assert broker.published == [("openWB/set/chargepoint/2/config/ev", str(twin))]
    assert state is not None
    assert state.state == f"Second car ({twin})"

    openwb.remove_vehicle(1)
    await hass.async_block_till_done()
    assert options() == ["Example car", "Second car"]
    assert state_of(hass, "chargepoint_2_vehicle") == "Second car"
    openwb.remove_vehicle(twin)
    await hass.async_block_till_done()
    assert options() == ["Example car"]
    assert state_of(hass, "chargepoint_2_vehicle") == STATE_UNKNOWN


@pytest.mark.usefixtures("loaded_entry")
async def test_vehicle_that_just_disappeared(
    hass: HomeAssistant, broker: FakeBroker, openwb: SimulatedOpenWB
) -> None:
    """The entity checks the option again when it sends."""
    entity = hass.data["entity_components"]["select"].get_entity(
        entity_id(hass, "chargepoint_2_vehicle")
    )
    assert entity is not None
    openwb.remove_vehicle(1)
    with pytest.raises(ServiceValidationError) as error:
        await entity.async_select_option("Second car")
    assert error.value.translation_key == "unknown_option"
    assert broker.published == []


def state_of_template(hass: HomeAssistant, vehicle: int = 0) -> tuple[str, object]:
    """Return the state and the options of a vehicle's charge template."""
    state = hass.states.get(entity_id(hass, f"vehicle_{vehicle}_charge_template") or "")
    assert state is not None
    return state.state, state.attributes["options"]


@pytest.mark.usefixtures("loaded_entry")
async def test_templates_come_and_go(
    hass: HomeAssistant, broker: FakeBroker, openwb: SimulatedOpenWB
) -> None:
    """The options follow openWB, and equal names stay apart."""
    first, second = "Example profile 0", "Example profile 1"
    assert state_of_template(hass) == (first, [first, second])
    assert state_of_template(hass, 1) == (second, [first, second])
    twin = openwb.add_template(second)
    await hass.async_block_till_done()
    options = [first, f"{second} (1)", f"{second} ({twin})"]
    assert state_of_template(hass, 1) == (options[1], options)
    await act(
        hass, "vehicle_0_charge_template", "select_option", option=f"{second} ({twin})"
    )
    assert broker.published == [("openWB/set/vehicle/0/charge_template", str(twin))]
    openwb.rename_template(twin, "Renamed")
    await hass.async_block_till_done()
    assert state_of_template(hass) == ("Renamed", [first, second, "Renamed"])
    # openWB gives the vehicle its first template instead of a deleted one.
    openwb.remove_template(twin)
    await hass.async_block_till_done()
    assert state_of_template(hass) == (first, [first, second])
    openwb._set("vehicle/template/charge_template/1", {"id": 1})
    openwb._set("vehicle/template/charge_template/x", {"id": 9, "name": "No ID"})
    openwb._set("vehicle/x/charge_template", 1)
    await hass.async_block_till_done()
    assert state_of_template(hass) == (first, [first, "ID 1"])


@pytest.mark.usefixtures("loaded_entry")
async def test_only_known_templates_are_written(
    hass: HomeAssistant, broker: FakeBroker, openwb: SimulatedOpenWB
) -> None:
    """An ID that openWB has not sent on this connection cannot be chosen."""
    entity = hass.data["entity_components"]["select"].get_entity(
        entity_id(hass, "vehicle_0_charge_template")
    )
    assert entity is not None
    openwb.remove_template(1)
    broker.lose_connections()
    for option in ("Example profile 0", "Example profile 1", "1"):
        with pytest.raises(ServiceValidationError) as error:
            await entity.async_select_option(option)
        assert error.value.translation_key == "unknown_option"
    broker.restore_connections()
    await hass.async_block_till_done()
    with pytest.raises(ServiceValidationError):
        await entity.async_select_option("Example profile 1")
    assert broker.published == []
    # It is shown as unknown if openWB does not say which templates there are.
    openwb._set("vehicle/0/charge_template", 7)
    await hass.async_block_till_done()
    assert state_of_template(hass) == (STATE_UNKNOWN, ["Example profile 0"])


async def test_units(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    """The price is per kWh, currents are in A."""
    for name, unit in (
        ("chargepoint_2_eco_max_price", "€/kWh"),
        ("chargepoint_2_eco_current", "A"),
        ("chargepoint_2_eco_limit_energy", "kWh"),
        ("counter_1_max_total_power", "W"),
    ):
        state = hass.states.get(entity_id(hass, name) or "")
        assert state is not None
        assert state.attributes[ATTR_UNIT_OF_MEASUREMENT] == unit


@pytest.mark.usefixtures("all_entities_enabled")
async def test_only_known_topics_are_written(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """All controls together use each command, and nothing else."""
    for name, _before, action, data, *_ in PLAIN[:1] + PLAIN[2:]:
        await act(hass, name, action, **data)
    for name, _before, change, *_ in TEMPLATE:
        await act(hass, f"chargepoint_2_{name}", change[0], **change[1])
    await act(hass, "vehicle_0_update_soc", "press")
    await act(hass, "chargepoint_2_vehicle", "select_option", option="Second car")
    openwb.release("2.5.0")
    await act(hass, "search_updates", "press")
    openwb._set("chargepoint/2/get/charge_state", False)
    openwb.update_fails = True
    with patch("custom_components.openwb2.updates.SETTLE", 0):
        update = asyncio.create_task(act(hass, "software", "install"))
        await asyncio.sleep(0.1)
        openwb.begin_restart()
        with pytest.raises(HomeAssistantError):
            await update
    topics = {topic.removeprefix("openWB/") for topic, _ in broker.published}
    used = {command.topic for t in topics for command in COMMANDS if command.matches(t)}
    assert all(any(command.matches(topic) for command in COMMANDS) for topic in topics)
    assert used == {command.topic for command in COMMANDS}

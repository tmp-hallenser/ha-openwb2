"""Test every sensor and binary sensor with the data of the simulated openWB."""

import json
from pathlib import Path
import re

from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.sensor import (
    ATTR_STATE_CLASS,
    SensorDeviceClass,
    SensorStateClass,
)
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.openwb2.binary_sensor import BINARY_SENSORS, LIMITED
from custom_components.openwb2.elements import BRANCHES, ElementKind
from custom_components.openwb2.sensor import LIMITED_SINCE, SENSORS
from dev.openwb import SimulatedOpenWB
from scripts.live_check import TOPICS

from .common import entity_id, state_of
from .fake import FakeBroker

TESTS = Path(__file__).parent
DESCRIPTIONS = (*SENSORS, *BINARY_SENSORS)

# State and unit of each entity, by the unique ID without the serial number
EXPECTED = {
    "home_consumption": ("420", "W"),
    "home_consumption_today": ("5.1", "kWh"),
    "charging_power_total": ("6900", "W"),
    "charged_total": ("1500.0", "kWh"),
    "pv_power_total": ("3200", "W"),
    "pv_today": ("9.8", "kWh"),
    "pv_total": ("7400.0", "kWh"),
    "battery_power_total": ("800", "W"),
    "battery_soc_total": ("63", "%"),
    "battery_charged_today": ("3.0", "kWh"),
    "battery_discharged_today": ("1.2", "kWh"),
    "pv_month": ("210.0", "kWh"),
    "pv_year": ("5100.0", "kWh"),
    "pv_forecast_today": ("18.4", "kWh"),
    "pv_forecast_tomorrow": ("23.75", "kWh"),
    "electricity_price": ("0.285", "EUR/kWh"),
    "ip_address": ("192.0.2.10", None),
    "chargepoint_2_charging_power": ("6900", "W"),
    "chargepoint_2_power_l1": ("2290.0", "W"),
    "chargepoint_2_power_l2": ("2310.0", "W"),
    "chargepoint_2_power_l3": ("2300.0", "W"),
    "chargepoint_2_current_l1": ("9.9", "A"),
    "chargepoint_2_current_l2": ("10.1", "A"),
    "chargepoint_2_current_l3": ("10.0", "A"),
    "chargepoint_2_voltage_l1": ("230.0", "V"),
    "chargepoint_2_voltage_l2": ("231.0", "V"),
    "chargepoint_2_voltage_l3": ("229.0", "V"),
    "chargepoint_2_charged_today": ("4.2", "kWh"),
    "chargepoint_2_charged_total": ("1500.0", "kWh"),
    "chargepoint_2_discharged_today": ("0.3", "kWh"),
    "chargepoint_2_discharged_total": ("12.0", "kWh"),
    "chargepoint_2_charged_since_plugged": ("3.5", "kWh"),
    "chargepoint_2_range_charged": ("20.6", "km"),
    "chargepoint_2_charged_from_grid": ("0.7", "kWh"),
    "chargepoint_2_charged_from_pv": ("2.3", "kWh"),
    "chargepoint_2_charged_from_battery": ("0.5", "kWh"),
    "chargepoint_2_charged_from_chargepoints": ("0.0", "kWh"),
    "chargepoint_2_charging_costs": ("0.4321", "EUR"),
    "chargepoint_2_charging_time": ("30.0", "min"),
    "chargepoint_2_soc_at_start": ("44", "%"),
    "chargepoint_2_frequency": ("50.01", "Hz"),
    "chargepoint_2_vehicle_name": ("Example car", None),
    "chargepoint_2_charge_template_name": ("Example profile 0", None),
    "chargepoint_2_phases_in_use": ("3", None),
    "chargepoint_2_target_current": ("10", "A"),
    "chargepoint_2_status": ("Example status", None),
    "chargepoint_2_active_mode": ("pv_charging", None),
    "chargepoint_2_vehicle_soc": ("50", "%"),
    "chargepoint_2_rfid": (STATE_UNKNOWN, None),
    "chargepoint_2_plugged_in": ("on", None),
    "chargepoint_2_charging": ("on", None),
    "chargepoint_2_problem": ("off", None),
    "chargepoint_2_error_message": ("Kein Fehler.", None),
    "counter_1_power": ("-1800", "W"),
    "counter_1_power_l1": ("100.0", "W"),
    "counter_1_power_l2": ("110.0", "W"),
    "counter_1_power_l3": ("120.0", "W"),
    "counter_1_current_l1": ("0.4", "A"),
    "counter_1_current_l2": ("0.5", "A"),
    "counter_1_current_l3": ("0.5", "A"),
    "counter_1_voltage_l1": ("230.0", "V"),
    "counter_1_voltage_l2": ("231.0", "V"),
    "counter_1_voltage_l3": ("229.0", "V"),
    "counter_1_frequency": ("50.01", "Hz"),
    "counter_1_imported_today": ("2.1", "kWh"),
    "counter_1_exported_today": ("6.3", "kWh"),
    "counter_1_imported_total": ("3200.0", "kWh"),
    "counter_1_exported_total": ("5100.0", "kWh"),
    "counter_1_problem": ("off", None),
    "counter_1_error_message": ("Kein Fehler.", None),
    "inverter_4_power": ("3200", "W"),
    "inverter_4_produced_today": ("9.8", "kWh"),
    "inverter_4_produced_month": ("210.0", "kWh"),
    "inverter_4_produced_year": ("5100.0", "kWh"),
    "inverter_4_produced_total": ("7400.0", "kWh"),
    "inverter_4_problem": ("off", None),
    "inverter_4_error_message": ("Kein Fehler.", None),
    "battery_5_soc": ("64", "%"),
    "battery_5_power": ("800", "W"),
    "battery_5_charged_today": ("3.0", "kWh"),
    "battery_5_discharged_today": ("1.2", "kWh"),
    "battery_5_charged_total": ("900.0", "kWh"),
    "battery_5_discharged_total": ("810.0", "kWh"),
    "battery_5_problem": ("off", None),
    "battery_5_error_message": ("Kein Fehler.", None),
    "consumer_6_power": ("350", "W"),
    "consumer_6_consumed_today": ("1.7", "kWh"),
    "consumer_6_consumed_total": ("640.0", "kWh"),
    "consumer_6_exported_total": ("0.0", "kWh"),
    "consumer_6_power_l1": ("350.0", "W"),
    "consumer_6_power_l2": ("0.0", "W"),
    "consumer_6_power_l3": ("0.0", "W"),
    "consumer_6_current_l1": ("1.5", "A"),
    "consumer_6_current_l2": ("0.0", "A"),
    "consumer_6_current_l3": ("0.0", "A"),
    "consumer_6_voltage_l1": ("230.0", "V"),
    "consumer_6_voltage_l2": ("231.0", "V"),
    "consumer_6_voltage_l3": ("229.0", "V"),
    "consumer_6_active": ("on", None),
    "consumer_6_status": ("Example state", None),
    "consumer_6_problem": ("off", None),
    "consumer_6_error_message": ("Kein Fehler.", None),
    "vehicle_0_soc": ("50", "%"),
    "vehicle_0_range": ("210", "km"),
    "vehicle_0_odometer": ("45210", "km"),
    "vehicle_0_problem": ("off", None),
    "vehicle_0_error_message": ("Kein Fehler.", None),
    "io_0_digital_input_DI1": ("off", None),
    "io_0_digital_output_DO8": ("off", None),
    "io_0_analog_input_AI3": ("2500", None),
    "io_0_problem": ("off", None),
    "io_0_error_message": ("Kein Fehler.", None),
}


def test_stored_unique_ids(
    entity_registry: er.EntityRegistry, loaded_entry: MockConfigEntry
) -> None:
    """A changed unique ID would leave users with a dead and a new entity.

    New entities are added to the list; existing lines must never change.
    """
    stored = (TESTS / "unique_ids.txt").read_text(encoding="utf-8").splitlines()
    assert stored == sorted(
        f"{entity.domain} {entity.unique_id}"
        for entity in er.async_entries_for_config_entry(
            entity_registry, loaded_entry.entry_id
        )
    )


@pytest.mark.usefixtures("all_entities_enabled")
async def test_states(
    hass: HomeAssistant, openwb: SimulatedOpenWB, loaded_entry: MockConfigEntry
) -> None:
    """Every entity shows the value of its own topic in the right unit."""
    for name, (value, unit) in EXPECTED.items():
        state = hass.states.get(entity_id(hass, name) or "")
        assert state is not None, name
        assert (state.state, state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)) == (
            value,
            unit,
        ), name
    updated = openwb.values["vehicle/0/get/soc_timestamp"]
    shown = dt_util.parse_datetime(state_of(hass, "vehicle_0_soc_updated") or "")
    assert shown is not None
    assert abs(shown.timestamp() - updated) <= 1

    # The table above has an example of every description.
    names = {
        re.sub(r"(_|^)\d+_", "_", re.sub(r"_[AD][IO]\d$", "", name))
        for name in EXPECTED
    }
    # The Dimm- & Control-Kit has no analogue output, see test_io.py.
    assert names | {"vehicle_soc_updated", "io_analog_output"} == {
        f"{d.kind}_{d.key}" if d.kind else d.key for d in DESCRIPTIONS
    }


def spec_rows() -> list[tuple[ElementKind | None, set[str], str]]:
    """Return kind, keys and complete text of the rows for read-only entities."""
    text = (TESTS.parent / "SPEC.md").read_text(encoding="utf-8")
    sections: dict[str, ElementKind | None] = {
        "7.1": None,
        "7.2": ElementKind.CHARGEPOINT,
        "7.5": ElementKind.COUNTER,
        "7.6": None,
        "7.7": None,
        "7.10": ElementKind.IO,
    }
    rows = []
    for number, default in sections.items():
        section = text.split(f"\n### {number} ")[1].split("\n### ")[0]
        for line in section.splitlines():
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            kind = default
            if cells[0].lower() in {str(kind) for kind in ElementKind}:
                kind = ElementKind(cells.pop(0).lower())
            if len(cells) > 2 and "sensor" in cells[1]:
                keys = set()
                for key in re.findall(r"`([\w.]+)`", cells[0]):
                    if key.endswith("_l1..3"):
                        keys |= {f"{key[:-6]}_l{phase}" for phase in (1, 2, 3)}
                    else:
                        keys.add(key)
                rows.append((kind, keys, line))
    return rows


def test_specification() -> None:
    """Entities, topics and defaults are those in SPEC.md, section 7."""
    rows = spec_rows()
    described = (*DESCRIPTIONS, LIMITED, LIMITED_SINCE)
    assert sum(len(keys) for _, keys, _ in rows) == len(described)
    for description in described:
        kind = description.kind
        (row,) = (
            line
            for found, keys, line in rows
            if found is kind and description.key in keys
        )
        base = "openWB/" if kind is None else f"openWB/{BRANCHES[kind]}/<id>/"
        for topic in description.topics:
            if topic == "get/fault_str" and topic != description.topics[0]:
                # Section 7.9 says once for all kinds where the text comes from.
                continue
            assert f"`{base}{topic}`" in row or f"`{topic}`" in row, description.key
        off = re.search(r"\boff\b", row) is not None
        only_voltage = "voltage off" in row
        if only_voltage:
            off = description.key.startswith("voltage")
        assert description.entity_registry_enabled_default is not off, description.key
        condition = re.search(r"if `openWB/([\w/]+/configured)`", row)
        needed = description.condition.topic if description.condition else None
        assert needed == (condition[1] if condition else None)


def test_topics() -> None:
    """The live check looks for every topic an entity needs."""
    for description in DESCRIPTIONS:
        branch = f"{BRANCHES[description.kind]}/+/" if description.kind else ""
        for topic in description.topics:
            assert f"{branch}{topic}" in TOPICS


@pytest.mark.usefixtures("all_entities_enabled")
async def test_energy_dashboard(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    """Energies can be added up although some start again at midnight.

    A forecast cannot: nobody has produced it yet.
    """
    energies = [
        state
        for state in hass.states.async_all("sensor")
        if state.attributes.get(ATTR_DEVICE_CLASS) == SensorDeviceClass.ENERGY
    ]
    forecasts = {entity_id(hass, f"pv_forecast_{day}") for day in ("today", "tomorrow")}
    assert energies
    for state in energies:
        assert state.attributes.get(ATTR_STATE_CLASS) == (
            None if state.entity_id in forecasts else SensorStateClass.TOTAL_INCREASING
        )


@pytest.mark.usefixtures("all_entities_enabled")
@pytest.mark.parametrize(
    ("topic", "payload", "name", "expected"),
    [
        ("pv/4/get/power", "15", "inverter_4_power", "-15"),
        ("pv/get/power", "15", "pv_power_total", "-15"),
        ("chargepoint/2/set/rfid", '"0000"', "chargepoint_2_rfid", "0000"),
        ("chargepoint/2/get/fault_state", "1", "chargepoint_2_problem", "on"),
        ("vehicle/0/get/fault_state", "2", "vehicle_0_problem", "on"),
        ("chargepoint/2/get/plug_state", "false", "chargepoint_2_plugged_in", "off"),
        ("counter/3/get/imported", "0", "counter_3_imported_total", "0.0"),
        ("consumer/6/get/charge_state", "false", "consumer_6_active", "off"),
        ("system/ip_address", '"unknown"', "ip_address", STATE_UNKNOWN),
        ("vehicle/0/get/odometer", "null", "vehicle_0_odometer", STATE_UNKNOWN),
        # Prices can be negative.
        (
            "chargepoint/2/set/log",
            '{"costs": -0.1}',
            "chargepoint_2_charging_costs",
            "-0.1",
        ),
        (
            "chargepoint/2/set/log",
            '{"soc_at_start": null}',
            "chargepoint_2_soc_at_start",
            STATE_UNKNOWN,
        ),
        (
            "chargepoint/2/set/log",
            '{"time_charged": null}',
            "chargepoint_2_charging_time",
            STATE_UNKNOWN,
        ),
        (
            "chargepoint/2/set/log",
            '{"charged_energy_by_source": {}}',
            "chargepoint_2_charged_from_pv",
            STATE_UNKNOWN,
        ),
        (
            "chargepoint/2/set/log",
            '{"charged_energy_by_source": null}',
            "chargepoint_2_charged_from_pv",
            STATE_UNKNOWN,
        ),
        (
            "chargepoint/2/get/connected_vehicle/info",
            '{"id": 1, "name": "Second car"}',
            "chargepoint_2_vehicle_name",
            "Second car",
        ),
        *(
            (
                "chargepoint/2/get/connected_vehicle/config",
                f'{{"chargemode": "{mode}"}}',
                "chargepoint_2_active_mode",
                expected,
            )
            for mode, expected in (
                ("time_charging", "time_charging"),
                ("bidi_charging", "bidi_charging"),
                ("later_added_mode", STATE_UNKNOWN),
            )
        ),
    ],
)
async def test_other_values(
    hass: HomeAssistant,
    *,
    broker: FakeBroker,
    loaded_entry: MockConfigEntry,
    topic: str,
    payload: str,
    name: str,
    expected: str,
) -> None:
    """Values that the simulated openWB does not have from the start."""
    broker.publish(f"openWB/{topic}", payload)
    await hass.async_block_till_done()
    assert state_of(hass, name) == expected


@pytest.mark.parametrize(
    ("topic", "name"),
    [
        ("chargepoint/2", "chargepoint_2"),
        ("counter/1", "counter_1"),
        ("bat/5", "battery_5"),
        ("pv/4", "inverter_4"),
        ("consumer/6", "consumer_6"),
        ("vehicle/0", "vehicle_0"),
        ("io/states/0", "io_0"),
    ],
)
async def test_problem_message(
    hass: HomeAssistant,
    broker: FakeBroker,
    loaded_entry: MockConfigEntry,
    topic: str,
    name: str,
) -> None:
    """The text of openWB explains the problem, as an attribute and on its own."""

    def message() -> object:
        state = hass.states.get(entity_id(hass, f"{name}_problem") or "")
        assert state is not None
        return state.attributes.get("message")

    assert message() == "Kein Fehler."
    broker.publish(f"openWB/{topic}/get/fault_str", '"Example fault"')
    assert message() == "Example fault"
    assert state_of(hass, f"{name}_error_message") == "Example fault"
    # The state of an entity has at most 255 characters.
    broker.publish(f"openWB/{topic}/get/fault_str", json.dumps("ä" * 256))
    assert message() == state_of(hass, f"{name}_error_message") == "ä" * 254 + "…"
    broker.publish(f"openWB/{topic}/get/fault_str", "")
    assert message() is None
    assert state_of(hass, f"{name}_error_message") == STATE_UNKNOWN


async def test_charging_time(
    hass: HomeAssistant,
    broker: FakeBroker,
    loaded_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """While charging, openWB sends only when it began."""
    now = dt_util.utcnow().timestamp()
    freezer.move_to(dt_util.utc_from_timestamp(now))
    for start, minutes in ((now - 600, "40.0"), (now + 5, "30.0"), (None, "30.0")):
        log = {"time_charged": 1800, "timestamp_start_charging": start}
        broker.publish("openWB/chargepoint/2/set/log", json.dumps(log))
        assert state_of(hass, "chargepoint_2_charging_time") == minutes


@pytest.mark.usefixtures("all_entities_enabled")
async def test_miles(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """The unit that is set in openWB is only a label there; values stay in km."""
    broker.publish("openWB/general/range_unit", '"mi"')
    topic = "chargepoint/2/get/connected_vehicle/soc"
    openwb._set(topic, {**openwb.values[topic], "range_unit": "mi"})
    await hass.async_block_till_done()
    for name in (
        "vehicle_0_range",
        "vehicle_0_odometer",
        "chargepoint_2_range_charged",
    ):
        state = hass.states.get(entity_id(hass, name) or "")
        assert state is not None
        value, unit = EXPECTED[name]
        assert (state.state, state.attributes[ATTR_UNIT_OF_MEASUREMENT]) == (
            value,
            unit,
        )


@pytest.mark.usefixtures("all_entities_enabled")
@pytest.mark.parametrize(
    "payload",
    [
        "null",
        "",
        "no JSON",
        "{",
        "NaN",
        "1e400",
        "[]",
        "{}",
        "[null, null, null]",
        '[{"a": 1}]',
        "[" * 100_000,
        '{"chargemode": 5, "soc": "x", "range_charged": [], "imported_since_plugged": {}}',
    ],
    ids=lambda payload: payload[:12],
)
async def test_unusable_values(
    hass: HomeAssistant,
    *,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    payload: str,
) -> None:
    """Values without sense are unknown, never 0, and do not fill the log."""
    caplog.clear()
    topics = {
        topic
        for topic in broker.retained
        for description in DESCRIPTIONS
        if topic.endswith(f"/{description.topics[0]}")
    }
    # Whether consumption is limited does not come from these topics.
    openwb.remove_io_action(0)
    for _ in range(2):
        for topic in topics:
            broker.publish(topic, payload)
        await hass.async_block_till_done()
    states = [
        state
        for state in hass.states.async_all()
        if state.entity_id.split(".")[0] in ("sensor", "binary_sensor")
    ]
    assert len(states) > len(DESCRIPTIONS)
    assert {state.state for state in states} == {STATE_UNKNOWN}
    # Asyncio complains if this test runs on a slow computer. That a charge template
    # is unusable matters to the controls, see test_charge_template.py.
    ignored = ("asyncio", "custom_components.openwb2.charge_template")
    assert [r for r in caplog.records if r.name not in ignored] == []

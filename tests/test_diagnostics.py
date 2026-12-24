"""Test that diagnostics are useful and contain nothing private."""

import json
import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.openwb2.connection import topic_matches
from custom_components.openwb2.elements import ElementKey, ElementKind
from custom_components.openwb2.selection import Selection
from dev.openwb import IP_ADDRESS, MAC_ADDRESS, SERIAL_NUMBER, SimulatedOpenWB

from .common import ALL_DESCRIPTIONS, act, entity_id
from .fake import CERTIFICATE, HOST, OTHER_CERTIFICATE, PASSWORD, USERNAME, FakeBroker

# Every made-up private value contains one of these.
PRIVATE = "Secret"
PRIVATE_NUMBER = 7612345


async def load(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set up an entry."""
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def download(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, entry: MockConfigEntry
) -> tuple[Any, str]:
    """Return our diagnostics and the complete file as text."""
    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    client = await hass_client()
    response = await client.get(f"/api/diagnostics/config_entry/{entry.entry_id}")
    disposition = response.headers["Content-Disposition"]
    return data, f"{disposition}\n{await response.text()}"


@pytest.mark.usefixtures("all_entities_enabled")
async def test_content(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    *,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """They show the state of everything and what openWB sent."""
    new = openwb.add("bat", "Undecided battery")
    Selection.from_entry(loaded_entry).changed(
        declined=[ElementKey(ElementKind.COUNTER, 3)]
    ).async_store(hass, loaded_entry)
    broker.publish("openWB/bat/5/get/soc", "")
    broker.publish("openWB/bat/5/get/power", '"800"')
    broker.publish("openWB/bat/5/get/imported", "no JSON")
    broker.publish("openWB/bat/5/get/exported", "NaN")
    broker.publish("openWB/consumer/6/get/state_str", "5")
    broker.publish("openWB/chargepoint/2/get/fault_str", "true")
    broker.publish("openWB/counter/1/get/voltages", "[230, null, {}, 1, 2]")
    broker.publish("openWB/vehicle/0/get/soc", "[]")
    broker.publish("openWB/vehicle/0/get/range", '{"soc": [1], "a": 1}')
    broker.publish("openWB/vehicle/1/get/range", "true")
    await hass.async_block_till_done()
    data, file = await download(hass, hass_client, loaded_entry)

    assert data["entry"] == {"state": "loaded", "error": None}
    assert data["settings"] == {
        "port": 8883,
        "encryption": "tls_pinned",
        "default_prefix": True,
        "login": False,
    }
    assert data["openwb"] == {
        "connected": True,
        "mqtt_version": "5",
        "available": True,
        "version": "2.4.0",
        "user_management": False,
        "allowed_areas": [
            "ActiveBatControlConfiguration",
            "IoConfiguration",
            "LoadManagementConfiguration",
            "Support",
            "SystemConfiguration",
            "VehicleConfiguration",
        ],
        "grid_meter": "counter_1",
        "temporary_charge_templates": True,
        "chargepoints_32a": [],
        "elements": [
            "battery_5",
            f"battery_{new}",
            "chargepoint_2",
            "consumer_6",
            "counter_1",
            "counter_3",
            "inverter_4",
            "io_0",
            "vehicle_0",
            "vehicle_1",
        ],
        "devices": {
            "chargepoint": {"added": 1, "declined": 0, "new": 0},
            "counter": {"added": 1, "declined": 1, "new": 0},
            "battery": {"added": 1, "declined": 0, "new": 1},
            "inverter": {"added": 1, "declined": 0, "new": 0},
            "consumer": {"added": 1, "declined": 0, "new": 0},
            "vehicle": {"added": 2, "declined": 0, "new": 0},
            "io": {"added": 1, "declined": 0, "new": 0},
        },
    }
    assert data["disabled_entities"] == []
    assert data["failed_commands"] == []
    planned = data["updates"].pop("next_search")
    assert dt_util.parse_datetime(planned, raise_on_error=True) > dt_util.utcnow()
    assert data["updates"] == {
        "daily_search": True,
        "last_search": None,
        "installing": False,
        "installing_from_here": False,
        "last_installation": None,
        "charging": True,
        "update_held_back": False,
    }
    entities = data["entities"]
    assert entities["sensor.openwb.home_consumption"] == {
        "state": "420",
        "received": {"counter/set/home_consumption": 420},
    }
    assert entities["sensor.chargepoint_2.active_mode"] == {
        "state": "pv_charging",
        "received": {
            "get/connected_vehicle/config": {
                "chargemode": "pv_charging",
                "other_fields": 3,
            }
        },
    }
    assert entities["sensor.chargepoint_2.status"] == {
        "state": "text",
        "received": {"get/state_str": "text"},
    }
    # The names of the vehicle and its template, and the address
    for name, topic, content in (
        ("chargepoint_2.vehicle_name", "get/connected_vehicle/info", "object"),
        ("chargepoint_2.charge_template_name", "set/charge_template", "object"),
        ("chargepoint_2.error_message", "get/fault_str", "true or false"),
        ("openwb.ip_address", "system/ip_address", "text"),
    ):
        state = "unknown" if name.endswith("error_message") else "text"
        assert entities[f"sensor.{name}"] == {
            "state": state,
            "received": {topic: content},
        }
    assert entities["sensor.openwb.electricity_price"] == {
        "state": "0.285",
        "received": {"optional/ep/get/prices": {"other_fields": 24}},
    }
    assert entities["sensor.chargepoint_2.charging_costs"] == {
        "state": "0.4321",
        "received": {
            "set/log": {
                "charged_energy_by_source": "object",
                "costs": 0.4321,
                "imported_since_plugged": 3500,
                "range_charged": 20.6,
                "soc_at_start": 44,
                "time_charged": 1800,
                "other_fields": 7,
            }
        },
    }
    for secret in ("Example", IP_ADDRESS):
        assert secret not in file
    assert entities["sensor.chargepoint_2.rfid"] == {
        "state": "unknown",
        "received": {"set/rfid": None},
    }
    assert entities["binary_sensor.chargepoint_2.problem"] == {
        "state": "off",
        "received": {"get/fault_state": 0, "get/fault_str": "true or false"},
    }

    def received(name: str) -> object:
        (content,) = entities[f"sensor.{name}"]["received"].values()
        return content

    assert entities["sensor.battery_5.soc"]["state"] == "unknown"
    assert received("battery_5.soc") == "cleared"
    assert received("battery_5.power") == "text"
    assert received("battery_5.charged_total") == "not JSON"
    assert received("battery_5.discharged_total") == "unusable number"
    assert received("consumer_6.status") == "number"
    assert received("counter_1.voltage_l1") == [230, None, "object", "2 more"]
    assert received("vehicle_0.soc") == []
    assert received("vehicle_0.range") == {"soc": "list", "other_fields": 1}
    assert received("vehicle_1.range") is True
    counter = entities["binary_sensor.counter_1.problem"]["received"]
    assert counter == {"get/fault_state": 0, "get/fault_str": "text"}


@pytest.mark.usefixtures("all_entities_enabled")
async def test_controls(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    loaded_entry: MockConfigEntry,
) -> None:
    """They show settings, but neither names nor when someone leaves."""
    data, file = await download(hass, hass_client, loaded_entry)
    states = {name: entity["state"] for name, entity in data["entities"].items()}
    for name, state in {
        "button.vehicle_0.update_soc": "unknown",
        "datetime.chargepoint_2.plan_departure": "time",
        "lock.chargepoint_2.lock": "unlocked",
        "number.chargepoint_2.instant_current": "16",
        "number.counter_1.max_total_power": "11000",
        "select.chargepoint_2.charge_mode": "pv_charging",
        "select.chargepoint_2.vehicle": "text",
        "select.openwb.battery_mode": "ev_mode",
        "switch.chargepoint_2.time_charging": "off",
    }.items():
        assert states[name] == state, name
    assert data["entities"]["select.openwb.battery_mode"]["received"] == {
        "general/chargemode_config/bat/mode": "ev_mode"
    }
    for secret in ("Example", "Second car", "07:00"):
        assert secret not in file


async def test_failed_commands(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """They tell what failed and why, but not for what or with which value."""
    openwb.rename(2, f"{PRIVATE} chargepoint")
    openwb._set("vehicle/1/name", f"{PRIVATE} car")
    openwb._clear("system/security/access/IoConfiguration")
    broker.publish(f"openWB/system/security/access/{PRIVATE}", "true")
    broker.refused = ["set/#"]
    await hass.async_block_till_done()
    for name, action, value in (
        *(("chargepoint_2_lock", "lock", {}),) * 9,
        (
            "chargepoint_2_vehicle",
            "select_option",
            {"option": f"{PRIVATE} car"},
        ),
        ("counter_1_max_total_power", "set_value", {"value": 7654}),
        ("chargepoint_2_instant_current", "set_value", {"value": 13}),
    ):
        with pytest.raises(HomeAssistantError):
            await act(hass, name, action, **value)
    with pytest.raises(HomeAssistantError):
        await loaded_entry.runtime_data.updates.async_search()
    with pytest.raises(HomeAssistantError):
        await loaded_entry.runtime_data.updates.async_install()
    data, file = await download(hass, hass_client, loaded_entry)
    assert "IoConfiguration" not in data["openwb"]["allowed_areas"]
    failed = data["failed_commands"]
    assert len(failed) == 10
    assert [(entry["command"], entry["reason"]) for entry in failed[-5:]] == [
        ("vehicle", "not_authorized"),
        ("max_total_power", "not_authorized"),
        ("charge_settings", "not_authorized"),
        ("search_updates", "not_authorized"),
        ("install_update", "no_update"),
    ]
    for entry in failed:
        assert set(entry) == {"command", "reason", "time"}
        assert (
            dt_util.parse_datetime(entry["time"], raise_on_error=True)
            <= dt_util.utcnow()
        )
    assert data["updates"]["last_search"]["result"] == "not_authorized"
    assert_public(file)
    assert "7654" not in file


async def test_missing_values(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    broker: FakeBroker,
    config_entry: MockConfigEntry,
) -> None:
    """They tell a missing topic from an unusable one, and what is disabled."""
    SimulatedOpenWB(broker.publish, missing=["bat/5/get/soc"])
    await load(hass, config_entry)
    # The user removed the state, but not the entity.
    entity = entity_id(hass, "battery_5_power")
    assert entity is not None
    hass.states.async_remove(entity)
    data, _ = await download(hass, hass_client, config_entry)
    assert data["entities"]["sensor.battery_5.soc"] == {
        "state": "unknown",
        "received": {"get/soc": "nothing received"},
    }
    assert data["entities"]["sensor.battery_5.power"]["state"] == "none"
    assert "sensor.chargepoint_2_rfid" in data["disabled_entities"]
    assert not any("rfid" in name for name in data["entities"])


def private_payloads(topic: str) -> list[str]:
    """Return payloads with private content in each possible form."""
    secret = f"{PRIVATE} {topic}"
    payloads = [
        json.dumps(secret),
        secret,
        json.dumps([secret, [secret], {secret: secret}]),
        json.dumps({secret: secret, "soc": secret, "chargemode": [secret]}),
        json.dumps({"soc": {secret: 1}, "timestamp": secret, "rfid": secret}),
    ]
    if topic.endswith(("rfid", "_str")):
        payloads += [json.dumps(PRIVATE_NUMBER), json.dumps([PRIVATE_NUMBER])]
    return payloads


@pytest.mark.usefixtures("all_entities_enabled")
@pytest.mark.parametrize("variant", range(7))
async def test_nothing_private(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    *,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    variant: int,
) -> None:
    """No private value gets in, wherever it is."""
    broker.accounts = {f"{PRIVATE} user": f"{PRIVATE} password"}
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        title=f"{PRIVATE} title",
        data={
            **config_entry.data,
            "username": f"{PRIVATE} user",
            "password": f"{PRIVATE} password",
        },
    )
    # Names of everything
    for element in range(1, 7):
        openwb.rename(element, f"{PRIVATE} element {element}")
    for vehicle in (0, 1):
        openwb._set(f"vehicle/{vehicle}/name", f"{PRIVATE} vehicle {vehicle}")
        openwb.rename_template(vehicle, f"{PRIVATE} template {vehicle}")
    openwb.rename_io_device(0, f"{PRIVATE} device")
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    name = entity_id(hass, "home_consumption")
    assert name is not None
    entity_registry.async_update_entity(
        name, name=f"{PRIVATE} name", new_entity_id="sensor.secret_entity"
    )

    # Every topic an entity reads, and those that are used internally
    broker.publish("openWB/system/version", json.dumps(f"2.4.0 {PRIVATE}"))
    for topic in list(broker.retained):
        for description in ALL_DESCRIPTIONS:
            for own in description.topics:
                if topic == f"openWB/{own}" or any(
                    topic_matches(f"openWB/{branch}/+/{own}", topic)
                    for branch in ("+", "io/states")
                ):
                    payloads = private_payloads(own)
                    broker.publish(topic, payloads[variant % len(payloads)])
    await hass.async_block_till_done()

    data, file = await download(hass, hass_client, config_entry)
    assert len(data["entities"]) > len(ALL_DESCRIPTIONS)
    assert data["openwb"]["version"] == "text"
    assert_public(file)
    for secret in (HOST, SERIAL_NUMBER, MAC_ADDRESS, IP_ADDRESS, CERTIFICATE):
        assert secret not in file


def assert_public(file: str) -> None:
    """Check that no made-up private value is in a file."""
    assert PRIVATE.lower() not in file.lower()
    assert str(PRIVATE_NUMBER) not in file


async def test_not_loaded(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    *,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """They also work, and tell the reason, if the setup fails.

    The repair notice contains two certificates. Home Assistant adds notices to
    the file, but not their data.
    """
    broker.certificate = OTHER_CERTIFICATE
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            **config_entry.data,
            "username": USERNAME,
            "password": PASSWORD,
            "prefix": f"{PRIVATE}/openWB",
        },
    )
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert issue_registry.issues
    data, file = await download(hass, hass_client, config_entry)
    assert data == {
        "entry": {"state": "setup_retry", "error": "certificate_changed"},
        "settings": {
            "port": 8883,
            "encryption": "tls_pinned",
            "default_prefix": False,
            "login": True,
        },
    }
    assert_public(file)
    for secret in (HOST, USERNAME, PASSWORD, "CERTIFICATE-----"):
        assert secret not in file
    for line in (CERTIFICATE + OTHER_CERTIFICATE).splitlines():
        assert line not in file


async def test_nothing_logged(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    loaded_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Creating them does not write private values into the log instead."""
    caplog.set_level(logging.DEBUG, "custom_components.openwb2")
    caplog.clear()
    await download(hass, hass_client, loaded_entry)
    assert not [r for r in caplog.records if "openwb2" in r.name]

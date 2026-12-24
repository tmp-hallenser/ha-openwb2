"""Test what all entities share: existence, availability and subscriptions."""

from datetime import timedelta
import logging

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.openwb2.connection import topic_matches
from custom_components.openwb2.elements import ELEMENT_TOPICS
from dev.openwb import SimulatedOpenWB

from .common import ALL_DESCRIPTIONS, add_devices, entity_id, state_of
from .fake import FakeBroker, FakeConnection

PV_TOTALS = ("pv_power_total", "pv_today", "pv_total")
BATTERY_TOTALS = ("battery_power_total", "battery_soc_total")


async def test_new_and_removed_elements(
    hass: HomeAssistant, openwb: SimulatedOpenWB, loaded_entry: MockConfigEntry
) -> None:
    """Entities follow their element without a restart."""
    battery = openwb.add("bat", "New battery", parent=1)
    vehicle = openwb.add_vehicle("New car")
    await hass.async_block_till_done()
    assert entity_id(hass, f"battery_{battery}_power") is None
    await add_devices(hass, loaded_entry, f"battery_{battery}", f"vehicle_{vehicle}")
    assert state_of(hass, f"battery_{battery}_power") == "800"
    assert state_of(hass, f"vehicle_{vehicle}_soc") == "50"

    openwb.remove(battery)
    openwb.remove_vehicle(vehicle)
    await hass.async_block_till_done()
    assert entity_id(hass, f"battery_{battery}_power") is None
    assert entity_id(hass, f"vehicle_{vehicle}_soc") is None
    assert state_of(hass, "battery_5_power") == "800"

    assert await hass.config_entries.async_unload(loaded_entry.entry_id)
    openwb.add("bat", "Later battery")


async def test_unavailable(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """All entities are unavailable without a connection and come back."""
    before = {state.entity_id: state.state for state in hass.states.async_all()}
    assert STATE_UNAVAILABLE not in before.values()
    caplog.set_level(logging.INFO)
    caplog.clear()

    broker.lose_connections()
    await hass.async_block_till_done()
    assert {s.state for s in hass.states.async_all()} == {STATE_UNAVAILABLE}

    broker.publish("openWB/bat/5/get/soc", "65")
    broker.restore_connections()
    await hass.async_block_till_done()
    after = {state.entity_id: state.state for state in hass.states.async_all()}
    battery = entity_id(hass, "battery_5_soc")
    assert battery is not None
    assert after == {**before, battery: "65"}
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


async def test_value_missing_after_reconnect(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """A value that is gone after a reconnect does not come back."""
    broker.lose_connections()
    broker.publish("openWB/bat/5/get/soc", "")
    broker.restore_connections()
    await hass.async_block_till_done()
    assert state_of(hass, "battery_5_soc") == STATE_UNKNOWN
    assert state_of(hass, "battery_5_power") == "800"


async def test_openwb_stops(
    hass: HomeAssistant, openwb: SimulatedOpenWB, loaded_entry: MockConfigEntry
) -> None:
    """Without a heartbeat, values are not shown, but also not forgotten.

    The broker is still connected and does not send them again.
    """
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=70), fire_all=True
    )
    await hass.async_block_till_done()
    assert state_of(hass, "battery_5_soc") == STATE_UNAVAILABLE
    openwb.tick()
    await hass.async_block_till_done()
    assert state_of(hass, "battery_5_soc") == "64"


async def test_totals_follow_configuration(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """Totals exist only while openWB has inverters or batteries."""
    renamed = entity_id(hass, "pv_total")
    assert renamed is not None
    entity_registry.async_update_entity(renamed, name="My roof")

    broker.publish("openWB/pv/config/configured", "false")
    await hass.async_block_till_done()
    assert all(entity_id(hass, name) is None for name in PV_TOTALS)
    assert hass.states.get(renamed) is None
    assert all(entity_id(hass, name) for name in BATTERY_TOTALS)
    assert entity_id(hass, "home_consumption")

    # Neither of these says anything about the configuration.
    for payload in ("", "null", "1"):
        broker.publish("openWB/pv/config/configured", payload)
        broker.publish("openWB/bat/config/configured", payload)
    await hass.async_block_till_done()
    assert all(entity_id(hass, name) is None for name in PV_TOTALS)
    assert all(entity_id(hass, name) for name in BATTERY_TOTALS)

    for _ in range(2):
        broker.publish("openWB/pv/config/configured", "true")
    await hass.async_block_till_done()
    assert state_of(hass, "pv_total") == "7400.0"
    # Settings of the user survive.
    entry = entity_registry.async_get(renamed)
    assert entry is not None
    assert entry.name == "My roof"


async def test_totals_change_quickly(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Removing and adding at once does not get mixed up."""
    broker.publish("openWB/pv/config/configured", "false")
    broker.publish("openWB/pv/config/configured", "true")
    await hass.async_block_till_done()
    assert state_of(hass, "pv_today") == "9.8"
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


async def test_totals_removed_while_not_running(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """Totals left from an earlier start are removed at the next one."""
    assert await hass.config_entries.async_unload(loaded_entry.entry_id)
    broker.publish("openWB/bat/config/configured", "false")
    assert await hass.config_entries.async_setup(loaded_entry.entry_id)
    await hass.async_block_till_done()
    assert all(entity_id(hass, name) is None for name in BATTERY_TOTALS)
    assert all(entity_id(hass, name) for name in PV_TOTALS)


def subscribed(broker: FakeBroker) -> set[str]:
    """Return the topics that the integration subscribed."""
    (connection,) = broker.connections
    assert isinstance(connection, FakeConnection)
    return set(connection._subscriptions._callbacks)


async def test_only_enabled_entities_subscribe(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """Personal data such as RFID tags stays on openWB unless wanted."""
    topics = subscribed(broker)
    assert "bat/5/get/soc" in topics
    assert "chargepoint/2/get/powers" in topics
    for unwanted in (
        "chargepoint/2/set/rfid",
        "chargepoint/2/get/voltages",
        "counter/1/get/powers",
        "vehicle/0/get/soc_timestamp",
        "vehicle/0/get/odometer",
        "chargepoint/2/get/frequency",
        "general/chargemode_config/bat/power_reserve",
    ):
        assert unwanted not in topics

    # Everything else is a topic from the descriptions or used internally.
    internal = {
        "system/time",
        "system/version",
        "system/security/user_management_active",
        "system/security/access/+",
        "counter/get/hierarchy",
        "pv/config/configured",
        "bat/config/configured",
        "optional/ep/configured",
        "optional/forecast/configured",
        "general/temporary_charge_templates_active",
        "vehicle/+/charge_template",
        "vehicle/template/charge_template/+",
        "io/action/+/config",
        "io/action/+/timestamp",
        "system/current_branch",
        "system/current_commit",
        "system/current_branch_commit",
        "system/available_branches",
        "system/update_in_progress",
        "system/boot_done",
        "chargepoint/+/get/charge_state",
        # To notice other inputs
        "system/io/0/config",
        # To notice another vehicle
        "chargepoint/2/config",
        "vehicle/0/soc_module/config",
        "vehicle/1/soc_module/config",
        *ELEMENT_TOPICS,
    }
    described = {topic for d in ALL_DESCRIPTIONS for topic in d.topics}
    for topic in topics - internal:
        assert any(
            topic == known
            or topic_matches(f"+/+/{known}", topic)
            or topic_matches(f"io/states/+/{known}", topic)
            for known in described
        ), topic

    rfid = entity_id(hass, "chargepoint_2_rfid")
    assert rfid is not None
    entity_registry.async_update_entity(rfid, disabled_by=None)
    await hass.config_entries.async_reload(loaded_entry.entry_id)
    await hass.async_block_till_done()
    assert "chargepoint/2/set/rfid" in subscribed(broker)

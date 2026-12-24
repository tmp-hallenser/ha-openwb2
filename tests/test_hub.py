"""Test devices and availability with a simulated openWB."""

from datetime import timedelta
import json
import logging
import time

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.typing import (
    MockHAClientWebSocket,
    WebSocketGenerator,
)

from custom_components.openwb2.const import DOMAIN
from custom_components.openwb2.elements import ElementKey, ElementKind
from custom_components.openwb2.hub import OpenWBHub
from custom_components.openwb2.selection import Selection
from dev.openwb import MAC_ADDRESS, SERIAL_NUMBER, SimulatedOpenWB

from .common import ELEMENTS, add_devices, entity_id
from .fake import FakeBroker


def find(
    registry: dr.DeviceRegistry, entry: MockConfigEntry, suffix: str
) -> dr.DeviceEntry | None:
    """Return a device by the last part of its identifier."""
    return registry.async_get_device_by_identifier(
        (DOMAIN, f"{SERIAL_NUMBER}{suffix}"), entry.entry_id
    )


def available(entry: MockConfigEntry) -> bool:
    """Return whether the entities of this entry would be available."""
    hub: OpenWBHub = entry.runtime_data
    return hub.available


def logged(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Return what the integration has written to the log, and clear it."""
    messages = [
        record.message
        for record in caplog.records
        if record.name.startswith("custom_components.openwb2")
        and record.levelno >= logging.INFO
    ]
    caplog.clear()
    return messages


async def wait(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: int
) -> None:
    """Let time pass."""
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def overview(
    registry: dr.DeviceRegistry, entry: MockConfigEntry
) -> dict[str, tuple[str | None, str | None]]:
    """Return name and model of all devices."""
    return {
        next(iter(device.identifiers))[1]: (device.name, device.model)
        for device in dr.async_entries_for_config_entry(registry, entry.entry_id)
    }


async def test_devices(
    device_registry: dr.DeviceRegistry, loaded_entry: MockConfigEntry
) -> None:
    """Every kind of element gets a device below the one of openWB."""
    assert overview(device_registry, loaded_entry) == {
        "sim00001": ("openWB", "Charge controller"),
        "sim00001_vehicle_0": ("Example car", "Vehicle"),
        "sim00001_vehicle_1": ("Second car", "Vehicle"),
        "sim00001_counter_1": ("Example grid meter", "Grid meter"),
        "sim00001_chargepoint_2": ("Example chargepoint", "Chargepoint"),
        "sim00001_counter_3": ("Example house meter", "Counter"),
        "sim00001_inverter_4": ("Example roof", "Inverter"),
        "sim00001_battery_5": ("Example battery", "Battery"),
        "sim00001_consumer_6": ("Example heat pump", "Consumer"),
        "sim00001_io_0": ("Example I/O device", "I/O device"),
    }
    hub = find(device_registry, loaded_entry, "")
    assert hub is not None
    assert hub.sw_version == "2.4.0"
    assert hub.manufacturer == "openWB"
    assert hub.serial_number == SERIAL_NUMBER
    assert hub.connections == {(dr.CONNECTION_NETWORK_MAC, MAC_ADDRESS)}
    chargepoint = find(device_registry, loaded_entry, "_chargepoint_2")
    assert chargepoint is not None
    assert chargepoint.via_device_id == hub.id


@pytest.mark.parametrize(
    ("serial_number", "mac_address"), [(SERIAL_NUMBER, "unknown"), (None, MAC_ADDRESS)]
)
async def test_unknown_identity(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    *,
    broker: FakeBroker,
    config_entry: MockConfigEntry,
    serial_number: str | None,
    mac_address: str,
) -> None:
    """What openWB does not know is left out."""
    SimulatedOpenWB(
        broker.publish, serial_number=serial_number, mac_address=mac_address
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=serial_number or mac_address,
        data=dict(config_entry.data),
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    hub = device_registry.async_get_device_by_identifier(
        (DOMAIN, entry.unique_id or ""), entry.entry_id
    )
    assert hub is not None
    assert hub.serial_number == serial_number
    assert bool(hub.connections) is (mac_address != "unknown")
    await hass.config_entries.async_unload(entry.entry_id)


async def test_new_renamed_and_removed_elements(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """Changes in openWB show up without a restart. A new element has to be added."""
    before = overview(device_registry, loaded_entry)
    battery = openwb.add("bat", "New battery", parent=1)
    vehicle = openwb.add_vehicle("New car")
    openwb.rename(battery, "New battery 2")
    assert overview(device_registry, loaded_entry) == before
    await add_devices(hass, loaded_entry, f"battery_{battery}", f"vehicle_{vehicle}")
    after = overview(device_registry, loaded_entry)
    assert after == {
        **before,
        f"sim00001_battery_{battery}": ("New battery 2", "Battery"),
        f"sim00001_vehicle_{vehicle}": ("New car", "Vehicle"),
    }

    openwb.rename(battery, "Renamed battery")
    device = find(device_registry, loaded_entry, f"_battery_{battery}")
    assert device is not None
    assert device.name == "Renamed battery"

    openwb.remove(battery)
    openwb.remove_vehicle(vehicle)
    assert overview(device_registry, loaded_entry) == before
    assert loaded_entry.options == {"added": ELEMENTS, "declined": []}
    # Neither an unknown element nor one that cannot be read changes anything.
    openwb._send("consumer/99/module", "")
    openwb._send("consumer/99/module", "null")
    assert overview(device_registry, loaded_entry) == before


async def test_element_without_name(
    device_registry: dr.DeviceRegistry,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """The fallback name comes from the translations."""
    openwb.rename(2, "")
    device = find(device_registry, loaded_entry, "_chargepoint_2")
    assert device is not None
    assert device.name == "Chargepoint 2"


async def test_grid_meter_changes(
    device_registry: dr.DeviceRegistry,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """The grid meter is always the first entry of the hierarchy."""
    hub: OpenWBHub = loaded_entry.runtime_data
    assert hub.grid_meter == ElementKey(ElementKind.COUNTER, 1)
    topic = "openWB/counter/get/hierarchy"
    broker.publish(topic, "nonsense")
    assert hub.grid_meter == ElementKey(ElementKind.COUNTER, 1)

    broker.publish(topic, json.dumps([{"id": 3, "type": "counter", "children": []}]))
    models = overview(device_registry, loaded_entry)
    assert models["sim00001_counter_1"][1] == "Counter"
    assert models["sim00001_counter_3"][1] == "Grid meter"

    broker.publish(topic, "[]")
    assert hub.grid_meter is None


async def test_availability(
    hass: HomeAssistant,
    *,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """OpenWB counts as stopped after 60 seconds without its time."""
    caplog.set_level(logging.INFO, "custom_components.openwb2")
    caplog.clear()
    hub: OpenWBHub = loaded_entry.runtime_data
    changes: list[bool] = []
    stop = hub.async_add_availability_listener(lambda: changes.append(hub.available))
    assert available(loaded_entry)

    for _ in range(6):
        freezer.tick(timedelta(seconds=50))
        openwb.tick()
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert changes == []

    for _ in range(3):
        await wait(hass, freezer, 61)
    assert changes == [False]

    broker.publish("openWB/system/time", "nonsense")
    assert not available(loaded_entry)
    openwb.tick()
    openwb.tick()
    assert changes == [False, True]
    assert logged(caplog) == [
        "openWB stopped sending values",
        "openWB is sending values again",
    ]
    stop()
    broker.lose_connections()
    assert not available(loaded_entry)
    assert len(changes) == 2


async def test_reconnect(
    hass: HomeAssistant,
    *,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """After a reconnect, a time stored long ago does not count."""
    caplog.set_level(logging.INFO, "custom_components.openwb2")
    caplog.clear()
    broker.lose_connections()
    assert not available(loaded_entry)
    broker.restore_connections()
    await hass.async_block_till_done()
    assert available(loaded_entry)

    broker.lose_connections()
    freezer.tick(timedelta(minutes=5))
    broker.restore_connections()
    await hass.async_block_till_done()
    assert not available(loaded_entry)
    assert logged(caplog) == []
    await wait(hass, freezer, 61)
    assert logged(caplog) == ["openWB stopped sending values"]

    # Another reconnect is no news.
    broker.lose_connections()
    broker.restore_connections()
    await wait(hass, freezer, 61)
    assert logged(caplog) == []
    openwb.tick()
    assert available(loaded_entry)
    openwb.tick()
    assert logged(caplog) == ["openWB is sending values again"]

    # Without a connection, it is not openWB that is missing.
    broker.lose_connections()
    await wait(hass, freezer, 61)
    assert logged(caplog) == []


async def test_stopped_openwb_at_start(
    hass: HomeAssistant,
    *,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The values of a stopped openWB are still stored in the broker."""
    caplog.set_level(logging.INFO, "custom_components.openwb2")
    broker.publish("openWB/system/time", str(time.time() - 3600))
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    assert not available(config_entry)
    for _ in range(3):
        await wait(hass, freezer, 61)
    assert not available(config_entry)
    assert logged(caplog) == ["openWB stopped sending values"]
    openwb.tick()
    assert available(config_entry)
    assert logged(caplog) == ["openWB is sending values again"]
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_element_listener(
    hass: HomeAssistant, openwb: SimulatedOpenWB, loaded_entry: MockConfigEntry
) -> None:
    """Platforms learn about all elements with a device exactly once."""
    hub: OpenWBHub = loaded_entry.runtime_data
    keys: list[str] = []
    stop = hub.async_add_element_listener(lambda element: keys.append(str(element.key)))
    assert len(keys) == 9
    openwb.rename(2, "Renamed")
    battery = openwb.add("bat", "New battery")
    assert len(keys) == 9
    await add_devices(hass, loaded_entry, f"battery_{battery}")
    assert keys[9:] == [f"battery_{battery}"]
    stop()
    openwb.add("bat", "Another battery")
    assert len(keys) == 10


async def test_version_changes(
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
    broker: FakeBroker,
    loaded_entry: MockConfigEntry,
) -> None:
    """A newer minor version works, but is pointed out."""
    issue_id = f"untested_version_{loaded_entry.entry_id}"
    broker.publish("openWB/system/version", '"2.4.7"')
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
    broker.publish("openWB/system/version", "null")

    broker.publish("openWB/system/version", '"2.5.0"')
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_placeholders == {"version": "2.5.0", "tested": "2.4"}
    device = find(device_registry, loaded_entry, "")
    assert device is not None
    assert device.sw_version == "2.5.0"

    broker.publish("openWB/system/version", '"2.4.8"')
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.fixture
async def websocket(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> MockHAClientWebSocket:
    """Return a connection as the browser has it."""
    assert await async_setup_component(hass, "config", {})
    return await hass_ws_client(hass)


async def test_delete_device_by_hand(
    hass: HomeAssistant,
    *,
    websocket: MockHAClientWebSocket,
    device_registry: dr.DeviceRegistry,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """Every device can be deleted except openWB itself, and it stays away."""

    async def delete(suffix: str) -> bool:
        device = find(device_registry, loaded_entry, suffix)
        assert device is not None
        response = await websocket.remove_device(device.id)
        success: bool = response["success"]
        await hass.async_block_till_done()
        assert (find(device_registry, loaded_entry, suffix) is None) is success
        return success

    hub: OpenWBHub = loaded_entry.runtime_data
    assert not await delete("")
    assert await delete("_battery_5")
    assert await delete("_chargepoint_2")
    declined = ["battery_5", "chargepoint_2"]
    assert loaded_entry.options["declined"] == declined
    assert entity_id(hass, "battery_5_soc") is None
    # openWB still has them, and everything internal knows that.
    assert ElementKey(ElementKind.BATTERY, 5) in hub.elements
    assert hub.expected_chargepoints() == {ElementKey(ElementKind.CHARGEPOINT, 2)}

    # Nothing brings them back: news, a new connection or a restart.
    openwb.rename(5, "Renamed battery")
    openwb.rename(2, "Renamed chargepoint")
    broker.lose_connections()
    broker.restore_connections()
    await hass.async_block_till_done()
    assert await hass.config_entries.async_reload(loaded_entry.entry_id)
    await hass.async_block_till_done()
    assert find(device_registry, loaded_entry, "_battery_5") is None
    assert find(device_registry, loaded_entry, "_chargepoint_2") is None
    assert loaded_entry.options["declined"] == declined
    assert broker.published == []

    # Without a connection, the entry is not even set up.
    broker.online = False
    broker.lose_connections()
    assert not await hass.config_entries.async_reload(loaded_entry.entry_id)
    assert await delete("_vehicle_1")
    broker.online = True
    assert await hass.config_entries.async_reload(loaded_entry.entry_id)
    await hass.async_block_till_done()
    assert find(device_registry, loaded_entry, "_vehicle_1") is None
    assert loaded_entry.options["declined"] == [*declined, "vehicle_1"]


async def test_delete_device_of_deleted_element(
    hass: HomeAssistant,
    *,
    websocket: MockHAClientWebSocket,
    device_registry: dr.DeviceRegistry,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """If openWB no longer has the element, nothing is left of it."""
    # The battery is deleted while Home Assistant is not connected.
    broker.lose_connections()
    openwb.remove(5)
    broker.restore_connections()
    await hass.async_block_till_done()
    device = find(device_registry, loaded_entry, "_battery_5")
    assert device is not None
    assert (await websocket.remove_device(device.id))["success"]
    hub: OpenWBHub = loaded_entry.runtime_data
    assert ElementKey(ElementKind.BATTERY, 5) not in hub.elements
    rest = [key for key in ELEMENTS if key != "battery_5"]
    assert loaded_entry.options == {"added": rest, "declined": []}

    # A device that is already gone does not disturb the removal.
    device = find(device_registry, loaded_entry, "_inverter_4")
    assert device is not None
    device_registry.async_remove_device(device.id)
    openwb.remove(4)
    assert ElementKey(ElementKind.INVERTER, 4) not in hub.elements

    # Devices that nobody knows: from an earlier run, and from who knows where
    for identifier in (f"{SERIAL_NUMBER}_consumer_42", "something else"):
        device = device_registry.async_get_or_create(
            config_entry_id=loaded_entry.entry_id, identifiers={(DOMAIN, identifier)}
        )
        assert (await websocket.remove_device(device.id))["success"]
    assert "consumer_42" not in str(loaded_entry.options)


async def test_forget_limit_and_decision(
    hass: HomeAssistant, openwb: SimulatedOpenWB, loaded_entry: MockConfigEntry
) -> None:
    """An element that openWB deletes is forgotten, also if it was declined."""
    hass.config_entries.async_update_entry(
        loaded_entry, options={**loaded_entry.options, "chargepoints_32a": [2, 9]}
    )
    battery = ElementKey(ElementKind.BATTERY, 5)
    Selection.from_entry(loaded_entry).changed(declined=[battery]).async_store(
        hass, loaded_entry
    )
    openwb.remove(2)
    openwb.remove(5)
    rest = [key for key in ELEMENTS if key not in ("battery_5", "chargepoint_2")]
    assert loaded_entry.options == {
        "added": rest,
        "declined": [],
        "chargepoints_32a": [9],
    }


async def test_added_element_arrives_late(
    hass: HomeAssistant,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """The decision is kept until openWB sends it."""
    await add_devices(hass, loaded_entry, "battery_7")
    assert find(device_registry, loaded_entry, "_battery_7") is None
    openwb._next_id = 6
    openwb.add("bat", "Late battery", parent=1)
    await hass.async_block_till_done()
    assert find(device_registry, loaded_entry, "_battery_7") is not None
    assert entity_id(hass, "battery_7_soc")


# Older entries


@pytest.mark.usefixtures("openwb")
async def test_migration(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Every element with a device stays, also a disabled one. Others are new."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, options={"chargepoints_32a": [2]}, minor_version=1
    )
    for name in ("", "_battery_5", "_chargepoint_2", "_vehicle_1", "_consumer_99"):
        device_registry.async_get_or_create(
            config_entry_id=config_entry.entry_id,
            identifiers={(DOMAIN, f"{SERIAL_NUMBER}{name}")},
            disabled_by=dr.DeviceEntryDisabler.USER if name == "_battery_5" else None,
        )
    before = {d.id for d in device_registry.devices}
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.minor_version == 2
    # One of them does not send anything at the moment.
    assert config_entry.options == {
        "chargepoints_32a": [2],
        "added": ["battery_5", "chargepoint_2", "consumer_99", "vehicle_1"],
        "declined": [],
    }
    assert {d.id for d in device_registry.devices} == before
    device = find(device_registry, config_entry, "_battery_5")
    assert device is not None
    assert device.disabled


async def test_entry_of_a_later_version(hass: HomeAssistant) -> None:
    """Nobody knows what a later version stores."""
    entry = MockConfigEntry(domain=DOMAIN, version=2, unique_id=SERIAL_NUMBER)
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.MIGRATION_ERROR

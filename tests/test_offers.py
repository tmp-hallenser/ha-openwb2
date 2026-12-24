"""Test that new elements are offered as discovered devices, and what follows."""

from collections.abc import AsyncIterator
from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import (
    SOURCE_IGNORE,
    SOURCE_INTEGRATION_DISCOVERY,
    ConfigEntry,
    ConfigEntryState,
    ConfigFlowResult,
)
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.typing import (
    MockHAClientWebSocket,
    WebSocketGenerator,
)

from custom_components.openwb2.const import CONF_ADDED, CONF_DECLINED, DOMAIN
from custom_components.openwb2.elements import ElementKey, ElementKind
from custom_components.openwb2.selection import Selection
from dev.openwb import SERIAL_NUMBER, SimulatedOpenWB

from .common import ELEMENTS, device_of, entity_id, state_of
from .fake import FakeBroker, FakeConnection


def offers(hass: HomeAssistant) -> dict[str, str]:
    """Return the names of all discovered devices, with the flows."""
    return {
        flow["context"]["title_placeholders"]["name"]: flow["flow_id"]
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"]["source"] == SOURCE_INTEGRATION_DISCOVERY
    }


async def confirm(hass: HomeAssistant, name: str) -> ConfigFlowResult:
    """Add a discovered device."""
    result = await hass.config_entries.flow.async_configure(offers(hass)[name], {})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    return result


@pytest.fixture
async def websocket(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> MockHAClientWebSocket:
    """Return a connection as the browser has it."""
    assert await async_setup_component(hass, "config", {})
    return await hass_ws_client(hass)


async def ignore(
    hass: HomeAssistant, websocket: MockHAClientWebSocket, name: str
) -> ConfigEntry:
    """Press the button of Home Assistant to ignore a discovered device."""
    await websocket.send_json_auto_id(
        {
            "type": "config_entries/ignore_flow",
            "flow_id": offers(hass)[name],
            "title": name,
        }
    )
    assert (await websocket.receive_json())["success"]
    await hass.async_block_till_done()
    return ignored(hass)[-1]


def ignored(hass: HomeAssistant) -> list[ConfigEntry]:
    """Return the entries that Home Assistant made for ignored devices."""
    return [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.source == SOURCE_IGNORE
    ]


async def reload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Do what a restart does with an entry."""
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()


async def settle(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Wait until everything has arrived for sure."""
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_confirm(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A new element is shown as discovered, and confirming it adds it."""
    assert offers(hass) == {}
    battery = openwb.add("bat", "New battery", parent=1)
    openwb.add_vehicle("New car")
    await hass.async_block_till_done()
    assert {*offers(hass)} == {"New battery (Battery)", "New car (Vehicle)"}
    key = f"battery_{battery}"
    assert device_of(device_registry, loaded_entry, key) is None
    (flow,) = [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["flow_id"] == offers(hass)["New battery (Battery)"]
    ]
    assert flow["step_id"] == "confirm_device"
    assert flow["context"]["unique_id"] == f"{SERIAL_NUMBER}_{key}"
    assert flow["context"]["confirm_only"]

    result = await confirm(hass, "New battery (Battery)")
    assert result["reason"] == "device_added"
    assert device_of(device_registry, loaded_entry, key)
    assert state_of(hass, f"{key}_power") == "800"
    assert loaded_entry.options == {
        CONF_ADDED: sorted([*ELEMENTS, key]),
        CONF_DECLINED: [],
    }
    assert {*offers(hass)} == {"New car (Vehicle)"}
    # There is still only the entry of openWB, and it was not reloaded.
    assert hass.config_entries.async_entries(DOMAIN) == [loaded_entry]
    assert broker.published == []


async def test_offered_once(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """The offer stays the same over new connections, and follows a new name."""
    battery = openwb.add("bat", "New battery", parent=1)
    openwb.rename(battery, "Renamed at once")
    await hass.async_block_till_done()
    before = offers(hass)
    assert {*before} == {"Renamed at once (Battery)"}
    broker.lose_connections()
    broker.restore_connections()
    await reload(hass, loaded_entry)
    assert offers(hass) == before

    events = async_capture_events(hass, "config_entry_discovered")
    openwb.rename(battery, "Example battery")
    await hass.async_block_till_done()
    # The same name as another one, so the number is needed.
    assert offers(hass) == {
        f"Example battery (Battery {battery})": next(iter(before.values()))
    }
    assert events == []

    # While openWB is not there, the name stays and it can still be added.
    broker.lose_connections()
    assert not await hass.config_entries.async_reload(loaded_entry.entry_id)
    result = await confirm(hass, f"Example battery (Battery {battery})")
    assert result["reason"] == "device_added"
    broker.restore_connections()
    await reload(hass, loaded_entry)
    assert device_of(device_registry, loaded_entry, f"battery_{battery}")


async def test_offered_again_after_restart(
    hass: HomeAssistant,
    openwb: SimulatedOpenWB,
    config_entry: MockConfigEntry,
) -> None:
    """Home Assistant forgets flows, so an undecided element is offered again.

    That has to wait until Home Assistant has started.
    """
    openwb.add("bat", "New battery", parent=1)
    openwb.add_vehicle("New car")
    config_entry.add_to_hass(hass)
    # The user declined this one earlier.
    Selection.from_entry(config_entry).changed(
        declined=[ElementKey(ElementKind.BATTERY, 5)]
    ).async_store(hass, config_entry)
    hass.set_state(CoreState.starting)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert offers(hass) == {}
    # Decided meanwhile
    Selection.from_entry(config_entry).changed(
        added=[ElementKey(ElementKind.VEHICLE, 2)]
    ).async_store(hass, config_entry)
    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    assert {*offers(hass)} == {"New battery (Battery)"}
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_ignore(
    hass: HomeAssistant,
    *,
    websocket: MockHAClientWebSocket,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """An ignored element is not offered again, and the entry for it does no harm."""
    battery = openwb.add("bat", "New battery", parent=1)
    openwb.add_vehicle("New car")
    await hass.async_block_till_done()
    entry = await ignore(hass, websocket, "New battery (Battery)")
    assert entry.unique_id == f"{SERIAL_NUMBER}_battery_{battery}"
    assert entry.state is ConfigEntryState.NOT_LOADED
    for _ in range(2):
        assert {*offers(hass)} == {"New car (Vehicle)"}
        assert ignored(hass) == [entry]
        assert loaded_entry.state is ConfigEntryState.LOADED
        assert device_of(device_registry, loaded_entry, f"battery_{battery}") is None
        openwb.rename(battery, "Renamed")
        await hass.async_block_till_done()
        await reload(hass, loaded_entry)

    # The user changes their mind: the ignored entry can be removed.
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert {*offers(hass)} == {"New car (Vehicle)", "Renamed (Battery)"}


async def test_decided_in_the_options(
    hass: HomeAssistant,
    *,
    websocket: MockHAClientWebSocket,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Ticking an element withdraws its offer, also an ignored one."""
    openwb.add("bat", "New battery", parent=1)
    openwb.add_vehicle("New car")
    openwb.add_vehicle("Another car")
    await hass.async_block_till_done()
    await ignore(hass, websocket, "New battery (Battery)")
    result = await hass.config_entries.options.async_init(loaded_entry.entry_id)
    schema = result["data_schema"]
    assert schema is not None
    ticked = {**schema({})}
    assert sorted(ticked["devices"]) == ELEMENTS
    ticked["devices"] += ["battery_7", "vehicle_2"]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], ticked
    )
    await hass.config_entries.options.async_configure(
        result["flow_id"], {"chargepoints_32a": []}
    )
    await hass.async_block_till_done()
    assert {*offers(hass)} == {"Another car (Vehicle)"}
    assert ignored(hass) == []
    for key in ("battery_7", "vehicle_2"):
        assert device_of(device_registry, loaded_entry, key)


async def test_deleted_in_openwb(
    hass: HomeAssistant,
    *,
    websocket: MockHAClientWebSocket,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """What openWB deletes is not offered any longer, and no longer ignored."""
    battery = openwb.add("bat", "New battery", parent=1)
    vehicle = openwb.add_vehicle("New car")
    await hass.async_block_till_done()
    await ignore(hass, websocket, "New battery (Battery)")
    openwb.remove(battery)
    openwb.remove_vehicle(vehicle)
    await hass.async_block_till_done()
    assert offers(hass) == {}
    assert ignored(hass) == []
    # Another one with the same ID is something new.
    openwb._next_vehicle = vehicle
    openwb.add_vehicle("Another car")
    await hass.async_block_till_done()
    assert {*offers(hass)} == {"Another car (Vehicle)"}


async def test_deleted_while_away(
    hass: HomeAssistant,
    *,
    websocket: MockHAClientWebSocket,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Some time after a new connection it is certain what is gone."""
    batteries = [openwb.add("bat", f"New battery {i}", parent=1) for i in range(2)]
    vehicles = [openwb.add_vehicle(f"New car {i}") for i in range(2)]
    await hass.async_block_till_done()
    await ignore(hass, websocket, "New battery 1 (Battery)")
    await ignore(hass, websocket, "New car 1 (Vehicle)")
    Selection.from_entry(loaded_entry).changed(
        declined=[
            ElementKey(ElementKind.CONSUMER, 6),
            ElementKey(ElementKind.INVERTER, 4),
            ElementKey(ElementKind.VEHICLE, 1),
        ]
    ).async_store(hass, loaded_entry)
    broker.lose_connections()
    for battery in (*batteries, 6, 5):
        openwb.remove(battery)
    for vehicle in vehicles:
        openwb.remove_vehicle(vehicle)
    openwb.remove_vehicle(1)
    broker.restore_connections()
    await hass.async_block_till_done()
    assert {*offers(hass)} == {"New battery 0 (Battery)", "New car 0 (Vehicle)"}

    # As long as openWB is still starting, nothing is certain.
    time = broker.retained.pop("openWB/system/time")
    broker.lose_connections()
    broker.restore_connections()
    await settle(hass, freezer)
    await settle(hass, freezer)
    assert len(offers(hass)) == 2
    broker.retained["openWB/system/time"] = time
    openwb.tick()
    await settle(hass, freezer)
    assert offers(hass) == {}
    # Vehicles are not in the hierarchy. Perhaps the user just may not read them.
    assert [entry.title for entry in ignored(hass)] == ["New car 1 (Vehicle)"]
    assert loaded_entry.options[CONF_DECLINED] == ["inverter_4", "vehicle_1"]
    # A device stays until the user deletes it.
    assert "battery_5" in loaded_entry.options[CONF_ADDED]
    assert entity_id(hass, "battery_5_soc")


async def test_outdated_offer(
    hass: HomeAssistant, openwb: SimulatedOpenWB, loaded_entry: MockConfigEntry
) -> None:
    """If the element was decided about elsewhere just now, nothing is added."""
    openwb.add("bat", "New battery", parent=1)
    await hass.async_block_till_done()
    declined = Selection.from_entry(loaded_entry).changed(
        declined=[ElementKey(ElementKind.BATTERY, 7)]
    )
    declined.async_store(hass, loaded_entry)
    result = await confirm(hass, "New battery (Battery)")
    assert result["reason"] == "device_gone"
    assert loaded_entry.options[CONF_DECLINED] == ["battery_7"]


@pytest.fixture
async def second_entry(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> AsyncIterator[MockConfigEntry]:
    """Set up another openWB, which has the same elements."""
    broker = FakeBroker()
    openwb = SimulatedOpenWB(broker.publish, serial_number="sim00002")
    openwb.add("bat", "Other battery", parent=1)
    openwb.add_vehicle("Other car")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Second openWB",
        unique_id="sim00002",
        minor_version=2,
        options=dict(loaded_entry.options),
        data=dict(loaded_entry.data),
    )
    entry.add_to_hass(hass)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            "custom_components.openwb2.AiomqttConnection",
            lambda settings: FakeConnection(broker, settings),
        )
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        yield entry
    if entry.state is ConfigEntryState.LOADED:
        await hass.config_entries.async_unload(entry.entry_id)


async def test_two_openwbs(
    hass: HomeAssistant,
    *,
    websocket: MockHAClientWebSocket,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    second_entry: MockConfigEntry,
) -> None:
    """Each offer belongs to one openWB. Removing it withdraws only its own."""
    openwb.add("bat", "New battery", parent=1)
    openwb.add_vehicle("New car")
    openwb.add_vehicle("Another car")
    await hass.async_block_till_done()
    assert {*offers(hass)} == {
        "New battery (Battery)",
        "New car (Vehicle)",
        "Another car (Vehicle)",
        "Other battery (Battery)",
        "Other car (Vehicle)",
    }
    result = await confirm(hass, "New battery (Battery)")
    assert result["reason"] == "device_added"
    assert "battery_7" in loaded_entry.options[CONF_ADDED]
    assert "battery_7" not in second_entry.options[CONF_ADDED]
    await ignore(hass, websocket, "New car (Vehicle)")
    await ignore(hass, websocket, "Other car (Vehicle)")
    assert len(ignored(hass)) == 2

    await hass.config_entries.async_remove(second_entry.entry_id)
    await hass.async_block_till_done()
    assert {*offers(hass)} == {"Another car (Vehicle)"}
    assert [entry.title for entry in ignored(hass)] == ["New car (Vehicle)"]
    assert loaded_entry.state is ConfigEntryState.LOADED

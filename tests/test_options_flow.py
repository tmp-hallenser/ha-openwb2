"""Test the options: which elements have a device, and which wallboxes may use 32 A."""

import ast
from collections.abc import Collection, Iterable
from itertools import chain
from pathlib import Path

from homeassistant.config_entries import ConfigEntryState, ConfigFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.openwb2.const import (
    CONF_ADDED,
    CONF_CHARGEPOINTS_32A,
    CONF_DECLINED,
    CONF_DEVICES,
)
from custom_components.openwb2.elements import ElementKey, ElementKind
from custom_components.openwb2.selection import Selection
from dev.openwb import SimulatedOpenWB

from .common import ELEMENTS, act, add_devices, device_of, entity_id, state_of
from .fake import FakeBroker

CURRENTS = {
    "instant_current": 6,
    "pv_min_current": 0,
    "pv_min_soc_current": 6,
    "eco_current": 6,
    "plan_current": 6,
}


def ranges(hass: HomeAssistant, chargepoint: int = 2) -> dict[str, tuple[float, float]]:
    """Return the ranges of all currents of a chargepoint."""
    result = {}
    for key in CURRENTS:
        state = hass.states.get(
            entity_id(hass, f"chargepoint_{chargepoint}_{key}") or ""
        )
        assert state is not None
        result[key] = (state.attributes["min"], state.attributes["max"])
    return result


async def open_options(hass: HomeAssistant, entry: MockConfigEntry) -> ConfigFlowResult:
    """Open the first form."""
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    return result


async def submit(
    hass: HomeAssistant, result: ConfigFlowResult, field: str, values: Iterable[object]
) -> ConfigFlowResult:
    """Submit a form."""
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {field: [str(value) for value in values]}
    )
    await hass.async_block_till_done()
    return result


async def choose_devices(
    hass: HomeAssistant,
    result: ConfigFlowResult,
    *,
    tick: Collection[str] = (),
    untick: Collection[str] = (),
) -> ConfigFlowResult:
    """Change what is ticked in the first form."""
    ticked = set(offered(result)[1])
    assert not ticked & set(tick)
    assert ticked >= set(untick)
    return await submit(hass, result, CONF_DEVICES, (ticked | set(tick)) - set(untick))


async def choose(
    hass: HomeAssistant, entry: MockConfigEntry, *chargepoints: int
) -> ConfigFlowResult:
    """Choose the chargepoints with 32 A and leave the devices as they are."""
    result = await choose_devices(hass, await open_options(hass, entry))
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "current_limit"
    return await submit(hass, result, CONF_CHARGEPOINTS_32A, chargepoints)


def offered(result: ConfigFlowResult) -> tuple[list[tuple[str, str]], list[str]]:
    """Return what the form lists, and what is ticked."""
    schema = result["data_schema"]
    assert schema is not None
    ((marker, selector),) = schema.schema.items()
    options = selector.config["options"]
    chosen = schema({})[marker]
    return [(option["value"], option["label"]) for option in options], chosen


def stored(entry: MockConfigEntry) -> tuple[list[str], list[str]]:
    """Return the added and the declined elements."""
    return entry.options[CONF_ADDED], entry.options[CONF_DECLINED]


async def test_limit(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """16 A unless chosen otherwise, for each chargepoint, without a restart."""
    second = openwb.add("cp", "Second chargepoint", parent=1)
    await add_devices(hass, loaded_entry, f"chargepoint_{second}")
    low = {key: (lowest, 16) for key, lowest in CURRENTS.items()}
    # SPEC.md, section 7.3: the minimum current for PV charging ends at 16 A.
    high = {**dict.fromkeys(CURRENTS, (6, 32)), "pv_min_current": (0, 16)}
    assert ranges(hass) == ranges(hass, second) == low

    before = stored(loaded_entry)
    result = await choose(hass, loaded_entry, 2)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert loaded_entry.options[CONF_CHARGEPOINTS_32A] == [2]
    assert stored(loaded_entry) == before
    assert loaded_entry.state is ConfigEntryState.LOADED
    assert (ranges(hass), ranges(hass, second)) == (high, low)
    await act(hass, "chargepoint_2_instant_current", "set_value", value=32)
    assert len(broker.published) == 1

    await choose(hass, loaded_entry)
    assert loaded_entry.options[CONF_CHARGEPOINTS_32A] == []
    assert ranges(hass) == low
    with pytest.raises(ServiceValidationError):
        await act(hass, "chargepoint_2_instant_current", "set_value", value=17)
    assert len(broker.published) == 1


async def test_form(
    hass: HomeAssistant,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """It shows names and kinds, distinguishable, and what is stored."""
    second = openwb.add("cp", "Example chargepoint", parent=1)
    third = openwb.add("cp", "Third", parent=1)
    fourth = openwb.add("cp", "", parent=1)
    await add_devices(
        hass, loaded_entry, f"chargepoint_{second}", f"chargepoint_{third}"
    )
    device = device_of(device_registry, loaded_entry, f"chargepoint_{third}")
    assert device is not None
    device_registry.async_update_device(device.id, name_by_user="Carport")
    # One of the stored chargepoints does not exist any more.
    hass.config_entries.async_update_entry(
        loaded_entry, options={**loaded_entry.options, CONF_CHARGEPOINTS_32A: [2, 99]}
    )
    result = await open_options(hass, loaded_entry)
    options, ticked = offered(result)
    assert options == [
        ("chargepoint_2", "Example chargepoint (Chargepoint 2)"),
        (f"chargepoint_{second}", f"Example chargepoint (Chargepoint {second})"),
        (f"chargepoint_{third}", "Carport (Chargepoint)"),
        (f"chargepoint_{fourth}", f"Chargepoint {fourth}"),
        ("counter_1", "Example grid meter (Counter)"),
        ("counter_3", "Example house meter (Counter)"),
        ("battery_5", "Example battery (Battery)"),
        ("inverter_4", "Example roof (Inverter)"),
        ("consumer_6", "Example heat pump (Consumer)"),
        ("vehicle_0", "Example car (Vehicle)"),
        ("vehicle_1", "Second car (Vehicle)"),
        ("io_0", "Example I/O device (I/O device)"),
    ]
    # Nobody has decided about the fourth one, and saving does not change that.
    assert {value for value, _ in options} - set(ticked) == {f"chargepoint_{fourth}"}
    result = await choose_devices(hass, result)
    assert offered(result) == (
        [
            ("2", "Example chargepoint (Chargepoint 2)"),
            (str(second), f"Example chargepoint (Chargepoint {second})"),
            (str(third), "Carport (Chargepoint)"),
        ],
        ["2"],
    )
    await submit(hass, result, CONF_CHARGEPOINTS_32A, [2])
    assert loaded_entry.options[CONF_CHARGEPOINTS_32A] == [2]
    assert f"chargepoint_{fourth}" not in {*chain(*stored(loaded_entry))}


async def test_untick_and_tick_again(
    hass: HomeAssistant,
    *,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Devices go for good, but the user finds everything as it was later."""
    soc = entity_id(hass, "battery_5_soc")
    assert soc is not None
    entity_registry.async_update_entity(soc, new_entity_id="sensor.my_battery")
    entity_registry.async_update_entity("sensor.my_battery", name="Mine")
    device = device_of(device_registry, loaded_entry, "battery_5")
    assert device is not None
    device_registry.async_update_device(device.id, name_by_user="Cellar")
    await choose(hass, loaded_entry, 2)

    unwanted = ["battery_5", "chargepoint_2"]
    result = await choose_devices(
        hass, await open_options(hass, loaded_entry), untick=unwanted
    )
    # There is no chargepoint left to ask about.
    assert result["type"] is FlowResultType.CREATE_ENTRY
    for _ in range(2):
        for key in unwanted:
            assert device_of(device_registry, loaded_entry, key) is None
            assert entity_id(hass, f"{key}_problem") is None
        assert stored(loaded_entry)[1] == unwanted
        # It does not come back by itself, neither with news nor after a restart.
        openwb.rename(5, "Renamed battery")
        openwb.rename(2, "Renamed chargepoint")
        await hass.async_block_till_done()
        assert await hass.config_entries.async_reload(loaded_entry.entry_id)
        await hass.async_block_till_done()

    result = await open_options(hass, loaded_entry)
    assert ("battery_5", "Renamed battery (Battery)") in offered(result)[0]
    result = await choose_devices(hass, result, tick=unwanted)
    assert result["step_id"] == "current_limit"
    assert offered(result)[1] == ["2"]
    await submit(hass, result, CONF_CHARGEPOINTS_32A, [2])
    assert stored(loaded_entry) == (ELEMENTS, [])
    assert ranges(hass)["instant_current"] == (6, 32)
    device = device_of(device_registry, loaded_entry, "battery_5")
    assert device is not None
    assert device.name_by_user == "Cellar"
    assert entity_id(hass, "battery_5_soc") == "sensor.my_battery"
    state = hass.states.get("sensor.my_battery")
    assert state is not None
    assert state.name == "Mine"
    # openWB has not noticed anything.
    assert broker.published == []


async def test_other_chargepoint_keeps_its_limit(
    hass: HomeAssistant, openwb: SimulatedOpenWB, loaded_entry: MockConfigEntry
) -> None:
    """The limit is asked for only for chargepoints with a device."""
    second = openwb.add("cp", "Second chargepoint", parent=1)
    await add_devices(hass, loaded_entry, f"chargepoint_{second}")
    await choose(hass, loaded_entry, 2, second)
    result = await choose_devices(
        hass, await open_options(hass, loaded_entry), untick=["chargepoint_2"]
    )
    assert offered(result)[1] == [str(second)]
    await submit(hass, result, CONF_CHARGEPOINTS_32A, [])
    assert loaded_entry.options[CONF_CHARGEPOINTS_32A] == [2]


async def test_nothing_ticked(
    hass: HomeAssistant,
    broker: FakeBroker,
    loaded_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """The device of openWB itself always stays."""
    result = await open_options(hass, loaded_entry)
    result = await submit(hass, result, CONF_DEVICES, [])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert stored(loaded_entry) == ([], ELEMENTS)
    assert loaded_entry.state is ConfigEntryState.LOADED
    (device,) = dr.async_entries_for_config_entry(
        device_registry, loaded_entry.entry_id
    )
    assert device.name == "openWB"
    assert state_of(hass, "home_consumption") == "420"


async def test_without_connection(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """While openWB is not reachable, the devices are listed and can be removed."""
    result = await open_options(hass, loaded_entry)
    await choose_devices(hass, result, untick=["vehicle_1", "chargepoint_2"])
    broker.lose_connections()
    result = await open_options(hass, loaded_entry)
    assert ("vehicle_1", "Second car (Vehicle)") in offered(result)[0]

    assert await hass.config_entries.async_reload(loaded_entry.entry_id) is False
    assert loaded_entry.state is ConfigEntryState.SETUP_RETRY
    result = await open_options(hass, loaded_entry)
    options, _ = offered(result)
    assert len(options) == 9
    assert ("battery_5", "Example battery (Battery)") in options
    # A device that was removed took its name with it.
    assert ("vehicle_1", "Vehicle 1") in options
    result = await choose_devices(
        hass, result, tick=["vehicle_1"], untick=["battery_5"]
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert device_of(device_registry, loaded_entry, "battery_5") is None

    broker.restore_connections()
    assert await hass.config_entries.async_reload(loaded_entry.entry_id)
    await hass.async_block_till_done()
    assert device_of(device_registry, loaded_entry, "battery_5") is None
    assert device_of(device_registry, loaded_entry, "vehicle_1")


async def test_changes_while_the_form_is_open(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Only what the user changed counts, and only if it still exists."""
    battery = openwb.add("bat", "New battery", parent=1)
    vehicle = openwb.add_vehicle("New car")
    gone = openwb.add_vehicle("Another car")
    result = await open_options(hass, loaded_entry)
    openwb.remove(4)
    openwb.remove(5)
    openwb.remove_vehicle(gone)
    late = openwb.add("cp", "Late", parent=1)
    # The user has deleted the device of a consumer meanwhile, and leaves it ticked here.
    Selection.from_entry(loaded_entry).changed(
        declined=[ElementKey(ElementKind.CONSUMER, 6)]
    ).async_store(hass, loaded_entry)
    await hass.async_block_till_done()
    result = await choose_devices(
        hass,
        result,
        tick=[f"battery_{battery}", f"vehicle_{gone}"],
        untick=["inverter_4", "counter_3"],
    )
    await submit(hass, result, CONF_CHARGEPOINTS_32A, [])
    assert stored(loaded_entry) == (
        sorted(
            {*ELEMENTS, f"battery_{battery}"}
            - {"inverter_4", "battery_5", "consumer_6", "counter_3"},
        ),
        ["consumer_6", "counter_3"],
    )
    for key in (f"vehicle_{vehicle}", f"chargepoint_{late}", "battery_5"):
        assert device_of(device_registry, loaded_entry, key) is None


async def test_deleted_while_away(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """What was declined and is gone is not listed; what has a device is."""
    result = await open_options(hass, loaded_entry)
    result = await choose_devices(hass, result, untick=["vehicle_1"])
    await submit(hass, result, CONF_CHARGEPOINTS_32A, [])
    broker.lose_connections()
    openwb.remove_vehicle(1)
    openwb.remove(5)
    broker.restore_connections()
    await hass.async_block_till_done()
    listed = {value for value, _ in offered(await open_options(hass, loaded_entry))[0]}
    assert "vehicle_1" not in listed
    assert "battery_5" in listed


async def test_no_devices(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    """There is nothing to choose."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={})
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices"


def test_every_form_has_a_step_id() -> None:
    """Home Assistant 2027.5 refuses forms and menus without one.

    2026.11 warns about them, older versions say nothing, so this looks at the code.
    """
    integration = Path(__file__).parent.parent / "custom_components" / "openwb2"
    calls = [
        (f"{name}:{node.lineno}", {keyword.arg for keyword in node.keywords})
        for name in ("config_flow.py", "options_flow.py", "repairs.py")
        for node in ast.walk(ast.parse((integration / name).read_text("utf-8")))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in ("async_show_form", "async_show_menu")
    ]
    assert len(calls) >= 6
    assert [place for place, arguments in calls if "step_id" not in arguments] == []

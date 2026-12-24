"""Test the inputs and outputs of I/O devices and what limits consumption."""

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.openwb2.io_actions import LIMITING_ACTIONS
from dev.openwb import SERIAL_NUMBER, SimulatedOpenWB

from .common import add_devices, entity_id, state_of
from .fake import FakeBroker

LIMITED = "io_0_consumption_limited"
SINCE = "io_0_consumption_limited_since"


async def test_values(
    hass: HomeAssistant, openwb: SimulatedOpenWB, loaded_entry: MockConfigEntry
) -> None:
    """Each input and output has its own entity, named like in openWB."""
    openwb.set_pin(0, "digital_input", "DI2", value=True)
    openwb.set_pin(0, "digital_input", "DI3", value=None)
    openwb.set_pin(0, "digital_output", "DO1", value=True)
    await hass.async_block_till_done()
    assert state_of(hass, "io_0_digital_input_DI1") == "off"
    assert state_of(hass, "io_0_digital_input_DI2") == "on"
    assert state_of(hass, "io_0_digital_input_DI3") == STATE_UNKNOWN
    assert state_of(hass, "io_0_digital_output_DO1") == "on"
    state = hass.states.get(entity_id(hass, "io_0_digital_input_DI2") or "")
    assert state is not None
    assert state.name == "Example I/O device Digital input DI2"


async def test_analog_is_disabled(
    entity_registry: er.EntityRegistry,
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
) -> None:
    """Nobody can know what an analogue input means."""
    entity = entity_registry.async_get(entity_id(hass, "io_0_analog_input_AI1") or "")
    assert entity is not None
    assert entity.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert entity_id(hass, "io_0_analog_output_AO1") is None


@pytest.mark.usefixtures("all_entities_enabled")
async def test_other_devices(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """Every device has its own inputs, and values that are no number."""
    openwb.add_io_device("Example add-on", "add_on")
    manager = openwb.add_io_device("Example load manager", "load_manager")
    openwb.set_pin(manager, "analog_input", "MAX_CURRENT", value=[16, 16, 16])
    broker.publish(
        "openWB/system/io/7/config",
        '{"name": "Later device", "type": "new", "input": {"digital": {}},'
        ' "output": {"analog": {"AO1": null, "a/b #": 1}}}',
    )
    broker.publish("openWB/io/states/7/get/analog_output", '{"AO1": 1.5}')
    await add_devices(hass, loaded_entry, "io_1", f"io_{manager}", "io_7")
    assert state_of(hass, "io_1_digital_input_RSE1") == "off"
    assert state_of(hass, "io_2_analog_input_MAX_POWER") == "2500"
    assert state_of(hass, "io_2_analog_input_MAX_CURRENT") == STATE_UNKNOWN
    assert state_of(hass, "io_7_analog_output_AO1") == "1.5"
    ids = [
        s.entity_id for s in hass.states.async_all() if "later_device" in s.entity_id
    ]
    assert len(ids) == 3  # AO1, the problem and its message


@pytest.mark.parametrize("payload", ["", "null", "no JSON", "[]", "5"])
async def test_unusable_config(
    hass: HomeAssistant, broker: FakeBroker, loaded_entry: MockConfigEntry, payload: str
) -> None:
    """A device without a usable configuration does no harm."""
    broker.publish("openWB/system/io/7/config", payload)
    broker.publish("openWB/io/action/7/config", payload)
    broker.publish("openWB/io/action/7/timestamp", payload)
    await hass.async_block_till_done()
    assert entity_id(hass, "io_7_consumption_limited") is None
    assert state_of(hass, "io_0_digital_input_DI1") == "off"
    assert state_of(hass, LIMITED) == "off"


async def test_live_changes(
    hass: HomeAssistant,
    *,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    device_registry: dr.DeviceRegistry,
    loaded_entry: MockConfigEntry,
) -> None:
    """Devices are added, renamed and removed without a restart."""
    device = openwb.add_io_device("New device", "add_on")
    openwb.add_io_action(device)
    await add_devices(hass, loaded_entry, f"io_{device}")
    assert state_of(hass, f"io_{device}_digital_output_LED1") == "off"
    # No time was ever sent for this action.
    assert state_of(hass, f"io_{device}_consumption_limited") == STATE_UNKNOWN

    openwb.rename_io_device(device, "Renamed device")
    await hass.async_block_till_done()
    names = {d.name for d in device_registry.devices}
    assert "Renamed device" in names
    assert "New device" not in names

    # Another set of inputs
    broker.publish(
        f"openWB/system/io/{device}/config",
        '{"name": "Renamed device", "type": "add_on",'
        ' "input": {"digital": {"RSE1": false, "Stop": false}}}',
    )
    await hass.async_block_till_done()
    assert entity_id(hass, f"io_{device}_digital_input_RSE1")
    assert entity_id(hass, f"io_{device}_digital_input_RSE2") is None
    assert state_of(hass, f"io_{device}_digital_input_Stop") == STATE_UNKNOWN

    openwb.remove_io_device(device)
    await hass.async_block_till_done()
    assert entity_id(hass, f"io_{device}_digital_input_RSE1") is None
    assert entity_id(hass, f"io_{device}_consumption_limited") is None
    assert "Renamed device" not in {d.name for d in device_registry.devices}
    assert state_of(hass, LIMITED) == "off"


async def test_config_is_reduced(
    broker: FakeBroker, loaded_entry: MockConfigEntry
) -> None:
    """The address of a device does not get further than the connection."""
    received: list[str] = []
    connection = loaded_entry.runtime_data.connection
    for topic in ("system/io/+/config", "io/action/+/config"):
        connection.subscribe(topic, lambda message: received.append(message.payload))
    assert len(received) == 2
    text = "".join(received)
    assert "192.0.2.50" in broker.retained["openWB/system/io/0/config"]
    for private in ("192.0.2.50", "host", "modbus_id", "Example action", "matrix"):
        assert private not in text
    assert '"io_device": 0' in text


@pytest.mark.parametrize("kind", LIMITING_ACTIONS)
async def test_limited(
    hass: HomeAssistant,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    kind: str,
) -> None:
    """It is on while one of the actions is active, since the earliest time."""
    assert state_of(hass, LIMITED) == "off"
    assert state_of(hass, SINCE) == STATE_UNKNOWN
    second = openwb.add_io_action(0, kind)
    openwb.set_io_action(second, active=True)
    await hass.async_block_till_done()
    assert state_of(hass, LIMITED) == "on"
    shown = dt_util.parse_datetime(state_of(hass, SINCE) or "")
    assert shown is not None
    since = openwb.values[f"io/action/{second}/timestamp"]
    assert abs(shown.timestamp() - since) <= 1

    openwb.set_io_action(0, active=True)
    await hass.async_block_till_done()
    assert state_of(hass, SINCE) == shown.isoformat()
    openwb.set_io_action(second, active=False)
    await hass.async_block_till_done()
    assert state_of(hass, LIMITED) == "on"
    openwb.set_io_action(0, active=False)
    await hass.async_block_till_done()
    assert state_of(hass, LIMITED) == "off"
    assert state_of(hass, SINCE) == STATE_UNKNOWN


@pytest.mark.parametrize("payload", ["", '"text"', "true", "{}", "1e14"])
async def test_unclear_time(
    hass: HomeAssistant, broker: FakeBroker, loaded_entry: MockConfigEntry, payload: str
) -> None:
    """Without a usable time nobody knows, so it is not "off"."""
    broker.publish("openWB/io/action/0/timestamp", payload)
    await hass.async_block_till_done()
    assert state_of(hass, LIMITED) == STATE_UNKNOWN
    assert state_of(hass, SINCE) == STATE_UNKNOWN


async def test_only_with_action(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """The entities exist only while a suitable action uses the device."""
    openwb.remove_io_action(0)
    await hass.async_block_till_done()
    assert entity_id(hass, LIMITED) is None
    assert entity_id(hass, SINCE) is None
    for kind in ("stepwise_control", "load_manager", "later_added"):
        action = openwb.add_io_action(0, kind)
        openwb.set_io_action(action, active=True)
    openwb.add_io_action(None)
    openwb.add_io_action(99)
    await hass.async_block_till_done()
    assert entity_id(hass, LIMITED) is None

    # The time can arrive before the action.
    broker.publish("openWB/io/action/50/timestamp", "1700000000")
    broker.publish(
        "openWB/io/action/50/config",
        '{"type": "dimming", "configuration": {"io_device": 0}}',
    )
    await hass.async_block_till_done()
    assert state_of(hass, LIMITED) == "on"


async def test_reconnect(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """Whether an action is active is not kept from an earlier connection."""
    openwb.set_io_action(0, active=True)
    await hass.async_block_till_done()
    assert state_of(hass, LIMITED) == "on"
    broker.lose_connections()
    await hass.async_block_till_done()
    assert state_of(hass, LIMITED) == STATE_UNAVAILABLE
    broker.publish("openWB/io/action/0/timestamp", "")
    broker.restore_connections()
    await hass.async_block_till_done()
    assert state_of(hass, LIMITED) == STATE_UNKNOWN


async def test_removed_while_not_running(
    hass: HomeAssistant,
    *,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    entity_registry: er.EntityRegistry,
    loaded_entry: MockConfigEntry,
) -> None:
    """What openWB lost during a restart of Home Assistant does not stay."""
    assert await hass.config_entries.async_unload(loaded_entry.entry_id)
    openwb.remove_io_action(0)
    broker.publish(
        "openWB/system/io/0/config",
        '{"name": "Example", "type": "dimm_kit", "input": {"digital": {"DI1": false}}}',
    )
    assert await hass.config_entries.async_setup(loaded_entry.entry_id)
    await hass.async_block_till_done()
    left = {
        entity.unique_id.removeprefix(f"{SERIAL_NUMBER}_io_0_")
        for entity in entity_registry.entities.values()
        if "_io_0_" in entity.unique_id
    }
    # The two entities of the action can be deleted by hand, as deleted devices can.
    assert left == {
        "digital_input_DI1",
        "problem",
        "error_message",
        "consumption_limited",
        "consumption_limited_since",
    }

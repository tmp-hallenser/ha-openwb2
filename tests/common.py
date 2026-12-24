"""What several tests need."""

from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import device_registry as dr, entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.openwb2.binary_sensor import BINARY_SENSORS, LIMITED
from custom_components.openwb2.button import BUTTONS, SEARCH as SEARCH_BUTTON
from custom_components.openwb2.const import DOMAIN, PLATFORMS
from custom_components.openwb2.control import OpenWBControlDescription
from custom_components.openwb2.datetime import DATETIMES
from custom_components.openwb2.elements import ElementKey
from custom_components.openwb2.entity import OpenWBEntityDescription
from custom_components.openwb2.lock import LOCKS
from custom_components.openwb2.number import NUMBERS
from custom_components.openwb2.select import CHARGE_TEMPLATE, SELECTS, VEHICLE
from custom_components.openwb2.selection import Selection
from custom_components.openwb2.sensor import LIMITED_SINCE, SENSORS
from custom_components.openwb2.switch import SEARCH as SEARCH_SWITCH, SWITCHES
from custom_components.openwb2.update import UPDATES
from dev.openwb import SERIAL_NUMBER, SimulatedOpenWB

from .fake import FakeBroker

CONTROLS: dict[str, tuple[OpenWBControlDescription, ...]] = {
    "button": BUTTONS,
    "datetime": DATETIMES,
    "lock": LOCKS,
    "number": NUMBERS,
    "select": (*SELECTS, VEHICLE, CHARGE_TEMPLATE),
    "switch": SWITCHES,
}
ALL_SENSORS = (*SENSORS, LIMITED_SINCE)
ALL_BINARY_SENSORS = (*BINARY_SENSORS, LIMITED)
ALL_DESCRIPTIONS: tuple[OpenWBEntityDescription, ...] = (
    *ALL_SENSORS,
    *ALL_BINARY_SENSORS,
    *(description for controls in CONTROLS.values() for description in controls),
    SEARCH_BUTTON,
    SEARCH_SWITCH,
    *UPDATES,
)
# The same by platform
BY_PLATFORM: dict[str, tuple[OpenWBEntityDescription, ...]] = {
    "sensor": ALL_SENSORS,
    "binary_sensor": ALL_BINARY_SENSORS,
    **CONTROLS,
    "button": (*BUTTONS, SEARCH_BUTTON),
    "switch": (*SWITCHES, SEARCH_SWITCH),
    "update": UPDATES,
}


# What the simulated openWB has at the beginning
ELEMENTS = [
    "battery_5",
    "chargepoint_2",
    "consumer_6",
    "counter_1",
    "counter_3",
    "inverter_4",
    "io_0",
    "vehicle_0",
    "vehicle_1",
]


async def add_devices(hass: HomeAssistant, entry: MockConfigEntry, *keys: str) -> None:
    """Add elements that openWB got later, as the user does it."""
    for text in keys:
        key = ElementKey.parse(text)
        assert key is not None
        Selection.from_entry(entry).changed(added=[key]).async_store(hass, entry)
        entry.runtime_data.async_show(key)
    await hass.async_block_till_done()


def device_of(
    registry: dr.DeviceRegistry, entry: MockConfigEntry, key: str
) -> dr.DeviceEntry | None:
    """Return the device of an element."""
    return registry.async_get_device_by_identifier(
        (DOMAIN, f"{SERIAL_NUMBER}_{key}"), entry.entry_id
    )


def state_of(hass: HomeAssistant, name: str) -> str | None:
    """Return the state of an entity by the end of its unique ID."""
    entity = entity_id(hass, name)
    assert entity is not None
    state = hass.states.get(entity)
    return state.state if state else None


def entity_id(hass: HomeAssistant, name: str) -> str | None:
    """Return the ID of an entity by the end of its unique ID."""
    registry = er.async_get(hass)
    return next(
        (
            entity
            for platform in PLATFORMS
            if (
                entity := registry.async_get_entity_id(
                    platform, DOMAIN, f"{SERIAL_NUMBER}_{name}"
                )
            )
        ),
        None,
    )


async def act(
    hass: HomeAssistant, name: str, action: str, **data: object
) -> State | None:
    """Use a control like a script does, and return its state afterwards."""
    entity = entity_id(hass, name)
    assert entity is not None, name
    await hass.services.async_call(
        entity.split(".", maxsplit=1)[0],
        action,
        {"entity_id": entity, **data},
        blocking=True,
    )
    return hass.states.get(entity)


class SlowOpenWB:
    """Lets the simulated openWB answer only when a test says so."""

    def __init__(self, broker: FakeBroker, openwb: SimulatedOpenWB) -> None:
        """Take the place of the openWB at the broker."""
        self.waiting: list[tuple[str, str]] = []
        self._openwb = openwb
        broker.on_publish = lambda topic, payload: self.waiting.append((topic, payload))

    def answer(self, count: int | None = None) -> None:
        """Process the oldest messages, all if there is no number."""
        for topic, payload in self.waiting[:count]:
            self._openwb.write(topic, payload)
        del self.waiting[:count]

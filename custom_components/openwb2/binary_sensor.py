"""Binary sensors of openWB (SPEC.md, sections 7.2 and 7.5 to 7.7 and 7.10)."""

from collections.abc import Iterator
from dataclasses import dataclass, replace
from typing import Self, override

from homeassistant.components.binary_sensor import (
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.components.binary_sensor.const import BinarySensorDeviceClass
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .elements import ElementKind
from .entity import OpenWBEntity, OpenWBEntityDescription, async_add_described_entities
from .hub import OpenWBConfigEntry
from .io_actions import Limit
from .limit import OpenWBLimitEntity, async_add_limit_entities
from .values import Reader, boolean, field, not_zero, read_or_unknown, text

# Values are pushed; entities never ask for them.
PARALLEL_UPDATES = 0

ATTR_MESSAGE = "message"


@dataclass(frozen=True, kw_only=True)
class OpenWBBinarySensorDescription(
    OpenWBEntityDescription, BinarySensorEntityDescription
):
    """Describes a binary sensor.

    The first topic has the state, a second one the text that explains it.
    """

    value: Reader[bool]

    @override
    def for_pin(self, pin: str) -> Self:
        return replace(super().for_pin(pin), value=field(pin, self.value))


def _problems() -> Iterator[OpenWBBinarySensorDescription]:
    """Describe the problem sensor, which every element has."""
    for kind in ElementKind:
        yield OpenWBBinarySensorDescription(
            key="problem",
            kind=kind,
            topics=("get/fault_state", "get/fault_str"),
            # 1 is a warning and 2 an error
            value=not_zero,
            device_class=BinarySensorDeviceClass.PROBLEM,
            entity_category=EntityCategory.DIAGNOSTIC,
        )


BINARY_SENSORS: tuple[OpenWBBinarySensorDescription, ...] = (
    OpenWBBinarySensorDescription(
        key="plugged_in",
        kind=ElementKind.CHARGEPOINT,
        topics=("get/plug_state",),
        value=boolean,
        device_class=BinarySensorDeviceClass.PLUG,
    ),
    OpenWBBinarySensorDescription(
        key="charging",
        kind=ElementKind.CHARGEPOINT,
        topics=("get/charge_state",),
        value=boolean,
        device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
    ),
    OpenWBBinarySensorDescription(
        key="active",
        kind=ElementKind.CONSUMER,
        topics=("get/charge_state",),
        value=boolean,
        device_class=BinarySensorDeviceClass.RUNNING,
    ),
    OpenWBBinarySensorDescription(
        key="digital_input",
        kind=ElementKind.IO,
        topics=("get/digital_input",),
        pins=("input", "digital"),
        value=boolean,
    ),
    OpenWBBinarySensorDescription(
        key="digital_output",
        kind=ElementKind.IO,
        topics=("get/digital_output",),
        pins=("output", "digital"),
        value=boolean,
    ),
    *_problems(),
)

LIMITED = OpenWBBinarySensorDescription(
    key="consumption_limited",
    kind=ElementKind.IO,
    # It comes from the IO actions.
    topics=(),
    value=boolean,
)


class OpenWBBinarySensor(OpenWBEntity, BinarySensorEntity):
    """A binary sensor of openWB."""

    entity_description: OpenWBBinarySensorDescription

    @override
    def _process(self, topic: str, payload: str) -> None:
        if topic == self.entity_description.topics[0]:
            self._attr_is_on = read_or_unknown(self.entity_description.value, payload)
        else:
            self._attr_extra_state_attributes = {
                ATTR_MESSAGE: read_or_unknown(text, payload)
            }


class OpenWBLimited(OpenWBLimitEntity, BinarySensorEntity):
    """Whether a signal at an I/O device limits consumption."""

    entity_description: OpenWBBinarySensorDescription

    @override
    @callback
    def _show(self, limit: Limit | None) -> None:
        self._attr_is_on = limit.active if limit else None


async def async_setup_entry(
    _hass: HomeAssistant,
    entry: OpenWBConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the binary sensors."""
    async_add_described_entities(
        entry, async_add_entities, BINARY_SENSORS, OpenWBBinarySensor
    )
    async_add_limit_entities(entry, async_add_entities, (LIMITED,), OpenWBLimited)

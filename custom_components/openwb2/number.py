"""Numbers that can be changed (SPEC.md, sections 7.1, 7.3 to 7.5 and 7.7)."""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import override

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import (
    CURRENCY_EURO,
    PERCENTAGE,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfEnergy,
    UnitOfPower,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .charge_template import PLAN, TemplatePath
from .commands import HIGHEST_GRID_POWER, HIGHEST_RESERVED_POWER, LOWEST_GRID_POWER
from .const import DOMAIN, LOWER_CURRENT_LIMIT
from .control import TEMPLATE_TOPIC, OpenWBControl, OpenWBControlDescription
from .elements import Element, ElementKind
from .entity import GRID_METER, MANUAL_SOC, async_add_described_entities
from .hub import OpenWBConfigEntry, OpenWBHub
from .values import Reader, field, number, read_or_unknown

# Values are pushed, and quick changes are combined into one charge template.
PARALLEL_UPDATES = 0

LOWEST_CURRENT = 6


@dataclass(frozen=True, kw_only=True)
class OpenWBNumberDescription(OpenWBControlDescription, NumberEntityDescription):
    """Describes a number."""

    value: Reader[float] = number
    native_min_value: float
    # None: the limit of the wallbox, which the user sets
    native_max_value: float | None
    # How often the unit of openWB fits into the unit shown
    factor: float = 1
    # openWB stores whole numbers; it refuses others or calculates wrongly.
    whole: bool = True
    # 0 switches something off, and the next possible value is this one.
    lowest_except_zero: float | None = None


def _current(
    key: str,
    path: TemplatePath,
    *,
    lowest: float = LOWEST_CURRENT,
    highest: float | None = None,
    lowest_except_zero: float | None = None,
) -> OpenWBNumberDescription:
    """Describe a current per phase."""
    return OpenWBNumberDescription(
        key=key,
        kind=ElementKind.CHARGEPOINT,
        topics=(TEMPLATE_TOPIC,),
        path=path,
        device_class=NumberDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        native_min_value=lowest,
        native_max_value=highest,
        native_step=1,
        lowest_except_zero=lowest_except_zero,
    )


def _soc(key: str, path: TemplatePath, *, lowest: float = 5) -> OpenWBNumberDescription:
    """Describe a state of charge in the charge template."""
    return OpenWBNumberDescription(
        key=key,
        kind=ElementKind.CHARGEPOINT,
        topics=(TEMPLATE_TOPIC,),
        path=path,
        native_unit_of_measurement=PERCENTAGE,
        native_min_value=lowest,
        native_max_value=100,
        native_step=1,
    )


def _energy(key: str, path: TemplatePath) -> OpenWBNumberDescription:
    """Describe an energy, stored in Wh and shown in kWh."""
    return OpenWBNumberDescription(
        key=key,
        kind=ElementKind.CHARGEPOINT,
        topics=(TEMPLATE_TOPIC,),
        path=path,
        device_class=NumberDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        native_min_value=1,
        native_max_value=50,
        native_step=1,
        factor=1000,
    )


def _limits() -> Iterator[OpenWBNumberDescription]:
    """Describe the limits of the three charge modes that have one."""
    for mode in ("instant", "pv", "eco"):
        limit = ("chargemode", f"{mode}_charging", "limit")
        yield _soc(f"{mode}_limit_soc", (*limit, "soc"))
        yield _energy(f"{mode}_limit_energy", (*limit, "amount"))


def _battery_soc(name: str) -> OpenWBNumberDescription:
    """Describe a limit of the battery."""
    topic = f"general/chargemode_config/bat/{name}"
    return OpenWBNumberDescription(
        key=f"battery_{name}",
        kind=None,
        topics=(topic,),
        command=topic,
        native_unit_of_measurement=PERCENTAGE,
        native_min_value=0,
        native_max_value=100,
        native_step=1,
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
    )


NUMBERS = (
    _battery_soc("min_soc"),
    _battery_soc("max_soc"),
    OpenWBNumberDescription(
        key="battery_power_reserve",
        kind=None,
        topics=("general/chargemode_config/bat/power_reserve",),
        command="general/chargemode_config/bat/power_reserve",
        device_class=NumberDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        native_min_value=0,
        native_max_value=HIGHEST_RESERVED_POWER,
        native_step=1,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
    ),
    _current("instant_current", ("chargemode", "instant_charging", "current")),
    _current(
        "pv_min_current",
        ("chargemode", "pv_charging", "min_current"),
        lowest=0,
        highest=LOWER_CURRENT_LIMIT,
        lowest_except_zero=LOWEST_CURRENT,
    ),
    _soc("pv_min_soc", ("chargemode", "pv_charging", "min_soc"), lowest=0),
    _current("pv_min_soc_current", ("chargemode", "pv_charging", "min_soc_current")),
    _current("eco_current", ("chargemode", "eco_charging", "current")),
    OpenWBNumberDescription(
        key="eco_max_price",
        kind=ElementKind.CHARGEPOINT,
        topics=(TEMPLATE_TOPIC,),
        path=("chargemode", "eco_charging", "max_price"),
        # Stored in €/Wh. Prices can be negative.
        native_unit_of_measurement=f"{CURRENCY_EURO}/{UnitOfEnergy.KILO_WATT_HOUR}",
        native_min_value=-1,
        native_max_value=1,
        native_step=0.0001,
        factor=0.001,
        whole=False,
        mode=NumberMode.BOX,
    ),
    *_limits(),
    _soc("plan_target_soc", (*PLAN, "limit", "soc_scheduled")),
    _soc("plan_surplus_soc", (*PLAN, "limit", "soc_limit")),
    _energy("plan_energy", (*PLAN, "limit", "amount")),
    _current("plan_current", (*PLAN, "current")),
    OpenWBNumberDescription(
        key="max_total_power",
        kind=ElementKind.COUNTER,
        condition=GRID_METER,
        topics=("config/max_total_power",),
        command="config/max_total_power",
        device_class=NumberDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        native_min_value=LOWEST_GRID_POWER,
        native_max_value=HIGHEST_GRID_POWER,
        native_step=1,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
    ),
    OpenWBNumberDescription(
        key="manual_soc",
        kind=ElementKind.VEHICLE,
        condition=MANUAL_SOC,
        # openWB forgets the entered value as soon as it has calculated with it,
        # so the entity shows the state of charge that results from it.
        topics=("get/soc", "soc_module/calculated_soc_state"),
        command="soc_module/calculated_soc_state/manual_soc",
        answer=("soc_module/calculated_soc_state", field("manual_soc", number)),
        device_class=NumberDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        # openWB does not calculate with 0 before the next regular query.
        native_min_value=1,
        native_max_value=100,
        native_step=1,
    ),
)


class OpenWBNumber(OpenWBControl, NumberEntity):
    """A number in openWB."""

    entity_description: OpenWBNumberDescription

    def __init__(
        self,
        hub: OpenWBHub,
        description: OpenWBNumberDescription,
        element: Element | None,
    ) -> None:
        """Take the highest current from the options."""
        super().__init__(hub, description, element)
        if description.native_max_value is None and element is not None:
            self._attr_native_max_value = hub.current_limit(element.key)

    @override
    def _process(self, topic: str, payload: str) -> None:
        if topic != self.entity_description.topics[0]:
            return
        value = read_or_unknown(self.entity_description.value, payload)
        if value is not None and self.entity_description.factor != 1:
            value = round(value / self.entity_description.factor, 6)
        self._attr_native_value = value

    @override
    async def async_set_native_value(self, value: float) -> None:
        await self._async_change(self._checked(value))

    def _checked(self, value: float) -> float:
        """Return the value as openWB stores it, or refuse it.

        Home Assistant checks the range, but lets "not a number" through and does
        not check the step.
        """
        description = self.entity_description
        lowest, highest = self.native_min_value, self.native_max_value
        if not lowest <= value <= highest:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="out_of_range",
                translation_placeholders={
                    "lowest": f"{lowest:g}",
                    "highest": f"{highest:.0f}",
                },
            )
        gap = description.lowest_except_zero
        if gap is not None and 0 < value < gap:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="current_too_low",
                translation_placeholders={
                    "lowest": f"{gap:g}",
                    "highest": f"{highest:.0f}",
                },
            )
        stored = value * description.factor
        if not description.whole:
            return round(stored, 9)
        if abs(stored - round(stored)) > 1e-6:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="not_whole"
            )
        return round(stored)


async def async_setup_entry(
    _hass: HomeAssistant,
    entry: OpenWBConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the numbers."""
    async_add_described_entities(entry, async_add_entities, NUMBERS, OpenWBNumber)

"""Sensors of openWB (SPEC.md, sections 7.1, 7.2 and 7.5 to 7.7 and 7.10)."""

from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Self, override

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfFrequency,
    UnitOfLength,
    UnitOfPower,
    UnitOfTime,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.util import dt as dt_util

from .elements import Element, ElementKind
from .entity import (
    BATTERY_CONFIGURED,
    FORECAST_CONFIGURED,
    PRICES_CONFIGURED,
    PV_CONFIGURED,
    Condition,
    OpenWBEntity,
    OpenWBEntityDescription,
    async_add_described_entities,
)
from .hub import OpenWBConfigEntry, OpenWBHub
from .io_actions import Limit
from .limit import OpenWBLimitEntity, async_add_limit_entities
from .prices import (
    Prices,
    current_price,
    parse_prices,
    price_at,
    with_slot_before,
)
from .values import (
    Reader,
    charging_time,
    connected_vehicle_soc,
    field,
    ip_address,
    item,
    negated,
    number,
    one_of,
    phases,
    read_or_unknown,
    tag,
    text,
    timestamp,
)

# Values are pushed; entities never ask for them.
PARALLEL_UPDATES = 0

# openWB calculates in euro only. Home Assistant's Energy dashboard needs the code of
# the currency, not its sign.
EURO = "EUR"

# The five modes that can be selected and two that openWB knows besides them
ACTIVE_MODES = (
    "instant_charging",
    "pv_charging",
    "eco_charging",
    "scheduled_charging",
    "time_charging",
    "bidi_charging",
    "stop",
)


@dataclass(frozen=True, kw_only=True)
class OpenWBSensorDescription(OpenWBEntityDescription, SensorEntityDescription):
    """Describes a sensor. It has one topic."""

    value: Reader[str | float | datetime]

    @override
    def for_pin(self, pin: str) -> Self:
        return replace(super().for_pin(pin), value=field(pin, self.value))


def _power(
    key: str,
    kind: ElementKind | None,
    topic: str = "get/power",
    *,
    value: Reader[float] = number,
    enabled: bool = True,
    condition: Condition | None = None,
) -> OpenWBSensorDescription:
    """Describe a power in W."""
    return OpenWBSensorDescription(
        key=key,
        kind=kind,
        topics=(topic,),
        value=value,
        condition=condition,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_display_precision=0,
        entity_registry_enabled_default=enabled,
    )


def _energy(
    key: str,
    kind: ElementKind | None,
    topic: str,
    *,
    value: Reader[float] = number,
    enabled: bool = True,
    condition: Condition | None = None,
) -> OpenWBSensorDescription:
    """Describe an energy, sent in Wh and shown in kWh.

    All of them are total_increasing, also those that start again at 0 at
    midnight or when a vehicle is plugged in: Home Assistant takes a drop by more
    than 10 % as a new start and adds up correctly. openWB resets its daily values
    some minutes after midnight, so a last_reset at midnight would be wrong.

    Some totals are calculated by openWB and can go back a little, for example
    those of hybrid inverters and virtual counters. The statistics subtract such
    a small step. With the state class total, a replaced meter that starts at 0
    would subtract everything counted so far.
    """
    return OpenWBSensorDescription(
        key=key,
        kind=kind,
        topics=(topic,),
        value=value,
        condition=condition,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1 if key.endswith("_total") else 2,
        entity_registry_enabled_default=enabled,
    )


def _soc(
    key: str,
    kind: ElementKind | None,
    topic: str = "get/soc",
    *,
    value: Reader[float] = number,
    enabled: bool = True,
    condition: Condition | None = None,
) -> OpenWBSensorDescription:
    """Describe a state of charge."""
    return OpenWBSensorDescription(
        key=key,
        kind=kind,
        topics=(topic,),
        value=value,
        condition=condition,
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=0,
        entity_registry_enabled_default=enabled,
    )


def _phase_values(
    kind: ElementKind, *, enabled: bool
) -> Iterator[OpenWBSensorDescription]:
    """Describe power, current and voltage of each phase; voltage is always off."""
    for index in range(3):
        phase = f"l{index + 1}"
        yield _power(
            f"power_{phase}",
            kind,
            "get/powers",
            value=item(index, number),
            enabled=enabled,
        )
        yield OpenWBSensorDescription(
            key=f"current_{phase}",
            kind=kind,
            topics=("get/currents",),
            value=item(index, number),
            device_class=SensorDeviceClass.CURRENT,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
            suggested_display_precision=1,
            entity_registry_enabled_default=enabled,
        )
        yield OpenWBSensorDescription(
            key=f"voltage_{phase}",
            kind=kind,
            topics=("get/voltages",),
            value=item(index, number),
            device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfElectricPotential.VOLT,
            suggested_display_precision=0,
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
        )


def _frequency(kind: ElementKind) -> OpenWBSensorDescription:
    """Describe the frequency of the grid."""
    return OpenWBSensorDescription(
        key="frequency",
        kind=kind,
        topics=("get/frequency",),
        value=number,
        device_class=SensorDeviceClass.FREQUENCY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfFrequency.HERTZ,
        suggested_display_precision=2,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    )


def _forecast(day: str) -> OpenWBSensorDescription:
    """Describe the PV yield that openWB expects for a day.

    It is no total: it goes up and down with the weather, so it has no statistics.
    """
    return OpenWBSensorDescription(
        key=f"pv_forecast_{day}",
        kind=None,
        topics=(f"optional/forecast/get/{day}_kwh",),
        value=number,
        condition=FORECAST_CONFIGURED,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
    )


def _error_messages() -> Iterator[OpenWBSensorDescription]:
    """Describe the text that explains a problem, which every element has.

    Without a problem it is openWB's own text for that, or a remark.
    """
    for kind in ElementKind:
        yield OpenWBSensorDescription(
            key="error_message",
            kind=kind,
            topics=("get/fault_str",),
            value=text,
            free_text=True,
            entity_category=EntityCategory.DIAGNOSTIC,
        )


ELECTRICITY_PRICE = OpenWBSensorDescription(
    key="electricity_price",
    kind=None,
    topics=("optional/ep/get/prices",),
    value=current_price,
    condition=PRICES_CONFIGURED,
    state_class=SensorStateClass.MEASUREMENT,
    native_unit_of_measurement=f"{EURO}/{UnitOfEnergy.KILO_WATT_HOUR}",
    suggested_display_precision=4,
)

HUB_SENSORS = (
    _power("home_consumption", None, "counter/set/home_consumption"),
    _energy("home_consumption_today", None, "counter/set/daily_yield_home_consumption"),
    _power("charging_power_total", None, "chargepoint/get/power"),
    _energy("charged_total", None, "chargepoint/get/imported"),
    # openWB reports production as negative.
    _power(
        "pv_power_total",
        None,
        "pv/get/power",
        value=negated,
        condition=PV_CONFIGURED,
    ),
    _energy("pv_today", None, "pv/get/daily_exported", condition=PV_CONFIGURED),
    _energy(
        "pv_month",
        None,
        "pv/get/monthly_exported",
        enabled=False,
        condition=PV_CONFIGURED,
    ),
    _energy(
        "pv_year",
        None,
        "pv/get/yearly_exported",
        enabled=False,
        condition=PV_CONFIGURED,
    ),
    _energy("pv_total", None, "pv/get/exported", condition=PV_CONFIGURED),
    _forecast("today"),
    _forecast("tomorrow"),
    _power("battery_power_total", None, "bat/get/power", condition=BATTERY_CONFIGURED),
    _soc("battery_soc_total", None, "bat/get/soc", condition=BATTERY_CONFIGURED),
    _energy(
        "battery_charged_today",
        None,
        "bat/get/daily_imported",
        condition=BATTERY_CONFIGURED,
    ),
    _energy(
        "battery_discharged_today",
        None,
        "bat/get/daily_exported",
        condition=BATTERY_CONFIGURED,
    ),
    ELECTRICITY_PRICE,
    OpenWBSensorDescription(
        key="ip_address",
        kind=None,
        topics=("system/ip_address",),
        value=ip_address,
        free_text=True,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)

CHARGEPOINT_SENSORS = (
    _power("charging_power", ElementKind.CHARGEPOINT),
    *_phase_values(ElementKind.CHARGEPOINT, enabled=True),
    _energy("charged_today", ElementKind.CHARGEPOINT, "get/daily_imported"),
    _energy("charged_total", ElementKind.CHARGEPOINT, "get/imported"),
    _energy(
        "discharged_today",
        ElementKind.CHARGEPOINT,
        "get/daily_exported",
        enabled=False,
    ),
    _energy("discharged_total", ElementKind.CHARGEPOINT, "get/exported", enabled=False),
    _energy(
        "charged_since_plugged",
        ElementKind.CHARGEPOINT,
        "set/log",
        value=field("imported_since_plugged", number),
    ),
    OpenWBSensorDescription(
        key="range_charged",
        kind=ElementKind.CHARGEPOINT,
        topics=("set/log",),
        value=field("range_charged", number),
        device_class=SensorDeviceClass.DISTANCE,
        # Not a total: it can be negative, because openWB calculates it from the
        # range that the vehicle reports.
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        suggested_display_precision=0,
    ),
    *(
        _energy(
            f"charged_from_{name}",
            ElementKind.CHARGEPOINT,
            "set/log",
            value=field("charged_energy_by_source", field(source, number)),
        )
        for name, source in (
            ("grid", "grid"),
            ("pv", "pv"),
            ("battery", "bat"),
            # Vehicles that discharge at another chargepoint
            ("chargepoints", "cp"),
        )
    ),
    OpenWBSensorDescription(
        key="charging_costs",
        kind=ElementKind.CHARGEPOINT,
        topics=("set/log",),
        value=field("costs", number),
        device_class=SensorDeviceClass.MONETARY,
        # No state class: Home Assistant allows only "total" for money, and would
        # subtract the costs again when openWB starts at 0.
        native_unit_of_measurement=EURO,
        suggested_display_precision=2,
    ),
    OpenWBSensorDescription(
        key="charging_time",
        kind=ElementKind.CHARGEPOINT,
        topics=("set/log",),
        value=charging_time,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        suggested_unit_of_measurement=UnitOfTime.MINUTES,
        suggested_display_precision=0,
    ),
    _soc(
        "soc_at_start",
        ElementKind.CHARGEPOINT,
        "set/log",
        value=field("soc_at_start", number),
        enabled=False,
    ),
    _frequency(ElementKind.CHARGEPOINT),
    OpenWBSensorDescription(
        key="phases_in_use",
        kind=ElementKind.CHARGEPOINT,
        topics=("get/phases_in_use",),
        value=phases,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
    ),
    OpenWBSensorDescription(
        key="target_current",
        kind=ElementKind.CHARGEPOINT,
        topics=("set/current",),
        value=number,
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        suggested_display_precision=1,
    ),
    OpenWBSensorDescription(
        key="status",
        kind=ElementKind.CHARGEPOINT,
        topics=("get/state_str",),
        value=text,
        free_text=True,
    ),
    OpenWBSensorDescription(
        key="active_mode",
        kind=ElementKind.CHARGEPOINT,
        topics=("get/connected_vehicle/config",),
        value=field("chargemode", one_of(ACTIVE_MODES)),
        device_class=SensorDeviceClass.ENUM,
        options=list(ACTIVE_MODES),
    ),
    OpenWBSensorDescription(
        key="vehicle_name",
        kind=ElementKind.CHARGEPOINT,
        topics=("get/connected_vehicle/info",),
        value=field("name", text),
        free_text=True,
    ),
    OpenWBSensorDescription(
        key="charge_template_name",
        kind=ElementKind.CHARGEPOINT,
        topics=("set/charge_template",),
        value=field("name", text),
        free_text=True,
        # Nearly always the one that is selected for the vehicle
        entity_registry_enabled_default=False,
    ),
    _soc(
        "vehicle_soc",
        ElementKind.CHARGEPOINT,
        "get/connected_vehicle/soc",
        value=connected_vehicle_soc,
    ),
    OpenWBSensorDescription(
        key="rfid",
        kind=ElementKind.CHARGEPOINT,
        # The tag in use; get/rfid holds only a fresh scan.
        topics=("set/rfid",),
        value=tag,
        free_text=True,
        entity_category=EntityCategory.DIAGNOSTIC,
        # Personal data
        entity_registry_enabled_default=False,
    ),
)

COUNTER_SENSORS = (
    # Negative is export
    _power("power", ElementKind.COUNTER),
    *_phase_values(ElementKind.COUNTER, enabled=False),
    _frequency(ElementKind.COUNTER),
    _energy("imported_today", ElementKind.COUNTER, "get/daily_imported"),
    _energy("exported_today", ElementKind.COUNTER, "get/daily_exported"),
    _energy("imported_total", ElementKind.COUNTER, "get/imported"),
    _energy("exported_total", ElementKind.COUNTER, "get/exported"),
)

BATTERY_SENSORS = (
    _soc("soc", ElementKind.BATTERY),
    # Positive is charging
    _power("power", ElementKind.BATTERY),
    _energy("charged_today", ElementKind.BATTERY, "get/daily_imported"),
    _energy("discharged_today", ElementKind.BATTERY, "get/daily_exported"),
    _energy("charged_total", ElementKind.BATTERY, "get/imported"),
    _energy("discharged_total", ElementKind.BATTERY, "get/exported"),
)

INVERTER_SENSORS = (
    # openWB reports production as negative.
    _power("power", ElementKind.INVERTER, value=negated),
    _energy("produced_today", ElementKind.INVERTER, "get/daily_exported"),
    _energy(
        "produced_month", ElementKind.INVERTER, "get/monthly_exported", enabled=False
    ),
    _energy(
        "produced_year", ElementKind.INVERTER, "get/yearly_exported", enabled=False
    ),
    _energy("produced_total", ElementKind.INVERTER, "get/exported"),
)

CONSUMER_SENSORS = (
    _power("power", ElementKind.CONSUMER),
    *_phase_values(ElementKind.CONSUMER, enabled=False),
    _energy("consumed_today", ElementKind.CONSUMER, "get/daily_imported"),
    _energy("consumed_total", ElementKind.CONSUMER, "get/imported"),
    _energy("exported_total", ElementKind.CONSUMER, "get/exported", enabled=False),
    OpenWBSensorDescription(
        key="status",
        kind=ElementKind.CONSUMER,
        topics=("get/state_str",),
        value=text,
        free_text=True,
    ),
)

VEHICLE_SENSORS = (
    _soc("soc", ElementKind.VEHICLE),
    OpenWBSensorDescription(
        key="range",
        kind=ElementKind.VEHICLE,
        topics=("get/range",),
        value=number,
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        suggested_display_precision=0,
    ),
    OpenWBSensorDescription(
        key="odometer",
        kind=ElementKind.VEHICLE,
        topics=("get/odometer",),
        value=number,
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        suggested_display_precision=0,
        # Most vehicle modules of openWB do not know it.
        entity_registry_enabled_default=False,
    ),
    OpenWBSensorDescription(
        key="soc_updated",
        kind=ElementKind.VEHICLE,
        topics=("get/soc_timestamp",),
        value=timestamp,
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
)

# What the voltage or current at an input means depends on its configuration in
# openWB, so there is no unit. Some devices put other numbers there.
IO_SENSORS = tuple(
    OpenWBSensorDescription(
        key=f"analog_{direction}",
        kind=ElementKind.IO,
        topics=(f"get/analog_{direction}",),
        pins=(direction, "analog"),
        value=number,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    )
    for direction in ("input", "output")
)

SENSORS: tuple[OpenWBSensorDescription, ...] = (
    *HUB_SENSORS,
    *CHARGEPOINT_SENSORS,
    *COUNTER_SENSORS,
    *BATTERY_SENSORS,
    *INVERTER_SENSORS,
    *CONSUMER_SENSORS,
    *VEHICLE_SENSORS,
    *IO_SENSORS,
    *_error_messages(),
)

LIMITED_SINCE = OpenWBSensorDescription(
    key="consumption_limited_since",
    kind=ElementKind.IO,
    # It comes from the IO actions.
    topics=(),
    value=timestamp,
    device_class=SensorDeviceClass.TIMESTAMP,
)


class OpenWBSensor(OpenWBEntity, SensorEntity):
    """A sensor of openWB."""

    entity_description: OpenWBSensorDescription

    @override
    def _process(self, topic: str, payload: str) -> None:
        self._attr_native_value = read_or_unknown(
            self.entity_description.value, payload
        )


class OpenWBElectricityPrice(OpenWBSensor):
    """The price of the current time slot. It changes without a new message."""

    _cancel_timer: CALLBACK_TYPE | None = None

    def __init__(
        self,
        hub: OpenWBHub,
        description: OpenWBSensorDescription,
        element: Element | None,
    ) -> None:
        """Begin without prices."""
        super().__init__(hub, description, element)
        self._prices: Prices = {}

    @override
    def _process(self, topic: str, payload: str) -> None:
        prices = read_or_unknown(parse_prices, payload) or {}
        self._prices = with_slot_before(prices, self._prices)
        self._calculate()

    @callback
    def _calculate(self) -> None:
        """Find the current price and wait until the next one."""
        self._stop_timer()
        price, change = price_at(self._prices, dt_util.utcnow().timestamp())
        self._attr_native_value = price
        if change is not None:
            self._cancel_timer = async_track_point_in_utc_time(
                self.hass, self._changed, dt_util.utc_from_timestamp(change)
            )

    @callback
    def _changed(self, _now: datetime) -> None:
        self._cancel_timer = None
        self._calculate()
        self.async_write_ha_state()

    @callback
    def _stop_timer(self) -> None:
        if self._cancel_timer is not None:
            self._cancel_timer()
            self._cancel_timer = None

    @override
    async def async_will_remove_from_hass(self) -> None:
        self._stop_timer()
        await super().async_will_remove_from_hass()


class OpenWBLimitedSince(OpenWBLimitEntity, SensorEntity):
    """Since when a signal at an I/O device limits consumption."""

    entity_description: OpenWBSensorDescription

    @override
    @callback
    def _show(self, limit: Limit | None) -> None:
        self._attr_native_value = limit.since if limit else None


def _create(
    hub: OpenWBHub, description: OpenWBSensorDescription, element: Element | None
) -> OpenWBSensor:
    """Create the entity for a description."""
    if description is ELECTRICITY_PRICE:
        return OpenWBElectricityPrice(hub, description, element)
    return OpenWBSensor(hub, description, element)


async def async_setup_entry(
    _hass: HomeAssistant,
    entry: OpenWBConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors."""
    async_add_described_entities(entry, async_add_entities, SENSORS, _create)
    async_add_limit_entities(
        entry, async_add_entities, (LIMITED_SINCE,), OpenWBLimitedSince
    )

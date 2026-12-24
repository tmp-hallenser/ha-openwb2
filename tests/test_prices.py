"""Test the electricity price, which changes without a message from openWB."""

from datetime import timedelta
import json

from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.energy.validate import ENERGY_PRICE_UNITS
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.openwb2.prices import parse_prices, price_at, with_slot_before
from custom_components.openwb2.values import UnusableValueError
from dev.openwb import SimulatedOpenWB

from .common import entity_id, state_of
from .fake import FakeBroker

TOPIC = "openWB/optional/ep/get/prices"
PRICE = "electricity_price"
START = dt_util.utc_from_timestamp(1_800_000_000)
HOUR = 3600
QUARTER = 900


@pytest.fixture
def at_start(freezer: FrozenDateTimeFactory) -> FrozenDateTimeFactory:
    """Stop the clock at the beginning of an hour."""
    freezer.move_to(START)
    return freezer


def slots(*prices: float, length: int = HOUR, first: int = 0) -> str:
    """Return a payload with prices in €/kWh, beginning at a slot."""
    start = int(START.timestamp())
    return json.dumps(
        {
            str(start + (first + index) * length): price / 1000
            for index, price in enumerate(prices)
        }
    )


async def move(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, minutes: float
) -> None:
    """Go to a number of minutes after the start.

    A heartbeat is not needed: the entity is asked for its value, not its state.
    """
    freezer.move_to(START + timedelta(minutes=minutes))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def price(
    hass: HomeAssistant,
    openwb: SimulatedOpenWB,
    freezer: FrozenDateTimeFactory,
    minutes: float,
) -> str | None:
    """Return the state at a time, without another message about prices."""
    openwb.tick()
    await move(hass, freezer, minutes)
    openwb.tick()
    await hass.async_block_till_done()
    return state_of(hass, PRICE)


@pytest.mark.parametrize("length", [QUARTER, HOUR])
async def test_new_slot(
    hass: HomeAssistant,
    at_start: FrozenDateTimeFactory,
    *,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    length: int,
) -> None:
    """The price changes when a slot begins, and nothing is left after the last."""
    broker.publish(TOPIC, slots(0.3, -0.01, 0.25, length=length))
    assert state_of(hass, PRICE) == "0.3"
    minutes = length / 60
    for time, expected in (
        (minutes - 0.1, "0.3"),
        (minutes, "-0.01"),
        (2 * minutes - 0.1, "-0.01"),
        (2 * minutes, "0.25"),
        (3 * minutes - 0.1, "0.25"),
        (3 * minutes, STATE_UNKNOWN),
        (9 * minutes, STATE_UNKNOWN),
    ):
        assert await price(hass, openwb, at_start, time) == expected, time


async def test_before_the_first_slot(
    hass: HomeAssistant,
    at_start: FrozenDateTimeFactory,
    *,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """A later price is not taken for the current one, unlike in openWB."""
    broker.publish(TOPIC, "{}")
    assert state_of(hass, PRICE) == STATE_UNKNOWN
    broker.publish(TOPIC, slots(0.3, 0.2, first=1))
    assert state_of(hass, PRICE) == STATE_UNKNOWN
    assert await price(hass, openwb, at_start, 60) == "0.3"


async def test_removed_slots(
    hass: HomeAssistant,
    at_start: FrozenDateTimeFactory,
    *,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """The slot in use stays known when openWB removes it or has only one left."""
    broker.publish(TOPIC, slots(0.3, 0.2, 0.1))
    # openWB has asked its provider again in the middle of the hour.
    broker.publish(TOPIC, slots(0.2, 0.1, first=1))
    assert await price(hass, openwb, at_start, 55) == "0.3"
    assert await price(hass, openwb, at_start, 60) == "0.2"
    assert await price(hass, openwb, at_start, 120) == "0.1"
    for _ in range(2):
        broker.publish(TOPIC, slots(0.1, first=2))
        assert await price(hass, openwb, at_start, 170) == "0.1"
    assert await price(hass, openwb, at_start, 180) == STATE_UNKNOWN


async def test_connection_lost(
    hass: HomeAssistant,
    at_start: FrozenDateTimeFactory,
    *,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """Prices from before a lost connection do not come back."""
    broker.publish(TOPIC, slots(0.3, 0.2))
    broker.lose_connections()
    broker.publish(TOPIC, "")
    broker.restore_connections()
    await hass.async_block_till_done()
    assert state_of(hass, PRICE) == STATE_UNKNOWN
    assert await price(hass, openwb, at_start, 60) == STATE_UNKNOWN


async def test_only_if_configured(
    hass: HomeAssistant, openwb: SimulatedOpenWB, loaded_entry: MockConfigEntry
) -> None:
    """Without a provider of prices or forecasts there is no entity for them."""
    forecasts = ("pv_forecast_today", "pv_forecast_tomorrow")
    openwb._set("optional/ep/configured", False)
    await hass.async_block_till_done()
    assert entity_id(hass, PRICE) is None
    assert all(entity_id(hass, name) for name in forecasts)
    openwb._set("optional/forecast/configured", False)
    openwb._set("optional/ep/configured", True)
    await hass.async_block_till_done()
    assert state_of(hass, PRICE) == "0.285"
    assert not any(entity_id(hass, name) for name in forecasts)


async def test_unit(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    loaded_entry: MockConfigEntry,
) -> None:
    """Home Assistant's Energy dashboard accepts the unit."""
    name = entity_id(hass, PRICE)
    state = hass.states.get(name or "")
    assert state is not None
    unit = state.attributes[ATTR_UNIT_OF_MEASUREMENT]
    assert unit in {f"EUR{unit}" for unit in ENERGY_PRICE_UNITS}


def test_slot_before() -> None:
    """An older slot is only kept if it ends where the new ones begin."""
    old = {0: 1.0, HOUR: 2.0}
    assert with_slot_before({HOUR: 3.0}, old) == {0: 1.0, HOUR: 3.0}
    assert with_slot_before({2 * HOUR: 3.0}, old) == {HOUR: 2.0, 2 * HOUR: 3.0}
    assert with_slot_before({3 * HOUR: 3.0}, old) == {3 * HOUR: 3.0}
    assert with_slot_before({0: 3.0}, old) == {0: 3.0}
    assert with_slot_before({}, old) == {}
    # Without another slot, the length is the shortest one.
    assert price_at({0: 1.0}, QUARTER - 1) == (1.0, QUARTER)
    assert price_at({0: 1.0}, QUARTER) == (None, None)


@pytest.mark.parametrize(
    "content",
    [[], 5, {"x": 1}, {"-5": 1}, {"": 1}, {"5": None}, {"5": "1"}, {"5": True}],
)
def test_unusable(content: object) -> None:
    """Nothing is guessed from prices that openWB would not send."""
    with pytest.raises(UnusableValueError):
        parse_prices(content)


def test_order() -> None:
    """The slots are sorted, whatever their order and form."""
    assert list(parse_prices({"7200.0": 0.0001, "3600": 0.0002}).items()) == [
        (3600, 0.2),
        (7200, 0.1),
    ]

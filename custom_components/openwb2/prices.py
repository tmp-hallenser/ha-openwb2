"""Find the electricity price that is valid now (SPEC.md, section 7.9).

openWB sends one object with the prices of the next hours: the beginning of each time
slot in seconds since 1970, and the price in €/Wh. It does not say how long a slot
is. That depends on the provider, usually 15 minutes or an hour.
"""

from datetime import timedelta
from itertools import pairwise
import re

from homeassistant.util import dt as dt_util

from .values import UnusableValueError, number

# From the beginning of each slot to its price, in the order of time
type Prices = dict[int, float]

# If nothing tells how long a slot is, this is the shortest one that openWB uses.
SHORTEST_SLOT = int(timedelta(minutes=15).total_seconds())
_WATT_HOURS = 1000


def parse_prices(content: object) -> Prices:
    """Read the prices, in €/kWh."""
    if not isinstance(content, dict):
        raise UnusableValueError("Not an object")
    prices: Prices = {}
    for start, price in content.items():
        if not re.fullmatch(r"\d{1,12}(\.0*)?", start, re.ASCII):
            raise UnusableValueError("Not a time")
        prices[int(float(start))] = round(number(price) * _WATT_HOURS, 6)
    return dict(sorted(prices.items()))


def slot_length(prices: Prices) -> int:
    """Return how long the last slot is: as long as the shortest one before it."""
    return min(
        (end - start for start, end in pairwise(prices)),
        default=SHORTEST_SLOT,
    )


def with_slot_before(new: Prices, old: Prices) -> Prices:
    """Add the slot before the first one, if it is known from the last message.

    openWB removes slots that have passed. It also leaves out the current one when it
    asks its provider again more than 15 minutes after the slot has begun. And with a
    single slot left, only the one before tells how long it is.
    """
    first = next(iter(new), None)
    if first is None:
        return new
    before = max((start for start in old if start < first), default=None)
    if before is None or max(old) + slot_length(old) < first:
        return new
    return {before: old[before], **new}


def price_at(prices: Prices, moment: float) -> tuple[float | None, int | None]:
    """Return the price at a moment and when this changes, None if never."""
    price = None
    for start, value in prices.items():
        if start > moment:
            return price, start
        price = value
    if not prices or moment >= (end := max(prices) + slot_length(prices)):
        return None, None
    return price, end


def current_price(content: object) -> float | None:
    """Read the price that is valid now, None if there is none."""
    return price_at(parse_prices(content), dt_util.utcnow().timestamp())[0]

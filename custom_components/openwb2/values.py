"""Turn what openWB sends into what entities show.

A reader gets the content of a topic and returns the value. It returns None if
openWB says that there is no value, and raises UnusableValueError if the content
is not what it should be. Entities show "unknown" in both cases (SPEC.md, 7.9);
the difference matters to ``scripts/live_entities.py``.
"""

from collections.abc import Callable, Collection
from datetime import datetime
import json

from homeassistant.const import MAX_LENGTH_STATE_STATE
from homeassistant.util import dt as dt_util

type Reader[T] = Callable[[object], T | None]

# No quantity here comes near this. Larger numbers do not fit into a state.
_LARGEST_NUMBER = 1e15


class UnusableValueError(ValueError):
    """The content of a topic is not what it should be."""


def read[T](reader: Reader[T], payload: str) -> T | None:
    """Return the value of a payload or raise an UnusableValueError."""
    try:
        content = json.loads(payload)
    except (ValueError, RecursionError) as err:
        raise UnusableValueError("Not JSON") from err
    return None if content is None else reader(content)


def read_or_unknown[T](reader: Reader[T], payload: str) -> T | None:
    """Return the value of a payload, None if it is unknown for any reason."""
    try:
        return read(reader, payload)
    except UnusableValueError:
        return None


def number(content: object) -> float:
    """Read a number. True and false are none, nor are NaN and infinity."""
    if (
        isinstance(content, (int, float))
        and not isinstance(content, bool)
        and abs(content) < _LARGEST_NUMBER
    ):
        return content
    raise UnusableValueError("Not a number")


def negated(content: object) -> float:
    """Read a number and change its sign. Zero does not become -0."""
    return 0 - number(content)


def boolean(content: object) -> bool:
    """Read true or false."""
    if isinstance(content, bool):
        return content
    raise UnusableValueError("Neither true nor false")


def not_zero(content: object) -> bool:
    """Read a number that means "no" if it is 0."""
    return number(content) != 0


def phases(content: object) -> int:
    """Read a number of phases."""
    if isinstance(content, int) and number(content) in range(4):
        return content
    raise UnusableValueError("Not a number of phases")


def text(content: object) -> str | None:
    """Read a text, as much of it as fits into a state."""
    if not isinstance(content, str):
        raise UnusableValueError("Not a text")
    content = content.strip()
    if len(content) > MAX_LENGTH_STATE_STATE:
        content = f"{content[: MAX_LENGTH_STATE_STATE - 1]}…"
    return content or None


def ip_address(content: object) -> str | None:
    """Read an IP address. openWB sends "unknown" until it has one."""
    address = text(content)
    return None if address == "unknown" else address


def tag(content: object) -> str | None:
    """Read an RFID tag, which may consist of digits only."""
    if isinstance(content, int) and not isinstance(content, bool):
        content = str(content)
    return text(content)


def timestamp(content: object) -> datetime | None:
    """Read seconds since 1970, 0 means never."""
    seconds = number(content)
    if seconds == 0:
        return None
    try:
        return dt_util.utc_from_timestamp(seconds)
    except (ValueError, OverflowError, OSError) as err:
        raise UnusableValueError("Not a time") from err


def one_of(options: Collection[str]) -> Reader[str]:
    """Return a reader for one of the given texts."""

    def reader(content: object) -> str:
        if isinstance(content, str) and content in options:
            return content
        raise UnusableValueError("Not a known option")

    return reader


def item[T](index: int, reader: Reader[T]) -> Reader[T]:
    """Return a reader for one entry of a list."""

    def list_reader(content: object) -> T | None:
        if not isinstance(content, list) or len(content) <= index:
            raise UnusableValueError("Not a list or too short")
        return None if content[index] is None else reader(content[index])

    return list_reader


def field[T](name: str, reader: Reader[T]) -> Reader[T]:
    """Return a reader for one field of a JSON object."""

    def object_reader(content: object) -> T | None:
        if not isinstance(content, dict) or name not in content:
            raise UnusableValueError("Not an object or without this field")
        return None if content[name] is None else reader(content[name])

    return object_reader


def charging_time(content: object) -> float | None:
    """Read for how many seconds a vehicle has been charging.

    openWB adds the time since charging began only when it ends. Until then, it
    sends when that was.
    """
    seconds = field("time_charged", number)(content)
    if seconds is None or not isinstance(content, dict):
        return seconds
    if (start := content.get("timestamp_start_charging")) is not None:
        seconds += max(0, dt_util.utcnow().timestamp() - number(start))
    return round(seconds)


def connected_vehicle_soc(content: object) -> float | None:
    """Read the state of charge of the vehicle at a chargepoint.

    For a vehicle without a SoC module openWB sends 0 % without a time.
    """
    soc = field("soc", number)(content)
    if soc == 0 and isinstance(content, dict) and content.get("timestamp", 0) is None:
        return None
    return soc

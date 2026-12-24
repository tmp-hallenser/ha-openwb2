"""Test reading values, above all those that make no sense."""

from datetime import UTC, datetime
import json

import pytest

from custom_components.openwb2.binary_sensor import BINARY_SENSORS
from custom_components.openwb2.sensor import ACTIVE_MODES, SENSORS
from custom_components.openwb2.values import (
    Reader,
    UnusableValueError,
    boolean,
    connected_vehicle_soc,
    field,
    item,
    negated,
    not_zero,
    number,
    one_of,
    phases,
    read,
    read_or_unknown,
    tag,
    text,
    timestamp,
)


@pytest.mark.parametrize(
    ("reader", "content", "expected"),
    [
        (number, 0, 0),
        (number, -1.5, -1.5),
        (negated, -3200, 3200),
        # Standby consumption stays negative.
        (negated, 12, -12),
        (boolean, False, False),
        (not_zero, 0, False),
        (not_zero, 1, True),
        (not_zero, 2, True),
        (phases, 0, 0),
        (phases, 3, 3),
        (text, " Text ", "Text"),
        (text, "", None),
        (text, "x" * 255, "x" * 255),
        (text, "x" * 256, "x" * 254 + "…"),
        (tag, "0123", "0123"),
        (tag, 123, "123"),
        (timestamp, 1767225600.0, datetime(2026, 1, 1, tzinfo=UTC)),
        (timestamp, 0, None),
        (one_of(("a", "b")), "b", "b"),
        (item(1, number), [1, 2, 3], 2),
        (item(1, number), [1, None, 3], None),
        (field("a", number), {"a": 1}, 1),
        (field("a", number), {"a": None}, None),
        (connected_vehicle_soc, {"soc": 50, "timestamp": 1767225600}, 50),
        (connected_vehicle_soc, {"soc": 0, "timestamp": 1767225600}, 0),
        (connected_vehicle_soc, {"soc": 0}, 0),
        (connected_vehicle_soc, {"soc": 50, "timestamp": None}, 50),
        (connected_vehicle_soc, {"soc": None, "timestamp": None}, None),
        # No SoC module
        (connected_vehicle_soc, {"soc": 0, "timestamp": None}, None),
    ],
)
def test_read(reader: Reader[object], content: object, expected: object) -> None:
    """Usable values are taken over with the right type."""
    value = read(reader, json.dumps(content))
    assert value == expected
    assert type(value) is type(expected)


def test_no_negative_zero() -> None:
    """An inverter without production shows 0 and not -0."""
    assert str(read(negated, "0.0")) == "0.0"


@pytest.mark.parametrize(
    ("reader", "payload"),
    [
        (number, "true"),
        (number, '"12"'),
        (number, "NaN"),
        (number, "-Infinity"),
        (number, "1e400"),
        (number, "9" * 400),
        (boolean, "1"),
        (boolean, '"true"'),
        (not_zero, "true"),
        (phases, "4"),
        (phases, "-1"),
        (phases, "1.0"),
        (phases, "true"),
        (text, "12"),
        (tag, "true"),
        (tag, "1.5"),
        (timestamp, "-1e14"),
        (one_of(("a", "b")), '"c"'),
        (one_of(("a", "b")), '["a"]'),
        (item(2, number), "[1, 2]"),
        (item(0, number), '{"0": 1}'),
        (item(0, number), '["1", 2, 3]'),
        (field("a", number), '{"b": 1}'),
        (field("a", number), "[1]"),
        (field("a", number), '{"a": []}'),
        (connected_vehicle_soc, "50"),
        (connected_vehicle_soc, "{}"),
        (number, ""),
        (number, "no JSON"),
        (number, "{"),
        (number, "[" * 100_000),
    ],
)
def test_unusable(reader: Reader[object], payload: str) -> None:
    """Everything else is refused, and shown as unknown."""
    with pytest.raises(UnusableValueError):
        read(reader, payload)
    assert read_or_unknown(reader, payload) is None


def test_null_is_unknown(subtests: pytest.Subtests) -> None:
    """There is no entity that turns null into 0 or off."""
    readers: list[tuple[str, Reader[object]]] = [
        *((f"{sensor.kind} {sensor.key}", sensor.value) for sensor in SENSORS),
        *((f"{sensor.kind} {sensor.key}", sensor.value) for sensor in BINARY_SENSORS),
    ]
    for name, reader in readers:
        with subtests.test(name):
            assert read(reader, "null") is None


def test_active_modes() -> None:
    """Besides the selectable modes, openWB knows two more."""
    assert set(ACTIVE_MODES) == {
        "instant_charging",
        "pv_charging",
        "eco_charging",
        "scheduled_charging",
        "stop",
        "time_charging",
        "bidi_charging",
    }

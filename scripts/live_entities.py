"""Check by hand what the entities would show for a real openWB.

    .venv/bin/python scripts/live_entities.py

It only reads: it uses the login and the connection of ``live_check.py``, which
refuses to publish, and subscribes only to the topics of the read-only entities.
For each kind of element and each entity it prints one of

    value                       and whether its type and range are plausible
    unknown (missing topic)     nothing arrived
    unknown (null)              openWB says that there is no value
    unknown (not parseable)     the integration cannot use what arrived

and nothing else: no values, names or IDs. If elements of the same kind differ,
each result is printed once, without saying how often. With ``--show-values`` it
adds numbers, but still no texts, names or RFID tags. That output is meant for
the maintainer's own terminal only. It writes no files.
"""

import argparse
import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
import logging
from pathlib import Path
import sys

# Not even compiled Python files
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parent.parent))

from homeassistant.components.sensor import (  # noqa: E402 - needs the path above
    SensorDeviceClass,
)

from custom_components.openwb2.binary_sensor import (  # noqa: E402 - needs the path above
    BINARY_SENSORS,
    OpenWBBinarySensorDescription,
)
from custom_components.openwb2.connection import (  # noqa: E402 - needs the path above
    ConnectionSettings,
    Message,
    OpenWBConnection,
)
from custom_components.openwb2.elements import (  # noqa: E402 - needs the path above
    BRANCHES,
    ELEMENT_TOPICS,
    Element,
    ElementKind,
    parse_element,
)
from custom_components.openwb2.entity import (  # noqa: E402 - needs the path above
    parse_pins,
)
from custom_components.openwb2.io_actions import (  # noqa: E402 - needs the path above
    limiting_device,
)
from custom_components.openwb2.sensor import (  # noqa: E402 - needs the path above
    LIMITED_SINCE,
    SENSORS,
    OpenWBSensorDescription,
)
from custom_components.openwb2.values import (  # noqa: E402 - needs the path above
    UnusableValueError,
    read,
)
from scripts.live_check import (  # noqa: E402 - needs the path above
    ENV_FILE,
    SECONDS,
    ReadOnlyConnection,
    find_settings,
    load_login,
)

type Description = OpenWBSensorDescription | OpenWBBinarySensorDescription

# "Consumption limited" has the same source as the time when that began.
DESCRIPTIONS: tuple[Description, ...] = (*SENSORS, LIMITED_SINCE, *BINARY_SENSORS)
# What is needed besides the topics of the entities
FURTHER_TOPICS = (*ELEMENT_TOPICS, "io/action/+/config", "io/action/+/timestamp")

# Plausible values in the unit of openWB, by device class and for some keys
RANGES: dict[str, tuple[float, float]] = {
    SensorDeviceClass.POWER: (-100_000, 100_000),
    SensorDeviceClass.ENERGY: (0, 1_000_000_000),
    SensorDeviceClass.CURRENT: (-500, 500),
    SensorDeviceClass.VOLTAGE: (0, 500),
    SensorDeviceClass.FREQUENCY: (40, 60),
    SensorDeviceClass.BATTERY: (0, 100),
    SensorDeviceClass.DISTANCE: (0, 1000),
    # A session, in euro. Prices can be negative.
    SensorDeviceClass.MONETARY: (-100, 1000),
    # A vehicle can stay plugged in for weeks.
    SensorDeviceClass.DURATION: (0, 10_000_000),
    "electricity_price": (-2, 5),
    # What a day can bring, in kWh
    "pv_forecast_today": (0, 1000),
    "pv_forecast_tomorrow": (0, 1000),
    "odometer": (0, 2_000_000),
    # Calculated from the range before and after
    "range_charged": (-1000, 1000),
    "phases_in_use": (0, 3),
    # Any unit, and some devices put a time there
    "analog_input": (-1e10, 1e10),
    "analog_output": (-1e10, 1e10),
    # Inverters use a little power at night. A wrong sign would be far below.
    "pv_power_total": (-500, 100_000),
    f"{ElementKind.INVERTER}.power": (-500, 100_000),
}
OLDEST = datetime(2015, 1, 1, tzinfo=UTC)


def topic_of(description: Description) -> str:
    """Return the topic with the value of an entity, "+" stands for an ID."""
    topic = description.topics[0]
    if description.kind is None:
        return topic
    return f"{BRANCHES[description.kind]}/+/{topic}"


async def collect(connection: OpenWBConnection, seconds: float) -> dict[str, str]:
    """Return what arrives within some seconds."""
    payloads: dict[str, str] = {}

    def received(message: Message) -> None:
        payloads[message.topic] = message.payload

    described = [
        topic_of(description) for description in DESCRIPTIONS if description.topics
    ]
    for topic in {*FURTHER_TOPICS, *described}:
        connection.subscribe(topic, received)
    await connection.connect()
    try:
        await asyncio.sleep(seconds)
    finally:
        await connection.disconnect()
    return payloads


def is_type_plausible(description: Description, value: object) -> bool:
    """Return whether a value has the type its entity needs."""
    if isinstance(description, OpenWBBinarySensorDescription):
        return isinstance(value, bool)
    match description.device_class:
        case SensorDeviceClass.TIMESTAMP:
            return isinstance(value, datetime)
        case SensorDeviceClass.ENUM:
            return isinstance(value, str)
        case None if description.state_class is None:
            return isinstance(value, str)
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def is_range_plausible(description: Description, value: object) -> bool:
    """Return whether a value is one that a real openWB can have."""
    if isinstance(value, datetime):
        return OLDEST < value < datetime.now(UTC) + timedelta(days=1)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        for name in (
            f"{description.kind}.{description.key}",
            description.key,
            # For a single input or output, the key contains its name too.
            description.translation_key,
            description.device_class,
        ):
            if name in RANGES:
                lowest, highest = RANGES[name]
                return lowest <= value <= highest
        return False
    if isinstance(description, OpenWBSensorDescription) and description.options:
        return value in description.options
    return True


def describe(description: Description, payload: str | None, *, show: bool) -> str:
    """Return what is printed for the value of one entity."""
    if not payload:
        return "unknown (missing topic)"
    try:
        value = read(description.value, payload)
    except UnusableValueError:
        return "unknown (not parseable)"
    if value is None:
        return "unknown (null)"
    words = [
        f"{name} {'plausible' if plausible else 'NOT PLAUSIBLE'}"
        for name, plausible in (
            ("type", is_type_plausible(description, value)),
            ("range", is_range_plausible(description, value)),
        )
    ]
    shown = ""
    # Tags are texts here, even if they consist of digits.
    if show and isinstance(value, (int, float)) and not isinstance(value, bool):
        shown = f" {round(value, 2)}"
    return f"value{shown} ({', '.join(words)})"


def entities(
    description: Description, elements: list[Element], payloads: dict[str, str]
) -> list[tuple[Description, str]]:
    """Return what an openWB has of an entity, each with its complete topic."""
    if description is LIMITED_SINCE:
        return [
            (description, topic.replace("/config", "/timestamp"))
            for topic, payload in payloads.items()
            if topic.startswith("io/action/") and limiting_device(payload) is not None
        ]
    (topic, *_) = description.topics
    if description.kind is None:
        return [(description, topic)]
    found: list[tuple[Description, str]] = []
    for element in elements:
        if element.key.kind is description.kind:
            complete = f"{element.base_topic}/{topic}"
            if description.pins is None:
                found.append((description, complete))
            else:
                config = payloads.get(element.config_topic, "")
                found.extend(
                    (description.for_pin(pin), complete)
                    for pin in parse_pins(config, description.pins) or ()
                )
    return found


def report(payloads: dict[str, str], *, show_values: bool = False) -> str:
    """Return the only things this script says about an openWB."""
    elements: list[Element] = [
        element
        for topic, payload in sorted(payloads.items())
        if payload and (element := parse_element(topic, payload))
    ]
    lines: list[str] = []
    for description in DESCRIPTIONS:
        kind = description.kind
        # Without an element of this kind, its topics are missing too.
        results = {
            describe(single, payloads.get(topic), show=show_values): None
            for single, topic in entities(description, elements, payloads)
        } or {describe(description, None, show=False): None}
        name = f"{kind or 'openwb'}  {description.key}"
        lines.extend(f"{name}: {result}" for result in results)
    return "\n".join(lines)


async def check(
    file: Path,
    seconds: float,
    *,
    show_values: bool = False,
    connect: Callable[[ConnectionSettings], OpenWBConnection] = ReadOnlyConnection,
) -> str:
    """Do everything and return what to print."""
    settings = await find_settings(load_login(file))
    return report(await collect(connect(settings), seconds), show_values=show_values)


def main() -> int:
    """Run the check and return the exit code."""
    parser = argparse.ArgumentParser(
        description="Check what the entities would show for a real openWB. Only reads."
    )
    parser.add_argument("--seconds", type=float, default=SECONDS, help="time to wait")
    parser.add_argument(
        "--show-values",
        action="store_true",
        help="also print numbers; do not pass this output on",
    )
    options = parser.parse_args()
    # Log messages and error texts could contain the address.
    logging.disable(logging.CRITICAL)
    try:
        print(
            asyncio.run(
                check(ENV_FILE, options.seconds, show_values=options.show_values)
            )
        )
    except Exception as err:  # noqa: BLE001 - its text must not be shown
        print(f"The check failed: {type(err).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

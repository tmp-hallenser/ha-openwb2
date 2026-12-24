"""Test the check of all entities with fakes. It never reaches a real openWB."""

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import re
from unittest.mock import patch

import pytest

from custom_components.openwb2.elements import ELEMENT_TOPICS
from custom_components.openwb2.sensor import OpenWBSensorDescription
from dev.openwb import IP_ADDRESS, MAC_ADDRESS, SERIAL_NUMBER, SimulatedOpenWB
from scripts import live_check, live_entities
from scripts.live_entities import DESCRIPTIONS, Description, describe

from .fake import HOST, PASSWORD, USERNAME, FakeBroker, FakeConnection

RESULT = (
    r"(openwb|[a-z]+)  [a-z0-9_]+: "
    r"(value%s \(type (NOT )?plausible, range (NOT )?plausible\)"
    r"|unknown \((missing topic|null|not parseable)\))"
)


@pytest.fixture
def login(tmp_path: Path) -> Path:
    """Write a file with a made-up login."""
    file = tmp_path / "example"
    file.write_text(
        f"OPENWB_HOST={HOST}\nOPENWB_PORT=8883\n"
        f"OPENWB_USERNAME={USERNAME}\nOPENWB_PASSWORD={PASSWORD}\n"
    )
    return file


def find(kind: str | None, key: str) -> Description:
    """Return a description."""
    return next(d for d in DESCRIPTIONS if d.kind == kind and d.key == key)


async def run(broker: FakeBroker, login: Path, *, show_values: bool = False) -> str:
    """Run the check against the fake broker."""
    broker.accounts = {USERNAME: PASSWORD}
    with patch.object(live_check, "async_fetch_certificate", broker.fetch_certificate):
        return await live_entities.check(
            login,
            0.05,
            show_values=show_values,
            connect=lambda settings: FakeConnection(broker, settings),
        )


@pytest.mark.parametrize("show_values", [False, True])
async def test_report(
    broker: FakeBroker, openwb: SimulatedOpenWB, login: Path, *, show_values: bool
) -> None:
    """Each entity gets a result, without anything that identifies the openWB."""
    broker.publish("openWB/chargepoint/2/set/rfid", '"7612345"')
    broker.publish("openWB/chargepoint/2/get/state_str", '"Example at Main Street"')
    broker.publish("openWB/chargepoint/2/get/power", '"text"')
    broker.publish("openWB/bat/5/get/soc", "")
    broker.publish("openWB/bat/5/get/power", "null")
    broker.publish("openWB/counter/1/get/frequency", "12.25")
    broker.publish("openWB/counter/3/get/frequency", "50")
    text = await run(broker, login, show_values=show_values)
    lines = text.splitlines()

    def results(name: str) -> list[str]:
        return [line.split(": ")[1] for line in lines if line.startswith(f"{name}: ")]

    def value(number: str) -> str:
        shown = f" {number}" if show_values else ""
        return f"value{shown} (type plausible, range plausible)"

    assert results("chargepoint  charging_power") == ["unknown (not parseable)"]
    assert results("battery  soc") == ["unknown (missing topic)"]
    assert results("battery  power") == ["unknown (null)"]
    assert results("inverter  power") == [value("3200")]
    assert results("openwb  home_consumption") == [value("420")]
    # Texts, times, modes and yes or no are never shown.
    for name in ("rfid", "status", "active_mode", "plugged_in"):
        assert results(f"chargepoint  {name}") == [
            "value (type plausible, range plausible)"
        ]
    # Elements that differ get a line each, those that do not share one.
    wrong = value("12.25").replace("range plausible", "range NOT PLAUSIBLE")
    assert sorted(results("counter  frequency")) == sorted([wrong, value("50")])
    assert results("counter  problem") == ["value (type plausible, range plausible)"]

    names = [line.split(": ")[0] for line in lines]
    assert set(names) == {f"{d.kind or 'openwb'}  {d.key}" for d in DESCRIPTIONS}
    pattern = RESULT % (r"( -?\d+(\.\d+)?)?" if show_values else "")
    pattern = pattern.replace("(NOT )?plausible", "(plausible|NOT PLAUSIBLE)")
    for line in lines:
        assert re.fullmatch(pattern, line), line
    for secret in (HOST, USERNAME, PASSWORD, SERIAL_NUMBER, MAC_ADDRESS, IP_ADDRESS):
        assert secret not in text
    for secret in ("7612345", "Example", "Main", "pv_charging"):
        assert secret not in text
    assert broker.published == []
    assert broker.connections == []


async def test_nothing_arrives(broker: FakeBroker, login: Path) -> None:
    """Without data every entity is reported as missing its topic."""
    lines = (await run(broker, login)).splitlines()
    assert len(lines) == len(DESCRIPTIONS)
    assert all(line.endswith(": unknown (missing topic)") for line in lines)


async def test_subscriptions(broker: FakeBroker, login: Path) -> None:
    """Only topics of the specification are read, and nothing is written."""
    with patch.object(FakeConnection, "subscribe") as subscribe:
        await run(broker, login)
    topics = {call.args[0] for call in subscribe.call_args_list}
    assert set(ELEMENT_TOPICS) < topics <= set(live_check.TOPICS)


async def test_uses_connection_that_cannot_write(login: Path) -> None:
    """The default is the connection that refuses to publish."""
    with (
        patch.object(live_entities, "find_settings"),
        patch.object(live_entities, "collect", return_value={}) as collect,
        patch.object(live_check.ReadOnlyConnection, "__init__", return_value=None),
    ):
        await live_entities.check(login, 0)
    assert type(collect.call_args.args[0]) is live_check.ReadOnlyConnection


@pytest.mark.parametrize(
    ("kind", "key", "content", "plausible"),
    [
        ("inverter", "power", -8000, True),
        ("inverter", "power", 20, True),
        # Would be wrong if openWB changed the sign
        ("inverter", "power", 8000, False),
        (None, "pv_power_total", 8000, False),
        ("counter", "power", 8000, True),
        ("counter", "power", 8_000_000, False),
        ("counter", "imported_total", -1, False),
        ("chargepoint", "range_charged", {"range_charged": -5}, True),
        ("chargepoint", "phases_in_use", 0, True),
        ("chargepoint", "charging_costs", {"costs": -0.5}, True),
        ("chargepoint", "charging_costs", {"costs": 50_000}, False),
        ("chargepoint", "charging_time", {"time_charged": 3600}, True),
        ("chargepoint", "charging_time", {"time_charged": -5}, False),
        (None, "electricity_price", {"0": 0.0003, "99999999999": 0.0002}, True),
        # As if the prices were in €/kWh
        (None, "electricity_price", {"0": 0.3, "99999999999": 0.2}, False),
        (None, "pv_forecast_today", 25.5, True),
        # As if it were in Wh
        (None, "pv_forecast_today", 25_500, False),
        ("vehicle", "odometer", 45_210, True),
        ("vehicle", "range", -5, False),
        ("vehicle", "soc", 101, False),
        ("vehicle", "soc_updated", 1000, False),
        # With fixed names: parallel test processes start at different times.
        pytest.param(
            "vehicle", "soc_updated", datetime.now(UTC).timestamp(), True, id="now"
        ),
        pytest.param(
            "vehicle",
            "soc_updated",
            (datetime.now(UTC) + timedelta(days=9)).timestamp(),
            False,
            id="future",
        ),
    ],
)
def test_plausible(
    kind: str | None, key: str, content: object, *, plausible: bool
) -> None:
    """Values that cannot be right are marked."""
    text = describe(find(kind, key), json.dumps(content), show=False)
    assert ("NOT PLAUSIBLE" not in text) is plausible
    assert "type plausible" in text


def test_single_pins_have_a_range() -> None:
    """Each input of an I/O device has a key of its own."""
    description = find("io", "analog_input")
    assert isinstance(description, OpenWBSensorDescription)
    assert live_entities.is_range_plausible(description.for_pin("AI1"), 0)


def test_every_number_has_a_range(subtests: pytest.Subtests) -> None:
    """No entity is reported as implausible only because its range is missing."""
    for description in DESCRIPTIONS:
        with subtests.test(f"{description.kind} {description.key}"):
            # Texts, times and modes are no numbers.
            assert not live_entities.is_type_plausible(description, 0) or any(
                live_entities.is_range_plausible(description, value)
                for value in (0, 50)
            )


@pytest.mark.parametrize("arguments", [[], ["--show-values", "--seconds", "1"]])
def test_errors_say_nothing(
    capsys: pytest.CaptureFixture[str], arguments: list[str]
) -> None:
    """The text of an error could contain the address."""
    with (
        patch("sys.argv", ["live_entities.py", *arguments]),
        patch.object(live_entities, "check", side_effect=OSError(f"{HOST} refused")),
        patch("logging.disable"),
    ):
        assert live_entities.main() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "The check failed: OSError\n"

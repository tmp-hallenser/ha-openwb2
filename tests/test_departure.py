"""Test the departure of the target charging plan."""

from datetime import UTC, date, datetime, time
import json
from typing import Any
from zoneinfo import ZoneInfo

from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.openwb2.datetime import Schedule, schedule
from custom_components.openwb2.values import UnusableValueError
from dev.openwb import SimulatedOpenWB

from .common import act, state_of
from .fake import FakeBroker

BERLIN = ZoneInfo("Europe/Berlin")
NAME = "chargepoint_2_plan_departure"
DAILY = frozenset(range(7))


def plan(selected: str, at: object = "07:00", **frequency: object) -> dict[str, Any]:
    """Return the fields of a plan that matter here."""
    return {
        "time": at,
        "frequency": {
            "selected": selected,
            "once": "2030-01-02",
            "weekly": [False] * 7,
            **frequency,
        },
    }


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (plan("once"), Schedule(time(7), once=date(2030, 1, 2))),
        (plan("daily", "23:59"), Schedule(time(23, 59), weekdays=DAILY)),
        (
            plan("weekly", weekly=[True, False, False, False, False, False, True]),
            Schedule(time(7), weekdays=frozenset({0, 6})),
        ),
        (plan("weekly"), Schedule(time(7))),
        # What is not used does not have to be right.
        (plan("daily", once=None, weekly=None), Schedule(time(7), weekdays=DAILY)),
    ],
)
def test_schedule(content: object, expected: Schedule) -> None:
    """All three frequencies are understood."""
    assert schedule(content) == expected


@pytest.mark.parametrize(
    "content",
    [
        None,
        [],
        {},
        {"frequency": {"selected": "daily"}},
        plan("yearly"),
        plan("daily", None),
        plan("daily", "24:00"),
        plan("daily", "07:00:00"),
        plan("daily", 7),
        plan("once", once="2030-02-30"),
        plan("once", once=None),
        plan("weekly", weekly=[True]),
        plan("weekly", weekly="Mo"),
    ],
)
def test_unusable_schedule(content: object) -> None:
    """Anything else is refused."""
    with pytest.raises(UnusableValueError):
        schedule(content)


def local(text: str) -> datetime:
    """Return a time in Berlin."""
    return datetime.fromisoformat(text).replace(tzinfo=BERLIN)


@pytest.mark.parametrize(
    ("plan", "now", "expected"),
    [
        # Later today, exactly now, and earlier today
        (Schedule(time(7), weekdays=DAILY), "2030-01-02T06:59", "2030-01-02T06:00Z"),
        (Schedule(time(7), weekdays=DAILY), "2030-01-02T07:00", "2030-01-03T06:00Z"),
        (Schedule(time(7), weekdays=DAILY), "2030-01-02T12:00", "2030-01-03T06:00Z"),
        # Just after midnight, when it is still yesterday in UTC
        (Schedule(time(7), weekdays=DAILY), "2030-07-02T00:30", "2030-07-02T05:00Z"),
        # 2030-01-02 is a Wednesday.
        (
            Schedule(time(7), weekdays=frozenset({4})),
            "2030-01-02T12:00",
            "2030-01-04T06:00Z",
        ),
        (
            Schedule(time(7), weekdays=frozenset({2})),
            "2030-01-02T12:00",
            "2030-01-09T06:00Z",
        ),
        (Schedule(time(7)), "2030-01-02T12:00", None),
        # Once: also in the past
        (
            Schedule(time(7), once=date(2029, 12, 1)),
            "2030-01-02T12:00",
            "2029-12-01T06:00Z",
        ),
        # Summer time starts on 2030-03-31: 07:00 is an hour earlier in UTC, and
        # 02:30 does not exist and becomes 03:30.
        (Schedule(time(7), weekdays=DAILY), "2030-03-30T12:00", "2030-03-31T05:00Z"),
        (
            Schedule(time(2, 30), weekdays=DAILY),
            "2030-03-30T12:00",
            "2030-03-31T01:30Z",
        ),
        # It ends on 2030-10-27: 02:30 exists twice, the first one counts.
        (Schedule(time(7), weekdays=DAILY), "2030-10-26T12:00", "2030-10-27T06:00Z"),
        (
            Schedule(time(2, 30), weekdays=DAILY),
            "2030-10-26T12:00",
            "2030-10-27T00:30Z",
        ),
    ],
)
def test_next(plan: Schedule, now: str, expected: str | None) -> None:
    """The next departure is right, also when the clocks change."""
    result = plan.next(local(now), BERLIN)
    assert result == (datetime.fromisoformat(expected) if expected else None)


@pytest.fixture
async def berlin(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Start on a Wednesday at noon in Berlin, in winter."""
    await hass.config.async_set_time_zone("Europe/Berlin")
    freezer.move_to("2030-01-02T11:00:00Z")


def set_plan(broker: FakeBroker, openwb: SimulatedOpenWB, **values: object) -> None:
    """Change the plan in openWB."""
    template = json.loads(
        json.dumps(openwb.values["chargepoint/2/set/charge_template"])
    )
    template["chargemode"]["scheduled_charging"]["plans"][0].update(values)
    openwb._set("chargepoint/2/set/charge_template", template)


async def test_moves_on(
    hass: HomeAssistant,
    *,
    berlin: None,
    freezer: FrozenDateTimeFactory,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """A repeated departure moves on when it has passed, a single one stays."""
    set_plan(broker, openwb, **plan("daily"))
    assert state_of(hass, NAME) == "2030-01-03T06:00:00+00:00"
    freezer.move_to("2030-01-03T06:00:00.5Z")
    async_fire_time_changed(hass)
    # Otherwise openWB counts as stopped after such a long time.
    openwb.tick()
    await hass.async_block_till_done()
    assert state_of(hass, NAME) == "2030-01-04T06:00:00+00:00"

    set_plan(broker, openwb, **plan("once", once="2030-01-03", at="12:00"))
    assert state_of(hass, NAME) == "2030-01-03T11:00:00+00:00"
    freezer.move_to("2030-01-05T06:00:01Z")
    async_fire_time_changed(hass)
    # Otherwise openWB counts as stopped after such a long time.
    openwb.tick()
    await hass.async_block_till_done()
    assert state_of(hass, NAME) == "2030-01-03T11:00:00+00:00"

    set_plan(broker, openwb, **plan("weekly"))
    assert state_of(hass, NAME) == STATE_UNKNOWN
    set_plan(broker, openwb, **plan("daily", at="soon"))
    assert state_of(hass, NAME) == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("value", "day", "at"),
    [
        ("2030-01-04T06:30:00+01:00", "2030-01-04", "06:30"),
        # Another time zone, and a time without one
        ("2030-01-03T23:30:00+00:00", "2030-01-04", "00:30"),
        ("2030-07-01T07:05:59", "2030-07-01", "07:05"),
        ("2030-07-01T05:05:00+00:00", "2030-07-01", "07:05"),
        # In one minute
        ("2030-01-02T12:01:00", "2030-01-02", "12:01"),
    ],
)
async def test_set(
    hass: HomeAssistant,
    berlin: None,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    *,
    value: str,
    day: str,
    at: str,
) -> None:
    """Date and time are sent together, in openWB's local time."""
    weekly = [True, *[False] * 6]
    set_plan(broker, openwb, **plan("weekly", weekly=weekly))
    before = openwb.values["chargepoint/2/set/charge_template"]
    state = await act(hass, NAME, "set_value", datetime=value)
    ((_, payload),) = broker.published
    expected = json.loads(json.dumps(before))
    expected["chargemode"]["scheduled_charging"]["plans"][0].update(
        plan("once", at, once=day, weekly=weekly)
    )
    assert json.loads(payload) == expected
    assert state is not None
    shown = datetime.fromisoformat(state.state).astimezone(BERLIN)
    assert (shown.strftime("%Y-%m-%d"), shown.strftime("%H:%M")) == (day, at)


@pytest.mark.parametrize(
    "value", ["2030-01-02T11:59:00", "2030-01-02T12:00:59", "2029-06-01T12:00:00"]
)
async def test_past(
    hass: HomeAssistant,
    berlin: None,
    broker: FakeBroker,
    loaded_entry: MockConfigEntry,
    value: str,
) -> None:
    """The car would never be ready for it, so it is refused."""
    with pytest.raises(ServiceValidationError) as error:
        await act(hass, NAME, "set_value", datetime=value)
    assert error.value.translation_key == "departure_past"
    assert broker.published == []


async def test_skipped_hour(
    hass: HomeAssistant,
    berlin: None,
    freezer: FrozenDateTimeFactory,
    broker: FakeBroker,
    loaded_entry: MockConfigEntry,
) -> None:
    """A time that does not exist is sent as the one that is meant."""
    state = await act(hass, NAME, "set_value", datetime="2030-03-31T02:30:00")
    assert state is not None
    assert datetime.fromisoformat(state.state) == datetime(
        2030, 3, 31, 1, 30, tzinfo=UTC
    )
    template = json.loads(broker.published[0][1])
    sent = template["chargemode"]["scheduled_charging"]["plans"][0]
    assert sent["time"] == "03:30"

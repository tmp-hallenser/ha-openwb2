"""The departure of the target charging plan (SPEC.md, section 7.4)."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
import re
from typing import override

from homeassistant.components.datetime import DateTimeEntity, DateTimeEntityDescription
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.util import dt as dt_util

from .charge_template import PLAN
from .const import DOMAIN
from .control import TEMPLATE_TOPIC, OpenWBControl, OpenWBControlDescription
from .elements import ElementKind, parse_payload
from .entity import async_add_described_entities
from .hub import OpenWBConfigEntry
from .values import Reader, UnusableValueError

# Values are pushed, and quick changes are combined into one charge template.
PARALLEL_UPDATES = 0


@dataclass(frozen=True)
class Schedule:
    """When a plan is due, in the local time of openWB."""

    at: time
    # Only once, on this day
    once: date | None = None
    # Otherwise on these days of the week, Monday is 0
    weekdays: frozenset[int] = frozenset()

    def next(self, now: datetime, zone: tzinfo) -> datetime | None:
        """Return the next time, or the only one even if it has passed."""
        if self.once is not None:
            return _moment(self.once, self.at, zone)
        today = now.astimezone(zone).date()
        # In a week, today's weekday comes again.
        for day in (today + timedelta(days=days) for days in range(8)):
            if day.weekday() in self.weekdays:
                moment = _moment(day, self.at, zone)
                if moment > now:
                    return moment
        return None


def _moment(day: date, at: time, zone: tzinfo) -> datetime:
    """Return a local time as UTC.

    A time that is skipped when daylight saving starts becomes one hour later. Of
    a time that exists twice when it ends, the first one is meant.
    """
    return datetime.combine(day, at, zone).astimezone(UTC)


def schedule(content: object) -> Schedule:
    """Read the time and frequency of a plan."""
    if isinstance(content, dict) and isinstance(content.get("frequency"), dict):
        frequency = content["frequency"]
        at = _time(content.get("time"))
        match frequency.get("selected"), frequency.get("weekly"):
            case "once", _:
                return Schedule(at, once=_date(frequency.get("once")))
            case "daily", _:
                return Schedule(at, weekdays=frozenset(range(7)))
            case "weekly", list(days) if len(days) == 7:
                return Schedule(
                    at,
                    weekdays=frozenset(
                        number for number, active in enumerate(days) if active is True
                    ),
                )
    raise UnusableValueError("Not a plan")


def _time(content: object) -> time:
    match = re.fullmatch(
        r"(\d{1,2}):(\d{1,2})", content if isinstance(content, str) else ""
    )
    if match is None:
        raise UnusableValueError("Not a time")
    try:
        return time(int(match[1]), int(match[2]))
    except ValueError as err:
        raise UnusableValueError("Not a time") from err


def _date(content: object) -> date:
    try:
        return date.fromisoformat(content if isinstance(content, str) else "")
    except ValueError as err:
        raise UnusableValueError("Not a date") from err


@dataclass(frozen=True, kw_only=True)
class OpenWBDateTimeDescription(OpenWBControlDescription, DateTimeEntityDescription):
    """Describes a date with a time."""

    value: Reader[Schedule]


DATETIMES = (
    OpenWBDateTimeDescription(
        key="plan_departure",
        kind=ElementKind.CHARGEPOINT,
        topics=(TEMPLATE_TOPIC,),
        path=PLAN,
        value=schedule,
    ),
)


class OpenWBDeparture(OpenWBControl, DateTimeEntity):
    """The next departure. It moves on by itself once it has passed."""

    entity_description: OpenWBDateTimeDescription
    _schedule: Schedule | None = None
    _cancel_timer: CALLBACK_TYPE | None = None

    @override
    def _process(self, topic: str, payload: str) -> None:
        try:
            self._schedule = self.entity_description.value(parse_payload(payload))
        except UnusableValueError:
            self._schedule = None
        self._calculate()

    @callback
    def _calculate(self) -> None:
        """Find the next departure and wait until it has passed."""
        self._stop_timer()
        now = dt_util.utcnow()
        self._attr_native_value = moment = (
            self._schedule.next(now, dt_util.get_default_time_zone())
            if self._schedule
            else None
        )
        if moment is not None and moment > now:
            self._cancel_timer = async_track_point_in_utc_time(
                self.hass, self._passed, moment
            )

    @callback
    def _passed(self, _now: datetime) -> None:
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

    @override
    async def async_set_value(self, value: datetime) -> None:
        """Set a single departure. The days of a weekly plan stay as they are."""
        # openWB knows only minutes. By way of UTC, a time that is skipped when
        # daylight saving starts becomes a real one.
        moment = dt_util.as_utc(value).replace(second=0, microsecond=0)
        if moment <= dt_util.utcnow():
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="departure_past"
            )
        await self._async_change_template(departure(dt_util.as_local(moment)))


def departure(local: datetime) -> Mapping[tuple[str | int, ...], str]:
    """Return the settings for a single departure, to be sent together."""
    return {
        (*PLAN, "frequency", "selected"): "once",
        (*PLAN, "frequency", "once"): local.strftime("%Y-%m-%d"),
        (*PLAN, "time"): local.strftime("%H:%M"),
    }


async def async_setup_entry(
    _hass: HomeAssistant,
    entry: OpenWBConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the departures."""
    async_add_described_entities(entry, async_add_entities, DATETIMES, OpenWBDeparture)

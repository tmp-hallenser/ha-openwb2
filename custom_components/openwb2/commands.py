"""Everything this integration may write to openWB, and nothing else.

Every connection passes each message through check_command() before it is sent,
so no mistake elsewhere can reach another topic or send an impossible value.
openWB itself hardly checks anything: it accepts any vehicle ID, any battery mode
and any content of a charge template.

The narrower ranges, for example the current limit of a wallbox, are checked by
the entities, because they need more than the topic and the payload.
"""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
import json
import re

BATTERY_MODES = ("ev_mode", "bat_mode", "min_soc_bat_mode")

# openWB accepts 0 as a limit of 0 W, which would stop all charging.
LOWEST_GRID_POWER = 1000
HIGHEST_GRID_POWER = 1_000_000

# openWB has no upper limit for the power that is reserved for the battery.
HIGHEST_RESERVED_POWER = 100_000


class ForbiddenCommandError(ValueError):
    """Something tried to send what this integration must never send."""


class Role(StrEnum):
    """The roles that allow our commands, as openWB's interface shows them.

    That interface is German only. "…" stands for the name of the element. The role may
    still have an older one, and the ID is what counts.
    """

    CHARGEPOINT = "Daten: Ladepunkt '…' (<ID>) lesen und bedienen"
    VEHICLE = "Daten: Fahrzeug '…' (<ID>) lesen und bedienen"
    VEHICLES = "Einstellungen: Konfiguration - Fahrzeuge"
    LOAD_MANAGEMENT = "Einstellungen: Konfiguration - Lastmanagement"
    BATTERY = "Einstellungen: Ladeeinstellungen - Speichersteuerung"
    SUPPORT = "Einstellungen: System - Support"
    SYSTEM = "Einstellungen: System - System"
    FULL = "Voller Zugang lesen und schreiben"


@dataclass(frozen=True)
class Command:
    """A topic that may be written and the values that make sense for it."""

    # Our own name, for diagnostics
    name: str
    # Relative to the prefix, "<id>" stands for a number
    topic: str
    # What openWB asks for if user management is active
    role: Role
    accepts: Callable[[object], bool]

    def id_in(self, topic: str) -> str | None:
        """Return the ID in a topic, "" if there is none in this command.

        It is None if the topic is not the one described here.
        """
        pattern = re.escape(self.topic).replace("<id>", "([0-9]+)")
        found = re.fullmatch(pattern, topic, re.ASCII)
        return "".join(found.groups()) if found else None

    def matches(self, topic: str) -> bool:
        """Return whether a topic is the one described here."""
        return self.id_in(topic) is not None

    def role_for(self, topic: str) -> str:
        """Return the name of the role that a topic needs."""
        return self.role.replace("<ID>", self.id_in(topic) or "")


def _whole(lowest: int, highest: int | None = None) -> Callable[[object], bool]:
    """Accept whole numbers. openWB refuses 5.0 where it expects a whole number."""

    def accepts(content: object) -> bool:
        return (
            isinstance(content, int)
            and not isinstance(content, bool)
            and content >= lowest
            and (highest is None or content <= highest)
        )

    return accepts


def _boolean(content: object) -> bool:
    return isinstance(content, bool)


def _charge_template(content: object) -> bool:
    """Accept a complete template. openWB uses its ID to store the change."""
    return (
        isinstance(content, dict)
        and isinstance(content.get("id"), int)
        and not isinstance(content["id"], bool)
        and isinstance(content.get("chargemode"), dict)
    )


@dataclass(frozen=True)
class SystemCommand:
    """An order to openWB itself, as its own web interface sends it.

    openWB executes any order that it finds below this topic, also to restart, to
    switch off or to install something else. So only complete messages are allowed.
    With user management, the last level of the topic decides who may send it.
    """

    name: str
    role: Role

    @property
    def topic(self) -> str:
        """Return the topic. The level after "command" is the name of the sender."""
        return f"set/command/openwb2/todo/{self.name}"

    @property
    def payload(self) -> str:
        """Return the only possible payload."""
        return json.dumps({"command": self.name, "data": {}})

    def as_command(self, name: str) -> Command:
        """Return how it is checked."""
        return Command(
            name,
            self.topic,
            self.role,
            lambda content: content == json.loads(self.payload),
        )


# Look for new versions. The role for installing them allows it too.
FETCH_VERSIONS = SystemCommand("systemFetchVersions", Role.SUPPORT)
# Install the newest version of the current branch, and restart
UPDATE = SystemCommand("systemUpdate", Role.SYSTEM)

COMMANDS = (
    Command(
        "charging_lock",
        "set/chargepoint/<id>/set/manual_lock",
        Role.CHARGEPOINT,
        _boolean,
    ),
    Command("vehicle", "set/chargepoint/<id>/config/ev", Role.CHARGEPOINT, _whole(0)),
    Command(
        "charge_settings",
        "set/chargepoint/<id>/set/charge_template",
        Role.CHARGEPOINT,
        _charge_template,
    ),
    Command(
        "battery_mode",
        "set/general/chargemode_config/bat/mode",
        Role.BATTERY,
        lambda content: isinstance(content, str) and content in BATTERY_MODES,
    ),
    Command(
        "battery_min_soc",
        "set/general/chargemode_config/bat/min_soc",
        Role.BATTERY,
        _whole(0, 100),
    ),
    Command(
        "battery_max_soc",
        "set/general/chargemode_config/bat/max_soc",
        Role.BATTERY,
        _whole(0, 100),
    ),
    Command(
        "battery_power_reserve",
        "set/general/chargemode_config/bat/power_reserve",
        Role.BATTERY,
        _whole(0, HIGHEST_RESERVED_POWER),
    ),
    Command(
        "battery_power_reserve_active",
        "set/general/chargemode_config/bat/power_reserve_active",
        Role.BATTERY,
        _boolean,
    ),
    Command(
        "max_total_power",
        "set/counter/<id>/config/max_total_power",
        Role.LOAD_MANAGEMENT,
        _whole(LOWEST_GRID_POWER, HIGHEST_GRID_POWER),
    ),
    Command(
        "charge_template",
        "set/vehicle/<id>/charge_template",
        Role.VEHICLES,
        _whole(0),
    ),
    Command(
        "update_soc",
        "set/vehicle/<id>/get/force_soc_update",
        Role.FULL,
        lambda content: content is True,
    ),
    Command(
        "manual_soc",
        "set/vehicle/<id>/soc_module/calculated_soc_state/manual_soc",
        Role.VEHICLE,
        _whole(1, 100),
    ),
    FETCH_VERSIONS.as_command("search_updates"),
    UPDATE.as_command("install_update"),
)


def find_command(topic: str) -> Command | None:
    """Return the command that a topic belongs to."""
    return next((command for command in COMMANDS if command.matches(topic)), None)


def check_command(topic: str, payload: str) -> None:
    """Raise a ForbiddenCommandError unless this may be sent."""
    if (command := find_command(topic)) is None:
        raise ForbiddenCommandError(f"{topic} must not be written")
    try:
        content = json.loads(payload)
    except (ValueError, RecursionError) as err:
        raise ForbiddenCommandError(f"No JSON for {topic}") from err
    if not command.accepts(content):
        raise ForbiddenCommandError(f"Impossible value for {topic}")

"""Diagnostics that a user can post in public.

Topics, names and texts can contain anything, so nothing is searched for private
content. Instead, only what is known to be safe gets in: our own words, numbers
where a number is expected, true and false, and the texts and field names listed
here. Everything else is only described, e.g. as "text".

There are no diagnostics for single devices: Home Assistant would put the name of
the device into the name of the file.
"""

from collections.abc import Mapping
import json
import re

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import async_get_platforms

from .commands import BATTERY_MODES
from .connection import ConnectionSettings
from .const import CONF_CHARGEPOINTS_32A, DEFAULT_PREFIX, DOMAIN
from .elements import ElementKind
from .entity import OpenWBEntity
from .hub import OpenWBConfigEntry, OpenWBHub
from .select import LIMITS
from .selection import ElementState, Selection
from .sensor import ACTIVE_MODES
from .updates import iso_time
from .values import UnusableValueError, number

# Fields of JSON objects that entities read
_SAFE_FIELDS = (
    "charged_energy_by_source",
    "chargemode",
    "costs",
    "imported_since_plugged",
    "manual_soc",
    "range_charged",
    "soc",
    "soc_at_start",
    "time_charged",
    "timestamp",
)
_SAFE_TEXTS = frozenset((*ACTIVE_MODES, *BATTERY_MODES, *LIMITS))


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: OpenWBConfigEntry
) -> Mapping[str, object]:
    """Return what helps to find an error, without private content."""
    settings = ConnectionSettings.from_entry_data(entry.data)
    result: dict[str, object] = {
        "entry": {
            "state": entry.state.value,
            # One of the keys in our translations
            "error": entry.error_reason_translation_key,
        },
        "settings": {
            "port": settings.port,
            "encryption": settings.encryption.value,
            "default_prefix": settings.prefix == DEFAULT_PREFIX,
            "login": settings.username is not None,
        },
    }
    # It is missing if the entry was never set up.
    hub = getattr(entry, "runtime_data", None)
    if isinstance(hub, OpenWBHub):
        result["openwb"] = {
            "connected": hub.connection.connected,
            "mqtt_version": hub.connection.mqtt_version,
            "available": hub.available,
            "version": _version(hub.version),
            "user_management": hub.user_management,
            "allowed_areas": sorted(hub.areas),
            "grid_meter": str(hub.grid_meter),
            "temporary_charge_templates": hub.templates.temporary,
            "chargepoints_32a": list(entry.options.get(CONF_CHARGEPOINTS_32A, [])),
            "elements": [str(key) for key in sorted(hub.elements)],
            "devices": _decisions(entry, hub),
        }
        # Our own names and reasons, never the topic or the value
        result["failed_commands"] = [
            {
                "command": failed.command,
                "reason": failed.reason.value,
                "time": iso_time(failed.time),
            }
            for failed in hub.failed_commands
        ]
        result["updates"] = hub.updates.diagnostics()
        result["entities"] = _entities(hass, entry)
        result["disabled_entities"] = _disabled_entities(hass, entry, hub)
    return result


def _decisions(entry: OpenWBConfigEntry, hub: OpenWBHub) -> dict[str, dict[str, int]]:
    """Return how many elements of each kind are added, declined and new."""
    selection = Selection.from_entry(entry)
    result = {
        kind.value: {state.value: 0 for state in ElementState} for kind in ElementKind
    }
    for key in {*hub.elements, *selection.added, *selection.declined}:
        result[key.kind.value][selection.state(key).value] += 1
    return result


def _version(version: str) -> str:
    """Return the version if it looks like one."""
    return version if re.fullmatch(r"\d{1,4}(\.\d{1,4}){1,3}", version) else "text"


def _entities(hass: HomeAssistant, entry: OpenWBConfigEntry) -> dict[str, object]:
    """Return state and received content of all enabled entities."""
    return {
        f"{platform.domain}.{_name(entity)}": {
            "state": _state(hass, entity),
            "received": {
                topic: _content(entity, topic)
                for topic in entity.entity_description.topics
            },
        }
        for platform in async_get_platforms(hass, DOMAIN)
        if platform.config_entry is entry
        for entity in platform.entities.values()
        if isinstance(entity, OpenWBEntity)
    }


def _name(entity: OpenWBEntity) -> str:
    """Return a name made of our own words, unlike the entity ID."""
    element = "openwb" if entity.element is None else str(entity.element.key)
    return f"{element}.{entity.entity_description.key}"


def _disabled_entities(
    hass: HomeAssistant, entry: OpenWBConfigEntry, hub: OpenWBHub
) -> list[str]:
    """Return the disabled entities by the part of the unique ID that we chose."""
    prefix = f"{hub.unique_id}_"
    return sorted(
        f"{entity.domain}.{entity.unique_id.removeprefix(prefix)}"
        for entity in er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        )
        if entity.disabled and entity.unique_id.startswith(prefix)
    )


def _state(hass: HomeAssistant, entity: OpenWBEntity) -> str:
    """Return the state, as far as it is safe."""
    state = hass.states.get(entity.entity_id)
    if state is None:
        return "none"
    if state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return state.state
    if entity.entity_description.free_text:
        return "text"
    if state.domain in (Platform.BUTTON, Platform.DATETIME):
        # Nobody needs to know when someone leaves the house.
        return "time"
    return state.state


def _content(entity: OpenWBEntity, topic: str) -> object:
    """Return what was received, as far as it is safe."""
    payload = entity.received.get(topic)
    if payload is None:
        return "nothing received"
    if not payload:
        return "cleared"
    try:
        content = json.loads(payload)
    except ValueError, RecursionError:
        return "not JSON"
    description = entity.entity_description
    if description.pin is not None and isinstance(content, dict):
        content = content.get(description.pin)
    # Further topics contain explanations or are only used internally.
    if (
        description.free_text or topic != description.topics[0]
    ) and content is not None:
        return _type(content)
    return _describe(content)


def _describe(content: object) -> object:
    """Return safe content as it is and describe everything else."""
    match content:
        case None | bool():
            return content
        case int() | float():
            try:
                return number(content)
            except UnusableValueError:
                return "unusable number"
        case str() if content in _SAFE_TEXTS:
            return content
        case list():
            # The longest list has a value for each phase.
            return [
                _type(entry) if isinstance(entry, (dict, list)) else _describe(entry)
                for entry in content[:3]
            ] + [f"{len(content) - 3} more"] * (len(content) > 3)
        case dict():
            safe = {
                name: _type(content[name])
                if isinstance(content[name], (dict, list))
                else _describe(content[name])
                for name in _SAFE_FIELDS
                if name in content
            }
            return {**safe, "other_fields": len(content) - len(safe)}
    return _type(content)


def _type(content: object) -> str:
    """Return a word for the type of some content."""
    match content:
        case bool():
            return "true or false"
        case str():
            return "text" if content else "empty text"
        case list():
            return "list"
        case dict():
            return "object"
    return "number"

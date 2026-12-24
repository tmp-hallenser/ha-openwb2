"""Switches (SPEC.md, sections 7.1, 7.3, 7.4 and 7.11)."""

from dataclasses import dataclass
from typing import Any, override

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .charge_template import PLAN
from .control import TEMPLATE_TOPIC, OpenWBControl, OpenWBControlDescription
from .elements import ElementKind
from .entity import (
    OpenWBEntity,
    OpenWBEntityDescription,
    async_add_described_entities,
)
from .hub import OpenWBConfigEntry
from .values import Reader, boolean, read_or_unknown

# Values are pushed, and quick changes are combined into one charge template.
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class OpenWBSwitchDescription(OpenWBControlDescription, SwitchEntityDescription):
    """Describes a switch."""

    value: Reader[bool]


SWITCHES = (
    OpenWBSwitchDescription(
        key="battery_power_reserve_active",
        kind=None,
        topics=("general/chargemode_config/bat/power_reserve_active",),
        command="general/chargemode_config/bat/power_reserve_active",
        value=boolean,
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
    ),
    OpenWBSwitchDescription(
        key="time_charging",
        kind=ElementKind.CHARGEPOINT,
        topics=(TEMPLATE_TOPIC,),
        path=("time_charging", "active"),
        value=boolean,
    ),
    OpenWBSwitchDescription(
        key="plan_active",
        kind=ElementKind.CHARGEPOINT,
        topics=(TEMPLATE_TOPIC,),
        path=(*PLAN, "active"),
        value=boolean,
    ),
)


@dataclass(frozen=True, kw_only=True)
class OpenWBSearchDescription(OpenWBEntityDescription, SwitchEntityDescription):
    """Describes a switch for something that this integration does by itself."""


SEARCH = OpenWBSearchDescription(
    key="search_updates",
    kind=None,
    topics=(),
    entity_category=EntityCategory.CONFIG,
)


class OpenWBSwitch(OpenWBControl, SwitchEntity):
    """A setting that is on or off."""

    entity_description: OpenWBSwitchDescription

    @override
    def _process(self, topic: str, payload: str) -> None:
        self._attr_is_on = read_or_unknown(self.entity_description.value, payload)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_change(True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_change(False)


class OpenWBSearchSwitch(OpenWBEntity, SwitchEntity):
    """Whether to let openWB search for updates once a day."""

    entity_description: OpenWBSearchDescription

    @override
    @callback
    def _subscribe(self) -> None:
        self.async_on_remove(
            self._hub.updates.async_add_listener(self.async_write_ha_state)
        )

    @override
    def _process(self, topic: str, payload: str) -> None:
        """Do nothing, as openWB has no topic for a setting of ours."""

    @property
    @override
    def is_on(self) -> bool:
        return self._hub.updates.search_enabled

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._hub.updates.async_enable_search(True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._hub.updates.async_enable_search(False)


async def async_setup_entry(
    _hass: HomeAssistant,
    entry: OpenWBConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the switches."""
    async_add_described_entities(entry, async_add_entities, SWITCHES, OpenWBSwitch)
    async_add_described_entities(
        entry, async_add_entities, (SEARCH,), OpenWBSearchSwitch
    )

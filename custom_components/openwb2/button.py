"""Buttons (SPEC.md, sections 7.7 and 7.11)."""

from dataclasses import dataclass
from typing import override

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .control import OpenWBControl, OpenWBControlDescription
from .elements import ElementKind
from .entity import (
    OpenWBEntity,
    OpenWBEntityDescription,
    async_add_described_entities,
)
from .hub import OpenWBConfigEntry
from .values import boolean

# There is nothing to ask for.
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class OpenWBButtonDescription(OpenWBControlDescription, ButtonEntityDescription):
    """Describes a button."""


BUTTONS = (
    OpenWBButtonDescription(
        key="update_soc",
        kind=ElementKind.VEHICLE,
        topics=(),
        command="get/force_soc_update",
        value=boolean,
    ),
)


@dataclass(frozen=True, kw_only=True)
class OpenWBSearchDescription(OpenWBEntityDescription, ButtonEntityDescription):
    """Describes the button that searches for updates."""


SEARCH = OpenWBSearchDescription(
    key="search_updates",
    kind=None,
    topics=(),
    entity_category=EntityCategory.CONFIG,
)


class OpenWBButton(OpenWBControl, ButtonEntity):
    """A request to openWB."""

    entity_description: OpenWBButtonDescription

    @override
    def _process(self, topic: str, payload: str) -> None:
        """Buttons have no topics."""

    @override
    async def async_press(self) -> None:
        # There is no confirmation. Asking the vehicle can take minutes or fail,
        # and the state of charge can be the same as before. A user without full
        # access can press the button, but nothing happens.
        await self._async_publish(True)


class OpenWBSearchButton(OpenWBEntity, ButtonEntity):
    """Let openWB search for updates now."""

    entity_description: OpenWBSearchDescription

    @override
    def _process(self, topic: str, payload: str) -> None:
        """Buttons have no topics."""

    @override
    async def async_press(self) -> None:
        await self._hub.updates.async_search()


async def async_setup_entry(
    _hass: HomeAssistant,
    entry: OpenWBConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the buttons."""
    async_add_described_entities(entry, async_add_entities, BUTTONS, OpenWBButton)
    async_add_described_entities(
        entry, async_add_entities, (SEARCH,), OpenWBSearchButton
    )

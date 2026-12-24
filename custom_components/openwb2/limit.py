"""What the entities about a limited consumption share (SPEC.md, section 7.10)."""

from abc import abstractmethod
from collections.abc import Callable, Iterable
from typing import override

from homeassistant.core import callback
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .elements import Element, ElementKey, ElementKind
from .entity import OpenWBEntity, OpenWBEntityDescription
from .hub import OpenWBConfigEntry, OpenWBHub
from .io_actions import Limit


class OpenWBLimitEntity(OpenWBEntity):
    """An entity that says something about the limit of an I/O device."""

    @override
    @callback
    def _subscribe(self) -> None:
        self.async_on_remove(
            self._hub.io_actions.async_add_listener(self._actions_changed)
        )
        self._read()

    @callback
    def _actions_changed(self) -> None:
        self._read()
        self.async_write_ha_state()

    @callback
    def _read(self) -> None:
        assert self.element is not None  # noqa: S101 - only for I/O devices
        self._show(self._hub.io_actions.limit(self.element.key.id))

    @abstractmethod
    def _show(self, limit: Limit | None) -> None:
        """Take over the limit."""

    @override
    def _process(self, topic: str, payload: str) -> None:
        """There are no topics of its own."""


@callback
def async_add_limit_entities[DescriptionT: OpenWBEntityDescription](
    entry: OpenWBConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    descriptions: Iterable[DescriptionT],
    create: Callable[[OpenWBHub, DescriptionT, Element | None], Entity],
) -> None:
    """Add entities to each I/O device that has an action, also later ones."""
    hub = entry.runtime_data
    descriptions = tuple(descriptions)
    existing: dict[ElementKey, Element] = {}

    @callback
    def update() -> None:
        nonlocal existing
        wanted = {
            key: element
            for key, element in hub.added_elements.items()
            if key.kind is ElementKind.IO and hub.io_actions.limit(key.id) is not None
        }
        previous, existing = existing, wanted
        async_add_entities(
            create(hub, description, wanted[key])
            for key in sorted(wanted.keys() - previous.keys())
            for description in descriptions
        )
        hub.async_remove_entities(
            {
                hub.entity_unique_id(previous[key], description.key)
                for key in previous.keys() - wanted.keys()
                for description in descriptions
            }
        )

    entry.async_on_unload(hub.async_add_change_listener(update))
    entry.async_on_unload(hub.io_actions.async_add_listener(update))
    update()

"""The lock of a chargepoint (SPEC.md, section 7.3)."""

from dataclasses import dataclass
from typing import Any, override

from homeassistant.components.lock import LockEntity, LockEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .control import OpenWBControl, OpenWBControlDescription
from .elements import ElementKind
from .entity import async_add_described_entities
from .hub import OpenWBConfigEntry
from .values import Reader, boolean, read_or_unknown

# Values are pushed, and quick changes may overlap.
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class OpenWBLockDescription(OpenWBControlDescription, LockEntityDescription):
    """Describes a lock."""

    value: Reader[bool]


LOCKS = (
    OpenWBLockDescription(
        key="lock",
        kind=ElementKind.CHARGEPOINT,
        topics=("set/manual_lock",),
        command="set/manual_lock",
        value=boolean,
    ),
)


class OpenWBLock(OpenWBControl, LockEntity):
    """A locked chargepoint does not charge."""

    entity_description: OpenWBLockDescription

    @override
    def _process(self, topic: str, payload: str) -> None:
        self._attr_is_locked = read_or_unknown(self.entity_description.value, payload)

    @override
    async def async_lock(self, **kwargs: Any) -> None:
        await self._async_change(True)

    @override
    async def async_unlock(self, **kwargs: Any) -> None:
        await self._async_change(False)


async def async_setup_entry(
    _hass: HomeAssistant,
    entry: OpenWBConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the locks."""
    async_add_described_entities(entry, async_add_entities, LOCKS, OpenWBLock)

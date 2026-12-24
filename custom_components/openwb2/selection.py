"""Which elements of openWB have a device in Home Assistant (SPEC.md, section 6.1).

The entry stores what the user has decided. This is only about devices and entities:
everything internal, such as whether a vehicle is charging, considers all elements.
"""

from collections import Counter
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Self

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from homeassistant.helpers.translation import async_get_translations

from .const import CONF_ADDED, CONF_CHARGEPOINTS_32A, CONF_DECLINED, DOMAIN
from .elements import ElementKey, ElementKind


class ElementState(StrEnum):
    """What the user has decided about an element."""

    ADDED = "added"
    # Unticked, or its device was deleted
    DECLINED = "declined"
    # Nobody has decided yet.
    NEW = "new"


@dataclass(frozen=True)
class Selection:
    """The decisions about all elements of one openWB."""

    added: frozenset[ElementKey] = frozenset()
    declined: frozenset[ElementKey] = frozenset()

    @classmethod
    def from_entry(cls, entry: ConfigEntry) -> Self:
        """Read what is stored."""

        def keys(option: str) -> frozenset[ElementKey]:
            stored = map(ElementKey.parse, entry.options.get(option, ()))
            return frozenset(key for key in stored if key is not None)

        return cls(keys(CONF_ADDED), keys(CONF_DECLINED))

    def state(self, key: ElementKey) -> ElementState:
        """Return what was decided about an element."""
        if key in self.added:
            return ElementState.ADDED
        return ElementState.DECLINED if key in self.declined else ElementState.NEW

    def changed(
        self,
        *,
        added: Collection[ElementKey] = (),
        declined: Collection[ElementKey] = (),
        forgotten: Collection[ElementKey] = (),
    ) -> Self:
        """Return the selection after some decisions."""
        decided = frozenset({*added, *declined, *forgotten})
        return type(self)(
            (self.added - decided) | frozenset(added),
            (self.declined - decided) | frozenset(declined),
        )

    def as_options(self) -> dict[str, Any]:
        """Return what to store in the options of an entry."""
        return {
            CONF_ADDED: [str(key) for key in sorted(self.added)],
            CONF_DECLINED: [str(key) for key in sorted(self.declined)],
        }

    @callback
    def async_store(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Store it in an entry, which is not reloaded."""
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, **self.as_options()}
        )


@callback
def async_forget(hass: HomeAssistant, entry: ConfigEntry, key: ElementKey) -> None:
    """Remove all that is stored about an element that openWB no longer has."""
    if key.kind is ElementKind.CHARGEPOINT and (
        limits := entry.options.get(CONF_CHARGEPOINTS_32A)
    ):
        options = {
            **entry.options,
            CONF_CHARGEPOINTS_32A: [number for number in limits if number != key.id],
        }
        hass.config_entries.async_update_entry(entry, options=options)
    Selection.from_entry(entry).changed(forgotten=[key]).async_store(hass, entry)


def element_of(entry: ConfigEntry, unique_id: str) -> ElementKey | None:
    """Return the element that a unique ID stands for, if it belongs to an entry."""
    prefix = f"{entry.unique_id}_"
    if not unique_id.startswith(prefix):
        return None
    return ElementKey.parse(unique_id.removeprefix(prefix))


@callback
def async_devices(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[ElementKey, DeviceEntry]:
    """Return the devices of all elements in the device registry."""
    return {
        key: device
        for device in dr.async_entries_for_config_entry(
            dr.async_get(hass), entry.entry_id
        )
        for domain, identifier in device.identifiers
        if domain == DOMAIN and (key := element_of(entry, identifier)) is not None
    }


@callback
def async_add(hass: HomeAssistant, entry: ConfigEntry, key: ElementKey) -> None:
    """Store that the user wants an element. The hub creates its device."""
    Selection.from_entry(entry).changed(added=[key]).async_store(hass, entry)


async def async_labels(
    hass: HomeAssistant, names: Mapping[ElementKey, str | None]
) -> dict[ElementKey, str]:
    """Return name and kind of elements for the user, sorted and distinguishable."""
    language = hass.config.language
    kinds = await async_get_translations(hass, language, "selector", {DOMAIN})
    devices = await async_get_translations(hass, language, "device", {DOMAIN})
    count = Counter((key.kind, name) for key, name in names.items())
    order = list(ElementKind)

    def label(key: ElementKey, name: str | None) -> str:
        # Without a name, an element is called like its device: "Chargepoint 2".
        numbered = devices[f"component.{DOMAIN}.device.{key.kind}.name"]
        with_id = numbered.format(id=key.id)
        if not name:
            return with_id
        if count[key.kind, name] > 1:
            return f"{name} ({with_id})"
        kind = kinds[f"component.{DOMAIN}.selector.element_kind.options.{key.kind}"]
        return f"{name} ({kind})"

    return {
        key: label(key, names[key])
        for key in sorted(names, key=lambda key: (order.index(key.kind), key.id))
    }


def element_selector(labels: Mapping[str, str]) -> SelectSelector:
    """Return a list in which everything can be ticked."""
    return SelectSelector(
        SelectSelectorConfig(
            options=[
                SelectOptionDict(value=value, label=label)
                for value, label in labels.items()
            ],
            multiple=True,
            mode=SelectSelectorMode.LIST,
        )
    )


def parse_ticked(ticked: Collection[str]) -> set[ElementKey]:
    """Return the elements that were ticked in such a list."""
    return {key for key in map(ElementKey.parse, ticked) if key is not None}

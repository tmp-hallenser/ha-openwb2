"""The software of openWB (SPEC.md, section 7.11)."""

from dataclasses import dataclass
from typing import Any, Final, override

from homeassistant.components.update import (
    UpdateDeviceClass,
    UpdateEntity,
    UpdateEntityDescription,
    UpdateEntityFeature,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import TESTED_VERSION
from .entity import (
    OpenWBEntity,
    OpenWBEntityDescription,
    async_add_described_entities,
)
from .hub import OpenWBConfigEntry
from .probe import is_untested, parse_version

# openWB installs one update at a time, which is checked for every request.
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class OpenWBUpdateDescription(OpenWBEntityDescription, UpdateEntityDescription):
    """Describes the software of openWB."""


UPDATES = (
    OpenWBUpdateDescription(
        key="software",
        kind=None,
        # They are read by Updates.
        topics=(),
        device_class=UpdateDeviceClass.FIRMWARE,
        entity_category=EntityCategory.CONFIG,
    ),
)

# Home Assistant shows them as they are; it has no translations for this text.
RELEASE_NOTES: Final = {
    "en": (
        "**Before you start**\n\n"
        "- Make a backup in openWB, under *Datenverwaltung* (data management).\n"
        "- Unplug the vehicles or stop charging. While a vehicle charges, the update"
        " is not possible.\n\n"
        "**What happens**\n\n"
        "- openWB installs the newest version of the channel that is selected there,"
        " and restarts. That usually takes some minutes, sometimes much longer.\n"
        "- Until openWB is back, its values are missing here, and it controls no"
        " charging.\n"
    ),
    "de": (
        "**Vorher**\n\n"
        "- Erstelle in der openWB unter *Datenverwaltung* eine Sicherung.\n"
        "- Beende das Laden, oder stecke die Fahrzeuge ab. Solange ein Fahrzeug lädt,"
        " ist das Update nicht möglich.\n\n"
        "**Was passiert**\n\n"
        "- Die openWB installiert die neueste Version des dort gewählten Zweigs und"
        " startet neu. Das dauert meist einige Minuten, manchmal deutlich länger.\n"
        "- Bis die openWB wieder da ist, fehlen hier ihre Werte, und sie steuert kein"
        " Laden.\n"
    ),
}
# Why there is no button. Short enough for an attribute, which has 255 characters.
CHARGING: Final = {
    "en": (
        "A vehicle is charging. openWB can be updated only while nothing charges."
        " The button comes back when charging ends."
    ),
    "de": (
        "Ein Fahrzeug lädt. Die openWB lässt sich nur aktualisieren, solange nichts"
        " lädt. Die Schaltfläche kommt zurück, sobald das Laden endet."
    ),
}
UNTESTED: Final = {
    "en": (
        "\n**Not tested:** this integration was last tested with openWB {tested},"
        " not with this version.\n"
    ),
    "de": (
        "\n**Nicht getestet:** Diese Integration wurde zuletzt mit openWB {tested}"
        " getestet, nicht mit dieser Version.\n"
    ),
}


class OpenWBUpdate(OpenWBEntity, UpdateEntity):
    """Whether there is a newer version of openWB, and its installation."""

    entity_description: OpenWBUpdateDescription
    _attr_title = "openWB"

    @property
    @override
    def available(self) -> bool:
        """The restart of openWB belongs to the installation."""
        return super().available or self._hub.updates.installing_here

    @override
    @callback
    def _subscribe(self) -> None:
        self.async_on_remove(self._hub.updates.async_add_listener(self._changed))
        self._read()

    @callback
    def _changed(self) -> None:
        self._read()
        self.async_write_ha_state()

    @callback
    def _read(self) -> None:
        updates = self._hub.updates
        self._attr_installed_version = updates.installed_version
        self._attr_latest_version = updates.latest_version
        self._attr_in_progress = updates.installing
        features = UpdateEntityFeature.PROGRESS | UpdateEntityFeature.RELEASE_NOTES
        if not updates.charging:
            features |= UpdateEntityFeature.INSTALL
        self._attr_supported_features = features
        available = updates.latest_version not in (None, updates.installed_version)
        self._attr_release_summary = (
            CHARGING[self._language] if updates.charging and available else None
        )

    @property
    def _language(self) -> str:
        return "de" if self.hass.config.language.startswith("de") else "en"

    @override
    def _process(self, topic: str, payload: str) -> None:
        """There are no topics of its own."""

    @override
    def version_is_newer(self, latest_version: str, installed_version: str) -> bool:
        """Everything was already compared by the commits."""
        return latest_version != installed_version

    @override
    async def async_release_notes(self) -> str:
        language = self._language
        text = RELEASE_NOTES[language]
        if self._hub.updates.charging:
            text = f"**{CHARGING[language]}**\n\n{text}"
        latest = self.latest_version or ""
        # Without a number, nobody knows how new it is.
        if parse_version(latest) is None or is_untested(latest):
            tested = ".".join(map(str, TESTED_VERSION))
            text += UNTESTED[language].format(tested=tested)
        return text

    @override
    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        # Home Assistant refuses a version or a backup, because neither is offered.
        await self._hub.updates.async_install()


async def async_setup_entry(
    _hass: HomeAssistant,
    entry: OpenWBConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the update entity."""
    async_add_described_entities(entry, async_add_entities, UPDATES, OpenWBUpdate)

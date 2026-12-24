"""The openWB2 integration."""

from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceEntry

from .aiomqtt_connection import AiomqttConnection
from .connection import ConnectionSettings
from .const import PLATFORMS
from .hub import OpenWBConfigEntry, OpenWBHub, loaded_hub
from .issues import (
    async_certificate_accepted,
    async_search_not_refused,
    async_update_not_failed,
    async_version_tested,
)
from .offers import async_update_offers, async_withdraw_offers
from .selection import Selection, async_devices, async_forget, element_of
from .updates import storage


async def async_migrate_entry(hass: HomeAssistant, entry: OpenWBConfigEntry) -> bool:
    """Bring an older entry up to date."""
    if entry.version > 1:
        # From a later version of the integration
        return False
    if entry.minor_version < 2:
        # Until then, every element got a device. All of them stay.
        selection = Selection(added=frozenset(async_devices(hass, entry)))
        options = {**entry.options, **selection.as_options()}
        hass.config_entries.async_update_entry(entry, options=options, minor_version=2)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: OpenWBConfigEntry) -> bool:
    """Connect to an openWB and create its devices."""
    # Before connecting, so that it also happens while openWB is not reachable
    declined = Selection.from_entry(entry).declined
    for key, device in async_devices(hass, entry).items():
        if key in declined:
            dr.async_get(hass).async_remove_device(device.id)
    # The options can have changed. New elements are offered when they arrive.
    async_update_offers(hass, entry, ())
    settings = ConnectionSettings.from_entry_data(entry.data)
    hub = OpenWBHub(hass, entry, settings, AiomqttConnection(settings))
    await hub.async_start()
    entry.runtime_data = hub

    async def stop(_event: Event) -> None:
        await hub.async_stop()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, stop))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Offers that were made during the setup could not get a name yet.
    async_update_offers(hass, entry, hub.elements)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: OpenWBConfigEntry) -> bool:
    """Disconnect from an openWB."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_stop()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: OpenWBConfigEntry) -> None:
    """Remove what is stored about an openWB that is removed."""
    async_certificate_accepted(hass, entry.entry_id)
    async_version_tested(hass, entry.entry_id)
    async_update_not_failed(hass, entry.entry_id)
    async_search_not_refused(hass, entry.entry_id)
    async_withdraw_offers(hass, entry)
    await storage(hass, entry.entry_id).async_remove()


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: OpenWBConfigEntry, device: DeviceEntry
) -> bool:
    """Let the user delete the device of any element. openWB does not notice it."""
    identifiers = {identifier for domain, identifier in device.identifiers}
    if entry.unique_id in identifiers:
        return False
    hub = loaded_hub(entry)
    for key in filter(None, (element_of(entry, i) for i in identifiers)):
        if hub is not None and not hub.may_have(key):
            async_forget(hass, entry, key)
            hub.async_forget(key)
            continue
        # As long as openWB has the element, its device must not come back by itself.
        Selection.from_entry(entry).changed(declined=[key]).async_store(hass, entry)
        if hub is not None:
            hub.async_hide(key)
    return True

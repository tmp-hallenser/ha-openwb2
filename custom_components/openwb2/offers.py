"""Offers new elements as discovered devices (SPEC.md, section 6.2).

An offer is a flow of Home Assistant that waits for the user. It never creates a
config entry: confirming it adds the element to the entry of its openWB. If the user
ignores it, Home Assistant creates an entry with the source "ignore" and the unique
ID of the flow. Such an entry is not an openWB, it is never set up.
"""

from collections.abc import Collection
from dataclasses import dataclass

from homeassistant.config_entries import (
    SOURCE_IGNORE,
    SOURCE_INTEGRATION_DISCOVERY,
    ConfigEntry,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.discovery_flow import DiscoveryKey, async_create_flow
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util.signal_type import SignalType

from .const import DOMAIN
from .elements import ElementKey
from .selection import ElementState, Selection, element_of

# An openWB has added, renamed or removed elements. Sent with the ID of its entry.
SIGNAL_ELEMENTS_CHANGED: SignalType[str] = SignalType(f"{DOMAIN}_elements_changed")


@dataclass(frozen=True)
class Offer:
    """What a flow offers. The names can change, so they are not in here."""

    entry_id: str
    key: ElementKey


def offer_unique_id(entry: ConfigEntry, key: ElementKey) -> str:
    """Return the unique ID of the offer, the same as that of the device."""
    return f"{entry.unique_id}_{key}"


@callback
def async_ignored(hass: HomeAssistant, entry: ConfigEntry) -> dict[ElementKey, str]:
    """Return the elements whose offer the user ignores, with the ID of that entry."""
    return {
        key: other.entry_id
        for other in hass.config_entries.async_entries(DOMAIN)
        if other.source == SOURCE_IGNORE
        and (key := element_of(entry, other.unique_id or "")) is not None
    }


@callback
def async_offered(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[ElementKey, list[str]]:
    """Return the elements that are being offered, with the IDs of the flows."""
    offered: dict[ElementKey, list[str]] = {}
    for flow in hass.config_entries.flow.async_progress_by_init_data_type(
        Offer, lambda offer: offer.entry_id == entry.entry_id, True
    ):
        if (key := element_of(entry, flow["context"].get("unique_id") or "")) is None:
            # It has just begun and will look at the state itself.
            continue
        offered.setdefault(key, []).append(flow["flow_id"])
    return offered


@callback
def async_update_offers(
    hass: HomeAssistant, entry: ConfigEntry, elements: Collection[ElementKey]
) -> None:
    """Offer all of these elements that are new, and nothing the user has decided."""
    selection = Selection.from_entry(entry)

    def is_new(key: ElementKey) -> bool:
        return selection.state(key) is ElementState.NEW

    ignored = async_ignored(hass, entry)
    offered = async_offered(hass, entry)
    async_withdraw_offers(
        hass, entry, [key for key in {*ignored, *offered} if not is_new(key)]
    )
    for key in elements:
        if is_new(key) and key not in ignored and key not in offered:
            unique_id = offer_unique_id(entry, key)
            async_create_flow(
                hass,
                DOMAIN,
                {"source": SOURCE_INTEGRATION_DISCOVERY},
                Offer(entry.entry_id, key),
                # Tells us when the user no longer ignores it
                discovery_key=DiscoveryKey(domain=DOMAIN, key=unique_id, version=1),
            )
    async_dispatcher_send(hass, SIGNAL_ELEMENTS_CHANGED, entry.entry_id)


@callback
def async_withdraw_offers(
    hass: HomeAssistant,
    entry: ConfigEntry,
    keys: Collection[ElementKey] | None = None,
    *,
    forget_ignored: bool = True,
) -> None:
    """Remove the offers of some elements or of all, normally also ignored ones."""
    for key, flows in async_offered(hass, entry).items():
        if keys is None or key in keys:
            for flow_id in flows:
                hass.config_entries.flow.async_abort(flow_id)
    if not forget_ignored:
        return
    for key, entry_id in async_ignored(hass, entry).items():
        if keys is None or key in keys:
            hass.async_create_task(
                _async_remove_ignored(hass, entry_id), f"{DOMAIN} forget ignored {key}"
            )


async def _async_remove_ignored(hass: HomeAssistant, entry_id: str) -> None:
    # Two changes in a row can both ask for it.
    if hass.config_entries.async_get_entry(entry_id) is not None:
        await hass.config_entries.async_remove(entry_id)

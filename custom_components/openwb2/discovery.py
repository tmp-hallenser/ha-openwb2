"""Finds out what is behind an address that DHCP has shown (SPEC.md, section 5.1).

Everyone in the network can call a device "openwb". So nothing here sends a login, and
an entry only gets a new address if the device there proves to be the known openWB.
"""

from dataclasses import dataclass, replace
from ipaddress import ip_address

from homeassistant.config_entries import SOURCE_IGNORE, ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr

from .aiomqtt_connection import AiomqttConnection
from .certificate import async_fetch_certificate
from .connection import (
    CannotConnectError,
    ConnectionSettings,
    Encryption,
    OpenWBConnectionError,
)
from .const import DEFAULT_PREFIX, DOMAIN, PORT_PLAIN, PORT_TLS
from .hub import OpenWBConfigEntry, loaded_hub
from .probe import ProbeResult, async_probe, is_supported


@dataclass(frozen=True)
class FoundOpenWB:
    """An openWB that answered without a login."""

    host: str
    # None without encryption
    certificate: str | None
    probe: ProbeResult


async def async_look_at(host: str) -> FoundOpenWB | None:
    """Return the openWB at an address, None if there is none that we support."""
    settings = ConnectionSettings(
        host=host, port=PORT_TLS, encryption=Encryption.PINNED, prefix=DEFAULT_PREFIX
    )
    try:
        certificate = await async_fetch_certificate(host, PORT_TLS)
        settings = replace(settings, certificate=certificate)
    except CannotConnectError:
        settings = replace(settings, port=PORT_PLAIN, encryption=Encryption.NONE)
    connection = AiomqttConnection(settings)
    try:
        await connection.connect()
    except OpenWBConnectionError:
        return None
    try:
        probe = await async_probe(connection)
    finally:
        await connection.disconnect()
    # openWB tells these to everyone.
    if not is_supported(probe.version) or not probe.identities:
        return None
    return FoundOpenWB(host, settings.certificate, probe)


@callback
def async_entry_at(
    hass: HomeAssistant, host: str, mac: str
) -> OpenWBConfigEntry | None:
    """Return the entry that DHCP is about, as far as known without a connection.

    An openWB can have two MAC addresses, for cable and Wi-Fi, and we know only the
    one it uses mainly. So None does not mean that it is not set up.
    """
    devices = dr.async_get(hass).async_get_devices(
        connections={(dr.CONNECTION_NETWORK_MAC, mac)}
    )
    with_mac = {device.config_entry_id for device in devices}
    for entry in _entries(hass):
        if (
            mac == entry.unique_id
            or entry.entry_id in with_mac
            or host == entry.data[CONF_HOST]
        ):
            return entry
    return None


@callback
def async_entry_of(hass: HomeAssistant, found: FoundOpenWB) -> OpenWBConfigEntry | None:
    """Return the entry of an openWB that was looked at."""
    entries = _entries(hass)
    for entry in entries:
        if entry.unique_id in found.probe.identities:
            return entry
    if found.probe.serial_number is None and found.certificate is not None:
        # Without a serial number, only the MAC address identifies it. That one is
        # another after changing from cable to Wi-Fi, but the certificate stays.
        for entry in entries:
            settings = ConnectionSettings.from_entry_data(entry.data)
            if settings.certificate == found.certificate:
                return entry
    return None


@callback
def is_connected(entry: OpenWBConfigEntry) -> bool:
    """Return whether an entry reaches its openWB."""
    hub = loaded_hub(entry)
    return hub is not None and hub.connection.connected


@callback
def async_follow(
    hass: HomeAssistant, entry: OpenWBConfigEntry, found: FoundOpenWB
) -> None:
    """Use the new address of an openWB, if it is certainly the same one.

    The handshake proved that it has the key of the stored certificate, and only
    then a login is sent there. All other entries are left alone.
    """
    settings = ConnectionSettings.from_entry_data(entry.data)
    lost = entry.state is ConfigEntryState.SETUP_RETRY or (
        entry.state is ConfigEntryState.LOADED and not is_connected(entry)
    )
    if (
        lost
        and settings.encryption is Encryption.PINNED
        and settings.certificate == found.certificate
        and settings.port == PORT_TLS
        and settings.prefix == DEFAULT_PREFIX
        and entry.unique_id in found.probe.identities
        and settings.host != found.host
        # A name follows the address by itself.
        and _is_address(settings.host)
    ):
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_HOST: found.host}
        )
        hass.config_entries.async_schedule_reload(entry.entry_id)


def _entries(hass: HomeAssistant) -> list[OpenWBConfigEntry]:
    # Ignored ones have no data. The flow finds them by their unique ID.
    return [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.source != SOURCE_IGNORE
    ]


def _is_address(host: str) -> bool:
    try:
        ip_address(host)
    except ValueError:
        return False
    return True

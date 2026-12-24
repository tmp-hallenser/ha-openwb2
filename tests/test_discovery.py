"""Test how an openWB is found over DHCP, and that nobody else gets its login."""

from dataclasses import replace
import json
from pathlib import Path
from typing import Any

from homeassistant.config_entries import (
    SOURCE_DHCP,
    SOURCE_IGNORE,
    SOURCE_USER,
    ConfigEntryState,
    ConfigFlowResult,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.openwb2.const import CONF_ADDED, DOMAIN
from dev.openwb import ANONYMOUS_TOPICS, MAC_ADDRESS, SERIAL_NUMBER, SimulatedOpenWB

from .common import ELEMENTS
from .fake import CERTIFICATE, HOST, OTHER_CERTIFICATE, PASSWORD, USERNAME, FakeBroker

NEW_HOST = "192.0.2.77"
LOGIN = {"username": USERNAME, "password": PASSWORD}
FOUND = DhcpServiceInfo(
    ip=HOST, hostname="openwb", macaddress=MAC_ADDRESS.replace(":", "").lower()
)
# The same one, seen with its Wi-Fi
WIFI = replace(FOUND, macaddress="02005e0000ff")


async def discover(
    hass: HomeAssistant, info: DhcpServiceInfo = FOUND
) -> ConfigFlowResult:
    """Let DHCP find something."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_DHCP}, data=info
    )
    await hass.async_block_till_done()
    return result


async def submit(
    hass: HomeAssistant, result: ConfigFlowResult, user_input: dict[str, Any]
) -> ConfigFlowResult:
    """Submit a form."""
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    await hass.async_block_till_done()
    return result


def assert_aborted(result: ConfigFlowResult, reason: str) -> None:
    """Check that the user sees nothing."""
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


def assert_no_login(broker: FakeBroker) -> None:
    """Check that no login was sent anywhere."""
    assert {settings.username for settings in broker.logins} <= {None}


def test_manifest() -> None:
    """Home Assistant looks for the host name, and for known devices."""
    path = Path(__file__).parent.parent / "custom_components/openwb2/manifest.json"
    matchers = json.loads(path.read_text(encoding="utf-8"))["dhcp"]
    assert matchers == [{"hostname": "openwb*"}, {"registered_devices": True}]


async def test_set_up(
    hass: HomeAssistant, broker: FakeBroker, openwb: SimulatedOpenWB
) -> None:
    """The user confirms, and then everything is as usual, with a login."""
    broker.accounts = {USERNAME: PASSWORD}
    broker.anonymous_topics = ANONYMOUS_TOPICS
    openwb._set("system/security/user_management_active", True)
    result = await discover(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"
    assert result["description_placeholders"] == {"host": HOST}
    (flow,) = hass.config_entries.flow.async_progress()
    assert flow["context"]["title_placeholders"] == {"name": f"openWB ({HOST})"}
    assert flow["context"]["unique_id"] == SERIAL_NUMBER
    assert flow["context"]["confirm_only"]
    assert_no_login(broker)

    result = await submit(hass, result, {})
    assert result["step_id"] == "credentials"
    assert_no_login(broker)
    result = await submit(hass, result, LOGIN)
    assert result["step_id"] == "devices"
    result = await submit(hass, result, {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.unique_id == SERIAL_NUMBER
    assert entry.data["host"] == HOST
    assert entry.data["certificate"] == CERTIFICATE
    assert entry.options[CONF_ADDED] == ELEMENTS
    assert entry.state is ConfigEntryState.LOADED


async def test_gone_after_confirming(
    hass: HomeAssistant, broker: FakeBroker, openwb: SimulatedOpenWB
) -> None:
    """The usual form comes back, with the address filled in."""
    result = await discover(hass)
    broker.online = False
    result = await submit(hass, result, {})
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}
    broker.online = True
    result = await submit(
        hass,
        result,
        {"host": HOST, "advanced": {"encryption": "automatic", "prefix": "openWB"}},
    )
    assert result["step_id"] == "devices"


async def test_without_encryption(
    hass: HomeAssistant, broker: FakeBroker, openwb: SimulatedOpenWB
) -> None:
    """It is found, but the user is asked before it is used like this."""
    broker.ports = {1883: False}
    result = await discover(hass)
    assert result["step_id"] == "discovery_confirm"
    result = await submit(hass, result, {})
    assert result["step_id"] == "unencrypted"


@pytest.mark.parametrize(
    "problem", ["offline", "no openWB", "old", "login", "no identity"]
)
async def test_nothing_to_show(
    hass: HomeAssistant, broker: FakeBroker, problem: str
) -> None:
    """Whatever only calls itself openWB is not shown."""
    if problem != "no openWB":
        openwb = SimulatedOpenWB(broker.publish)
        if problem == "old":
            openwb._set("system/version", "2.1.9")
        elif problem == "no identity":
            openwb._set("system/serial_number", "")
            openwb._set("system/mac_address", "unknown")
    broker.online = problem != "offline"
    broker.allow_anonymous = problem != "login"
    assert_aborted(await discover(hass), "not_openwb")
    assert_no_login(broker)
    assert hass.config_entries.flow.async_progress() == []


async def test_found_twice(
    hass: HomeAssistant, broker: FakeBroker, openwb: SimulatedOpenWB
) -> None:
    """An openWB with cable and Wi-Fi is shown once, and not while it is set up."""
    result = await discover(hass)
    assert_aborted(await discover(hass, WIFI), "already_in_progress")
    await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    entry_flow = await submit(hass, result, {})
    assert entry_flow["step_id"] == "devices"
    assert_aborted(await discover(hass, WIFI), "already_in_progress")


@pytest.mark.parametrize("serial_number", [SERIAL_NUMBER, None])
async def test_ignored(
    hass: HomeAssistant, broker: FakeBroker, serial_number: str | None
) -> None:
    """It is not shown again, but the user can still set it up by hand."""
    SimulatedOpenWB(broker.publish, serial_number=serial_number)
    result = await discover(hass)
    (flow,) = hass.config_entries.flow.async_progress()
    unique_id = flow["context"]["unique_id"]
    assert unique_id == serial_number or MAC_ADDRESS.lower()
    await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IGNORE},
        data={"unique_id": unique_id, "title": "openWB"},
    )
    await hass.async_block_till_done()
    assert hass.config_entries.flow.async_progress() == []
    for info in (FOUND, WIFI):
        assert_aborted(await discover(hass, info), "already_configured")

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await submit(
        hass,
        result,
        {"host": HOST, "advanced": {"encryption": "automatic", "prefix": "openWB"}},
    )
    result = await submit(hass, result, {"search_updates": False})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entries = hass.config_entries.async_entries(DOMAIN)
    assert [entry.source for entry in entries] == [SOURCE_USER]
    assert entries[0].state is ConfigEntryState.LOADED
    # Also with an ignored entry before, the answer of the user counts.
    assert hass.states.is_state("switch.openwb_search_for_updates_automatically", "off")


# An openWB that is already set up


async def test_connected(
    hass: HomeAssistant, broker: FakeBroker, loaded_entry: MockConfigEntry
) -> None:
    """Nothing happens, and its MAC address is enough to know it."""
    data = dict(loaded_entry.data)
    broker.contacted.clear()
    assert_aborted(
        await discover(hass, replace(FOUND, ip=NEW_HOST)), "already_configured"
    )
    assert_aborted(await discover(hass, WIFI), "already_configured")
    assert broker.contacted == []
    # Someone with another MAC address at another address has to be asked.
    broker.host = NEW_HOST
    assert_aborted(
        await discover(hass, replace(WIFI, ip=NEW_HOST)), "already_configured"
    )
    assert broker.contacted == [NEW_HOST, NEW_HOST]
    assert_no_login(broker)
    assert loaded_entry.data == data


def with_login(entry: MockConfigEntry, hass: HomeAssistant, **data: object) -> None:
    """Add an entry with a login."""
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, data={**entry.data, **LOGIN, **data})


@pytest.mark.parametrize("info", [FOUND, WIFI])
@pytest.mark.parametrize("was_loaded", [True, False])
async def test_new_address(
    hass: HomeAssistant,
    *,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    config_entry: MockConfigEntry,
    info: DhcpServiceInfo,
    was_loaded: bool,
) -> None:
    """The entry follows its openWB, which proves itself with its certificate."""
    broker.accounts = {USERNAME: PASSWORD}
    with_login(config_entry, hass)
    if was_loaded:
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        broker.lose_connections()
        broker.online = True
    broker.host = NEW_HOST
    if not was_loaded:
        assert not await hass.config_entries.async_setup(config_entry.entry_id)
        assert config_entry.state is ConfigEntryState.SETUP_RETRY
    broker.logins.clear()
    before = dict(config_entry.data)
    assert_aborted(
        await discover(hass, replace(info, ip=NEW_HOST)), "already_configured"
    )
    assert config_entry.data == {**before, "host": NEW_HOST}
    assert config_entry.state is ConfigEntryState.LOADED
    # First without the login, then with it
    assert [settings.username for settings in broker.logins] == [None, USERNAME]
    await hass.config_entries.async_unload(config_entry.entry_id)


@pytest.mark.parametrize(
    ("case", "data"),
    [
        ("other certificate", {}),
        ("other openWB", {}),
        ("connected", {}),
        ("host name", {"host": "openwb.example.com"}),
        ("not encrypted", {"port": 1883, "encryption": "none", "certificate": None}),
        ("usual checks", {"encryption": "tls_verified", "certificate": None}),
        ("other port", {"port": 8884}),
        ("bridge", {"prefix": "home/openWB"}),
    ],
)
async def test_no_login_to_a_stranger(
    hass: HomeAssistant,
    *,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    config_entry: MockConfigEntry,
    case: str,
    data: dict[str, Any],
) -> None:
    """In every other case the entry stays as it is, and no login is sent."""
    broker.accounts = {USERNAME: PASSWORD}
    with_login(config_entry, hass, **{k: v for k, v in data.items() if v is not None})
    await hass.config_entries.async_setup(config_entry.entry_id)
    if case == "connected":
        assert config_entry.state is ConfigEntryState.LOADED
    else:
        await hass.config_entries.async_unload(config_entry.entry_id)
        broker.online = False
        await hass.config_entries.async_setup(config_entry.entry_id)
        assert config_entry.state is ConfigEntryState.SETUP_RETRY
        broker.online = True
    if case == "other certificate":
        broker.certificate = OTHER_CERTIFICATE
    elif case == "other openWB":
        # An image can bring the same certificate to several openWBs.
        openwb._set("system/serial_number", "sim00009")
        openwb._set("system/mac_address", "02:00:5e:00:00:99")
    broker.host = NEW_HOST
    broker.logins.clear()
    before = dict(config_entry.data)
    result = await discover(hass, replace(WIFI, ip=NEW_HOST))
    if case == "other openWB":
        assert result["step_id"] == "discovery_confirm"
    else:
        assert_aborted(result, "already_configured")
    assert config_entry.data == before
    assert broker.logins
    assert_no_login(broker)
    await hass.config_entries.async_unload(config_entry.entry_id)


@pytest.mark.parametrize("encrypted", [True, False])
async def test_cable_or_wifi_without_serial_number(
    hass: HomeAssistant,
    broker: FakeBroker,
    config_entry: MockConfigEntry,
    *,
    encrypted: bool,
) -> None:
    """The MAC address of openWB changes, but the certificate gives it away."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, unique_id="02:00:5e:00:00:aa")
    openwb = SimulatedOpenWB(broker.publish, serial_number=None)
    if not encrypted:
        broker.ports = {1883: False}
    result = await discover(hass)
    if encrypted:
        assert_aborted(result, "already_configured")
    else:
        # Nothing tells that it is the same one.
        assert result["step_id"] == "discovery_confirm"
    assert config_entry.data["host"] == HOST
    assert openwb.writes == []


async def test_mac_address_as_identity(
    hass: HomeAssistant, broker: FakeBroker, config_entry: MockConfigEntry
) -> None:
    """Without a serial number, DHCP shows directly which openWB it is."""
    SimulatedOpenWB(broker.publish, serial_number=None)
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, unique_id=MAC_ADDRESS.lower(), data={**config_entry.data}
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    broker.contacted.clear()
    assert_aborted(
        await discover(hass, replace(FOUND, ip=NEW_HOST)), "already_configured"
    )
    assert broker.contacted == []

    broker.lose_connections()
    broker.online = True
    broker.host = NEW_HOST
    assert_aborted(
        await discover(hass, replace(FOUND, ip=NEW_HOST)), "already_configured"
    )
    assert config_entry.data["host"] == NEW_HOST
    assert config_entry.state is ConfigEntryState.LOADED
    await hass.config_entries.async_unload(config_entry.entry_id)

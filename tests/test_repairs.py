"""Test the dialog for a changed certificate."""

from homeassistant.components.repairs import DOMAIN as REPAIRS_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.openwb2.certificate import fingerprint
from custom_components.openwb2.const import CONF_CERTIFICATE, DOMAIN

from .fake import CERTIFICATE, HOST, OTHER_CERTIFICATE, FakeBroker


async def test_accept_certificate(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    broker: FakeBroker,
    loaded_entry: MockConfigEntry,
) -> None:
    """The connection stays down until the user trusts the new certificate."""
    issue_id = f"certificate_changed_{loaded_entry.entry_id}"
    hass.config_entries.async_update_entry(loaded_entry, title="Garage")
    broker.lose_connections()
    broker.certificate = OTHER_CERTIFICATE
    broker.restore_connections()
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.is_fixable
    assert issue.translation_placeholders == {"title": "Garage"}
    assert not loaded_entry.runtime_data.available

    assert await async_setup_component(hass, REPAIRS_DOMAIN, {})
    client = await hass_client()
    response = await client.post(
        "/api/repairs/issues/fix", json={"handler": DOMAIN, "issue_id": issue_id}
    )
    form = await response.json()
    assert form["step_id"] == "confirm"
    assert form["description_placeholders"] == {
        "title": "Garage",
        "host": HOST,
        "stored": fingerprint(CERTIFICATE),
        "seen": fingerprint(OTHER_CERTIFICATE),
    }
    assert loaded_entry.data[CONF_CERTIFICATE] == CERTIFICATE

    response = await client.post(f"/api/repairs/issues/fix/{form['flow_id']}", json={})
    assert (await response.json())["type"] == "create_entry"
    await hass.async_block_till_done()
    assert loaded_entry.data[CONF_CERTIFICATE] == OTHER_CERTIFICATE
    assert loaded_entry.state is ConfigEntryState.LOADED
    assert loaded_entry.runtime_data.available
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_old_certificate_comes_back(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    broker: FakeBroker,
    loaded_entry: MockConfigEntry,
) -> None:
    """The notice disappears if the right openWB answers again."""
    broker.lose_connections()
    broker.certificate = OTHER_CERTIFICATE
    broker.restore_connections()
    assert len(issue_registry.issues) == 1
    broker.certificate = CERTIFICATE
    broker.restore_connections()
    await hass.async_block_till_done()
    assert not issue_registry.issues
    assert loaded_entry.runtime_data.available

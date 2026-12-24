"""Test setting up, unloading and removing an entry."""

import asyncio
import logging
from unittest.mock import patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.loader import async_get_integration
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.openwb2 import async_unload_entry
from custom_components.openwb2.const import CONF_CERTIFICATE, DOMAIN
from dev.openwb import ANONYMOUS_TOPICS, SimulatedOpenWB

from .fake import OTHER_CERTIFICATE, PASSWORD, USERNAME, FakeBroker


async def set_up(hass: HomeAssistant, entry: MockConfigEntry) -> ConfigEntryState:
    """Set up an entry and return its state."""
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry.state


async def test_integration(hass: HomeAssistant) -> None:
    """Home Assistant finds the integration and accepts its version."""
    integration = await async_get_integration(hass, DOMAIN)
    assert not integration.is_built_in
    assert integration.version is not None


async def test_setup_and_unload(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    config_entry: MockConfigEntry,
) -> None:
    """The connection lives as long as the entry is loaded."""
    assert await set_up(hass, config_entry) is ConfigEntryState.LOADED
    assert len(broker.connections) == 1
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.NOT_LOADED
    assert broker.connections == []


async def test_stop(
    hass: HomeAssistant, broker: FakeBroker, loaded_entry: MockConfigEntry
) -> None:
    """The connection is closed when Home Assistant stops."""
    assert broker.connections
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert broker.connections == []


async def test_unload_fails(
    hass: HomeAssistant, broker: FakeBroker, loaded_entry: MockConfigEntry
) -> None:
    """Entities that could not be unloaded keep their connection."""
    with patch(
        "homeassistant.config_entries.ConfigEntries.async_unload_platforms",
        return_value=False,
    ):
        assert not await async_unload_entry(hass, loaded_entry)
    assert broker.connections


async def test_not_reachable(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    config_entry: MockConfigEntry,
) -> None:
    """Home Assistant tries again later."""
    broker.online = False
    assert await set_up(hass, config_entry) is ConfigEntryState.SETUP_RETRY
    assert config_entry.error_reason_translation_key == "cannot_connect"


async def test_cleared_topics(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    config_entry: MockConfigEntry,
) -> None:
    """A topic that is cleared during the check counts as missing."""
    del broker.retained["openWB/system/version"]
    config_entry.add_to_hass(hass)
    setup = hass.async_create_task(
        hass.config_entries.async_setup(config_entry.entry_id)
    )
    await asyncio.sleep(0.02)
    broker.publish("openWB/system/version", "")
    await setup
    assert config_entry.error_reason_translation_key == "missing_topics"


async def test_missing_topics(
    hass: HomeAssistant, broker: FakeBroker, config_entry: MockConfigEntry
) -> None:
    """A broker without data from openWB is tried again later."""
    SimulatedOpenWB(broker.publish, missing=["system/version"])
    assert await set_up(hass, config_entry) is ConfigEntryState.SETUP_RETRY
    assert config_entry.error_reason_translation_key == "missing_topics"
    assert broker.connections == []


async def test_unsupported_version(
    hass: HomeAssistant, broker: FakeBroker, config_entry: MockConfigEntry
) -> None:
    """A version that is too old needs an update of openWB."""
    SimulatedOpenWB(broker.publish, version="2.3.0")
    assert await set_up(hass, config_entry) is ConfigEntryState.SETUP_ERROR
    assert config_entry.error_reason_translation_key == "unsupported_version"


async def test_other_openwb(
    hass: HomeAssistant, broker: FakeBroker, config_entry: MockConfigEntry
) -> None:
    """Values of another openWB must not end up in the devices of this one."""
    SimulatedOpenWB(broker.publish, serial_number="sim00002")
    assert await set_up(hass, config_entry) is ConfigEntryState.SETUP_RETRY
    assert config_entry.error_reason_translation_key == "other_openwb"


def assert_reauth(hass: HomeAssistant) -> None:
    """Check that the user is asked for a login exactly once."""
    (flow,) = hass.config_entries.flow.async_progress()
    assert flow["step_id"] == "reauth_confirm"


async def test_wrong_login(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    config_entry: MockConfigEntry,
) -> None:
    """A rejected login starts the re-authentication."""
    broker.allow_anonymous = False
    assert await set_up(hass, config_entry) is ConfigEntryState.SETUP_ERROR
    assert_reauth(hass)


async def test_login_required(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    config_entry: MockConfigEntry,
) -> None:
    """Without a login openWB says nothing about the missing rights."""
    broker.anonymous_topics = ANONYMOUS_TOPICS
    broker.publish("openWB/system/security/user_management_active", "true")
    assert await set_up(hass, config_entry) is ConfigEntryState.SETUP_ERROR
    assert_reauth(hass)


async def test_user_management_switched_on(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """The need for a login is noticed while running."""
    broker.anonymous_topics = ANONYMOUS_TOPICS
    broker.publish("openWB/system/security/user_management_active", "true")
    await hass.async_block_till_done()
    assert loaded_entry.state is ConfigEntryState.SETUP_ERROR
    assert_reauth(hass)


async def test_login_rejected_while_running(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """A login that is rejected after a reconnect starts the re-authentication."""
    broker.lose_connections()
    broker.allow_anonymous = False
    broker.restore_connections()
    broker.restore_connections()
    await hass.async_block_till_done()
    assert_reauth(hass)


async def test_removing_entry_removes_notices(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """No notice is left for an openWB that is gone."""
    broker.certificate = OTHER_CERTIFICATE
    assert await set_up(hass, config_entry) is ConfigEntryState.SETUP_RETRY
    assert config_entry.error_reason_translation_key == "certificate_changed"
    assert len(issue_registry.issues) == 1
    await hass.config_entries.async_remove(config_entry.entry_id)
    assert not issue_registry.issues


@pytest.mark.parametrize("state", ["loaded", "retrying"])
async def test_no_secrets_in_log(
    hass: HomeAssistant,
    *,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    state: str,
) -> None:
    """Neither login nor certificate is logged, even at debug level."""
    caplog.set_level(logging.DEBUG, "custom_components.openwb2")
    broker.accounts = {USERNAME: PASSWORD}
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        data={**config_entry.data, "username": USERNAME, "password": PASSWORD},
    )
    if state == "retrying":
        broker.certificate = OTHER_CERTIFICATE
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    ours = "\n".join(
        record.getMessage() for record in caplog.records if "openwb2" in record.name
    )
    for secret in (USERNAME, PASSWORD, config_entry.data[CONF_CERTIFICATE]):
        assert secret not in ours

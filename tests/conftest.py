"""Shared fixtures."""

from collections.abc import AsyncIterator, Iterator
from unittest.mock import patch

from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.openwb2.const import (
    CONF_ADDED,
    CONF_CERTIFICATE,
    CONF_DECLINED,
    CONF_ENCRYPTION,
    CONF_PREFIX,
    DEFAULT_PREFIX,
    DOMAIN,
)
from dev.openwb import SERIAL_NUMBER, SimulatedOpenWB

from .common import ELEMENTS
from .fake import CERTIFICATE, HOST, FakeBroker, FakeConnection


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let Home Assistant load the integration in every test."""


@pytest.fixture
def broker() -> Iterator[FakeBroker]:
    """Replace the network by a fake broker."""
    broker = FakeBroker()
    package = "custom_components.openwb2"
    with (
        patch(f"{package}.AiomqttConnection", lambda s: FakeConnection(broker, s)),
        patch(
            f"{package}.config_flow.AiomqttConnection",
            lambda settings: FakeConnection(broker, settings),
        ),
        patch(
            f"{package}.config_flow.async_fetch_certificate", broker.fetch_certificate
        ),
        patch(
            f"{package}.discovery.AiomqttConnection",
            lambda settings: FakeConnection(broker, settings),
        ),
        patch(f"{package}.discovery.async_fetch_certificate", broker.fetch_certificate),
        # Nothing arrives late here, so there is no need to wait long.
        patch(f"{package}.probe.TIMEOUT", 0.2),
        patch(f"{package}.probe.QUIET", 0.05),
    ):
        yield broker


@pytest.fixture
def openwb(broker: FakeBroker) -> SimulatedOpenWB:
    """Connect a simulated openWB to the fake broker."""
    openwb = SimulatedOpenWB(broker.publish)
    broker.on_publish = openwb.write
    return openwb


@pytest.fixture
def config_entry() -> MockConfigEntry:
    """Return an entry as the setup flow creates it if everything stays ticked."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="openWB",
        unique_id=SERIAL_NUMBER,
        minor_version=2,
        options={CONF_ADDED: ELEMENTS, CONF_DECLINED: []},
        data={
            CONF_HOST: HOST,
            CONF_PORT: 8883,
            CONF_ENCRYPTION: "tls_pinned",
            CONF_PREFIX: DEFAULT_PREFIX,
            CONF_CERTIFICATE: CERTIFICATE,
        },
    )


@pytest.fixture
def all_entities_enabled() -> Iterator[None]:
    """Also enable the entities that are off by default."""
    with patch(
        "homeassistant.helpers.entity.Entity.entity_registry_enabled_default", True
    ):
        yield


@pytest.fixture
async def loaded_entry(
    hass: HomeAssistant, openwb: SimulatedOpenWB, config_entry: MockConfigEntry
) -> AsyncIterator[MockConfigEntry]:
    """Set up the entry with the simulated openWB."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    yield config_entry
    await hass.config_entries.async_unload(config_entry.entry_id)

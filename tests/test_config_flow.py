"""Test the setup flow."""

import asyncio
from typing import Any
from unittest.mock import patch

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    SOURCE_USER,
    ConfigEntry,
    ConfigFlowResult,
)
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import AbortFlow, FlowResultType
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.openwb2.config_flow import OpenWBConfigFlow
from custom_components.openwb2.const import (
    CONF_ADDED,
    CONF_ADVANCED,
    CONF_CERTIFICATE,
    CONF_DECLINED,
    CONF_DEVICES,
    CONF_ENCRYPTION,
    CONF_PREFIX,
    CONF_SEARCH_UPDATES,
    DOMAIN,
)
from dev.openwb import (
    ANONYMOUS_TOPICS,
    MAC_ADDRESS,
    SERIAL_NUMBER,
    SimulatedOpenWB,
)

from .common import ELEMENTS
from .fake import (
    CERTIFICATE,
    HOST,
    OTHER_CERTIFICATE,
    PASSWORD,
    USERNAME,
    FakeBroker,
)

LOGIN = {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}
STORED = {
    CONF_HOST: HOST,
    CONF_PORT: 8883,
    CONF_ENCRYPTION: "tls_pinned",
    CONF_PREFIX: "openWB",
    CONF_CERTIFICATE: CERTIFICATE,
}


def connection(host: str = HOST, **advanced: object) -> dict[str, Any]:
    """Return the input of the first form."""
    return {
        CONF_HOST: host,
        CONF_ADVANCED: {
            CONF_ENCRYPTION: "automatic",
            CONF_PREFIX: "openWB",
            **advanced,
        },
    }


async def start(hass: HomeAssistant) -> ConfigFlowResult:
    """Open the form for a new openWB."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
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


async def choose(
    hass: HomeAssistant, result: ConfigFlowResult, option: str
) -> ConfigFlowResult:
    """Choose an option of a menu."""
    assert result["type"] is FlowResultType.MENU
    assert option in result["menu_options"]
    return await submit(hass, result, {"next_step_id": option})


def require_login(broker: FakeBroker, openwb: SimulatedOpenWB) -> None:
    """Switch user management on, as openWB does it."""
    broker.accounts = {USERNAME: PASSWORD}
    broker.anonymous_topics = ANONYMOUS_TOPICS
    broker.publish("openWB/system/security/user_management_active", "true")


async def finish(
    hass: HomeAssistant, result: ConfigFlowResult, *, search: bool = True
) -> ConfigFlowResult:
    """Submit the last form as it is, except perhaps for the search."""
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "devices"
    assert not result["errors"]
    return await submit(hass, result, {} if search else {CONF_SEARCH_UPDATES: False})


async def assert_created(
    hass: HomeAssistant, result: ConfigFlowResult, data: dict[str, Any]
) -> ConfigEntry:
    """Finish the setup and check the new entry."""
    result = await finish(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "openWB"
    entry = result["result"]
    assert entry.data == data
    assert entry.unique_id == SERIAL_NUMBER
    return entry


@pytest.mark.usefixtures("openwb")
async def test_user(hass: HomeAssistant) -> None:
    """The address is enough if no login is needed."""
    result = await submit(hass, await start(hass), connection(f" {HOST} "))
    await assert_created(hass, result, STORED)


async def test_credentials(
    hass: HomeAssistant, broker: FakeBroker, openwb: SimulatedOpenWB
) -> None:
    """A login is asked for if openWB requires one; a wrong one can be corrected."""
    require_login(broker, openwb)
    result = await submit(hass, await start(hass), connection())
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    assert not result["errors"]

    result = await submit(hass, result, {**LOGIN, CONF_PASSWORD: "wrong"})
    assert result["step_id"] == "credentials"
    assert result["errors"] == {"base": "invalid_auth"}

    result = await submit(hass, result, LOGIN)
    await assert_created(hass, result, {**STORED, **LOGIN})


async def test_broker_without_anonymous_access(
    hass: HomeAssistant, broker: FakeBroker, openwb: SimulatedOpenWB
) -> None:
    """A broker of the user may refuse clients without a login."""
    broker.accounts = {USERNAME: PASSWORD}
    broker.allow_anonymous = False
    result = await submit(hass, await start(hass), connection())
    assert result["step_id"] == "credentials"
    assert not result["errors"]
    await assert_created(hass, await submit(hass, result, LOGIN), {**STORED, **LOGIN})


async def test_login_not_needed_at_own_broker(
    hass: HomeAssistant, broker: FakeBroker, openwb: SimulatedOpenWB
) -> None:
    """The user management of openWB says nothing about the user's own broker."""
    broker.publish("openWB/system/security/user_management_active", "true")
    del broker.retained["openWB/consumer/6/module"]
    result = await submit(hass, await start(hass), connection())
    await assert_created(hass, await choose(hass, result, "accept_missing"), STORED)


async def test_login_in_advanced_options(
    hass: HomeAssistant, broker: FakeBroker, openwb: SimulatedOpenWB
) -> None:
    """The login can be entered at once; if it is wrong, only it is asked again."""
    require_login(broker, openwb)
    result = await submit(
        hass, await start(hass), connection(**{**LOGIN, CONF_PASSWORD: "wrong"})
    )
    assert result["step_id"] == "credentials"
    assert result["errors"] == {"base": "invalid_auth"}
    await assert_created(hass, await submit(hass, result, LOGIN), {**STORED, **LOGIN})


async def test_only_unencrypted(
    hass: HomeAssistant, broker: FakeBroker, openwb: SimulatedOpenWB
) -> None:
    """A login is sent without encryption only after the user agreed."""
    require_login(broker, openwb)
    del broker.ports[8883]
    result = await submit(hass, await start(hass), connection(**LOGIN))
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "unencrypted"
    assert [login.username for login in broker.logins] == [None]

    # Back to the form, which still shows the input
    result = await choose(hass, result, "user")
    assert result["step_id"] == "user"
    assert result["data_schema"] is not None
    (host, *_others) = result["data_schema"].schema
    assert host.description == {"suggested_value": HOST}

    result = await submit(hass, result, connection(**LOGIN))
    result = await choose(hass, result, "use_unencrypted")
    assert broker.logins[-1].username == USERNAME
    await assert_created(
        hass,
        result,
        {
            CONF_HOST: HOST,
            CONF_PORT: 1883,
            CONF_ENCRYPTION: "none",
            CONF_PREFIX: "openWB",
            **LOGIN,
        },
    )


async def test_only_unencrypted_and_login_required(
    hass: HomeAssistant, broker: FakeBroker, openwb: SimulatedOpenWB
) -> None:
    """The question also comes if the broker refuses clients without a login."""
    broker.allow_anonymous = False
    del broker.ports[8883]
    result = await submit(hass, await start(hass), connection())
    assert result["step_id"] == "unencrypted"
    result = await choose(hass, result, "use_unencrypted")
    assert result["step_id"] == "credentials"


@pytest.mark.parametrize("encryption", ["tls_pinned", "tls_verified"])
async def test_no_silent_downgrade(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    encryption: str,
) -> None:
    """If the user chose encryption, port 1883 is never tried."""
    del broker.ports[8883]
    result = await submit(hass, await start(hass), connection(encryption=encryption))
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}
    assert broker.logins == []

    result = await submit(hass, result, connection(encryption="none"))
    assert result["step_id"] == "devices"


async def test_own_port_and_prefix(hass: HomeAssistant, broker: FakeBroker) -> None:
    """Port and prefix can be changed, as needed for a bridge."""
    broker.ports = {18883: True}
    SimulatedOpenWB(broker.publish, prefix="home/openwb")
    result = await submit(
        hass, await start(hass), connection(port=18883, prefix="/home/openwb/")
    )
    await assert_created(
        hass, result, {**STORED, CONF_PORT: 18883, CONF_PREFIX: "home/openwb"}
    )


@pytest.mark.parametrize("prefix", ["/", "openWB/#", "+"])
async def test_invalid_prefix(
    hass: HomeAssistant, openwb: SimulatedOpenWB, prefix: str
) -> None:
    """A prefix with wildcards would subscribe to too much."""
    result = await submit(hass, await start(hass), connection(prefix=prefix))
    assert result["errors"] == {"base": "invalid_prefix"}
    await assert_created(hass, await submit(hass, result, connection()), STORED)


@pytest.mark.usefixtures("openwb")
async def test_cannot_connect(hass: HomeAssistant, broker: FakeBroker) -> None:
    """Nothing answers at the address."""
    broker.online = False
    result = await submit(hass, await start(hass), connection())
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}
    broker.online = True
    await assert_created(hass, await submit(hass, result, connection()), STORED)


@pytest.mark.usefixtures("openwb")
async def test_unknown_error(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """An unexpected error is logged and does not end the flow."""
    with patch(
        "custom_components.openwb2.config_flow.async_probe", side_effect=RuntimeError
    ):
        result = await submit(hass, await start(hass), connection())
    assert result["errors"] == {"base": "unknown"}
    assert "Unexpected error while connecting to openWB" in caplog.text
    await assert_created(hass, await submit(hass, result, connection()), STORED)


async def test_not_openwb(hass: HomeAssistant, broker: FakeBroker) -> None:
    """The broker has none of our topics."""
    result = await submit(hass, await start(hass), connection())
    assert result["errors"] == {"base": "not_openwb"}
    SimulatedOpenWB(broker.publish)
    await assert_created(hass, await submit(hass, result, connection()), STORED)


@pytest.mark.parametrize(
    ("missing", "named"),
    [
        (["system/time"], "openWB/system/time"),
        (["system/version"], "openWB/system/version"),
        (["counter/get/hierarchy"], "openWB/counter/get/hierarchy"),
        (
            ["system/serial_number", "system/mac_address"],
            "openWB/system/serial_number, openWB/system/mac_address",
        ),
    ],
)
async def test_missing_topics(
    hass: HomeAssistant, broker: FakeBroker, missing: list[str], named: str
) -> None:
    """Required topics that do not arrive are named."""
    SimulatedOpenWB(broker.publish, missing=missing)
    result = await submit(hass, await start(hass), connection())
    assert result["errors"] == {"base": "missing_topics"}
    assert result["description_placeholders"] == {"topics": named}
    SimulatedOpenWB(broker.publish)
    await assert_created(hass, await submit(hass, result, connection()), STORED)


@pytest.mark.parametrize("version", ["2.3.9", "1.9.303", "nonsense"])
async def test_unsupported_version(
    hass: HomeAssistant, broker: FakeBroker, version: str
) -> None:
    """Setup stops for versions that are too old."""
    SimulatedOpenWB(broker.publish, version=version)
    result = await submit(hass, await start(hass), connection())
    assert result["errors"] == {"base": "unsupported_version"}
    assert result["description_placeholders"] == {"version": version, "minimum": "2.4"}
    SimulatedOpenWB(broker.publish, version="2.5.0-Beta.1")
    await assert_created(hass, await submit(hass, result, connection()), STORED)


async def test_identity(hass: HomeAssistant, broker: FakeBroker) -> None:
    """Without a serial number the MAC address is used, without both nothing."""
    SimulatedOpenWB(broker.publish, serial_number=None, mac_address="unknown")
    result = await submit(hass, await start(hass), connection())
    assert result["errors"] == {"base": "no_identity"}

    SimulatedOpenWB(broker.publish, serial_number=None)
    result = await finish(hass, await submit(hass, result, connection()))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == MAC_ADDRESS

    # It stays the same openWB when it reports a serial number later.
    SimulatedOpenWB(broker.publish)
    result = await submit(hass, await start(hass), connection())
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_already_configured(
    hass: HomeAssistant, openwb: SimulatedOpenWB, config_entry: MockConfigEntry
) -> None:
    """Each openWB can be set up only once."""
    config_entry.add_to_hass(hass)
    result = await submit(hass, await start(hass), connection())
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("language", "named"),
    [("en", "Chargepoint 2, Consumer 6"), ("de", "Ladepunkt 2, Verbraucher 6")],
)
async def test_missing_elements(
    hass: HomeAssistant, broker: FakeBroker, language: str, named: str
) -> None:
    """Elements that send nothing are named, and the user decides."""
    missing = ["chargepoint/+/config", "consumer/+/module"]
    SimulatedOpenWB(broker.publish, missing=missing)
    hass.config.language = language
    result = await submit(hass, await start(hass), connection())
    assert result["step_id"] == "missing_elements"
    assert result["description_placeholders"] == {"elements": named}

    result = await choose(hass, result, "check_again")
    assert result["step_id"] == "missing_elements"
    await assert_created(hass, await choose(hass, result, "accept_missing"), STORED)


async def test_missing_elements_solved(hass: HomeAssistant, broker: FakeBroker) -> None:
    """The user can solve the problem while the question is open."""
    SimulatedOpenWB(broker.publish, missing=["consumer/+/module"])
    result = await submit(hass, await start(hass), connection())
    SimulatedOpenWB(broker.publish)
    await assert_created(hass, await choose(hass, result, "check_again"), STORED)


# Devices and the daily search


async def change(
    hass: HomeAssistant, entry: ConfigEntry, source: str
) -> ConfigFlowResult:
    """Begin to change an entry."""
    return await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": source, "entry_id": entry.entry_id},
        data=entry.data if source == SOURCE_REAUTH else None,
    )


async def test_choose_devices(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    device_registry: dr.DeviceRegistry,
) -> None:
    """All elements are ticked. What is unticked gets no device, also after a restart."""
    openwb.rename(4, "")
    result = await submit(hass, await start(hass), connection())
    assert result["data_schema"] is not None
    devices, search = result["data_schema"].schema.items()
    labels = {o["value"]: o["label"] for o in devices[1].config["options"]}
    assert sorted(labels) == ELEMENTS
    assert labels["chargepoint_2"] == "Example chargepoint (Chargepoint)"
    assert labels["io_0"] == "Example I/O device (I/O device)"
    assert labels["inverter_4"] == "Inverter 4"
    assert result["data_schema"]({}) == {
        CONF_DEVICES: list(labels),
        CONF_SEARCH_UPDATES: True,
    }
    assert search[0] == CONF_SEARCH_UPDATES

    # This one appears while the form is open. Nobody has decided about it.
    openwb.add("bat", "New battery", parent=1)
    result = await submit(hass, result, {CONF_DEVICES: ["chargepoint_2", "vehicle_1"]})
    entry = result["result"]
    declined = sorted({*ELEMENTS} - {"chargepoint_2", "vehicle_1"})
    assert entry.options == {
        CONF_ADDED: ["chargepoint_2", "vehicle_1"],
        CONF_DECLINED: declined,
    }
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    devices_now = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    assert {device.name for device in devices_now} == {
        "openWB",
        "Example chargepoint",
        "Second car",
    }
    assert broker.published == []


async def test_setup_without_devices(hass: HomeAssistant, broker: FakeBroker) -> None:
    """An openWB without elements has only its own device, and so has one unticked."""
    openwb = SimulatedOpenWB(broker.publish)
    for topic in list(openwb.values):
        if topic.startswith(
            ("vehicle/", "system/device/", "chargepoint/", "consumer/")
        ):
            openwb._clear(topic)
    openwb.remove_io_device(0)
    openwb._set("counter/get/hierarchy", [])
    result = await submit(hass, await start(hass), connection())
    assert result["data_schema"] is not None
    assert list(result["data_schema"].schema) == [CONF_SEARCH_UPDATES]
    entry = await assert_created(hass, result, STORED)
    assert entry.options == {CONF_ADDED: [], CONF_DECLINED: []}


async def test_late_vehicles(
    hass: HomeAssistant, broker: FakeBroker, openwb: SimulatedOpenWB
) -> None:
    """Vehicles are not in the hierarchy, so the list waits for late ones."""
    flow = await start(hass)
    task = hass.async_create_task(submit(hass, flow, connection()))
    # Just some moments, much less than the flow waits for more
    await asyncio.sleep(0.02)
    assert broker.connections
    vehicle = openwb.add_vehicle("Late car")
    result = await task
    entry = await assert_created(hass, result, STORED)
    assert f"vehicle_{vehicle}" in entry.options[CONF_ADDED]


@pytest.mark.parametrize("search", [True, False])
async def test_search_for_updates(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    hass_storage: dict[str, Any],
    *,
    search: bool,
) -> None:
    """The answer is only where the switch begins. Later, the switch decides."""
    switch = "switch.openwb_search_for_updates_automatically"
    result = await submit(hass, await start(hass), connection())
    entry = (await finish(hass, result, search=search))["result"]
    assert hass.states.is_state(switch, "on" if search else "off")
    assert CONF_SEARCH_UPDATES not in {**entry.data, **entry.options}
    assert hass_storage[f"openwb2.{entry.entry_id}"]["data"]["search"] is search

    action = "turn_off" if search else "turn_on"
    await hass.services.async_call(
        "switch", action, {"entity_id": switch}, blocking=True
    )
    changed = "off" if search else "on"
    # Neither a restart nor other changes of the entry bring the first answer back.
    result = await change(hass, entry, SOURCE_RECONFIGURE)
    result = await submit(hass, result, connection())
    assert result["reason"] == "reconfigure_successful"
    assert hass.states.is_state(switch, changed)
    result = await change(hass, entry, SOURCE_REAUTH)
    broker.accounts = {USERNAME: PASSWORD}
    result = await submit(hass, result, LOGIN)
    assert result["reason"] == "reauth_successful"
    assert hass.states.is_state(switch, changed)


async def test_search_survives_a_failed_start(
    hass: HomeAssistant, broker: FakeBroker, openwb: SimulatedOpenWB
) -> None:
    """The answer waits for the first successful start, also while reconfiguring."""
    result = await submit(hass, await start(hass), connection())
    broker.online = False
    entry = (await finish(hass, result, search=False))["result"]
    assert entry.data == {**STORED, CONF_SEARCH_UPDATES: False}
    broker.online = True
    with patch(
        "custom_components.openwb2.OpenWBHub.async_start",
        side_effect=ConfigEntryNotReady,
    ):
        flow = await change(hass, entry, SOURCE_RECONFIGURE)
        await submit(hass, flow, connection())
    assert entry.data == {**STORED, CONF_SEARCH_UPDATES: False}
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.data == STORED
    assert hass.states.is_state("switch.openwb_search_for_updates_automatically", "off")


async def test_two_flows_at_once(
    hass: HomeAssistant, broker: FakeBroker, openwb: SimulatedOpenWB
) -> None:
    """The last form can stay open somewhere. The second one to finish is refused."""
    first = await submit(hass, await start(hass), connection())
    second = await submit(hass, await start(hass), connection())
    flow = hass.config_entries.flow._progress[first["flow_id"]]
    assert isinstance(flow, OpenWBConfigFlow)
    await assert_created(hass, second, STORED)
    # Home Assistant has closed the other one.
    assert first["flow_id"] not in hass.config_entries.flow._progress
    with pytest.raises(AbortFlow, match="already_configured"):
        await flow.async_step_devices({CONF_SEARCH_UPDATES: True})


# Reconfiguration


async def test_reconfigure(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    config_entry: MockConfigEntry,
) -> None:
    """Everything about the connection can be changed; the password stays."""
    broker.accounts = {USERNAME: PASSWORD}
    broker.ports = {18883: True, 8883: True}
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, data={**STORED, **LOGIN, CONF_PORT: 28883}
    )
    result = await config_entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"

    result = await submit(
        hass, result, connection(port=18883, username=USERNAME, encryption="tls_pinned")
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data == {**STORED, **LOGIN, CONF_PORT: 18883}

    # Without a user name, the login is removed.
    result = await config_entry.start_reconfigure_flow(hass)
    result = await submit(hass, result, connection())
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data == STORED


async def test_reconfigure_errors(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    config_entry: MockConfigEntry,
) -> None:
    """Errors can be corrected, and the login can be asked for."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    result = await submit(hass, result, connection("192.0.2.99"))
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": "cannot_connect"}

    require_login(broker, openwb)
    result = await submit(hass, result, connection())
    assert result["step_id"] == "credentials"
    result = await submit(hass, result, LOGIN)
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data == {**STORED, **LOGIN}


async def test_reconfigure_other_openwb(
    hass: HomeAssistant, broker: FakeBroker, config_entry: MockConfigEntry
) -> None:
    """An entry cannot be moved to another openWB."""
    SimulatedOpenWB(
        broker.publish, serial_number="sim00002", mac_address="00:00:5e:00:53:02"
    )
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    result = await submit(hass, result, connection())
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "other_openwb"
    assert config_entry.data == STORED


async def test_reconfigure_with_changed_certificate(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    config_entry: MockConfigEntry,
) -> None:
    """The login is sent only after the user trusts the new certificate."""
    broker.accounts = {USERNAME: PASSWORD}
    broker.certificate = OTHER_CERTIFICATE
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    result = await submit(hass, result, connection(**LOGIN))
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "certificate_changed"
    assert broker.logins == []

    result = await submit(hass, result, {})
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data == {
        **STORED,
        **LOGIN,
        CONF_CERTIFICATE: OTHER_CERTIFICATE,
    }


async def test_certificate_changes_during_setup(
    hass: HomeAssistant, broker: FakeBroker, openwb: SimulatedOpenWB
) -> None:
    """Even a change between two connections of the flow is noticed."""
    broker.accounts = {USERNAME: PASSWORD}
    with patch(
        "custom_components.openwb2.config_flow.async_fetch_certificate",
        return_value=OTHER_CERTIFICATE,
    ):
        result = await submit(hass, await start(hass), connection(**LOGIN))
    assert result["step_id"] == "certificate_changed"
    assert broker.logins == []
    result = await submit(hass, result, {})
    await assert_created(hass, result, {**STORED, **LOGIN})


# Re-authentication


async def test_reauth(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    config_entry: MockConfigEntry,
) -> None:
    """New credentials are checked and stored."""
    require_login(broker, openwb)
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"

    result = await submit(hass, result, {**LOGIN, CONF_PASSWORD: "wrong"})
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "invalid_auth"}

    broker.online = False
    result = await submit(hass, result, LOGIN)
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "cannot_connect"}

    broker.online = True
    result = await submit(hass, result, LOGIN)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data == {**STORED, **LOGIN}


async def test_reauth_with_changed_certificate(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    config_entry: MockConfigEntry,
) -> None:
    """A new login is not sent to a stranger either."""
    require_login(broker, openwb)
    broker.certificate = OTHER_CERTIFICATE
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reauth_flow(hass)
    result = await submit(hass, result, LOGIN)
    assert result["step_id"] == "certificate_changed"
    assert broker.logins == []
    result = await submit(hass, result, {})
    assert result["reason"] == "reauth_successful"
    assert config_entry.data[CONF_CERTIFICATE] == OTHER_CERTIFICATE

"""Test what happens if the user of openWB lacks a right."""

import asyncio
from typing import Any
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.openwb2 import updates
from custom_components.openwb2.const import DOMAIN
from dev.openwb import SimulatedOpenWB

from .common import SlowOpenWB, act, state_of
from .fake import FakeBroker
from .test_controls import FAILING

CHARGEPOINT = "Daten: Ladepunkt '…' (2) lesen und bedienen"
BATTERY = "Einstellungen: Ladeeinstellungen - Speichersteuerung"
# The role for each control in FAILING; the others are for the chargepoint.
ROLES = {
    "battery_mode": BATTERY,
    "counter_1_max_total_power": "Einstellungen: Konfiguration - Lastmanagement",
    "vehicle_0_manual_soc": "Daten: Fahrzeug '…' (0) lesen und bedienen",
    "vehicle_0_charge_template": "Einstellungen: Konfiguration - Fahrzeuge",
}
BUTTON = "button.openwb_check_for_updates_now"
SWITCH = "switch.openwb_search_for_updates_automatically"


async def load(
    hass: HomeAssistant,
    broker: FakeBroker,
    entry: MockConfigEntry,
    *,
    prefix: str = "openWB",
    user_management: bool = True,
) -> SimulatedOpenWB:
    """Set up an openWB whose broker refuses everything."""
    openwb = SimulatedOpenWB(
        broker.publish, prefix=prefix, user_management=user_management
    )
    broker.on_publish = openwb.write
    broker.refused = ["set/#"]
    broker.accounts = {"user": "password"}
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry,
        data={
            **entry.data,
            "prefix": prefix,
            "username": "user",
            "password": "password",
        },
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return openwb


async def failure(
    hass: HomeAssistant, name: str, action: str, **data: object
) -> HomeAssistantError:
    """Return the error of an action, which has to come at once."""
    with pytest.raises(HomeAssistantError) as error:
        async with asyncio.timeout(5):
            await act(hass, name, action, **data)
    return error.value


@pytest.mark.usefixtures("all_entities_enabled")
@pytest.mark.parametrize(
    ("name", "action", "data", "role"),
    [
        *((name, action, data, ROLES.get(name)) for name, action, data, _ in FAILING),
        ("battery_min_soc", "set_value", {"value": 5}, BATTERY),
        ("battery_max_soc", "set_value", {"value": 90}, BATTERY),
        ("battery_power_reserve", "set_value", {"value": 1500}, BATTERY),
        ("battery_power_reserve_active", "turn_on", {}, BATTERY),
        ("vehicle_0_update_soc", "press", {}, "Voller Zugang lesen und schreiben"),
    ],
)
async def test_every_control(
    hass: HomeAssistant,
    broker: FakeBroker,
    *,
    config_entry: MockConfigEntry,
    name: str,
    action: str,
    data: dict[str, Any],
    role: str | None,
) -> None:
    """The error names the role, comes at once and changes nothing."""
    await load(hass, broker, config_entry)
    before = state_of(hass, name)
    error = await failure(hass, name, action, **data)
    assert error.translation_key == "not_authorized"
    assert error.translation_placeholders == {"role": role or CHARGEPOINT}
    assert f'"{role or CHARGEPOINT}"' in str(error)
    assert broker.published == []
    if action != "press":
        assert state_of(hass, name) == before

    # With the right, the next attempt works.
    broker.refused = ()
    await act(hass, name, action, **data)
    assert len(broker.published) == 1


async def press_search(hass: HomeAssistant) -> None:
    """Press the button that searches for updates."""
    await hass.services.async_call(
        "button", "press", {"entity_id": BUTTON}, blocking=True
    )


async def test_search(
    hass: HomeAssistant, broker: FakeBroker, config_entry: MockConfigEntry
) -> None:
    """The button does not wait two minutes for an answer that cannot come."""
    await load(hass, broker, config_entry)
    async with asyncio.timeout(5):
        with pytest.raises(HomeAssistantError) as error:
            await press_search(hass)
    assert error.value.translation_key == "not_authorized"
    assert error.value.translation_placeholders == {
        "role": "Einstellungen: System - Support"
    }


async def test_update(
    hass: HomeAssistant, broker: FakeBroker, config_entry: MockConfigEntry
) -> None:
    """The update of openWB needs another role than the search."""
    openwb = await load(hass, broker, config_entry)
    openwb._set("chargepoint/2/get/charge_state", False)
    openwb.release("2.5.0")
    openwb.fetch_versions()
    await hass.async_block_till_done()
    error = await failure(hass, "software", "install")
    assert error.translation_placeholders == {"role": "Einstellungen: System - System"}
    assert config_entry.runtime_data.updates.installing is False


@pytest.mark.parametrize(
    ("prefix", "user_management"), [("home/openWB", True), ("openWB", False)]
)
async def test_another_broker(
    hass: HomeAssistant,
    broker: FakeBroker,
    *,
    config_entry: MockConfigEntry,
    prefix: str,
    user_management: bool,
) -> None:
    """A role of openWB is only named if openWB can have refused it."""
    await load(
        hass, broker, config_entry, prefix=prefix, user_management=user_management
    )
    for name in ("chargepoint_2_lock", "chargepoint_2_time_charging"):
        action = "lock" if name.endswith("lock") else "turn_on"
        error = await failure(hass, name, action)
        assert error.translation_key == "not_authorized_broker"
        assert "bridge" in str(error)
        assert "Ladepunkt" not in str(error)


async def test_change_of_someone_else_is_not_blamed(
    hass: HomeAssistant, broker: FakeBroker, config_entry: MockConfigEntry
) -> None:
    """Who waits for a change that was sent hears nothing about a missing right."""
    openwb = await load(hass, broker, config_entry)
    broker.refused = ()
    SlowOpenWB(broker, openwb)
    name = "chargepoint_2_instant_current"
    first = asyncio.create_task(act(hass, name, "set_value", value=10))
    await asyncio.sleep(0.01)
    assert len(broker.published) == 1
    broker.refused = ["set/#"]
    error = await failure(hass, name, "set_value", value=12)
    assert error.translation_key == "not_authorized"
    with pytest.raises(HomeAssistantError) as other:
        await first
    assert other.value.translation_key == "not_confirmed"
    assert state_of(hass, name) == "16"


# The notice about the daily search


def notice(hass: HomeAssistant, entry: MockConfigEntry) -> ir.IssueEntry | None:
    """Return the notice."""
    return ir.async_get(hass).async_get_issue(
        DOMAIN, f"search_refused_{entry.entry_id}"
    )


async def refuse_search(
    hass: HomeAssistant,
    broker: FakeBroker,
    entry: MockConfigEntry,
    **options: Any,  # noqa: ANN401 - passed on
) -> SimulatedOpenWB:
    """Let the daily search fail."""
    openwb = await load(hass, broker, entry, **options)
    assert notice(hass, entry) is None
    await entry.runtime_data.updates._async_search_quietly()
    return openwb


async def test_one_notice(
    hass: HomeAssistant,
    broker: FakeBroker,
    config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """There is one notice, however often the search is refused."""
    await refuse_search(hass, broker, config_entry)
    await config_entry.runtime_data.updates._async_search_quietly()
    (issue,) = issue_registry.issues.values()
    assert issue is notice(hass, config_entry)
    assert issue.translation_key == "search_not_authorized"
    assert issue.translation_placeholders == {"role": "Einstellungen: System - Support"}
    assert issue.is_persistent
    assert not [
        record
        for record in caplog.records
        if record.name.startswith("custom_components.openwb2")
        and record.levelname != "DEBUG"
    ]


async def test_notice_behind_a_bridge(
    hass: HomeAssistant, broker: FakeBroker, config_entry: MockConfigEntry
) -> None:
    """It is about the user's own broker, so openWB's areas do not remove it."""
    openwb = await refuse_search(hass, broker, config_entry, prefix="home/openWB")
    issue = notice(hass, config_entry)
    assert issue is not None
    assert issue.translation_key == "search_not_authorized_broker"
    openwb._set("system/security/access/Support", True)
    await hass.async_block_till_done()
    assert notice(hass, config_entry) is not None


@pytest.mark.parametrize("area", ["Support", "SystemConfiguration"])
async def test_right_removes_notice(
    hass: HomeAssistant,
    broker: FakeBroker,
    config_entry: MockConfigEntry,
    area: str,
) -> None:
    """It disappears as soon as openWB tells that the user has the right."""
    openwb = await refuse_search(hass, broker, config_entry)
    for topic, value in (
        ("VehicleConfiguration", True),
        ("SomethingElse", True),
        (area, False),
        (area, "text"),
    ):
        openwb._set(f"system/security/access/{topic}", value)
    await hass.async_block_till_done()
    assert notice(hass, config_entry) is not None
    openwb._set(f"system/security/access/{area}", True)
    await hass.async_block_till_done()
    assert notice(hass, config_entry) is None


async def test_search_removes_notice(
    hass: HomeAssistant, broker: FakeBroker, config_entry: MockConfigEntry
) -> None:
    """An accepted search shows that the right exists."""
    await refuse_search(hass, broker, config_entry)
    broker.refused = ()
    await press_search(hass)
    assert notice(hass, config_entry) is None


async def test_switch_removes_notice(
    hass: HomeAssistant, broker: FakeBroker, config_entry: MockConfigEntry
) -> None:
    """Without the daily search, there is nothing to complain about."""
    await refuse_search(hass, broker, config_entry)
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": SWITCH}, blocking=True
    )
    assert notice(hass, config_entry) is None
    # The button tells it directly.
    with pytest.raises(HomeAssistantError):
        await press_search(hass)
    assert notice(hass, config_entry) is None


async def test_removed_entry_removes_notice(
    hass: HomeAssistant, broker: FakeBroker, config_entry: MockConfigEntry
) -> None:
    """Nothing is left of a deleted entry."""
    await refuse_search(hass, broker, config_entry)
    await hass.config_entries.async_remove(config_entry.entry_id)
    assert notice(hass, config_entry) is None


async def test_no_notice_without_certainty(
    hass: HomeAssistant,
    broker: FakeBroker,
    config_entry: MockConfigEntry,
) -> None:
    """No answer can have many reasons."""
    await load(hass, broker, config_entry)
    broker.refused = ()
    broker.on_publish = lambda topic, payload: None
    with patch.object(updates, "SEARCH_TIMEOUT", 0.05):
        await config_entry.runtime_data.updates._async_search_quietly()
    assert config_entry.runtime_data.updates.last_search["result"] == (
        "search_not_confirmed"
    )
    assert notice(hass, config_entry) is None

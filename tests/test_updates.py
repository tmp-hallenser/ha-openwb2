"""Test searching for updates of openWB and installing them."""

import asyncio
from collections.abc import Iterator
from datetime import timedelta
import json
import logging
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.update import UpdateEntityFeature
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError, ServiceNotSupported
from homeassistant.helpers import issue_registry as ir
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.typing import WebSocketGenerator

from custom_components.openwb2 import updates
from custom_components.openwb2.connection import CannotConnectError
from custom_components.openwb2.const import DOMAIN
from custom_components.openwb2.update import CHARGING as CHARGING_TEXT, UNTESTED
from dev.openwb import SimulatedOpenWB

from .common import SlowOpenWB, act, entity_id, state_of
from .fake import FakeBroker

FETCH = "openWB/set/command/openwb2/todo/systemFetchVersions"
UPDATE = "openWB/set/command/openwb2/todo/systemUpdate"
CHARGING = "openWB/chargepoint/2/get/charge_state"
HOUR = 3600


@pytest.fixture(autouse=True)
def quick() -> Iterator[None]:
    """Do not wait long."""
    with (
        patch.object(updates, "SEARCH_TIMEOUT", 0.1),
        patch.object(updates, "START_TIMEOUT", 0.1),
        patch.object(updates, "SETTLE", 0.0),
    ):
        yield


@pytest.fixture(name="openwb")
def idle_openwb(openwb: SimulatedOpenWB) -> SimulatedOpenWB:
    """Return an openWB that charges nothing, unlike in other tests."""
    openwb.charge(2, charging=False)
    return openwb


@pytest.fixture
def ready(openwb: SimulatedOpenWB) -> SimulatedOpenWB:
    """Return an openWB that knows an update."""
    openwb.release("2.5.0")
    openwb.fetch_versions()
    return openwb


def software(hass: HomeAssistant) -> State:
    """Return the state of the update entity."""
    state = hass.states.get(entity_id(hass, "software") or "")
    assert state is not None
    return state


def shown(hass: HomeAssistant) -> tuple[str, object, object]:
    """Return the state, the installed and the latest version."""
    state = software(hass)
    attributes = state.attributes
    return state.state, attributes["installed_version"], attributes["latest_version"]


def sent(broker: FakeBroker, topic: str) -> int:
    """Return how often a command was sent."""
    return sum(1 for found, _ in broker.published if found == topic)


async def settle(hass: HomeAssistant) -> None:
    """Let the tasks run that nobody waits for, while the clock is stopped."""
    for _ in range(20):
        await asyncio.sleep(0)
    await hass.async_block_till_done()


async def go_on() -> None:
    """Let everything go on while an installation is running.

    Home Assistant itself would wait for the end of the action.
    """
    for _ in range(5):
        await asyncio.sleep(0.01)


async def install(hass: HomeAssistant) -> asyncio.Task[State | None]:
    """Start the installation without waiting for its end."""
    task = asyncio.create_task(act(hass, "software", "install"))
    await go_on()
    return task


async def refused(hass: HomeAssistant) -> str | None:
    """Return why an installation is refused, at once and not after waiting."""
    with pytest.raises(HomeAssistantError) as error:
        async with asyncio.timeout(5):
            await act(hass, "software", "install")
    return error.value.translation_key


# What is shown


async def test_versions(
    hass: HomeAssistant, openwb: SimulatedOpenWB, loaded_entry: MockConfigEntry
) -> None:
    """A new version appears once openWB has found it."""
    assert shown(hass) == (STATE_OFF, "2.4.0", "2.4.0")
    openwb.release("2.4.0-Patch.1")
    openwb.release("2.10.0")
    await hass.async_block_till_done()
    assert shown(hass) == (STATE_OFF, "2.4.0", "2.4.0")
    openwb.fetch_versions()
    await hass.async_block_till_done()
    assert shown(hass) == (STATE_ON, "2.4.0", "2.10.0")
    assert software(hass).attributes["in_progress"] is False
    assert "release_url" not in software(hass).attributes or (
        software(hass).attributes["release_url"] is None
    )


async def test_beta(
    hass: HomeAssistant, openwb: SimulatedOpenWB, loaded_entry: MockConfigEntry
) -> None:
    """Betas count only for those who chose this channel."""
    openwb.release("2.5.0-RC.1")
    openwb.fetch_versions()
    await hass.async_block_till_done()
    # The number of the newest release belongs to the installed version.
    assert shown(hass) == (STATE_ON, "2.4.0", "2026-11-02 12:00:00")
    openwb._set("system/current_branch", "Beta")
    await hass.async_block_till_done()
    assert shown(hass) == (STATE_ON, "2.4.0", "2.5.0-RC.1")


async def test_only_commits(
    hass: HomeAssistant, openwb: SimulatedOpenWB, loaded_entry: MockConfigEntry
) -> None:
    """Without a number, the date of the newest commit is shown."""
    openwb.release("2.5.0")
    openwb.fetch_versions()
    openwb._set("system/current_branch", "master")
    await hass.async_block_till_done()
    assert shown(hass) == (STATE_ON, "2.4.0", "2026-11-02 12:00:00")
    openwb._set("system/current_branch", "Release")
    await hass.async_block_till_done()
    assert shown(hass) == (STATE_ON, "2.4.0", "2.5.0")
    contents: list[object] = [None, [], {}, {"Release": 1}, {"Release": {"tags": []}}]
    for unusable in contents:
        openwb._set("system/available_branches", unusable)
        await hass.async_block_till_done()
        assert shown(hass) == (STATE_ON, "2.4.0", "2026-11-02 12:00:00")
    # The list is from another search than the commit.
    old = {"commit": "2026-11-01 12:00:00 +0100 [001abcdef]", "tags": {"2.6.0": ""}}
    openwb._set("system/available_branches", {"Release": old})
    await hass.async_block_till_done()
    assert shown(hass) == (STATE_ON, "2.4.0", "2026-11-02 12:00:00")


async def test_no_way_back(
    hass: HomeAssistant, openwb: SimulatedOpenWB, loaded_entry: MockConfigEntry
) -> None:
    """Whoever has a newer version than the channel gets no older one offered."""
    openwb._set("system/version", "2.5.0-Beta.1")
    openwb._set("system/current_commit", "2026-12-24 12:00:00 +0100 [fff123456]")
    await hass.async_block_till_done()
    assert shown(hass) == (STATE_OFF, "2.5.0-Beta.1", "2.5.0-Beta.1")


@pytest.mark.parametrize("branch", ["Release", "master"])
async def test_no_way_back_without_versions(
    hass: HomeAssistant,
    broker: FakeBroker,
    ready: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    branch: str,
) -> None:
    """If the user may not read the list, an older commit is no update either.

    This happens after changing from a development branch to a release.
    """
    ready._set("system/available_branches", None)
    ready._set("system/current_branch", branch)
    # Later by the clock on the wall, but earlier in fact
    ready._set("system/current_branch_commit", "2026-12-02 12:30:00 +0200 [aaaabbbb]")
    ready._set("system/current_commit", "2026-12-02 12:00:00 +0100 [ccccdddd]")
    await hass.async_block_till_done()
    assert shown(hass) == (STATE_OFF, "2.4.0", "2.4.0")
    # Home Assistant itself refuses it.
    assert await refused(hass) == "no_update_available"
    assert sent(broker, UPDATE) == 0


@pytest.mark.parametrize("payload", ["", "null", '""', "5", '"unknown"'])
async def test_unknown_commit(
    hass: HomeAssistant, broker: FakeBroker, loaded_entry: MockConfigEntry, payload: str
) -> None:
    """Nobody claims that openWB is up to date without knowing it."""
    broker.publish("openWB/system/current_branch_commit", payload)
    await hass.async_block_till_done()
    assert shown(hass) == (STATE_UNKNOWN, "2.4.0", None)
    # Home Assistant itself refuses to install nothing.
    with pytest.raises(HomeAssistantError):
        await act(hass, "software", "install")
    assert sent(broker, UPDATE) == 0


@pytest.mark.parametrize("language", ["en", "de"])
@pytest.mark.parametrize("version", ["2.4.0-Patch.1", "2.5.0", "2.5.0-Beta.1"])
async def test_release_notes(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    *,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    language: str,
    version: str,
) -> None:
    """The dialog tells what to do before, and whether the version was tested."""
    hass.config.language = language
    openwb.release(version)
    openwb.fetch_versions()
    await hass.async_block_till_done()
    client = await hass_ws_client()
    await client.send_json_auto_id(
        {"type": "update/release_notes", "entity_id": entity_id(hass, "software")}
    )
    text = (await client.receive_json())["result"]
    assert CHARGING_TEXT[language] not in text
    assert {"en": "backup", "de": "Sicherung"}[language] in text
    # A beta on the release channel has only a date, so nobody knows.
    untested = UNTESTED[language].format(tested="2.4")
    assert (untested in text) is (version != "2.4.0-Patch.1")


# Searching


async def test_button(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """The button lets openWB look, and ends when it has answered."""
    openwb.release("2.5.0")
    await act(hass, "search_updates", "press")
    assert broker.published == [
        (FETCH, '{"command": "systemFetchVersions", "data": {}}')
    ]
    assert shown(hass) == (STATE_ON, "2.4.0", "2.5.0")
    result = loaded_entry.runtime_data.updates.last_search
    assert result is not None
    assert result["result"] == "ok"


async def search_error(hass: HomeAssistant) -> str | None:
    """Return why a search failed."""
    with pytest.raises(HomeAssistantError) as error:
        await act(hass, "search_updates", "press")
    return error.value.translation_key


async def test_button_without_answer(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """It fails if openWB does not answer, and does not disturb an update."""
    broker.on_publish = lambda topic, payload: None
    assert await search_error(hass) == "search_not_confirmed"
    openwb._set("system/update_in_progress", True)
    assert await search_error(hass) == "update_running"
    assert sent(broker, FETCH) == 1
    connection = loaded_entry.runtime_data.connection
    openwb._set("system/update_in_progress", False)
    with patch.object(type(connection), "_publish", side_effect=CannotConnectError):
        assert await search_error(hass) == "connection_lost"


async def wait(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    openwb: SimulatedOpenWB,
    h: float,
) -> None:
    """Let hours pass while openWB runs."""
    freezer.tick(timedelta(hours=h))
    openwb.tick()
    async_fire_time_changed(hass)
    openwb.tick()
    await settle(hass)


async def test_search_every_day(
    hass: HomeAssistant,
    *,
    freezer: FrozenDateTimeFactory,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """The first search is within a day, and then there is one every day."""
    planned = []
    with patch.object(updates, "_between", side_effect=max) as between:
        await wait(hass, freezer, openwb, 24.5)
        assert sent(broker, FETCH) == 1
        planned.append(between.call_args.args[0])
        await wait(hass, freezer, openwb, 27)
        assert sent(broker, FETCH) == 1
        await wait(hass, freezer, openwb, 1.5)
        assert sent(broker, FETCH) == 2
    assert planned == [(20 * HOUR, 28 * HOUR)]


async def test_restarts_do_not_matter(
    hass: HomeAssistant,
    *,
    freezer: FrozenDateTimeFactory,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """A restart neither searches nor puts off the search."""
    data = loaded_entry.runtime_data.updates._data
    planned = data["next_search"]
    for _ in range(3):
        assert await hass.config_entries.async_reload(loaded_entry.entry_id)
        await settle(hass)
        data = loaded_entry.runtime_data.updates._data
        assert data["next_search"] == planned
    assert sent(broker, FETCH) == 0

    # It was due while Home Assistant was off. It takes place soon, and once.
    assert await hass.config_entries.async_unload(loaded_entry.entry_id)
    freezer.tick(timedelta(hours=40))
    openwb.tick()
    assert await hass.config_entries.async_setup(loaded_entry.entry_id)
    await settle(hass)
    assert sent(broker, FETCH) == 0
    await wait(hass, freezer, openwb, 0.2)
    assert sent(broker, FETCH) == 1
    assert await hass.config_entries.async_reload(loaded_entry.entry_id)
    await wait(hass, freezer, openwb, 0.2)
    assert sent(broker, FETCH) == 1


async def test_search_waits_for_openwb(
    hass: HomeAssistant,
    *,
    freezer: FrozenDateTimeFactory,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """Without openWB there is no search, but one soon after it is back."""
    broker.lose_connections()
    freezer.tick(timedelta(hours=25))
    async_fire_time_changed(hass)
    await settle(hass)
    assert sent(broker, FETCH) == 0
    openwb.tick()
    broker.restore_connections()
    await settle(hass)
    assert sent(broker, FETCH) == 1


async def test_switch(
    hass: HomeAssistant,
    *,
    freezer: FrozenDateTimeFactory,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """The daily search can be turned off, also for the time after a restart."""
    switch = "switch.openwb_search_for_updates_automatically"
    assert hass.states.is_state(switch, STATE_ON)
    for action, state in (("turn_off", STATE_OFF), ("turn_off", STATE_OFF)):
        await hass.services.async_call(
            "switch", action, {"entity_id": switch}, blocking=True
        )
        assert hass.states.is_state(switch, state)
    assert await hass.config_entries.async_reload(loaded_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.is_state(switch, STATE_OFF)
    await wait(hass, freezer, openwb, 30)
    assert sent(broker, FETCH) == 0

    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": switch}, blocking=True
    )
    assert hass.states.is_state(switch, STATE_ON)
    await wait(hass, freezer, openwb, 24.5)
    assert sent(broker, FETCH) == 1


async def test_daily_failure_is_quiet(
    hass: HomeAssistant,
    *,
    freezer: FrozenDateTimeFactory,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Nobody reads the same error in the log every day."""
    broker.on_publish = lambda topic, payload: None
    caplog.set_level(logging.INFO, "custom_components.openwb2")
    caplog.clear()
    await wait(hass, freezer, openwb, 24.5)
    await wait(hass, freezer, openwb, 0.01)
    result = loaded_entry.runtime_data.updates.last_search
    assert result is not None
    assert result["result"] == "search_not_confirmed"
    assert [r for r in caplog.records if r.name.startswith("custom_components")] == []


# While a vehicle charges


async def test_search_while_charging(
    hass: HomeAssistant,
    *,
    freezer: FrozenDateTimeFactory,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """Searching is always possible: with the button and every day."""
    openwb.charge(2, charging=True)
    await act(hass, "search_updates", "press")
    assert sent(broker, FETCH) == 1
    result = loaded_entry.runtime_data.updates.last_search
    assert result is not None
    assert result["result"] == "ok"
    await wait(hass, freezer, openwb, 28.5)
    assert sent(broker, FETCH) == 2


async def test_held_back_while_charging(
    hass: HomeAssistant, openwb: SimulatedOpenWB, loaded_entry: MockConfigEntry
) -> None:
    """An update found while charging is shown when nothing charges any more."""
    hub = loaded_entry.runtime_data
    other = openwb.add("cp", "Second chargepoint", parent=1)
    openwb.charge(2, charging=True)
    openwb.release("2.5.0")
    await act(hass, "search_updates", "press")
    assert shown(hass) == (STATE_OFF, "2.4.0", "2.4.0")
    assert hub.updates.held_back
    # The other one still charges.
    openwb.charge(2, charging=False)
    await hass.async_block_till_done()
    assert shown(hass) == (STATE_OFF, "2.4.0", "2.4.0")
    openwb.charge(other, charging=False)
    await hass.async_block_till_done()
    assert shown(hass) == (STATE_ON, "2.4.0", "2.5.0")
    assert not hub.updates.held_back


async def test_announced_update_stays(
    hass: HomeAssistant,
    broker: FakeBroker,
    ready: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """Charging hides nothing that was shown, also after a restart or a new search."""
    states: list[str] = []
    hass.bus.async_listen(
        "state_changed",
        lambda event: (
            states.append(event.data["new_state"].state)
            if event.data["entity_id"] == entity_id(hass, "software")
            else None
        ),
    )
    ready.charge(2, charging=True)
    await hass.async_block_till_done()
    ready.charge(2, charging=False)
    await hass.async_block_till_done()
    ready.charge(2, charging=True)
    await hass.async_block_till_done()
    assert set(states) == {STATE_ON}

    # Something even newer has to wait, but does not hide what was there.
    ready.release("2.5.1")
    ready.fetch_versions()
    await hass.async_block_till_done()
    assert shown(hass) == (STATE_ON, "2.4.0", "2.5.0")
    assert await hass.config_entries.async_reload(loaded_entry.entry_id)
    await hass.async_block_till_done()
    assert shown(hass) == (STATE_ON, "2.4.0", "2.5.0")
    ready.charge(2, charging=False)
    await hass.async_block_till_done()
    assert shown(hass) == (STATE_ON, "2.4.0", "2.5.1")

    # Another version was installed in openWB itself. The announcement is void.
    ready.charge(2, charging=True)
    ready._set("system/version", "2.4.9")
    ready._set("system/current_commit", "2026-11-01 12:00:00 +0100 [777abcdef]")
    await hass.async_block_till_done()
    assert shown(hass) == (STATE_OFF, "2.4.9", "2.4.9")


async def test_first_wait_for_charge_states(
    hass: HomeAssistant,
    *,
    freezer: FrozenDateTimeFactory,
    broker: FakeBroker,
    ready: SimulatedOpenWB,
    config_entry: MockConfigEntry,
) -> None:
    """After a start nothing new is shown before it is known that nothing charges.

    A chargepoint that never says so delays it only for some minutes.
    """
    broker.publish(CHARGING, "")
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert shown(hass) == (STATE_OFF, "2.4.0", "2.4.0")

    async def pass_time(seconds: int) -> None:
        for _ in range(0, seconds, 30):
            freezer.tick(timedelta(seconds=30))
            ready.tick()
            async_fire_time_changed(hass)
            await hass.async_block_till_done()

    await pass_time(240)
    assert shown(hass) == (STATE_OFF, "2.4.0", "2.4.0")
    # A new connection starts from the beginning.
    broker.lose_connections()
    broker.restore_connections()
    await hass.async_block_till_done()
    await pass_time(240)
    assert shown(hass) == (STATE_OFF, "2.4.0", "2.4.0")
    await pass_time(90)
    assert shown(hass) == (STATE_ON, "2.4.0", "2.5.0")
    # Installing needs certainty.
    assert await refused(hass) == "charging_unknown"
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_charge_state_arrives_late(
    hass: HomeAssistant,
    broker: FakeBroker,
    ready: SimulatedOpenWB,
    config_entry: MockConfigEntry,
) -> None:
    """As soon as all have said that they do not charge, nothing has to wait."""
    broker.publish(CHARGING, "")
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    ready.charge(2, charging=False)
    await hass.async_block_till_done()
    assert shown(hass) == (STATE_ON, "2.4.0", "2.5.0")
    await hass.config_entries.async_unload(config_entry.entry_id)


@pytest.mark.parametrize("language", ["en", "de"])
async def test_no_button_while_charging(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    *,
    broker: FakeBroker,
    ready: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    language: str,
) -> None:
    """While a vehicle charges, installing is not offered, and the dialog says why."""
    hass.config.language = language

    def installable() -> bool:
        features = software(hass).attributes["supported_features"]
        return bool(features & UpdateEntityFeature.INSTALL)

    assert installable()
    assert software(hass).attributes["release_summary"] is None
    ready.charge(2, charging=True)
    await hass.async_block_till_done()
    assert not installable()
    assert software(hass).state == STATE_ON
    text = CHARGING_TEXT[language]
    assert len(text) <= 255
    assert software(hass).attributes["release_summary"] == text
    client = await hass_ws_client()
    await client.send_json_auto_id(
        {"type": "update/release_notes", "entity_id": entity_id(hass, "software")}
    )
    assert text in (await client.receive_json())["result"]
    with pytest.raises(ServiceNotSupported):
        await act(hass, "software", "install")

    ready.charge(2, charging=False)
    await hass.async_block_till_done()
    assert installable()
    assert software(hass).attributes["release_summary"] is None
    assert sent(broker, UPDATE) == 0


async def test_chargepoint_without_a_device_counts(
    hass: HomeAssistant,
    broker: FakeBroker,
    ready: SimulatedOpenWB,
    config_entry: MockConfigEntry,
) -> None:
    """A vehicle that charges matters, whatever the user wants to see."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, options={"added": [], "declined": ["chargepoint_2"]}
    )
    ready.charge(2, charging=True)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert entity_id(hass, "chargepoint_2_charging") is None
    assert shown(hass) == (STATE_OFF, "2.4.0", "2.4.0")
    ready.charge(2, charging=False)
    await hass.async_block_till_done()
    assert shown(hass) == (STATE_ON, "2.4.0", "2.5.0")
    ready.charge(2, charging=True)
    await hass.async_block_till_done()
    with pytest.raises(ServiceNotSupported):
        await act(hass, "software", "install")
    # Not even the fact is known.
    broker.publish(CHARGING, "")
    await hass.async_block_till_done()
    assert await refused(hass) == "charging_unknown"
    assert sent(broker, UPDATE) == 0
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_charging_begins_at_the_last_moment(
    hass: HomeAssistant,
    broker: FakeBroker,
    ready: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """It is checked again right before the command is sent."""
    store = loaded_entry.runtime_data.updates._store
    save = store.async_save

    async def save_slowly(data: Any) -> None:  # noqa: ANN401 - passed on
        await save(data)
        ready.charge(2, charging=True)

    with patch.object(store, "async_save", save_slowly):
        assert await refused(hass) == "vehicle_charging"
    assert sent(broker, UPDATE) == 0
    assert software(hass).attributes["in_progress"] is False
    # The user got the error already.
    assert issue_registry.issues == {}


# Installing


async def test_install(
    hass: HomeAssistant,
    *,
    broker: FakeBroker,
    ready: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The action ends when openWB is back with the new version."""
    caplog.set_level(logging.INFO, "custom_components.openwb2")
    caplog.clear()
    task = await install(hass)
    assert broker.published == [(UPDATE, '{"command": "systemUpdate", "data": {}}')]
    assert shown(hass) == (STATE_ON, "2.4.0", "2.5.0")
    assert software(hass).attributes["in_progress"] is True

    ready.begin_restart()
    broker.lose_connections()
    await go_on()
    # Only this entity knows what is going on.
    assert shown(hass) == (STATE_ON, "2.4.0", "2.5.0")
    assert state_of(hass, "battery_5_soc") == STATE_UNAVAILABLE
    assert not task.done()

    # The broker is back earlier than openWB.
    broker.restore_connections()
    await go_on()
    assert not task.done()
    ready.finish_restart()
    ready.tick()
    await task
    assert shown(hass) == (STATE_OFF, "2.5.0", "2.5.0")
    assert software(hass).attributes["in_progress"] is False
    ours = [r for r in caplog.records if r.name.startswith("custom_components")]
    assert [r for r in ours if r.levelno > logging.INFO] == []
    assert loaded_entry.runtime_data.updates.last_installation["result"] == "ok"


async def test_even_newer_version(
    hass: HomeAssistant, ready: SimulatedOpenWB, loaded_entry: MockConfigEntry
) -> None:
    """OpenWB installs what is newest then, not what was newest at the search."""
    task = await install(hass)
    ready.release("2.5.1")
    ready.begin_restart()
    ready.finish_restart()
    await task
    assert shown(hass) == (STATE_OFF, "2.5.1", "2.5.1")


async def test_refused(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """Nothing is sent if it could do harm or makes no sense."""
    openwb.release("2.5.0")
    openwb.fetch_versions()
    for payload in ("", "null", "0"):
        broker.publish(CHARGING, payload)
        assert await refused(hass) == "charging_unknown"
    broker.publish(CHARGING, "false")

    # A chargepoint that this user may not read
    hierarchy = openwb.values["counter/get/hierarchy"]
    openwb._set(
        "counter/get/hierarchy", [*hierarchy, {"id": 9, "type": "cp", "children": []}]
    )
    assert await refused(hass) == "charging_unknown"
    broker.publish("openWB/chargepoint/9/get/charge_state", "true")
    with pytest.raises(ServiceNotSupported):
        await act(hass, "software", "install")
    with pytest.raises(HomeAssistantError) as error:
        async with asyncio.timeout(5):
            await loaded_entry.runtime_data.updates.async_install()
    assert error.value.translation_key == "vehicle_charging"
    broker.publish("openWB/counter/get/hierarchy", "null")
    broker.publish("openWB/chargepoint/9/get/charge_state", "false")
    assert await refused(hass) == "charging_unknown"
    assert sent(broker, UPDATE) == 0


async def test_refused_by_the_state(
    hass: HomeAssistant,
    broker: FakeBroker,
    ready: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """Home Assistant checks some of it too, but its state can be older."""
    hub = loaded_entry.runtime_data

    async def reason() -> str | None:
        with pytest.raises(HomeAssistantError) as error:
            await hub.updates.async_install()
        return error.value.translation_key

    ready._set("system/update_in_progress", True)
    assert software(hass).attributes["in_progress"] is True
    assert await reason() == "update_running"
    ready._set("system/update_in_progress", False)
    ready._set("system/current_commit", ready.values["system/current_branch_commit"])
    assert await reason() == "no_update"
    broker.lose_connections()
    assert await reason() == "cannot_connect"
    with pytest.raises(HomeAssistantError) as error:
        await hub.updates.async_search()
    assert error.value.translation_key == "cannot_connect"
    assert broker.published == []


async def test_not_started(
    hass: HomeAssistant,
    broker: FakeBroker,
    ready: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """Without the right to update, nothing happens."""
    broker.on_publish = lambda topic, payload: None
    assert await refused(hass) == "update_not_started"
    assert software(hass).attributes["in_progress"] is False
    assert await refused(hass) == "update_not_started"


async def test_fails(
    hass: HomeAssistant,
    ready: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """OpenWB says that nothing runs any more, but it has not restarted."""
    ready.update_fails = True
    task = await install(hass)
    ready.begin_restart()
    with pytest.raises(HomeAssistantError) as error:
        await task
    assert error.value.translation_key == "update_failed"
    assert shown(hass) == (STATE_ON, "2.4.0", "2.5.0")
    # The user got the error already.
    assert issue_registry.issues == {}


async def test_old_version_after_restart(
    hass: HomeAssistant, ready: SimulatedOpenWB, loaded_entry: MockConfigEntry
) -> None:
    """A restart alone is no success."""
    task = await install(hass)
    ready.begin_restart()
    ready._set("system/boot_done", True)
    with pytest.raises(HomeAssistantError) as error:
        await task
    assert error.value.translation_key == "update_failed"


@pytest.mark.parametrize("restarted", [False, True])
async def test_never_back(
    hass: HomeAssistant,
    broker: FakeBroker,
    ready: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    *,
    restarted: bool,
) -> None:
    """After a long time, someone has to look."""
    with patch.object(updates, "INSTALL_TIMEOUT", 0.2):
        task = await install(hass)
        if restarted:
            ready.begin_restart()
            broker.lose_connections()
        with pytest.raises(HomeAssistantError) as error:
            await task
    assert error.value.translation_key == "update_timeout"
    expected = STATE_UNAVAILABLE if restarted else STATE_ON
    assert software(hass).state == expected


async def test_connection_lost_while_sending(
    hass: HomeAssistant, ready: SimulatedOpenWB, loaded_entry: MockConfigEntry
) -> None:
    """The command may have arrived, so the outcome is what counts."""
    connection = loaded_entry.runtime_data.connection
    with patch.object(type(connection), "_publish", side_effect=CannotConnectError):
        task = await install(hass)
    ready.begin_restart()
    ready.finish_restart()
    await task
    assert shown(hass) == (STATE_OFF, "2.5.0", "2.5.0")


async def test_connection_lost_before_the_begin(
    hass: HomeAssistant,
    broker: FakeBroker,
    ready: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """Without openWB nobody knows whether it has begun, so wait for it."""
    slow = SlowOpenWB(broker, ready)
    task = await install(hass)
    broker.lose_connections()
    await asyncio.sleep(0.15)
    assert not task.done()
    slow.answer()
    ready.begin_restart()
    broker.restore_connections()
    ready.finish_restart()
    await task


async def test_bridge_leaves_out_topics(
    hass: HomeAssistant,
    broker: FakeBroker,
    ready: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """The commit alone is enough for success, but not for a failure."""
    task = await install(hass)
    broker.publish("openWB/system/boot_done", "")
    broker.publish("openWB/system/update_in_progress", "")
    await go_on()
    assert not task.done()
    ready._set("system/current_commit", "2026-11-09 12:00:00 +0100 [009abcdef]")
    await go_on()
    assert not task.done()
    ready._set("system/current_commit", ready.values["system/current_branch_commit"])
    await task


async def test_login_refused_meanwhile(
    hass: HomeAssistant,
    broker: FakeBroker,
    ready: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
) -> None:
    """During the restart, nobody is asked for a new password."""
    task = await install(hass)
    ready.begin_restart()
    broker.lose_connections()
    broker.allow_anonymous = False
    broker.restore_connections()
    await go_on()
    assert hass.config_entries.flow.async_progress() == []
    broker.allow_anonymous = True
    ready.finish_restart()
    broker.restore_connections()
    ready.tick()
    await task


# Restart of Home Assistant


async def restart(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Stop and start the integration."""
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await go_on()


async def test_restart_of_home_assistant(
    hass: HomeAssistant,
    ready: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """The installation is still known afterwards."""
    task = await install(hass)
    await restart(hass, loaded_entry)
    with pytest.raises(HomeAssistantError) as error:
        await task
    assert error.value.translation_key == "update_unwatched"
    assert shown(hass) == (STATE_ON, "2.4.0", "2.5.0")
    assert software(hass).attributes["in_progress"] is True

    ready.begin_restart()
    ready.finish_restart()
    await go_on()
    assert shown(hass) == (STATE_OFF, "2.5.0", "2.5.0")
    assert not any("update_failed" in issue for _, issue in issue_registry.issues)


async def test_finished_during_restart(
    hass: HomeAssistant, ready: SimulatedOpenWB, loaded_entry: MockConfigEntry
) -> None:
    """The update ended while nobody looked."""
    task = await install(hass)
    assert await hass.config_entries.async_unload(loaded_entry.entry_id)
    with pytest.raises(HomeAssistantError):
        await task
    ready.begin_restart()
    ready.finish_restart()
    assert await hass.config_entries.async_setup(loaded_entry.entry_id)
    await go_on()
    assert shown(hass) == (STATE_OFF, "2.5.0", "2.5.0")
    assert loaded_entry.runtime_data.updates.last_installation["result"] == "ok"


async def test_failure_after_restart(
    hass: HomeAssistant,
    ready: SimulatedOpenWB,
    loaded_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Without anyone waiting, a repair notice tells it until the next attempt."""
    issue = (DOMAIN, f"update_failed_{loaded_entry.entry_id}")
    task = await install(hass)
    await restart(hass, loaded_entry)
    with pytest.raises(HomeAssistantError):
        await task
    ready.update_fails = True
    ready.begin_restart()
    await go_on()
    assert issue in issue_registry.issues

    task = await install(hass)
    assert issue not in issue_registry.issues
    ready.update_fails = False
    ready.begin_restart()
    ready.finish_restart()
    await task


async def test_removed_entry(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    openwb: SimulatedOpenWB,
    config_entry: MockConfigEntry,
) -> None:
    """Nothing private is stored, and nothing is left afterwards."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    key = f"openwb2.{config_entry.entry_id}"
    assert set(hass_storage[key]["data"]) == {
        "search",
        "next_search",
        "last_search",
        "installation",
        "last_installation",
        "announced",
    }
    assert "Example" not in json.dumps(hass_storage[key])
    await hass.config_entries.async_remove(config_entry.entry_id)
    assert key not in hass_storage

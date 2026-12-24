"""Test the manager of the charge template (SPEC.md, section 8)."""

import asyncio
from collections.abc import Coroutine
import copy
from datetime import timedelta
import json
import logging
from typing import Any
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.openwb2.charge_template import (
    MISSING,
    PLAN,
    ChargeTemplateManager,
    TemplatePath,
    TemplateValue,
    get_in,
    is_same,
)
from custom_components.openwb2.hub import OpenWBHub
from dev.openwb import SimulatedOpenWB, charge_template

from .common import SlowOpenWB, act, state_of
from .fake import FakeBroker

MODE = ("chargemode", "selected")
CURRENT = ("chargemode", "instant_charging", "current")
PV_CURRENT = ("chargemode", "pv_charging", "min_current")
PLAN_ACTIVE = (*PLAN, "active")
TOPIC = "openWB/chargepoint/{}/set/charge_template"


@pytest.fixture
def hub(loaded_entry: MockConfigEntry) -> OpenWBHub:
    """Return the hub of the entry."""
    hub = loaded_entry.runtime_data
    assert isinstance(hub, OpenWBHub)
    return hub


@pytest.fixture
def manager(hub: OpenWBHub) -> ChargeTemplateManager:
    """Return the manager of the first chargepoint."""
    return hub.templates.async_get(2)


@pytest.fixture
def slow(
    broker: FakeBroker, openwb: SimulatedOpenWB, manager: ChargeTemplateManager
) -> SlowOpenWB:
    """Answer only when the test says so."""
    return SlowOpenWB(broker, openwb)


class Sent:
    """A change that is on its way."""

    def __init__(self, change: Coroutine[Any, Any, None]) -> None:
        """Start it."""
        self.task = asyncio.ensure_future(change)
        # Not every test looks at the result.
        self.task.add_done_callback(lambda task: task.cancelled() or task.exception())

    @property
    def result(self) -> str:
        """Return how it went."""
        if not self.task.done():
            return "waiting"
        if (error := self.task.exception()) is None:
            return "confirmed"
        assert isinstance(error, HomeAssistantError)
        return str(error.translation_key)


async def send(
    manager: ChargeTemplateManager, path: TemplatePath, value: TemplateValue
) -> Sent:
    """Send a change without waiting for the answer."""
    sent = Sent(manager.async_set({path: value}))
    await settle()
    return sent


async def settle() -> None:
    """Let everything go on that does not wait for time or for openWB."""
    for _ in range(10):
        await asyncio.sleep(0)


async def later(hass: HomeAssistant, seconds: float) -> None:
    """Let some time pass."""
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await settle()


def documents(broker: FakeBroker) -> list[Any]:
    """Return all templates sent so far."""
    return [
        json.loads(payload)
        for topic, payload in broker.published
        if topic.endswith("/set/charge_template")
    ]


def current_template(openwb: SimulatedOpenWB, chargepoint: int = 2) -> Any:  # noqa: ANN401 - JSON
    """Return what openWB has."""
    return copy.deepcopy(
        openwb.values[f"chargepoint/{chargepoint}/set/charge_template"]
    )


async def test_quick_changes_are_combined(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    manager: ChargeTemplateManager,
    slow: SlowOpenWB,
) -> None:
    """Every document contains the changes that were not confirmed yet.

    The answer to an older change neither loses nor confirms a newer one.
    """
    mode = await send(manager, MODE, "stop")
    current = await send(manager, CURRENT, 8)
    first, second = documents(broker)
    assert get_in(first, MODE) == get_in(second, MODE) == "stop"
    assert (get_in(first, CURRENT), get_in(second, CURRENT)) == (16, 8)

    slow.answer(1)
    await settle()
    assert (mode.result, current.result) == ("confirmed", "waiting")
    assert manager.get(CURRENT) == 16
    # Nothing is sent again only because an answer came.
    assert len(broker.published) == 2

    plan = await send(manager, PLAN_ACTIVE, True)
    third = documents(broker)[2]
    assert get_in(third, MODE) == "stop"
    assert get_in(third, CURRENT) == 8
    assert get_in(third, PLAN_ACTIVE) is True
    slow.answer()
    await settle()
    assert (current.result, plan.result) == ("confirmed", "confirmed")
    assert current_template(openwb) == third == manager.template


async def test_all_changes_at_once(
    broker: FakeBroker, openwb: SimulatedOpenWB, manager: ChargeTemplateManager
) -> None:
    """Many concurrent calls end with all changes in openWB."""
    changes: dict[TemplatePath, TemplateValue] = {
        MODE: "eco_charging",
        CURRENT: 10,
        PV_CURRENT: 6,
        PLAN_ACTIVE: True,
        ("time_charging", "active"): True,
    }
    slow = SlowOpenWB(broker, openwb)
    sent = [Sent(manager.async_set({path: value})) for path, value in changes.items()]
    await settle()
    for _ in changes:
        slow.answer(1)
        await settle()
    assert {change.result for change in sent} == {"confirmed"}
    for path, value in changes.items():
        assert get_in(current_template(openwb), path) == value


async def test_several_settings_in_one_document(
    broker: FakeBroker, manager: ChargeTemplateManager
) -> None:
    """Changes that belong together go out together."""
    await manager.async_set({MODE: "stop", CURRENT: 7})
    (document,) = documents(broker)
    assert (get_in(document, MODE), get_in(document, CURRENT)) == ("stop", 7)


async def test_same_setting_twice(
    hass: HomeAssistant,
    broker: FakeBroker,
    manager: ChargeTemplateManager,
    slow: SlowOpenWB,
) -> None:
    """The first caller waits for what replaced their change."""
    first = await send(manager, CURRENT, 8)
    second = await send(manager, CURRENT, 9)
    slow.answer(1)
    await settle()
    assert manager.get(CURRENT) == 8
    assert (first.result, second.result) == ("waiting", "waiting")
    third = await send(manager, PV_CURRENT, 6)
    assert get_in(documents(broker)[-1], CURRENT) == 9
    slow.answer()
    await settle()
    assert {first.result, second.result, third.result} == {"confirmed"}


async def test_there_and_back(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    manager: ChargeTemplateManager,
    slow: SlowOpenWB,
) -> None:
    """The answer to an older, equal value does not confirm the newest one."""
    changes = [await send(manager, CURRENT, value) for value in (8, 9, 8)]
    # An answer to something else, with the old value
    broker.publish(TOPIC.format(2), json.dumps(current_template(openwb)))
    slow.answer(1)
    await settle()
    assert manager.get(CURRENT) == 8
    assert {change.result for change in changes} == {"waiting"}
    slow.answer(1)
    await settle()
    assert manager.get(CURRENT) == 9
    # The next document must not bring back the 9.
    await send(manager, MODE, "stop")
    assert get_in(documents(broker)[-1], CURRENT) == 8
    slow.answer()
    await settle()
    assert {change.result for change in changes} == {"confirmed"}
    assert get_in(current_template(openwb), CURRENT) == 8


async def test_same_value_twice(
    broker: FakeBroker, manager: ChargeTemplateManager, slow: SlowOpenWB
) -> None:
    """Pressing twice is no problem."""
    changes = [await send(manager, CURRENT, 8) for _ in range(2)]
    slow.answer(1)
    await settle()
    assert {change.result for change in changes} == {"confirmed"}


async def test_nothing_to_change(
    broker: FakeBroker, manager: ChargeTemplateManager
) -> None:
    """What openWB already has is not sent again."""
    await manager.async_set({CURRENT: 16, MODE: "pv_charging"})
    assert broker.published == []


async def test_not_confirmed_in_time(
    hass: HomeAssistant,
    broker: FakeBroker,
    manager: ChargeTemplateManager,
    slow: SlowOpenWB,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A change that openWB ignores is given up and not sent again."""
    ignored = await send(manager, CURRENT, 8)
    slow.waiting.clear()
    assert ignored.result == "waiting"
    await later(hass, 9)
    assert ignored.result == "waiting"
    await later(hass, 11)
    assert ignored.result == "not_confirmed"
    (warning,) = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert warning.getMessage() == (
        "openWB did not confirm the change of chargemode.instant_charging.current "
        "at chargepoint 2 within 10 seconds"
    )
    mode = await send(manager, MODE, "stop")
    assert get_in(documents(broker)[-1], CURRENT) == 16
    slow.answer()
    await settle()
    assert mode.result == "confirmed"


async def test_only_late_changes_expire(
    hass: HomeAssistant, manager: ChargeTemplateManager, slow: SlowOpenWB
) -> None:
    """A newer value for the same setting gets its own time."""
    first = Sent(manager.async_set({CURRENT: 8, MODE: "stop"}))
    await settle()
    with patch("custom_components.openwb2.charge_template.CONFIRM_TIMEOUT", 30):
        second = await send(manager, CURRENT, 9)
    await later(hass, 15)
    assert (first.result, second.result) == ("not_confirmed", "waiting")
    slow.answer()
    await settle()
    assert second.result == "confirmed"


async def test_cancelled_caller(
    broker: FakeBroker, manager: ChargeTemplateManager, slow: SlowOpenWB
) -> None:
    """A script that is stopped does not take its change back."""
    change = await send(manager, CURRENT, 8)
    change.task.cancel()
    await settle()
    assert change.task.cancelled()
    await send(manager, MODE, "stop")
    assert get_in(documents(broker)[-1], CURRENT) == 8
    slow.answer()
    await settle()
    assert manager.get(CURRENT) == 8


async def test_change_made_in_openwb(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    manager: ChargeTemplateManager,
    slow: SlowOpenWB,
) -> None:
    """What someone else changes meanwhile is kept."""
    await send(manager, MODE, "stop")
    changed = current_template(openwb)
    changed["chargemode"]["pv_charging"]["min_current"] = 13
    broker.publish(TOPIC.format(2), json.dumps(changed))
    await send(manager, CURRENT, 8)
    document = documents(broker)[-1]
    assert get_in(document, PV_CURRENT) == 13
    assert get_in(document, MODE) == "stop"
    assert get_in(document, CURRENT) == 8


async def test_missing_setting(
    broker: FakeBroker, openwb: SimulatedOpenWB, manager: ChargeTemplateManager
) -> None:
    """Nothing is sent if one of the settings does not exist."""
    for path in (("new",), (*MODE, "x"), (*PLAN[:-1], 1, "active"), ("id", 0)):
        with pytest.raises(HomeAssistantError) as error:
            await manager.async_set({MODE: "stop", path: True})
        assert error.value.translation_key == "setting_missing"
    assert broker.published == []


async def test_setting_disappears(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    manager: ChargeTemplateManager,
    slow: SlowOpenWB,
) -> None:
    """A change of something that openWB no longer has is given up."""
    change = await send(manager, CURRENT, 8)
    template = current_template(openwb)
    del template["chargemode"]["instant_charging"]
    broker.publish(TOPIC.format(2), json.dumps(template))
    await settle()
    assert change.result == "setting_missing"


async def test_plan_deleted(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    manager: ChargeTemplateManager,
    slow: SlowOpenWB,
) -> None:
    """A change of the first plan never ends up in the one that follows it."""
    template = current_template(openwb)
    plans = template["chargemode"]["scheduled_charging"]["plans"]
    plans.append({**plans[0], "id": 7, "name": "Second plan"})
    broker.publish(TOPIC.format(2), json.dumps(template))
    plan = await send(manager, PLAN_ACTIVE, True)
    current = await send(manager, CURRENT, 8)
    del plans[0]
    broker.publish(TOPIC.format(2), json.dumps(template))
    await settle()
    assert (plan.result, current.result) == ("template_changed", "waiting")
    await send(manager, MODE, "stop")
    assert get_in(documents(broker)[-1], PLAN_ACTIVE) is False
    plans.clear()
    broker.publish(TOPIC.format(2), json.dumps(template))
    with pytest.raises(HomeAssistantError) as error:
        await manager.async_set({PLAN_ACTIVE: True})
    assert error.value.translation_key == "setting_missing"


@pytest.mark.parametrize(
    "payload",
    ["", "null", "[]", "{}", "no JSON", '{"id": "0", "chargemode": {}}', '{"id": 0}'],
)
async def test_no_usable_template(
    broker: FakeBroker,
    manager: ChargeTemplateManager,
    slow: SlowOpenWB,
    payload: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Without a template nothing is sent, not even based on the last one."""
    change = await send(manager, CURRENT, 8)
    broker.publish(TOPIC.format(2), payload)
    await settle()
    assert change.result == "template_changed"
    assert manager.template is None
    with pytest.raises(HomeAssistantError) as error:
        await manager.async_set({CURRENT: 9})
    assert error.value.translation_key == "template_missing"
    assert len(broker.published) == 1
    assert ("not usable" in caplog.text) is bool(payload)


async def test_template_never_arrived(
    hass: HomeAssistant, broker: FakeBroker, config_entry: MockConfigEntry
) -> None:
    """Behind a bridge that leaves it out, the action says so."""
    SimulatedOpenWB(broker.publish, missing=["chargepoint/+/set/charge_template"])
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert state_of(hass, "chargepoint_2_charge_mode") == "unknown"
    with pytest.raises(HomeAssistantError) as error:
        await act(hass, "chargepoint_2_charge_mode", "select_option", option="stop")
    assert error.value.translation_key == "template_missing"
    assert broker.published == []
    await hass.config_entries.async_unload(config_entry.entry_id)


# Another vehicle


async def test_vehicle_changes_while_waiting(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    manager: ChargeTemplateManager,
    slow: SlowOpenWB,
) -> None:
    """A change meant for one vehicle is not applied to the next one."""
    change = await send(manager, CURRENT, 8)
    openwb._assign_vehicle(2, 1)
    await settle()
    assert change.result == "template_changed"
    assert manager.get(("id",)) == 1
    slow.waiting.clear()
    other = await send(manager, MODE, "stop")
    document = documents(broker)[-1]
    assert document["id"] == 1
    assert get_in(document, CURRENT) == 16
    slow.answer()
    await settle()
    assert other.result == "confirmed"


def assign_only(broker: FakeBroker, openwb: SimulatedOpenWB, vehicle: int) -> None:
    """Change the vehicle, but do not send its template yet."""
    topic = "chargepoint/2/config"
    openwb._set(topic, {**openwb.values[topic], "ev": vehicle})


async def test_template_of_previous_vehicle_is_not_used(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    manager: ChargeTemplateManager,
    slow: SlowOpenWB,
) -> None:
    """Between the vehicle and its template, changes wait."""
    old = await send(manager, CURRENT, 8)
    assign_only(broker, openwb, 1)
    await settle()
    assert old.result == "template_changed"
    slow.waiting.clear()
    waiting = await send(manager, MODE, "stop")
    assert len(broker.published) == 1
    openwb._assign_vehicle(2, 1)
    await settle()
    assert documents(broker)[-1]["id"] == 1
    slow.answer()
    await settle()
    assert waiting.result == "confirmed"


async def test_late_answer_for_previous_vehicle(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    manager: ChargeTemplateManager,
    slow: SlowOpenWB,
) -> None:
    """The template of the previous vehicle does not end the waiting."""
    await send(manager, CURRENT, 8)
    slow.waiting.clear()
    late = json.dumps(current_template(openwb))
    assign_only(broker, openwb, 1)
    waiting = await send(manager, MODE, "stop")
    broker.publish(TOPIC.format(2), late)
    await settle()
    assert waiting.result == "waiting"
    assert len(broker.published) == 1
    openwb._assign_vehicle(2, 1)
    await settle()
    assert documents(broker)[-1]["id"] == 1


async def test_vehicles_with_the_same_template(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    manager: ChargeTemplateManager,
    slow: SlowOpenWB,
) -> None:
    """If no new template comes, the one that openWB has is used after a while."""
    assign_only(broker, openwb, 1)
    # Its name is of no interest.
    assign_only(broker, openwb, 1)
    waiting = await send(manager, MODE, "stop")
    await later(hass, 9)
    assert broker.published == []
    await later(hass, 11)
    assert len(broker.published) == 1
    slow.answer()
    await settle()
    assert waiting.result == "confirmed"


async def test_template_before_vehicle(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    manager: ChargeTemplateManager,
    slow: SlowOpenWB,
) -> None:
    """After an RFID scan, openWB sends the new template first."""
    template = {**current_template(openwb), "id": 1}
    broker.publish(TOPIC.format(2), json.dumps(template))
    change = await send(manager, MODE, "stop")
    assign_only(broker, openwb, 1)
    await settle()
    assert change.result == "waiting"
    assert manager.settled
    # The next vehicle has not sent its template.
    openwb.add_vehicle("Third car")
    assign_only(broker, openwb, 2)
    await settle()
    assert change.result == "template_changed"
    waiting = await send(manager, MODE, "stop")
    assert len(broker.published) == 1
    openwb._assign_vehicle(2, 2)
    await settle()
    assert documents(broker)[-1]["id"] == 2
    assert waiting.result == "waiting"


@pytest.mark.parametrize("last", [0, 2])
@pytest.mark.parametrize("template_first", [False, True])
async def test_vehicle_changes_twice(
    hass: HomeAssistant,
    *,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    manager: ChargeTemplateManager,
    slow: SlowOpenWB,
    last: int,
    template_first: bool,
) -> None:
    """A waiting change is meant for one vehicle, also if that one is gone again."""
    openwb.add_vehicle("Third car")
    assign_only(broker, openwb, 1)
    waiting = await send(manager, MODE, "stop")
    if template_first:
        # The template arrives, but the change does not get its turn in between.
        broker.publish(TOPIC.format(2), json.dumps(charge_template(1, "Second")))
    assign_only(broker, openwb, last)
    await settle()
    assert waiting.result == "template_changed"
    assert broker.published == []

    waiting = await send(manager, MODE, "stop")
    await later(hass, 9)
    assert waiting.result == "waiting"
    assert broker.published == []


async def test_late_template_of_a_vehicle_in_between(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    manager: ChargeTemplateManager,
    slow: SlowOpenWB,
) -> None:
    """A new template counts only if it is assigned to the current vehicle."""
    openwb.add_vehicle("Third car")
    assign_only(broker, openwb, 1)
    assign_only(broker, openwb, 2)
    waiting = await send(manager, MODE, "stop")
    broker.publish(TOPIC.format(2), json.dumps(charge_template(1, "Second")))
    await settle()
    assert broker.published == []
    broker.publish(TOPIC.format(2), json.dumps(charge_template(2, "Third")))
    await settle()
    assert [document["id"] for document in documents(broker)] == [2]
    slow.answer()
    await settle()
    assert waiting.result == "confirmed"


@pytest.mark.parametrize("assigned", [0, 1, None])
async def test_other_template_for_the_same_vehicle(
    hass: HomeAssistant,
    *,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    manager: ChargeTemplateManager,
    slow: SlowOpenWB,
    assigned: int | None,
) -> None:
    """If a vehicle got another template, that is not yet the one of the next vehicle.

    That is also so if both have the same one now, or if it is not known.
    """
    vehicle = openwb.add_vehicle("Third car")
    openwb.assign_template(0, 1)
    assert manager.get(("id",)) == 1
    openwb._set(f"vehicle/{vehicle}/charge_template", assigned)
    assign_only(broker, openwb, vehicle)
    waiting = await send(manager, MODE, "stop")
    await later(hass, 9)
    assert waiting.result == "waiting"
    assert broker.published == []
    # The vehicle being charged can be another one, so nothing is refused for good.
    await later(hass, 11)
    assert len(broker.published) == 1


async def test_vehicle_changes_before_sending(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    hub: OpenWBHub,
    manager: ChargeTemplateManager,
    slow: SlowOpenWB,
) -> None:
    """A change that still waits for its turn is given up, too."""
    async with hub.templates.lock:
        change = await send(manager, CURRENT, 8)
        openwb._assign_vehicle(2, 1)
    await settle()
    assert change.result == "template_changed"
    assert broker.published == []


@pytest.mark.usefixtures("loaded_entry")
async def test_script_selects_vehicle_and_mode(
    hass: HomeAssistant, broker: FakeBroker, openwb: SimulatedOpenWB
) -> None:
    """A typical script: the mode reaches the template of the new vehicle."""
    await act(hass, "chargepoint_2_vehicle", "select_option", option="Second car")
    await act(hass, "chargepoint_2_charge_mode", "select_option", option="stop")
    (document,) = documents(broker)
    assert document["id"] == 1
    assert get_in(current_template(openwb), MODE) == "stop"
    assert get_in(openwb.values["vehicle/template/charge_template/0"], MODE) != "stop"


# Another template for the same vehicle


@pytest.mark.parametrize("temporary", [True, False])
async def test_script_selects_template_and_mode(
    hass: HomeAssistant,
    *,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    manager: ChargeTemplateManager,
    temporary: bool,
) -> None:
    """The mode waits until openWB has replaced the template at the chargepoint."""
    openwb._set("general/temporary_charge_templates_active", temporary)
    openwb.slow = True
    pending = SlowOpenWB(broker, openwb)
    old = await send(manager, CURRENT, 8)
    broker.on_publish = openwb.write
    await act(
        hass,
        "vehicle_0_charge_template",
        "select_option",
        option="Example profile 1",
    )
    await settle()
    assert old.result == "template_changed"
    mode = await send(manager, MODE, "stop")
    # The answer to the old change is no sign of the new template.
    pending.answer()
    await settle()
    assert mode.result == "waiting"
    assert len(documents(broker)) == 1
    openwb.tick()
    await settle()
    assert mode.result == "confirmed"
    assert [document["id"] for document in documents(broker)] == [0, 1]
    assert get_in(documents(broker)[1], CURRENT) == 16
    stored = openwb.values["vehicle/template/charge_template/0"]
    assert get_in(stored, MODE) == "pv_charging"


async def test_expected_template_does_not_come(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    manager: ChargeTemplateManager,
) -> None:
    """Nothing is ever written into the old template."""
    openwb.slow = True
    openwb.assign_template(0, 1)
    mode = await send(manager, MODE, "stop")
    await later(hass, 19)
    assert mode.result == "waiting"
    await later(hass, 21)
    late = await send(manager, MODE, "stop")
    assert [mode.result, late.result] == ["template_changed", "template_changed"]
    assert broker.published == []
    openwb.tick()
    assert (await send(manager, MODE, "stop")).result == "confirmed"


async def test_old_template_selected_again(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    manager: ChargeTemplateManager,
) -> None:
    """Then openWB has nothing to replace."""
    openwb.slow = True
    openwb.assign_template(0, 1)
    mode = await send(manager, MODE, "stop")
    openwb.assign_template(0, 0)
    await settle()
    assert mode.result == "confirmed"
    assert [document["id"] for document in documents(broker)] == [0]


async def test_other_vehicles_do_not_matter(
    broker: FakeBroker, openwb: SimulatedOpenWB, manager: ChargeTemplateManager
) -> None:
    """Only the vehicle of the chargepoint counts, and not without a template."""
    openwb.slow = True
    openwb.assign_template(1, 0)
    assert (await send(manager, MODE, "stop")).result == "confirmed"
    broker.publish(TOPIC.format(2), "")
    openwb.assign_template(0, 1)
    assert (await send(manager, MODE, "stop")).result == "template_missing"
    openwb._set_template(2, charge_template(1, "Second"))
    assert (await send(manager, MODE, "stop")).result == "confirmed"


async def test_vehicle_changes_while_a_template_is_expected(
    broker: FakeBroker, openwb: SimulatedOpenWB, manager: ChargeTemplateManager
) -> None:
    """The template of the new vehicle counts, not the one expected before."""
    openwb.add_vehicle("Third car")
    openwb.slow = True
    openwb.assign_template(0, 1)
    waiting = await send(manager, MODE, "stop")
    openwb._assign_vehicle(2, 2)
    await settle()
    assert waiting.result == "template_changed"
    assert (await send(manager, MODE, "stop")).result == "confirmed"
    assert [document["id"] for document in documents(broker)] == [2]


async def test_no_document_while_the_template_is_chosen(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    manager: ChargeTemplateManager,
    slow: SlowOpenWB,
) -> None:
    """While openWB has not answered the choice, no template is sent."""
    choice = hass.async_create_task(
        act(
            hass,
            "vehicle_0_charge_template",
            "select_option",
            option="Example profile 1",
        )
    )
    await asyncio.sleep(0.01)
    mode = await send(manager, MODE, "stop")
    assert documents(broker) == []
    slow.answer()
    await choice
    await settle()
    # The user meant the template that was there then.
    assert mode.result == "template_changed"
    assert documents(broker) == []


# Connection


async def test_reconnect_with_pending_changes(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    manager: ChargeTemplateManager,
    slow: SlowOpenWB,
) -> None:
    """Changes end with the connection and do not come back with it."""
    change = await send(manager, CURRENT, 8)
    broker.lose_connections()
    await settle()
    assert change.result == "connection_lost"
    assert manager.template is None
    with pytest.raises(HomeAssistantError) as error:
        await manager.async_set({MODE: "stop"})
    assert error.value.translation_key == "template_missing"
    broker.restore_connections()
    await hass.async_block_till_done()
    await send(manager, MODE, "stop")
    assert get_in(documents(broker)[-1], CURRENT) == 16


async def test_reconnect_while_waiting_for_template(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    manager: ChargeTemplateManager,
    slow: SlowOpenWB,
) -> None:
    """Whoever waits for the new template does not wait for ever."""
    assign_only(broker, openwb, 1)
    waiting = await send(manager, MODE, "stop")
    broker.lose_connections()
    await settle()
    assert waiting.result == "template_missing"
    assert broker.published == []


async def test_unload_with_pending_changes(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    manager: ChargeTemplateManager,
    slow: SlowOpenWB,
) -> None:
    """Nobody is left waiting, and no timer keeps running."""
    change = await send(manager, CURRENT, 8)
    assert await hass.config_entries.async_unload(loaded_entry.entry_id)
    await settle()
    assert change.result == "connection_lost"


async def test_chargepoint_deleted(
    hass: HomeAssistant,
    openwb: SimulatedOpenWB,
    hub: OpenWBHub,
    manager: ChargeTemplateManager,
    slow: SlowOpenWB,
) -> None:
    """A deleted chargepoint leaves nothing behind."""
    change = await send(manager, CURRENT, 8)
    openwb.remove(2)
    await hass.async_block_till_done()
    assert change.result != "waiting"
    assert hub.templates.async_get(2) is not manager


# Several chargepoints


@pytest.fixture
async def second(
    hass: HomeAssistant,
    openwb: SimulatedOpenWB,
    hub: OpenWBHub,
    manager: ChargeTemplateManager,
) -> ChargeTemplateManager:
    """Add a chargepoint with the same vehicle, so with the same template."""
    chargepoint = openwb.add("cp", "Second chargepoint", parent=1)
    await hass.async_block_till_done()
    return hub.templates.async_get(chargepoint)


async def test_permanent_changes_of_two_chargepoints(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    manager: ChargeTemplateManager,
    second: ChargeTemplateManager,
) -> None:
    """If openWB copies the template to both, neither change is lost."""
    openwb._set("general/temporary_charge_templates_active", False)
    slow = SlowOpenWB(broker, openwb)
    first_change = await send(manager, CURRENT, 8)
    second_change = await send(second, MODE, "stop")
    assert get_in(documents(broker)[1], CURRENT) == 8
    slow.answer()
    await settle()
    assert (first_change.result, second_change.result) == ("confirmed", "confirmed")
    for template in (manager.template, second.template):
        assert get_in(template, CURRENT) == 8
        assert get_in(template, MODE) == "stop"


async def test_unconfirmed_permanent_change_is_forgotten_everywhere(
    hass: HomeAssistant,
    *,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    manager: ChargeTemplateManager,
    second: ChargeTemplateManager,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The other chargepoint does not go on with a change that failed."""
    openwb._set("general/temporary_charge_templates_active", False)
    slow = SlowOpenWB(broker, openwb)
    change = await send(manager, CURRENT, 8)
    slow.waiting.clear()
    await later(hass, 11)
    assert change.result == "not_confirmed"
    assert caplog.text.count("did not confirm") == 1
    await send(second, MODE, "stop")
    assert get_in(documents(broker)[-1], CURRENT) == 16


@pytest.mark.parametrize("temporary", [True, None])
async def test_temporary_changes_stay_at_their_chargepoint(
    *,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    manager: ChargeTemplateManager,
    second: ChargeTemplateManager,
    temporary: bool | None,
) -> None:
    """Otherwise, and if openWB does not say, nothing is shared."""
    openwb._set("general/temporary_charge_templates_active", temporary)
    slow = SlowOpenWB(broker, openwb)
    await send(manager, CURRENT, 8)
    await send(second, MODE, "stop")
    first, other = documents(broker)
    assert (get_in(first, CURRENT), get_in(first, MODE)) == (8, "pv_charging")
    assert (get_in(other, CURRENT), get_in(other, MODE)) == (16, "stop")
    slow.answer()


async def test_other_templates_are_not_touched(
    hass: HomeAssistant,
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    manager: ChargeTemplateManager,
    second: ChargeTemplateManager,
) -> None:
    """A permanent change reaches only those who use the same template."""
    openwb._set("general/temporary_charge_templates_active", False)
    openwb._assign_vehicle(second._chargepoint, 1)
    slow = SlowOpenWB(broker, openwb)
    await send(manager, CURRENT, 8)
    await send(second, MODE, "stop")
    assert get_in(documents(broker)[1], CURRENT) == 16
    slow.answer()


async def test_other_template_without_the_setting(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    manager: ChargeTemplateManager,
    second: ChargeTemplateManager,
) -> None:
    """A template that has not been updated yet does not get in the way."""
    openwb._set("general/temporary_charge_templates_active", False)
    template = current_template(openwb)
    del template["chargemode"]["instant_charging"]
    broker.publish(TOPIC.format(second._chargepoint), json.dumps(template))
    slow = SlowOpenWB(broker, openwb)
    await send(manager, CURRENT, 8)
    await send(second, MODE, "stop")
    assert get_in(documents(broker)[1], CURRENT) is MISSING
    slow.answer()


@pytest.mark.parametrize(
    ("first", "second", "same"),
    [
        (6, 6.0, True),
        (6, 7, False),
        (0.0002, 0.00020000000000000001, True),
        (0.0002, 0.0002000001, False),
        (0, 0.0, True),
        (0, 1e-6, False),
        (1, True, False),
        (0, False, False),
        (True, True, True),
        ("1", 1, False),
        ("stop", "stop", True),
        (MISSING, None, False),
    ],
)
def test_is_same(first: object, second: object, *, same: bool) -> None:
    """Whole and decimal numbers can be equal; true is not a number."""
    assert is_same(first, second) is same
    assert is_same(second, first) is same


async def test_other_way_of_writing_numbers(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    manager: ChargeTemplateManager,
    slow: SlowOpenWB,
) -> None:
    """The answer can contain 8.0 for 8."""
    change = await send(manager, CURRENT, 8)
    template = current_template(openwb)
    template["chargemode"]["instant_charging"]["current"] = 8.0
    broker.publish(TOPIC.format(2), json.dumps(template))
    await settle()
    assert change.result == "confirmed"

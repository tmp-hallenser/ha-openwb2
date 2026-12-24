"""Test the whole integration against a real Mosquitto in a container.

Skipped by default, because it needs Docker and the image named in
``dev/broker.py``. Run it by hand:

    OPENWB2_BROKER_TESTS=1 .venv/bin/pytest tests/test_real_broker.py
"""

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from contextlib import asynccontextmanager
import copy
from datetime import timedelta
import gc
import logging
import os
from pathlib import Path
from typing import Any
from unittest.mock import patch

from homeassistant.config_entries import SOURCE_USER, ConfigEntry, ConfigFlowResult
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, issue_registry as ir
import pytest

from custom_components.openwb2.certificate import fingerprint
from custom_components.openwb2.commands import COMMANDS
from custom_components.openwb2.connection import Message
from custom_components.openwb2.const import DOMAIN
from custom_components.openwb2.discovery import async_look_at
from custom_components.openwb2.elements import ElementKind
from custom_components.openwb2.hub import OpenWBHub
from dev.broker import HOST, Broker
from dev.openwb import (
    ANONYMOUS_TOPICS,
    MAC_ADDRESS,
    SERIAL_NUMBER,
    SimulatedOpenWB,
)
from dev.simulator import Simulator
from scripts import live_write_test
from scripts.live_write_test import FAILED, OK, Options

from .common import act, entity_id, state_of
from .fake import PASSWORD, USERNAME

pytestmark = [
    pytest.mark.skipif(
        "OPENWB2_BROKER_TESTS" not in os.environ, reason="needs Docker, see above"
    ),
    pytest.mark.usefixtures("socket_enabled"),
]

LOGIN = {"username": USERNAME, "password": PASSWORD}


@asynccontextmanager
async def sandbox(
    broker: Broker, *, user_management: bool = False, missing: Sequence[str] = ()
) -> AsyncIterator[tuple[Simulator, SimulatedOpenWB]]:
    """Run a broker with a simulated openWB."""
    with broker:
        simulator = Simulator(broker)
        openwb = SimulatedOpenWB(
            simulator.publish,
            prefix=broker.prefix,
            user_management=user_management,
            missing=missing,
        )
        async with simulator.run(openwb):
            await simulator.idle()
            yield simulator, openwb


async def until(condition: Callable[[], object], seconds: float = 30) -> None:
    """Wait for something that happens in the background."""
    async with asyncio.timeout(seconds):
        while not condition():  # noqa: ASYNC110 - there are different conditions
            await asyncio.sleep(0.05)


async def submit(
    hass: HomeAssistant, result: ConfigFlowResult, user_input: dict[str, Any]
) -> ConfigFlowResult:
    """Submit a form or choose from a menu."""
    return await hass.config_entries.flow.async_configure(result["flow_id"], user_input)


async def start(hass: HomeAssistant, **advanced: object) -> ConfigFlowResult:
    """Submit the first form."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    return await submit(
        hass,
        result,
        {
            "host": HOST,
            "advanced": {"encryption": "automatic", "prefix": "openWB", **advanced},
        },
    )


async def created(
    hass: HomeAssistant, result: ConfigFlowResult
) -> tuple[ConfigEntry, OpenWBHub]:
    """Submit the last form as it is and return the new entry and its hub."""
    assert result["step_id"] == "devices"
    result = await submit(hass, result, {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    return entry, entry.runtime_data


async def test_openwb_with_user_management(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Case A: self-signed certificate, login, restart and new certificate."""
    caplog.set_level(logging.INFO, "custom_components.openwb2")
    broker = Broker(accounts={USERNAME: PASSWORD}, anonymous_topics=ANONYMOUS_TOPICS)
    async with sandbox(broker, user_management=True) as (simulator, openwb):
        # The usual checks fail for a self-signed certificate.
        result = await start(hass, port=broker.tls_port, encryption="tls_verified")
        assert result["errors"] == {"base": "cannot_connect"}

        # Anonymous first, then a wrong and the right login
        result = await start(hass, port=broker.tls_port)
        assert result["step_id"] == "credentials"
        assert not result["errors"]
        result = await submit(hass, result, {**LOGIN, "password": "wrong"})
        assert result["errors"] == {"base": "invalid_auth"}
        entry, hub = await created(hass, await submit(hass, result, LOGIN))
        await until(lambda: hub.available and len(hub.elements) == 9)
        assert len(device_registry.devices) == 10

        # Entities show the values, and have them again after a restart.
        def shown() -> dict[str, str]:
            # A button that nobody has pressed has no state, and nothing has limited
            # the consumption yet.
            return {
                state.entity_id: state.state
                for state in hass.states.async_all()
                if state.domain != "button" and "limited_since" not in state.entity_id
            }

        def complete() -> bool:
            return not {STATE_UNKNOWN, STATE_UNAVAILABLE} & {*shown().values()}

        await until(complete)
        values = shown()
        assert values["sensor.example_battery_state_of_charge"] == "64"
        assert values["sensor.example_roof_power"] == "3200"

        # Someone who subscribes later gets the stored values, and a second
        # subscriber of the same topic gets them too.
        first: list[Message] = []
        second: list[Message] = []
        hub.connection.subscribe("bat/+/get/soc", first.append)
        await until(lambda: first)
        hub.connection.subscribe("bat/+/get/soc", second.append)
        assert [message.payload for message in second] == ["64"]

        # A command reaches openWB and is confirmed.
        locks: list[Message] = []
        hub.connection.subscribe("chargepoint/2/set/manual_lock", locks.append)
        await hub.connection.publish("set/chargepoint/2/set/manual_lock", "true")
        await until(lambda: locks and locks[-1].payload == "true")
        values["lock.example_chargepoint_charging_lock"] = "locked"

        # New and removed devices
        battery = openwb.add("bat", "New battery", parent=1)
        await until(lambda: len(hub.elements) == 10)
        openwb.remove(battery)
        await until(lambda: len(hub.elements) == 9)
        assert len(device_registry.devices) == 10

        # Restart of the broker: everything is subscribed again.
        caplog.clear()
        await asyncio.to_thread(broker.stop)
        await until(lambda: not hub.available)
        assert {*shown().values()} == {STATE_UNAVAILABLE}
        await asyncio.to_thread(broker.start)
        await until(lambda: hub.available and complete())
        assert shown() == values
        first.clear()
        openwb.add_vehicle("Car after the restart")
        await until(lambda: len(hub.elements) == 10)
        assert [record.message for record in ours(caplog)] == [
            "Connection to openWB lost, trying to restore it",
            "Connection to openWB restored",
        ]

        # A new certificate stops the connection until the user trusts it.
        broker.new_certificate()
        await asyncio.to_thread(broker.stop)
        await asyncio.to_thread(broker.start)
        await until(lambda: issue_registry.issues)
        assert not hub.connection.connected
        (issue,) = issue_registry.issues.values()
        assert issue.data is not None
        stored, seen = str(issue.data["stored"]), str(issue.data["seen"])
        assert stored == entry.data["certificate"]
        assert fingerprint(stored) != fingerprint(seen)
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, "certificate": seen}
        )
        assert await hass.config_entries.async_reload(entry.entry_id)
        assert not issue_registry.issues
        hub = entry.runtime_data
        await until(lambda: hub.available)

        # The password was changed in openWB.
        broker.set_accounts({USERNAME: "changed"})
        await asyncio.to_thread(broker.stop)
        await asyncio.to_thread(broker.start)
        await until(lambda: list(entry.async_get_active_flows(hass, {"reauth"})))
        (flow,) = entry.async_get_active_flows(hass, {"reauth"})
        result = await submit(hass, flow, {**LOGIN, "password": "changed"})
        assert result["reason"] == "reauth_successful"
        await hass.async_block_till_done()
        hub = entry.runtime_data
        await until(lambda: hub.available)

        assert not [record for record in ours(caplog) if record.levelno > logging.INFO]
        assert await hass.config_entries.async_unload(entry.entry_id)
    assert simulator.running


@pytest.fixture(autouse=True)
def no_forgotten_errors(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    """Fail if a connection was dropped instead of closed."""
    yield
    gc.collect()
    assert "never retrieved" not in caplog.text


def ours(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    """Return what the integration and its library logged."""
    return [
        record
        for record in caplog.records
        if record.name.startswith("custom_components.openwb2") or record.name == "mqtt"
    ]


async def test_controls(hass: HomeAssistant) -> None:
    """Commands reach openWB through the broker, and its answers come back."""
    broker = Broker(accounts={USERNAME: PASSWORD}, anonymous_topics=ANONYMOUS_TOPICS)
    async with sandbox(broker, user_management=True) as (_simulator, openwb):
        result = await start(hass, port=broker.tls_port)
        entry, hub = await created(hass, await submit(hass, result, LOGIN))
        await until(lambda: hub.available and len(hub.elements) == 9)
        await until(lambda: entity_id(hass, "vehicle_0_manual_soc"))
        await until(
            lambda: (
                state_of(hass, "chargepoint_2_charge_mode") == "pv_charging"
                and state_of(hass, "vehicle_0_manual_soc") == "50"
                and state_of(hass, "counter_1_max_total_power") == "11000"
            )
        )

        def template() -> Any:  # noqa: ANN401 - JSON
            return openwb.values["chargepoint/2/set/charge_template"]

        for name, action, data, state in (
            ("chargepoint_2_lock", "lock", {}, "locked"),
            ("battery_mode", "select_option", {"option": "bat_mode"}, "bat_mode"),
            ("counter_1_max_total_power", "set_value", {"value": 4200}, "4200"),
            ("chargepoint_2_charge_mode", "select_option", {"option": "stop"}, "stop"),
            ("chargepoint_2_plan_current", "set_value", {"value": 8}, "8"),
            (
                "chargepoint_2_plan_departure",
                "set_value",
                {"datetime": "2050-07-01T05:30:00+00:00"},
                "2050-07-01T05:30:00+00:00",
            ),
        ):
            after = await act(hass, name, action, **data)
            assert after is not None
            assert after.state == state, name
        # openWB confirms the entered value first and then calculates.
        await act(hass, "vehicle_0_manual_soc", "set_value", value=71)
        await until(lambda: state_of(hass, "vehicle_0_manual_soc") == "71")
        assert openwb.values["counter/1/config/max_total_power"] == 4200
        assert openwb.values["counter/1/config/max_currents"] == [16, 16, 16]
        await act(hass, "vehicle_1_update_soc", "press")
        await until(lambda: ("vehicle/1/get/force_soc_update", "true") in openwb.writes)

        await act(
            hass,
            "vehicle_1_charge_template",
            "select_option",
            option="Example profile 0",
        )
        await act(
            hass,
            "vehicle_1_charge_template",
            "select_option",
            option="Example profile 1",
        )
        await hub.updates.async_search()

        # Quick changes from different entities
        await asyncio.gather(
            act(hass, "chargepoint_2_instant_current", "set_value", value=9),
            act(hass, "chargepoint_2_eco_current", "set_value", value=11),
            act(hass, "chargepoint_2_time_charging", "turn_on"),
            act(hass, "chargepoint_2_instant_current", "set_value", value=7),
        )
        assert template()["chargemode"]["instant_charging"]["current"] == 7
        assert template()["chargemode"]["eco_charging"]["current"] == 11
        assert template()["time_charging"]["active"] is True
        assert template()["chargemode"]["selected"] == "stop"

        # Another vehicle with its own template, and a change right after it
        await act(hass, "chargepoint_2_vehicle", "select_option", option="Second car")
        await act(hass, "chargepoint_2_eco_current", "set_value", value=12)
        assert template()["id"] == 1
        assert template()["chargemode"]["eco_charging"]["current"] == 12
        assert template()["chargemode"]["instant_charging"]["current"] == 16

        # Off by default, so without their entities
        reserve = "general/chargemode_config/bat/power_reserve"
        await hub.connection.publish(f"set/{reserve}", "1500")
        await hub.connection.publish(f"set/{reserve}_active", "true")
        await until(lambda: openwb.values[f"{reserve}_active"] is True)
        assert openwb.values[reserve] == 1500

        # openWB ignores the command, for example without the right to do it.
        module = "custom_components.openwb2"
        with (
            patch.object(openwb, "write"),
            patch(f"{module}.control.CONFIRM_TIMEOUT", 1),
            patch(f"{module}.charge_template.CONFIRM_TIMEOUT", 1),
        ):
            for name, action in (
                ("chargepoint_2_lock", "unlock"),
                ("chargepoint_2_plan_active", "turn_on"),
            ):
                before = state_of(hass, name)
                with pytest.raises(HomeAssistantError) as error:
                    await act(hass, name, action)
                assert error.value.translation_key == "not_confirmed"
                assert state_of(hass, name) == before
        assert {topic for topic, _ in openwb.writes} == {
            command.topic.removeprefix("set/").replace("<id>", number)
            for command, number in zip(
                COMMANDS,
                ("2", "2", "2", "", "", "", "", "", "1", "1", "1", "0", "", ""),
                strict=True,
            )
        } - {
            "command/openwb2/todo/systemUpdate",
            "general/chargemode_config/bat/min_soc",
            "general/chargemode_config/bat/max_soc",
        }
        assert await hass.config_entries.async_unload(entry.entry_id)


async def refusal(
    hass: HomeAssistant, name: str, action: str, **data: object
) -> tuple[str | None, dict[str, str] | None]:
    """Return why a control fails, which has to be known at once."""
    with pytest.raises(HomeAssistantError) as error:
        async with asyncio.timeout(3):
            await act(hass, name, action, **data)
    return error.value.translation_key, error.value.translation_placeholders


async def test_missing_rights(hass: HomeAssistant) -> None:
    """The plugin that openWB uses refuses commands, and the error names the role."""
    roles = ["chargepoint-2-access", "vehicle-0-access", "counter-1-access"]
    broker = Broker(accounts={USERNAME: PASSWORD}, roles={USERNAME: roles})
    async with sandbox(broker, user_management=True) as (_simulator, openwb):
        result = await start(hass, port=broker.tls_port)
        assert result["step_id"] == "credentials"
        result = await submit(hass, result, {**LOGIN, "password": "wrong"})
        assert result["errors"] == {"base": "invalid_auth"}
        result = await submit(hass, result, LOGIN)
        assert result["step_id"] == "missing_elements"
        entry, hub = await created(
            hass, await submit(hass, result, {"next_step_id": "accept_missing"})
        )
        # Everyone may read the names of the vehicles, so there is a second one.
        await until(lambda: hub.available and len(hub.elements) == 4)
        assert hub.connection.mqtt_version == "5"
        await until(lambda: state_of(hass, "chargepoint_2_eco_current") == "10")
        assert hub.areas == set()

        # Allowed
        await act(hass, "chargepoint_2_lock", "lock")
        await act(hass, "chargepoint_2_eco_current", "set_value", value=9)
        await act(hass, "vehicle_0_manual_soc", "set_value", value=71)

        # Not allowed
        writes = len(openwb.writes)
        assert state_of(hass, "battery_mode") == STATE_UNKNOWN
        assert await refusal(
            hass, "battery_mode", "select_option", option="bat_mode"
        ) == (
            "not_authorized",
            {"role": "Einstellungen: Ladeeinstellungen - Speichersteuerung"},
        )
        assert await refusal(hass, "vehicle_0_update_soc", "press") == (
            "not_authorized",
            {"role": "Voller Zugang lesen und schreiben"},
        )
        assert await refusal(
            hass, "counter_1_max_total_power", "set_value", value=5000
        ) == (
            "not_authorized",
            {"role": "Einstellungen: Konfiguration - Lastmanagement"},
        )
        await hub.updates._async_search_quietly()
        issues = ir.async_get(hass).issues
        assert [issue.translation_key for issue in issues.values()] == [
            "search_not_authorized"
        ]
        assert len(openwb.writes) == writes
        assert hub.connection.connected

        # The user gets more roles. Without the plugin's own interface, that needs a
        # restart of the broker here.
        broker.set_roles(
            {
                USERNAME: [
                    *roles,
                    "load-management-configuration-access",
                    "active-bat-control-configuration-access",
                    "vehicle-configuration-access",
                    "support-access",
                ]
            }
        )
        await asyncio.to_thread(broker.stop)
        await asyncio.to_thread(broker.start)
        await until(lambda: len(hub.areas) == 4 and hub.available)
        await until(lambda: not issues)
        await until(lambda: state_of(hass, "battery_mode") == "ev_mode")
        for name, action, data in (
            ("counter_1_max_total_power", "set_value", {"value": 5000}),
            ("battery_mode", "select_option", {"option": "bat_mode"}),
            (
                "vehicle_0_charge_template",
                "select_option",
                {"option": "Example profile 1"},
            ),
        ):
            await act(hass, name, action, **data)
        await hub.updates.async_search()

        # Searching is allowed, installing is not.
        openwb._set("chargepoint/2/get/charge_state", False)
        openwb.release("2.5.0")
        await hub.updates.async_search()
        await until(lambda: hub.updates.latest_version == "2026-11-02 12:00:00")
        await until(lambda: hub.updates._obstacle() is None)
        assert await refusal(hass, "software", "install") == (
            "not_authorized",
            {"role": "Einstellungen: System - System"},
        )
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_update(hass: HomeAssistant) -> None:
    """Search for an update and install it, with the role that allows both."""
    roles = ["system-configuration-access", "chargepoint-2-access"]
    broker = Broker(accounts={USERNAME: PASSWORD}, roles={USERNAME: roles})
    async with sandbox(broker, user_management=True) as (_simulator, openwb):
        openwb._set("chargepoint/2/get/charge_state", False)
        result = await submit(hass, await start(hass, port=broker.tls_port), LOGIN)
        entry, hub = await created(
            hass, await submit(hass, result, {"next_step_id": "accept_missing"})
        )
        await until(lambda: hub.available and state_of(hass, "software") == "off")
        openwb.release("2.5.0")
        await hub.updates.async_search()
        await until(lambda: state_of(hass, "software") == "on")
        assert hub.updates.latest_version == "2.5.0"
        with patch("custom_components.openwb2.updates.SETTLE", 0.2):
            update = asyncio.create_task(act(hass, "software", "install"))
            await until(lambda: openwb.values["system/update_in_progress"])
            await until(lambda: hub.updates._begun)
            openwb.begin_restart()
            await asyncio.to_thread(broker.stop)
            await asyncio.to_thread(broker.start)
            openwb.finish_restart()
            await update
        await until(lambda: hub.version == "2.5.0")
        assert state_of(hass, "software") == "off"
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_live_write_test(tmp_path: Path) -> None:
    """The write test for a real openWB, here only with the simulated one."""
    broker = Broker(accounts={USERNAME: PASSWORD}, anonymous_topics=ANONYMOUS_TOPICS)
    async with sandbox(broker, user_management=True) as (_simulator, openwb):
        login = tmp_path / "example"
        login.write_text(
            f"OPENWB_HOST={HOST}\nOPENWB_PORT={broker.tls_port}\n"
            f"OPENWB_USERNAME={USERNAME}\nOPENWB_PASSWORD={PASSWORD}\n"
        )
        openwb._set("chargepoint/2/get/charge_state", False)
        openwb._set("chargepoint/2/get/plug_state", False)
        before = copy.deepcopy(openwb.values)
        folder = tmp_path / "state"
        options = Options(grid_power=True)
        with patch("scripts.live_write_test.LATE_SECONDS", 1):
            assert await live_write_test.run(login, folder, options) == OK
            assert len(openwb.writes) == 20

            # The broker restarts while a setting is changed.
            write = openwb.write
            restarts: list[asyncio.Task[None]] = []

            async def restart() -> None:
                await asyncio.to_thread(broker.stop)
                await asyncio.to_thread(broker.start)

            def write_and_restart(topic: str, payload: str) -> None:
                if not restarts:
                    restarts.append(asyncio.create_task(restart()))
                else:
                    write(topic, payload)

            with patch.object(openwb, "write", write_and_restart):
                assert await live_write_test.run(login, folder, options) == FAILED
            await asyncio.gather(*restarts)
        changed = {
            topic
            for topic, value in openwb.values.items()
            if value != before[topic] and topic != "system/time"
        }
        assert not changed


async def test_bridge(hass: HomeAssistant) -> None:
    """Case B: without encryption, with another prefix and missing topics."""
    broker = Broker(prefix="home/openwb")
    async with sandbox(broker, user_management=True, missing=["consumer/+/module"]):
        result = await start(hass, port=broker.plain_port)
        assert result["step_id"] == "unencrypted"
        result = await submit(hass, result, {"next_step_id": "use_unencrypted"})
        assert result["errors"] == {"base": "not_openwb"}

        result = await start(
            hass, port=broker.plain_port, encryption="none", prefix="home/openwb"
        )
        assert result["step_id"] == "missing_elements"
        assert result["description_placeholders"] == {"elements": "Consumer 6"}
        entry, hub = await created(
            hass, await submit(hass, result, {"next_step_id": "accept_missing"})
        )
        await until(lambda: hub.available and len(hub.elements) == 8)
        await until(lambda: state_of(hass, "chargepoint_2_eco_current") == "10")
        state = await act(hass, "chargepoint_2_eco_current", "set_value", value=9)
        assert state is not None
        assert state.state == "9"
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_look_at_a_discovered_address(hass: HomeAssistant) -> None:
    """An openWB with user management tells a stranger what it is, but not more."""
    broker = Broker(accounts={USERNAME: PASSWORD}, anonymous_topics=ANONYMOUS_TOPICS)
    async with sandbox(broker, user_management=True):
        with patch("custom_components.openwb2.discovery.PORT_TLS", broker.tls_port):
            found = await async_look_at(HOST)
        assert found is not None
        assert found.certificate is not None
        assert found.probe.identities == [SERIAL_NUMBER, MAC_ADDRESS.lower()]
        assert {key.kind for key in found.probe.elements} == {ElementKind.VEHICLE}
        assert found.probe.login_required
    with patch("custom_components.openwb2.discovery.PORT_TLS", broker.tls_port):
        assert await async_look_at(HOST) is None


async def test_broker_requires_login(hass: HomeAssistant) -> None:
    """A broker of the user may refuse everyone without a login."""
    broker = Broker(accounts={USERNAME: PASSWORD}, allow_anonymous=False)
    async with sandbox(broker):
        result = await start(hass, port=broker.tls_port)
        assert result["step_id"] == "credentials"
        entry, _hub = await created(hass, await submit(hass, result, LOGIN))
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_silent_failures(hass: HomeAssistant) -> None:
    """A stopped openWB and a broker that hangs are noticed without an error."""
    module = "custom_components.openwb2"
    with (
        patch("dev.simulator.INTERVAL", 0.5),
        patch(f"{module}.hub.HEARTBEAT_TIMEOUT", timedelta(seconds=2)),
        patch(f"{module}.aiomqtt_connection.KEEPALIVE", 2),
        patch(f"{module}.aiomqtt_connection.LONGEST_DELAY", 1.0),
    ):
        broker = Broker()
        async with sandbox(broker) as (simulator, _openwb):
            entry, hub = await created(hass, await start(hass, port=broker.tls_port))
            await until(lambda: hub.available)
            simulator.running = False
            await until(lambda: not hub.available)
            assert hub.connection.connected
            simulator.running = True
            await until(lambda: hub.available)

            await asyncio.to_thread(broker.pause)
            await until(lambda: not hub.connection.connected)
            await asyncio.to_thread(broker.unpause)
            await until(lambda: hub.available)
            assert await hass.config_entries.async_unload(entry.entry_id)

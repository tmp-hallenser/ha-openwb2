"""Test the write test with a simulated openWB. It never reaches a real one."""

import asyncio
from collections.abc import Iterator
import copy
import json
import os
from pathlib import Path
import signal
from typing import Any
from unittest.mock import patch

import pytest

from custom_components.openwb2.connection import CannotConnectError
from dev.openwb import MAC_ADDRESS, SERIAL_NUMBER, SimulatedOpenWB
from scripts import live_check, live_write_test
from scripts.live_write_test import (
    FAILED,
    NOT_RESTORED,
    OK,
    REFUSED,
    Backup,
    Options,
    RefusedError,
)

from .fake import HOST, PASSWORD, USERNAME, FakeBroker, FakeConnection

TEMPLATE = "chargepoint/2/set/charge_template"
STEPS = [
    "battery mode",
    "battery min_soc",
    "battery max_soc",
    "battery reserved power",
    "battery power reserve on or off",
    "chargepoint no. 1: lock",
    "chargepoint no. 1: charge mode",
    "chargepoint no. 1: current of an unused charge mode",
    "chargepoint no. 1: departure of an inactive plan",
]


@pytest.fixture(autouse=True)
def quick(broker: FakeBroker) -> Iterator[None]:
    """Do not wait long, and never use the real files or the network."""
    module = "scripts.live_write_test"
    nowhere = Path("/nonexistent")
    with (
        patch(f"{module}.COLLECT_SECONDS", 0.3),
        patch(f"{module}.CONFIRM_SECONDS", 0.3),
        patch(f"{module}.LATE_SECONDS", 0.2),
        patch(f"{module}.RECONNECT_SECONDS", 0.2),
        patch(f"{module}.ENV_FILE", nowhere),
        patch(f"{module}.BACKUP_FOLDER", nowhere),
        patch(f"{module}.AiomqttConnection", side_effect=AssertionError),
        patch.object(live_check, "async_fetch_certificate", broker.fetch_certificate),
    ):
        yield


@pytest.fixture
def login(tmp_path: Path) -> Path:
    """Write a file with a made-up login."""
    file = tmp_path / "example"
    file.write_text(
        f"OPENWB_HOST={HOST}\nOPENWB_PORT=8883\n"
        f"OPENWB_USERNAME={USERNAME}\nOPENWB_PASSWORD={PASSWORD}\n"
    )
    return file


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """Return where the backups go."""
    return tmp_path / "state" / "backups"


@pytest.fixture
def openwb(broker: FakeBroker) -> SimulatedOpenWB:
    """Return an openWB where nothing is plugged in."""
    broker.accounts = {USERNAME: PASSWORD}
    openwb = SimulatedOpenWB(broker.publish)
    broker.on_publish = openwb.write
    openwb._set("chargepoint/2/get/charge_state", False)
    openwb._set("chargepoint/2/get/plug_state", False)
    return openwb


async def run(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    login: Path,
    folder: Path,
    options: Options | None = None,
) -> int:
    """Run the test while openWB sends its time."""

    async def tick() -> None:
        while True:
            openwb.tick()
            await asyncio.sleep(0.01)

    ticking = asyncio.create_task(tick())
    try:
        return await live_write_test.run(
            login,
            folder,
            options or Options(),
            lambda settings: FakeConnection(broker, settings),
        )
    finally:
        ticking.cancel()


def list_folder(folder: Path) -> list[Path]:
    """Return the backups."""
    return list(folder.glob("*"))


def settings(openwb: SimulatedOpenWB) -> dict[str, Any]:
    """Return everything that must be the same afterwards."""
    return copy.deepcopy(
        {t: v for t, v in openwb.values.items() if "time" not in t.split("/")[-1]}
    )


async def test_everything_is_put_back(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    login: Path,
    folder: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """One change at a time, each followed by its restoration."""
    before = settings(openwb)
    assert await run(broker, openwb, login, folder) == OK
    assert settings(openwb) == before
    output = capsys.readouterr().out
    assert output.splitlines() == [
        *(f"confirmed      {step}" for step in STEPS),
        "All settings are as before.",
    ]
    for secret in (HOST, USERNAME, PASSWORD, SERIAL_NUMBER, MAC_ADDRESS, "Example"):
        assert secret not in output

    # Change and restoration alternate, each with exactly one kind of setting.
    assert len(openwb.writes) == 2 * len(STEPS)
    for changed, restored in zip(openwb.writes[::2], openwb.writes[1::2], strict=True):
        assert changed[0] == restored[0]
        assert json.loads(changed[1]) != json.loads(restored[1])
        assert json.loads(restored[1]) == before[restored[0]]
    # Locked first and unlocked only afterwards
    locks = [payload for topic, payload in openwb.writes if topic.endswith("lock")]
    assert locks == ["true", "false"]
    assert not any("max_total_power" in topic for topic, _ in openwb.writes)
    assert not any("vehicle" in topic for topic, _ in openwb.writes)

    assert broker.connections == []
    check_backup(folder, before[TEMPLATE])


def check_backup(folder: Path, template: object) -> None:
    """Check that the backup is private, complete, and has nothing left to do."""
    (file,) = folder.iterdir()
    assert file.stat().st_mode & 0o777 == 0o600
    assert folder.stat().st_mode & 0o777 == 0o700
    content = json.loads(file.read_text())
    assert content["open"] == []
    assert json.loads(content["values"][TEMPLATE]) == template


async def test_plugged_in_and_locked(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    login: Path,
    folder: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Nothing that could let a waiting vehicle charge is touched."""
    openwb._set("chargepoint/2/get/plug_state", True)
    assert await run(broker, openwb, login, folder) == OK
    output = capsys.readouterr().out.splitlines()
    assert output[:-1] == [f"confirmed      {step}" for step in STEPS[-2:]]

    openwb.writes.clear()
    openwb._set("chargepoint/2/get/plug_state", False)
    openwb._set("chargepoint/2/set/manual_lock", True)
    assert await run(broker, openwb, login, folder) == OK
    assert not any("manual_lock" in topic for topic, _ in openwb.writes)


async def test_only_unused_settings(
    broker: FakeBroker, openwb: SimulatedOpenWB, login: Path, folder: Path
) -> None:
    """Modes and plans in use stay as they are; odd values are left alone."""
    template = copy.deepcopy(openwb.values[TEMPLATE])
    template["chargemode"]["selected"] = "eco_charging"
    template["chargemode"]["instant_charging"]["current"] = 6
    template["chargemode"]["scheduled_charging"]["plans"][0]["active"] = True
    openwb._set(TEMPLATE, template)
    openwb._set("general/chargemode_config/bat/mode", "new_mode")
    openwb._set("general/chargemode_config/bat/min_soc", 0)
    openwb._set("general/chargemode_config/bat/max_soc", None)
    openwb._set("general/chargemode_config/bat/power_reserve", 0)
    openwb._set("general/chargemode_config/bat/power_reserve_active", None)
    assert await run(broker, openwb, login, folder) == OK
    first = [json.loads(payload) for _, payload in openwb.writes[::2]]
    assert [topic for topic, _ in openwb.writes[::2]] == [
        "general/chargemode_config/bat/min_soc",
        "general/chargemode_config/bat/power_reserve",
        "chargepoint/2/set/manual_lock",
        TEMPLATE,
        TEMPLATE,
    ]
    assert first[:2] == [1, 1]
    assert first[4]["chargemode"]["instant_charging"]["current"] == 7

    openwb.writes.clear()
    openwb._set("bat/config/configured", False)
    template["chargemode"]["selected"] = "stop"
    template["chargemode"]["eco_charging"]["current"] = 145
    openwb._set(TEMPLATE, template)
    assert await run(broker, openwb, login, folder) == OK
    assert len(openwb.writes) == 2


async def test_part_of_a_step_changes_nothing(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    login: Path,
    folder: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A plan that is "once" already is put back, too."""
    template = copy.deepcopy(openwb.values[TEMPLATE])
    plan = template["chargemode"]["scheduled_charging"]["plans"][0]
    plan["frequency"]["selected"] = "once"
    openwb._set(TEMPLATE, template)
    before = settings(openwb)
    assert await run(broker, openwb, login, folder) == OK
    assert settings(openwb) == before
    assert "NOT PUT BACK" not in capsys.readouterr().out
    assert len(openwb.writes) == 2 * len(STEPS)
    check_backup(folder, template)


async def test_grid_power(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    login: Path,
    folder: Path,
) -> None:
    """Only if selected, only downwards, only at the grid meter."""
    options = Options(grid_power=True)
    assert await run(broker, openwb, login, folder, options) == OK
    assert openwb.writes[-2:] == [
        ("counter/1/config/max_total_power", "10900"),
        ("counter/1/config/max_total_power", "11000"),
    ]
    for power in (1000, None):
        openwb.writes.clear()
        openwb._set("counter/1/config/max_total_power", power)
        assert await run(broker, openwb, login, folder, options) == OK
        assert not any("counter" in topic for topic, _ in openwb.writes)
    openwb._set("counter/get/hierarchy", [])
    assert await run(broker, openwb, login, folder, options) == OK


@pytest.mark.parametrize(
    ("values", "options", "text"),
    [
        ({"chargepoint/2/get/charge_state": True}, Options(), "charging"),
        ({"chargepoint/2/get/charge_state": None}, Options(), "charging"),
        ({"general/temporary_charge_templates_active": False}, Options(), "permanent"),
        ({"general/temporary_charge_templates_active": None}, Options(), "permanent"),
        (
            {"general/temporary_charge_templates_active": False},
            Options(charging=True),
            "permanent",
        ),
        (
            {"chargepoint/2/get/charge_state": True},
            Options(shared_template=True, grid_power=True),
            "charging",
        ),
    ],
)
async def test_refusals(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    login: Path,
    folder: Path,
    *,
    values: dict[str, object],
    options: Options,
    text: str,
) -> None:
    """Without permission for a risk, nothing is written."""
    for topic, value in values.items():
        openwb._set(topic, value)
    with pytest.raises(RefusedError, match=text):
        await run(broker, openwb, login, folder, options)
    assert openwb.writes == []
    assert not list_folder(folder)
    assert broker.connections == []
    everything = Options(charging=True, shared_template=True)
    assert await run(broker, openwb, login, folder, everything) == OK


async def test_permanent_template_of_a_single_vehicle(
    broker: FakeBroker, openwb: SimulatedOpenWB, login: Path, folder: Path
) -> None:
    """Nobody else is affected."""
    openwb.remove_vehicle(1)
    openwb._set("general/temporary_charge_templates_active", False)
    assert await run(broker, openwb, login, folder) == OK


async def test_stopped_openwb(
    broker: FakeBroker, openwb: SimulatedOpenWB, login: Path, folder: Path
) -> None:
    """Old values alone are not enough; neither is a login without rights."""
    with pytest.raises(RefusedError, match="not running"):
        await live_write_test.run(
            login,
            folder,
            Options(),
            lambda settings: FakeConnection(broker, settings),
        )
    openwb.remove(2)
    with pytest.raises(RefusedError, match="No chargepoint"):
        await run(broker, openwb, login, folder)
    assert openwb.writes == []


async def test_not_confirmed(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    login: Path,
    folder: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Without rights nothing changes, and the result says so."""
    broker.on_publish = lambda topic, payload: None
    assert await run(broker, openwb, login, folder) == FAILED
    output = capsys.readouterr().out.splitlines()
    assert output[:-1] == [f"NOT CONFIRMED  {step}" for step in STEPS]


async def test_not_allowed(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    login: Path,
    folder: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """If the broker refuses the changes, the test goes on without waiting."""
    broker.refused = ["set/#"]
    assert await run(broker, openwb, login, folder) == FAILED
    output = capsys.readouterr().out.splitlines()
    assert output == [
        *(f"NOT ALLOWED    {step}" for step in STEPS),
        "All settings are as before.",
    ]
    assert openwb.writes == []


async def test_late_command(
    broker: FakeBroker, openwb: SimulatedOpenWB, login: Path, folder: Path
) -> None:
    """A change that takes effect after the timeout is put back too."""
    before = settings(openwb)

    def write(topic: str, payload: str) -> None:
        # After CONFIRM_SECONDS, but still within LATE_SECONDS
        late = 0.4 if payload == "true" else 0
        asyncio.get_running_loop().call_later(late, openwb.write, topic, payload)

    broker.on_publish = write
    assert await run(broker, openwb, login, folder) == FAILED
    assert settings(openwb) == before


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM])
@pytest.mark.parametrize("step", range(len(STEPS)))
async def test_interruption(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    login: Path,
    folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    step: int,
    number: signal.Signals,
) -> None:
    """Ctrl+C at any change, also several times, puts everything back."""
    before = settings(openwb)
    # Counting the commands needs answers in time, also on a busy computer.
    monkeypatch.setattr("scripts.live_write_test.CONFIRM_SECONDS", 5.0)

    def write(topic: str, payload: str) -> None:
        # The answer takes a moment, as with a real one.
        asyncio.get_running_loop().call_later(0.005, openwb.write, topic, payload)
        if len(broker.published) >= 2 * step + 1:
            os.kill(os.getpid(), number)

    broker.on_publish = write
    assert await run(broker, openwb, login, folder) == FAILED
    assert len(openwb.writes) == 2 * step + 2
    assert settings(openwb) == before
    assert Backup.find_unfinished(folder) is None


@pytest.mark.parametrize("step", range(len(STEPS)))
async def test_slow_restoration(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    login: Path,
    folder: Path,
    *,
    step: int,
) -> None:
    """If the answer to a restoration is late, it is sent again, with no harm."""
    before = settings(openwb)
    answered = asyncio.Event()

    def answer(topic: str, payload: str) -> None:
        openwb.write(topic, payload)
        if len(openwb.writes) == len(broker.published):
            answered.set()
        else:
            answered.clear()

    def write(topic: str, payload: str) -> None:
        # Longer than CONFIRM_SECONDS
        late = 0.4 if len(broker.published) == 2 * step + 2 else 0.001
        asyncio.get_running_loop().call_later(late, answer, topic, payload)

    broker.on_publish = write
    assert await run(broker, openwb, login, folder) == OK
    assert len(broker.published) == 2 * len(STEPS) + 1
    # At the last step, the late answer can come after the end.
    async with asyncio.timeout(1):
        await answered.wait()
    assert settings(openwb) == before
    assert Backup.find_unfinished(folder) is None


async def test_connection_lost(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    login: Path,
    folder: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The change is put back as soon as the connection is there again."""
    before = settings(openwb)

    def write(topic: str, payload: str) -> None:
        openwb.write(topic, payload)
        if len(openwb.writes) == 11:
            broker.lose_connections()
            asyncio.get_running_loop().call_later(0.1, broker.restore_connections)

    broker.on_publish = write
    assert await run(broker, openwb, login, folder) == FAILED
    assert settings(openwb) == before
    output = capsys.readouterr().out
    assert "Stopped: CannotConnectError\n" in output
    assert "put back       chargepoint no. 1: lock\n" in output


async def test_restore_later(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    login: Path,
    folder: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """What cannot be put back now is put back by another call."""
    before = settings(openwb)

    def write(topic: str, payload: str) -> None:
        openwb.write(topic, payload)
        if topic.endswith("manual_lock"):
            broker.lose_connections()

    broker.on_publish = write
    assert await run(broker, openwb, login, folder) == NOT_RESTORED
    assert "NOT PUT BACK   chargepoint no. 1: lock" in capsys.readouterr().out
    assert openwb.values["chargepoint/2/set/manual_lock"] is True

    broker.online = True
    broker.on_publish = openwb.write
    with pytest.raises(RefusedError, match="--restore"):
        await run(broker, openwb, login, folder)

    async def restore() -> int:
        return await live_write_test.restore(
            login, folder, lambda settings: FakeConnection(broker, settings)
        )

    openwb._set("chargepoint/2/get/plug_state", True)
    with pytest.raises(RefusedError, match="plugged in"):
        await restore()
    openwb._set("chargepoint/2/get/plug_state", False)
    openwb._set("system/serial_number", "other")
    with pytest.raises(RefusedError, match="not the openWB"):
        await restore()
    openwb._set("system/serial_number", SERIAL_NUMBER)
    assert openwb.values["chargepoint/2/set/manual_lock"] is True
    # What differs for another reason is not touched, but reported.
    openwb._set("general/chargemode_config/bat/min_soc", 55)
    assert await restore() == FAILED
    assert "1 settings DIFFER" in capsys.readouterr().out
    openwb._set("general/chargemode_config/bat/min_soc", 20)
    assert settings(openwb) == before
    assert await restore() == OK
    assert "nothing to put back" in capsys.readouterr().out


async def test_changes_by_someone_else(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    login: Path,
    folder: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """What the owner changes meanwhile is kept and reported."""

    def write(topic: str, payload: str) -> None:
        openwb.write(topic, payload)
        if topic.endswith("bat/min_soc") and payload == "19":
            openwb._set("general/chargemode_config/bat/min_soc", 55)
            openwb._set("general/chargemode_config/bat/max_soc", 60)
        if topic.endswith("charge_template") and '"stop"' in payload:
            # Another vehicle, whose own mode is also "stop"
            config = "chargepoint/2/config"
            openwb._set(config, {**openwb.values[config], "ev": 1})
            openwb._set(TEMPLATE, {**json.loads(payload), "id": 1})

    broker.on_publish = write
    assert await run(broker, openwb, login, folder) == FAILED
    assert openwb.values["general/chargemode_config/bat/min_soc"] == 55
    assert openwb.values["general/chargemode_config/bat/max_soc"] == 60
    assert openwb.values[TEMPLATE]["chargemode"]["selected"] == "stop"
    output = capsys.readouterr().out
    assert "skipped        battery max_soc (changed meanwhile)" in output
    assert "3 settings DIFFER" in output


async def test_permanent_change_and_another_vehicle(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    login: Path,
    folder: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The changed template can only be put back through a vehicle that uses it."""
    openwb._set("general/temporary_charge_templates_active", False)
    before = settings(openwb)
    profile = "vehicle/template/charge_template/0"

    def write(topic: str, payload: str) -> None:
        openwb.write(topic, payload)
        if topic.endswith("charge_template") and '"stop"' in payload:
            openwb._assign_vehicle(2, 1)

    broker.on_publish = write
    options = Options(shared_template=True)
    assert await run(broker, openwb, login, folder, options) == NOT_RESTORED
    output = capsys.readouterr().out
    assert "NOT PUT BACK   chargepoint no. 1: charge mode\n" in output
    assert "put back       " not in output
    assert "Select the earlier vehicle again" in output
    assert openwb.values[profile]["chargemode"]["selected"] == "stop"

    async def restore() -> int:
        return await live_write_test.restore(
            login, folder, lambda settings: FakeConnection(broker, settings)
        )

    broker.on_publish = openwb.write
    assert await restore() == NOT_RESTORED
    assert "Select the earlier vehicle again" in capsys.readouterr().out
    openwb._assign_vehicle(2, 0)
    assert await restore() == OK
    assert "All settings are as before." in capsys.readouterr().out
    assert settings(openwb) == before


async def test_vehicle_starts_charging(
    broker: FakeBroker,
    openwb: SimulatedOpenWB,
    login: Path,
    folder: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The test stops, with everything put back."""

    def write(topic: str, payload: str) -> None:
        openwb.write(topic, payload)
        openwb._set("chargepoint/2/get/charge_state", True)

    broker.on_publish = write
    assert await run(broker, openwb, login, folder) == FAILED
    assert len(openwb.writes) == 2
    assert "Stopped: RefusedError A vehicle is charging" in capsys.readouterr().out


def test_command_line(capsys: pytest.CaptureFixture[str]) -> None:
    """Nothing happens without the agreement, and errors say nothing."""
    with (
        patch.object(live_write_test, "run") as run_test,
        patch.object(live_write_test, "restore") as restore,
        patch("logging.disable"),
    ):
        for arguments in ([], ["--restore"], ["--allow-charging"]):
            assert live_write_test.main(arguments) == REFUSED
        run_test.assert_not_called()
        restore.assert_not_called()
        assert "owner" in capsys.readouterr().err

        agreement = "--i-have-the-owners-agreement"
        run_test.return_value = OK
        assert live_write_test.main([agreement]) == OK
        assert run_test.call_args.args[2] == Options()
        everything = [
            "--include-grid-power",
            "--allow-charging",
            "--allow-shared-template",
        ]
        live_write_test.main([agreement, *everything])
        assert run_test.call_args.args[2] == Options(
            grid_power=True, charging=True, shared_template=True
        )
        restore.return_value = NOT_RESTORED
        assert live_write_test.main([agreement, "--restore"]) == NOT_RESTORED

        run_test.side_effect = CannotConnectError(f"{HOST} refused")
        assert live_write_test.main([agreement]) == FAILED
        run_test.side_effect = RefusedError("Example reason")
        assert live_write_test.main([agreement]) == REFUSED
    captured = capsys.readouterr()
    assert captured.err == (
        "The test failed: CannotConnectError\nRefused: Example reason\n"
    )


def test_backups_stay_outside_of_the_repository() -> None:
    """They contain the settings of a real openWB."""
    source = Path(live_write_test.__file__).read_text(encoding="utf-8")
    assert 'BACKUP_FOLDER = Path("~/.local/state/ha-openwb2")' in source

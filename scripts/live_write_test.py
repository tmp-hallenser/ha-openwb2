"""Test by hand whether a real openWB accepts the commands of the integration.

    .venv/bin/python scripts/live_write_test.py --i-have-the-owners-agreement

THIS CHANGES SETTINGS OF A REAL OPENWB. Read ``docs/live-write-test.md`` first.

It changes one harmless setting at a time, waits for openWB's confirmation and
puts the old value back at once. It never unlocks a chargepoint that was locked,
never starts charging, and leaves out what cannot be undone. The old values are
in memory and in a file in ``~/.local/state/ha-openwb2/``, which only the user can
read. After an error or an interruption everything is put back; if even that is
impossible, ``--restore`` does it later.

It prints names of settings and results, but no values, names, IDs or addresses.
The login comes from the file that ``live_check.py`` describes.
"""

import argparse
import asyncio
from collections.abc import Callable, Mapping, Sequence
import copy
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
import json
import logging
import os
from pathlib import Path
import signal
import sys

# Not even compiled Python files
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parent.parent))

from custom_components.openwb2.aiomqtt_connection import (  # noqa: E402 - needs the path above
    AiomqttConnection,
)
from custom_components.openwb2.charge_template import (  # noqa: E402 - needs the path above
    MISSING,
    PLAN,
    TemplatePath,
    TemplateValue,
    get_in,
    is_same,
    set_in,
)
from custom_components.openwb2.commands import (  # noqa: E402 - needs the path above
    BATTERY_MODES,
    HIGHEST_RESERVED_POWER,
    LOWEST_GRID_POWER,
)
from custom_components.openwb2.connection import (  # noqa: E402 - needs the path above
    CannotConnectError,
    ConnectionSettings,
    Message,
    NotAuthorizedError,
    OpenWBConnection,
    OpenWBConnectionError,
)
from custom_components.openwb2.elements import (  # noqa: E402 - needs the path above
    grid_meter,
    parse_hierarchy,
    parse_payload,
)
from scripts.live_check import (  # noqa: E402 - needs the path above
    ENV_FILE,
    find_settings,
    load_login,
)

BACKUP_FOLDER = Path("~/.local/state/ha-openwb2").expanduser()

# openWB sends the time every 10 seconds, so this shows that it is running.
COLLECT_SECONDS = 15.0
CONFIRM_SECONDS = 10.0
# How long a command may be late, for example behind a bridge
LATE_SECONDS = 5.0
RECONNECT_SECONDS = 60.0
ATTEMPTS = 3

BATTERY = "general/chargemode_config/bat"
TEMPORARY = "general/temporary_charge_templates_active"
SERIAL_NUMBER = "system/serial_number"
TIME = "system/time"
HIERARCHY = "counter/get/hierarchy"

TOPICS = (
    TIME,
    SERIAL_NUMBER,
    TEMPORARY,
    HIERARCHY,
    f"{BATTERY}/mode",
    f"{BATTERY}/min_soc",
    f"{BATTERY}/max_soc",
    f"{BATTERY}/power_reserve",
    f"{BATTERY}/power_reserve_active",
    "bat/config/configured",
    "chargepoint/+/config",
    "chargepoint/+/get/charge_state",
    "chargepoint/+/get/plug_state",
    "chargepoint/+/set/manual_lock",
    "chargepoint/+/set/charge_template",
    "counter/+/config/max_total_power",
    "vehicle/+/name",
)
# What the backup contains and what is compared at the end
SETTINGS = ("/set/manual_lock", "/set/charge_template", "/config/max_total_power")

# Exit codes
OK, FAILED, REFUSED, NOT_RESTORED = range(4)


class RefusedError(Exception):
    """The test must not run. The text can be shown."""


@dataclass(frozen=True)
class Options:
    """What the user allows."""

    grid_power: bool = False
    charging: bool = False
    shared_template: bool = False


@dataclass
class Step:
    """One change. The path () stands for the whole content of a topic."""

    name: str
    topic: str
    new: Mapping[TemplatePath, TemplateValue]
    old: Mapping[TemplatePath, TemplateValue]
    # Would restoring it let a waiting vehicle charge?
    unplugged: str | None = None
    # Does openWB store it in the profile, for everyone who uses it?
    permanent: bool = False
    confirmed: bool = False


@dataclass
class OpenWB:
    """The values of the real openWB, and the only place that writes."""

    connection: OpenWBConnection
    values: dict[str, str] = field(default_factory=dict)
    running: bool = False
    _changed: asyncio.Event = field(default_factory=asyncio.Event)

    def start(self) -> None:
        """Subscribe to everything that is needed."""
        self.connection.add_state_listener(self._state)
        for topic in TOPICS:
            self.connection.subscribe(topic, self._received)

    def _state(self, connected: bool, _error: OpenWBConnectionError | None) -> None:
        if not connected:
            self.values.clear()
        self._changed.set()

    def _received(self, message: Message) -> None:
        if message.topic == TIME and not message.retain:
            self.running = True
        self.values[message.topic] = message.payload
        self._changed.set()

    def get(self, topic: str, path: TemplatePath = ()) -> object:
        """Return a value as it is now, MISSING if there is none."""
        content = parse_payload(self.values.get(topic, ""))
        return MISSING if topic not in self.values else get_in(content, path)

    def matching(self, start: str, end: str) -> list[str]:
        """Return the topics with an ID in the middle, in the order of the IDs."""
        found = [
            topic
            for topic, payload in self.values.items()
            if topic.startswith(start) and topic.endswith(end) and payload
        ]
        return sorted(found, key=lambda topic: int(topic.split("/")[1]))

    async def wait(self, condition: Callable[[], bool], seconds: float) -> bool:
        """Wait for something and return whether it happened in time."""
        try:
            async with asyncio.timeout(seconds):
                while not condition():
                    self._changed.clear()
                    await self._changed.wait()
        except TimeoutError:
            return False
        return True

    async def write(
        self, topic: str, values: Mapping[TemplatePath, TemplateValue]
    ) -> None:
        """Send a value, or the current template with some changes."""
        content = copy.deepcopy(self.get(topic))
        for path, value in values.items():
            if not path:
                content = value
            elif isinstance(content, dict) and get_in(content, path) is not MISSING:
                set_in(content, path, value)
            else:
                raise CannotConnectError("The template is not there")
        await self.connection.publish(
            f"set/{topic}", json.dumps(content, allow_nan=False)
        )

    def has(self, topic: str, values: Mapping[TemplatePath, TemplateValue]) -> bool:
        """Return whether openWB has all these values."""
        return all(
            is_same(self.get(topic, path), value) for path, value in values.items()
        )


# What may be done


def chargepoints(openwb: OpenWB) -> list[str]:
    """Return the topics of all chargepoints."""
    return [
        topic.removesuffix("/config")
        for topic in openwb.matching("chargepoint/", "/config")
    ]


def is_whole(value: object, lowest: int, highest: int) -> bool:
    """Return whether a value is a whole number in a range."""
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and lowest <= value <= highest
    )


def check_charging(openwb: OpenWB, options: Options) -> None:
    """Refuse if a vehicle is charging, or if that is not known."""
    if options.charging:
        return
    for base in chargepoints(openwb):
        if openwb.get(f"{base}/get/charge_state") is not False:
            raise RefusedError(
                "A vehicle is charging, or a chargepoint does not say so. Wait, or "
                "use --allow-charging."
            )


def check(openwb: OpenWB, options: Options) -> None:
    """Refuse to change anything if it could do harm."""
    if not openwb.running:
        raise RefusedError("openWB is not running, or not everything arrives.")
    if not chargepoints(openwb):
        raise RefusedError("No chargepoint was found. Does the login have the rights?")
    check_charging(openwb, options)
    if openwb.get(TEMPORARY) is True or options.shared_template:
        return
    # openWB would store the change in the profile, for everyone who uses it. It
    # does not say who that is, so only a single vehicle is safe.
    if len(openwb.matching("vehicle/", "/name")) != 1 or len(chargepoints(openwb)) != 1:
        raise RefusedError(
            "Changes of charge templates are permanent here, and the template may be "
            "shared with other vehicles or chargepoints. If the owner agrees to that "
            "too, use --allow-shared-template."
        )


def plan(openwb: OpenWB, options: Options) -> list[Step]:
    """Return the changes that are harmless in the present state."""
    steps: list[Step] = []

    def add(
        name: str,
        topic: str,
        new: Mapping[TemplatePath, TemplateValue],
        unplugged: str | None = None,
    ) -> None:
        old: dict[TemplatePath, TemplateValue] = {}
        for path in new:
            value = openwb.get(topic, path)
            assert isinstance(value, (bool, int, float, str))  # noqa: S101 - see callers
            old[path] = value
        steps.append(Step(name, topic, new, old, unplugged))

    bases = chargepoints(openwb)
    # Other limits for the battery could let a waiting vehicle charge.
    unplugged = all(openwb.get(f"{base}/get/plug_state") is False for base in bases)
    if unplugged and openwb.get("bat/config/configured") is True:
        mode = openwb.get(f"{BATTERY}/mode")
        if mode in BATTERY_MODES:
            other = next(other for other in BATTERY_MODES if other != mode)
            add("battery mode", f"{BATTERY}/mode", {(): other}, "")
        for name in ("min_soc", "max_soc"):
            soc = openwb.get(f"{BATTERY}/{name}")
            if isinstance(soc, int) and is_whole(soc, 0, 100):
                new = soc - 1 if soc else 1
                add(f"battery {name}", f"{BATTERY}/{name}", {(): new}, "")
        power = openwb.get(f"{BATTERY}/power_reserve")
        if isinstance(power, int) and is_whole(power, 0, HIGHEST_RESERVED_POWER):
            new = power - 1 if power else 1
            add("battery reserved power", f"{BATTERY}/power_reserve", {(): new}, "")
        active = openwb.get(f"{BATTERY}/power_reserve_active")
        if isinstance(active, bool):
            topic = f"{BATTERY}/power_reserve_active"
            add("battery power reserve on or off", topic, {(): not active}, "")
    for number, base in enumerate(bases, 1):
        _plan_chargepoint(openwb, base, f"chargepoint no. {number}", add)
    if options.grid_power:
        meter = grid_meter(parse_hierarchy(openwb.values.get(HIERARCHY, "")) or [])
        topic = f"counter/{meter.id}/config/max_total_power" if meter else ""
        power = openwb.get(topic)
        # Only downwards, so it can never be too much.
        if isinstance(power, int) and is_whole(
            power, LOWEST_GRID_POWER + 100, 1_000_000
        ):
            add("maximum grid power", topic, {(): power - 100})
    return steps


def _plan_chargepoint(
    openwb: OpenWB, base: str, name: str, add: Callable[..., None]
) -> None:
    """Add the changes for one chargepoint."""
    if openwb.get(f"{base}/get/plug_state") is False:
        # Never unlock a chargepoint: only one that is unlocked is locked briefly.
        if openwb.get(f"{base}/set/manual_lock") is False:
            add(f"{name}: lock", f"{base}/set/manual_lock", {(): True}, base)
        selected = openwb.get(f"{base}/set/charge_template", ("chargemode", "selected"))
        if isinstance(selected, str) and selected != "stop":
            add(
                f"{name}: charge mode",
                f"{base}/set/charge_template",
                {("chargemode", "selected"): "stop"},
                base,
            )
    topic = f"{base}/set/charge_template"
    selected = openwb.get(topic, ("chargemode", "selected"))
    if not isinstance(selected, str) or not isinstance(openwb.get(topic, ("id",)), int):
        return
    # Only settings of modes that are not in use
    unused = next(
        mode for mode in ("eco_charging", "instant_charging") if mode != selected
    )
    path = ("chargemode", unused, "current")
    current = openwb.get(topic, path)
    if isinstance(current, int) and is_whole(current, 6, 32):
        add(
            f"{name}: current of an unused charge mode",
            topic,
            {path: current - 1 if current > 6 else 7},
        )
    departure: dict[TemplatePath, TemplateValue] = {
        (*PLAN, "frequency", "selected"): "once",
        (*PLAN, "frequency", "once"): "2099-12-31",
        (*PLAN, "time"): "12:34",
    }
    if (
        selected != "scheduled_charging"
        and openwb.get(topic, (*PLAN, "active")) is False
        and all(isinstance(openwb.get(topic, path), str) for path in departure)
    ):
        add(f"{name}: departure of an inactive plan", topic, departure)


# The backup


class Backup:
    """The old values, and which changes have not been put back yet."""

    def __init__(self, file: Path, content: dict[str, object]) -> None:
        """Use a file that may not exist yet."""
        self.file = file
        self.content = content
        self.open: list[Step] = []

    @classmethod
    def create(cls, folder: Path, openwb: OpenWB) -> Backup:
        """Write a new file, readable only by the user."""
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        folder.chmod(0o700)
        name = datetime.now(UTC).strftime("backup-%Y%m%dT%H%M%S%f.json")
        backup = cls(
            folder / name,
            {
                "serial_number": openwb.values.get(SERIAL_NUMBER),
                "values": saved_values(openwb),
            },
        )
        backup.save()
        return backup

    @classmethod
    def find_unfinished(cls, folder: Path) -> Backup | None:
        """Return the newest backup with changes that were not put back."""
        for file in sorted(folder.glob("backup-*.json"), reverse=True):
            content = json.loads(file.read_text(encoding="utf-8"))
            if content["open"]:
                backup = cls(file, content)
                backup.open = [
                    Step(
                        step["name"],
                        step["topic"],
                        {tuple(path): value for path, value in step["new"]},
                        {tuple(path): value for path, value in step["old"]},
                        step["unplugged"],
                        # Older files do not say it.
                        step.get("permanent", True),
                    )
                    for step in content["open"]
                ]
                return backup
        return None

    def save(self) -> None:
        """Write everything and make sure that it is on the disk."""
        self.content["open"] = [
            {
                "name": step.name,
                "topic": step.topic,
                "new": [[path, value] for path, value in step.new.items()],
                "old": [[path, value] for path, value in step.old.items()],
                "unplugged": step.unplugged,
                "permanent": step.permanent,
            }
            for step in self.open
        ]
        temporary = self.file.with_suffix(".tmp")
        temporary.unlink(missing_ok=True)
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            json.dump(self.content, file, indent=2)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(self.file)


def saved_values(openwb: OpenWB) -> dict[str, str]:
    """Return the settings as they are now."""
    return {
        topic: payload
        for topic, payload in sorted(openwb.values.items())
        if topic.startswith(BATTERY) or topic.endswith(SETTINGS)
    }


def is_equal(first: str | None, second: str | None) -> bool:
    """Compare two payloads by their content."""
    return first == second or (
        None not in (first, second)
        and parse_payload(first or "") == parse_payload(second or "")
    )


# The test


class LiveWriteTest:
    """Changes settings and puts them back."""

    def __init__(self, openwb: OpenWB, options: Options, backup: Backup) -> None:
        """Start with a backup that has been written already."""
        self.openwb = openwb
        self.options = options
        self.backup = backup
        self.failed = False

    async def change_all(self) -> None:
        """Make all changes, each followed by its restoration."""
        for step in plan(self.openwb, self.options):
            await self._change(step)

    async def _change(self, step: Step) -> None:
        openwb = self.openwb
        check_charging(openwb, self.options)
        if not openwb.has(step.topic, step.old) or not self._is_unplugged(step):
            print(f"skipped        {step.name} (changed meanwhile)")
            return
        step.permanent = openwb.get(TEMPORARY) is not True
        # First the file: whatever happens next, it is known what to put back.
        self.backup.open.append(step)
        self.backup.save()
        result = "NOT CONFIRMED"
        try:
            await openwb.write(step.topic, step.new)
        except NotAuthorizedError:
            result = "NOT ALLOWED"
        else:
            step.confirmed = await openwb.wait(
                lambda: (
                    not openwb.connection.connected or openwb.has(step.topic, step.new)
                ),
                CONFIRM_SECONDS,
            )
        if not openwb.connection.connected:
            raise CannotConnectError("Connection lost")
        self.failed |= not step.confirmed
        print(f"{'confirmed' if step.confirmed else result:<14} {step.name}")
        if not await self.restore(step):
            raise RefusedError(f"Could not put back: {step.name}")

    def _is_unplugged(self, step: Step) -> bool:
        """Return whether no vehicle is waiting that the step could affect."""
        if step.unplugged is None:
            return True
        bases = [step.unplugged] if step.unplugged else chargepoints(self.openwb)
        return all(self.openwb.get(f"{base}/get/plug_state") is False for base in bases)

    def _is_same_template(self, step: Step) -> bool:
        """Return whether a chargepoint still has the template from before."""
        before = self.backup.content["values"]
        assert isinstance(before, dict)  # noqa: S101 - see Backup.create()
        template = parse_payload(before.get(step.topic) or "")
        return not isinstance(template, dict) or is_same(
            template.get("id"), self.openwb.get(step.topic, ("id",))
        )

    async def restore(self, step: Step) -> bool:
        """Put the old values back and return whether openWB has them."""
        openwb = self.openwb
        for _ in range(ATTEMPTS):
            if not step.confirmed:
                # The change may still be on its way.
                await openwb.wait(
                    lambda: openwb.has(step.topic, step.new), LATE_SECONDS
                )
            same_template = self._is_same_template(step)
            if step.permanent and not same_template:
                # Without a vehicle that uses it, the template cannot be changed.
                return False
            # Someone else's later change is left alone, and so is the template of
            # another vehicle.
            wanted = {
                path: step.old[path]
                for path, value in step.new.items()
                if is_same(openwb.get(step.topic, path), value)
                and same_template
                # Otherwise it would look changed forever.
                and not is_same(step.old[path], value)
            }
            if (
                not wanted
                and openwb.connection.connected
                and step.topic in openwb.values
            ):
                self.backup.open.remove(step)
                self.backup.save()
                return True
            if wanted:
                await openwb.write(step.topic, wanted)
                await openwb.wait(
                    partial(openwb.has, step.topic, wanted), CONFIRM_SECONDS
                )
        return False

    async def restore_all(self) -> bool:
        """Put back what is still changed, also after a lost connection."""
        complete = True
        for step in list(self.backup.open):
            for _ in range(ATTEMPTS):
                await self.openwb.wait(
                    partial(self.openwb.values.__contains__, step.topic),
                    RECONNECT_SECONDS,
                )
                try:
                    if await self.restore(step):
                        print(f"put back       {step.name}")
                        break
                except OpenWBConnectionError, ValueError:
                    continue
            else:
                complete = False
                print(f"NOT PUT BACK   {step.name}")
        if any(
            step.permanent
            and step.topic in self.openwb.values
            and not self._is_same_template(step)
            for step in self.backup.open
        ):
            print(
                "openWB stored a change in the charge template for good, but the "
                "chargepoint has another one now. Select the earlier vehicle again "
                "in openWB, then use --restore."
            )
        return complete

    async def compare(self) -> bool:
        """Compare all settings with the backup."""
        await asyncio.sleep(LATE_SECONDS)
        before = self.backup.content["values"]
        assert isinstance(before, dict)  # noqa: S101 - see Backup.create()
        after = saved_values(self.openwb)
        different = sum(
            not is_equal(before.get(topic), after.get(topic))
            for topic in before.keys() | after.keys()
        )
        if different:
            print(f"{different} settings DIFFER from the backup: {self.backup.file}")
        else:
            print("All settings are as before.")
        return not different


async def connect(
    file: Path, make_connection: Callable[[ConnectionSettings], OpenWBConnection]
) -> OpenWB:
    """Connect and wait until the values are there."""
    openwb = OpenWB(make_connection(await find_settings(load_login(file))))
    openwb.start()
    await openwb.connection.connect()
    await openwb.wait(lambda: openwb.running, COLLECT_SECONDS)
    # The rest arrives at once after subscribing; this is only to be sure.
    await asyncio.sleep(LATE_SECONDS)
    return openwb


async def run(
    file: Path,
    folder: Path,
    options: Options,
    make_connection: Callable[[ConnectionSettings], OpenWBConnection] = (
        AiomqttConnection
    ),
) -> int:
    """Do the whole test and return the exit code."""
    if Backup.find_unfinished(folder):
        raise RefusedError("An earlier test was not finished. Use --restore first.")
    openwb = await connect(file, make_connection)
    try:
        check(openwb, options)
        test = LiveWriteTest(openwb, options, Backup.create(folder, openwb))
        work = asyncio.create_task(test.change_all())
        # From here on, a signal only ends the changes, never the restoration.
        loop = asyncio.get_running_loop()
        signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
        for number in signals:
            loop.add_signal_handler(number, work.cancel)
        try:
            await asyncio.wait([work])
            if work.cancelled():
                test.failed = True
                print("Interrupted, putting everything back ...")
            elif error := work.exception():
                test.failed = True
                text = error if isinstance(error, RefusedError) else ""
                print(f"Stopped: {type(error).__name__} {text}".rstrip())
            if not await test.restore_all():
                print("Use --restore as soon as openWB can be reached again.")
                return NOT_RESTORED
            same = await test.compare()
        finally:
            for number in signals:
                loop.remove_signal_handler(number)
        return FAILED if test.failed or not same else OK
    finally:
        await openwb.connection.disconnect()


async def restore(
    file: Path,
    folder: Path,
    make_connection: Callable[[ConnectionSettings], OpenWBConnection] = (
        AiomqttConnection
    ),
) -> int:
    """Put back what an earlier test could not."""
    backup = Backup.find_unfinished(folder)
    if backup is None:
        print("There is nothing to put back.")
        return OK
    openwb = await connect(file, make_connection)
    try:
        if openwb.values.get(SERIAL_NUMBER) != backup.content["serial_number"]:
            raise RefusedError("This is not the openWB that the backup belongs to.")
        test = LiveWriteTest(openwb, Options(), backup)
        if not all(map(test._is_unplugged, backup.open)):
            raise RefusedError(
                "A vehicle is plugged in and could start charging. Unplug it first."
            )
        if not await test.restore_all():
            return NOT_RESTORED
        return OK if await test.compare() else FAILED
    finally:
        await openwb.connection.disconnect()


def main(arguments: Sequence[str] | None = None) -> int:
    """Run the test and return the exit code."""
    parser = argparse.ArgumentParser(
        description="Change harmless settings of a REAL openWB and put them back."
    )
    parser.add_argument(
        "--i-have-the-owners-agreement",
        action="store_true",
        dest="agreement",
        help="required: the owner knows what this does and agrees",
    )
    parser.add_argument(
        "--include-grid-power",
        action="store_true",
        help="also lower the maximum grid power by 100 W for a moment",
    )
    parser.add_argument(
        "--allow-charging", action="store_true", help="also while a vehicle charges"
    )
    parser.add_argument(
        "--allow-shared-template",
        action="store_true",
        help="also if a change of the template affects other vehicles",
    )
    parser.add_argument(
        "--restore",
        action="store_true",
        help="only put back what an earlier test could not",
    )
    options = parser.parse_args(arguments)
    if not options.agreement:
        print(
            "Refused: this changes settings of a real openWB. Read "
            "docs/live-write-test.md, ask the owner, and then use "
            "--i-have-the-owners-agreement.",
            file=sys.stderr,
        )
        return REFUSED
    # Log messages and error texts could contain the address.
    logging.disable(logging.CRITICAL)
    allowed = Options(
        grid_power=options.include_grid_power,
        charging=options.allow_charging,
        shared_template=options.allow_shared_template,
    )
    try:
        if options.restore:
            return asyncio.run(restore(ENV_FILE, BACKUP_FOLDER))
        return asyncio.run(run(ENV_FILE, BACKUP_FOLDER, allowed))
    except RefusedError as err:
        print(f"Refused: {err}", file=sys.stderr)
        return REFUSED
    except Exception as err:  # noqa: BLE001 - its text must not be shown
        print(f"The test failed: {type(err).__name__}", file=sys.stderr)
        return FAILED


if __name__ == "__main__":
    sys.exit(main())

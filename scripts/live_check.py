"""Check by hand whether a real openWB sends the topics of SPEC.md.

    .venv/bin/python scripts/live_check.py

It only reads: the connection refuses to publish. It prints topic patterns with
IDs replaced and whether they are present, nothing else about the openWB: no
values, names, address or certificate. It writes no files.

The login comes from ``~/.config/ha-openwb2/openwb.env`` with the lines
OPENWB_HOST, OPENWB_PORT, OPENWB_USERNAME and OPENWB_PASSWORD. The script loads it
itself; do not open the file for it and do not pass a password as an argument.
"""

import argparse
import asyncio
from collections.abc import Callable
import contextlib
import logging
from pathlib import Path
import shlex
import sys
from typing import override

# Not even compiled Python files
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parent.parent))

from custom_components.openwb2.aiomqtt_connection import (  # noqa: E402 - needs the path above
    AiomqttConnection,
)
from custom_components.openwb2.certificate import (  # noqa: E402 - needs the path above
    async_fetch_certificate,
)
from custom_components.openwb2.connection import (  # noqa: E402 - needs the path above
    ConnectionSettings,
    Encryption,
    Message,
    OpenWBConnection,
    topic_matches,
)

ENV_FILE = Path("~/.config/ha-openwb2/openwb.env")
SECONDS = 15.0

# All topics SPEC.md reads (sections 5 to 7), "+" stands for an ID. A test
# compares the list with SPEC.md.
TOPICS = (
    "system/time",
    "system/version",
    "system/serial_number",
    "system/mac_address",
    "system/ip_address",
    "system/security/user_management_active",
    "system/security/access/+",
    "system/device/+/component/+/config",
    "system/io/+/config",
    "general/temporary_charge_templates_active",
    "general/chargemode_config/bat/mode",
    "general/chargemode_config/bat/min_soc",
    "general/chargemode_config/bat/max_soc",
    "general/chargemode_config/bat/power_reserve",
    "general/chargemode_config/bat/power_reserve_active",
    "optional/ep/configured",
    "optional/ep/get/prices",
    "optional/forecast/configured",
    "optional/forecast/get/today_kwh",
    "optional/forecast/get/tomorrow_kwh",
    "chargepoint/get/power",
    "chargepoint/get/imported",
    "chargepoint/+/config",
    "chargepoint/+/get/power",
    "chargepoint/+/get/powers",
    "chargepoint/+/get/currents",
    "chargepoint/+/get/voltages",
    "chargepoint/+/get/daily_imported",
    "chargepoint/+/get/imported",
    "chargepoint/+/get/daily_exported",
    "chargepoint/+/get/exported",
    "chargepoint/+/get/frequency",
    "chargepoint/+/get/phases_in_use",
    "chargepoint/+/get/state_str",
    "chargepoint/+/get/connected_vehicle/config",
    "chargepoint/+/get/connected_vehicle/info",
    "chargepoint/+/get/connected_vehicle/soc",
    "chargepoint/+/get/plug_state",
    "chargepoint/+/get/charge_state",
    "chargepoint/+/get/fault_state",
    "chargepoint/+/get/fault_str",
    "chargepoint/+/set/log",
    "chargepoint/+/set/current",
    "chargepoint/+/set/rfid",
    "chargepoint/+/set/manual_lock",
    "chargepoint/+/set/charge_template",
    "counter/get/hierarchy",
    "counter/set/home_consumption",
    "counter/set/daily_yield_home_consumption",
    "counter/+/get/power",
    "counter/+/get/powers",
    "counter/+/get/currents",
    "counter/+/get/voltages",
    "counter/+/get/frequency",
    "counter/+/get/daily_imported",
    "counter/+/get/daily_exported",
    "counter/+/get/imported",
    "counter/+/get/exported",
    "counter/+/get/fault_state",
    "counter/+/get/fault_str",
    "counter/+/config/max_total_power",
    "pv/config/configured",
    "pv/get/power",
    "pv/get/daily_exported",
    "pv/get/monthly_exported",
    "pv/get/yearly_exported",
    "pv/get/exported",
    "pv/+/get/power",
    "pv/+/get/daily_exported",
    "pv/+/get/monthly_exported",
    "pv/+/get/yearly_exported",
    "pv/+/get/exported",
    "pv/+/get/fault_state",
    "pv/+/get/fault_str",
    "bat/config/configured",
    "bat/get/power",
    "bat/get/soc",
    "bat/get/daily_imported",
    "bat/get/daily_exported",
    "bat/+/get/soc",
    "bat/+/get/power",
    "bat/+/get/daily_imported",
    "bat/+/get/daily_exported",
    "bat/+/get/imported",
    "bat/+/get/exported",
    "bat/+/get/fault_state",
    "bat/+/get/fault_str",
    "consumer/+/module",
    "consumer/+/get/power",
    "consumer/+/get/daily_imported",
    "consumer/+/get/imported",
    "consumer/+/get/state_str",
    "consumer/+/get/powers",
    "consumer/+/get/currents",
    "consumer/+/get/voltages",
    "consumer/+/get/exported",
    "consumer/+/get/charge_state",
    "consumer/+/get/fault_state",
    "consumer/+/get/fault_str",
    "system/current_branch",
    "system/current_commit",
    "system/current_branch_commit",
    "system/available_branches",
    "system/update_in_progress",
    "system/boot_done",
    "io/action/+/config",
    "io/action/+/timestamp",
    "io/states/+/get/digital_input",
    "io/states/+/get/digital_output",
    "io/states/+/get/analog_input",
    "io/states/+/get/analog_output",
    "io/states/+/get/fault_state",
    "io/states/+/get/fault_str",
    "vehicle/+/name",
    "vehicle/+/charge_template",
    "vehicle/template/charge_template/+",
    "vehicle/+/get/soc",
    "vehicle/+/get/range",
    "vehicle/+/get/odometer",
    "vehicle/+/get/soc_timestamp",
    "vehicle/+/get/fault_state",
    "vehicle/+/get/fault_str",
    "vehicle/+/soc_module/config",
    "vehicle/+/soc_module/calculated_soc_state",
)


class ReadOnlyConnection(AiomqttConnection):
    """The connection of the integration, unable to change anything."""

    @override
    async def _publish(self, topic: str, payload: str) -> None:
        raise PermissionError("The live check never writes")


def load_login(file: Path) -> dict[str, str]:
    """Read the settings from lines like NAME=value or NAME='value'."""
    login = {}
    for line in file.expanduser().read_text(encoding="utf-8").splitlines():
        name, separator, value = line.strip().partition("=")
        if separator and not name.startswith("#"):
            # An unpaired quotation mark belongs to the value.
            with contextlib.suppress(ValueError):
                value = " ".join(shlex.split(value))
            login[name.strip()] = value
    return login


async def find_settings(login: dict[str, str]) -> ConnectionSettings:
    """Return encrypted settings that trust the certificate shown now."""
    host, port = login["OPENWB_HOST"], int(login["OPENWB_PORT"])
    return ConnectionSettings(
        host=host,
        port=port,
        encryption=Encryption.PINNED,
        prefix="openWB",
        username=login["OPENWB_USERNAME"],
        password=login["OPENWB_PASSWORD"],
        certificate=await async_fetch_certificate(host, port),
    )


async def find_topics(connection: OpenWBConnection, seconds: float) -> set[str]:
    """Return the topics of the specification that arrive within some seconds."""
    arrived: set[str] = set()

    def received(message: Message) -> None:
        if message.payload:
            arrived.update(
                topic for topic in TOPICS if topic_matches(topic, message.topic)
            )

    for topic in TOPICS:
        connection.subscribe(topic, received)
    await connection.connect()
    try:
        await asyncio.sleep(seconds)
    finally:
        await connection.disconnect()
    return arrived


def report(arrived: set[str]) -> str:
    """Return the only things this script says about an openWB."""
    lines = [
        f"{'present' if topic in arrived else 'missing'}  openWB/{topic}".replace(
            "+", "<id>"
        )
        for topic in TOPICS
    ]
    return "\n".join((*lines, f"{len(arrived)} of {len(TOPICS)} topics present"))


async def check(
    file: Path,
    seconds: float,
    connect: Callable[[ConnectionSettings], OpenWBConnection] = ReadOnlyConnection,
) -> str:
    """Do everything and return what to print."""
    settings = await find_settings(load_login(file))
    return report(await find_topics(connect(settings), seconds))


def main() -> int:
    """Run the check and return the exit code."""
    parser = argparse.ArgumentParser(
        description="Check which topics of SPEC.md a real openWB sends. Only reads."
    )
    parser.add_argument("--seconds", type=float, default=SECONDS, help="time to wait")
    options = parser.parse_args()
    # Log messages and error texts could contain the address.
    logging.disable(logging.CRITICAL)
    try:
        print(asyncio.run(check(ENV_FILE, options.seconds)))
    except Exception as err:  # noqa: BLE001 - its text must not be shown
        print(f"The check failed: {type(err).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

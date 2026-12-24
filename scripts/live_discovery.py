"""Check by hand whether a device would be offered as a discovered openWB.

    .venv/bin/python scripts/live_discovery.py
    .venv/bin/python scripts/live_discovery.py --host <address of another device>

Without an address it looks at your own openWB, which should be offered. With one it
looks at another device, for example a Dimm- & Control-Kit, which should not. It does
the same as the integration after Home Assistant has noticed the device: it connects
without a login and only reads. Whether Home Assistant notices it is not checked.

It prints no address, name or serial number. Only the address of your openWB is taken
from the file that ``live_check.py`` describes, never the login.
"""

import argparse
import asyncio
import logging
from pathlib import Path
import sys

# Not even compiled Python files
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parent.parent))

from custom_components.openwb2.discovery import (  # noqa: E402 - needs the path above
    async_look_at,
)
from scripts.live_check import (  # noqa: E402 - needs the path above
    ENV_FILE,
    load_login,
)


async def check(host: str) -> str:
    """Look at a device and return what to print."""
    if (found := await async_look_at(host)) is None:
        return (
            "Not offered: no supported openWB answers there without a login. It may"
            " also be switched off or unreachable."
        )
    encryption = "without" if found.certificate is None else "with"
    return f"Offered: an openWB {found.probe.version} answers, {encryption} encryption."


def main() -> int:
    """Run the check and return the exit code."""
    parser = argparse.ArgumentParser(
        description="Check whether a device would be offered as openWB. Only reads."
    )
    parser.add_argument("--host", help="another device than your openWB")
    options = parser.parse_args()
    # Log messages and error texts could contain the address.
    logging.disable(logging.CRITICAL)
    try:
        host = options.host or load_login(ENV_FILE)["OPENWB_HOST"]
        print(asyncio.run(check(host)))
    except Exception as err:  # noqa: BLE001 - its text must not be shown
        print(f"The check failed: {type(err).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

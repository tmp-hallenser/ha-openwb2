"""Let a real openWB look for updates once, by hand.

    .venv/bin/python scripts/live_update_search.py --i-have-the-owners-agreement

This sends one command to openWB: the search that its own web page starts too. openWB
then asks GitHub for new versions. NOTHING IS INSTALLED and no setting is changed;
the connection refuses to send anything else.

It prints whether openWB answered and whether there is an update, nothing else about
it. The login comes from the file that ``live_check.py`` describes. Its user needs
the role for support or for the system settings (SPEC.md, section 4).
"""

import argparse
import asyncio
from collections.abc import Callable, Sequence
import logging
from pathlib import Path
import sys
from typing import override

# Not even compiled Python files
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parent.parent))

from custom_components.openwb2.aiomqtt_connection import (  # noqa: E402 - needs the path above
    AiomqttConnection,
)
from custom_components.openwb2.commands import (  # noqa: E402 - needs the path above
    FETCH_VERSIONS,
)
from custom_components.openwb2.connection import (  # noqa: E402 - needs the path above
    ConnectionSettings,
    Message,
    NotAuthorizedError,
    OpenWBConnection,
)
from custom_components.openwb2.const import (  # noqa: E402 - needs the path above
    TOPIC_BOOT_DONE,
    TOPIC_CURRENT_COMMIT,
    TOPIC_LATEST_COMMIT,
    TOPIC_TIME,
    TOPIC_UPDATE_IN_PROGRESS,
)
from custom_components.openwb2.elements import (  # noqa: E402 - needs the path above
    parse_payload,
)
from custom_components.openwb2.versions import (  # noqa: E402 - needs the path above
    commit,
    is_same_commit,
)
from scripts.live_check import (  # noqa: E402 - needs the path above
    ENV_FILE,
    find_settings,
    load_login,
)

# openWB sends the time every 10 seconds, so this shows that it is running.
COLLECT_SECONDS = 15.0
# openWB fetches the versions from the internet before it answers.
ANSWER_SECONDS = 120.0

# Exit codes
OK, FAILED, REFUSED = range(3)


class SearchOnlyConnection(AiomqttConnection):
    """The connection of the integration, able to send only the search."""

    @override
    async def _publish(self, topic: str, payload: str) -> None:
        if topic != FETCH_VERSIONS.topic:
            raise PermissionError("Only the search may be sent")
        await super()._publish(topic, payload)


async def search(
    connection: OpenWBConnection,
    collect: float = COLLECT_SECONDS,
    patience: float = ANSWER_SECONDS,
) -> tuple[int, str]:
    """Search once and return the exit code and what to print."""
    values: dict[str, object] = {}
    running = False
    answered = asyncio.Event()

    def received(message: Message) -> None:
        nonlocal running
        values[message.topic] = parse_payload(message.payload)
        if message.retain:
            return
        if message.topic == TOPIC_TIME:
            running = True
        elif message.topic == TOPIC_LATEST_COMMIT:
            # openWB sends it again after every search, also without a change.
            answered.set()

    for topic in (
        TOPIC_BOOT_DONE,
        TOPIC_CURRENT_COMMIT,
        TOPIC_LATEST_COMMIT,
        TOPIC_TIME,
        TOPIC_UPDATE_IN_PROGRESS,
    ):
        connection.subscribe(topic, received)
    await connection.connect()
    try:
        await asyncio.sleep(collect)
        if (
            not running
            or values.get(TOPIC_BOOT_DONE) is not True
            or values.get(TOPIC_UPDATE_IN_PROGRESS) is not False
        ):
            return REFUSED, "Refused: openWB is not running normally. Nothing was sent."
        answered.clear()
        try:
            await connection.publish(FETCH_VERSIONS.topic, FETCH_VERSIONS.payload)
            async with asyncio.timeout(patience):
                await answered.wait()
        except NotAuthorizedError:
            return FAILED, "NOT ALLOWED: the openWB user lacks the right to search."
        except TimeoutError:
            return (
                FAILED,
                "NOT CONFIRMED: openWB did not answer. A right may be missing.",
            )
    finally:
        await connection.disconnect()
    installed = commit(values.get(TOPIC_CURRENT_COMMIT))
    latest = commit(values.get(TOPIC_LATEST_COMMIT))
    if installed is None or latest is None:
        return FAILED, "openWB answered, but its versions are not readable."
    if is_same_commit(installed, latest):
        return OK, "openWB answered: it is up to date."
    return OK, "openWB answered: its newest version is another one than the installed."


async def run(
    file: Path,
    connect: Callable[[ConnectionSettings], OpenWBConnection] = SearchOnlyConnection,
    collect: float = COLLECT_SECONDS,
    patience: float = ANSWER_SECONDS,
) -> tuple[int, str]:
    """Do everything with the login in a file."""
    settings = await find_settings(load_login(file))
    return await search(connect(settings), collect, patience)


def main(arguments: Sequence[str] | None = None) -> int:
    """Run the search and return the exit code."""
    parser = argparse.ArgumentParser(
        description="Let a REAL openWB look for updates once. Installs nothing."
    )
    parser.add_argument(
        "--i-have-the-owners-agreement",
        action="store_true",
        dest="agreement",
        help="required: the owner knows what this does and agrees",
    )
    if not parser.parse_args(arguments).agreement:
        print(
            "Refused: this sends a command to a real openWB. Ask the owner, and then"
            " use --i-have-the-owners-agreement.",
            file=sys.stderr,
        )
        return REFUSED
    # Log messages and error texts could contain the address.
    logging.disable(logging.CRITICAL)
    try:
        code, text = asyncio.run(run(ENV_FILE))
    except Exception as err:  # noqa: BLE001 - its text must not be shown
        print(f"The search failed: {type(err).__name__}", file=sys.stderr)
        return FAILED
    print(text)
    return code


if __name__ == "__main__":
    sys.exit(main())

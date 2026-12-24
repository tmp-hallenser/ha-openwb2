"""Look at what an openWB sends, during the setup flow and at every start."""

import asyncio
from dataclasses import dataclass, field
import re

from homeassistant.helpers.device_registry import format_mac

from .connection import Message, OpenWBConnection
from .const import (
    MINIMUM_VERSION,
    TESTED_VERSION,
    TOPIC_HIERARCHY,
    TOPIC_MAC_ADDRESS,
    TOPIC_SERIAL_NUMBER,
    TOPIC_TIME,
    TOPIC_USER_MANAGEMENT,
    TOPIC_VERSION,
)
from .elements import (
    ELEMENT_TOPICS,
    Element,
    ElementKey,
    ElementKind,
    parse_element,
    parse_hierarchy,
    parse_payload,
)

# openWB sends its time every 10 seconds; all other values are stored.
TIMEOUT = 12.0
# Missing rights are silent. So once everything required is there and nothing
# else came for this long, the rest is considered missing.
QUIET = 2.0

_IDENTITY_TOPICS = (TOPIC_SERIAL_NUMBER, TOPIC_MAC_ADDRESS)
_TOPICS = (
    TOPIC_VERSION,
    TOPIC_TIME,
    TOPIC_HIERARCHY,
    TOPIC_USER_MANAGEMENT,
    *_IDENTITY_TOPICS,
    *ELEMENT_TOPICS,
)


@dataclass
class ProbeResult:
    """What an openWB sent."""

    values: dict[str, str] = field(default_factory=dict)
    elements: dict[ElementKey, Element] = field(default_factory=dict)

    @property
    def version(self) -> str:
        """Return the version, empty if there is none."""
        return str(parse_payload(self.values.get(TOPIC_VERSION, "")) or "")

    def _text(self, topic: str) -> str:
        return str(parse_payload(self.values.get(topic, "")) or "").strip()

    @property
    def serial_number(self) -> str | None:
        """Return the serial number, if openWB has one."""
        return self._text(TOPIC_SERIAL_NUMBER) or None

    @property
    def mac_address(self) -> str | None:
        """Return the MAC address, if openWB knows it."""
        address = self._text(TOPIC_MAC_ADDRESS)
        return None if address in ("", "unknown") else format_mac(address)

    @property
    def identities(self) -> list[str]:
        """Return serial number and MAC address as far as known, best first."""
        return [found for found in (self.serial_number, self.mac_address) if found]

    @property
    def login_required(self) -> bool:
        """Return whether a client without a login lacks one.

        With active user management, openWB sends such a client no elements except
        the names of the vehicles. Behind a bridge, user management says nothing
        about the user's own broker; if others arrive there, a login would not help.
        """
        user_management = parse_payload(self.values.get(TOPIC_USER_MANAGEMENT, ""))
        return user_management is True and all(
            key.kind is ElementKind.VEHICLE for key in self.elements
        )

    @property
    def missing_topics(self) -> list[str]:
        """Return the required topics that did not arrive."""
        missing = [
            topic
            for topic in (TOPIC_VERSION, TOPIC_TIME, TOPIC_HIERARCHY)
            if topic not in self.values
        ]
        if not any(topic in self.values for topic in _IDENTITY_TOPICS):
            missing.extend(_IDENTITY_TOPICS)
        return missing

    @property
    def missing_elements(self) -> list[ElementKey]:
        """Return the elements of the hierarchy that send nothing."""
        expected = parse_hierarchy(self.values.get(TOPIC_HIERARCHY, "")) or []
        return sorted(set(expected) - self.elements.keys())

    @property
    def complete(self) -> bool:
        """Return whether there is nothing left to wait for."""
        return (
            not self.missing_topics
            and not self.missing_elements
            and TOPIC_USER_MANAGEMENT in self.values
            and all(topic in self.values for topic in _IDENTITY_TOPICS)
        )


def parse_version(version: str) -> tuple[int, int] | None:
    """Return major and minor version, None if it is not a version."""
    match = re.match(r"(\d+)\.(\d+)", version)
    return (int(match[1]), int(match[2])) if match else None


def is_supported(version: str) -> bool:
    """Return whether the integration works with this version at all."""
    parsed = parse_version(version)
    return parsed is not None and parsed >= MINIMUM_VERSION


def is_untested(version: str) -> bool:
    """Return whether the version is newer than the tested one."""
    parsed = parse_version(version)
    return parsed is not None and parsed > TESTED_VERSION


async def async_probe(
    connection: OpenWBConnection, *, all_elements: bool = False
) -> ProbeResult:
    """Collect what an openWB sends over an open connection.

    Vehicles and I/O devices are not in the hierarchy, so nobody knows whether one is
    missing. For all elements, wait until nothing comes any more.
    """
    result = ProbeResult()
    news = asyncio.Event()

    def received(message: Message) -> None:
        if not message.payload:
            return
        if element := parse_element(message.topic, message.payload):
            result.elements[element.key] = element
        else:
            result.values[message.topic] = message.payload
        news.set()

    unsubscribe = [connection.subscribe(topic, received) for topic in _TOPICS]
    try:
        async with asyncio.timeout(TIMEOUT):
            while all_elements or not result.complete:
                quiet = TIMEOUT if result.missing_topics else QUIET
                news.clear()
                async with asyncio.timeout(quiet):
                    await news.wait()
    except TimeoutError:
        pass
    finally:
        for function in unsubscribe:
            function()
    return result

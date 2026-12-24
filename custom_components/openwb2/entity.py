"""What all entities share.

A platform describes its entities with subclasses of OpenWBEntityDescription and
passes them to async_add_described_entities. Everything else - devices, unique
IDs, new elements, availability, subscriptions - is done here.
"""

from abc import abstractmethod
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
import re
from typing import Self, override

from homeassistant.core import callback
from homeassistant.helpers.entity import Entity, EntityDescription
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .connection import Message, OpenWBConnectionError
from .const import TOPIC_HIERARCHY
from .elements import (
    Element,
    ElementKey,
    ElementKind,
    grid_meter,
    parse_hierarchy,
    parse_payload,
)
from .hub import OpenWBConfigEntry, OpenWBHub


@dataclass(frozen=True, kw_only=True)
class Condition:
    """An entity exists only while a topic says so."""

    # Relative to the prefix, "{element}" stands for the topic of the element
    topic: str
    # Gets the payload and the element. None: this payload says nothing about it.
    met: Callable[[str, Element | None], bool | None]


def _is_true(payload: str, _element: Element | None) -> bool | None:
    content = parse_payload(payload)
    return content if isinstance(content, bool) else None


def _is_grid_meter(payload: str, element: Element | None) -> bool | None:
    hierarchy = parse_hierarchy(payload)
    if hierarchy is None or element is None:
        return None
    return grid_meter(hierarchy) == element.key


def _has_manual_soc(payload: str, _element: Element | None) -> bool | None:
    content = parse_payload(payload)
    return content.get("type") == "manual" if isinstance(content, dict) else None


PV_CONFIGURED = Condition(topic="pv/config/configured", met=_is_true)
BATTERY_CONFIGURED = Condition(topic="bat/config/configured", met=_is_true)
PRICES_CONFIGURED = Condition(topic="optional/ep/configured", met=_is_true)
FORECAST_CONFIGURED = Condition(topic="optional/forecast/configured", met=_is_true)
GRID_METER = Condition(topic=TOPIC_HIERARCHY, met=_is_grid_meter)
MANUAL_SOC = Condition(topic="{element}/soc_module/config", met=_has_manual_soc)


@dataclass(frozen=True, kw_only=True)
class OpenWBEntityDescription(EntityDescription):
    """Describes an entity.

    The key is part of the unique ID and never changes. It is also the key of the
    texts and icons.
    """

    # The kind of element it belongs to, None for openWB itself
    kind: ElementKind | None
    # Topics it reads: relative to the element, for openWB itself to the prefix
    topics: tuple[str, ...]
    condition: Condition | None = None
    # The state can be anything, for example a name or a tag made of digits
    free_text: bool = False
    # If set, this describes one entity for each input or output of an I/O device:
    # ("input", "digital") is where the configuration of the device lists them.
    pins: tuple[str, str] | None = None
    # The input or output that an entity belongs to, set by for_pin()
    pin: str | None = None

    def for_pin(self, pin: str) -> Self:
        """Describe the entity of one input or output."""
        return replace(self, key=f"{self.key}_{pin}", translation_key=self.key, pin=pin)


def parse_pins(payload: str, where: tuple[str, str]) -> list[str] | None:
    """Return the names of the inputs or outputs, None if they are not known.

    They are fixed words in openWB's source, such as DI1, and cannot be changed
    there. Anything else is left out, because they become part of unique IDs.
    """
    content = parse_payload(payload)
    if not isinstance(content, dict):
        return None
    direction = content.get(where[0])
    pins = direction.get(where[1]) if isinstance(direction, dict) else None
    if not isinstance(pins, dict):
        return []
    return [pin for pin in pins if re.fullmatch(r"[A-Za-z]\w{0,31}", pin, re.ASCII)]


class OpenWBEntity(Entity):
    """An entity that shows values of openWB.

    Platforms declare entity_description with the type of their description.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    entity_description: OpenWBEntityDescription

    def __init__(
        self,
        hub: OpenWBHub,
        description: OpenWBEntityDescription,
        element: Element | None,
    ) -> None:
        """Attach the entity to the device of its element or of openWB itself."""
        self.entity_description = description
        self.element = element
        # The last payload of each topic, for the diagnostics
        self.received: dict[str, str] = {}
        self._hub = hub
        self._attr_translation_key = description.translation_key or description.key
        if description.pin is not None:
            self._attr_translation_placeholders = {"pin": description.pin}
        self._attr_unique_id = hub.entity_unique_id(element, description.key)
        if element is None:
            self._base_topic = ""
            self._attr_device_info = hub.device_info
        else:
            self._base_topic = f"{element.base_topic}/"
            self._attr_device_info = hub.element_device_info(element.key)

    @property
    @override
    def available(self) -> bool:
        return super().available and self._hub.available

    @override
    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._hub.async_add_availability_listener(self.async_write_ha_state)
        )
        self.async_on_remove(
            self._hub.connection.add_state_listener(self._connection_changed)
        )
        self._subscribe()

    @callback
    def _subscribe(self) -> None:
        """Ask for the topics of the description."""
        for topic in self.entity_description.topics:
            self.async_on_remove(
                self._hub.connection.subscribe(
                    f"{self._base_topic}{topic}", self._message_received
                )
            )

    @callback
    def _message_received(self, message: Message) -> None:
        topic = message.topic.removeprefix(self._base_topic)
        self.received[topic] = message.payload
        self._process(topic, message.payload)
        self.async_write_ha_state()

    @callback
    def _connection_changed(
        self, connected: bool, _error: OpenWBConnectionError | None
    ) -> None:
        """Forget all values when the connection is lost.

        The broker sends them again. What it no longer has must not come back as
        if it were still true. Nothing is written, as the entity is unavailable.
        """
        if not connected:
            for topic in self.received:
                self._process(topic, "")
            self.received.clear()

    @abstractmethod
    def _process(self, topic: str, payload: str) -> None:
        """Take over a value. The topic is written as in the description.

        An empty payload means that openWB no longer has this value.
        """


@callback
def async_add_described_entities[DescriptionT: OpenWBEntityDescription](
    entry: OpenWBConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    descriptions: Iterable[DescriptionT],
    create: Callable[[OpenWBHub, DescriptionT, Element | None], Entity],
) -> None:
    """Add the described entities to openWB and to all elements with a device."""
    hub = entry.runtime_data
    descriptions = tuple(descriptions)
    # What ends the subscriptions for the conditions of an element
    watched: dict[ElementKey | None, list[Callable[[], None]]] = {}

    @callback
    def add(element: Element | None) -> None:
        kind = None if element is None else element.key.kind
        own = [description for description in descriptions if description.kind is kind]
        async_add_entities(
            create(hub, description, element)
            for description in own
            if description.condition is None and description.pins is None
        )
        watched[None if element is None else element.key] = [
            watch(element, condition, [d for d in own if d.condition == condition])
            for condition in dict.fromkeys(description.condition for description in own)
            if condition is not None
        ]
        if element is not None:
            watched[element.key] += [
                watch_pins(element, description, description.pins)
                for description in own
                if description.pins is not None
            ]

    @callback
    def watch(
        element: Element | None, condition: Condition, optional: list[DescriptionT]
    ) -> Callable[[], None]:
        """Add or remove entities when their condition changes."""
        exists = False

        @callback
        def received(message: Message) -> None:
            nonlocal exists
            met = condition.met(message.payload, element)
            if met is True and not exists:
                exists = True
                async_add_entities(
                    create(hub, description, element) for description in optional
                )
            elif met is False:
                exists = False
                # They can also be left from an earlier start.
                hub.async_remove_entities(
                    {hub.entity_unique_id(element, d.key) for d in optional}
                )

        base = "" if element is None else element.base_topic
        return hub.connection.subscribe(
            condition.topic.replace("{element}", base), received
        )

    @callback
    def watch_pins(
        element: Element, description: DescriptionT, where: tuple[str, str]
    ) -> Callable[[], None]:
        """Add and remove entities with the inputs or outputs of an I/O device."""
        existing: set[str] = set()

        @callback
        def received(message: Message) -> None:
            nonlocal existing
            pins = parse_pins(message.payload, where)
            if pins is None:
                return
            async_add_entities(
                create(hub, description.for_pin(pin), element)
                for pin in pins
                if pin not in existing
            )
            existing = set(pins)
            # They can also be left from an earlier start.
            hub.async_remove_other_entities(
                hub.entity_unique_id(element, f"{description.key}_"),
                {
                    hub.entity_unique_id(element, description.for_pin(p).key)
                    for p in pins
                },
            )

        return hub.connection.subscribe(element.config_topic, received)

    @callback
    def stop_watching(keys: Iterable[ElementKey | None]) -> None:
        for key in keys:
            for unsubscribe in watched.pop(key):
                unsubscribe()

    @callback
    def elements_changed() -> None:
        """Forget elements that lost their device; it can come back."""
        added = hub.added_elements
        stop_watching([key for key in watched if key is not None and key not in added])

    add(None)
    entry.async_on_unload(hub.async_add_element_listener(add))
    entry.async_on_unload(hub.async_add_change_listener(elements_changed))
    entry.async_on_unload(lambda: stop_watching(list(watched)))

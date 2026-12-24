"""What an openWB consists of: chargepoints, counters, batteries and so on."""

from dataclasses import dataclass
from enum import StrEnum
import json
import re
from typing import Self


class ElementKind(StrEnum):
    """Kinds of elements. The values are part of unique IDs and never change."""

    CHARGEPOINT = "chargepoint"
    COUNTER = "counter"
    BATTERY = "battery"
    INVERTER = "inverter"
    CONSUMER = "consumer"
    VEHICLE = "vehicle"
    # A device with inputs and outputs, for example openWB's Dimm- & Control-Kit
    IO = "io"


# Where the values of an element are found: <branch>/<id>/...
BRANCHES = {
    ElementKind.CHARGEPOINT: "chargepoint",
    ElementKind.COUNTER: "counter",
    ElementKind.BATTERY: "bat",
    ElementKind.INVERTER: "pv",
    ElementKind.CONSUMER: "consumer",
    ElementKind.VEHICLE: "vehicle",
    ElementKind.IO: "io/states",
}

# Names of the kinds in openWB's hierarchy
_HIERARCHY_TYPES = {
    "cp": ElementKind.CHARGEPOINT,
    "counter": ElementKind.COUNTER,
    "bat": ElementKind.BATTERY,
    "inverter": ElementKind.INVERTER,
    "consumer": ElementKind.CONSUMER,
}

# The topics that show that an element exists
ELEMENT_TOPICS = (
    "chargepoint/+/config",
    "system/device/+/component/+/config",
    "consumer/+/module",
    "vehicle/+/name",
    "system/io/+/config",
)

_TOPIC_PATTERNS: tuple[tuple[re.Pattern[str], ElementKind | None], ...] = (
    (re.compile(r"chargepoint/(\d+)/config"), ElementKind.CHARGEPOINT),
    (re.compile(r"consumer/(\d+)/module"), ElementKind.CONSUMER),
    (re.compile(r"vehicle/(\d+)/name"), ElementKind.VEHICLE),
    (re.compile(r"system/io/(\d+)/config"), ElementKind.IO),
    # The kind of a component is in the payload.
    (re.compile(r"system/device/\d+/component/(\d+)/config"), None),
)


@dataclass(frozen=True, order=True)
class ElementKey:
    """Identifies an element within one openWB."""

    kind: ElementKind
    id: int

    def __str__(self) -> str:
        """Return the form used in device identifiers and unique IDs."""
        return f"{self.kind}_{self.id}"

    @classmethod
    def parse(cls, text: str) -> Self | None:
        """Read this form again, None if it is something else."""
        kind, _, number = text.partition("_")
        if kind not in ElementKind or not re.fullmatch(r"\d+", number, re.ASCII):
            return None
        return cls(ElementKind(kind), int(number))


@dataclass(frozen=True)
class Element:
    """An element with the name it has in openWB, if it has one."""

    key: ElementKey
    name: str | None
    # The topic it was found through; openWB clears it when it is deleted.
    config_topic: str

    @property
    def base_topic(self) -> str:
        """Return the topic below which the values are found."""
        return f"{BRANCHES[self.key.kind]}/{self.key.id}"


def parse_payload(payload: str) -> object:
    """Return the content of a payload, None if it is empty or not JSON."""
    try:
        return json.loads(payload)
    except ValueError, RecursionError:
        return None


def parse_element(topic: str, payload: str) -> Element | None:
    """Return the element that a message describes."""
    content = parse_payload(payload)
    found = next(
        (
            (match, kind)
            for pattern, kind in _TOPIC_PATTERNS
            if (match := pattern.fullmatch(topic))
        ),
        None,
    )
    if found is None:
        return None
    match, kind = found
    if kind is ElementKind.VEHICLE:
        # The topic contains only the name.
        name = content
    elif isinstance(content, dict):
        name = content.get("name")
        kind = kind or _component_kind(str(content.get("type")))
    else:
        return None
    if kind is None or content is None:
        return None
    name = name.strip() if isinstance(name, str) else None
    return Element(ElementKey(kind, int(match[1])), name or None, topic)


def _component_kind(component_type: str) -> ElementKind | None:
    """Return the kind of a component. Its type can be longer, e.g. counter_grid."""
    for name in ("bat", "counter", "inverter"):
        if name in component_type:
            return _HIERARCHY_TYPES[name]
    return None


def parse_hierarchy(payload: str) -> list[ElementKey] | None:
    """Return all elements of the hierarchy, None if it is not usable."""
    content = parse_payload(payload)
    if not isinstance(content, list):
        return None
    keys = []
    nodes = list(content)
    while nodes:
        node = nodes.pop(0)
        if not isinstance(node, dict):
            continue
        kind = _HIERARCHY_TYPES.get(str(node.get("type")))
        if kind is not None and isinstance(node.get("id"), int):
            keys.append(ElementKey(kind, node["id"]))
        if isinstance(children := node.get("children"), list):
            nodes.extend(children)
    return keys


def grid_meter(hierarchy: list[ElementKey]) -> ElementKey | None:
    """Return the grid meter, which is the first entry of the hierarchy.

    An openWB that is controlled by another one can start with a chargepoint
    and has no grid meter then.
    """
    if hierarchy and hierarchy[0].kind is ElementKind.COUNTER:
        return hierarchy[0]
    return None

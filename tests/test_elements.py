"""Test how elements are recognised."""

import json

import pytest

from custom_components.openwb2.elements import (
    Element,
    ElementKey,
    ElementKind,
    grid_meter,
    parse_element,
    parse_hierarchy,
)

COMPONENT = "system/device/1/component/7/config"


@pytest.mark.parametrize(
    ("topic", "content", "kind", "name", "base_topic"),
    [
        (
            "chargepoint/7/config",
            {"name": " Garage "},
            ElementKind.CHARGEPOINT,
            "Garage",
            "chargepoint/7",
        ),
        (
            COMPONENT,
            {"name": "A", "type": "counter_x"},
            ElementKind.COUNTER,
            "A",
            "counter/7",
        ),
        (COMPONENT, {"name": "A", "type": "bat"}, ElementKind.BATTERY, "A", "bat/7"),
        (
            COMPONENT,
            {"name": "A", "type": "inverter_x"},
            ElementKind.INVERTER,
            "A",
            "pv/7",
        ),
        ("consumer/7/module", {"type": "x"}, ElementKind.CONSUMER, None, "consumer/7"),
        ("vehicle/7/name", "Car", ElementKind.VEHICLE, "Car", "vehicle/7"),
        ("vehicle/7/name", "", ElementKind.VEHICLE, None, "vehicle/7"),
    ],
)
def test_parse_element(
    topic: str, content: object, kind: ElementKind, name: str | None, base_topic: str
) -> None:
    """Every kind is recognised by its topic, components also by their type."""
    element = parse_element(topic, json.dumps(content))
    assert element == Element(ElementKey(kind, 7), name, topic)
    assert element.base_topic == base_topic


@pytest.mark.parametrize(
    ("topic", "payload"),
    [
        ("system/version", '"2.4.0"'),
        ("vehicle/template/name", '"x"'),
        ("vehicle/1/name", "null"),
        ("vehicle/1/name", "no JSON"),
        ("consumer/1/module", "null"),
        ("chargepoint/1/config", "[]"),
        (COMPONENT, '{"name": "x", "type": "something_new"}'),
        (COMPONENT, '{"name": "x"}'),
    ],
)
def test_parse_element_ignores(topic: str, payload: str) -> None:
    """Anything else is not an element."""
    assert parse_element(topic, payload) is None


def test_hierarchy() -> None:
    """The tree is searched completely, the grid meter is its first entry."""
    keys = parse_hierarchy(
        json.dumps(
            [
                {
                    "id": 4,
                    "type": "counter",
                    "children": [
                        {
                            "id": 2,
                            "type": "counter",
                            "children": [{"id": 3, "type": "cp"}],
                        },
                        {"id": 5, "type": "something_new", "children": []},
                        "nonsense",
                    ],
                },
                {"id": 6, "type": "bat", "children": []},
            ]
        )
    )
    assert keys is not None
    assert set(map(str, keys)) == {
        "counter_4",
        "counter_2",
        "chargepoint_3",
        "battery_6",
    }
    assert grid_meter(keys) == ElementKey(ElementKind.COUNTER, 4)


def test_no_grid_meter() -> None:
    """A hierarchy can be empty or start with a chargepoint."""
    assert grid_meter([]) is None
    assert grid_meter([ElementKey(ElementKind.CHARGEPOINT, 1)]) is None
    assert parse_hierarchy("{}") is None

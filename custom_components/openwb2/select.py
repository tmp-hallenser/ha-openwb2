"""Choices (SPEC.md, sections 7.1, 7.3, 7.4 and 7.7)."""

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import override

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .charge_template import PLAN, TemplatePath, is_same
from .commands import BATTERY_MODES
from .const import DOMAIN
from .control import TEMPLATE_TOPIC, OpenWBControl, OpenWBControlDescription
from .elements import Element, ElementKind
from .entity import async_add_described_entities
from .hub import OpenWBConfigEntry
from .values import Reader, field, number, read_or_unknown

# Values are pushed, and quick changes are combined into one charge template.
PARALLEL_UPDATES = 0

# The modes that can be selected
CHARGE_MODES = (
    "instant_charging",
    "pv_charging",
    "eco_charging",
    "scheduled_charging",
    "stop",
)
LIMITS = ("none", "soc", "amount")
AUTOMATIC = "automatic"
PHASES: Mapping[str, int] = {"1": 1, "3": 3}
PHASES_OR_AUTOMATIC: Mapping[str, int] = {AUTOMATIC: 0, **PHASES}


def _choice(content: object) -> object:
    """Read a choice. What is not among the options is unknown later."""
    return content


@dataclass(frozen=True, kw_only=True)
class OpenWBSelectDescription(OpenWBControlDescription, SelectEntityDescription):
    """Describes a choice."""

    value: Reader[object] = _choice
    # What openWB stores for each option
    choices: Mapping[str, str | int]


def _setting(
    key: str, path: TemplatePath, choices: Mapping[str, str | int] | Iterable[str]
) -> OpenWBSelectDescription:
    """Describe a choice in the charge template."""
    if not isinstance(choices, Mapping):
        choices = {choice: choice for choice in choices}
    return OpenWBSelectDescription(
        key=key,
        kind=ElementKind.CHARGEPOINT,
        topics=(TEMPLATE_TOPIC,),
        path=path,
        choices=choices,
    )


def _limits() -> Iterator[OpenWBSelectDescription]:
    """Describe which limit applies in the three charge modes that have one."""
    for mode in ("instant", "pv", "eco"):
        path = ("chargemode", f"{mode}_charging", "limit", "selected")
        yield _setting(f"{mode}_limit", path, LIMITS)


SELECTS = (
    OpenWBSelectDescription(
        key="battery_mode",
        kind=None,
        topics=("general/chargemode_config/bat/mode",),
        command="general/chargemode_config/bat/mode",
        choices={mode: mode for mode in BATTERY_MODES},
        entity_category=EntityCategory.CONFIG,
    ),
    _setting("charge_mode", ("chargemode", "selected"), CHARGE_MODES),
    _setting(
        "instant_phases", ("chargemode", "instant_charging", "phases_to_use"), PHASES
    ),
    _setting(
        "pv_phases",
        ("chargemode", "pv_charging", "phases_to_use"),
        PHASES_OR_AUTOMATIC,
    ),
    _setting(
        "pv_min_soc_phases",
        ("chargemode", "pv_charging", "phases_to_use_min_soc"),
        PHASES_OR_AUTOMATIC,
    ),
    _setting(
        "eco_phases",
        ("chargemode", "eco_charging", "phases_to_use"),
        PHASES_OR_AUTOMATIC,
    ),
    *_limits(),
    _setting("plan_limit", (*PLAN, "limit", "selected"), ("soc", "amount")),
    _setting("plan_phases", (*PLAN, "phases_to_use"), PHASES_OR_AUTOMATIC),
    _setting("plan_phases_pv", (*PLAN, "phases_to_use_pv"), PHASES_OR_AUTOMATIC),
)

VEHICLE = OpenWBSelectDescription(
    key="vehicle",
    kind=ElementKind.CHARGEPOINT,
    topics=("config",),
    command="config/ev",
    value=field("ev", number),
    # The vehicles that openWB has
    choices={},
    free_text=True,
)

CHARGE_TEMPLATE = OpenWBSelectDescription(
    key="charge_template",
    kind=ElementKind.VEHICLE,
    topics=("charge_template",),
    command="charge_template",
    value=number,
    # The templates that openWB has
    choices={},
    free_text=True,
    entity_category=EntityCategory.CONFIG,
)


class OpenWBSelect(OpenWBControl, SelectEntity):
    """A setting with a fixed list of options."""

    entity_description: OpenWBSelectDescription
    _stored: object = None

    @property
    def _choices(self) -> Mapping[str, str | int]:
        return self.entity_description.choices

    @property
    @override
    def options(self) -> list[str]:
        """Return what can be chosen."""
        return list(self._choices)

    @property
    @override
    def current_option(self) -> str | None:
        """Return the option that openWB has, None if it is none of ours."""
        return next(
            (
                option
                for option, stored in self._choices.items()
                if is_same(stored, self._stored)
            ),
            None,
        )

    @override
    def _process(self, topic: str, payload: str) -> None:
        self._stored = read_or_unknown(self.entity_description.value, payload)

    @override
    async def async_select_option(self, option: str) -> None:
        if option not in self._choices:
            # Home Assistant checks this too, but vehicles come and go.
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="unknown_option"
            )
        await self._async_change(self._choices[option])


class OpenWBVehicleSelect(OpenWBSelect):
    """The vehicle that is assigned to a chargepoint."""

    @property
    @override
    def _choices(self) -> Mapping[str, str | int]:
        # Also vehicles without a device: openWB can assign them all the same.
        return vehicle_options(self._hub.elements.values())

    @override
    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._hub.async_add_change_listener(self._vehicles_changed)
        )

    @callback
    def _vehicles_changed(self) -> None:
        self.async_write_ha_state()


class OpenWBTemplateSelect(OpenWBSelect):
    """The charge template that a vehicle uses."""

    @property
    @override
    def _choices(self) -> Mapping[str, str | int]:
        return unambiguous(self._hub.templates.names)

    @override
    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._hub.templates.async_add_listener(self._templates_changed)
        )

    @callback
    def _templates_changed(self) -> None:
        self.async_write_ha_state()

    @override
    async def async_select_option(self, option: str) -> None:
        # No setting may be sent into the old template while openWB replaces it.
        async with self._hub.templates.lock:
            await super().async_select_option(option)


def vehicle_options(elements: Iterable[Element]) -> dict[str, int]:
    """Return an unambiguous name for each vehicle, with its ID."""
    return unambiguous(
        {
            element.key.id: element.name or ""
            for element in elements
            if element.key.kind is ElementKind.VEHICLE
        }
    )


def unambiguous(names: Mapping[int, str]) -> dict[str, int]:
    """Return a different option for each ID, with the ID.

    Names can be equal or empty. If one is not unique, the ID is added. A name can
    also look like another one with its ID; then all get their ID, which makes
    them different in any case. So an option never changes its meaning: it
    disappears as soon as it could mean two things.
    """
    names = dict(sorted(names.items()))
    with_id = {
        number: f"{name} ({number})" if name else f"ID {number}"
        for number, name in names.items()
    }
    count = Counter(names.values())
    options = {
        number: name if name and count[name] == 1 else with_id[number]
        for number, name in names.items()
    }
    if len(set(options.values())) < len(options):
        options = with_id
    return {option: number for number, option in options.items()}


async def async_setup_entry(
    _hass: HomeAssistant,
    entry: OpenWBConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the choices."""
    async_add_described_entities(entry, async_add_entities, SELECTS, OpenWBSelect)
    async_add_described_entities(
        entry, async_add_entities, (VEHICLE,), OpenWBVehicleSelect
    )
    async_add_described_entities(
        entry, async_add_entities, (CHARGE_TEMPLATE,), OpenWBTemplateSelect
    )

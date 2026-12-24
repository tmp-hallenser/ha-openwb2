"""The options: which elements have a device, and which wallboxes may use 32 A."""

from typing import Any

from homeassistant.config_entries import ConfigFlowResult, OptionsFlowWithReload
from homeassistant.core import callback
import probatio

from .const import CONF_CHARGEPOINTS_32A, CONF_DEVICES
from .elements import ElementKey, ElementKind
from .hub import OpenWBConfigEntry, loaded_hub
from .selection import (
    ElementState,
    Selection,
    async_devices,
    async_labels,
    element_selector,
    parse_ticked,
)


class OpenWBOptionsFlow(OptionsFlowWithReload):
    """Ask for the devices and then for the limits of the chargepoints among them.

    The forms can stay open for long. Meanwhile openWB can add and delete elements and
    the user can delete devices, so only what was changed in the form is stored.
    """

    config_entry: OpenWBConfigEntry

    # What was ticked when the form was shown
    _before: set[ElementKey]
    # What the user has changed
    _added: set[ElementKey]
    _declined: set[ElementKey]
    _labels: dict[ElementKey, str]

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show all elements known so far."""
        if user_input is not None:
            ticked = parse_ticked(user_input[CONF_DEVICES])
            self._added = ticked - self._before
            self._declined = self._before - ticked
            if any(key.kind is ElementKind.CHARGEPOINT for key in ticked):
                return await self.async_step_current_limit()
            return self._finish()
        self._labels = await async_labels(self.hass, self._names())
        if not self._labels:
            return self.async_abort(reason="no_devices")
        added = Selection.from_entry(self.config_entry).added
        self._before = {key for key in self._labels if key in added}
        # What nobody has decided about is not ticked. It stays so unless it is ticked.
        field = probatio.Required(
            CONF_DEVICES, default=[str(key) for key in sorted(self._before)]
        )
        options = {str(key): label for key, label in self._labels.items()}
        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema({field: element_selector(options)}),
            last_step=False,
        )

    async def async_step_current_limit(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask which of the chosen chargepoints may use 32 A."""
        chosen = (self._before | self._added) - self._declined
        labels = {
            str(key.id): label
            for key, label in self._labels.items()
            if key in chosen and key.kind is ElementKind.CHARGEPOINT
        }
        stored = {
            str(n) for n in self.config_entry.options.get(CONF_CHARGEPOINTS_32A, ())
        }
        if user_input is not None:
            # A chargepoint without a device keeps its limit until it is added again.
            declined = {
                str(key.id)
                for key in Selection.from_entry(self.config_entry).declined
                | self._declined
                if key.kind is ElementKind.CHARGEPOINT and str(key.id) not in labels
            }
            ticked = {*user_input[CONF_CHARGEPOINTS_32A], *(stored & declined)}
            return self._finish(sorted(map(int, ticked)))
        field = probatio.Required(
            CONF_CHARGEPOINTS_32A,
            default=[number for number in labels if number in stored],
        )
        return self.async_show_form(
            step_id="current_limit",
            data_schema=probatio.Schema({field: element_selector(labels)}),
        )

    @callback
    def _names(self) -> dict[ElementKey, str | None]:
        """Return the names of all elements that openWB has, as far as known.

        Without a connection they come from the devices. Declined elements have none,
        so they are shown by their number then.
        """
        hub = loaded_hub(self.config_entry)
        selection = Selection.from_entry(self.config_entry)
        elements = hub.elements if hub else {}
        devices = async_devices(self.hass, self.config_entry)
        names: dict[ElementKey, str | None] = {}
        for key in {*elements, *selection.added, *selection.declined}:
            if key not in selection.added and hub and not hub.may_have(key):
                continue
            names[key] = elements[key].name if key in elements else None
            if (device := devices.get(key)) is not None:
                names[key] = device.name_by_user or names[key] or device.name
        return names

    @callback
    def _finish(self, chargepoints_32a: list[int] | None = None) -> ConfigFlowResult:
        """Store the changes. Home Assistant reloads the entry then."""
        hub = loaded_hub(self.config_entry)
        selection = Selection.from_entry(self.config_entry)
        # openWB may have deleted some of them meanwhile.
        selection = selection.changed(
            added={
                key
                for key in self._added
                if selection.state(key) is not ElementState.NEW
                or hub is None
                or hub.may_have(key)
            },
            declined=self._declined & selection.added,
        )
        options = {**self.config_entry.options, **selection.as_options()}
        if chargepoints_32a is not None:
            options[CONF_CHARGEPOINTS_32A] = chargepoints_32a
        return self.async_create_entry(data=options)

"""Dialogs that solve a problem directly from its repair notice."""

from typing import cast

from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from .certificate import fingerprint
from .const import CONF_CERTIFICATE


class CertificateRepairFlow(RepairsFlow):
    """Trust the certificate that openWB shows now."""

    def __init__(self, entry_id: str, stored: str, seen: str) -> None:
        """Keep the certificate of the notice, so exactly this one is trusted."""
        self._entry_id = entry_id
        self._stored = stored
        self._seen = seen

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Start the dialog."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Show both fingerprints and store the new certificate if confirmed."""
        entries = self.hass.config_entries
        entry = entries.async_get_known_entry(self._entry_id)
        if user_input is None:
            return self.async_show_form(
                step_id="confirm",
                description_placeholders={
                    # All entries have the same title until the user changes it.
                    "title": entry.title,
                    "host": entry.data[CONF_HOST],
                    "stored": fingerprint(self._stored),
                    "seen": fingerprint(self._seen),
                },
            )
        entries.async_update_entry(
            entry, data={**entry.data, CONF_CERTIFICATE: self._seen}
        )
        entries.async_schedule_reload(self._entry_id)
        return self.async_create_entry(data={})


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Return the dialog of a notice. Only the certificate has one."""
    values = cast(dict[str, str], data)
    return CertificateRepairFlow(values["entry_id"], values["stored"], values["seen"])

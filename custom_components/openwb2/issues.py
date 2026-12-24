"""Repair notices. The dialog for a changed certificate is in repairs.py."""

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN, TESTED_VERSION


def _certificate_issue(entry_id: str) -> str:
    return f"certificate_changed_{entry_id}"


def _version_issue(entry_id: str) -> str:
    return f"untested_version_{entry_id}"


def _update_issue(entry_id: str) -> str:
    return f"update_failed_{entry_id}"


def _search_issue(entry_id: str) -> str:
    return f"search_refused_{entry_id}"


@callback
def async_report_refused_search(
    hass: HomeAssistant, entry_id: str, error: HomeAssistantError
) -> None:
    """Tell that the user may not search for updates. The error says why."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        _search_issue(entry_id),
        is_fixable=False,
        # The next search can be a day away.
        is_persistent=True,
        severity=ir.IssueSeverity.WARNING,
        # There is one text for each reason.
        translation_key=f"search_{error.translation_key}",
        translation_placeholders=error.translation_placeholders,
    )


@callback
def async_search_not_refused(hass: HomeAssistant, entry_id: str) -> None:
    """Remove the notice, because the search is allowed or not wanted."""
    ir.async_delete_issue(hass, DOMAIN, _search_issue(entry_id))


@callback
def async_report_failed_update(hass: HomeAssistant, entry_id: str) -> None:
    """Tell that an update failed while nobody waited for it."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        _update_issue(entry_id),
        is_fixable=False,
        # It is shown once more after another restart, in case nobody saw it.
        is_persistent=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key="update_failed",
    )


@callback
def async_update_not_failed(hass: HomeAssistant, entry_id: str) -> None:
    """Remove the notice about a failed update."""
    ir.async_delete_issue(hass, DOMAIN, _update_issue(entry_id))


@callback
def async_report_certificate(
    hass: HomeAssistant, entry_id: str, *, title: str, stored: str, seen: str
) -> None:
    """Ask whether the certificate that was seen can be trusted."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        _certificate_issue(entry_id),
        data={"entry_id": entry_id, "stored": stored, "seen": seen},
        is_fixable=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key="certificate_changed",
        translation_placeholders={"title": title},
    )


@callback
def async_certificate_accepted(hass: HomeAssistant, entry_id: str) -> None:
    """Remove the notice, because the stored certificate works."""
    ir.async_delete_issue(hass, DOMAIN, _certificate_issue(entry_id))


@callback
def async_report_untested_version(
    hass: HomeAssistant, entry_id: str, version: str
) -> None:
    """Tell that this version of openWB is newer than the tested one."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        _version_issue(entry_id),
        is_fixable=False,
        learn_more_url="https://github.com/tmp-hallenser/ha-openwb2/releases",
        severity=ir.IssueSeverity.WARNING,
        translation_key="untested_version",
        translation_placeholders={
            "version": version,
            "tested": ".".join(map(str, TESTED_VERSION)),
        },
    )


@callback
def async_version_tested(hass: HomeAssistant, entry_id: str) -> None:
    """Remove the notice about the version."""
    ir.async_delete_issue(hass, DOMAIN, _version_issue(entry_id))

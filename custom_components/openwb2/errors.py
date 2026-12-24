"""Why a control did not work, as errors that Home Assistant can translate."""

from enum import StrEnum

from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN


class Failure(StrEnum):
    """Reasons why openWB did not take over a change. Values are translation keys."""

    NOT_AVAILABLE = "cannot_connect"
    # Sent, but openWB never answered
    NOT_CONFIRMED = "not_confirmed"
    # The broker answered that the user has no right to do this
    NOT_AUTHORIZED = "not_authorized"
    # Maybe sent, but the answer cannot arrive any more
    CONNECTION_LOST = "connection_lost"
    TEMPLATE_MISSING = "template_missing"
    TEMPLATE_CHANGED = "template_changed"
    SETTING_MISSING = "setting_missing"
    # Searching for updates of openWB and installing them
    SEARCH_NOT_CONFIRMED = "search_not_confirmed"
    UPDATE_RUNNING = "update_running"
    NO_UPDATE = "no_update"
    VEHICLE_CHARGING = "vehicle_charging"
    CHARGING_UNKNOWN = "charging_unknown"
    UPDATE_NOT_STARTED = "update_not_started"
    UPDATE_FAILED = "update_failed"
    UPDATE_TIMEOUT = "update_timeout"
    # Home Assistant or this entry was stopped meanwhile
    UPDATE_UNWATCHED = "update_unwatched"

    def error(self, *, bridged: bool, role: str | None = None) -> HomeAssistantError:
        """Return the error to raise.

        If something was not confirmed, nobody knows why, so the text can only name
        the usual reasons. Behind a bridge there is one more. ``role`` is the role of
        openWB that is missing for sure, None if the refusal has nothing to do with it.
        """
        key = self.value
        if self is Failure.NOT_CONFIRMED and bridged:
            key = "not_confirmed_bridge"
        if self is Failure.NOT_AUTHORIZED:
            if role is not None:
                return HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key=key,
                    translation_placeholders={"role": role},
                )
            key = "not_authorized_broker"
        return HomeAssistantError(translation_domain=DOMAIN, translation_key=key)

"""The setup flow: first setup, reconfiguration and new credentials."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
import logging
from typing import Any, override

from homeassistant.config_entries import (
    SOURCE_IGNORE,
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigFlow,
    ConfigFlowResult,
)
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.data_entry_flow import AbortFlow, section
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.selector import (
    BooleanSelector,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
import probatio

from .aiomqtt_connection import AiomqttConnection
from .certificate import async_fetch_certificate, fingerprint
from .connection import (
    CannotConnectError,
    CertificateChangedError,
    ConnectionSettings,
    Encryption,
    InvalidAuthError,
)
from .const import (
    CONF_ADVANCED,
    CONF_DEVICES,
    CONF_ENCRYPTION,
    CONF_PREFIX,
    CONF_SEARCH_UPDATES,
    DEFAULT_PREFIX,
    DOMAIN,
    MINIMUM_VERSION,
    PORT_PLAIN,
    PORT_TLS,
)
from .discovery import (
    async_entry_at,
    async_entry_of,
    async_follow,
    async_look_at,
    is_connected,
)
from .hub import OpenWBConfigEntry, loaded_hub
from .offers import SIGNAL_ELEMENTS_CHANGED, Offer, offer_unique_id
from .options_flow import OpenWBOptionsFlow
from .probe import ProbeResult, async_probe, is_supported
from .selection import (
    ElementState,
    Selection,
    async_add,
    async_labels,
    element_selector,
    parse_ticked,
)

_LOGGER = logging.getLogger(__name__)

# Try TLS first; never stored in an entry.
AUTOMATIC = "automatic"

_PASSWORD = TextSelector(
    TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
)
_CREDENTIALS = probatio.Schema(
    {
        probatio.Required(CONF_USERNAME): TextSelector(
            TextSelectorConfig(autocomplete="username")
        ),
        probatio.Required(CONF_PASSWORD): _PASSWORD,
    }
)
_CONNECTION = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
        probatio.Required(CONF_ADVANCED): section(
            probatio.Schema(
                {
                    probatio.Optional(CONF_PORT): cv.port,
                    probatio.Required(
                        CONF_ENCRYPTION, default=AUTOMATIC
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=[AUTOMATIC, *Encryption],
                            translation_key=CONF_ENCRYPTION,
                        )
                    ),
                    probatio.Optional(CONF_USERNAME): str,
                    probatio.Optional(CONF_PASSWORD): _PASSWORD,
                    probatio.Required(CONF_PREFIX, default=DEFAULT_PREFIX): str,
                }
            ),
            {"collapsed": True},
        ),
    }
)


@dataclass(frozen=True, kw_only=True)
class _Wanted:
    """What the user entered. Port and encryption may still be open."""

    host: str
    port: int | None
    # None: find out
    encryption: Encryption | None
    prefix: str
    username: str | None = field(default=None, repr=False)
    password: str | None = field(default=None, repr=False)

    def settings(
        self, encryption: Encryption, certificate: str | None = None
    ) -> ConnectionSettings:
        """Return complete settings for one kind of encryption."""
        default = PORT_PLAIN if encryption is Encryption.NONE else PORT_TLS
        return ConnectionSettings(
            host=self.host,
            port=self.port or default,
            encryption=encryption,
            prefix=self.prefix,
            username=self.username,
            password=self.password,
            certificate=certificate,
        )


class _UnencryptedOnlyError(Exception):
    """Only a connection without encryption works, and nobody agreed to that."""


class OpenWBConfigFlow(ConfigFlow, domain=DOMAIN):
    """Ask for what is needed to connect and check it."""

    VERSION = 1
    # 2: the options tell which elements have a device
    MINOR_VERSION = 2

    _wanted: _Wanted
    # What the form for the connection shows when it comes back
    _suggested: Mapping[str, Any]
    # Settings that worked
    _settings: ConnectionSettings
    # A certificate the user agreed to although it is not the stored one
    _accepted_certificate: str | None = None
    _seen_certificate: str
    _probe: ProbeResult
    # A new element that this flow offers
    _offer: Offer
    _stop_listening: Callable[[], None] | None = None

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: OpenWBConfigEntry) -> OpenWBOptionsFlow:
        """Return the options flow."""
        return OpenWBOptionsFlow()

    # Steps with input

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Set up a new openWB."""
        return await self._async_connection_step("user", user_input, {})

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change how an openWB is reached."""
        stored = ConnectionSettings.from_entry_data(self._get_reconfigure_entry().data)
        default = PORT_PLAIN if stored.encryption is Encryption.NONE else PORT_TLS
        advanced: dict[str, Any] = {
            CONF_ENCRYPTION: stored.encryption.value,
            CONF_PREFIX: stored.prefix,
        }
        if stored.port != default:
            advanced[CONF_PORT] = stored.port
        if stored.username is not None:
            advanced[CONF_USERNAME] = stored.username
        return await self._async_connection_step(
            "reconfigure",
            user_input,
            {CONF_HOST: stored.host, CONF_ADVANCED: advanced},
        )

    async def _async_connection_step(
        self,
        step_id: str,
        user_input: dict[str, Any] | None,
        suggested: dict[str, Any],
    ) -> ConfigFlowResult:
        """Ask for the address and the advanced options."""
        if user_input is None:
            # Coming back from a question, the form shows what was entered.
            return self._show_connection_form(
                step_id, getattr(self, "_suggested", suggested)
            )
        self._suggested = user_input
        advanced = user_input[CONF_ADVANCED]
        prefix = advanced[CONF_PREFIX].strip().strip("/")
        if not prefix or "+" in prefix or "#" in prefix:
            return self._show_connection_form(
                step_id, self._suggested, {"base": "invalid_prefix"}
            )
        encryption = advanced[CONF_ENCRYPTION]
        username = advanced.get(CONF_USERNAME) or None
        password = advanced.get(CONF_PASSWORD) or None
        if self.source == SOURCE_RECONFIGURE and password is None:
            # Passwords are not shown again, so an empty field keeps the old one.
            stored = self._get_reconfigure_entry().data
            if username == stored.get(CONF_USERNAME):
                password = stored.get(CONF_PASSWORD)
        self._wanted = _Wanted(
            host=user_input[CONF_HOST].strip(),
            port=advanced.get(CONF_PORT),
            encryption=None if encryption == AUTOMATIC else Encryption(encryption),
            prefix=prefix,
            username=username,
            password=password,
        )
        return await self._async_try(step_id)

    def _show_connection_form(
        self,
        step_id: str,
        suggested: Mapping[str, Any],
        errors: dict[str, str] | None = None,
        placeholders: Mapping[str, str] | None = None,
    ) -> ConfigFlowResult:
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(_CONNECTION, suggested),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_credentials(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the login, because openWB requires one."""
        return await self._async_credentials_step("credentials", user_input)

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start because openWB no longer accepts the stored login."""
        stored = ConnectionSettings.from_entry_data(entry_data)
        self._wanted = _Wanted(
            host=stored.host,
            port=stored.port,
            encryption=stored.encryption,
            prefix=stored.prefix,
            username=stored.username,
        )
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the new login."""
        return await self._async_credentials_step("reauth_confirm", user_input)

    async def _async_credentials_step(
        self, step_id: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        if user_input is None:
            return self._show_credentials_form(step_id)
        self._wanted = replace(
            self._wanted,
            username=user_input[CONF_USERNAME],
            password=user_input[CONF_PASSWORD],
        )
        return await self._async_try(step_id)

    def _show_credentials_form(
        self,
        step_id: str,
        errors: dict[str, str] | None = None,
        placeholders: Mapping[str, str] | None = None,
    ) -> ConfigFlowResult:
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(
                _CREDENTIALS, {CONF_USERNAME: self._wanted.username}
            ),
            errors=errors,
            description_placeholders={
                "host": self._wanted.host,
                **(placeholders or {}),
            },
        )

    # Steps with a decision

    async def async_step_unencrypted(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask whether to use the connection without encryption."""
        return self.async_show_menu(
            step_id="unencrypted", menu_options=["use_unencrypted", self._first_step]
        )

    async def async_step_use_unencrypted(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Do without encryption, as the user decided."""
        self._wanted = replace(self._wanted, encryption=Encryption.NONE)
        return await self._async_try(self._first_step)

    async def async_step_certificate_changed(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask whether to trust a certificate that is not the stored one."""
        if user_input is None:
            stored = self._stored_certificate or self._settings.certificate
            return self.async_show_form(
                step_id="certificate_changed",
                description_placeholders={
                    "stored": fingerprint(stored or ""),
                    "seen": fingerprint(self._seen_certificate),
                },
            )
        self._accepted_certificate = self._seen_certificate
        return await self._async_try(self._first_step)

    async def async_step_missing_elements(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Name the elements that send nothing and ask whether to go on."""
        labels = await async_labels(
            self.hass, dict.fromkeys(self._probe.missing_elements)
        )
        return self.async_show_menu(
            step_id="missing_elements",
            menu_options=["check_again", "accept_missing"],
            description_placeholders={"elements": ", ".join(labels.values())},
        )

    async def async_step_check_again(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Look again after the user changed something in openWB."""
        return await self._async_try(self._first_step)

    async def async_step_accept_missing(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Go on without the elements that send nothing."""
        return await self._async_finish()

    async def async_step_devices(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the last details of a new entry: devices and the daily search.

        Elements that send nothing are not listed. Nobody has decided about them, so
        they are offered when something arrives.
        """
        found = self._probe.elements
        if user_input is not None:
            # Someone may have finished another setup of the same openWB meanwhile.
            self._abort_if_unique_id_configured()
            ticked = parse_ticked(user_input.get(CONF_DEVICES, ()))
            selection = Selection().changed(
                added=ticked, declined=found.keys() - ticked
            )
            return self.async_create_entry(
                title="openWB",
                data={
                    **self._settings.as_entry_data(),
                    CONF_SEARCH_UPDATES: user_input[CONF_SEARCH_UPDATES],
                },
                options=selection.as_options(),
            )
        names = {key: element.name for key, element in found.items()}
        labels = {
            str(key): label
            for key, label in (await async_labels(self.hass, names)).items()
        }
        fields: dict[probatio.Marker, object] = {}
        if labels:
            fields[probatio.Required(CONF_DEVICES, default=list(labels))] = (
                element_selector(labels)
            )
        fields[probatio.Required(CONF_SEARCH_UPDATES, default=True)] = BooleanSelector()
        return self.async_show_form(
            step_id="devices", data_schema=probatio.Schema(fields)
        )

    # Discovery of an openWB

    @override
    async def async_step_dhcp(
        self, discovery_info: DhcpServiceInfo
    ) -> ConfigFlowResult:
        """Look at a device that calls itself openWB, or that is a known one."""
        mac = format_mac(discovery_info.macaddress)
        entry = async_entry_at(self.hass, discovery_info.ip, mac)
        if entry is not None and is_connected(entry):
            return self.async_abort(reason="already_configured")
        # Never look at the same device twice at once.
        await self.async_set_unique_id(mac)
        self._abort_if_ignored()
        found = await async_look_at(discovery_info.ip)
        if found is None:
            return self.async_abort(reason="not_openwb")
        if (entry := async_entry_of(self.hass, found)) is not None:
            async_follow(self.hass, entry, found)
            return self.async_abort(reason="already_configured")
        # The best one last, because that one stays.
        for identity in reversed(found.probe.identities):
            await self.async_set_unique_id(identity)
            self._abort_if_ignored()
        self._suggested = {
            CONF_HOST: found.host,
            CONF_ADVANCED: {CONF_ENCRYPTION: AUTOMATIC, CONF_PREFIX: DEFAULT_PREFIX},
        }
        self.context["title_placeholders"] = {"name": f"openWB ({found.host})"}
        return await self.async_step_discovery_confirm()

    async def async_step_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask before anything else happens, then go on like after the first form."""
        if user_input is None:
            self._set_confirm_only()
            return self.async_show_form(
                step_id="discovery_confirm",
                description_placeholders={"host": self._suggested[CONF_HOST]},
            )
        return await self.async_step_user(dict(self._suggested))

    def _abort_if_ignored(self) -> None:
        """Abort if the user ignores this openWB.

        Home Assistant's own check would also find an entry that is set up. That one
        may need its new address.
        """
        entry = self.hass.config_entries.async_entry_for_domain_unique_id(
            DOMAIN, self.unique_id or ""
        )
        if entry is not None and entry.source == SOURCE_IGNORE:
            raise AbortFlow("already_configured")

    # A new element of an openWB that is already set up (see offers.py)

    async def async_step_integration_discovery(
        self,
        discovery_info: Offer,  # type: ignore[override]  # only offers.py starts it
    ) -> ConfigFlowResult:
        """Offer an element that nobody has decided about."""
        self._offer = discovery_info
        if (entry := self._offering_entry()) is None:
            return self.async_abort(reason="device_gone")
        await self.async_set_unique_id(offer_unique_id(entry, discovery_info.key))
        self._abort_if_unique_id_configured()
        await self._async_name_offer()
        self._stop_listening = async_dispatcher_connect(
            self.hass, SIGNAL_ELEMENTS_CHANGED, self._async_elements_changed
        )
        return await self.async_step_confirm_device()

    async def async_step_confirm_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add the element to the entry of its openWB."""
        if (entry := self._offering_entry()) is None:
            return self.async_abort(reason="device_gone")
        if user_input is None:
            self._set_confirm_only()
            return self.async_show_form(
                step_id="confirm_device",
                description_placeholders={
                    **self.context["title_placeholders"],
                    "openwb": entry.title,
                    "host": entry.data[CONF_HOST],
                },
            )
        async_add(self.hass, entry, self._offer.key)
        if hub := loaded_hub(entry):
            hub.async_show(self._offer.key)
        return self.async_abort(reason="device_added")

    @callback
    def _offering_entry(self) -> OpenWBConfigEntry | None:
        """Return the entry that the element can be added to, if it is still new."""
        entry = self.hass.config_entries.async_get_entry(self._offer.entry_id)
        key = self._offer.key
        if (
            entry is None
            or Selection.from_entry(entry).state(key) is not ElementState.NEW
            or ((hub := loaded_hub(entry)) and not hub.may_have(key))
        ):
            return None
        return entry

    async def _async_name_offer(self) -> None:
        """Call the offer like the element, unless openWB is not there just now."""
        entry = self.hass.config_entries.async_get_entry(self._offer.entry_id)
        hub = loaded_hub(entry) if entry else None
        names = {key: e.name for key, e in hub.elements.items()} if hub else {}
        key = self._offer.key
        if key in names or "title_placeholders" not in self.context:
            labels = await async_labels(self.hass, {key: None, **names})
            title = {"name": labels[key]}
            if self.cur_step is None:
                self.context["title_placeholders"] = title
            elif self.context["title_placeholders"] != title:
                self.async_update_title_placeholders(title)

    async def _async_elements_changed(self, entry_id: str) -> None:
        if entry_id == self._offer.entry_id:
            await self._async_name_offer()

    @callback
    @override
    def async_remove(self) -> None:
        """Clean up after the flow has ended in any way."""
        if self._stop_listening is not None:
            self._stop_listening()

    # The check behind all steps

    @property
    def _first_step(self) -> str:
        """Return the step this flow started with."""
        return {
            SOURCE_RECONFIGURE: "reconfigure",
            SOURCE_REAUTH: "reauth_confirm",
        }.get(self.source or "", "user")

    @property
    def _changed_entry(self) -> OpenWBConfigEntry | None:
        """Return the entry this flow changes, None for a new one."""
        if self.source == SOURCE_RECONFIGURE:
            return self._get_reconfigure_entry()
        if self.source == SOURCE_REAUTH:
            return self._get_reauth_entry()
        return None

    @property
    def _stored_certificate(self) -> str | None:
        entry = self._changed_entry
        if entry is None:
            return None
        return ConnectionSettings.from_entry_data(entry.data).certificate

    async def _async_try(self, step_id: str) -> ConfigFlowResult:
        """Connect, look at what openWB sends and choose the next step.

        If something is wrong, the form of the given step comes back.
        """

        def show_error(
            error: str, placeholders: Mapping[str, str] | None = None
        ) -> ConfigFlowResult:
            errors = {"base": error}
            if step_id in ("credentials", "reauth_confirm"):
                return self._show_credentials_form(step_id, errors, placeholders)
            return self._show_connection_form(
                step_id, self._suggested, errors, placeholders
            )

        try:
            self._settings = await self._async_find_settings()
            self._probe = await self._async_probe()
        except _UnencryptedOnlyError:
            return await self.async_step_unencrypted()
        except CertificateChangedError as err:
            self._seen_certificate = err.certificate
            return await self.async_step_certificate_changed()
        except InvalidAuthError:
            if step_id == "reauth_confirm":
                return show_error("invalid_auth")
            errors = {"base": "invalid_auth"} if self._wanted.username else None
            return self._show_credentials_form("credentials", errors)
        except CannotConnectError:
            return show_error("cannot_connect")
        except Exception:
            _LOGGER.exception("Unexpected error while connecting to openWB")
            return show_error("unknown")

        probe = self._probe
        if not probe.values and not probe.elements:
            return show_error("not_openwb")
        if probe.version and not is_supported(probe.version):
            return show_error(
                "unsupported_version",
                {
                    "version": probe.version,
                    "minimum": ".".join(map(str, MINIMUM_VERSION)),
                },
            )
        if probe.identities and (result := await self._async_check_identity()):
            return result
        if probe.login_required and not self._wanted.username:
            return self._show_credentials_form("credentials")
        if probe.missing_topics:
            return show_error(
                "missing_topics",
                {
                    "topics": ", ".join(
                        f"{self._wanted.prefix}/{topic}"
                        for topic in probe.missing_topics
                    )
                },
            )
        if not probe.identities:
            return show_error("no_identity")
        if probe.missing_elements:
            return await self.async_step_missing_elements()
        return await self._async_finish()

    async def _async_find_settings(self) -> ConnectionSettings:
        """Decide on port and encryption, and look at the certificate.

        No login is sent here, unless the user chose to do without encryption.
        """
        wanted = self._wanted
        if wanted.encryption in (Encryption.VERIFIED, Encryption.NONE):
            return wanted.settings(wanted.encryption)
        settings = wanted.settings(Encryption.PINNED)
        try:
            seen = await async_fetch_certificate(settings.host, settings.port)
        except CannotConnectError:
            if wanted.encryption is None and await self._async_answers_unencrypted():
                raise _UnencryptedOnlyError from None
            raise
        stored = self._stored_certificate
        if stored is not None and seen not in (stored, self._accepted_certificate):
            raise CertificateChangedError(seen)
        return replace(settings, certificate=seen)

    async def _async_answers_unencrypted(self) -> bool:
        """Return whether a broker answers without encryption. Sends no login."""
        connection = AiomqttConnection(
            replace(
                self._wanted.settings(Encryption.NONE), username=None, password=None
            )
        )
        try:
            await connection.connect()
        except InvalidAuthError:
            return True
        except CannotConnectError:
            return False
        await connection.disconnect()
        return True

    async def _async_probe(self) -> ProbeResult:
        """Connect with the settings found and collect what arrives."""
        connection = AiomqttConnection(self._settings)
        await connection.connect()
        try:
            # A new entry needs them for the list of devices.
            return await async_probe(
                connection, all_elements=self._changed_entry is None
            )
        finally:
            await connection.disconnect()

    async def _async_check_identity(self) -> ConfigFlowResult | None:
        """Return why this openWB does not fit, None if everything is fine."""
        identities = self._probe.identities
        entry = self._changed_entry
        if entry is None:
            # The best one last, because that one stays.
            for identity in reversed(identities):
                # Another flow may still be open somewhere. The first to finish wins.
                await self.async_set_unique_id(identity, raise_on_progress=False)
                self._abort_if_unique_id_configured()
        elif entry.unique_id not in identities:
            return self.async_abort(reason="other_openwb")
        return None

    async def _async_finish(self) -> ConfigFlowResult:
        """Store the settings that worked, for a new entry after some questions."""
        entry = self._changed_entry
        if entry is None:
            return await self.async_step_devices()
        data = self._settings.as_entry_data()
        if CONF_SEARCH_UPDATES in entry.data:
            # The entry has never been set up so far.
            data[CONF_SEARCH_UPDATES] = entry.data[CONF_SEARCH_UPDATES]
        return self.async_update_reload_and_abort(entry, data=data)

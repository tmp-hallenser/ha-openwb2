"""One openWB in Home Assistant: its connection, availability and devices."""

from collections import deque
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import datetime
import logging
import time

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    signal_discovered_config_entry_removed,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.typing import UNDEFINED

from .charge_template import ChargeTemplates
from .commands import find_command
from .connection import (
    CertificateChangedError,
    ConnectionSettings,
    InvalidAuthError,
    Message,
    OpenWBConnection,
    OpenWBConnectionError,
)
from .const import (
    CONF_CHARGEPOINTS_32A,
    DEFAULT_PREFIX,
    DOMAIN,
    HEARTBEAT_TIMEOUT,
    LOWER_CURRENT_LIMIT,
    TOPIC_ACCESS,
    TOPIC_HIERARCHY,
    TOPIC_TIME,
    TOPIC_USER_MANAGEMENT,
    TOPIC_VERSION,
    UPPER_CURRENT_LIMIT,
)
from .elements import (
    ELEMENT_TOPICS,
    Element,
    ElementKey,
    ElementKind,
    grid_meter,
    parse_element,
    parse_hierarchy,
    parse_payload,
)
from .errors import Failure
from .io_actions import IoActions
from .issues import (
    async_certificate_accepted,
    async_report_certificate,
    async_report_untested_version,
    async_search_not_refused,
    async_version_tested,
)
from .offers import (
    async_ignored,
    async_offered,
    async_update_offers,
    async_withdraw_offers,
)
from .probe import ProbeResult, async_probe, is_supported, is_untested
from .selection import ElementState, Selection, async_forget
from .updates import Updates

_LOGGER = logging.getLogger(__name__)

_MODELS = {ElementKind.IO: "I/O device"}

# The areas of openWB's settings that allow something we read or change
AREAS = frozenset(
    {
        "ActiveBatControlConfiguration",
        "IoConfiguration",
        "LoadManagementConfiguration",
        "Support",
        "SystemConfiguration",
        "VehicleConfiguration",
    }
)
# Everything stored has arrived long before that after a connection, also over a bridge.
SETTLED = 30.0
# These are not in the hierarchy, so without a right nobody knows whether they exist.
_NOT_IN_HIERARCHY = (ElementKind.VEHICLE, ElementKind.IO)

# Each of them allows searching for updates.
_SEARCH_AREAS = ("Support", "SystemConfiguration")


@dataclass(frozen=True)
class FailedCommand:
    """A command that openWB did not take over, without private content."""

    # Our own name of the command
    command: str
    reason: Failure
    # Seconds since 1970
    time: float


type OpenWBConfigEntry = ConfigEntry[OpenWBHub]


def loaded_hub(entry: OpenWBConfigEntry) -> OpenWBHub | None:
    """Return the hub of an entry, None if it is not set up."""
    if entry.state in (ConfigEntryState.LOADED, ConfigEntryState.SETUP_IN_PROGRESS):
        # Without one, the setup has just begun.
        return getattr(entry, "runtime_data", None)
    return None


class OpenWBHub:
    """Keeps the devices of one openWB up to date.

    Entities get the connection, the availability and the elements from here. Only
    elements that the user has added get a device and entities. All others are known
    as well, because they matter too: a chargepoint without a device can be charging.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: OpenWBConfigEntry,
        settings: ConnectionSettings,
        connection: OpenWBConnection,
    ) -> None:
        """Prepare everything; async_start connects."""
        assert entry.unique_id is not None  # noqa: S101 - the setup flow sets it
        self.unique_id: str = entry.unique_id
        self.connection = connection
        # All that openWB has, with and without a device
        self.elements: dict[ElementKey, Element] = {}
        self.grid_meter: ElementKey | None = None
        self.available = False
        self.version = ""
        # Behind a bridge, changes can also get lost there.
        self.bridged = settings.prefix != DEFAULT_PREFIX
        # The charge templates of all chargepoints, set by async_start()
        self.templates: ChargeTemplates
        # What limits consumption, set by async_start()
        self.io_actions: IoActions
        # Whether openWB asks for a login, None if it does not say
        self.user_management: bool | None = None
        # The areas that openWB names on this connection. A missing one means nothing.
        self.areas: set[str] = set()
        self.failed_commands: deque[FailedCommand] = deque(maxlen=10)

        self._hass = hass
        self._entry = entry
        self._settings = settings
        self.updates = Updates(hass, entry, self)
        # All elements that openWB has, None if it has not told them
        self._hierarchy: list[ElementKey] | None = None
        # What the device of openWB shows, set by async_start()
        self._serial_number: str | None = None
        self._mac_address: str | None = None
        # The device of openWB itself, set by _register_hub()
        self._device_id: str
        # Elements that sent something on the current connection
        self._current: set[ElementKey] = set()
        self._cancel_heartbeat: CALLBACK_TYPE | None = None
        self._cancel_settled: CALLBACK_TYPE | None = None
        self._heartbeat_lost = False
        self._unsubscribe: list[Callable[[], None]] = []
        self._availability_listeners: list[CALLBACK_TYPE] = []
        self._element_listeners: list[Callable[[Element], None]] = []
        self._change_listeners: list[CALLBACK_TYPE] = []

    # Start and stop

    async def async_start(self) -> None:
        """Connect and check that this is the right openWB.

        Raises an exception for Home Assistant if the entry cannot be set up.
        """
        try:
            await self.connection.connect()
        except InvalidAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except OpenWBConnectionError as err:
            self._report(err)
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="certificate_changed"
                if isinstance(err, CertificateChangedError)
                else "cannot_connect",
            ) from err
        async_certificate_accepted(self._hass, self._entry.entry_id)
        try:
            probe = await async_probe(self.connection)
            self._check(probe)
        except BaseException:
            await self.connection.disconnect()
            raise

        self._serial_number = probe.serial_number
        self._mac_address = probe.mac_address
        self._register_hub(probe.version)
        self._wait_for_heartbeat()
        self._wait_until_settled()
        self.templates = ChargeTemplates(self._hass, self.connection, self.failed)
        self.io_actions = IoActions(self.connection)
        self._unsubscribe = [
            self.connection.add_state_listener(self._connection_changed),
            self.connection.subscribe(TOPIC_VERSION, self._version_received),
            self.connection.subscribe(TOPIC_HIERARCHY, self._hierarchy_received),
            self.connection.subscribe(
                TOPIC_USER_MANAGEMENT, self._user_management_received
            ),
            self.connection.subscribe(TOPIC_ACCESS, self._access_received),
            *(
                self.connection.subscribe(topic, self._element_received)
                for topic in ELEMENT_TOPICS
            ),
            self.connection.subscribe(TOPIC_TIME, self._heartbeat_received),
            async_dispatcher_connect(
                self._hass,
                signal_discovered_config_entry_removed(DOMAIN),
                self._no_longer_ignored,
            ),
        ]
        await self.updates.async_start()

    async def async_stop(self) -> None:
        """Disconnect."""
        for function in self._unsubscribe:
            function()
        self._unsubscribe.clear()
        self._stop_heartbeat()
        self._stop_settled()
        self.templates.async_stop()
        self.io_actions.async_stop()
        self.updates.async_stop()
        await self.connection.disconnect()

    def _check(self, probe: ProbeResult) -> None:
        """Raise an exception if the entry does not fit to what openWB sends."""
        if probe.login_required and self._settings.username is None:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="login_required"
            )
        if probe.missing_topics:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="missing_topics",
                translation_placeholders={"topics": ", ".join(probe.missing_topics)},
            )
        if not is_supported(probe.version):
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="unsupported_version",
                translation_placeholders={"version": probe.version},
            )
        if probe.identities and self.unique_id not in probe.identities:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN, translation_key="other_openwb"
            )

    # Connection and availability

    @callback
    def _connection_changed(
        self, connected: bool, error: OpenWBConnectionError | None
    ) -> None:
        """React to a lost, restored or refused connection."""
        if connected:
            self._current.clear()
            self.areas.clear()
            self._wait_for_heartbeat()
            self._wait_until_settled()
            async_certificate_accepted(self._hass, self._entry.entry_id)
        elif error is None:
            self._hierarchy = None
            self._stop_heartbeat()
            self._stop_settled()
            self._set_available(False)
        else:
            self._report(error)

    @callback
    def _report(self, error: OpenWBConnectionError) -> None:
        """Ask the user for help if the connection needs it."""
        if self.updates.installing_here:
            # openWB restarts and may not know its users yet. If it stays like this,
            # the next attempt after the end of the installation reports it.
            return
        if isinstance(error, InvalidAuthError):
            self._entry.async_start_reauth(self._hass)
        elif isinstance(error, CertificateChangedError):
            async_report_certificate(
                self._hass,
                self._entry.entry_id,
                title=self._entry.title,
                stored=self._settings.certificate or "",
                seen=error.certificate,
            )

    @callback
    def _heartbeat_received(self, message: Message) -> None:
        """OpenWB is running if its time arrives regularly."""
        sent = parse_payload(message.payload)
        if not isinstance(sent, (int, float)):
            return
        # A stored value may be from an openWB that stopped long ago.
        if message.retain and time.time() - sent > HEARTBEAT_TIMEOUT.total_seconds():
            return
        self._wait_for_heartbeat()
        if self._heartbeat_lost:
            _LOGGER.info("openWB is sending values again")
            self._heartbeat_lost = False
        self._set_available(True)

    @callback
    def _wait_for_heartbeat(self) -> None:
        """Expect the next time, also if none has arrived on this connection."""
        self._stop_heartbeat()
        self._cancel_heartbeat = async_call_later(
            self._hass, HEARTBEAT_TIMEOUT, self._heartbeat_missing
        )

    @callback
    def _heartbeat_missing(self, _now: datetime) -> None:
        """Treat openWB as stopped."""
        if not self._heartbeat_lost:
            _LOGGER.info("openWB stopped sending values")
        self._cancel_heartbeat = None
        self._heartbeat_lost = True
        self._set_available(False)

    @callback
    def _stop_heartbeat(self) -> None:
        if self._cancel_heartbeat is not None:
            self._cancel_heartbeat()
            self._cancel_heartbeat = None

    # Elements that were deleted while there was no connection

    @callback
    def _wait_until_settled(self) -> None:
        self._stop_settled()
        self._cancel_settled = async_call_later(self._hass, SETTLED, self._settled)

    @callback
    def _stop_settled(self) -> None:
        if self._cancel_settled is not None:
            self._cancel_settled()
            self._cancel_settled = None

    @callback
    def _settled(self, _now: datetime) -> None:
        """Forget what openWB no longer has. Devices are left to the user."""
        self._cancel_settled = None
        if not self.available:
            # openWB is still starting, and sends its elements while it does.
            self._wait_until_settled()
            return
        selection = Selection.from_entry(self._entry)
        for key in {*self.elements, *async_offered(self._hass, self._entry)}:
            if selection.state(key) is ElementState.NEW and key not in self._current:
                self.async_forget(key)
                async_withdraw_offers(
                    self._hass, self._entry, [key], forget_ignored=False
                )
        for key in {*selection.declined, *async_ignored(self._hass, self._entry)}:
            if key.kind not in _NOT_IN_HIERARCHY and not self.may_have(key):
                async_forget(self._hass, self._entry, key)
                self.async_forget(key)
                async_withdraw_offers(self._hass, self._entry, [key])

    @callback
    def _set_available(self, available: bool) -> None:
        if available != self.available:
            self.available = available
            for listener in list(self._availability_listeners):
                listener()

    @callback
    def async_add_availability_listener(
        self, listener: CALLBACK_TYPE
    ) -> Callable[[], None]:
        """Report changes of the availability. Returns a function to stop that."""
        self._availability_listeners.append(listener)
        return lambda: self._availability_listeners.remove(listener)

    # Rights and failed commands

    @callback
    def _access_received(self, message: Message) -> None:
        """Remember what the user may do."""
        area = message.topic.rpartition("/")[2]
        if area not in AREAS:
            return
        if parse_payload(message.payload) is not True:
            self.areas.discard(area)
            return
        self.areas.add(area)
        # Behind a bridge it is about another user.
        if area in _SEARCH_AREAS and not self.bridged:
            async_search_not_refused(self._hass, self._entry.entry_id)

    @callback
    def failed(self, failure: Failure, topic: str) -> HomeAssistantError:
        """Note a failed command and return the error to raise."""
        command = find_command(topic)
        assert command is not None  # noqa: S101 - otherwise it was not sent
        self.failed_commands.append(FailedCommand(command.name, failure, time.time()))
        # Only a broker with openWB's users can mean openWB's roles.
        by_openwb = self.user_management is True and not self.bridged
        return failure.error(
            bridged=self.bridged, role=command.role_for(topic) if by_openwb else None
        )

    # Information about openWB itself

    @callback
    def _version_received(self, message: Message) -> None:
        """Show the version and warn if it is newer than the tested one."""
        version = parse_payload(message.payload)
        if not isinstance(version, str):
            return
        self._register_hub(version)
        if is_untested(version):
            async_report_untested_version(self._hass, self._entry.entry_id, version)
        else:
            async_version_tested(self._hass, self._entry.entry_id)

    @callback
    def _user_management_received(self, message: Message) -> None:
        """Check again whether a login is needed when openWB starts to ask for it."""
        active = parse_payload(message.payload) is True
        if active and self.user_management is False and not self._settings.username:
            self._hass.config_entries.async_schedule_reload(self._entry.entry_id)
        self.user_management = active

    @callback
    def _hierarchy_received(self, message: Message) -> None:
        """Find out which counter is the grid meter."""
        hierarchy = parse_hierarchy(message.payload)
        self._hierarchy = hierarchy
        if hierarchy is None:
            return
        previous, self.grid_meter = self.grid_meter, grid_meter(hierarchy)
        if previous != self.grid_meter:
            for key, element in self.added_elements.items():
                if key in (previous, self.grid_meter):
                    self._register_element(element)

    # Devices

    @property
    def added_elements(self) -> dict[ElementKey, Element]:
        """Return the elements that have a device."""
        added = Selection.from_entry(self._entry).added
        return {key: self.elements[key] for key in self.elements if key in added}

    def may_have(self, key: ElementKey) -> bool:
        """Return whether openWB has an element, also if nobody knows for sure."""
        return (
            not self.connection.connected
            or self._hierarchy is None
            or key in self._current
            or key in self._hierarchy
        )

    @callback
    def _no_longer_ignored(self, _entry: ConfigEntry) -> None:
        """Offer something again after the user stopped ignoring it."""
        self._elements_changed()

    @callback
    def async_show(self, key: ElementKey) -> None:
        """Create device and entities of an element that was added by the user."""
        # If it has not arrived yet, that happens later.
        if (element := self.elements.get(key)) is not None:
            self._register_element(element)
            for listener in list(self._element_listeners):
                listener(element)
            self._elements_changed()

    @callback
    def async_hide(self, key: ElementKey) -> None:
        """Stop serving the entities of an element whose device is being deleted."""
        if key.kind is ElementKind.CHARGEPOINT:
            self.templates.async_remove(key.id)
        self._elements_changed()

    @property
    def device_info(self) -> DeviceInfo:
        """Return how to find the device of openWB itself."""
        return DeviceInfo(identifiers={(DOMAIN, self.unique_id)})

    def element_device_info(self, key: ElementKey) -> DeviceInfo:
        """Return how to find the device of an element."""
        return DeviceInfo(identifiers={self._identifier(key)})

    def _identifier(self, key: ElementKey) -> tuple[str, str]:
        return (DOMAIN, f"{self.unique_id}_{key}")

    @callback
    def _register_hub(self, version: str) -> None:
        """Create or update the device of openWB itself."""
        self.version = version
        device = dr.async_get(self._hass).async_get_or_create(
            config_entry_id=self._entry.entry_id,
            identifiers={(DOMAIN, self.unique_id)},
            connections={(dr.CONNECTION_NETWORK_MAC, self._mac_address)}
            if self._mac_address
            else None,
            manufacturer="openWB",
            model="Charge controller",
            name="openWB",
            serial_number=self._serial_number,
            sw_version=version,
        )
        self._device_id = device.id

    @callback
    def _register_element(self, element: Element) -> None:
        """Create or update the device of an element."""
        key = element.key
        dr.async_get(self._hass).async_get_or_create(
            config_entry_id=self._entry.entry_id,
            identifiers={self._identifier(key)},
            model="Grid meter"
            if key == self.grid_meter
            else _MODELS.get(key.kind, key.kind.capitalize()),
            name=element.name or UNDEFINED,
            translation_key=None if element.name else key.kind.value,
            translation_placeholders=None if element.name else {"id": str(key.id)},
            via_device_id=self._device_id,
        )

    def entity_unique_id(self, element: Element | None, key: str) -> str:
        """Return the unique ID of an entity, which never changes."""
        if element is None:
            return f"{self.unique_id}_{key}"
        return f"{self.unique_id}_{element.key}_{key}"

    @callback
    def async_remove_entities(self, unique_ids: Collection[str]) -> None:
        """Remove entities that no longer make sense.

        Home Assistant remembers their settings in case they come back.
        """
        registry = er.async_get(self._hass)
        for entity in er.async_entries_for_config_entry(registry, self._entry.entry_id):
            if entity.unique_id in unique_ids:
                registry.async_remove(entity.entity_id)

    @callback
    def async_remove_other_entities(self, prefix: str, keep: Collection[str]) -> None:
        """Remove entities whose unique ID starts with something, except some."""
        registry = er.async_get(self._hass)
        self.async_remove_entities(
            {
                entity.unique_id
                for entity in er.async_entries_for_config_entry(
                    registry, self._entry.entry_id
                )
                if entity.unique_id.startswith(prefix) and entity.unique_id not in keep
            }
        )

    @callback
    def _element_received(self, message: Message) -> None:
        """Add, rename or remove an element."""
        if not message.payload:
            self._element_deleted(message.topic)
            return
        element = parse_element(message.topic, message.payload)
        if element is None:
            return
        key = element.key
        self._current.add(key)
        known = self.elements.get(key)
        if element == known:
            return
        self.elements[key] = element
        if Selection.from_entry(self._entry).state(key) is ElementState.ADDED:
            self._register_element(element)
            if known is None:
                for listener in list(self._element_listeners):
                    listener(element)
        self._elements_changed()

    @callback
    def _element_deleted(self, topic: str) -> None:
        """Remove an element that was deleted in openWB, with its device."""
        for key, element in list(self.elements.items()):
            if element.config_topic == topic:
                async_forget(self._hass, self._entry, key)
                self.async_forget(key)
                async_withdraw_offers(self._hass, self._entry, [key])
                registry = dr.async_get(self._hass)
                if device := registry.async_get_device_by_identifier(
                    self._identifier(key), self._entry.entry_id
                ):
                    registry.async_remove_device(device.id)

    @callback
    def async_forget(self, key: ElementKey) -> None:
        """Forget an element that openWB no longer has."""
        self.elements.pop(key, None)
        self._current.discard(key)
        self.async_hide(key)

    @callback
    def _elements_changed(self) -> None:
        async_update_offers(self._hass, self._entry, self.elements)
        for listener in list(self._change_listeners):
            listener()

    @callback
    def async_add_change_listener(self, listener: CALLBACK_TYPE) -> Callable[[], None]:
        """Report that something about any element has changed, with a device or not.

        Returns a function to stop that.
        """
        self._change_listeners.append(listener)
        return lambda: self._change_listeners.remove(listener)

    def current_limit(self, chargepoint: ElementKey) -> int:
        """Return the highest current a wallbox may get, as set by the user."""
        if chargepoint.id in self._entry.options.get(CONF_CHARGEPOINTS_32A, ()):
            return UPPER_CURRENT_LIMIT
        return LOWER_CURRENT_LIMIT

    def expected_chargepoints(self) -> set[ElementKey] | None:
        """Return all chargepoints, also those this user may not read.

        Returns None if openWB has not told which ones it has.
        """
        if self._hierarchy is None:
            return None
        return {
            key
            for key in (*self._hierarchy, *self.elements)
            if key.kind is ElementKind.CHARGEPOINT
        }

    @callback
    def async_add_element_listener(
        self, listener: Callable[[Element], None]
    ) -> Callable[[], None]:
        """Report all elements that get a device, those known now and later ones.

        Returns a function to stop that.
        """
        self._element_listeners.append(listener)
        for element in self.added_elements.values():
            listener(element)
        return lambda: self._element_listeners.remove(listener)

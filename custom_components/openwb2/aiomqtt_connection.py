"""The MQTT connection, based on aiomqtt.

This is the only module that imports the MQTT library.
"""

import asyncio
import contextlib
import logging
import ssl
from typing import Any, override

import aiomqtt
from homeassistant.util.ssl import client_context

from .certificate import async_fetch_certificate, pinned_context
from .connection import (
    BaseConnection,
    CannotConnectError,
    CertificateChangedError,
    ConnectionSettings,
    Encryption,
    InvalidAuthError,
    Message,
    NotAuthorizedError,
    OpenWBConnectionError,
)

_LOGGER = logging.getLogger(__name__)

# The library reports every lost connection as an error of its own. Its messages
# are off unless someone sets a level for this logger.
_LIBRARY_LOGGER = _LOGGER.getChild("library")
_LIBRARY_LOGGER.setLevel(logging.CRITICAL)

KEEPALIVE = 30
TIMEOUT = 10
FIRST_DELAY = 1.0
LONGEST_DELAY = 60.0

# Bad user name or password, not authorized
_AUTH_ERRORS = (0x86, 0x87)
_NOT_AUTHORIZED = 0x87
# A broker that does not know MQTT 5 should answer with this.
_UNSUPPORTED_VERSION = 0x84

# What the library says if the broker accepts a connection but does not answer
_NO_ANSWER = "Operation timed out"

_VERSIONS = {
    aiomqtt.ProtocolVersion.V5: "5",
    aiomqtt.ProtocolVersion.V311: "3.1.1",
}


class Client(aiomqtt.Client):
    """A client that also tells if the broker refuses a message.

    With MQTT 5 the broker does so, but aiomqtt drops the answer and has no public way
    to get it. So this class extends a private method of the library and reads one
    private attribute. The version of the library is fixed in the manifest, and
    tests/test_mqtt_library.py notices if another one works differently.
    """

    def __init__(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - passed on
        """Create the client."""
        self._turn = asyncio.Lock()
        self._answer: object = None
        super().__init__(*args, **options)

    async def publish_checked(self, topic: str, payload: str) -> int:
        """Publish and return the reason code of the broker, 0 for success.

        One message at a time, so that the answer belongs to it for certain.
        """
        async with self._turn:
            self._answer = None
            await self.publish(topic, payload, qos=1, retain=False)
            return _code(self._answer)

    @override
    def _on_publish(
        self,
        client: Any,
        userdata: Any,
        mid: int,
        reason_code: Any,
        properties: Any,
    ) -> None:
        # A late answer to a message that nobody waits for any more does not count.
        if mid in self._pending_publishes:
            self._answer = reason_code
        super()._on_publish(client, userdata, mid, reason_code, properties)


def _code(reason: object) -> int:
    """Return the number of a reason code, which the library has in several types."""
    value = getattr(reason, "value", reason)
    return value if isinstance(value, int) else 0


class AiomqttConnection(BaseConnection):
    """A connection to the broker of an openWB or to one filled by a bridge."""

    def __init__(self, settings: ConnectionSettings) -> None:
        """Keep the settings; connecting is a separate step."""
        super().__init__()
        self._settings = settings
        self._client: Client | None = None
        self._protocol = aiomqtt.ProtocolVersion.V5
        # Whether this broker has already accepted the protocol
        self._protocol_works = False
        self._task: asyncio.Task[None] | None = None
        self._changed = asyncio.Event()

    @property
    @override
    def mqtt_version(self) -> str:
        return _VERSIONS[self._protocol]

    @override
    async def connect(self) -> None:
        client = await self._open()
        self._begin(client)
        # From here on, _run() owns the client and closes it.
        self._task = asyncio.create_task(self._run(client), name="openwb2 connection")

    @override
    async def disconnect(self) -> None:
        if self._task is None:
            return
        task, self._task = self._task, None
        task.cancel()
        await asyncio.wait([task])
        self._connected = False
        if self._client is not None:
            # The task was cancelled before it started, so it closed nothing.
            client, self._client = self._client, None
            await _close(client)

    @override
    async def _publish(self, topic: str, payload: str) -> None:
        if self._client is None:
            raise CannotConnectError("Not connected")
        try:
            reason = await self._client.publish_checked(
                f"{self._settings.prefix}/{topic}", payload
            )
        except aiomqtt.MqttError as err:
            raise CannotConnectError(f"Not published: {err}") from err
        if reason == _NOT_AUTHORIZED:
            raise NotAuthorizedError("The broker refuses this message")
        if reason:
            # Not certain what this means, for example that nobody is subscribed. If it
            # is important, openWB does not confirm the change.
            _LOGGER.debug("The broker answered a message with reason %s", reason)

    @override
    def _subscriptions_changed(self) -> None:
        self._changed.set()

    async def _open(self) -> Client:
        """Return a connected client or raise an OpenWBConnectionError."""
        try:
            client = await self._attempt(self._protocol)
        except aiomqtt.MqttError as err:
            if not self._may_be_too_new(err):
                raise await self._explain(err) from err
            older = aiomqtt.ProtocolVersion.V311
            try:
                client = await self._attempt(older)
            except aiomqtt.MqttError as err_older:
                raise await self._explain(err_older) from err_older
            _LOGGER.debug("The broker does not speak MQTT 5, using 3.1.1")
            self._protocol = older
        self._protocol_works = True
        return client

    def _may_be_too_new(self, err: aiomqtt.MqttError) -> bool:
        """Return whether the broker may not know MQTT 5."""
        if self._protocol_works:
            return False
        if isinstance(err, aiomqtt.MqttCodeError):
            return _code(err.rc) == _UNSUPPORTED_VERSION
        # Some brokers just say nothing. Without a connection, there is another text.
        return str(err) == _NO_ANSWER

    async def _attempt(self, protocol: aiomqtt.ProtocolVersion) -> Client:
        """Try to connect with one version of MQTT."""
        settings = self._settings
        client = Client(
            settings.host,
            settings.port,
            username=settings.username,
            password=settings.password,
            logger=_LIBRARY_LOGGER,
            tls_context=await self._tls_context(),
            keepalive=KEEPALIVE,
            timeout=TIMEOUT,
            protocol=protocol,
        )
        # The library connects in a thread that cannot be cancelled. Without
        # waiting for it, a cancelled attempt would leave an open connection.
        attempt = asyncio.ensure_future(client.__aenter__())
        try:
            await asyncio.wait([attempt])
        except asyncio.CancelledError:
            await asyncio.wait([attempt])
            if attempt.exception() is None:
                await _close(client)
            raise
        try:
            attempt.result()
        except ValueError as err:
            # A host name that is empty or cannot be encoded
            raise CannotConnectError("Not a host name") from err
        return client

    async def _tls_context(self) -> ssl.SSLContext | None:
        """Create the TLS settings in a thread, because that reads files."""
        loop = asyncio.get_running_loop()
        match self._settings.encryption:
            case Encryption.PINNED:
                if (certificate := self._settings.certificate) is None:
                    raise CannotConnectError("There is no stored certificate")
                return await loop.run_in_executor(None, pinned_context, certificate)
            case Encryption.VERIFIED:
                return await loop.run_in_executor(None, client_context)
            case Encryption.NONE:
                return None

    async def _explain(self, err: aiomqtt.MqttError) -> OpenWBConnectionError:
        """Find out why connecting failed."""
        if isinstance(err, aiomqtt.MqttCodeError):
            if _code(err.rc) in _AUTH_ERRORS:
                return InvalidAuthError(str(err))
        elif self._settings.encryption is Encryption.PINNED:
            # The library does not pass on the reason, so look at the certificate.
            try:
                seen = await async_fetch_certificate(
                    self._settings.host, self._settings.port
                )
            except CannotConnectError:
                pass
            else:
                if seen.strip() != (self._settings.certificate or "").strip():
                    return CertificateChangedError(seen)
        return CannotConnectError(str(err))

    def _begin(self, client: Client) -> None:
        """Start using a new connection. The broker sends all values again."""
        self._client = client
        self._subscriptions.reset()
        self._changed.set()
        self._set_state(True)

    async def _run(self, client: Client) -> None:
        """Serve the connection and restore it until cancelled."""
        while True:
            try:
                await self._serve(client)
            finally:
                self._client = None
                await _close(client)
            _LOGGER.info("Connection to openWB lost, trying to restore it")
            self._set_state(False)
            client = await self._reopen()
            _LOGGER.info("Connection to openWB restored")
            self._begin(client)

    async def _reopen(self) -> Client:
        """Try to connect with increasing delays until it works."""
        delay = FIRST_DELAY
        while True:
            await asyncio.sleep(delay)
            delay = min(delay * 2, LONGEST_DELAY)
            try:
                return await self._open()
            except CannotConnectError as err:
                _LOGGER.debug("Cannot connect to openWB: %s", err)
            except OpenWBConnectionError as err:
                _LOGGER.debug("openWB refuses the connection: %s", err)
                self._set_state(False, err)
                # Someone has to act first; do not hammer the broker.
                delay = LONGEST_DELAY

    async def _serve(self, client: aiomqtt.Client) -> None:
        """Pass on messages and subscriptions until the connection is lost."""
        try:
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(self._receive(client))
                tasks.create_task(self._update_subscriptions(client))
        except* aiomqtt.MqttError as errors:
            _LOGGER.debug("Connection to openWB failed: %s", errors.exceptions[0])

    async def _receive(self, client: aiomqtt.Client) -> None:
        """Pass on messages. Ends with an MqttError."""
        prefix = f"{self._settings.prefix}/"
        async for message in client.messages:
            try:
                payload = bytes(message.payload).decode()
            except UnicodeDecodeError:
                _LOGGER.debug("The value of %s is not a text", message.topic)
                continue
            self._subscriptions.dispatch(
                Message(
                    message.topic.value.removeprefix(prefix), payload, message.retain
                )
            )

    async def _update_subscriptions(self, client: aiomqtt.Client) -> None:
        """Tell the broker what is wanted, now and after every change."""
        prefix = self._settings.prefix
        while True:
            await self._changed.wait()
            self._changed.clear()
            new, old = self._subscriptions.take_changes()
            if old:
                await client.unsubscribe([f"{prefix}/{topic}" for topic in old])
            if new:
                await client.subscribe([(f"{prefix}/{topic}", 0) for topic in new])


async def _close(client: aiomqtt.Client) -> None:
    """Disconnect; the connection may already be broken."""
    try:
        await client.__aexit__(None, None, None)
    except (aiomqtt.MqttError, OSError) as err:
        _LOGGER.debug("Connection to openWB not closed properly: %s", err)
        return
    # The reason of a lost connection is only passed on to who waits for messages.
    # If subscribing failed first, nobody did, and asyncio would log an error.
    with contextlib.suppress(aiomqtt.MqttError):
        async for _message in client.messages:
            pass

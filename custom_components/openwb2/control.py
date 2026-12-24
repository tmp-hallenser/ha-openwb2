"""What all controls share: sending a change and waiting for openWB's answer.

A control shows only what openWB has confirmed, also right after a change. Its
action ends when openWB has answered and fails if no answer comes, so a script
notices it. There are two kinds:

- with a topic of its own (``command``): openWB answers by publishing the value,
- a setting inside the charge template (``path``): see ``charge_template.py``.
"""

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
import json
import logging
from typing import override

from homeassistant.core import callback

from .charge_template import (
    MISSING,
    PLAN,
    ChargeTemplateManager,
    TemplatePath,
    TemplateValue,
    is_same,
)
from .connection import (
    CannotConnectError,
    Message,
    NotAuthorizedError,
    OpenWBConnectionError,
)
from .const import CONFIRM_TIMEOUT
from .elements import Element
from .entity import OpenWBEntity, OpenWBEntityDescription
from .errors import Failure
from .hub import OpenWBHub
from .values import Reader, read_or_unknown

_LOGGER = logging.getLogger(__name__)

TEMPLATE_TOPIC = "set/charge_template"
ATTR_PLAN_NAME = "plan_name"


@dataclass(frozen=True, kw_only=True)
class OpenWBControlDescription(OpenWBEntityDescription):
    """Describes a control. It has either a command or a path."""

    # Topic to write, below set/ and relative like the topics
    command: str = ""
    # Topic and reader of openWB's answer; the first topic and value if missing
    answer: tuple[str, Reader[object]] | None = None
    # Where the setting is in the charge template
    path: TemplatePath | None = None
    # Reads the value as openWB has it
    value: Reader[object]


@dataclass(eq=False)
class _Waiter:
    """Someone who waits for an answer."""

    is_answer: Callable[[str, str], bool]
    result: asyncio.Future[Failure | None]


class OpenWBControl(OpenWBEntity):
    """An entity that can change something."""

    entity_description: OpenWBControlDescription

    def __init__(
        self,
        hub: OpenWBHub,
        description: OpenWBControlDescription,
        element: Element | None,
    ) -> None:
        """Find the charge template if the setting is in there."""
        super().__init__(hub, description, element)
        self._waiters: list[_Waiter] = []
        self._template: ChargeTemplateManager | None = None
        if description.path is not None and element is not None:
            self._template = hub.templates.async_get(element.key.id)

    # Showing what openWB has

    @property
    def _is_plan(self) -> bool:
        path = self.entity_description.path
        return path is not None and path[: len(PLAN)] == PLAN

    @property
    @override
    def available(self) -> bool:
        """Settings of a target charging plan need a plan."""
        return super().available and not (
            self._is_plan
            and self._template is not None
            and self._template.get(PLAN) is MISSING
        )

    @override
    @callback
    def _subscribe(self) -> None:
        if self._template is None:
            super()._subscribe()
        else:
            self.async_on_remove(
                self._template.async_add_listener(self._template_changed)
            )
            self._take_over()

    @callback
    def _template_changed(self) -> None:
        self._take_over()
        self.async_write_ha_state()

    @callback
    def _take_over(self) -> None:
        """Read the setting from the charge template."""
        assert self._template is not None  # noqa: S101 - checked by the callers
        assert self.entity_description.path is not None  # noqa: S101 - same
        content = self._template.get(self.entity_description.path)
        payload = "" if content is MISSING else json.dumps(content)
        self.received[TEMPLATE_TOPIC] = payload
        if self._is_plan:
            name = self._template.get((*PLAN, "name"))
            self._attr_extra_state_attributes = {
                ATTR_PLAN_NAME: name if isinstance(name, str) else None
            }
        self._process(TEMPLATE_TOPIC, payload)

    @override
    @callback
    def _message_received(self, message: Message) -> None:
        super()._message_received(message)
        topic = message.topic.removeprefix(self._base_topic)
        for waiter in self._waiters:
            if waiter.is_answer(topic, message.payload):
                self._finish(waiter, None)

    @override
    @callback
    def _connection_changed(
        self, connected: bool, error: OpenWBConnectionError | None
    ) -> None:
        super()._connection_changed(connected, error)
        if not connected:
            for waiter in self._waiters:
                self._finish(waiter, Failure.CONNECTION_LOST)

    @staticmethod
    def _finish(waiter: _Waiter, result: Failure | None) -> None:
        if not waiter.result.done():
            waiter.result.set_result(result)

    # Changing it

    async def _async_change(self, value: TemplateValue) -> None:
        """Change the value and wait until openWB has confirmed it.

        The value is written as openWB stores it and has been checked. Raises a
        HomeAssistantError if openWB does not confirm it.
        """
        if (path := self.entity_description.path) is not None:
            await self._async_change_template({path: value})
            return
        description = self.entity_description
        topic, reader = description.answer or (
            description.topics[0],
            description.value,
        )

        def is_answer(received: str, payload: str) -> bool:
            return received == topic and is_same(
                read_or_unknown(reader, payload), value
            )

        waiter = _Waiter(is_answer, asyncio.get_running_loop().create_future())
        # The answer can arrive before publishing ends.
        self._waiters.append(waiter)
        try:
            async with asyncio.timeout(CONFIRM_TIMEOUT):
                await self._async_publish(value)
                failure = await waiter.result
        except TimeoutError:
            _LOGGER.warning(
                "openWB did not confirm the change of %s within %g seconds",
                self.entity_id,
                CONFIRM_TIMEOUT,
            )
            failure = Failure.NOT_CONFIRMED
        finally:
            self._waiters.remove(waiter)
        if failure is not None:
            raise self._hub.failed(failure, self._command_topic)

    async def _async_change_template(
        self, values: Mapping[TemplatePath, TemplateValue]
    ) -> None:
        """Change settings of the charge template together."""
        self._require_available()
        assert self._template is not None  # noqa: S101 - only with a path
        await self._template.async_set(values)

    async def _async_publish(self, value: TemplateValue) -> None:
        """Send a value to the topic of the command."""
        self._require_available()
        topic = self._command_topic
        try:
            await self._hub.connection.publish(topic, json.dumps(value))
        except NotAuthorizedError as err:
            raise self._hub.failed(Failure.NOT_AUTHORIZED, topic) from err
        except CannotConnectError as err:
            # It may have arrived nevertheless.
            raise self._hub.failed(Failure.CONNECTION_LOST, topic) from err

    def _require_available(self) -> None:
        """Send nothing to an openWB that may have stopped long ago.

        A bridge could keep it and deliver it much later.
        """
        if not self._hub.available:
            raise Failure.NOT_AVAILABLE.error(bridged=self._hub.bridged)

    @property
    def _command_topic(self) -> str:
        """Return where a change of this entity itself is sent."""
        return f"set/{self._base_topic}{self.entity_description.command}"

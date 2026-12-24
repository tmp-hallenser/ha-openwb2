"""Connect the simulated openWB to the throw-away broker."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import aiomqtt

from .broker import HOST, SIMULATOR, Broker
from .openwb import SimulatedOpenWB

INTERVAL = 10.0


class Simulator:
    """Publishes what the simulated openWB says and passes on writes.

    It can only connect to a broker from ``broker.py``, so it never reaches a
    real system.
    """

    def __init__(self, broker: Broker) -> None:
        """Prepare the queue between openWB and the broker."""
        self._broker = broker
        self._queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
        self.running = True

    def publish(self, topic: str, payload: str) -> None:
        """Publish something soon; this is what the simulated openWB calls."""
        self._queue.put_nowait((topic, payload))

    async def idle(self) -> None:
        """Wait until everything has been published."""
        await self._queue.join()

    @asynccontextmanager
    async def run(self, openwb: SimulatedOpenWB) -> AsyncIterator[None]:
        """Keep the simulated openWB connected inside this context."""
        task = asyncio.create_task(self._run(openwb))
        try:
            yield
        finally:
            task.cancel()
            await asyncio.wait([task])

    async def _run(self, openwb: SimulatedOpenWB) -> None:
        while True:
            try:
                async with (
                    aiomqtt.Client(
                        HOST,
                        self._broker.plain_port,
                        username=SIMULATOR,
                        password=self._broker.simulator_password,
                    ) as client,
                    asyncio.TaskGroup() as tasks,
                ):
                    await client.subscribe(f"{self._broker.prefix}/set/#")
                    tasks.create_task(self._send(client))
                    tasks.create_task(self._receive(client, openwb))
                    tasks.create_task(self._tick(openwb))
            except* aiomqtt.MqttError:
                await asyncio.sleep(0.5)

    async def _send(self, client: aiomqtt.Client) -> None:
        while True:
            topic, payload = await self._queue.get()
            try:
                await client.publish(topic, payload, qos=1, retain=True)
            finally:
                self._queue.task_done()

    async def _receive(self, client: aiomqtt.Client, openwb: SimulatedOpenWB) -> None:
        async for message in client.messages:
            openwb.write(message.topic.value, bytes(message.payload).decode())

    async def _tick(self, openwb: SimulatedOpenWB) -> None:
        while True:
            await asyncio.sleep(INTERVAL)
            if self.running:
                openwb.tick()

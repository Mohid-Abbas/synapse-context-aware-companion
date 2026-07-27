"""Async MQTT bus wrapping aiomqtt.

Usage:
    bus = MqttBus("127.0.0.1")
    async with bus.session():
        await bus.subscribe(T_LOCKET_GPS, T_BRACELET_VITALS)
        async for topic, payload in bus.messages():
            ...
"""
from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

import aiomqtt

from . import protocol as P

log = logging.getLogger(__name__)


class MqttBus:
    def __init__(self, host: str = P.MQTT_HOST, port: int = P.MQTT_PORT,
                 identifier: str = "synapse-hub"):
        self.host = host
        self.port = port
        self.identifier = identifier        # change for sibling tools so two
                                             # clients don't kick each other off
        self._client: aiomqtt.Client | None = None

    @asynccontextmanager
    async def session(self):
        """Open a connection for the duration of the `async with` block."""
        async with aiomqtt.Client(
            hostname=self.host,
            port=self.port,
            identifier=self.identifier,
            keepalive=30,
        ) as c:
            self._client = c
            log.info("MQTT connected to %s:%d", self.host, self.port)
            try:
                yield self
            finally:
                self._client = None
                log.info("MQTT disconnected")

    async def subscribe(self, *topics: str, qos: int = 1) -> None:
        if self._client is None:
            raise RuntimeError("MqttBus not in session()")
        for t in topics:
            await self._client.subscribe(t, qos=qos)
            log.debug("subscribed: %s", t)

    async def publish_json(self, topic: str, payload: dict, qos: int = 1,
                           retain: bool = False) -> None:
        if self._client is None:
            raise RuntimeError("MqttBus not in session()")
        await self._client.publish(topic, json.dumps(payload),
                                   qos=qos, retain=retain)

    async def messages(self) -> AsyncIterator[tuple[str, dict | bytes]]:
        """Yield (topic, payload) tuples. JSON is auto-decoded; non-JSON
        payloads are delivered raw so the caller can decide what to do.
        """
        if self._client is None:
            raise RuntimeError("MqttBus not in session()")
        async for msg in self._client.messages:
            topic = str(msg.topic)
            try:
                yield topic, json.loads(msg.payload)
            except (json.JSONDecodeError, UnicodeDecodeError):
                yield topic, bytes(msg.payload)

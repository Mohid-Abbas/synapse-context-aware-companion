"""Raw TCP audio server.

The Locket opens a single TCP connection to AUDIO_TCP_PORT and streams
length-prefixed PCM16 frames. The server pushes those frames onto an
internal queue; the AI pipeline consumes them via `frames()`.

Wire format per frame:
    [uint32 big-endian length N]  [N bytes of PCM16 little-endian samples]
"""
from __future__ import annotations

import asyncio
import logging
import struct
from typing import AsyncIterator

from . import protocol as P

log = logging.getLogger(__name__)


class AudioTcpServer:
    def __init__(self,
                 host: str = P.AUDIO_TCP_HOST,
                 port: int = P.AUDIO_TCP_PORT,
                 buffer_frames: int = 200):
        self.host = host
        self.port = port
        self._q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=buffer_frames)
        self._server: asyncio.base_events.Server | None = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle,
                                                  self.host, self.port)
        log.info("Audio TCP listening on %s:%d", self.host, self.port)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def serve_forever(self) -> None:
        if self._server is None:
            await self.start()
        async with self._server:
            await self._server.serve_forever()

    async def frames(self) -> AsyncIterator[bytes]:
        """Yield raw PCM16-LE chunks as they arrive from the Locket."""
        while True:
            yield await self._q.get()

    async def _handle(self,
                      reader: asyncio.StreamReader,
                      writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        log.info("Locket audio stream connected from %s", peer)
        try:
            while True:
                hdr = await reader.readexactly(4)
                (n,) = struct.unpack(">I", hdr)
                if n == 0 or n > P.AUDIO_FRAME_MAX_BYTES:
                    log.error("Bad audio frame length=%d, closing connection", n)
                    break
                chunk = await reader.readexactly(n)
                try:
                    self._q.put_nowait(chunk)
                except asyncio.QueueFull:
                    # Audio pipeline is falling behind. Drop the oldest frame
                    # so we keep current rather than stall the network.
                    try:
                        _ = self._q.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                    self._q.put_nowait(chunk)
        except asyncio.IncompleteReadError:
            log.info("Locket audio stream closed by peer %s", peer)
        except Exception:
            log.exception("Audio TCP handler error")
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

"""Audio pipeline: PCM frames -> Whisper -> Ollama -> Scheduler.

Frames stream in at 20 ms each from the Locket's TCP socket. The pipeline
buffers them into utterance-sized segments using two rules:

  1. Silence cut: if no new frame for `silence_close_ms` (Locket's VAD
     dropped to silence), flush the buffer if it's long enough.
  2. Length cap: if the buffer reaches `max_segment_ms`, flush regardless
     (prevents runaway buffers during sustained speech).

Each flushed segment goes through STT -> optional speaker ID -> Ollama
task extraction. Extracted tasks land in the scheduler; the bracelet gets
an immediate ack so the user knows the system heard them.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import AsyncIterator, Optional

from .stt import WhisperSTT, is_hallucination
from .nlp import (
    OllamaTaskExtractor,
    parse_when,
    looks_task_like,
    boost_priority_for_keywords,
)
from ..ui.bracelet_dispatcher import format_time_short

log = logging.getLogger(__name__)


class AudioPipeline:
    def __init__(self, cfg: dict, scheduler, dispatcher):
        self.cfg        = cfg
        self.scheduler  = scheduler
        self.dispatcher = dispatcher

        self.stt = WhisperSTT(cfg["stt"])
        self.nlp = OllamaTaskExtractor(cfg["nlp"])

        spk_cfg = cfg.get("speaker_id", {})
        self.speaker = None
        if spk_cfg.get("enabled"):
            from .speaker_id import SpeakerID
            self.speaker = SpeakerID(spk_cfg)

        self._buf = bytearray()
        self._buf_lock: asyncio.Lock = asyncio.Lock()
        self._last_frame_ts: Optional[float] = None

        self._sample_rate      = 16000
        self._bytes_per_sample = 2
        self._silence_close_ms = int(cfg["stt"].get("silence_close_ms", 800))
        self._min_seg_ms       = int(cfg["stt"].get("min_segment_ms", 600))
        self._max_seg_ms       = int(cfg["stt"].get("max_segment_ms", 8000))

    def _duration_ms(self) -> int:
        bytes_per_sec = self._sample_rate * self._bytes_per_sample
        return int(len(self._buf) / bytes_per_sec * 1000)

    async def run(self, frames: AsyncIterator[bytes]) -> None:
        log.info("AudioPipeline starting (STT=%s, NLP=%s, speakerID=%s)",
                 self.cfg["stt"]["model_size"],
                 self.cfg["nlp"]["model"],
                 "on" if self.speaker else "off")

        flusher = asyncio.create_task(self._silence_flush_loop(),
                                      name="audio_silence_flush")
        try:
            async for frame in frames:
                async with self._buf_lock:
                    self._buf.extend(frame)
                    self._last_frame_ts = time.monotonic()
                if self._duration_ms() >= self._max_seg_ms:
                    await self._flush(reason="max_length")
        finally:
            flusher.cancel()

    async def _silence_flush_loop(self):
        while True:
            await asyncio.sleep(0.2)
            if not self._buf or self._last_frame_ts is None:
                continue
            quiet_ms = int((time.monotonic() - self._last_frame_ts) * 1000)
            if quiet_ms < self._silence_close_ms:
                continue
            if self._duration_ms() < self._min_seg_ms:
                async with self._buf_lock:
                    self._buf.clear()
                    self._last_frame_ts = None
                continue
            await self._flush(reason="silence")

    async def _flush(self, reason: str):
        async with self._buf_lock:
            if not self._buf:
                return
            audio_bytes = bytes(self._buf)
            self._buf.clear()
            self._last_frame_ts = None

        bytes_per_sec = self._sample_rate * self._bytes_per_sample
        dur_ms = int(len(audio_bytes) / bytes_per_sec * 1000)
        log.info("Flushing audio segment %d ms (reason=%s)", dur_ms, reason)
        try:
            await self._process(audio_bytes)
        except Exception:
            log.exception("Pipeline error processing segment")

    async def _process(self, audio_bytes: bytes):
        # Heavy work in worker threads so the event loop stays responsive.
        stt_result = await asyncio.to_thread(self.stt.transcribe_pcm16,
                                             audio_bytes)
        text = stt_result.get("text", "").strip()
        lang = stt_result.get("language")
        if not text:
            log.info("STT empty (lang=%s)", lang)
            return
        log.info("STT [%s] %s", lang, text)

        # Filter 1: known Whisper hallucinations on noise/silence/music.
        if is_hallucination(text):
            log.info("Dropping suspected Whisper hallucination: %r", text)
            return

        # Filter 2: cheap regex - no task-like vocabulary -> skip the LLM
        # entirely. Saves a ~500 ms inference round-trip and removes a major
        # over-extraction source.
        if not looks_task_like(text):
            log.info("Transcript looks like chitchat (no task indicators); "
                     "skipping LLM extraction")
            return

        speaker_name: Optional[str] = None
        speaker_priority: Optional[int] = None
        if self.speaker is not None:
            spk = await asyncio.to_thread(self.speaker.identify, audio_bytes)
            speaker_name     = spk["name"]
            speaker_priority = spk["priority"]
            log.info("Speaker: %s (sim=%.2f, priority=%d)",
                     spk["name"], spk["similarity"], spk["priority"])

        extracted = await self.nlp.extract(text)
        intent  = extracted.get("intent", "chitchat")
        tasks   = extracted.get("tasks", [])
        log.info("NLP intent=%s tasks=%d", intent, len(tasks))

        for t in tasks:
            desc = (t.get("description") or "").strip()
            if not desc:
                continue
            fire_at = parse_when(t.get("when", "now"))
            if fire_at is None:
                continue
            priority = int(t.get("priority", 1))
            priority = boost_priority_for_keywords(desc, priority)
            if speaker_priority is not None:
                priority = max(priority, speaker_priority)
            await self.scheduler.add(
                description=desc, fire_at=fire_at, priority=priority,
                speaker=speaker_name, source="transcript",
            )
            try:
                # Acknowledgment haptic + OLED so the wearer knows the system
                # heard them. Single short pulse - distinct from the firing
                # patterns (double/triple/long) used when the task actually
                # comes due. The OLED shows the task text + its scheduled
                # time (right-aligned), so no "Scheduled:" prefix is needed.
                await self.dispatcher.vibrate(pattern="single",
                                              duration_ms=150)
                await self.dispatcher.show_task(
                    desc[:32],
                    priority=priority,
                    expires_at=fire_at,
                    time_str=format_time_short(fire_at),
                )
            except Exception:
                log.exception("Ack to bracelet failed")

        if intent == "navigate":
            dest = extracted.get("destination")
            log.info("Navigate intent (destination=%r) - "
                     "drive via hub.tools.test_nav for now", dest)

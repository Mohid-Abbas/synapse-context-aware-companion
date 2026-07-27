"""Synapse hub - asyncio entrypoint.

Wires together:
  - MQTT bus (telemetry + commands, via Mosquitto)
  - Raw TCP audio server (Locket -> Hub PCM stream)
  - SQLite store (tasks + telemetry log)
  - Time-queue scheduler (fires tasks at scheduled epoch times)
  - Bracelet dispatcher (publishes commands to the bracelet)
  - Audio consumer (Part 4a: counts frames; Part 4b: STT + NLP -> scheduler)

Run from the repo root:
    python hub/main.py
"""
from __future__ import annotations

import os
# Windows + Anaconda + pip-installed PyTorch all ship their own copy of the
# Intel OpenMP runtime (libiomp5md.dll). When ctranslate2 loads Whisper they
# collide and crash with "OMP: Error #15". This env var lets them coexist;
# Intel marks it "unsafe" but it's the de-facto fix for every PyTorch-on-
# Windows + faster-whisper combo. Must be set BEFORE torch is imported.
os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")

import asyncio
import logging
import signal
import sys
import time
from pathlib import Path

import yaml

# Make 'hub' importable when launched as a script.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hub.transport import MqttBus, AudioTcpServer, beacon_loop, protocol as P
from hub.ui.bracelet_dispatcher import BraceletDispatcher
from hub.scheduler.persistence import Store
from hub.scheduler.queue import Scheduler


CONFIG_PATH = Path(__file__).parent / "config.yaml"


def load_config() -> dict:
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


# ============================================================================
# Telemetry router: persists everything to SQLite and logs a friendly summary.
# Also forwards step count from the Locket to the Bracelet OLED.
# ============================================================================
async def telemetry_router(bus: MqttBus, store: Store,
                           dispatcher: BraceletDispatcher):
    log = logging.getLogger("telemetry")
    last_steps_pushed = -1

    async for topic, payload in bus.messages():
        if topic.endswith("/cmd"):
            continue                              # don't echo our own commands
        if not isinstance(payload, dict):
            store.log_telemetry(topic, {"raw": str(payload)})
            continue

        store.log_telemetry(topic, payload)

        if topic == P.T_BRACELET_VITALS:
            log.info("vitals  HR=%-3s temp=%-4s finger=%s",
                     payload.get("hr"),
                     payload.get("temp_die"),
                     payload.get("finger"))

        elif topic == P.T_LOCKET_GPS:
            if payload.get("fix"):
                log.info("gps     %.6f, %.6f  sats=%s hdop=%s",
                         payload.get("lat"), payload.get("lon"),
                         payload.get("sats"), payload.get("hdop"))
            else:
                log.debug("gps     no fix yet")

        elif topic == P.T_LOCKET_MOTION:
            steps = payload.get("steps")
            log.info("motion  steps=%s", steps)
            # Mirror to the bracelet OLED once per increase to keep MQTT quiet.
            if isinstance(steps, int) and steps != last_steps_pushed:
                last_steps_pushed = steps
                try:
                    await dispatcher.push_steps(steps)
                except Exception:
                    log.exception("Failed to push steps to bracelet")

        elif topic.endswith("/status"):
            log.info("status  %-30s %s", topic, payload.get("state"))


# ============================================================================
# AI model pre-warm.
# Loads Whisper + Ollama (+ optionally ECAPA-TDNN) into VRAM right after
# hub startup so the FIRST audio segment doesn't pay the ~30-90s model-
# load tax. The models are singletons - the audio pipeline's later
# WhisperSTT/OllamaTaskExtractor/SpeakerID instances reuse the loaded
# VRAM state automatically.
#
# Runs as a fire-and-forget background task; if it fails, the system
# falls back to lazy-loading on first transcript (current behaviour).
# ============================================================================
async def preload_ai_models(cfg: dict):
    log = logging.getLogger("preload")
    if not cfg.get("ai", {}).get("enabled"):
        log.info("AI disabled; skipping model preload")
        return

    # Lazy import so the foundation still runs without AI deps installed.
    from hub.ai.stt import WhisperSTT
    from hub.ai.nlp import OllamaTaskExtractor

    log.info("Pre-warming AI models in the background...")

    # ---- Whisper -----------------------------------------------------------
    # Model load is a blocking C call. Run in a worker thread so the
    # asyncio loop (MQTT, audio TCP, scheduler) stays responsive.
    t0 = time.monotonic()
    try:
        await asyncio.to_thread(WhisperSTT(cfg["ai"]["stt"]).preload)
        log.info("  Whisper '%s' on %s -> ready in %.1fs",
                 cfg["ai"]["stt"]["model_size"],
                 cfg["ai"]["stt"]["device"],
                 time.monotonic() - t0)
    except Exception:
        log.exception("  Whisper preload failed - will retry lazily")

    # ---- Ollama ------------------------------------------------------------
    # HTTP-based, natively async. The 1-token chat triggers VRAM load,
    # keep_alive=24h prevents the idle-unload that Ollama does by default.
    t0 = time.monotonic()
    try:
        await OllamaTaskExtractor(cfg["ai"]["nlp"]).preload()
        log.info("  Ollama '%s' warmed -> ready in %.1fs (keep_alive=24h)",
                 cfg["ai"]["nlp"]["model"],
                 time.monotonic() - t0)
    except Exception:
        log.exception("  Ollama preload failed - will retry lazily")

    # ---- Speaker ID (optional) --------------------------------------------
    spk_cfg = cfg.get("ai", {}).get("speaker_id", {})
    if spk_cfg.get("enabled"):
        from hub.ai.speaker_id import SpeakerID
        t0 = time.monotonic()
        try:
            await asyncio.to_thread(SpeakerID(spk_cfg).preload)
            log.info("  ECAPA-TDNN speaker encoder ready in %.1fs",
                     time.monotonic() - t0)
        except Exception:
            log.exception("  Speaker encoder preload failed")

    log.info("AI preload complete - first transcript should be near-instant.")


# ============================================================================
# Audio consumer.
# Part 4a: just counts frames so you can verify the Locket is streaming.
# Part 4b: replaces this with the real STT -> NLP -> scheduler pipeline.
# ============================================================================
async def audio_consumer(audio: AudioTcpServer, scheduler: Scheduler,
                         dispatcher: BraceletDispatcher, cfg: dict):
    log = logging.getLogger("audio")
    if cfg.get("ai", {}).get("enabled"):
        # Lazy import so the foundation runs even without the AI deps installed.
        from hub.ai.pipeline import AudioPipeline
        pipeline = AudioPipeline(cfg["ai"], scheduler, dispatcher)
        await pipeline.run(audio.frames())
        return

    log.info("AI pipeline disabled - counting frames only "
             "(enable in config.yaml once Part 4b is installed)")
    n = 0
    async for _ in audio.frames():
        n += 1
        if n % 50 == 0:
            log.info("received %d audio frames (~%.1fs)", n, n * 0.020)


# ============================================================================
# Orchestrator
# ============================================================================
async def amain():
    cfg = load_config()
    logging.basicConfig(
        level=getattr(logging, cfg.get("logging", {}).get("level", "INFO")),
        format="%(asctime)s [%(name)-10s] %(message)s",
        datefmt="%H:%M:%S",
    )
    log = logging.getLogger("hub")
    log.info("Synapse hub starting")

    store = Store(cfg["scheduler"]["db_path"])
    bus   = MqttBus(cfg["mqtt"]["host"], cfg["mqtt"]["port"])
    audio = AudioTcpServer(cfg["audio_tcp"]["host"], cfg["audio_tcp"]["port"])

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass                                 # Windows: KeyboardInterrupt path

    async with bus.session() as b:
        dispatcher = BraceletDispatcher(b)

        async def on_fire(task: dict):
            log.info("FIRE task #%s : %s",
                     task.get("id"), task.get("description"))
            try:
                await dispatcher.fire_task(task)
            except Exception:
                log.exception("Dispatcher failed on task %s", task)

        scheduler = Scheduler(store, on_fire)
        restored = await scheduler.restore()
        log.info("Restored %d pending task(s) from SQLite", restored)

        await b.subscribe(*P.ALL_TELEMETRY)

        # Fire-and-forget AI preload. Doesn't go in the wait set because
        # it's a finite task; its completion shouldn't tear down the hub.
        asyncio.create_task(preload_ai_models(cfg), name="ai_preload")

        tasks = [
            asyncio.create_task(audio.serve_forever(),
                                name="audio_tcp"),
            asyncio.create_task(scheduler.run(),
                                name="scheduler"),
            asyncio.create_task(telemetry_router(b, store, dispatcher),
                                name="telemetry"),
            asyncio.create_task(audio_consumer(audio, scheduler, dispatcher, cfg),
                                name="audio_consumer"),
            asyncio.create_task(beacon_loop(),
                                name="discovery_beacon"),
        ]
        stopper = asyncio.create_task(stop.wait(), name="stop")

        done, pending = await asyncio.wait(
            tasks + [stopper], return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
        for t in done:
            if t is stopper:
                continue
            if t.exception():
                log.error("Task %s crashed: %s", t.get_name(), t.exception())

    log.info("Synapse hub stopped cleanly")


if __name__ == "__main__":
    # Windows: paho-mqtt needs add_reader/add_writer which ProactorEventLoop
    # (the default since Python 3.8) doesn't implement. Force selector.
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        asyncio.run(amain())
    except KeyboardInterrupt:
        pass

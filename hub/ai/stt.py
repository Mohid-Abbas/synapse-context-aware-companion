"""Faster-whisper STT wrapper.

The model is lazy-loaded and shared across instances (class-level singleton)
so we only pay the GPU load once, even if the pipeline is reconfigured.
"""
from __future__ import annotations

import logging
import threading
from typing import Optional

import numpy as np

log = logging.getLogger(__name__)


# ----------------------------------------------------------------------------
# Hallucination filter.
# Whisper - especially small/base - invents plausible English on low-SNR audio
# (noise, music, distant chatter, silence). These are the most common bogus
# outputs taken from the training-data leakage: YouTube end-cards and similar.
# Anything matching the patterns below is dropped before reaching the LLM.
# ----------------------------------------------------------------------------
_HALLUCINATION_PATTERNS = (
    "thank you for watching",
    "thanks for watching",
    "thank you so much for watching",
    "thanks so much for watching",
    "subscribe to my channel",
    "subscribe to the channel",
    "subscribe and like",
    "see you in the next one",
    "see you next time",
    "see you in the next video",
    "thanks for listening",
    "thank you for listening",
    "bye-bye",
    "bye for now",
)


def is_hallucination(text: str) -> bool:
    """Return True if `text` matches a known Whisper-on-noise hallucination."""
    t = text.lower().strip(" .,!?\"'-")
    # Single-word or empty utterances ("you", "hmm", "uh") are almost always
    # noise rather than real speech.
    if len(t) < 4:
        return True
    return any(p in t for p in _HALLUCINATION_PATTERNS)


class WhisperSTT:
    _model = None
    _model_lock = threading.Lock()

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.model_size  = cfg.get("model_size", "small")
        self.device      = cfg.get("device", "cuda")
        self.compute_type = cfg.get("compute_type", "float16")
        self.language: Optional[str] = cfg.get("language")
        # When True, Whisper translates non-English speech directly to English
        # so the downstream LLM never has to deal with Urdu. English speech
        # passes through unchanged (Whisper detects language internally).
        self.translate_to_english = bool(cfg.get("translate_to_english", True))
        # Silero VAD inside Whisper. Default Silero threshold (0.5) is strict
        # and drops quiet/low-amplitude speech. 0.3 is a good balance; 0.2 is
        # very lenient; set vad_filter: false to disable entirely and trust
        # the Locket's energy VAD alone.
        self.vad_filter         = bool(cfg.get("vad_filter", True))
        self.vad_threshold      = float(cfg.get("vad_threshold", 0.3))
        self.vad_min_speech_ms  = int(cfg.get("vad_min_speech_ms", 200))

    def _ensure_model(self):
        if WhisperSTT._model is not None:
            return WhisperSTT._model
        with WhisperSTT._model_lock:
            if WhisperSTT._model is None:
                from faster_whisper import WhisperModel
                log.info("Loading Whisper model=%s device=%s compute=%s",
                         self.model_size, self.device, self.compute_type)
                WhisperSTT._model = WhisperModel(
                    self.model_size,
                    device=self.device,
                    compute_type=self.compute_type,
                )
                log.info("Whisper model loaded")
        return WhisperSTT._model

    def preload(self) -> None:
        """Force the model to load now (blocking).

        Safe to call from a worker thread. Subsequent transcribe calls -
        from this or any other WhisperSTT instance - reuse the same
        weights through the class-level singleton, so there's no extra
        VRAM cost.
        """
        self._ensure_model()

    def transcribe_pcm16(self, audio_bytes: bytes) -> dict:
        """Transcribe a chunk of PCM16-LE mono @ 16 kHz.

        Returns: {"text": str, "language": str | None,
                  "language_probability": float, "segments": [...]}.
        """
        model = self._ensure_model()
        audio = (np.frombuffer(audio_bytes, dtype=np.int16)
                 .astype(np.float32) / 32768.0)
        if audio.size == 0:
            return {"text": "", "language": None,
                    "language_probability": 0.0, "segments": []}

        task = "translate" if self.translate_to_english else "transcribe"
        vad_params = ({"threshold": self.vad_threshold,
                       "min_speech_duration_ms": self.vad_min_speech_ms}
                      if self.vad_filter else None)
        segments_gen, info = model.transcribe(
            audio,
            beam_size=5,
            language=self.language,
            task=task,
            # Silero NN VAD inside Whisper. Stricter than the Locket's RMS
            # energy VAD - threshold and minimum duration are config-tunable
            # (see hub/config.yaml -> ai.stt.vad_*).
            vad_filter=self.vad_filter,
            vad_parameters=vad_params,
            condition_on_previous_text=False,
        )

        segments, parts = [], []
        for s in segments_gen:
            t = s.text.strip()
            if not t:
                continue
            segments.append({"start": s.start, "end": s.end, "text": t})
            parts.append(t)

        return {
            "text": " ".join(parts).strip(),
            "language": info.language,
            "language_probability": float(info.language_probability),
            "segments": segments,
        }

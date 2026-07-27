"""Speaker identification via SpeechBrain ECAPA-TDNN.

Flow:
  1. enroll(name, audio_bytes, priority) -> stores a 192-d embedding +
     a priority value in voices.json.
  2. identify(audio_bytes) -> cosine-matches against all enrolled voices.
     Returns the best match above similarity_threshold, or "unknown".

The hub uses the returned priority to boost task priority for known voices
(e.g. parent -> priority 3 -> long vibration + bold OLED entry).
"""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)


class SpeakerID:
    _model = None
    _model_lock = threading.Lock()

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.voices_path = Path(cfg.get("voices_path", "data/voices.json"))
        self.threshold   = float(cfg.get("similarity_threshold", 0.55))
        self.voices = self._load_voices()

    # ---- persistence -----------------------------------------------------

    def _load_voices(self) -> dict:
        if not self.voices_path.exists():
            return {}
        try:
            return json.loads(self.voices_path.read_text(encoding="utf-8"))
        except Exception:
            log.exception("Failed to load %s", self.voices_path)
            return {}

    def _save_voices(self):
        self.voices_path.parent.mkdir(parents=True, exist_ok=True)
        self.voices_path.write_text(json.dumps(self.voices, indent=2),
                                    encoding="utf-8")

    # ---- model -----------------------------------------------------------

    def _ensure_model(self):
        if SpeakerID._model is not None:
            return SpeakerID._model
        with SpeakerID._model_lock:
            if SpeakerID._model is None:
                try:
                    from speechbrain.inference.speaker import EncoderClassifier
                except ImportError:
                    from speechbrain.pretrained import EncoderClassifier
                log.info("Loading ECAPA-TDNN speaker encoder ...")
                SpeakerID._model = EncoderClassifier.from_hparams(
                    source="speechbrain/spkrec-ecapa-voxceleb",
                    savedir="pretrained_models/spkrec-ecapa-voxceleb",
                    run_opts={"device": "cuda"},
                )
                log.info("ECAPA-TDNN loaded")
        return SpeakerID._model

    def preload(self) -> None:
        """Force the ECAPA-TDNN encoder to load now (blocking)."""
        self._ensure_model()

    def _embed_pcm16(self, audio_bytes: bytes) -> np.ndarray:
        import torch
        model = self._ensure_model()
        audio = (np.frombuffer(audio_bytes, dtype=np.int16)
                 .astype(np.float32) / 32768.0)
        t = torch.from_numpy(audio).unsqueeze(0)
        with torch.no_grad():
            emb = model.encode_batch(t).squeeze().cpu().numpy()
        return emb.astype(np.float32)

    # ---- public API ------------------------------------------------------

    def enroll(self, name: str, audio_bytes: bytes, priority: int = 2) -> None:
        emb = self._embed_pcm16(audio_bytes)
        self.voices[name] = {
            "embedding": emb.tolist(),
            "priority":  int(priority),
            "enrolled_at": int(time.time()),
        }
        self._save_voices()
        log.info("Enrolled voice %r (priority=%d, dim=%d)",
                 name, priority, emb.size)

    def identify(self, audio_bytes: bytes) -> dict:
        """{"name": <name|unknown>, "similarity": float, "priority": int}"""
        if not self.voices:
            return {"name": "unknown", "similarity": 0.0, "priority": 1}
        try:
            emb = self._embed_pcm16(audio_bytes)
        except Exception:
            log.exception("Embedding failed")
            return {"name": "unknown", "similarity": 0.0, "priority": 1}

        best_name, best_sim, best_pri = "unknown", 0.0, 1
        for name, info in self.voices.items():
            ref = np.asarray(info["embedding"], dtype=np.float32)
            denom = np.linalg.norm(ref) * np.linalg.norm(emb) + 1e-9
            sim = float(np.dot(ref, emb) / denom)
            if sim > best_sim:
                best_name, best_sim, best_pri = name, sim, int(info.get("priority", 1))

        if best_sim < self.threshold:
            return {"name": "unknown", "similarity": best_sim, "priority": 1}
        return {"name": best_name, "similarity": best_sim, "priority": best_pri}

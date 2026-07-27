import os
os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")  # see hub/main.py for context

"""Enroll a known voice into the speaker-priority engine.

Record (or borrow) a clean ~5 second WAV of the target voice at 16 kHz
mono, then run:

    python -m hub.tools.enroll_voice --name parent  --priority 3 --wav samples/dad.wav
    python -m hub.tools.enroll_voice --name friend  --priority 1 --wav samples/ali.wav
    python -m hub.tools.enroll_voice --name self    --priority 2 --wav samples/me.wav

The embeddings land in data/voices.json. Set ai.speaker_id.enabled: true
in hub/config.yaml to start using them.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import soundfile as sf
import numpy as np

from hub.ai.speaker_id import SpeakerID


def load_pcm16_from_wav(wav_path: str) -> bytes:
    audio, sr = sf.read(wav_path, dtype="int16")
    if audio.ndim > 1:
        audio = audio[:, 0]                      # drop stereo channel(s)
    if sr != 16000:
        raise SystemExit(f"WAV must be 16 kHz mono; got {sr} Hz")
    if audio.size < 16000:
        raise SystemExit("WAV is shorter than 1 second; need at least ~3 s")
    return audio.tobytes()


def main():
    p = argparse.ArgumentParser(description="Synapse voice enrollment")
    p.add_argument("--name", required=True,
                   help="Voice label, e.g. 'parent', 'friend'")
    p.add_argument("--priority", type=int, default=2, choices=[0, 1, 2, 3])
    p.add_argument("--wav", required=True,
                   help="16 kHz mono WAV file (>= 3 s of clean speech)")
    p.add_argument("--voices", default="data/voices.json")
    p.add_argument("--threshold", type=float, default=0.55)
    args = p.parse_args()

    sid = SpeakerID({
        "voices_path": args.voices,
        "similarity_threshold": args.threshold,
        "enabled": True,
    })
    pcm = load_pcm16_from_wav(args.wav)
    sid.enroll(args.name, pcm, priority=args.priority)
    print(f"Enrolled '{args.name}' (priority={args.priority}) -> {args.voices}")


if __name__ == "__main__":
    main()

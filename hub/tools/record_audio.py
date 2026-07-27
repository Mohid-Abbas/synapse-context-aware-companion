"""Mic recorder - capture the Locket's audio stream to a WAV file.

Use this when you suspect "Whisper isn't transcribing" might actually be
"the mic / VAD / TCP path isn't delivering audio in the first place". It
opens the same TCP port the hub listens on, accepts the Locket's stream,
and writes raw 16 kHz mono PCM to a standard WAV you can play back in any
audio player (Windows Media Player, VLC, Audacity).

Important: stop the main hub first - they both want port 5005, so only
one can be running. The discovery beacon should still be on so the Locket
knows where to connect.

Usage:
    python -m hub.tools.record_audio
    python -m hub.tools.record_audio --out my_test.wav
    python -m hub.tools.record_audio --duration 15      # auto-stop after 15s of AUDIO
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import time
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from hub.transport.audio_tcp import AudioTcpServer
from hub.transport import protocol as P


async def amain():
    parser = argparse.ArgumentParser(description="Record Locket audio to WAV")
    parser.add_argument("--out", default=None,
                        help="Output WAV path. Default: recording_<timestamp>.wav")
    parser.add_argument("--port", type=int, default=P.AUDIO_TCP_PORT,
                        help="TCP port (default 5005, must match the hub)")
    parser.add_argument("--duration", type=float, default=0,
                        help="Auto-stop after N seconds of received audio "
                             "(0 = run until Ctrl+C)")
    args = parser.parse_args()

    out_path = (args.out
                or f"recording_{time.strftime('%Y%m%d_%H%M%S')}.wav")

    server = AudioTcpServer(port=args.port)
    await server.start()

    print(f"Listening on TCP port {args.port}")
    print(f"Writing to: {out_path}")
    print()
    print("Make sure:")
    print("  - main.py is NOT running (it would steal port 5005)")
    print("  - run_beacon is running so the Locket can find this laptop")
    print()
    print("Locket VAD only sends speech-level audio (RMS above ~600). Speak")
    print("clearly and at normal volume. Silence is filtered at the source -")
    print("the WAV will contain only the speech bursts, gap-free.")
    print("Press Ctrl+C to stop.\n")

    wav = wave.open(out_path, "wb")
    wav.setnchannels(1)
    wav.setsampwidth(P.AUDIO_BYTES_PER_SAMPLE)
    wav.setframerate(P.AUDIO_SAMPLE_RATE)

    n_frames = 0
    n_bytes  = 0
    started  = time.monotonic()

    try:
        async for frame in server.frames():
            wav.writeframes(frame)
            n_frames += 1
            n_bytes  += len(frame)
            audio_s   = n_bytes / (P.AUDIO_BYTES_PER_SAMPLE * P.AUDIO_SAMPLE_RATE)
            elapsed   = time.monotonic() - started
            if n_frames % 25 == 0:
                print(f"  {elapsed:6.1f}s wall | {audio_s:5.2f}s audio | "
                      f"{n_frames} frames", end="\r")
            if args.duration > 0 and audio_s >= args.duration:
                print("\nDuration limit reached.")
                break
    except KeyboardInterrupt:
        print("\nStopped by user.")
    except Exception:
        import traceback
        traceback.print_exc()
    finally:
        wav.close()
        await server.stop()

    audio_s = n_bytes / (P.AUDIO_BYTES_PER_SAMPLE * P.AUDIO_SAMPLE_RATE)
    elapsed = time.monotonic() - started
    print()
    print(f"Saved {out_path}")
    print(f"  Frames:    {n_frames}")
    print(f"  Audio:     {audio_s:.2f}s captured")
    print(f"  Wall:      {elapsed:.2f}s elapsed")

    if n_frames == 0:
        print()
        print("WARNING: zero audio received. Diagnosis tree:")
        print("  1. Is the Locket online? (check its Serial monitor for")
        print("     [mqtt] connected + [discovery] hub IP lines)")
        print("  2. Did run_beacon report 'Beacon advertising hub at <ip>'?")
        print("  3. Is anything else bound to port 5005 ?")
        print("       netstat -an | findstr :5005")
        print("  4. Locket VAD too strict for your voice? Try shouting once")
        print("     to confirm the threshold can be crossed. If shouting also")
        print("     produces no audio, lower VAD_RMS_THRESHOLD in")
        print("     firmware/locket/locket.ino (default 600 -> try 200), then")
        print("     OTA-reflash.")
        print("  5. Last resort: I2S wiring. INMP441 pins WS=15, SCK=14, SD=32,")
        print("     L/R -> GND, VDD = 3V3. Reseat and re-check.")
    elif audio_s < 0.5:
        print()
        print("Very short capture - some audio reached the hub but it could")
        print("be a stray VAD trigger (noise, mic settling). Try recording")
        print("again while speaking continuously for a few seconds.")


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(amain())

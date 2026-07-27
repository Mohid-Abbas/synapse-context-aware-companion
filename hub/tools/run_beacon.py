"""Standalone hub-discovery beacon.

Run this whenever you want the ESPs to know where the laptop is, but you
don't want to start the full hub (e.g. hardware-only bring-up, manual demos
with trigger_test, or just smoke-testing Mosquitto wiring).

Usage:
    python -m hub.tools.run_beacon

Leave it running in a spare terminal. It broadcasts every 3 seconds and
costs essentially zero CPU.
"""
from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from hub.transport.discovery import beacon_loop, detect_lan_ip


async def amain():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)-15s] %(message)s",
        datefmt="%H:%M:%S",
    )
    print(f"Beacon starting (laptop IP: {detect_lan_ip()}). Ctrl+C to stop.")
    await beacon_loop()


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        asyncio.run(amain())
    except KeyboardInterrupt:
        pass

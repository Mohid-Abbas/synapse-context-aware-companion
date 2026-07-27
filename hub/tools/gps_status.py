"""Live GPS status monitor.

Subscribes to synapse/locket/gps and prints whatever the Locket reports.
Useful for confirming the NEO-6M has acquired a fix before starting
navigation.

Usage:
    python -m hub.tools.gps_status
"""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from hub.transport import MqttBus, protocol as P


async def amain():
    bus = MqttBus(identifier="synapse-gps-monitor")
    last_fix_ts = 0.0
    fix_count = 0

    async with bus.session() as b:
        await b.subscribe(P.T_LOCKET_GPS)
        print("Watching synapse/locket/gps  (Ctrl+C to stop)")
        print("-" * 60)
        async for topic, payload in b.messages():
            if topic != P.T_LOCKET_GPS or not isinstance(payload, dict):
                continue
            now = time.strftime("%H:%M:%S")
            if payload.get("fix"):
                fix_count += 1
                last_fix_ts = time.time()
                lat = payload.get("lat", 0.0)
                lon = payload.get("lon", 0.0)
                sats = payload.get("sats", 0)
                hdop = payload.get("hdop", 99.9)
                quality = "GOOD" if hdop < 2.0 else "OK" if hdop < 5.0 else "POOR"
                print(f"{now}  FIX  lat={lat:.6f}  lon={lon:.6f}  "
                      f"sats={sats:>2}  hdop={hdop:>4.1f} ({quality})")
            else:
                age = (time.time() - last_fix_ts) if last_fix_ts else None
                age_str = f"last fix {int(age)}s ago" if age else "never had a fix"
                chars = payload.get("chars", 0)
                ok    = payload.get("ok", 0)
                bad   = payload.get("bad", 0)
                sats  = payload.get("sats", 0)
                print(f"{now}  SEARCHING  chars={chars:>6} ok={ok:>4} "
                      f"bad={bad:>3} sats={sats:>2}  ({age_str})")


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        asyncio.run(amain())
    except KeyboardInterrupt:
        pass

"""Manual bracelet trigger CLI.

Lets you drive the bracelet without the AI pipeline running. Useful for
demo rehearsals, hardware debugging, and viva questions like "show me
that the OLED nav page works."

Usage from the repo root (with Mosquitto + bracelet flashed and online):

    python -m hub.tools.trigger_test vibrate --pattern double
    python -m hub.tools.trigger_test task "Call Mom" --priority 2
    python -m hub.tools.trigger_test nav --arrow left --distance 25 --instruction "Turn left in 25m"
    python -m hub.tools.trigger_test page tasks
    python -m hub.tools.trigger_test schedule "Demo task" --in 30
    python -m hub.tools.trigger_test clear
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

# Allow `python hub/tools/trigger_test.py` as well as `-m hub.tools.trigger_test`.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from hub.transport import MqttBus
from hub.scheduler.persistence import Store
from hub.ui.bracelet_dispatcher import BraceletDispatcher


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Synapse bracelet trigger CLI")
    p.add_argument("--mqtt-host", default="127.0.0.1")
    p.add_argument("--mqtt-port", type=int, default=1883)
    sub = p.add_subparsers(dest="cmd", required=True)

    pv = sub.add_parser("vibrate")
    pv.add_argument("--pattern", default="single",
                    choices=["single", "double", "long"])
    pv.add_argument("--duration", type=int, default=300)

    pt = sub.add_parser("task")
    pt.add_argument("text")
    pt.add_argument("--priority", type=int, default=1)

    pn = sub.add_parser("nav")
    pn.add_argument("--arrow", default="up",
                    choices=["up", "left", "right", "uturn"])
    pn.add_argument("--distance", type=int, default=10)
    pn.add_argument("--instruction", default="")

    pp = sub.add_parser("page")
    pp.add_argument("name", choices=["vitals", "tasks", "nav"])

    ps = sub.add_parser("schedule")
    ps.add_argument("text")
    ps.add_argument("--in", dest="in_seconds", type=int, default=30,
                    help="Fire N seconds from now (default 30)")
    ps.add_argument("--priority", type=int, default=1)
    ps.add_argument("--db", default="data/synapse.db")

    sub.add_parser("clear")

    return p


async def amain():
    args = build_parser().parse_args()
    bus = MqttBus(args.mqtt_host, args.mqtt_port)

    async with bus.session() as b:
        d = BraceletDispatcher(b)

        if args.cmd == "vibrate":
            await d.vibrate(args.pattern, args.duration)
        elif args.cmd == "task":
            await d.show_task(args.text, args.priority,
                              expires_at=int(time.time()) + 300)
        elif args.cmd == "nav":
            await d.show_nav(args.arrow, args.distance, args.instruction)
        elif args.cmd == "page":
            await d.set_page(args.name)
        elif args.cmd == "clear":
            await d.clear()
        elif args.cmd == "schedule":
            store = Store(args.db)
            fire_at = int(time.time()) + args.in_seconds
            task_id = store.add_task(args.text, fire_at, args.priority,
                                     speaker=None, source="manual")
            print(f"Scheduled task #{task_id} at "
                  f"{time.strftime('%H:%M:%S', time.localtime(fire_at))} "
                  f"({args.in_seconds}s from now). Hub must be running to fire it.")

        # Give the MQTT publish a moment to flush before disconnecting.
        await asyncio.sleep(0.3)
        print("OK")


if __name__ == "__main__":
    # Windows: paho-mqtt needs add_reader/add_writer which ProactorEventLoop
    # (the default since Python 3.8) doesn't implement. Force selector.
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(amain())

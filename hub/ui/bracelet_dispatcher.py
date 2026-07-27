"""Bracelet command helpers - thin layer over the MQTT bus.

Anything that wants the bracelet to do something (vibrate, show a task,
draw a nav arrow, switch page) goes through this class.
"""
from __future__ import annotations

import datetime
import logging
import time

from ..transport import protocol as P
from ..transport.mqtt_bus import MqttBus

log = logging.getLogger(__name__)


def format_time_short(epoch: int) -> str:
    """Compact OLED-friendly time string for a fire_at timestamp.

    Examples:
        today      ->  "5PM", "5:30PM"
        tomorrow   ->  "T 9AM"
        this week  ->  "Tu 3PM"
        further    ->  "5/20 9AM"
        imminent   ->  "Now"
    Capped at ~8 characters so there's room for the task text on the same
    OLED line (the SH1106 fits ~21 chars/line at size 1).
    """
    if epoch <= 0:
        return ""
    if epoch < time.time() + 60:
        return "Now"
    dt  = datetime.datetime.fromtimestamp(epoch)
    now = datetime.datetime.now()

    h12     = dt.hour % 12 or 12
    suffix  = "AM" if dt.hour < 12 else "PM"
    time_part = (f"{h12}{suffix}"
                 if dt.minute == 0
                 else f"{h12}:{dt.minute:02d}{suffix}")

    days_diff = (dt.date() - now.date()).days
    if days_diff == 0:
        return time_part
    if days_diff == 1:
        return f"T {time_part}"
    if 1 < days_diff < 7:
        return f"{dt.strftime('%a')[:2]} {time_part}"
    return f"{dt.month}/{dt.day} {time_part}"


class BraceletDispatcher:
    def __init__(self, bus: MqttBus):
        self.bus = bus

    async def vibrate(self, pattern: str = "single", duration_ms: int = 300) -> None:
        await self.bus.publish_json(P.T_BRACELET_CMD, {
            "action": P.CMD_VIBRATE,
            "pattern": pattern,
            "duration_ms": duration_ms,
        })

    async def show_task(self, text: str, priority: int = 1,
                        expires_at: int = 0,
                        time_str: str = "") -> None:
        await self.bus.publish_json(P.T_BRACELET_CMD, {
            "action": P.CMD_SHOW_TASK,
            "text": text,
            "priority": priority,
            "expires_at": expires_at,
            "time_str": time_str,
        })

    async def show_nav(self, arrow: str, distance_m: int,
                       instruction: str = "") -> None:
        await self.bus.publish_json(P.T_BRACELET_CMD, {
            "action": P.CMD_SHOW_NAV,
            "arrow": arrow,
            "distance_m": distance_m,
            "instruction": instruction,
        })

    async def set_page(self, page: str) -> None:
        await self.bus.publish_json(P.T_BRACELET_CMD, {
            "action": P.CMD_SET_PAGE,
            "page": page,
        })

    async def push_steps(self, steps: int) -> None:
        """Display the latest step count (sourced from the Locket's MPU)."""
        await self.bus.publish_json(P.T_BRACELET_CMD, {
            "action": "set_vitals",
            "steps": steps,
        })

    async def clear(self) -> None:
        await self.bus.publish_json(P.T_BRACELET_CMD, {"action": P.CMD_CLEAR})

    # ---- Higher-level helpers ---------------------------------------------

    async def fire_task(self, task: dict) -> None:
        """Bundle vibrate + task display in a single call when a scheduled
        task hits its fire-time. Priority drives the haptic pattern.

        Time-based reminders need noticeable feedback (the wearer might be
        focused elsewhere), so even priority 0/1 get >=2 distinct buzzes.
        Pattern escalation:
            0 (info)      -> double (2 short)
            1 (normal)    -> triple (3 short)   <- most common case
            2 (important) -> triple (3 longer)
            3 (urgent)    -> long (1 sustained ~800 ms)
        """
        priority = int(task.get("priority", 1))
        fire_at  = int(task.get("fire_at", time.time()))
        if priority >= 3:
            pattern, duration = "long",   800
        elif priority >= 2:
            pattern, duration = "triple", 400
        elif priority >= 1:
            pattern, duration = "triple", 300
        else:
            pattern, duration = "double", 250
        await self.vibrate(pattern=pattern, duration_ms=duration)
        await self.show_task(
            task["description"],
            priority=priority,
            expires_at=fire_at + 300,
            time_str=format_time_short(fire_at),
        )

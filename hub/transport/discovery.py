"""UDP broadcast beacon so ESP32 nodes can find the hub on a changing-IP LAN.

Phone hotspots (Android in particular) tend to pick a fresh /24 subnet for
each session. Hard-coding the laptop's IP in firmware would mean reflashing
every time. Instead, the hub sends a self-describing UDP broadcast on
DISCOVERY_UDP_PORT (default 5006). Each ESP32 listens, parses out the IP,
and re-aims its MQTT + audio TCP target on the fly.

Wire format (UTF-8, one packet per beacon):
    SYNAPSE_HUB:<ipv4>:<audio_tcp_port>

Use:
    asyncio.create_task(beacon_loop())
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket

from . import protocol as P

log = logging.getLogger(__name__)


def detect_lan_ip() -> str:
    """Best-guess of the laptop's outbound LAN IPv4.

    Opens a connect()-only UDP socket toward a public address; the OS picks
    the interface and we read back the source IP. Nothing is actually sent.
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def _subnet_broadcast(ip: str, prefix: int = 24) -> str:
    """Compute the directed broadcast for a /prefix subnet around `ip`.

    E.g. ip=10.29.177.197, prefix=24 -> 10.29.177.255. Many phone hotspots
    forward subnet-directed broadcasts even when they drop the limited
    broadcast (255.255.255.255), so we send to both.
    """
    try:
        net = ipaddress.IPv4Network(f"{ip}/{prefix}", strict=False)
        return str(net.broadcast_address)
    except ValueError:
        return "255.255.255.255"


async def beacon_loop(interval: float = 3.0,
                      audio_tcp_port: int = P.AUDIO_TCP_PORT,
                      udp_port: int = P.DISCOVERY_UDP_PORT,
                      subnet_prefix: int = 24) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    last_ip: str | None = None
    last_subnet_bcast: str | None = None
    try:
        while True:
            ip = detect_lan_ip()
            subnet_bcast = _subnet_broadcast(ip, subnet_prefix)
            if ip != last_ip or subnet_bcast != last_subnet_bcast:
                log.info("Beacon advertising hub at %s "
                         "(udp %d -> 255.255.255.255 + %s)",
                         ip, udp_port, subnet_bcast)
                last_ip = ip
                last_subnet_bcast = subnet_bcast
            payload = f"SYNAPSE_HUB:{ip}:{audio_tcp_port}".encode("utf-8")
            for target in ("255.255.255.255", subnet_bcast):
                try:
                    sock.sendto(payload, (target, udp_port))
                except OSError as e:
                    log.warning("Beacon send to %s failed: %s", target, e)
            await asyncio.sleep(interval)
    finally:
        sock.close()

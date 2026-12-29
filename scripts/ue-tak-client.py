#!/usr/bin/env python3
"""Zero-dependency TAK CoT 2.0 client for 5G UE containers (runs over oaitun_ue1 -> 10.53.25.10:8087)."""

from __future__ import annotations

import argparse
import socket
import ssl
import threading
import time
from datetime import datetime, timedelta, timezone


def build_sa_cot(uid: str, callsign: str, lat: float, lon: float, alt: float) -> bytes:
    now = datetime.now(timezone.utc)
    stale = now + timedelta(seconds=60)
    t_str = now.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    s_str = stale.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    xml = (
        f'<event version="2.0" uid="{uid}" type="a-f-G-U-U" how="m-g" '
        f'time="{t_str}" start="{t_str}" stale="{s_str}">'
        f'<point lat="{lat:.7f}" lon="{lon:.7f}" hae="{alt:.1f}" ce="5.0" le="5.0"/>'
        f'<detail><contact callsign="{callsign}"/>'
        f"<remarks>5G NR UE connected via oaitun_ue1</remarks></detail></event>\n"
    )
    return xml.encode("utf-8")


def main() -> None:
    p = argparse.ArgumentParser(description="5G UE TAK Server CoT 2.0 Client")
    p.add_argument("--server", default="10.53.25.10", help="TAK Server IP (default 10.53.25.10 over 5G N6)")
    p.add_argument("--port", type=int, default=8087, help="8087 (TCP) or 8089 (TLS)")
    p.add_argument("--tls", action="store_true", help="Use TLS (port 8089)")
    p.add_argument("--uid", default="UE-001010123456780")
    p.add_argument("--callsign", default="5G-UE-Alpha")
    p.add_argument("--lat", type=float, default=38.9022)
    p.add_argument("--lon", type=float, default=-77.0248)
    p.add_argument("--alt", type=float, default=16.0)
    p.add_argument("--count", type=int, default=0, help="Number of beacons (0 = continuous)")
    p.add_argument("--interval", type=float, default=5.0)
    args = p.parse_args()

    raw_sock = socket.create_connection((args.server, args.port), timeout=5.0)
    if args.tls:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        sock: socket.socket = ctx.wrap_socket(raw_sock, server_hostname="tak-server")
    else:
        sock = raw_sock

    print(f"[ue-tak-client] Connected to TAK Server {args.server}:{args.port} ({'TLS' if args.tls else 'TCP'})")

    stop = threading.Event()

    def _rx_loop() -> None:
        buf = b""
        while not stop.is_set():
            try:
                data = sock.recv(4096)
                if not data:
                    break
                buf += data
                while b"</event>" in buf:
                    idx = buf.index(b"</event>") + len(b"</event>")
                    ev = buf[:idx].decode("utf-8", errors="ignore").strip()
                    buf = buf[idx:]
                    print(f"[RX CoT] {ev[:150]}...")
            except OSError:
                break

    t = threading.Thread(target=_rx_loop, daemon=True)
    t.start()

    sent = 0
    try:
        while args.count == 0 or sent < args.count:
            msg = build_sa_cot(args.uid, args.callsign, args.lat, args.lon, args.alt)
            sock.sendall(msg)
            sent += 1
            print(f"[TX CoT #{sent}] {args.callsign} ({args.uid}) -> {args.server}:{args.port}")
            if args.count and sent >= args.count:
                time.sleep(1.0)
                break
            time.sleep(args.interval)
    finally:
        stop.set()
        sock.close()


if __name__ == "__main__":
    main()

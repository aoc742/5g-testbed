"""Companion NTPF -> TAK / TAKX Cursor-on-Target (CoT 2.0 XML) Gateway.

Subscribes to NTPF (WS /nntpf-events/v1/stream + GET /3gpp-topology-position/v1/{afId}/topology)
and broadcasts live 5G Core/CU/DU/RU/Cell/IAB/UE topology as standard CoT 2.0 XML over:
  - UDP Multicast (default 239.2.3.1:6969 — standard TAK SA multicast)
  - UDP Unicast (direct to TAKX / ATAK / WinTAK host:port)
  - TCP (direct to TAK Server / FreeTAKServer)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import os
import socket
import struct
from datetime import datetime, timedelta, timezone
from typing import Any
from xml.sax.saxutils import escape

import httpx
import websockets

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("ntpf-tak-bridge")

# MIL-STD-2525 / TAK CoT 2.0 Type Mapping for all 17 NTPF 5G node types
NODE_TYPE_TO_COT: dict[str, str] = {
    "CORE_NRF": "a-f-G-I-U-C",
    "CORE_AMF": "a-f-G-I-U-C",
    "CORE_SMF": "a-f-G-I-U-C",
    "CORE_UPF": "a-f-G-I-U-C",
    "CORE_LMF": "a-f-G-I-U-C",
    "CORE_NTPF": "a-f-G-I-U-C",
    "CORE_NF": "a-f-G-I-U-C",
    "CU_CP": "a-f-G-U-C-S",
    "CU_UP": "a-f-G-U-C-S",
    "DONOR_DU": "a-f-G-E-S-R",
    "DU": "a-f-G-E-S-R",
    "IAB_DU": "a-f-G-E-V",
    "MIAB_DU": "a-f-G-E-V",
    "RU": "a-f-G-E-S-E",
    "UE": "a-f-G-U-U",
    "IAB_MT": "a-f-G-E-V",
    "MIAB_MT": "a-f-G-E-V",
}

# Signed 32-bit ARGB integers used by TAK CoT <strokeColor> / <fillColor>
INTERFACE_ARGB: dict[str, int] = {
    "UU_BH_MCG": -14494738,   # 0xFF22D3EE Cyan
    "UU_BH_SCG": -1541639,    # 0xFFE879F9 Magenta
    "UU_ACCESS": -15681151,   # 0xFF10B981 Emerald
    "F1_C": -10443270,        # 0xFF60A5FA Light Blue
    "F1_U": -12877066,        # 0xFF3B82F6 Blue
    "E1": -5796870,           # 0xFFA78BFA Violet
    "XN_C": -4160260,         # 0xFFC084FC Purple
    "XN_U": -5745161,         # 0xFFA855F7 Deep Purple
    "N2": -278748,            # 0xFFFBBF24 Amber
    "N3": -680437,            # 0xFFF59E0B Orange-Amber
    "N4": -2524410,           # 0xFFD97706 Dark Amber
    "SBI": -4959479,          # 0xFFB45309 Ochre
    "O_FH": -13773633,        # 0xFF2DD4BF Teal
    "COLOCATED_IPC": -10193781,  # 0xFF64748B Slate
}
COLOR_DOWN_RED = -770210      # 0xFFF43F5E Rose/Red


def _iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def resolve_cot_type(node: dict[str, Any], platforms_by_id: dict[str, dict[str, Any]]) -> str:
    """Resolve MIL-STD-2525 CoT type, promoting airborne UAV relays to a-f-A-M-F-Q."""
    ntype = str(node.get("nodeType", "UE")).upper()
    plat_id = node.get("platformId")
    plat = platforms_by_id.get(plat_id, {}) if plat_id else {}
    plat_type = str(plat.get("platformType", "")).upper()
    loc = (node.get("locationData") or {}).get("locationEstimate") or {}
    alt = float((loc.get("point") or {}).get("altitude", 0.0))

    if ntype in ("IAB_DU", "MIAB_DU", "IAB_MT", "MIAB_MT", "UE"):
        if plat_type == "AIRBORNE_UAV" or alt >= 45.0:
            return "a-f-A-M-F-Q"
        if plat_type == "MARITIME_VESSEL":
            return "a-f-S-X-M"
    return NODE_TYPE_TO_COT.get(ntype, "a-f-G-U-U")


def build_node_cot_xml(
    node: dict[str, Any],
    platforms_by_id: dict[str, dict[str, Any]],
    stale_seconds: int = 30,
    now: datetime | None = None,
) -> str | None:
    """Build a TAK CoT 2.0 XML event for an NTPF NetworkNode."""
    loc_data = node.get("locationData") or {}
    loc_est = loc_data.get("locationEstimate") or {}
    pt = loc_est.get("point")
    if not pt or pt.get("lat") is None or pt.get("lon") is None:
        return None

    ts = now or datetime.now(timezone.utc)
    stale = ts + timedelta(seconds=stale_seconds)
    uid = f"ntpf-node-{node['nodeId']}"
    cot_type = resolve_cot_type(node, platforms_by_id)
    lat = float(pt["lat"])
    lon = float(pt["lon"])
    hae = float(pt.get("altitude", 0.0))
    ce = float(loc_est.get("uncertainty") or 10.0)
    le = float(loc_est.get("uncertaintyAltitude") or 15.0)

    vel = loc_data.get("velocityEstimate") or {}
    speed = float(vel.get("hSpeed", 0.0))
    course = float(vel.get("bearing", 0.0))

    callsign = escape(str(node.get("name") or node["nodeId"]))
    remarks_parts = [
        f"NTPF 5G {node.get('nodeType')} ({node.get('layer')})",
        f"State: {node.get('state', 'ONLINE')}",
        f"Fix: {loc_data.get('fixSource', 'UNKNOWN')}",
    ]
    if node.get("bapAddress"):
        remarks_parts.append(f"BAP: {node['bapAddress']}")
    if node.get("supi"):
        remarks_parts.append(f"SUPI: {node['supi']}")
    if node.get("servingCellId"):
        remarks_parts.append(f"ServingCell: {node['servingCellId']}")
    if node.get("ipAddresses"):
        remarks_parts.append(f"IPs: {','.join(node['ipAddresses'])}")
    remarks = escape(" | ".join(remarks_parts))

    return (
        f'<event version="2.0" uid="{escape(uid)}" type="{cot_type}" how="m-g" '
        f'time="{_iso_z(ts)}" start="{_iso_z(ts)}" stale="{_iso_z(stale)}">'
        f'<point lat="{lat:.7f}" lon="{lon:.7f}" hae="{hae:.2f}" ce="{ce:.1f}" le="{le:.1f}"/>'
        f"<detail>"
        f'<contact callsign="{callsign}"/>'
        f'<track speed="{speed:.2f}" course="{course:.1f}"/>'
        f"<remarks>{remarks}</remarks>"
        f'<__ntpf nodeId="{escape(str(node["nodeId"]))}" '
        f'nodeType="{escape(str(node.get("nodeType", "")))}" '
        f'layer="{escape(str(node.get("layer", "")))}" '
        f'state="{escape(str(node.get("state", "")))}" '
        f'fixSource="{escape(str(loc_data.get("fixSource", "")))}"/>'
        f"</detail>"
        f"</event>"
    )


def build_link_cot_xml(
    link: dict[str, Any],
    nodes_by_id: dict[str, dict[str, Any]],
    stale_seconds: int = 30,
    now: datetime | None = None,
) -> str | None:
    """Build a TAK CoT u-d-f drawing polyline event representing a 3GPP link."""
    src = nodes_by_id.get(link.get("sourceNodeId", ""))
    dst = nodes_by_id.get(link.get("targetNodeId", ""))
    if not src or not dst:
        return None
    p1 = ((src.get("locationData") or {}).get("locationEstimate") or {}).get("point")
    p2 = ((dst.get("locationData") or {}).get("locationEstimate") or {}).get("point")
    if not p1 or not p2:
        return None

    # Skip zero-length co-located internal links to keep TAK map clean
    if abs(float(p1["lat"]) - float(p2["lat"])) < 1e-7 and abs(float(p1["lon"]) - float(p2["lon"])) < 1e-7:
        return None

    ts = now or datetime.now(timezone.utc)
    stale = ts + timedelta(seconds=stale_seconds)
    uid = f"ntpf-link-{link['linkId']}"
    iface = str(link.get("interfaceType", "LINK"))
    state = str(link.get("state", "UP"))
    color = COLOR_DOWN_RED if state == "DOWN" else INTERFACE_ARGB.get(iface, -14494738)
    stroke_weight = 4.0 if iface in ("UU_BH_MCG", "UU_BH_SCG", "UU_ACCESS") else 2.5
    mid_lat = (float(p1["lat"]) + float(p2["lat"])) / 2.0
    mid_lon = (float(p1["lon"]) + float(p2["lon"])) / 2.0
    callsign = escape(f"{iface}: {src.get('name', src['nodeId'])} <-> {dst.get('name', dst['nodeId'])}")
    dist_str = f"{link['distanceM']}m" if link.get("distanceM") is not None else "--"
    rsrp_str = f" RSRP={link['rsrpDbm']}dBm" if link.get("rsrpDbm") is not None else ""
    remarks = escape(f"5G {iface} ({state}) dist={dist_str}{rsrp_str}")

    return (
        f'<event version="2.0" uid="{escape(uid)}" type="u-d-f" how="h-e" '
        f'time="{_iso_z(ts)}" start="{_iso_z(ts)}" stale="{_iso_z(stale)}">'
        f'<point lat="{mid_lat:.7f}" lon="{mid_lon:.7f}" hae="0.0" ce="9999999.0" le="9999999.0"/>'
        f"<detail>"
        f'<link point="{float(p1["lat"]):.7f},{float(p1["lon"]):.7f},{float(p1.get("altitude", 0.0)):.1f}"/>'
        f'<link point="{float(p2["lat"]):.7f},{float(p2["lon"]):.7f},{float(p2.get("altitude", 0.0)):.1f}"/>'
        f'<strokeColor value="{color}"/>'
        f'<strokeWeight value="{stroke_weight}"/>'
        f'<contact callsign="{callsign}"/>'
        f"<remarks>{remarks}</remarks>"
        f"</detail>"
        f"</event>"
    )


def build_geofence_cot_xml(
    zone: dict[str, Any],
    stale_seconds: int = 60,
    now: datetime | None = None,
) -> str | None:
    """Build a TAK CoT u-d-c-c circle event representing a 5G Geofence or Cell coverage ring."""
    center = zone.get("center") or {}
    if center.get("lat") is None or center.get("lon") is None:
        return None
    ts = now or datetime.now(timezone.utc)
    stale = ts + timedelta(seconds=stale_seconds)
    uid = f"ntpf-zone-{zone['zoneId']}"
    lat = float(center["lat"])
    lon = float(center["lon"])
    radius_m = float(zone.get("radiusM", 300.0))
    callsign = escape(str(zone.get("name") or zone["zoneId"]))
    ztype = escape(str(zone.get("zoneType", "COVERAGE_AOI")))
    return (
        f'<event version="2.0" uid="{escape(uid)}" type="u-d-c-c" how="h-e" '
        f'time="{_iso_z(ts)}" start="{_iso_z(ts)}" stale="{_iso_z(stale)}">'
        f'<point lat="{lat:.7f}" lon="{lon:.7f}" hae="0.0" ce="9999999.0" le="9999999.0"/>'
        f"<detail>"
        f'<shape><ellipse major="{radius_m:.1f}" minor="{radius_m:.1f}" angle="0.0"/>'
        f'<link relation="p-p" uid="{escape(uid)}.style" type="b-x-KmlStyle">'
        f"<Style><LineStyle><color>CCF59E0B</color><width>2.0</width></LineStyle>"
        f"<PolyStyle><color>22F59E0B</color></PolyStyle></Style></link></shape>"
        f'<contact callsign="{callsign}"/>'
        f"<remarks>NTPF Geofence ({ztype}) R={radius_m:.0f}m</remarks>"
        f"</detail>"
        f"</event>"
    )


def build_cell_sector_cot_xml(
    cell: dict[str, Any],
    nodes_by_id: dict[str, dict[str, Any]],
    stale_seconds: int = 45,
    now: datetime | None = None,
) -> str | None:
    """Build a TAK CoT u-d-f polygon sector wedge (or circle) for an NR Cell RF footprint."""
    host_id = cell.get("ruNodeId") or cell.get("duNodeId")
    host = nodes_by_id.get(host_id or "")
    if not host:
        return None
    pt = ((host.get("locationData") or {}).get("locationEstimate") or {}).get("point")
    if not pt:
        return None

    ts = now or datetime.now(timezone.utc)
    stale = ts + timedelta(seconds=stale_seconds)
    lat0 = float(pt["lat"])
    lon0 = float(pt["lon"])
    sec = cell.get("sectorGeometry") or {}
    range_m = float(sec.get("rangeM", 800.0))
    omni = bool(sec.get("omni", False))
    az = float(sec.get("azimuthDeg", 0.0))
    bw = float(sec.get("beamwidthDeg", 120.0))

    uid = f"ntpf-cell-{cell['cellId']}"
    callsign = escape(f"NR Cell PCI {cell.get('pci')} (n{cell.get('band', 78)})")

    # Generate polygon vertices (12-pt circle if omni, or origin + 8-pt arc if directional)
    m_per_deg_lat = 111132.92
    m_per_deg_lon = max(1000.0, 111412.84 * math.cos(math.radians(lat0)))
    verts: list[tuple[float, float]] = []
    if omni or bw >= 359.0:
        for i in range(16):
            ang = math.radians(i * (360.0 / 16.0))
            verts.append((lat0 + (range_m * math.cos(ang)) / m_per_deg_lat, lon0 + (range_m * math.sin(ang)) / m_per_deg_lon))
        verts.append(verts[0])
    else:
        verts.append((lat0, lon0))
        start_deg = az - bw / 2.0
        steps = 8
        for i in range(steps + 1):
            ang = math.radians(start_deg + (bw * i / steps))
            verts.append((lat0 + (range_m * math.cos(ang)) / m_per_deg_lat, lon0 + (range_m * math.sin(ang)) / m_per_deg_lon))
        verts.append((lat0, lon0))

    links_xml = "".join(f'<link point="{vlat:.7f},{vlon:.7f},0.0"/>' for vlat, vlon in verts)
    remarks = escape(
        f"NR-CGI={cell.get('nrCgi')} PCI={cell.get('pci')} Band=n{cell.get('band')} "
        f"ARFCN={cell.get('dlArfcn')} IAB={cell.get('iabSupport')} mIAB={cell.get('mobileIabCell')}"
    )
    return (
        f'<event version="2.0" uid="{escape(uid)}" type="u-d-f" how="h-e" '
        f'time="{_iso_z(ts)}" start="{_iso_z(ts)}" stale="{_iso_z(stale)}">'
        f'<point lat="{lat0:.7f}" lon="{lon0:.7f}" hae="0.0" ce="9999999.0" le="9999999.0"/>'
        f"<detail>"
        f"{links_xml}"
        f'<strokeColor value="-13773633"/>'
        f'<strokeWeight value="2.0"/>'
        f'<fillColor value="539784383"/>'
        f'<contact callsign="{callsign}"/>'
        f"<remarks>{remarks}</remarks>"
        f"</detail>"
        f"</event>"
    )


def translate_topology_to_cot_batch(
    topology: dict[str, Any],
    include_links: bool = True,
    include_cells: bool = True,
    include_geofences: bool = True,
    stale_seconds: int = 30,
) -> list[str]:
    """Convert an NTPF /3gpp-topology-position/v1/{afId}/topology payload to CoT XML messages."""
    now = datetime.now(timezone.utc)
    platforms = {p["platformId"]: p for p in topology.get("platforms", []) if "platformId" in p}
    nodes = topology.get("nodes", [])
    nodes_by_id = {n["nodeId"]: n for n in nodes if "nodeId" in n}

    events: list[str] = []
    for n in nodes:
        xml = build_node_cot_xml(n, platforms, stale_seconds=stale_seconds, now=now)
        if xml:
            events.append(xml)
    if include_links:
        for l in topology.get("links", []):
            xml = build_link_cot_xml(l, nodes_by_id, stale_seconds=stale_seconds, now=now)
            if xml:
                events.append(xml)
    if include_cells:
        for c in topology.get("cells", []):
            xml = build_cell_sector_cot_xml(c, nodes_by_id, stale_seconds=stale_seconds + 15, now=now)
            if xml:
                events.append(xml)
    if include_geofences:
        for g in topology.get("geofences", []):
            xml = build_geofence_cot_xml(g, stale_seconds=stale_seconds + 30, now=now)
            if xml:
                events.append(xml)
    return events


class CotTransport:
    """Sends CoT XML messages via UDP Multicast, UDP Unicast, or TCP."""

    def __init__(self, mode: str, host: str, port: int, ttl: int = 2) -> None:
        self.mode = mode.lower()
        self.host = host
        self.port = port
        self.ttl = ttl
        self._udp_sock: socket.socket | None = None
        self._tcp_writer: asyncio.StreamWriter | None = None

        if self.mode in ("udp-multicast", "udp-unicast"):
            self._udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            if self.mode == "udp-multicast":
                self._udp_sock.setsockopt(
                    socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, struct.pack("b", ttl)
                )

    async def send(self, xml_str: str) -> None:
        data = xml_str.encode("utf-8")
        if self._udp_sock is not None:
            self._udp_sock.sendto(data, (self.host, self.port))
            return
        if self.mode == "tcp":
            if self._tcp_writer is None or self._tcp_writer.is_closing():
                _, self._tcp_writer = await asyncio.open_connection(self.host, self.port)
            self._tcp_writer.write(data + b"\n")
            await self._tcp_writer.drain()

    def close(self) -> None:
        if self._udp_sock is not None:
            self._udp_sock.close()
            self._udp_sock = None
        if self._tcp_writer is not None:
            self._tcp_writer.close()
            self._tcp_writer = None


async def run_bridge(
    ntpf_url: str,
    af_id: str,
    transport: CotTransport,
    interval_s: float = 2.0,
    include_links: bool = True,
    include_cells: bool = True,
    include_geofences: bool = True,
) -> None:
    """Poll NTPF 3GPP External AF API & listen to WebSocket triggers to push CoT to TAK/TAKX."""
    base = ntpf_url.rstrip("/")
    topo_url = f"{base}/3gpp-topology-position/v1/{af_id}/topology"
    ws_url = base.replace("http://", "ws://").replace("https://", "wss://") + "/nntpf-events/v1/stream"

    trigger_push = asyncio.Event()
    trigger_push.set()

    async def _ws_listener() -> None:
        while True:
            try:
                async with websockets.connect(ws_url, ping_interval=20) as ws:
                    logger.info("Connected to NTPF WebSocket stream: %s", ws_url)
                    async for raw in ws:
                        ev = json.loads(raw)
                        if ev.get("event_type") in (
                            "SNAPSHOT",
                            "HANDOVER_EVENT",
                            "LINK_STATE_CHANGED",
                            "IAB_ROUTE_UPDATED",
                            "SCENARIO_LOADED",
                        ):
                            trigger_push.set()
            except Exception as exc:  # noqa: BLE001
                logger.warning("NTPF WS disconnected (%s); retrying in 3s...", exc)
                await asyncio.sleep(3.0)

    ws_task = asyncio.create_task(_ws_listener())
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            while True:
                try:
                    await asyncio.wait_for(trigger_push.wait(), timeout=interval_s)
                except asyncio.TimeoutError:
                    pass
                trigger_push.clear()
                try:
                    resp = await client.get(topo_url)
                    if resp.status_code == 200:
                        batch = translate_topology_to_cot_batch(
                            resp.json(),
                            include_links=include_links,
                            include_cells=include_cells,
                            include_geofences=include_geofences,
                        )
                        for msg in batch:
                            await transport.send(msg)
                        logger.info(
                            "Published %d CoT events to %s://%s:%d",
                            len(batch),
                            transport.mode,
                            transport.host,
                            transport.port,
                        )
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Bridge poll/send error: %s", exc)
    finally:
        ws_task.cancel()
        transport.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="NTPF -> TAK / TAKX CoT 2.0 XML Gateway")
    parser.add_argument("--ntpf-url", default=os.environ.get("NTPF_URL", "http://10.53.1.8:8085"))
    parser.add_argument("--af-id", default=os.environ.get("TAK_AF_ID", "takx-cot-bridge"))
    parser.add_argument(
        "--mode",
        choices=["udp-multicast", "udp-unicast", "tcp"],
        default=os.environ.get("TAK_TRANSPORT_MODE", "udp-multicast"),
    )
    parser.add_argument("--tak-host", default=os.environ.get("TAK_HOST", "239.2.3.1"))
    parser.add_argument("--tak-port", type=int, default=int(os.environ.get("TAK_PORT", "6969")))
    parser.add_argument("--interval", type=float, default=float(os.environ.get("TAK_POLL_INTERVAL_S", "2.0")))
    parser.add_argument("--no-links", action="store_true")
    parser.add_argument("--no-cells", action="store_true")
    parser.add_argument("--no-geofences", action="store_true")
    args = parser.parse_args()

    transport = CotTransport(args.mode, args.tak_host, args.tak_port)
    asyncio.run(
        run_bridge(
            ntpf_url=args.ntpf_url,
            af_id=args.af_id,
            transport=transport,
            interval_s=args.interval,
            include_links=not args.no_links,
            include_cells=not args.no_cells,
            include_geofences=not args.no_geofences,
        )
    )


if __name__ == "__main__":
    main()

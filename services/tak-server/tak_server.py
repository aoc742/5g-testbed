"""Containerized TAK Server for 5G UE + TAKX + NTPF Situational Awareness.

Implements core TAK Server protocols interoperable with TAKX, ATAK, WinTAK, iTAK:
  - TCP 8087: Plaintext CoT 2.0 XML streaming (dev/lab & UE quick connect)
  - TLS 8089: Encrypted mTLS/TLS CoT 2.0 streaming (stdssl)
  - UDP 8087: CoT 2.0 UDP datagram ingest & broadcast
  - HTTP 8080 / HTTPS 8443: Marti API (/Marti/api/version, /Marti/api/clientEndPoints,
    /Marti/sync/missionupload, /Marti/sync/content), Data Package (.zip) generator
    for 5G UEs (10.53.25.10) & Host TAKX (localhost), and status/health dashboard.
  - Optional UE CoT -> NTPF reverse position sync (POST /nntpf-position/v1/reports).
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
import re
import ssl
import subprocess
import uuid
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("tak-server")

_EVENT_END_RE = re.compile(rb"</event\s*>")
_EVENT_START_RE = re.compile(rb"<event\b")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_iso_dt(val: str | None) -> datetime | None:
    if not val:
        return None
    try:
        return datetime.fromisoformat(val.replace("Z", "+00:00"))
    except ValueError:
        return None


# ------------------------------------------------------------------
# Auto-PKI Certificate Generator (CA + Server + Client PKCS#12)
# ------------------------------------------------------------------
def ensure_pki(cert_dir: Path, server_cn: str, san_ips: list[str]) -> dict[str, Path]:
    """Generate self-signed TAK CA, server cert, and client PKCS#12 bundle if missing."""
    cert_dir.mkdir(parents=True, exist_ok=True)
    ca_key = cert_dir / "ca.key"
    ca_crt = cert_dir / "ca.crt"
    srv_key = cert_dir / "server.key"
    srv_crt = cert_dir / "server.crt"
    cli_key = cert_dir / "ue-client.key"
    cli_crt = cert_dir / "ue-client.crt"
    trust_p12 = cert_dir / "truststore-root.p12"
    client_p12 = cert_dir / "ue-client.p12"
    p12_pass = os.environ.get("TAK_CERT_PASSWORD", "atakatak")

    if srv_crt.is_file() and srv_key.is_file() and trust_p12.is_file() and client_p12.is_file():
        return {
            "ca_crt": ca_crt,
            "srv_key": srv_key,
            "srv_crt": srv_crt,
            "trust_p12": trust_p12,
            "client_p12": client_p12,
        }

    logger.info("Generating TAK Server PKI certificates in %s...", cert_dir)
    san_entries = [f"DNS:{server_cn}", "DNS:tak-server", "DNS:localhost"]
    for ip in san_ips:
        if ip:
            san_entries.append(f"IP:{ip}")
    ext_file = cert_dir / "server_ext.cnf"
    ext_file.write_text(
        f"subjectAltName={','.join(san_entries)}\n"
        "basicConstraints=CA:FALSE\n"
        "keyUsage=digitalSignature,keyEncipherment\n"
        "extendedKeyUsage=serverAuth,clientAuth\n",
        encoding="utf-8",
    )

    def _run(cmd: list[str]) -> None:
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    # 1. Root CA
    _run(["openssl", "genrsa", "-out", str(ca_key), "2048"])
    _run(
        [
            "openssl",
            "req",
            "-x509",
            "-new",
            "-nodes",
            "-key",
            str(ca_key),
            "-sha256",
            "-days",
            "3650",
            "-subj",
            "/CN=OCUDU-5G-TAK-CA/O=OCUDU-5G",
            "-out",
            str(ca_crt),
        ]
    )

    # 2. Server cert with SANs (10.53.25.10, 10.53.1.25, 127.0.0.1)
    srv_csr = cert_dir / "server.csr"
    _run(["openssl", "genrsa", "-out", str(srv_key), "2048"])
    _run(
        [
            "openssl",
            "req",
            "-new",
            "-key",
            str(srv_key),
            "-subj",
            f"/CN={server_cn}/O=OCUDU-5G",
            "-out",
            str(srv_csr),
        ]
    )
    _run(
        [
            "openssl",
            "x509",
            "-req",
            "-in",
            str(srv_csr),
            "-CA",
            str(ca_crt),
            "-CAkey",
            str(ca_key),
            "-CAcreateserial",
            "-out",
            str(srv_crt),
            "-days",
            "1825",
            "-sha256",
            "-extfile",
            str(ext_file),
        ]
    )

    # 3. Default UE/TAKX Client cert
    cli_csr = cert_dir / "ue-client.csr"
    _run(["openssl", "genrsa", "-out", str(cli_key), "2048"])
    _run(
        [
            "openssl",
            "req",
            "-new",
            "-key",
            str(cli_key),
            "-subj",
            "/CN=5g-ue-client/O=OCUDU-5G",
            "-out",
            str(cli_csr),
        ]
    )
    _run(
        [
            "openssl",
            "x509",
            "-req",
            "-in",
            str(cli_csr),
            "-CA",
            str(ca_crt),
            "-CAkey",
            str(ca_key),
            "-CAcreateserial",
            "-out",
            str(cli_crt),
            "-days",
            "1825",
            "-sha256",
        ]
    )

    # 4. PKCS#12 truststore & client cert (for ATAK / TAKX / iTAK Data Packages)
    _run(
        [
            "openssl",
            "pkcs12",
            "-export",
            "-nokeys",
            "-in",
            str(ca_crt),
            "-out",
            str(trust_p12),
            "-passout",
            f"pass:{p12_pass}",
        ]
    )
    _run(
        [
            "openssl",
            "pkcs12",
            "-export",
            "-inkey",
            str(cli_key),
            "-in",
            str(cli_crt),
            "-certfile",
            str(ca_crt),
            "-out",
            str(client_p12),
            "-passout",
            f"pass:{p12_pass}",
        ]
    )
    return {
        "ca_crt": ca_crt,
        "srv_key": srv_key,
        "srv_crt": srv_crt,
        "trust_p12": trust_p12,
        "client_p12": client_p12,
    }


def build_data_package_zip(
    connect_host: str,
    port: int,
    protocol: str,
    pki: dict[str, Path] | None,
    package_name: str = "5G-TAK-Server",
) -> bytes:
    """Build an ATAK/TAKX/WinTAK/iTAK-importable Mission Data Package (.zip)."""
    p12_pass = os.environ.get("TAK_CERT_PASSWORD", "atakatak")
    connect_str = f"{connect_host}:{port}:{protocol}"
    uid = f"dp-{uuid.uuid5(uuid.NAMESPACE_DNS, f'{package_name}-{connect_str}')}"

    entries = ['<Content ignore="false" zipEntry="config.pref"/>']
    extra_prefs = ""
    if protocol == "ssl" and pki is not None:
        entries.append('<Content ignore="false" zipEntry="truststore-root.p12"/>')
        entries.append('<Content ignore="false" zipEntry="ue-client.p12"/>')
        extra_prefs = (
            '    <entry key="caLocation" class="class java.lang.String">cert/truststore-root.p12</entry>\n'
            f'    <entry key="caPassword" class="class java.lang.String">{p12_pass}</entry>\n'
            '    <entry key="clientPassword" class="class java.lang.String">atakatak</entry>\n'
            '    <entry key="certificateLocation" class="class java.lang.String">cert/ue-client.p12</entry>\n'
        )

    config_pref = (
        '<?xml version="1.0" encoding="ASCII" standalone="yes"?>\n'
        "<preferences>\n"
        '  <preference version="1" name="cot_streams">\n'
        '    <entry key="count" class="class java.lang.Integer">1</entry>\n'
        f'    <entry key="description0" class="class java.lang.String">{package_name} ({protocol.upper()})</entry>\n'
        '    <entry key="enabled0" class="class java.lang.Boolean">true</entry>\n'
        f'    <entry key="connectString0" class="class java.lang.String">{connect_str}</entry>\n'
        "  </preference>\n"
        '  <preference version="1" name="com.atakmap.app_preferences">\n'
        '    <entry key="displayServerConnectionWidget" class="class java.lang.Boolean">true</entry>\n'
        f"{extra_prefs}"
        "  </preference>\n"
        "</preferences>\n"
    )

    manifest_xml = (
        '<MissionPackageManifest version="2">\n'
        "  <Configuration>\n"
        f'    <Parameter name="uid" value="{uid}"/>\n'
        f'    <Parameter name="name" value="{package_name}.zip"/>\n'
        '    <Parameter name="onReceiveDelete" value="true"/>\n'
        "  </Configuration>\n"
        "  <Contents>\n"
        + "\n".join(f"    {e}" for e in entries)
        + "\n  </Contents>\n"
        "</MissionPackageManifest>\n"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("MANIFEST/manifest.xml", manifest_xml)
        zf.writestr("config.pref", config_pref)
        if protocol == "ssl" and pki is not None:
            zf.write(pki["trust_p12"], "truststore-root.p12")
            zf.write(pki["client_p12"], "ue-client.p12")
    return buf.getvalue()


# ------------------------------------------------------------------
# Core CoT 2.0 Router & Client Session Registry
# ------------------------------------------------------------------
@dataclass
class ClientSession:
    session_id: str
    peer_ip: str
    peer_port: int
    transport: str  # "tcp" | "tls"
    writer: asyncio.StreamWriter
    uid: str | None = None
    callsign: str | None = None
    connected_at: datetime = field(default_factory=utc_now)
    last_seen: datetime = field(default_factory=utc_now)
    rx_events: int = 0
    tx_events: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "sessionId": self.session_id,
            "uid": self.uid or self.session_id,
            "callsign": self.callsign or f"{self.peer_ip}:{self.peer_port}",
            "peerIp": self.peer_ip,
            "peerPort": self.peer_port,
            "transport": self.transport,
            "connectedAt": iso_z(self.connected_at),
            "lastSeen": iso_z(self.last_seen),
            "rxEvents": self.rx_events,
            "txEvents": self.tx_events,
            "lastStatus": "Connected",
        }


@dataclass
class CachedCotEvent:
    uid: str
    cot_type: str
    callsign: str | None
    lat: float | None
    lon: float | None
    hae: float | None
    raw_xml: bytes
    stale: datetime | None
    updated_at: datetime = field(default_factory=utc_now)
    source_ip: str = ""


class TakCotRouter:
    """Async CoT 2.0 XML message router supporting TCP, TLS, UDP, SA cache & Marti dest routing."""

    def __init__(self, ntpf_sync_url: str | None = None) -> None:
        self.clients: dict[str, ClientSession] = {}
        self.sa_cache: dict[str, CachedCotEvent] = {}
        self.packages: dict[str, dict[str, Any]] = {}
        self.total_rx: int = 0
        self.total_tx: int = 0
        self.ntpf_sync_url = ntpf_sync_url
        self._bg_tasks: set[asyncio.Task[Any]] = set()

    def active_sa_events(self) -> list[CachedCotEvent]:
        now = utc_now()
        live: list[CachedCotEvent] = []
        expired: list[str] = []
        for uid, ev in self.sa_cache.items():
            if ev.stale is not None and ev.stale < now:
                expired.append(uid)
            else:
                live.append(ev)
        for uid in expired:
            self.sa_cache.pop(uid, None)
        return live

    async def register_client(self, session: ClientSession) -> None:
        self.clients[session.session_id] = session
        logger.info(
            "TAK client connected: %s (%s %s:%d)",
            session.session_id,
            session.transport.upper(),
            session.peer_ip,
            session.peer_port,
        )
        # Immediately hydrate new client with all live SA events
        for cached in self.active_sa_events():
            await self._send_to_client(session, cached.raw_xml)

    def unregister_client(self, session_id: str) -> None:
        sess = self.clients.pop(session_id, None)
        if sess is not None:
            logger.info(
                "TAK client disconnected: %s (%s)",
                sess.callsign or sess.session_id,
                sess.peer_ip,
            )

    async def _send_to_client(self, session: ClientSession, raw_xml: bytes) -> bool:
        try:
            if session.writer.is_closing():
                return False
            payload = raw_xml if raw_xml.endswith(b"\n") else raw_xml + b"\n"
            session.writer.write(payload)
            await session.writer.drain()
            session.tx_events += 1
            self.total_tx += 1
            return True
        except Exception:  # noqa: BLE001
            return False

    async def handle_cot_xml(
        self, raw_xml: bytes, sender: ClientSession | None = None, source_ip: str = ""
    ) -> None:
        self.total_rx += 1
        if sender is not None:
            sender.rx_events += 1
            sender.last_seen = utc_now()

        try:
            root = ET.fromstring(raw_xml.decode("utf-8", errors="ignore"))
        except ET.ParseError:
            return
        if root.tag != "event":
            return

        uid = root.attrib.get("uid", "")
        cot_type = root.attrib.get("type", "")
        stale_dt = parse_iso_dt(root.attrib.get("stale"))

        # Handle TAK keepalive ping (t-x-c-t -> t-x-c-t-r pong back to sender)
        if cot_type == "t-x-c-t":
            if sender is not None:
                now = utc_now()
                pong = (
                    f'<event version="2.0" uid="{uid}-pong" type="t-x-c-t-r" how="h-g-i-g-o" '
                    f'time="{iso_z(now)}" start="{iso_z(now)}" stale="{iso_z(now)}">'
                    f'<point lat="0.0" lon="0.0" hae="0.0" ce="9999999.0" le="9999999.0"/>'
                    f"<detail/></event>"
                ).encode("utf-8")
                await self._send_to_client(sender, pong)
            return

        # Extract point & callsign metadata
        pt = root.find("point")
        lat = float(pt.attrib["lat"]) if pt is not None and "lat" in pt.attrib else None
        lon = float(pt.attrib["lon"]) if pt is not None and "lon" in pt.attrib else None
        hae = float(pt.attrib.get("hae", "0.0")) if pt is not None else None
        detail = root.find("detail")
        contact = detail.find("contact") if detail is not None else None
        callsign = contact.attrib.get("callsign") if contact is not None else None

        # Bind sender identity on first SA beacon (non-bridge, non-shape)
        if sender is not None and uid and not uid.startswith("ntpf-") and cot_type.startswith("a-"):
            if sender.uid is None:
                sender.uid = uid
            if callsign:
                sender.callsign = callsign

        # Cache non-chat SA & drawing events for late-joining clients
        if uid and not cot_type.startswith("b-t-f"):
            self.sa_cache[uid] = CachedCotEvent(
                uid=uid,
                cot_type=cot_type,
                callsign=callsign,
                lat=lat,
                lon=lon,
                hae=hae,
                raw_xml=raw_xml.strip(),
                stale=stale_dt,
                updated_at=utc_now(),
                source_ip=sender.peer_ip if sender else source_ip,
            )

        # Optional reverse sync: UE CoT SA beacon -> NTPF PositionIngestion
        if (
            self.ntpf_sync_url
            and uid
            and not uid.startswith("ntpf-")
            and cot_type.startswith("a-")
            and lat is not None
            and lon is not None
        ):
            task = asyncio.create_task(self._forward_ue_to_ntpf(uid, callsign, lat, lon, hae or 0.0))
            self._bg_tasks.add(task)
            task.add_done_callback(self._bg_tasks.discard)

        # Check for <marti><dest callsign="..."/> directed routing
        dest_callsigns: set[str] = set()
        if detail is not None:
            marti = detail.find("marti")
            if marti is not None:
                for dest in marti.findall("dest"):
                    cs = dest.attrib.get("callsign")
                    if cs:
                        dest_callsigns.add(cs)

        # Route to matching clients (or broadcast to all other connected clients)
        for sess in list(self.clients.values()):
            if sender is not None and sess.session_id == sender.session_id:
                continue
            if dest_callsigns:
                if sess.callsign not in dest_callsigns and sess.uid not in dest_callsigns:
                    continue
            await self._send_to_client(sess, raw_xml.strip())

    async def _forward_ue_to_ntpf(
        self, uid: str, callsign: str | None, lat: float, lon: float, alt_m: float
    ) -> None:
        if not self.ntpf_sync_url:
            return
        base = self.ntpf_sync_url.rstrip("/")
        node_id = uid if uid.startswith("ue-") else f"ue-tak-{re.sub(r'[^a-zA-Z0-9_-]', '-', uid)}"
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                rep = await client.post(
                    f"{base}/nntpf-position/v1/reports",
                    json={
                        "entity_type": "node",
                        "entity_id": node_id,
                        "position": {"lat": lat, "lon": lon, "alt_m": alt_m},
                        "fix_source": "GNSS",
                    },
                )
                if rep.status_code == 404:
                    await client.put(
                        f"{base}/nntpf-registry/v1/nodes/{node_id}",
                        json={
                            "node_id": node_id,
                            "name": callsign or uid,
                            "node_type": "UE",
                            "position": {"lat": lat, "lon": lon, "alt_m": alt_m},
                            "fix_source": "GNSS",
                            "metadata": {"tak_uid": uid, "source": "tak-server"},
                        },
                    )
        except Exception:  # noqa: BLE001
            pass

    async def handle_stream(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        transport: str,
    ) -> None:
        peer = writer.get_extra_info("peername") or ("unknown", 0)
        session = ClientSession(
            session_id=f"tak-{uuid.uuid4().hex[:8]}",
            peer_ip=str(peer[0]),
            peer_port=int(peer[1]) if len(peer) > 1 else 0,
            transport=transport,
            writer=writer,
        )
        await self.register_client(session)
        buf = bytearray()
        try:
            while True:
                chunk = await reader.read(8192)
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > 512 * 1024:
                    buf.clear()
                    continue
                while True:
                    m_end = _EVENT_END_RE.search(buf)
                    if not m_end:
                        break
                    end_idx = m_end.end()
                    m_start = _EVENT_START_RE.search(buf, 0, end_idx)
                    if m_start:
                        event_bytes = bytes(buf[m_start.start() : end_idx])
                        await self.handle_cot_xml(event_bytes, sender=session)
                    del buf[:end_idx]
        except (asyncio.CancelledError, ConnectionResetError, BrokenPipeError):
            pass
        finally:
            self.unregister_client(session.session_id)
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass


class UdpCotProtocol(asyncio.DatagramProtocol):
    def __init__(self, router: TakCotRouter) -> None:
        self.router = router

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        asyncio.create_task(self.router.handle_cot_xml(data, sender=None, source_ip=addr[0]))


# ------------------------------------------------------------------
# FastAPI Marti API + Data Package Download + Status UI
# ------------------------------------------------------------------
def create_marti_app(
    router: TakCotRouter,
    pki: dict[str, Path] | None,
    ue_tak_ip: str = "10.53.25.10",
    host_tak_ip: str = "127.0.0.1",
) -> FastAPI:
    app = FastAPI(title="OCUDU 5G TAK Server (Marti + CoT 2.0)", version="1.0.0")
    app.state.router = router
    app.state.pki = pki

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        return {
            "status": "ok",
            "connected_clients": len(router.clients),
            "cached_sa_events": len(router.active_sa_events()),
            "total_rx": router.total_rx,
            "total_tx": router.total_tx,
        }

    @app.get("/Marti/api/version", response_class=PlainTextResponse)
    def marti_version() -> str:
        return "OCUDU-5G-TAK-SERVER-1.0.0-RELEASE"

    @app.get("/Marti/api/version/config")
    def marti_version_config() -> dict[str, Any]:
        return {
            "version": "3",
            "type": "ServerConfig",
            "data": {
                "version": "1.0.0-OCUDU-5G",
                "api": "3",
                "hostname": "tak-server",
            },
        }

    @app.get("/Marti/api/clientEndPoints")
    def marti_client_endpoints() -> dict[str, Any]:
        return {
            "version": "3",
            "type": "com.bbn.marti.remote.ClientEndpoint",
            "data": [c.to_dict() for c in router.clients.values()],
        }

    @app.get("/Marti/api/cot/active")
    def list_active_cot() -> dict[str, Any]:
        events = router.active_sa_events()
        return {
            "count": len(events),
            "events": [
                {
                    "uid": e.uid,
                    "type": e.cot_type,
                    "callsign": e.callsign,
                    "lat": e.lat,
                    "lon": e.lon,
                    "hae": e.hae,
                    "sourceIp": e.source_ip,
                    "updatedAt": iso_z(e.updated_at),
                }
                for e in events
            ],
        }

    @app.get("/Marti/api/cot/xml/{uid}", response_class=PlainTextResponse)
    def get_cot_xml(uid: str) -> str:
        ev = router.sa_cache.get(uid)
        if ev is None:
            raise HTTPException(status_code=404, detail=f"CoT UID '{uid}' not found")
        return ev.raw_xml.decode("utf-8", errors="ignore")

    @app.post("/Marti/sync/missionupload")
    async def upload_data_package(
        assetfile: UploadFile = File(...),
        filename: str = Query(default="package.zip"),
    ) -> JSONResponse:
        content = await assetfile.read()
        sha = hashlib.sha256(content).hexdigest()
        router.packages[sha] = {"filename": filename or assetfile.filename, "data": content}
        return JSONResponse({"Hash": sha, "Name": filename, "Size": len(content)})

    @app.get("/Marti/sync/content")
    def download_data_package(hash: str = Query(...)) -> Response:
        pkg = router.packages.get(hash)
        if pkg is None:
            raise HTTPException(status_code=404, detail="Package hash not found")
        return Response(
            content=pkg["data"],
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{pkg["filename"]}"'},
        )

    @app.get("/datapackage/ue-tcp.zip")
    def dp_ue_tcp() -> Response:
        data = build_data_package_zip(ue_tak_ip, 8087, "tcp", pki, "5G-UE-TAK-TCP")
        return Response(
            content=data,
            media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="5g-ue-tak-tcp.zip"'},
        )

    @app.get("/datapackage/ue-tls.zip")
    def dp_ue_tls() -> Response:
        data = build_data_package_zip(ue_tak_ip, 8089, "ssl", pki, "5G-UE-TAK-TLS")
        return Response(
            content=data,
            media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="5g-ue-tak-tls.zip"'},
        )

    @app.get("/datapackage/host-takx-tls.zip")
    def dp_host_tls() -> Response:
        data = build_data_package_zip(host_tak_ip, 8089, "ssl", pki, "Host-TAKX-TLS")
        return Response(
            content=data,
            media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="host-takx-tls.zip"'},
        )

    @app.get("/", response_class=HTMLResponse)
    def status_portal() -> str:
        clients_rows = "".join(
            f"<tr><td>{c.callsign or c.session_id}</td><td>{c.peer_ip}:{c.peer_port}</td>"
            f"<td>{c.transport.upper()}</td><td>{c.rx_events} / {c.tx_events}</td></tr>"
            for c in router.clients.values()
        ) or '<tr><td colspan="4" style="color:#64748b">No TCP/TLS clients connected yet</td></tr>'

        sa_events = router.active_sa_events()
        return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>OCUDU 5G TAK Server</title>
<style>
body{{background:#070b14;color:#e2e8f0;font-family:Segoe UI,sans-serif;margin:28px;}}
h1{{color:#22d3ee;margin-bottom:4px;}} .sub{{color:#94a3b8;margin-bottom:20px;}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:14px;margin-bottom:22px;}}
.card{{background:#0f172a;border:1px solid #1e293b;border-radius:8px;padding:16px;}}
.k{{font-size:12px;color:#94a3b8;text-transform:uppercase;}} .v{{font-size:24px;font-weight:700;color:#10b981;margin-top:4px;}}
a.btn{{display:inline-block;margin:6px 8px 0 0;padding:8px 12px;background:#13243e;color:#38bdf8;border:1px solid #22d3ee;border-radius:5px;text-decoration:none;font-size:13px;}}
table{{width:100%;border-collapse:collapse;background:#0f172a;border:1px solid #1e293b;}}
th,td{{padding:9px 12px;border-bottom:1px solid #1e293b;text-align:left;font-size:13px;}}
th{{color:#22d3ee;}} code{{color:#fbbf24;}}
</style></head><body>
<h1>OCUDU 5G TAK Server</h1>
<div class="sub">5G N6 UE Endpoint: <code>{ue_tak_ip}:8087 (TCP) / :8089 (TLS)</code> &nbsp;|&nbsp; Host TAKX: <code>localhost:8087 / :8089</code> &nbsp;|&nbsp; RAN Bridge: <code>10.53.1.25:8087</code></div>
<div class="grid">
  <div class="card"><div class="k">Connected Clients</div><div class="v">{len(router.clients)}</div></div>
  <div class="card"><div class="k">Active CoT SA Objects</div><div class="v">{len(sa_events)}</div></div>
  <div class="card"><div class="k">CoT Events RX / TX</div><div class="v">{router.total_rx} / {router.total_tx}</div></div>
</div>
<div class="card" style="margin-bottom:20px;">
  <div class="k">Ready-to-Import ATAK / TAKX / iTAK Data Packages</div>
  <a class="btn" href="/datapackage/ue-tcp.zip">Download 5G UE Package (10.53.25.10:8087 TCP)</a>
  <a class="btn" href="/datapackage/ue-tls.zip">Download 5G UE Package (10.53.25.10:8089 TLS + Certs)</a>
  <a class="btn" href="/datapackage/host-takx-tls.zip">Download Host TAKX Package (localhost:8089 TLS)</a>
  <a class="btn" href="/Marti/api/cot/active">View Active CoT JSON</a>
</div>
<h3>Connected TAK Clients</h3>
<table><thead><tr><th>Callsign / UID</th><th>Endpoint</th><th>Transport</th><th>RX / TX</th></tr></thead><tbody>{clients_rows}</tbody></table>
</body></html>"""

    return app


async def serve_all() -> None:
    bind_host = os.environ.get("TAK_BIND_HOST", "0.0.0.0")
    tcp_port = int(os.environ.get("TAK_TCP_PORT", "8087"))
    tls_port = int(os.environ.get("TAK_TLS_PORT", "8089"))
    udp_port = int(os.environ.get("TAK_UDP_PORT", "8087"))
    http_port = int(os.environ.get("TAK_HTTP_PORT", "8080"))
    https_port = int(os.environ.get("TAK_HTTPS_PORT", "8443"))
    ue_tak_ip = os.environ.get("TAK_UE_IP", "10.53.25.10")
    ran_tak_ip = os.environ.get("TAK_RAN_IP", "10.53.1.25")
    cert_dir = Path(os.environ.get("TAK_CERT_DIR", "/data/certs"))
    ntpf_sync_url = os.environ.get("TAK_NTPF_SYNC_URL", "http://10.53.1.8:8085")

    pki = ensure_pki(cert_dir, "tak-server", [ue_tak_ip, ran_tak_ip, "127.0.0.1"])
    router = TakCotRouter(ntpf_sync_url=ntpf_sync_url or None)

    # 1. Plaintext CoT TCP 8087
    tcp_srv = await asyncio.start_server(
        lambda r, w: router.handle_stream(r, w, "tcp"), bind_host, tcp_port
    )
    logger.info("TAK Server CoT TCP listening on %s:%d", bind_host, tcp_port)

    # 2. Encrypted CoT TLS 8089
    ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ssl_ctx.load_cert_chain(certfile=str(pki["srv_crt"]), keyfile=str(pki["srv_key"]))
    ssl_ctx.load_verify_locations(cafile=str(pki["ca_crt"]))
    ssl_ctx.verify_mode = ssl.CERT_OPTIONAL
    tls_srv = await asyncio.start_server(
        lambda r, w: router.handle_stream(r, w, "tls"), bind_host, tls_port, ssl=ssl_ctx
    )
    logger.info("TAK Server CoT TLS (stdssl) listening on %s:%d", bind_host, tls_port)

    # 3. UDP 8087 CoT ingest
    loop = asyncio.get_running_loop()
    udp_transport, _ = await loop.create_datagram_endpoint(
        lambda: UdpCotProtocol(router), local_addr=(bind_host, udp_port)
    )
    logger.info("TAK Server CoT UDP listening on %s:%d", bind_host, udp_port)

    # 4. Marti HTTP 8080 & HTTPS 8443
    app = create_marti_app(router, pki, ue_tak_ip=ue_tak_ip)
    http_cfg = uvicorn.Config(app, host=bind_host, port=http_port, log_level="warning")
    https_cfg = uvicorn.Config(
        app,
        host=bind_host,
        port=https_port,
        ssl_keyfile=str(pki["srv_key"]),
        ssl_certfile=str(pki["srv_crt"]),
        log_level="warning",
    )
    http_srv = uvicorn.Server(http_cfg)
    https_srv = uvicorn.Server(https_cfg)
    logger.info("TAK Server Marti Portal listening on HTTP :%d and HTTPS :%d", http_port, https_port)

    try:
        async with tcp_srv, tls_srv:
            await asyncio.gather(http_srv.serve(), https_srv.serve())
    finally:
        udp_transport.close()


if __name__ == "__main__":
    asyncio.run(serve_all())

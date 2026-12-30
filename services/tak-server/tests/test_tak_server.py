"""Unit & integration tests for the containerized 5G TAK Server (TCP/TLS/Marti/DataPackages)."""

from __future__ import annotations

import asyncio
import io
import ssl
import sys
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tak_server import (  # noqa: E402
    TakCotRouter,
    build_data_package_zip,
    create_marti_app,
    ensure_pki,
)

SAMPLE_UE1_COT = (
    b'<event version="2.0" uid="UE-001010123456780" type="a-f-G-U-U" how="m-g" '
    b'time="2026-12-29T15:00:00Z" start="2026-12-29T15:00:00Z" stale="2027-12-29T15:00:00Z">'
    b'<point lat="38.9010" lon="-77.0250" hae="15.0" ce="5.0" le="5.0"/>'
    b'<detail><contact callsign="UE-Alpha-1"/></detail></event>\n'
)

SAMPLE_PING_COT = (
    b'<event version="2.0" uid="ping-1" type="t-x-c-t" how="m-g" '
    b'time="2026-12-29T15:00:00Z" start="2026-12-29T15:00:00Z" stale="2027-12-29T15:00:00Z">'
    b'<point lat="0" lon="0" hae="0" ce="9999999" le="9999999"/><detail/></event>\n'
)


def test_multi_ue_tcp_broadcast_late_joiner_and_ping_pong() -> None:
    async def _run() -> None:
        router = TakCotRouter(ntpf_sync_url=None)
        srv = await asyncio.start_server(
            lambda r, w: router.handle_stream(r, w, "tcp"), "127.0.0.1", 0
        )
        port = srv.sockets[0].getsockname()[1]

        async with srv:
            # UE 1 connects and sends its SA CoT beacon + keepalive ping
            r1, w1 = await asyncio.open_connection("127.0.0.1", port)
            w1.write(SAMPLE_UE1_COT)
            w1.write(SAMPLE_PING_COT)
            await w1.drain()

            pong = await asyncio.wait_for(r1.readline(), timeout=2.0)
            assert b'type="t-x-c-t-r"' in pong

            # UE 2 joins late -> immediately receives UE 1's cached SA event!
            r2, w2 = await asyncio.open_connection("127.0.0.1", port)
            replayed = await asyncio.wait_for(r2.readline(), timeout=2.0)
            assert b'uid="UE-001010123456780"' in replayed
            assert b'callsign="UE-Alpha-1"' in replayed

            # UE 2 sends direct GeoChat targeted to UE-Alpha-1 via <marti><dest>
            chat = (
                b'<event version="2.0" uid="chat-1" type="b-t-f" how="h-g-i-g-o" '
                b'time="2026-12-29T15:00:01Z" start="2026-12-29T15:00:01Z" stale="2027-12-29T15:00:01Z">'
                b'<point lat="38.9" lon="-77.0" hae="0" ce="10" le="10"/>'
                b'<detail><marti><dest callsign="UE-Alpha-1"/></marti><remarks>Hello 5G UE</remarks></detail></event>\n'
            )
            w2.write(chat)
            await w2.drain()
            rx_chat = await asyncio.wait_for(r1.readline(), timeout=2.0)
            assert b"Hello 5G UE" in rx_chat

            w1.close()
            w2.close()
            await w1.wait_closed()
            await w2.wait_closed()

    asyncio.run(_run())


def test_tls_8089_and_marti_data_packages(tmp_path: Path) -> None:
    pki = ensure_pki(tmp_path / "certs", "tak-server", ["10.53.25.10", "127.0.0.1"])
    assert pki["srv_crt"].is_file()
    assert pki["trust_p12"].is_file()
    assert pki["client_p12"].is_file()

    # Verify TLS CoT streaming handshake & event delivery
    async def _run_tls() -> None:
        router = TakCotRouter(ntpf_sync_url=None)
        s_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        s_ctx.load_cert_chain(str(pki["srv_crt"]), str(pki["srv_key"]))
        srv = await asyncio.start_server(
            lambda r, w: router.handle_stream(r, w, "tls"), "127.0.0.1", 0, ssl=s_ctx
        )
        port = srv.sockets[0].getsockname()[1]

        c_ctx = ssl.create_default_context(cafile=str(pki["ca_crt"]))
        async with srv:
            r, w = await asyncio.open_connection("127.0.0.1", port, ssl=c_ctx, server_hostname="tak-server")
            w.write(SAMPLE_UE1_COT)
            await w.drain()
            await asyncio.sleep(0.1)
            assert "UE-001010123456780" in router.sa_cache
            w.close()
            await w.wait_closed()

    asyncio.run(_run_tls())

    # Verify Marti API & generated UE TLS Data Package zip
    router = TakCotRouter(ntpf_sync_url=None)
    app = create_marti_app(router, pki, ue_tak_ip="10.53.25.10")
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
        assert "OCUDU-5G-TAK-SERVER" in client.get("/Marti/api/version").text
        dp_resp = client.get("/datapackage/ue-tls.zip")
        assert dp_resp.status_code == 200
        with zipfile.ZipFile(io.BytesIO(dp_resp.content)) as zf:
            names = set(zf.namelist())
            assert {"MANIFEST/manifest.xml", "config.pref", "truststore-root.p12", "ue-client.p12"} <= names
            pref = zf.read("config.pref").decode("utf-8")
            assert "10.53.25.10:8089:ssl" in pref

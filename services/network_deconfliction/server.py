"""Stdlib ThreadingHTTPServer REST & HMAC-authenticated peer negotiation API for CND-ICI."""

from __future__ import annotations

import json
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional
from urllib.parse import urlparse

from .models import (
    DeconflictionTier,
    ForeignNeighborObservation,
    PeerState,
    RanTelemetrySample,
    get_json_logger,
)
from .orchestrator import DeconflictionOrchestrator
from .peer_protocol import PeerMessageSigner

logger = get_json_logger("cnd_ici.server")

_MAX_BODY_BYTES = 131_072


class _DeconflictionThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        orchestrator: DeconflictionOrchestrator,
        peer_signer: PeerMessageSigner,
    ) -> None:
        self.orchestrator = orchestrator
        self.peer_signer = peer_signer
        super().__init__(server_address, _DeconflictionRequestHandler)


class _DeconflictionRequestHandler(BaseHTTPRequestHandler):
    server: _DeconflictionThreadingHTTPServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        logger.info(
            "HTTP request",
            extra={
                "extra_fields": {
                    "client": self.client_address[0],
                    "method": self.command,
                    "path": self.path,
                    "detail": format % args,
                }
            },
        )

    def _send_json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(int(status))
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> tuple[Optional[dict[str, Any]], Optional[tuple[HTTPStatus, str]]]:
        raw_len = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_len)
        except ValueError:
            return None, (HTTPStatus.BAD_REQUEST, "Invalid Content-Length header")
        if length < 0 or length > _MAX_BODY_BYTES:
            return None, (HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Request body exceeds limit")
        if length == 0:
            return {}, None
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return None, (HTTPStatus.BAD_REQUEST, f"Malformed JSON payload: {exc}")
        if not isinstance(data, dict):
            return None, (HTTPStatus.BAD_REQUEST, "JSON body must be an object")
        return data, None

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path.rstrip("/") or "/"
        orch = self.server.orchestrator

        if path == "/healthz":
            st = orch.get_status()
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "network_id": st.network_id,
                    "enabled": st.enabled,
                    "active_tier": st.active_tier.value,
                    "severity": st.severity.value,
                    "role": st.role.value,
                },
            )
            return

        if path == "/api/v1/status":
            self._send_json(HTTPStatus.OK, orch.get_status().to_dict())
            return

        if path == "/api/v1/telemetry":
            self._send_json(HTTPStatus.OK, orch.get_telemetry_snapshot())
            return

        if path == "/api/v1/audit":
            records = orch.audit_history
            self._send_json(
                HTTPStatus.OK,
                {
                    "network_id": orch.config.network_id,
                    "count": len(records),
                    "events": [r.to_dict() for r in records],
                },
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path.rstrip("/") or "/"
        orch = self.server.orchestrator

        body, err = self._read_json_body()
        if err is not None:
            status, msg = err
            self._send_json(status, {"error": msg})
            return
        assert body is not None

        if path == "/api/v1/peer/negotiate":
            if not orch.config.peer_coordination.enabled:
                self._send_json(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    {"error": "Peer coordination disabled in configuration"},
                )
                return

            ok, reason = self.server.peer_signer.verify(body)
            if not ok:
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {"error": f"Peer authentication failed: {reason}", "reason": reason},
                )
                return

            try:
                remote_peer = PeerState.from_dict(body["payload"])
            except (KeyError, ValueError, TypeError) as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": f"Invalid PeerState payload: {exc}"},
                )
                return

            local_peer = orch.handle_peer_negotiation(remote_peer)
            signed_resp = self.server.peer_signer.sign(local_peer.to_dict())
            self._send_json(HTTPStatus.OK, signed_resp)
            return

        if path == "/api/v1/override":
            operator = str(body.get("operator", "api-operator")).strip() or "api-operator"
            if body.get("clear") is True:
                was_active = orch.clear_override(operator=operator)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "cleared": True,
                        "was_override_active": was_active,
                        "status": orch.get_status().to_dict(),
                    },
                )
                return

            raw_tier = body.get("tier")
            if raw_tier is None:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "Missing required field 'tier' or 'clear': true"},
                )
                return

            try:
                target = DeconflictionTier.parse(raw_tier)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            reason = str(body.get("reason", "api_manual_override")).strip() or "api_manual_override"
            rec = orch.force_tier(target, reason=reason, operator=operator)
            self._send_json(
                HTTPStatus.OK,
                {
                    "override_active": True,
                    "record": rec.to_dict(),
                    "status": orch.get_status().to_dict(),
                },
            )
            return

        if path == "/api/v1/telemetry":
            try:
                tel = (
                    RanTelemetrySample.from_dict(body["telemetry"])
                    if isinstance(body.get("telemetry"), dict)
                    else None
                )
                raw_nbs = body.get("neighbors")
                nbs = (
                    [ForeignNeighborObservation.from_dict(n) for n in raw_nbs]
                    if isinstance(raw_nbs, list)
                    else None
                )
            except (KeyError, ValueError, TypeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Invalid telemetry payload: {exc}"})
                return

            st = orch.step(telemetry=tel, neighbors=nbs)
            self._send_json(HTTPStatus.OK, st.to_dict())
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})

    def do_DELETE(self) -> None:  # noqa: N802
        path = urlparse(self.path).path.rstrip("/") or "/"
        if path != "/api/v1/override":
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})
            return
        was_active = self.server.orchestrator.clear_override(operator="api-delete")
        self._send_json(
            HTTPStatus.OK,
            {
                "cleared": True,
                "was_override_active": was_active,
                "status": self.server.orchestrator.get_status().to_dict(),
            },
        )


class DeconflictionHttpServer:
    """Lifecycle wrapper around the threaded CND-ICI HTTP server."""

    def __init__(
        self,
        orchestrator: DeconflictionOrchestrator,
        *,
        host: Optional[str] = None,
        port: Optional[int] = None,
        peer_signer: Optional[PeerMessageSigner] = None,
    ) -> None:
        self._orchestrator = orchestrator
        bind_host = host if host is not None else orchestrator.config.server.host
        bind_port = port if port is not None else orchestrator.config.server.port
        signer = peer_signer or PeerMessageSigner(
            shared_secret=orchestrator.config.peer_coordination.shared_secret,
            max_skew_ms=orchestrator.config.peer_coordination.max_skew_ms,
        )
        self._peer_signer = signer
        self._httpd = _DeconflictionThreadingHTTPServer(
            (bind_host, bind_port),
            orchestrator=orchestrator,
            peer_signer=signer,
        )
        self._thread: Optional[threading.Thread] = None

    @property
    def host(self) -> str:
        return str(self._httpd.server_address[0])

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.1},
            name=f"cnd-ici-http-{self.port}",
            daemon=True,
        )
        self._thread.start()
        logger.info(
            "CND-ICI HTTP server started",
            extra={
                "extra_fields": {
                    "network_id": self._orchestrator.config.network_id,
                    "url": self.base_url,
                }
            },
        )

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread:
            self._thread.join(timeout=2.0)

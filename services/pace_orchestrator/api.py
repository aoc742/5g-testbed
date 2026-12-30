"""Stdlib HTTP JSON API server for the Multi-Transport PACE Orchestrator (MOB-PACE-001)."""

from __future__ import annotations

import json
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional
from urllib.parse import urlparse

from .models import PaceTier, get_json_logger
from .pace_engine import PaceEngine

logger = get_json_logger("pace.api")

_MAX_BODY_BYTES = 65536


class _PaceThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], engine: PaceEngine) -> None:
        self.engine = engine
        super().__init__(server_address, _PaceRequestHandler)


class _PaceRequestHandler(BaseHTTPRequestHandler):
    server: _PaceThreadingHTTPServer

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

    def _send_text(self, status: HTTPStatus, text: str, content_type: str) -> None:
        body = text.encode("utf-8")
        self.send_response(int(status))
        self.send_header("Content-Type", content_type)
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
        engine = self.server.engine

        if path == "/health":
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "node_id": engine.config.node_id,
                    "active_tier": engine.active_tier.value,
                    "ddil_profile": engine.effective_ddil_action.profile.value,
                },
            )
            return

        if path == "/status":
            self._send_json(HTTPStatus.OK, engine.get_status())
            return

        if path == "/metrics":
            self._send_text(
                HTTPStatus.OK,
                engine.render_prometheus_metrics(),
                "text/plain; version=0.0.4; charset=utf-8",
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path.rstrip("/") or "/"
        engine = self.server.engine

        if path != "/override":
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})
            return

        body, err = self._read_json_body()
        if err is not None:
            status, msg = err
            self._send_json(status, {"error": msg})
            return
        assert body is not None

        operator = str(body.get("operator", "api-operator")).strip() or "api-operator"
        if body.get("clear") is True:
            was_active = engine.clear_override(operator=operator)
            self._send_json(
                HTTPStatus.OK,
                {
                    "cleared": True,
                    "was_override_active": was_active,
                    "active_tier": engine.active_tier.value,
                    "status": engine.get_status(),
                },
            )
            return

        raw_tier = body.get("tier")
        if raw_tier is None:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "Missing required field 'tier' (P, A, C, E) or 'clear': true"},
            )
            return

        try:
            target = PaceTier.parse(str(raw_tier))
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        reason = str(body.get("reason", "api_manual_override")).strip() or "api_manual_override"
        event = engine.override_tier(target, reason=reason, operator=operator)
        self._send_json(
            HTTPStatus.OK,
            {
                "override_active": True,
                "active_tier": engine.active_tier.value,
                "transition": event.to_dict(),
                "status": engine.get_status(),
            },
        )

    def do_DELETE(self) -> None:  # noqa: N802
        path = urlparse(self.path).path.rstrip("/") or "/"
        if path != "/override":
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})
            return
        was_active = self.server.engine.clear_override(operator="api-delete")
        self._send_json(
            HTTPStatus.OK,
            {
                "cleared": True,
                "was_override_active": was_active,
                "active_tier": self.server.engine.active_tier.value,
            },
        )


class PaceApiServer:
    """Lifecycle wrapper around the threaded PACE Orchestrator HTTP API."""

    def __init__(
        self,
        engine: PaceEngine,
        host: str = "127.0.0.1",
        port: int = 8085,
    ) -> None:
        self._engine = engine
        self._httpd = _PaceThreadingHTTPServer((host, port), engine)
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
            name=f"pace-api-{self.port}",
            daemon=True,
        )
        self._thread.start()
        logger.info(
            "PACE API server started",
            extra={"extra_fields": {"url": self.base_url}},
        )

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread:
            self._thread.join(timeout=2.0)

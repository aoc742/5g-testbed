"""Soldier Push-Button Battle-Drill C2 Console HTTP Server (Stdlib).

Requirement: MOB-OPS-002 & MOB-OPS-003
Serves a dark night-vision, gloved-hand-friendly tactical web UI and JSON/XML
REST endpoints with zero external frontend or web-framework dependencies:
  - GET  /                  — Tactical NVG push-button UI (`static/index.html`)
  - GET  /api/status        — Live node, PACE, Battle-Drill, A/B slot, and OAM audit status
  - GET  /api/drills        — Catalog of all 5 atomic Battle-Drill presets
  - POST /api/drill         — Execute a one-tap Battle-Drill (blocks emergency_zeroize)
  - POST /api/zeroize       — Mandatory two-step safety confirmation for emergency_zeroize
  - GET  /api/cot           — Current TAK CoT 2.0 XML event (`?format=json` optional)
  - POST /api/cot           — Emit live CoT 2.0 event to `tak-server:8087`
  - GET  /api/recovery      — Immutable A/B boot slot & watchdog status
  - POST /api/recovery/probe — Submit watchdog health probe & trigger rollback if needed
"""

from __future__ import annotations

import argparse
import json
import logging
import threading
import urllib.parse
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Sequence

from services.soldier_c2_console.ab_recovery_manager import ABRecoveryManager
from services.soldier_c2_console.atak_comms_overlay import (
    CommsOverlayState,
    TakCotEmitter,
    build_comms_status_cot,
    build_watchdog_alarm_cot,
)
from services.soldier_c2_console.battle_drills import (
    BattleDrillEngine,
    BattleDrillId,
    UnknownBattleDrillError,
    ZeroizeConfirmationError,
    list_battle_drills,
)
from services.soldier_c2_console.ocudu_oam_client import (
    MockOAMTransport,
    OAMAuthError,
    OAMCommandSigner,
    OAMCredential,
    OcuduOamClient,
    WebSocketOAMTransport,
)

logger = logging.getLogger("ocudu.mobile.c2_server")

STATIC_DIR = Path(__file__).resolve().parent / "static"


@dataclass
class NodeContext:
    """Mutable runtime node state shared across C2 HTTP handler threads."""

    node_id: str = "tactical-bubble-01"
    callsign: str = "SHADOW-6"
    lat: float = 34.1381
    lon: float = -116.0542
    hae_m: float = 612.0
    rf_radius_m: float = 2500.0
    active_ues: int = 3
    jammed_prb_ratio: float = 0.0


class SoldierC2App:
    """Core controller backing the Soldier C2 HTTP server."""

    def __init__(
        self,
        *,
        drill_engine: BattleDrillEngine,
        ab_manager: ABRecoveryManager,
        tak_emitter: TakCotEmitter,
        node_ctx: NodeContext | None = None,
        emit_cot_on_drill: bool = False,
        enabled: bool = True,
    ) -> None:
        self.drill_engine = drill_engine
        self.ab_manager = ab_manager
        self.tak_emitter = tak_emitter
        self.node_ctx = node_ctx or NodeContext()
        self.emit_cot_on_drill = emit_cot_on_drill
        self.enabled = enabled
        self._lock = threading.RLock()

    def build_current_cot_xml(self) -> str:
        with self._lock:
            policy = self.drill_engine.active_pace_policy
            state = CommsOverlayState(
                node_id=self.node_ctx.node_id,
                callsign=self.node_ctx.callsign,
                lat=self.node_ctx.lat,
                lon=self.node_ctx.lon,
                hae_m=self.node_ctx.hae_m,
                pace_tier=policy.target_tier,
                bubble_health=policy.bubble_health_hint,
                battle_drill=self.drill_engine.active_drill.value,
                rf_radius_m=self.node_ctx.rf_radius_m if policy.tx_allowed else 0.0,
                active_ues=self.node_ctx.active_ues if policy.tx_allowed else 0,
                active_slot=self.ab_manager.state.active_slot,
                jammed_prb_ratio=self.node_ctx.jammed_prb_ratio,
            )
            return build_comms_status_cot(state)

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            policy = self.drill_engine.active_pace_policy
            return {
                "node_id": self.node_ctx.node_id,
                "callsign": self.node_ctx.callsign,
                "active_drill": self.drill_engine.active_drill.value,
                "pace_tier": policy.target_tier,
                "bubble_health": policy.bubble_health_hint,
                "pace_policy": policy.to_dict(),
                "zeroized": self.drill_engine.zeroized,
                "ab_recovery": self.ab_manager.status_dict(),
                "tak_emitter": self.tak_emitter.status_dict(),
                "recent_oam_audit": self.drill_engine.oam_client.audit_log[-15:],
            }

    def handle_drill(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if not self.enabled:
            return HTTPStatus.SERVICE_UNAVAILABLE, {
                "error": "Soldier C2 battle-drill console is disabled via YAML config"
            }
        drill_raw = str(payload.get("drill", "")).strip().lower()
        actor = payload.get("actor")
        if not drill_raw:
            return HTTPStatus.BAD_REQUEST, {"error": "Missing 'drill' field"}
        if drill_raw == BattleDrillId.EMERGENCY_ZEROIZE.value:
            return HTTPStatus.FORBIDDEN, {
                "error": "emergency_zeroize requires mandatory two-step confirmation via POST /api/zeroize"
            }

        with self._lock:
            try:
                report = self.drill_engine.execute_drill(drill_raw, actor=actor)
            except UnknownBattleDrillError as exc:
                return HTTPStatus.BAD_REQUEST, {"error": str(exc)}
            except OAMAuthError as exc:
                return HTTPStatus.FORBIDDEN, {"error": str(exc)}

            cot_xml = self.build_current_cot_xml()
            if self.emit_cot_on_drill:
                self.tak_emitter.emit(cot_xml, suppress_network_errors=True)

            return HTTPStatus.OK, {
                "status": "ok",
                "report": report.to_dict(),
                "node_status": self.get_status(),
            }

    def handle_zeroize(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        step = str(payload.get("step", "")).strip().lower()
        with self._lock:
            if step == "challenge":
                challenge = self.drill_engine.request_zeroize_challenge()
                return HTTPStatus.OK, {
                    "status": "challenge_issued",
                    "challenge": challenge.to_dict(),
                }

            if step == "confirm" or "confirm" in payload:
                try:
                    report = self.drill_engine.execute_drill(
                        BattleDrillId.EMERGENCY_ZEROIZE,
                        actor=payload.get("actor"),
                        confirm=payload.get("confirm") is True,
                        confirm_token=payload.get("confirm_token"),
                        confirm_phrase=payload.get("confirm_phrase"),
                    )
                except ZeroizeConfirmationError as exc:
                    return HTTPStatus.FORBIDDEN, {"error": str(exc)}
                except OAMAuthError as exc:
                    return HTTPStatus.FORBIDDEN, {"error": str(exc)}

                cot_xml = self.build_current_cot_xml()
                if self.emit_cot_on_drill:
                    self.tak_emitter.emit(cot_xml, suppress_network_errors=True)

                return HTTPStatus.OK, {
                    "status": "zeroized",
                    "report": report.to_dict(),
                    "node_status": self.get_status(),
                }

            return HTTPStatus.BAD_REQUEST, {
                "error": "Provide {'step': 'challenge'} first, then {'step': 'confirm', 'confirm': true, 'confirm_token': '...', 'confirm_phrase': 'CONFIRM-ZEROIZE'}"
            }

    def handle_cot_emit(self) -> tuple[int, dict[str, Any]]:
        with self._lock:
            xml_str = self.build_current_cot_xml()
            emitted = self.tak_emitter.emit(xml_str, suppress_network_errors=True)
            return HTTPStatus.OK, {
                "status": "ok",
                "emitted": emitted,
                "xml": xml_str,
                "tak_emitter": self.tak_emitter.status_dict(),
            }

    def handle_recovery_probe(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if "healthy" not in payload and "subsystems" not in payload:
            return HTTPStatus.BAD_REQUEST, {"error": "Provide 'healthy' boolean and/or 'subsystems' map"}
        with self._lock:
            decision = self.ab_manager.record_health_check(
                healthy=bool(payload.get("healthy", True)),
                detail=str(payload.get("detail", "")),
                subsystems=payload.get("subsystems"),
            )
            if decision.rollback_triggered and self.emit_cot_on_drill:
                alarm_xml = build_watchdog_alarm_cot(
                    node_id=self.node_ctx.node_id,
                    callsign=self.node_ctx.callsign,
                    lat=self.node_ctx.lat,
                    lon=self.node_ctx.lon,
                    active_slot=decision.active_slot,
                    alarm_type="AB_AUTOMATIC_ROLLBACK",
                    detail_msg=decision.detail,
                )
                self.tak_emitter.emit(alarm_xml, suppress_network_errors=True)
            return HTTPStatus.OK, {
                "status": "ok",
                "decision": decision.to_dict(),
                "ab_recovery": self.ab_manager.status_dict(),
            }


def _make_handler_class(app: SoldierC2App) -> type[BaseHTTPRequestHandler]:
    index_html_bytes = (STATIC_DIR / "index.html").read_bytes()

    class SoldierC2RequestHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            logger.debug("http_access: " + format, *args)

        def _send_bytes(self, status: int, content_type: str, data: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _send_json(self, status: int, body: dict[str, Any]) -> None:
            raw = (json.dumps(body, indent=2) + "\n").encode("utf-8")
            self._send_bytes(status, "application/json; charset=utf-8", raw)

        def _read_json_body(self) -> dict[str, Any] | None:
            length = int(self.headers.get("Content-Length", "0"))
            if length == 0:
                return {}
            raw = self.rfile.read(length)
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return None
            return parsed if isinstance(parsed, dict) else None

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            if path in ("/", "/index.html"):
                self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", index_html_bytes)
                return
            if path == "/api/status":
                self._send_json(HTTPStatus.OK, app.get_status())
                return
            if path == "/api/drills":
                self._send_json(HTTPStatus.OK, {"drills": list_battle_drills()})
                return
            if path == "/api/cot":
                xml_str = app.build_current_cot_xml()
                if qs.get("format", [""])[0].lower() == "json":
                    self._send_json(
                        HTTPStatus.OK,
                        {"xml": xml_str, "tak_emitter": app.tak_emitter.status_dict()},
                    )
                else:
                    self._send_bytes(
                        HTTPStatus.OK, "application/xml; charset=utf-8", xml_str.encode("utf-8")
                    )
                return
            if path == "/api/recovery":
                self._send_json(HTTPStatus.OK, app.ab_manager.status_dict())
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint {path}"})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path

            body = self._read_json_body()
            if body is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON request body"})
                return

            if path == "/api/drill":
                status, resp = app.handle_drill(body)
                self._send_json(status, resp)
                return
            if path == "/api/zeroize":
                status, resp = app.handle_zeroize(body)
                self._send_json(status, resp)
                return
            if path == "/api/cot":
                status, resp = app.handle_cot_emit()
                self._send_json(status, resp)
                return
            if path == "/api/recovery/probe":
                status, resp = app.handle_recovery_probe(body)
                self._send_json(status, resp)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint {path}"})

    return SoldierC2RequestHandler


class SoldierC2Server:
    """Managed threaded HTTP server wrapper for clean CLI and pytest lifecycle."""

    def __init__(self, app: SoldierC2App, host: str = "127.0.0.1", port: int = 8095) -> None:
        self.app = app
        self._httpd = ThreadingHTTPServer((host, int(port)), _make_handler_class(app))
        self._thread: threading.Thread | None = None

    @property
    def host(self) -> str:
        return str(self._httpd.server_address[0])

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start_background(self) -> None:
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def serve_forever(self) -> None:
        self._httpd.serve_forever()

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=3.0)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="soldier-c2-console",
        description="OCUDU Soldier Push-Button Battle-Drill C2 Console HTTP Server (MOB-OPS-002)",
    )
    parser.add_argument("--host", default="0.0.0.0", help="HTTP bind address (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8095, help="HTTP listen port (default: 8095)")
    parser.add_argument("--node-id", default="tactical-bubble-01")
    parser.add_argument("--callsign", default="SHADOW-6")
    parser.add_argument("--oam-mode", choices=("mock", "ws"), default="mock")
    parser.add_argument("--oam-host", default="127.0.0.1")
    parser.add_argument("--oam-port", type=int, default=8001)
    parser.add_argument("--operator-secret", default="DEV-OPERATOR-HMAC-SECRET")
    parser.add_argument("--admin-secret", default="DEV-ADMIN-HMAC-SECRET")
    parser.add_argument("--tak-host", default="tak-server")
    parser.add_argument("--tak-port", type=int, default=8087)
    parser.add_argument("--tak-proto", choices=("udp", "tcp"), default="udp")
    parser.add_argument("--state-file", default="/tmp/ocudu_ab_boot_state.json")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = build_parser().parse_args(argv)

    creds = [
        OAMCredential(actor="ew-ops", role="operator", secret=args.operator_secret),
        OAMCredential(actor="sec-admin", role="admin", secret=args.admin_secret),
    ]
    signer = OAMCommandSigner(creds)
    if args.oam_mode == "ws":
        transport: Any = WebSocketOAMTransport(host=args.oam_host, port=args.oam_port)
    else:
        transport = MockOAMTransport(credentials=creds)

    oam_client = OcuduOamClient(signer=signer, transport=transport)
    engine = BattleDrillEngine(oam_client)
    ab_mgr = ABRecoveryManager(args.state_file)
    tak_emitter = TakCotEmitter(host=args.tak_host, port=args.tak_port, protocol=args.tak_proto)
    ctx = NodeContext(node_id=args.node_id, callsign=args.callsign)

    app = SoldierC2App(
        drill_engine=engine,
        ab_manager=ab_mgr,
        tak_emitter=tak_emitter,
        node_ctx=ctx,
        emit_cot_on_drill=True,
    )
    server = SoldierC2Server(app, host=args.host, port=args.port)
    logger.info(
        json.dumps(
            {
                "event": "soldier_c2_server_started",
                "url": server.base_url,
                "oam_mode": args.oam_mode,
                "tak_target": f"{args.tak_host}:{args.tak_port}/{args.tak_proto}",
            },
            sort_keys=True,
        )
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

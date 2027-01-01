"""OCUDU Defense OAM Remote-Control Client with DEF-OAM-001 HMAC-SHA256 Signing.

Requirement: MOB-OPS-002 (integrating with OCUDU DEF-OAM-001)
- Exact HMAC-SHA256 formula:
    hmac = HMAC_SHA256(secret, f"{cmd}:{timestamp_ms}").hexdigest()
- Supports role-based credentials (viewer, operator, admin) matching OCUDU's
  `remote_command_dispatcher` RBAC tiers.
- Provides pluggable transports:
    * MockOAMTransport (verifies HMAC, replay window, and RBAC for deterministic testing)
    * WebSocketOAMTransport (pure stdlib RFC 6455 client for live OCUDU WS server)
    * HttpOAMTransport (stdlib urllib JSON POST for HTTP OAM bridges)
- Recursively redacts sensitive fields (hmac, secret, auth_token, password) in audit logs.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import socket
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Protocol, Sequence

logger = logging.getLogger("ocudu.mobile.oam_client")

REDACT_KEY_SUBSTRINGS = ("token", "hmac", "secret", "password", "apikey", "api_key")

ROLE_RANK: dict[str, int] = {
    "viewer": 1,
    "operator": 2,
    "admin": 3,
}

# Mirrors OCUDU DEF-OAM-001 remote_command_dispatcher RBAC command mapping.
COMMAND_REQUIRED_ROLE: dict[str, str] = {
    "version": "viewer",
    "help": "viewer",
    "defense_health": "viewer",
    "emcon_status": "viewer",
    "antijam_status": "viewer",
    "status": "viewer",
    "emcon_set": "operator",
    "lpi_set": "operator",
    "stealth_power_set": "operator",
    "antijam_notch_set": "operator",
    "antijam_escape_trigger": "operator",
    "uac_barring_set": "operator",
    "ooda_policy_set": "operator",
    "icic_mask_set": "operator",
    "icic_status": "viewer",
    "son_observe_neighbor": "operator",
    "son_plan": "operator",
    "son_status": "viewer",
    "mobility_observed_neighbors": "viewer",
    "metrics_subscribe": "viewer",
    "metrics_unsubscribe": "viewer",
    "emergency_zeroize": "admin",
    "zeroize": "admin",
    "quit": "admin",
}


class OAMError(Exception):
    """Base error for OCUDU OAM client operations."""


class OAMAuthError(OAMError):
    """Raised when HMAC-SHA256 verification or RBAC authorization fails."""


class OAMTransportError(OAMError):
    """Raised when an underlying OAM transport fails to send or receive."""


@dataclass(frozen=True)
class OAMCredential:
    """Actor credential bound to an OCUDU DEF-OAM-001 RBAC tier."""

    actor: str
    role: str
    secret: str

    def __post_init__(self) -> None:
        if self.role not in ROLE_RANK:
            raise ValueError(f"Unsupported OAM role {self.role!r}; expected one of {tuple(ROLE_RANK)}")
        if not self.actor or not self.secret:
            raise ValueError("OAMCredential actor and secret must be non-empty")


def compute_oam_hmac(secret: str, cmd: str, timestamp_ms: int) -> str:
    """Compute OCUDU DEF-OAM-001 HMAC-SHA256 lowercase hex digest over '<cmd>:<timestamp_ms>'."""
    if not secret:
        raise ValueError("HMAC secret must not be empty")
    if not cmd:
        raise ValueError("Command name must not be empty")
    message = f"{cmd}:{int(timestamp_ms)}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def verify_oam_hmac(
    secret: str,
    cmd: str,
    timestamp_ms: int,
    provided_hmac: str,
    *,
    now_ms: int | None = None,
    max_skew_ms: int = 30_000,
) -> tuple[bool, str]:
    """Verify an OCUDU DEF-OAM-001 HMAC-SHA256 signature and timestamp skew window."""
    if not secret or not provided_hmac:
        return False, "missing_credentials_or_hmac"
    ref_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    if abs(ref_ms - int(timestamp_ms)) > max_skew_ms:
        return False, "timestamp_skew_exceeded"
    expected = compute_oam_hmac(secret, cmd, int(timestamp_ms))
    if not hmac.compare_digest(expected, str(provided_hmac).lower()):
        return False, "invalid_hmac"
    return True, "ok"


def redact_sensitive(obj: Any) -> Any:
    """Recursively redact sensitive fields matching OCUDU DEF-OAM-001 SIEM rules."""
    if isinstance(obj, dict):
        redacted: dict[str, Any] = {}
        for k, v in obj.items():
            key_lower = str(k).lower()
            if any(sub in key_lower for sub in REDACT_KEY_SUBSTRINGS):
                redacted[k] = "[REDACTED]"
            else:
                redacted[k] = redact_sensitive(v)
        return redacted
    if isinstance(obj, list):
        return [redact_sensitive(item) for item in obj]
    return obj


def required_role_for_command(cmd: str) -> str:
    """Return the minimum RBAC role required for an OCUDU command (fail-closed to admin)."""
    return COMMAND_REQUIRED_ROLE.get(cmd, "admin")


class OAMCommandSigner:
    """Signs OCUDU JSON remote commands using role-appropriate DEF-OAM-001 HMAC-SHA256 credentials."""

    def __init__(
        self,
        credentials: Sequence[OAMCredential],
        *,
        clock_ms: Callable[[], int] | None = None,
    ) -> None:
        if not credentials:
            raise ValueError("At least one OAMCredential is required")
        self._by_actor: dict[str, OAMCredential] = {c.actor: c for c in credentials}
        self._by_role: dict[str, OAMCredential] = {}
        for cred in credentials:
            self._by_role.setdefault(cred.role, cred)
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))

    @classmethod
    def from_manifest_security(
        cls,
        security_cfg: dict[str, Any],
        *,
        clock_ms: Callable[[], int] | None = None,
    ) -> "OAMCommandSigner":
        creds: list[OAMCredential] = []
        for actor, cfg in security_cfg.get("oam_hmac_secrets", {}).items():
            creds.append(
                OAMCredential(
                    actor=str(actor),
                    role=str(cfg["role"]),
                    secret=str(cfg["secret"]),
                )
            )
        return cls(creds, clock_ms=clock_ms)

    def select_credential(self, cmd: str, actor: str | None = None) -> OAMCredential:
        min_role = required_role_for_command(cmd)
        min_rank = ROLE_RANK[min_role]

        if actor is not None:
            cred = self._by_actor.get(actor)
            if cred is None:
                raise OAMAuthError(f"Unknown OAM actor {actor!r}")
            if ROLE_RANK[cred.role] < min_rank:
                raise OAMAuthError(
                    f"Actor {actor!r} (role={cred.role}) insufficient for {cmd!r} (requires {min_role})"
                )
            return cred

        # Choose least-privileged configured credential satisfying command role.
        eligible = [c for c in self._by_actor.values() if ROLE_RANK[c.role] >= min_rank]
        if not eligible:
            raise OAMAuthError(
                f"No configured credential satisfies role {min_role!r} for command {cmd!r}"
            )
        eligible.sort(key=lambda c: (ROLE_RANK[c.role], c.actor))
        return eligible[0]

    def sign(
        self,
        payload: dict[str, Any],
        *,
        actor: str | None = None,
        timestamp_ms: int | None = None,
    ) -> dict[str, Any]:
        cmd = str(payload.get("cmd", "")).strip()
        if not cmd:
            raise ValueError("OAM command payload must contain non-empty 'cmd' field")
        cred = self.select_credential(cmd, actor=actor)
        ts = self._clock_ms() if timestamp_ms is None else int(timestamp_ms)
        signed = dict(payload)
        signed["actor"] = cred.actor
        signed["timestamp_ms"] = ts
        signed["hmac"] = compute_oam_hmac(cred.secret, cmd, ts)
        return signed


class OAMTransport(Protocol):
    """Pluggable transport interface for dispatching signed OCUDU OAM commands."""

    def send_command(self, signed_payload: dict[str, Any]) -> dict[str, Any]: ...


@dataclass
class MockOAMTransport:
    """Deterministic in-memory OCUDU OAM simulator enforcing DEF-OAM-001 HMAC + RBAC."""

    credentials: Sequence[OAMCredential] = field(default_factory=list)
    max_skew_ms: int = 30_000
    clock_ms: Callable[[], int] = field(default_factory=lambda: (lambda: int(time.time() * 1000)))
    sent_commands: list[dict[str, Any]] = field(default_factory=list)
    state: dict[str, Any] = field(
        default_factory=lambda: {
            "emcon_mode": "active",
            "lpi": {},
            "stealth_power": {},
            "antijam": {"mode": "auto"},
            "uac_barring": {"enabled": False},
            "ooda_policy": {"autonomy_mode": "semi_auto"},
            "zeroized": False,
        }
    )

    def send_command(self, signed_payload: dict[str, Any]) -> dict[str, Any]:
        cmd = str(signed_payload.get("cmd", ""))
        actor = str(signed_payload.get("actor", ""))
        ts_ms = signed_payload.get("timestamp_ms")
        provided_hmac = str(signed_payload.get("hmac", ""))

        cred_map = {c.actor: c for c in self.credentials}
        if cred_map:
            cred = cred_map.get(actor)
            if cred is None:
                raise OAMAuthError(f"MockOAM rejected unknown actor {actor!r}")
            if not isinstance(ts_ms, int):
                raise OAMAuthError("MockOAM rejected missing integer timestamp_ms")
            ok, reason = verify_oam_hmac(
                cred.secret,
                cmd,
                ts_ms,
                provided_hmac,
                now_ms=self.clock_ms(),
                max_skew_ms=self.max_skew_ms,
            )
            if not ok:
                raise OAMAuthError(f"MockOAM HMAC verification failed: {reason}")
            min_role = required_role_for_command(cmd)
            if ROLE_RANK[cred.role] < ROLE_RANK[min_role]:
                raise OAMAuthError(
                    f"MockOAM RBAC denied {actor!r} ({cred.role}) for {cmd!r} (requires {min_role})"
                )

        if cmd == "emergency_zeroize" and signed_payload.get("confirm") is not True:
            raise OAMAuthError("OCUDU emergency_zeroize requires explicit {'confirm': true}")

        self.sent_commands.append(dict(signed_payload))

        if cmd == "emcon_set":
            self.state["emcon_mode"] = signed_payload.get("mode", "active")
            result: dict[str, Any] = {"status": "ok", "mode": self.state["emcon_mode"]}
        elif cmd == "lpi_set":
            self.state["lpi"] = {
                k: v for k, v in signed_payload.items() if k not in ("cmd", "actor", "timestamp_ms", "hmac")
            }
            result = {"status": "ok", "lpi": self.state["lpi"]}
        elif cmd == "stealth_power_set":
            self.state["stealth_power"] = {
                k: v for k, v in signed_payload.items() if k not in ("cmd", "actor", "timestamp_ms", "hmac")
            }
            result = {"status": "ok", "stealth_power": self.state["stealth_power"]}
        elif cmd == "antijam_notch_set":
            self.state["antijam"] = {
                k: v for k, v in signed_payload.items() if k not in ("cmd", "actor", "timestamp_ms", "hmac")
            }
            result = {"status": "ok", "antijam": self.state["antijam"]}
        elif cmd == "uac_barring_set":
            self.state["uac_barring"] = {
                k: v for k, v in signed_payload.items() if k not in ("cmd", "actor", "timestamp_ms", "hmac")
            }
            result = {"status": "ok", "uac_barring": self.state["uac_barring"]}
        elif cmd == "ooda_policy_set":
            self.state["ooda_policy"] = {
                k: v for k, v in signed_payload.items() if k not in ("cmd", "actor", "timestamp_ms", "hmac")
            }
            result = {"status": "ok", "ooda_policy": self.state["ooda_policy"]}
        elif cmd == "emergency_zeroize":
            self.state["zeroized"] = True
            self.state["emcon_mode"] = "rx_only_silent"
            result = {
                "status": "zeroized",
                "wiped_components": 4,
                "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "components": [
                    "ue_security_manager",
                    "security_engine",
                    "ofh_macsec_protector",
                    "iab_ipsec_xfrm_manager",
                ],
            }
        else:
            result = {"status": "ok"}

        return {"cmd": cmd, "result": result}


class HttpOAMTransport:
    """Stdlib HTTP JSON transport for OAM bridges or test HTTP stubs."""

    def __init__(self, endpoint_url: str, timeout_s: float = 5.0) -> None:
        self.endpoint_url = endpoint_url
        self.timeout_s = timeout_s

    def send_command(self, signed_payload: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps(signed_payload).encode("utf-8")
        req = urllib.request.Request(
            self.endpoint_url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw.strip() else {"status": "ok"}
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise OAMTransportError(f"HTTP OAM request failed: {exc}") from exc


class WebSocketOAMTransport:
    """Minimal stdlib RFC 6455 WebSocket JSON client for live OCUDU `remote_control`."""

    def __init__(self, host: str = "127.0.0.1", port: int = 8001, path: str = "/", timeout_s: float = 5.0) -> None:
        self.host = host
        self.port = int(port)
        self.path = path
        self.timeout_s = timeout_s

    @staticmethod
    def _recv_exact(sock: socket.socket, n: int) -> bytes:
        chunks = bytearray()
        while len(chunks) < n:
            part = sock.recv(n - len(chunks))
            if not part:
                raise OAMTransportError("WebSocket peer closed connection unexpectedly")
            chunks.extend(part)
        return bytes(chunks)

    @staticmethod
    def _encode_client_text_frame(payload: bytes) -> bytes:
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x81])  # FIN + text opcode
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        return bytes(header) + mask + masked

    def _read_server_frame(self, sock: socket.socket) -> bytes:
        b1, b2 = self._recv_exact(sock, 2)
        masked = bool(b2 & 0x80)
        length = b2 & 0x7F
        if length == 126:
            (length,) = struct.unpack("!H", self._recv_exact(sock, 2))
        elif length == 127:
            (length,) = struct.unpack("!Q", self._recv_exact(sock, 8))
        mask = self._recv_exact(sock, 4) if masked else b""
        data = self._recv_exact(sock, length)
        if masked:
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        return data

    def send_command(self, signed_payload: dict[str, Any]) -> dict[str, Any]:
        ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
        handshake = (
            f"GET {self.path} HTTP/1.1\r\n"
            f"Host: {self.host}:{self.port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {ws_key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode("ascii")
        try:
            with socket.create_connection((self.host, self.port), timeout=self.timeout_s) as sock:
                sock.sendall(handshake)
                resp_buf = bytearray()
                while b"\r\n\r\n" not in resp_buf:
                    chunk = sock.recv(1024)
                    if not chunk:
                        raise OAMTransportError("WebSocket handshake failed: EOF")
                    resp_buf.extend(chunk)
                if b"101" not in resp_buf.split(b"\r\n", 1)[0]:
                    raise OAMTransportError("WebSocket handshake rejected by server")

                raw_req = json.dumps(signed_payload).encode("utf-8")
                sock.sendall(self._encode_client_text_frame(raw_req))
                raw_resp = self._read_server_frame(sock)
                return json.loads(raw_resp.decode("utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise OAMTransportError(f"WebSocket OAM error ({self.host}:{self.port}): {exc}") from exc


class OcuduOamClient:
    """High-level OCUDU OAM client with automatic DEF-OAM-001 signing and redacted auditing."""

    def __init__(self, signer: OAMCommandSigner, transport: OAMTransport) -> None:
        self.signer = signer
        self.transport = transport
        self.audit_log: list[dict[str, Any]] = []

    def execute(
        self,
        payload: dict[str, Any],
        *,
        actor: str | None = None,
        timestamp_ms: int | None = None,
    ) -> dict[str, Any]:
        signed = self.signer.sign(payload, actor=actor, timestamp_ms=timestamp_ms)
        try:
            response = self.transport.send_command(signed)
            outcome = "allowed"
            reason = "ok"
        except Exception as exc:
            self._record_audit(signed, outcome="denied", reason=str(exc))
            raise
        self._record_audit(signed, outcome=outcome, reason=reason)
        return response

    def execute_batch(
        self,
        payloads: Sequence[dict[str, Any]],
        *,
        actor: str | None = None,
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for payload in payloads:
            results.append(self.execute(payload, actor=actor))
        return results

    def _record_audit(self, signed_payload: dict[str, Any], *, outcome: str, reason: str) -> None:
        entry = {
            "event": "oam_client_audit",
            "ts_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "cmd": signed_payload.get("cmd"),
            "actor": signed_payload.get("actor"),
            "outcome": outcome,
            "reason": reason,
            "request": redact_sensitive(signed_payload),
        }
        self.audit_log.append(entry)
        logger.info(json.dumps(entry, sort_keys=True))

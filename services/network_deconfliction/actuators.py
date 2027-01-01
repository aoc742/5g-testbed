"""OCUDU OAM WebSocket actuator, DU metrics subscriber, Class-B dApp bridge, and mock actuator."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Optional, Protocol, Sequence, runtime_checkable

from services.soldier_c2_console.ocudu_oam_client import (
    OAMCommandSigner,
    OAMCredential,
    OAMTransportError,
    OcuduOamClient,
    WebSocketOAMTransport,
)

from .models import (
    DeconflictionConfig,
    ForeignNeighborObservation,
    RanTelemetrySample,
    get_json_logger,
)
from .prb_partitioner import compress_prb_ranges, format_prb_ranges

logger = get_json_logger("cnd_ici.actuators")


def _parse_ws_url(url: str) -> tuple[str, int, str]:
    parsed = urllib.parse.urlparse(url)
    host = parsed.hostname or "127.0.0.1"
    default_port = 443 if parsed.scheme == "wss" else 80
    port = int(parsed.port or default_port)
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    return host, port, path


def parse_du_metrics_frame(
    frame: dict[str, Any],
    *,
    timestamp_s: Optional[float] = None,
) -> Optional[RanTelemetrySample]:
    """Parse an OCUDU DU metrics_subscribe JSON frame into a RanTelemetrySample."""
    if not isinstance(frame, dict):
        return None

    cells = frame.get("cells")
    if not isinstance(cells, list):
        return None

    ue_entries: list[dict[str, Any]] = []
    for cell in cells:
        if isinstance(cell, dict) and isinstance(cell.get("ue_list"), list):
            for ue in cell["ue_list"]:
                if isinstance(ue, dict):
                    ue_entries.append(ue)

    if timestamp_s is not None:
        ts = float(timestamp_s)
    else:
        raw_ts = frame.get("timestamp")
        if isinstance(raw_ts, (int, float)):
            ts = float(raw_ts)
        elif isinstance(raw_ts, str):
            try:
                dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                ts = dt.timestamp()
            except ValueError:
                ts = time.time()
        else:
            ts = time.time()

    if not ue_entries:
        return RanTelemetrySample(
            timestamp_s=ts,
            dl_bler=0.0,
            ul_bler=0.0,
            pusch_snr_db=25.0,
            dl_cqi=15.0,
            dl_brate_bps=0.0,
            ul_brate_bps=0.0,
            active_ue_count=0,
            source="du_metrics",
        )

    dl_ok = 0
    dl_nok = 0
    ul_ok = 0
    ul_nok = 0
    pusch_snrs: list[float] = []
    pusch_rsrps: list[float] = []
    pucch_snrs: list[float] = []
    cqis: list[float] = []
    dl_brate = 0.0
    ul_brate = 0.0

    for ue in ue_entries:
        dl_ok += int(ue.get("dl_nof_ok", 0) or 0)
        dl_nok += int(ue.get("dl_nof_nok", 0) or 0)
        ul_ok += int(ue.get("ul_nof_ok", 0) or 0)
        ul_nok += int(ue.get("ul_nof_nok", 0) or 0)
        if ue.get("pusch_snr_db") is not None:
            val = float(ue["pusch_snr_db"])
            if abs(val) < 99.0:
                pusch_snrs.append(val)
        if ue.get("pusch_rsrp_db") is not None:
            val = float(ue["pusch_rsrp_db"])
            if abs(val) < 99.0:
                pusch_rsrps.append(val)
        if ue.get("pucch_snr_db") is not None:
            val = float(ue["pucch_snr_db"])
            if abs(val) < 99.0:
                pucch_snrs.append(val)
        if ue.get("cqi") is not None:
            cqis.append(float(ue["cqi"]))
        dl_brate += float(ue.get("dl_brate", 0.0) or 0.0)
        ul_brate += float(ue.get("ul_brate", 0.0) or 0.0)

    dl_total = dl_ok + dl_nok
    ul_total = ul_ok + ul_nok
    dl_bler = (dl_nok / dl_total) if dl_total > 0 else 0.0
    ul_bler = (ul_nok / ul_total) if ul_total > 0 else 0.0
    avg_pusch_snr = (sum(pusch_snrs) / len(pusch_snrs)) if pusch_snrs else 20.0
    avg_pusch_rsrp = (sum(pusch_rsrps) / len(pusch_rsrps)) if pusch_rsrps else None
    avg_pucch_snr = (sum(pucch_snrs) / len(pucch_snrs)) if pucch_snrs else None
    avg_cqi = (sum(cqis) / len(cqis)) if cqis else 15.0

    return RanTelemetrySample(
        timestamp_s=ts,
        dl_bler=dl_bler,
        ul_bler=ul_bler,
        pusch_snr_db=avg_pusch_snr,
        pusch_rsrp_dbm=avg_pusch_rsrp,
        pucch_snr_db=avg_pucch_snr,
        dl_cqi=avg_cqi,
        dl_brate_bps=dl_brate,
        ul_brate_bps=ul_brate,
        active_ue_count=len(ue_entries),
        source="du_metrics",
    )


class DuMetricsSubscriber:
    """Pure-stdlib RFC 6455 WebSocket subscriber for OCUDU DU `metrics_subscribe` stream."""

    def __init__(
        self,
        ws_url: str,
        *,
        timeout_s: float = 5.0,
        reconnect_delay_s: float = 2.0,
        on_sample: Optional[Callable[[RanTelemetrySample], None]] = None,
        signer: Optional[OAMCommandSigner] = None,
        actor: str = "cnd-ici-operator",
    ) -> None:
        self.ws_url = ws_url
        self._host, self._port, self._path = _parse_ws_url(ws_url)
        self._timeout_s = float(timeout_s)
        self._reconnect_delay_s = float(reconnect_delay_s)
        self._on_sample = on_sample
        self._signer = signer
        self._actor = actor

        self._lock = threading.Lock()
        self._latest: Optional[RanTelemetrySample] = None
        self._frames_received: int = 0
        self._connected: bool = False
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @property
    def connected(self) -> bool:
        with self._lock:
            return self._connected

    @property
    def frames_received(self) -> int:
        with self._lock:
            return self._frames_received

    def get_latest(self) -> Optional[RanTelemetrySample]:
        with self._lock:
            return self._latest

    def ingest_frame(self, frame: dict[str, Any]) -> Optional[RanTelemetrySample]:
        """Parse and store a DU metrics frame directly (used by live reader and unit tests)."""
        sample = parse_du_metrics_frame(frame)
        if sample is not None:
            with self._lock:
                self._latest = sample
                self._frames_received += 1
            if self._on_sample is not None:
                self._on_sample(sample)
        return sample

    @staticmethod
    def _encode_client_frame(opcode: int, payload: bytes) -> bytes:
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x80 | (opcode & 0x0F)])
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

    @staticmethod
    def _recv_exact(sock: socket.socket, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            part = sock.recv(n - len(buf))
            if not part:
                raise OAMTransportError("DU metrics WebSocket closed by server")
            buf.extend(part)
        return bytes(buf)

    def _read_frame(self, sock: socket.socket) -> tuple[int, bytes]:
        b1, b2 = self._recv_exact(sock, 2)
        opcode = b1 & 0x0F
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
        return opcode, data

    def _run_session(self) -> None:
        ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
        handshake = (
            f"GET {self._path} HTTP/1.1\r\n"
            f"Host: {self._host}:{self._port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {ws_key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode("ascii")

        with socket.create_connection((self._host, self._port), timeout=self._timeout_s) as sock:
            sock.sendall(handshake)
            resp_buf = bytearray()
            while b"\r\n\r\n" not in resp_buf:
                chunk = sock.recv(1024)
                if not chunk:
                    raise OAMTransportError("DU metrics WS handshake EOF")
                resp_buf.extend(chunk)
            if b"101" not in resp_buf.split(b"\r\n", 1)[0]:
                raise OAMTransportError("DU metrics WS handshake rejected")

            if self._signer is not None:
                sub_payload = self._signer.sign({"cmd": "metrics_subscribe"}, actor=self._actor)
            else:
                sub_payload = {"cmd": "metrics_subscribe"}
            sub_cmd = json.dumps(sub_payload).encode("utf-8")
            sock.sendall(self._encode_client_frame(0x01, sub_cmd))
            sock.settimeout(1.0)
            with self._lock:
                self._connected = True

            while not self._stop_event.is_set():
                try:
                    opcode, payload = self._read_frame(sock)
                except socket.timeout:
                    continue
                if opcode == 0x08:  # Close
                    break
                if opcode == 0x09:  # Ping -> Pong
                    sock.sendall(self._encode_client_frame(0x0A, payload))
                    continue
                if opcode == 0x01:  # Text JSON
                    try:
                        frame = json.loads(payload.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        continue
                    self.ingest_frame(frame)

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self._run_session()
            except Exception as exc:
                logger.warning(
                    "DU metrics subscriber disconnected; retrying",
                    extra={"extra_fields": {"ws_url": self.ws_url, "error": str(exc)}},
                )
            finally:
                with self._lock:
                    self._connected = False
            self._stop_event.wait(self._reconnect_delay_s)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._loop,
            name=f"cnd-ici-du-metrics-{self._port}",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=2.0)


@runtime_checkable
class ActuatorBackend(Protocol):
    """Protocol implemented by live OCUDU OAM actuators and deterministic test mocks."""

    def set_icic_mask(
        self,
        cell_index: int,
        dl_masked_prbs: Sequence[int],
        ul_masked_prbs: Sequence[int],
        clear: bool = False,
    ) -> dict[str, Any]: ...

    def get_icic_status(self, cell_index: int) -> dict[str, Any]: ...

    def set_power_backoff(
        self,
        tx_backoff_db: float,
        ul_sinr_backoff_db: float,
    ) -> dict[str, Any]: ...

    def observe_neighbor(
        self,
        pci: int,
        dl_arfcn: int,
        rsrp_dbm: float,
        prach_root_seq_idx: int = 0,
        is_friendly_blue: bool = True,
    ) -> dict[str, Any]: ...

    def trigger_son_plan(self, force: bool = False) -> dict[str, Any]: ...

    def get_son_status(self) -> dict[str, Any]: ...

    def get_observed_neighbors(self, max_age_ms: int = 30_000) -> list[ForeignNeighborObservation]: ...

    def get_latest_telemetry(self) -> Optional[RanTelemetrySample]: ...


class DappPrbBlankingActuator:
    """Optional secondary adapter targeting `dapps/prb-blanking/e3_controller/prb_blanking_e3_controller.py`."""

    DEFAULT_CONTROLLER = (
        Path(__file__).resolve().parents[2]
        / "dapps"
        / "prb-blanking"
        / "e3_controller"
        / "prb_blanking_e3_controller.py"
    )

    def __init__(
        self,
        *,
        socket_path: str = "/run/ocudu/dapp-management.sock",
        instance_id: str = "prb-blanking-0",
        direction: str = "both",
        dappctl_bin: Optional[str] = None,
        controller_script: Optional[Path] = None,
        dry_run: bool = True,
        python_bin: Optional[str] = None,
    ) -> None:
        self.socket_path = socket_path
        self.instance_id = instance_id
        self.direction = direction
        self.dappctl_bin = dappctl_bin or shutil.which("ocudu-dappctl")
        self.controller_script = Path(controller_script) if controller_script else self.DEFAULT_CONTROLLER
        self.dry_run = bool(dry_run)
        self.python_bin = python_bin or sys.executable
        self.executed_commands: list[list[str]] = []

    def format_set_zones_command(
        self,
        masked_prbs: Sequence[int],
        *,
        clear: bool = False,
        direction: Optional[str] = None,
    ) -> tuple[str, list[str]]:
        ranges_str = "" if clear or not masked_prbs else format_prb_ranges(compress_prb_ranges(masked_prbs))
        cmd = [
            self.python_bin,
            str(self.controller_script),
            "--socket",
            self.socket_path,
        ]
        if self.dappctl_bin:
            cmd.extend(["--dappctl", self.dappctl_bin])
        if self.dry_run:
            cmd.append("--dry-run")
        cmd.extend(
            [
                "set-zones",
                "--instance",
                self.instance_id,
                "--ranges",
                ranges_str,
                "--direction",
                direction or self.direction,
            ]
        )
        return ranges_str, cmd

    def apply_prb_blanking(
        self,
        masked_prbs: Sequence[int],
        *,
        clear: bool = False,
        direction: Optional[str] = None,
    ) -> dict[str, Any]:
        ranges_str, cmd = self.format_set_zones_command(
            masked_prbs, clear=clear, direction=direction
        )
        self.executed_commands.append(cmd)
        if self.dry_run:
            logger.info(
                "dApp E3 PRB blanking dry-run",
                extra={"extra_fields": {"instance_id": self.instance_id, "ranges": ranges_str}},
            )
            return {
                "status": "dry_run",
                "instance_id": self.instance_id,
                "ranges": ranges_str,
                "direction": direction or self.direction,
                "command": cmd,
            }

        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise RuntimeError(
                f"dApp E3 controller failed ({proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}"
            )
        out = proc.stdout.strip()
        try:
            parsed = json.loads(out) if out else {}
        except json.JSONDecodeError:
            parsed = {"raw": out}
        return {
            "status": "ok",
            "instance_id": self.instance_id,
            "ranges": ranges_str,
            "response": parsed,
        }


class OcuduOamActuator:
    """Live OCUDU WebSocket OAM actuator implementing exact locked DU & CU-CP command contracts."""

    def __init__(
        self,
        du_client: OcuduOamClient,
        *,
        cu_cp_client: Optional[OcuduOamClient] = None,
        metrics_subscriber: Optional[DuMetricsSubscriber] = None,
        dapp_bridge: Optional[DappPrbBlankingActuator] = None,
        default_dl_arfcn: int = 0,
    ) -> None:
        self._du = du_client
        self._cu_cp = cu_cp_client
        self._metrics = metrics_subscriber
        self._dapp = dapp_bridge
        self._default_dl_arfcn = int(default_dl_arfcn)

    @staticmethod
    def _unwrap_result(resp: dict[str, Any]) -> dict[str, Any]:
        if isinstance(resp, dict) and isinstance(resp.get("result"), dict):
            return resp["result"]
        return resp

    @classmethod
    def from_config(
        cls,
        cfg: DeconflictionConfig,
        *,
        enable_metrics_subscriber: bool = True,
    ) -> "OcuduOamActuator":
        cred = OAMCredential(
            actor=cfg.oam.actor,
            role=cfg.oam.role,
            secret=cfg.oam.hmac_secret,
        )
        signer = OAMCommandSigner([cred])
        du_host, du_port, du_path = _parse_ws_url(cfg.oam.du_ws_url)
        du_client = OcuduOamClient(
            signer=signer,
            transport=WebSocketOAMTransport(
                host=du_host, port=du_port, path=du_path, timeout_s=cfg.oam.timeout_s
            ),
        )

        cu_cp_client: Optional[OcuduOamClient] = None
        if cfg.oam.cu_cp_ws_url:
            cu_host, cu_port, cu_path = _parse_ws_url(cfg.oam.cu_cp_ws_url)
            cu_cp_client = OcuduOamClient(
                signer=signer,
                transport=WebSocketOAMTransport(
                    host=cu_host, port=cu_port, path=cu_path, timeout_s=cfg.oam.timeout_s
                ),
            )

        subscriber = (
            DuMetricsSubscriber(
                cfg.oam.du_ws_url,
                timeout_s=cfg.oam.timeout_s,
                signer=signer if cfg.oam.hmac_secret else None,
                actor=cfg.oam.actor,
            )
            if enable_metrics_subscriber
            else None
        )

        dapp_bridge: Optional[DappPrbBlankingActuator] = None
        if cfg.dapp_e3_bridge.enabled:
            dapp_bridge = DappPrbBlankingActuator(
                socket_path=cfg.dapp_e3_bridge.socket_path,
                instance_id=cfg.dapp_e3_bridge.instance_id,
                direction=cfg.dapp_e3_bridge.direction,
                dappctl_bin=cfg.dapp_e3_bridge.dappctl_bin,
                dry_run=cfg.dapp_e3_bridge.dry_run,
            )

        return cls(
            du_client=du_client,
            cu_cp_client=cu_cp_client,
            metrics_subscriber=subscriber,
            dapp_bridge=dapp_bridge,
            default_dl_arfcn=cfg.cell.dl_arfcn,
        )

    def start(self) -> None:
        if self._metrics is not None:
            self._metrics.start()

    def stop(self) -> None:
        if self._metrics is not None:
            self._metrics.stop()

    def set_icic_mask(
        self,
        cell_index: int,
        dl_masked_prbs: Sequence[int],
        ul_masked_prbs: Sequence[int],
        clear: bool = False,
    ) -> dict[str, Any]:
        payload = {
            "cmd": "icic_mask_set",
            "cell_index": int(cell_index),
            "dl_masked_prbs": [] if clear else [int(p) for p in dl_masked_prbs],
            "ul_masked_prbs": [] if clear else [int(p) for p in ul_masked_prbs],
            "clear": bool(clear),
        }
        resp = self._unwrap_result(self._du.execute(payload))
        if self._dapp is not None:
            combined = sorted(set(payload["dl_masked_prbs"]) | set(payload["ul_masked_prbs"]))
            self._dapp.apply_prb_blanking(combined, clear=bool(clear))
        return resp

    def get_icic_status(self, cell_index: int) -> dict[str, Any]:
        return self._unwrap_result(self._du.execute({"cmd": "icic_status", "cell_index": int(cell_index)}))

    def set_power_backoff(
        self,
        tx_backoff_db: float,
        ul_sinr_backoff_db: float,
    ) -> dict[str, Any]:
        return self._unwrap_result(
            self._du.execute(
                {
                    "cmd": "stealth_power_set",
                    "tx_backoff_db": round(float(tx_backoff_db), 3),
                    "ul_sinr_backoff_db": round(float(ul_sinr_backoff_db), 3),
                }
            )
        )

    def observe_neighbor(
        self,
        pci: int,
        dl_arfcn: int,
        rsrp_dbm: float,
        prach_root_seq_idx: int = 0,
        is_friendly_blue: bool = True,
    ) -> dict[str, Any]:
        return self._unwrap_result(
            self._du.execute(
                {
                    "cmd": "son_observe_neighbor",
                    "pci": int(pci),
                    "dl_arfcn": int(dl_arfcn),
                    "rsrp_dbm": round(float(rsrp_dbm), 3),
                    "prach_root_seq_idx": int(prach_root_seq_idx),
                    "is_friendly_blue": bool(is_friendly_blue),
                }
            )
        )

    def trigger_son_plan(self, force: bool = False) -> dict[str, Any]:
        return self._unwrap_result(self._du.execute({"cmd": "son_plan", "force": bool(force)}))

    def get_son_status(self) -> dict[str, Any]:
        return self._unwrap_result(self._du.execute({"cmd": "son_status"}))

    def get_observed_neighbors(self, max_age_ms: int = 30_000) -> list[ForeignNeighborObservation]:
        if self._cu_cp is None:
            return []
        resp = self._cu_cp.execute(
            {"cmd": "mobility_observed_neighbors", "max_age_ms": int(max_age_ms)}
        )
        container = resp.get("result", resp)
        raw_list = (
            container.get("neighbors")
            or container.get("observed_neighbors")
            or resp.get("neighbors")
            or []
        )
        observations: list[ForeignNeighborObservation] = []
        if isinstance(raw_list, list):
            for item in raw_list:
                if isinstance(item, dict) and "pci" in item:
                    enriched = dict(item)
                    if not enriched.get("dl_arfcn"):
                        enriched["dl_arfcn"] = enriched.get("ssb_arfcn") or self._default_dl_arfcn
                    observations.append(ForeignNeighborObservation.from_dict(enriched))
        return observations

    def get_latest_telemetry(self) -> Optional[RanTelemetrySample]:
        if self._metrics is None:
            return None
        return self._metrics.get_latest()


class InMemoryMockActuator:
    """Deterministic recording mock implementing ActuatorBackend for unit & integration tests."""

    def __init__(
        self,
        *,
        son_recommendation: Optional[dict[str, Any]] = None,
        dapp_bridge: Optional[DappPrbBlankingActuator] = None,
    ) -> None:
        self.calls: list[dict[str, Any]] = []
        self.dl_masked_prbs: list[int] = []
        self.ul_masked_prbs: list[int] = []
        self.tx_backoff_db: float = 0.0
        self.ul_sinr_backoff_db: float = 0.0
        self.observed_son_neighbors: list[dict[str, Any]] = []
        self.son_plan_count: int = 0
        self.latest_telemetry: Optional[RanTelemetrySample] = None
        self.cucp_neighbors: list[ForeignNeighborObservation] = []
        self._dapp = dapp_bridge
        self._son_recommendation = son_recommendation or {
            "status": "ok",
            "migration_required": True,
            "recommended_dl_arfcn": 636000,
            "recommended_pci": 101,
            "recommended_prach_root_seq_idx": 32,
        }

    def set_icic_mask(
        self,
        cell_index: int,
        dl_masked_prbs: Sequence[int],
        ul_masked_prbs: Sequence[int],
        clear: bool = False,
    ) -> dict[str, Any]:
        dl_list = [] if clear else [int(p) for p in dl_masked_prbs]
        ul_list = [] if clear else [int(p) for p in ul_masked_prbs]
        self.dl_masked_prbs = dl_list
        self.ul_masked_prbs = ul_list
        record = {
            "cmd": "icic_mask_set",
            "cell_index": int(cell_index),
            "dl_masked_prbs": dl_list,
            "ul_masked_prbs": ul_list,
            "clear": bool(clear),
        }
        self.calls.append(record)
        if self._dapp is not None:
            combined = sorted(set(dl_list) | set(ul_list))
            self._dapp.apply_prb_blanking(combined, clear=bool(clear))
        return {"status": "ok", "cell_index": cell_index, "masked_count": len(dl_list)}

    def get_icic_status(self, cell_index: int) -> dict[str, Any]:
        self.calls.append({"cmd": "icic_status", "cell_index": int(cell_index)})
        return {
            "status": "ok",
            "cell_index": cell_index,
            "dl_masked_prbs": list(self.dl_masked_prbs),
            "ul_masked_prbs": list(self.ul_masked_prbs),
        }

    def set_power_backoff(
        self,
        tx_backoff_db: float,
        ul_sinr_backoff_db: float,
    ) -> dict[str, Any]:
        self.tx_backoff_db = round(float(tx_backoff_db), 3)
        self.ul_sinr_backoff_db = round(float(ul_sinr_backoff_db), 3)
        self.calls.append(
            {
                "cmd": "stealth_power_set",
                "tx_backoff_db": self.tx_backoff_db,
                "ul_sinr_backoff_db": self.ul_sinr_backoff_db,
            }
        )
        return {
            "status": "ok",
            "tx_backoff_db": self.tx_backoff_db,
            "ul_sinr_backoff_db": self.ul_sinr_backoff_db,
        }

    def observe_neighbor(
        self,
        pci: int,
        dl_arfcn: int,
        rsrp_dbm: float,
        prach_root_seq_idx: int = 0,
        is_friendly_blue: bool = True,
    ) -> dict[str, Any]:
        entry = {
            "cmd": "son_observe_neighbor",
            "pci": int(pci),
            "dl_arfcn": int(dl_arfcn),
            "rsrp_dbm": round(float(rsrp_dbm), 3),
            "prach_root_seq_idx": int(prach_root_seq_idx),
            "is_friendly_blue": bool(is_friendly_blue),
        }
        self.calls.append(entry)
        self.observed_son_neighbors.append(entry)
        return {"status": "ok", "observed_count": len(self.observed_son_neighbors)}

    def trigger_son_plan(self, force: bool = False) -> dict[str, Any]:
        self.son_plan_count += 1
        self.calls.append({"cmd": "son_plan", "force": bool(force)})
        return dict(self._son_recommendation)

    def get_son_status(self) -> dict[str, Any]:
        self.calls.append({"cmd": "son_status"})
        return {
            "status": "ok",
            "observed_neighbors": len(self.observed_son_neighbors),
            "son_plan_count": self.son_plan_count,
        }

    def get_observed_neighbors(self, max_age_ms: int = 30_000) -> list[ForeignNeighborObservation]:
        return list(self.cucp_neighbors)

    def get_latest_telemetry(self) -> Optional[RanTelemetrySample]:
        return self.latest_telemetry

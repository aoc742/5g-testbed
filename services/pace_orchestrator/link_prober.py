"""Multi-transport active link prober (UDP, TCP, ICMP, and deterministic injected probes)."""

from __future__ import annotations

import re
import socket
import struct
import subprocess
import threading
import time
from typing import Callable, Optional

from .models import (
    LinkTelemetry,
    PACE_ORDER,
    PaceTier,
    ProbeMethod,
    TransportConfig,
    get_json_logger,
)

logger = get_json_logger("pace.link_prober")

_UDP_PROBE_MAGIC = b"PACE"
_UDP_PROBE_FMT = "!4sIIQ"  # magic(4), seq(4), nonce(4), send_ns(8) -> 20 bytes
_UDP_PROBE_SIZE = struct.calcsize(_UDP_PROBE_FMT)

_PING_LOSS_RE = re.compile(r"(\d+(?:\.\d+)?)%\s+packet loss")
_PING_RTT_RE = re.compile(
    r"rtt\s+min/avg/max/mdev\s*=\s*"
    r"([0-9.]+)/([0-9.]+)/([0-9.]+)/([0-9.]+)\s*ms"
)


class UdpProbeResponder:
    """Lightweight UDP echo responder for PACE active link telemetry probes."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((host, port))
        self._sock.settimeout(0.1)
        self.host, self.port = self._sock.getsockname()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.packets_echoed = 0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._serve, name=f"pace-udp-echo-{self.port}", daemon=True
        )
        self._thread.start()

    def _serve(self) -> None:
        while not self._stop_event.is_set():
            try:
                data, addr = self._sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            if len(data) >= _UDP_PROBE_SIZE and data[:4] == _UDP_PROBE_MAGIC:
                self._sock.sendto(data, addr)
                self.packets_echoed += 1

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=1.0)
        try:
            self._sock.close()
        except OSError:
            pass


def _compute_jitter_ms(rtts_ms: list[float]) -> float:
    """Compute mean inter-packet delay variation (RFC 3550-style jitter)."""
    if len(rtts_ms) < 2:
        return 0.0
    diffs = [abs(rtts_ms[i] - rtts_ms[i - 1]) for i in range(1, len(rtts_ms))]
    return sum(diffs) / len(diffs)


def _estimate_effective_bw_kbps(
    nominal_bw_kbps: int, loss_pct: float, rtt_ms: float, max_rtt_ms: float
) -> float:
    """Estimate usable transport bandwidth from nominal capacity, loss, and congestion."""
    if loss_pct >= 100.0:
        return 0.0
    # Loss penalty + queuing delay penalty (Mathis/TCP-friendly approximation)
    loss_factor = max(0.0, 1.0 - (loss_pct / 100.0) * 2.5)
    rtt_ratio = rtt_ms / max(1.0, max_rtt_ms)
    delay_factor = 1.0 if rtt_ratio <= 1.0 else max(0.15, 1.0 / rtt_ratio)
    return round(nominal_bw_kbps * loss_factor * delay_factor, 2)


class LinkProber:
    """Active multi-transport link prober supporting live UDP/TCP/ICMP and injected mocks."""

    def __init__(
        self,
        transports: dict[PaceTier, TransportConfig],
        samples_per_probe: int = 3,
        probe_timeout_sec: float = 0.4,
        clock: Optional[Callable[[], float]] = None,
        custom_prober: Optional[Callable[[TransportConfig], LinkTelemetry]] = None,
    ) -> None:
        if samples_per_probe < 1:
            raise ValueError("samples_per_probe must be >= 1")
        if probe_timeout_sec <= 0:
            raise ValueError("probe_timeout_sec must be > 0")
        self._transports = dict(transports)
        self._samples_per_probe = samples_per_probe
        self._timeout = probe_timeout_sec
        self._clock = clock or time.time
        self._custom_prober = custom_prober
        self._lock = threading.Lock()
        self._injected: dict[PaceTier, LinkTelemetry] = {}
        self._nonce = 1

    def inject_telemetry(self, tier: PaceTier, telemetry: LinkTelemetry) -> None:
        """Inject deterministic link telemetry for CI/HIL simulation tests."""
        with self._lock:
            self._injected[tier] = telemetry

    def clear_injected(self, tier: Optional[PaceTier] = None) -> None:
        """Clear injected telemetry for one tier or all tiers."""
        with self._lock:
            if tier is None:
                self._injected.clear()
            else:
                self._injected.pop(tier, None)

    def probe_all(self) -> dict[PaceTier, LinkTelemetry]:
        """Probe all 4 PACE transports in deterministic order."""
        results: dict[PaceTier, LinkTelemetry] = {}
        for tier in PACE_ORDER:
            if tier in self._transports:
                results[tier] = self.probe_tier(tier)
        return results

    def probe_tier(self, tier: PaceTier) -> LinkTelemetry:
        """Probe a single PACE transport tier."""
        cfg = self._transports[tier]
        with self._lock:
            injected = self._injected.get(tier)
        if injected is not None:
            return injected
        if self._custom_prober is not None:
            return self._custom_prober(cfg)
        if cfg.probe_method == ProbeMethod.UDP:
            return self._probe_udp(cfg)
        if cfg.probe_method == ProbeMethod.TCP:
            return self._probe_tcp(cfg)
        if cfg.probe_method == ProbeMethod.ICMP:
            return self._probe_icmp(cfg)
        # INJECTED method with nothing injected yet reports unreachable cleanly
        return LinkTelemetry(
            tier=cfg.tier,
            reachable=False,
            rtt_ms=0.0,
            loss_pct=100.0,
            jitter_ms=0.0,
            bw_kbps=0.0,
            timestamp=self._clock(),
            probe_method=ProbeMethod.INJECTED,
            samples=0,
            error="no_injected_telemetry",
        )

    def _next_nonce(self) -> int:
        with self._lock:
            self._nonce = (self._nonce + 1) & 0xFFFFFFFF
            return self._nonce

    def _probe_udp(self, cfg: TransportConfig) -> LinkTelemetry:
        rtts_ms: list[float] = []
        last_err: Optional[str] = None
        nonce = self._next_nonce()

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(self._timeout)
        try:
            for seq in range(self._samples_per_probe):
                send_ns = time.monotonic_ns()
                pkt = struct.pack(_UDP_PROBE_FMT, _UDP_PROBE_MAGIC, seq, nonce, send_ns)
                try:
                    sock.sendto(pkt, (cfg.probe_target, cfg.probe_port))
                    resp, _ = sock.recvfrom(2048)
                    recv_ns = time.monotonic_ns()
                    if len(resp) >= _UDP_PROBE_SIZE:
                        magic, r_seq, r_nonce, _ = struct.unpack(
                            _UDP_PROBE_FMT, resp[:_UDP_PROBE_SIZE]
                        )
                        if magic == _UDP_PROBE_MAGIC and r_seq == seq and r_nonce == nonce:
                            rtts_ms.append((recv_ns - send_ns) / 1_000_000.0)
                except (socket.timeout, OSError) as exc:
                    last_err = type(exc).__name__
        finally:
            sock.close()

        return self._summarize_samples(cfg, ProbeMethod.UDP, rtts_ms, last_err)

    def _probe_tcp(self, cfg: TransportConfig) -> LinkTelemetry:
        rtts_ms: list[float] = []
        last_err: Optional[str] = None

        for _ in range(self._samples_per_probe):
            start_ns = time.monotonic_ns()
            try:
                with socket.create_connection(
                    (cfg.probe_target, cfg.probe_port), timeout=self._timeout
                ):
                    end_ns = time.monotonic_ns()
                    rtts_ms.append((end_ns - start_ns) / 1_000_000.0)
            except OSError as exc:
                last_err = type(exc).__name__

        return self._summarize_samples(cfg, ProbeMethod.TCP, rtts_ms, last_err)

    def _probe_icmp(self, cfg: TransportConfig) -> LinkTelemetry:
        timeout_sec = max(1, int(round(self._timeout)))
        cmd = [
            "ping",
            "-n",
            "-c",
            str(self._samples_per_probe),
            "-W",
            str(timeout_sec),
            cfg.probe_target,
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                check=False,
                timeout=self._timeout * self._samples_per_probe + 2.0,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return LinkTelemetry(
                tier=cfg.tier,
                reachable=False,
                rtt_ms=0.0,
                loss_pct=100.0,
                jitter_ms=0.0,
                bw_kbps=0.0,
                timestamp=self._clock(),
                probe_method=ProbeMethod.ICMP,
                samples=self._samples_per_probe,
                error=f"icmp_exec_error:{type(exc).__name__}",
            )

        out = proc.stdout + "\n" + proc.stderr
        loss_match = _PING_LOSS_RE.search(out)
        rtt_match = _PING_RTT_RE.search(out)
        loss_pct = float(loss_match.group(1)) if loss_match else 100.0
        if proc.returncode != 0 or rtt_match is None or loss_pct >= 100.0:
            return LinkTelemetry(
                tier=cfg.tier,
                reachable=False,
                rtt_ms=0.0,
                loss_pct=loss_pct,
                jitter_ms=0.0,
                bw_kbps=0.0,
                timestamp=self._clock(),
                probe_method=ProbeMethod.ICMP,
                samples=self._samples_per_probe,
                error=f"icmp_unreachable(rc={proc.returncode})",
            )

        avg_rtt = float(rtt_match.group(2))
        mdev = float(rtt_match.group(4))
        bw_kbps = _estimate_effective_bw_kbps(
            cfg.nominal_bw_kbps, loss_pct, avg_rtt, cfg.thresholds.max_rtt_ms
        )
        return LinkTelemetry(
            tier=cfg.tier,
            reachable=True,
            rtt_ms=avg_rtt,
            loss_pct=loss_pct,
            jitter_ms=mdev,
            bw_kbps=bw_kbps,
            timestamp=self._clock(),
            probe_method=ProbeMethod.ICMP,
            samples=self._samples_per_probe,
        )

    def _summarize_samples(
        self,
        cfg: TransportConfig,
        method: ProbeMethod,
        rtts_ms: list[float],
        last_err: Optional[str],
    ) -> LinkTelemetry:
        sent = self._samples_per_probe
        received = len(rtts_ms)
        loss_pct = ((sent - received) / sent) * 100.0
        if received == 0:
            return LinkTelemetry(
                tier=cfg.tier,
                reachable=False,
                rtt_ms=0.0,
                loss_pct=100.0,
                jitter_ms=0.0,
                bw_kbps=0.0,
                timestamp=self._clock(),
                probe_method=method,
                samples=sent,
                error=last_err or "timeout",
            )
        avg_rtt = sum(rtts_ms) / received
        jitter = _compute_jitter_ms(rtts_ms)
        bw_kbps = _estimate_effective_bw_kbps(
            cfg.nominal_bw_kbps, loss_pct, avg_rtt, cfg.thresholds.max_rtt_ms
        )
        return LinkTelemetry(
            tier=cfg.tier,
            reachable=True,
            rtt_ms=avg_rtt,
            loss_pct=loss_pct,
            jitter_ms=jitter,
            bw_kbps=bw_kbps,
            timestamp=self._clock(),
            probe_method=method,
            samples=sent,
            error=None if received == sent else last_err,
        )

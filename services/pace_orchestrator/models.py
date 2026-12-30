"""Data models, configuration schemas, and OCUDU DDIL presets for the PACE Orchestrator."""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Optional

import yaml


class JsonLogFormatter(logging.Formatter):
    """Structured JSON log formatter for tactical telemetry and audit logs."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": round(record.created, 6),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if hasattr(record, "extra_fields") and isinstance(record.extra_fields, dict):
            payload.update(record.extra_fields)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, separators=(",", ":"), default=str)


def get_json_logger(name: str, level: int = logging.INFO) -> logging.Logger:
    """Return a logger configured with structured JSON formatting."""
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(JsonLogFormatter())
        logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False
    return logger


class PaceTier(str, Enum):
    """Ordered tactical PACE (Primary, Alternate, Contingent, Emergency) tiers."""

    PRIMARY = "P"
    ALTERNATE = "A"
    CONTINGENT = "C"
    EMERGENCY = "E"

    @property
    def rank(self) -> int:
        """Lower rank indicates higher operational preference (P=0 .. E=3)."""
        return PACE_ORDER.index(self)

    @property
    def label(self) -> str:
        return {
            PaceTier.PRIMARY: "PRIMARY",
            PaceTier.ALTERNATE: "ALTERNATE",
            PaceTier.CONTINGENT: "CONTINGENT",
            PaceTier.EMERGENCY: "EMERGENCY",
        }[self]

    @classmethod
    def parse(cls, value: str | "PaceTier") -> "PaceTier":
        if isinstance(value, cls):
            return value
        if not isinstance(value, str):
            raise ValueError(f"Invalid PACE tier type: {type(value).__name__}")
        normalized = value.strip().upper()
        aliases = {
            "P": cls.PRIMARY,
            "PRIMARY": cls.PRIMARY,
            "A": cls.ALTERNATE,
            "ALTERNATE": cls.ALTERNATE,
            "C": cls.CONTINGENT,
            "CONTINGENT": cls.CONTINGENT,
            "E": cls.EMERGENCY,
            "EMERGENCY": cls.EMERGENCY,
        }
        if normalized not in aliases:
            raise ValueError(f"Unknown PACE tier '{value}'; expected one of P, A, C, E")
        return aliases[normalized]


PACE_ORDER: tuple[PaceTier, ...] = (
    PaceTier.PRIMARY,
    PaceTier.ALTERNATE,
    PaceTier.CONTINGENT,
    PaceTier.EMERGENCY,
)


class DdilTransportProfile(str, Enum):
    """OCUDU 5G CU-CP SATCOM/DDIL transport profiles (DEF-DDIL-002)."""

    TERRESTRIAL = "terrestrial"
    LEO_SATCOM = "leo_satcom"
    MEO_SATCOM = "meo_satcom"
    GEO_SATCOM = "geo_satcom"


class ProbeMethod(str, Enum):
    """Supported transport health probe methods."""

    UDP = "udp"
    TCP = "tcp"
    ICMP = "icmp"
    INJECTED = "injected"


@dataclass(frozen=True)
class DdilProfileAction:
    """Concrete OCUDU CU-CP DDIL transport profile action emitted on PACE transitions."""

    profile: DdilTransportProfile
    nominal_rtt_ms: int
    sctp_rto_min_ms: int
    sctp_rto_initial_ms: int
    sctp_rto_max_ms: int
    sctp_hb_interval_ms: int
    ngap_timeout_ms: int
    f1ap_timeout_ms: int
    rrc_t300_ms: int
    rrc_t310_ms: int
    rrc_t311_ms: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile": self.profile.value,
            "nominal_rtt_ms": self.nominal_rtt_ms,
            "sctp_rto_min_ms": self.sctp_rto_min_ms,
            "sctp_rto_initial_ms": self.sctp_rto_initial_ms,
            "sctp_rto_max_ms": self.sctp_rto_max_ms,
            "sctp_hb_interval_ms": self.sctp_hb_interval_ms,
            "ngap_timeout_ms": self.ngap_timeout_ms,
            "f1ap_timeout_ms": self.f1ap_timeout_ms,
            "rrc_t300_ms": self.rrc_t300_ms,
            "rrc_t310_ms": self.rrc_t310_ms,
            "rrc_t311_ms": self.rrc_t311_ms,
        }


DDIL_PROFILE_PRESETS: dict[DdilTransportProfile, DdilProfileAction] = {
    DdilTransportProfile.TERRESTRIAL: DdilProfileAction(
        profile=DdilTransportProfile.TERRESTRIAL,
        nominal_rtt_ms=10,
        sctp_rto_min_ms=120,
        sctp_rto_initial_ms=120,
        sctp_rto_max_ms=500,
        sctp_hb_interval_ms=30000,
        ngap_timeout_ms=5000,
        f1ap_timeout_ms=1000,
        rrc_t300_ms=1000,
        rrc_t310_ms=1000,
        rrc_t311_ms=3000,
    ),
    DdilTransportProfile.LEO_SATCOM: DdilProfileAction(
        profile=DdilTransportProfile.LEO_SATCOM,
        nominal_rtt_ms=80,
        sctp_rto_min_ms=300,
        sctp_rto_initial_ms=500,
        sctp_rto_max_ms=4000,
        sctp_hb_interval_ms=15000,
        ngap_timeout_ms=10000,
        f1ap_timeout_ms=3000,
        rrc_t300_ms=1500,
        rrc_t310_ms=1000,
        rrc_t311_ms=5000,
    ),
    DdilTransportProfile.MEO_SATCOM: DdilProfileAction(
        profile=DdilTransportProfile.MEO_SATCOM,
        nominal_rtt_ms=200,
        sctp_rto_min_ms=600,
        sctp_rto_initial_ms=1000,
        sctp_rto_max_ms=8000,
        sctp_hb_interval_ms=20000,
        ngap_timeout_ms=15000,
        f1ap_timeout_ms=5000,
        rrc_t300_ms=2000,
        rrc_t310_ms=2000,
        rrc_t311_ms=10000,
    ),
    DdilTransportProfile.GEO_SATCOM: DdilProfileAction(
        profile=DdilTransportProfile.GEO_SATCOM,
        nominal_rtt_ms=600,
        sctp_rto_min_ms=1500,
        sctp_rto_initial_ms=2500,
        sctp_rto_max_ms=15000,
        sctp_hb_interval_ms=30000,
        ngap_timeout_ms=30000,
        f1ap_timeout_ms=10000,
        rrc_t300_ms=2000,
        rrc_t310_ms=2000,
        rrc_t311_ms=30000,
    ),
}

_IFACE_PATTERN = re.compile(r"^[a-zA-Z0-9_.:-]{1,15}$")


def validate_interface_name(interface: str) -> str:
    """Strictly validate a Linux network interface name to prevent shell injection."""
    if not isinstance(interface, str) or not _IFACE_PATTERN.match(interface):
        raise ValueError(
            f"Invalid Linux network interface name '{interface}'; "
            "must match ^[a-zA-Z0-9_.:-]{1,15}$"
        )
    return interface


@dataclass(frozen=True)
class LinkThresholds:
    """Quality thresholds and hysteresis guards for a single PACE transport."""

    max_rtt_ms: float
    max_loss_pct: float
    max_jitter_ms: float
    min_bw_kbps: float
    promote_hysteresis: int = 3
    demote_hysteresis: int = 3
    dwell_sec: float = 15.0

    def __post_init__(self) -> None:
        if self.max_rtt_ms <= 0:
            raise ValueError("max_rtt_ms must be > 0")
        if not (0.0 <= self.max_loss_pct <= 100.0):
            raise ValueError("max_loss_pct must be within [0, 100]")
        if self.max_jitter_ms < 0:
            raise ValueError("max_jitter_ms must be >= 0")
        if self.min_bw_kbps < 0:
            raise ValueError("min_bw_kbps must be >= 0")
        if self.promote_hysteresis < 1:
            raise ValueError("promote_hysteresis must be >= 1")
        if self.demote_hysteresis < 1:
            raise ValueError("demote_hysteresis must be >= 1")
        if self.dwell_sec < 0:
            raise ValueError("dwell_sec must be >= 0")

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_rtt_ms": self.max_rtt_ms,
            "max_loss_pct": self.max_loss_pct,
            "max_jitter_ms": self.max_jitter_ms,
            "min_bw_kbps": self.min_bw_kbps,
            "promote_hysteresis": self.promote_hysteresis,
            "demote_hysteresis": self.demote_hysteresis,
            "dwell_sec": self.dwell_sec,
        }


@dataclass(frozen=True)
class TransportConfig:
    """Configuration for one PACE transport bearer."""

    tier: PaceTier
    name: str
    description: str
    interface: str
    probe_method: ProbeMethod
    probe_target: str
    probe_port: int
    ddil_profile: DdilTransportProfile
    nominal_bw_kbps: int
    thresholds: LinkThresholds

    def __post_init__(self) -> None:
        validate_interface_name(self.interface)
        if self.nominal_bw_kbps <= 0:
            raise ValueError("nominal_bw_kbps must be > 0")
        if not (0 <= self.probe_port <= 65535):
            raise ValueError("probe_port must be within [0, 65535]")

    def to_dict(self) -> dict[str, Any]:
        return {
            "tier": self.tier.value,
            "name": self.name,
            "description": self.description,
            "interface": self.interface,
            "probe_method": self.probe_method.value,
            "probe_target": self.probe_target,
            "probe_port": self.probe_port,
            "ddil_profile": self.ddil_profile.value,
            "nominal_bw_kbps": self.nominal_bw_kbps,
            "thresholds": self.thresholds.to_dict(),
        }


@dataclass(frozen=True)
class PacePlanConfig:
    """Complete multi-transport PACE plan configuration."""

    node_id: str
    callsign: str
    lat: float
    lon: float
    hae: float
    probe_interval_sec: float
    default_interface: str
    transports: dict[PaceTier, TransportConfig]
    enabled: bool = True
    traffic_shedding_enabled: bool = True
    mcptt_roip_enabled: bool = True
    cot_compression_enabled: bool = True

    def __post_init__(self) -> None:
        validate_interface_name(self.default_interface)
        if self.probe_interval_sec <= 0:
            raise ValueError("probe_interval_sec must be > 0")
        missing = [t.value for t in PACE_ORDER if t not in self.transports]
        if missing:
            raise ValueError(f"PACE plan missing required tiers: {missing}")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PacePlanConfig":
        pos = data.get("position", {})
        raw_transports = data.get("transports", {})
        transports: dict[PaceTier, TransportConfig] = {}
        for key, cfg in raw_transports.items():
            tier = PaceTier.parse(key)
            th = cfg["thresholds"]
            thresholds = LinkThresholds(
                max_rtt_ms=float(th["max_rtt_ms"]),
                max_loss_pct=float(th["max_loss_pct"]),
                max_jitter_ms=float(th["max_jitter_ms"]),
                min_bw_kbps=float(th["min_bw_kbps"]),
                promote_hysteresis=int(th.get("promote_hysteresis", 3)),
                demote_hysteresis=int(th.get("demote_hysteresis", 3)),
                dwell_sec=float(th.get("dwell_sec", 15.0)),
            )
            transports[tier] = TransportConfig(
                tier=tier,
                name=str(cfg["name"]),
                description=str(cfg.get("description", "")),
                interface=str(cfg.get("interface", data.get("default_interface", "eth0"))),
                probe_method=ProbeMethod(str(cfg.get("probe_method", "udp")).lower()),
                probe_target=str(cfg.get("probe_target", "127.0.0.1")),
                probe_port=int(cfg.get("probe_port", 47890)),
                ddil_profile=DdilTransportProfile(str(cfg["ddil_profile"]).lower()),
                nominal_bw_kbps=int(cfg["nominal_bw_kbps"]),
                thresholds=thresholds,
            )
        shed_cfg = data.get("traffic_shedding", {})
        voice_cfg = data.get("mcptt_roip_bridge", {})
        return cls(
            node_id=str(data.get("node_id", "MOB-NODE-01")),
            callsign=str(data.get("callsign", "TACTICAL-5G")),
            lat=float(pos.get("lat", 0.0)),
            lon=float(pos.get("lon", 0.0)),
            hae=float(pos.get("hae", 0.0)),
            probe_interval_sec=float(data.get("probe_interval_sec", 2.0)),
            default_interface=str(data.get("default_interface", "eth0")),
            transports=transports,
            enabled=bool(data.get("enabled", True)),
            traffic_shedding_enabled=bool(
                shed_cfg.get("enabled", data.get("traffic_shedding_enabled", True))
            ),
            mcptt_roip_enabled=bool(
                voice_cfg.get("enabled", data.get("mcptt_roip_enabled", True))
            ),
            cot_compression_enabled=bool(
                voice_cfg.get("cot_compression_enabled", data.get("cot_compression_enabled", True))
            ),
        )

    @classmethod
    def from_yaml(cls, path: str | Path) -> "PacePlanConfig":
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"Invalid YAML PACE plan in {path}")
        return cls.from_dict(raw)


@dataclass(frozen=True)
class LinkTelemetry:
    """Single probe telemetry sample for a PACE transport."""

    tier: PaceTier
    reachable: bool
    rtt_ms: float
    loss_pct: float
    jitter_ms: float
    bw_kbps: float
    timestamp: float = field(default_factory=time.time)
    probe_method: ProbeMethod = ProbeMethod.INJECTED
    samples: int = 1
    error: Optional[str] = None

    def evaluate_health(self, thresholds: LinkThresholds) -> tuple[bool, list[str]]:
        """Evaluate telemetry against thresholds and return (is_healthy, violations)."""
        violations: list[str] = []
        if not self.reachable:
            violations.append(f"unreachable({self.error or 'probe_failed'})")
            return False, violations
        if self.rtt_ms > thresholds.max_rtt_ms:
            violations.append(f"rtt={self.rtt_ms:.1f}ms>{thresholds.max_rtt_ms:.1f}ms")
        if self.loss_pct > thresholds.max_loss_pct:
            violations.append(f"loss={self.loss_pct:.1f}%>{thresholds.max_loss_pct:.1f}%")
        if self.jitter_ms > thresholds.max_jitter_ms:
            violations.append(
                f"jitter={self.jitter_ms:.1f}ms>{thresholds.max_jitter_ms:.1f}ms"
            )
        if self.bw_kbps < thresholds.min_bw_kbps:
            violations.append(f"bw={self.bw_kbps:.1f}kbps<{thresholds.min_bw_kbps:.1f}kbps")
        return len(violations) == 0, violations

    def to_dict(self) -> dict[str, Any]:
        return {
            "tier": self.tier.value,
            "reachable": self.reachable,
            "rtt_ms": round(self.rtt_ms, 3),
            "loss_pct": round(self.loss_pct, 2),
            "jitter_ms": round(self.jitter_ms, 3),
            "bw_kbps": round(self.bw_kbps, 2),
            "timestamp": round(self.timestamp, 3),
            "probe_method": self.probe_method.value,
            "samples": self.samples,
            "error": self.error,
        }


@dataclass
class LinkState:
    """Tracked health and hysteresis streaks for a single PACE transport."""

    tier: PaceTier
    healthy: bool = False
    healthy_streak: int = 0
    degraded_streak: int = 0
    last_telemetry: Optional[LinkTelemetry] = None
    violations: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tier": self.tier.value,
            "healthy": self.healthy,
            "healthy_streak": self.healthy_streak,
            "degraded_streak": self.degraded_streak,
            "violations": list(self.violations),
            "telemetry": self.last_telemetry.to_dict() if self.last_telemetry else None,
        }


@dataclass(frozen=True)
class PaceTransitionEvent:
    """Audit event emitted whenever the active PACE tier changes."""

    timestamp: float
    from_tier: PaceTier
    to_tier: PaceTier
    reason: str
    ddil_action: DdilProfileAction
    is_override: bool
    admitted_classes: tuple[str, ...]
    shed_classes: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": round(self.timestamp, 3),
            "from_tier": self.from_tier.value,
            "to_tier": self.to_tier.value,
            "reason": self.reason,
            "ddil_action": self.ddil_action.to_dict(),
            "is_override": self.is_override,
            "admitted_classes": list(self.admitted_classes),
            "shed_classes": list(self.shed_classes),
        }

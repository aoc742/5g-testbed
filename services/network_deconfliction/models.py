"""Data models, enums, structured logging, and YAML configuration for CND-ICI."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Optional

import yaml


class JsonLogFormatter(logging.Formatter):
    """Structured JSON log formatter matching workspace tactical telemetry conventions."""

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


class InterferenceSeverity(str, Enum):
    """Classified co-channel inter-cell interference severity level."""

    CLEAN = "CLEAN"
    MILD_ICI = "MILD_ICI"
    SEVERE_ICI = "SEVERE_ICI"
    CRITICAL_COLLISION = "CRITICAL_COLLISION"

    @property
    def rank(self) -> int:
        return _SEVERITY_ORDER.index(self)

    @classmethod
    def parse(cls, value: str | "InterferenceSeverity") -> "InterferenceSeverity":
        if isinstance(value, cls):
            return value
        if not isinstance(value, str):
            raise ValueError(f"Invalid InterferenceSeverity type: {type(value).__name__}")
        normalized = value.strip().upper()
        try:
            return cls[normalized]
        except KeyError as exc:
            raise ValueError(
                f"Unknown InterferenceSeverity {value!r}; expected one of {[s.value for s in _SEVERITY_ORDER]}"
            ) from exc


_SEVERITY_ORDER: tuple[InterferenceSeverity, ...] = (
    InterferenceSeverity.CLEAN,
    InterferenceSeverity.MILD_ICI,
    InterferenceSeverity.SEVERE_ICI,
    InterferenceSeverity.CRITICAL_COLLISION,
)


class DeconflictionTier(str, Enum):
    """Escalating CND-ICI mitigation tiers (0 = nominal, 3 = carrier migration)."""

    TIER_0_NOMINAL = "TIER_0_NOMINAL"
    TIER_1_POWER_BACKOFF = "TIER_1_POWER_BACKOFF"
    TIER_2_ORTHOGONAL_ICIC = "TIER_2_ORTHOGONAL_ICIC"
    TIER_3_CARRIER_MIGRATION = "TIER_3_CARRIER_MIGRATION"

    @property
    def rank(self) -> int:
        return _TIER_ORDER.index(self)

    @classmethod
    def parse(cls, value: str | int | "DeconflictionTier") -> "DeconflictionTier":
        if isinstance(value, cls):
            return value
        if isinstance(value, int) and 0 <= value < len(_TIER_ORDER):
            return _TIER_ORDER[value]
        if not isinstance(value, str):
            raise ValueError(f"Invalid DeconflictionTier: {value!r}")
        normalized = value.strip().upper()
        aliases: dict[str, DeconflictionTier] = {
            "0": cls.TIER_0_NOMINAL,
            "TIER_0": cls.TIER_0_NOMINAL,
            "NOMINAL": cls.TIER_0_NOMINAL,
            "TIER_0_NOMINAL": cls.TIER_0_NOMINAL,
            "1": cls.TIER_1_POWER_BACKOFF,
            "TIER_1": cls.TIER_1_POWER_BACKOFF,
            "POWER_BACKOFF": cls.TIER_1_POWER_BACKOFF,
            "TIER_1_POWER_BACKOFF": cls.TIER_1_POWER_BACKOFF,
            "2": cls.TIER_2_ORTHOGONAL_ICIC,
            "TIER_2": cls.TIER_2_ORTHOGONAL_ICIC,
            "ORTHOGONAL_ICIC": cls.TIER_2_ORTHOGONAL_ICIC,
            "TIER_2_ORTHOGONAL_ICIC": cls.TIER_2_ORTHOGONAL_ICIC,
            "3": cls.TIER_3_CARRIER_MIGRATION,
            "TIER_3": cls.TIER_3_CARRIER_MIGRATION,
            "CARRIER_MIGRATION": cls.TIER_3_CARRIER_MIGRATION,
            "TIER_3_CARRIER_MIGRATION": cls.TIER_3_CARRIER_MIGRATION,
        }
        if normalized not in aliases:
            raise ValueError(
                f"Unknown DeconflictionTier {value!r}; expected one of {[t.value for t in _TIER_ORDER]}"
            )
        return aliases[normalized]


_TIER_ORDER: tuple[DeconflictionTier, ...] = (
    DeconflictionTier.TIER_0_NOMINAL,
    DeconflictionTier.TIER_1_POWER_BACKOFF,
    DeconflictionTier.TIER_2_ORTHOGONAL_ICIC,
    DeconflictionTier.TIER_3_CARRIER_MIGRATION,
)


class CoordinationRole(str, Enum):
    """Co-located network coordination role."""

    PRIMARY_HOLD = "PRIMARY_HOLD"
    SECONDARY_YIELD = "SECONDARY_YIELD"
    AUTONOMOUS = "AUTONOMOUS"


@dataclass(frozen=True)
class RanTelemetrySample:
    """Aggregated DU/RAN RF telemetry snapshot for a serving cell."""

    timestamp_s: float = 0.0
    dl_bler: float = 0.0
    ul_bler: float = 0.0
    pusch_snr_db: float = 20.0
    pusch_rsrp_dbm: Optional[float] = None
    pucch_snr_db: Optional[float] = None
    dl_cqi: float = 15.0
    dl_brate_bps: float = 0.0
    ul_brate_bps: float = 0.0
    active_ue_count: int = 0
    serving_rsrp_dbm: Optional[float] = None
    source: str = "du_metrics"

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp_s": self.timestamp_s,
            "dl_bler": round(self.dl_bler, 6),
            "ul_bler": round(self.ul_bler, 6),
            "pusch_snr_db": round(self.pusch_snr_db, 3),
            "pusch_rsrp_dbm": round(self.pusch_rsrp_dbm, 3) if self.pusch_rsrp_dbm is not None else None,
            "pucch_snr_db": round(self.pucch_snr_db, 3) if self.pucch_snr_db is not None else None,
            "dl_cqi": round(self.dl_cqi, 3),
            "dl_brate_bps": round(self.dl_brate_bps, 2),
            "ul_brate_bps": round(self.ul_brate_bps, 2),
            "active_ue_count": self.active_ue_count,
            "serving_rsrp_dbm": round(self.serving_rsrp_dbm, 3) if self.serving_rsrp_dbm is not None else None,
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RanTelemetrySample":
        return cls(
            timestamp_s=float(data.get("timestamp_s", 0.0)),
            dl_bler=float(data.get("dl_bler", 0.0)),
            ul_bler=float(data.get("ul_bler", 0.0)),
            pusch_snr_db=float(data.get("pusch_snr_db", 20.0)),
            pusch_rsrp_dbm=(
                float(data["pusch_rsrp_dbm"]) if data.get("pusch_rsrp_dbm") is not None else None
            ),
            pucch_snr_db=(
                float(data["pucch_snr_db"]) if data.get("pucch_snr_db") is not None else None
            ),
            dl_cqi=float(data.get("dl_cqi", 15.0)),
            dl_brate_bps=float(data.get("dl_brate_bps", 0.0)),
            ul_brate_bps=float(data.get("ul_brate_bps", 0.0)),
            active_ue_count=int(data.get("active_ue_count", 0)),
            serving_rsrp_dbm=(
                float(data["serving_rsrp_dbm"]) if data.get("serving_rsrp_dbm") is not None else None
            ),
            source=str(data.get("source", "du_metrics")),
        )


@dataclass(frozen=True)
class ForeignNeighborObservation:
    """Neighbor cell reported by CU-CP UE measurements or RF sensing."""

    pci: int
    dl_arfcn: int
    rsrp_dbm: float
    rsrq_db: Optional[float] = None
    sinr_db: Optional[float] = None
    prach_root_seq_idx: Optional[int] = None
    serving_rsrp_dbm: Optional[float] = None
    last_seen_ms: int = 0
    is_friendly_blue: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "pci": self.pci,
            "dl_arfcn": self.dl_arfcn,
            "rsrp_dbm": round(self.rsrp_dbm, 3),
            "rsrq_db": round(self.rsrq_db, 3) if self.rsrq_db is not None else None,
            "sinr_db": round(self.sinr_db, 3) if self.sinr_db is not None else None,
            "prach_root_seq_idx": self.prach_root_seq_idx,
            "serving_rsrp_dbm": round(self.serving_rsrp_dbm, 3) if self.serving_rsrp_dbm is not None else None,
            "last_seen_ms": self.last_seen_ms,
            "is_friendly_blue": self.is_friendly_blue,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ForeignNeighborObservation":
        return cls(
            pci=int(data["pci"]),
            dl_arfcn=int(data.get("dl_arfcn", data.get("arfcn", 0))),
            rsrp_dbm=float(data.get("rsrp_dbm", -140.0)),
            rsrq_db=float(data["rsrq_db"]) if data.get("rsrq_db") is not None else None,
            sinr_db=float(data["sinr_db"]) if data.get("sinr_db") is not None else None,
            prach_root_seq_idx=(
                int(data["prach_root_seq_idx"]) if data.get("prach_root_seq_idx") is not None else None
            ),
            serving_rsrp_dbm=(
                float(data["serving_rsrp_dbm"]) if data.get("serving_rsrp_dbm") is not None else None
            ),
            last_seen_ms=int(data.get("last_seen_ms", 0)),
            is_friendly_blue=bool(data.get("is_friendly_blue", True)),
        )


@dataclass(frozen=True)
class PeerState:
    """State exchanged between co-located CND-ICI peer coordinators."""

    network_id: str
    gnb_id: int
    pci: int
    dl_arfcn: int
    nof_prbs: int
    mission_priority: int
    active_ue_count: int
    current_tier: DeconflictionTier = DeconflictionTier.TIER_0_NOMINAL
    severity: InterferenceSeverity = InterferenceSeverity.CLEAN
    requested_partition_index: Optional[int] = None
    assigned_partition_index: Optional[int] = None
    timestamp_ms: int = 0
    endpoint_url: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "network_id": self.network_id,
            "gnb_id": self.gnb_id,
            "pci": self.pci,
            "dl_arfcn": self.dl_arfcn,
            "nof_prbs": self.nof_prbs,
            "mission_priority": self.mission_priority,
            "active_ue_count": self.active_ue_count,
            "current_tier": self.current_tier.value,
            "severity": self.severity.value,
            "requested_partition_index": self.requested_partition_index,
            "assigned_partition_index": self.assigned_partition_index,
            "timestamp_ms": self.timestamp_ms,
            "endpoint_url": self.endpoint_url,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PeerState":
        return cls(
            network_id=str(data["network_id"]),
            gnb_id=int(data["gnb_id"]),
            pci=int(data["pci"]),
            dl_arfcn=int(data["dl_arfcn"]),
            nof_prbs=int(data["nof_prbs"]),
            mission_priority=int(data["mission_priority"]),
            active_ue_count=int(data.get("active_ue_count", 0)),
            current_tier=DeconflictionTier.parse(data.get("current_tier", "TIER_0_NOMINAL")),
            severity=InterferenceSeverity.parse(data.get("severity", "CLEAN")),
            requested_partition_index=(
                int(data["requested_partition_index"])
                if data.get("requested_partition_index") is not None
                else None
            ),
            assigned_partition_index=(
                int(data["assigned_partition_index"])
                if data.get("assigned_partition_index") is not None
                else None
            ),
            timestamp_ms=int(data.get("timestamp_ms", 0)),
            endpoint_url=str(data["endpoint_url"]) if data.get("endpoint_url") is not None else None,
        )


@dataclass(frozen=True)
class PrbPartitionPlan:
    """Orthogonal PRB allocation and ICIC mask plan for one network partition."""

    nof_prbs: int
    num_networks: int
    partition_index: int
    guard_prbs: int
    allowed_prbs: tuple[int, ...]
    masked_prbs: tuple[int, ...]
    allowed_ranges: tuple[tuple[int, int], ...]
    masked_ranges: tuple[tuple[int, int], ...]

    def masked_ranges_str(self) -> str:
        """Format masked PRB intervals as 'a-b,c-d' for dApp E3 controllers."""
        parts: list[str] = []
        for start, end in self.masked_ranges:
            parts.append(f"{start}-{end}" if start != end else str(start))
        return ",".join(parts)

    def to_dict(self) -> dict[str, Any]:
        return {
            "nof_prbs": self.nof_prbs,
            "num_networks": self.num_networks,
            "partition_index": self.partition_index,
            "guard_prbs": self.guard_prbs,
            "allowed_count": len(self.allowed_prbs),
            "masked_count": len(self.masked_prbs),
            "allowed_prbs": list(self.allowed_prbs),
            "masked_prbs": list(self.masked_prbs),
            "allowed_ranges": [list(r) for r in self.allowed_ranges],
            "masked_ranges": [list(r) for r in self.masked_ranges],
            "masked_ranges_str": self.masked_ranges_str(),
        }


@dataclass(frozen=True)
class MitigationActionRecord:
    """Audit log entry emitted on each CND-ICI tier transition or mitigation action."""

    timestamp_s: float
    from_tier: DeconflictionTier
    to_tier: DeconflictionTier
    severity: InterferenceSeverity
    role: CoordinationRole
    reason: str
    commands_dispatched: tuple[str, ...] = ()
    details: dict[str, Any] = field(default_factory=dict)
    is_override: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp_s": round(self.timestamp_s, 6),
            "from_tier": self.from_tier.value,
            "to_tier": self.to_tier.value,
            "severity": self.severity.value,
            "role": self.role.value,
            "reason": self.reason,
            "commands_dispatched": list(self.commands_dispatched),
            "details": dict(self.details),
            "is_override": self.is_override,
        }


@dataclass(frozen=True)
class DeconflictionStatus:
    """Complete operational status snapshot of a CND-ICI orchestrator instance."""

    network_id: str
    enabled: bool
    active_tier: DeconflictionTier
    severity: InterferenceSeverity
    role: CoordinationRole
    partition_plan: Optional[PrbPartitionPlan]
    tx_backoff_db: float
    ul_sinr_backoff_db: float
    override_active: bool
    override_tier: Optional[DeconflictionTier]
    peer_connected: bool
    peer_count: int
    observed_neighbors: tuple[ForeignNeighborObservation, ...]
    latest_telemetry: Optional[RanTelemetrySample]
    son_plan_result: Optional[dict[str, Any]]
    transitions_total: int
    flaps_prevented: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "network_id": self.network_id,
            "enabled": self.enabled,
            "active_tier": self.active_tier.value,
            "severity": self.severity.value,
            "role": self.role.value,
            "partition_plan": self.partition_plan.to_dict() if self.partition_plan else None,
            "tx_backoff_db": round(self.tx_backoff_db, 3),
            "ul_sinr_backoff_db": round(self.ul_sinr_backoff_db, 3),
            "override_active": self.override_active,
            "override_tier": self.override_tier.value if self.override_tier else None,
            "peer_connected": self.peer_connected,
            "peer_count": self.peer_count,
            "observed_neighbors": [n.to_dict() for n in self.observed_neighbors],
            "latest_telemetry": self.latest_telemetry.to_dict() if self.latest_telemetry else None,
            "son_plan_result": dict(self.son_plan_result) if self.son_plan_result else None,
            "transitions_total": self.transitions_total,
            "flaps_prevented": self.flaps_prevented,
        }


@dataclass(frozen=True)
class CellConfig:
    cell_index: int = 0
    gnb_id: int = 411
    pci: int = 1
    dl_arfcn: int = 632628
    nof_prbs: int = 51
    prach_root_seq_idx: int = 0


@dataclass(frozen=True)
class OamEndpointConfig:
    du_ws_url: str = "ws://127.0.0.1:8001"
    cu_cp_ws_url: Optional[str] = "ws://127.0.0.1:8000"
    actor: str = "cnd-ici-operator"
    role: str = "operator"
    hmac_secret: str = "ocudu-cnd-ici-dev-secret"
    timeout_s: float = 5.0


@dataclass(frozen=True)
class PeerCoordinationConfig:
    enabled: bool = True
    peer_urls: tuple[str, ...] = ()
    shared_secret: str = "cnd-ici-peer-shared-secret"
    max_skew_ms: int = 30_000
    peer_ttl_s: float = 15.0
    http_timeout_s: float = 2.0
    num_networks: int = 2


@dataclass(frozen=True)
class DetectorConfig:
    ewma_alpha: float = 0.35
    onset_dwell_s: float = 3.0
    clear_dwell_s: float = 10.0
    mild_dl_bler: float = 0.08
    severe_dl_bler: float = 0.20
    mild_ul_bler: float = 0.08
    severe_ul_bler: float = 0.20
    mild_pusch_snr_db: float = 12.0
    severe_pusch_snr_db: float = 6.0
    mild_cqi: float = 9.0
    severe_cqi: float = 5.0
    mild_neighbor_rsrp_dbm: float = -95.0
    severe_neighbor_rsrp_dbm: float = -82.0
    critical_neighbor_rsrp_dbm: float = -75.0
    mild_sir_db: float = 12.0
    severe_sir_db: float = 5.0


@dataclass(frozen=True)
class MitigationConfig:
    power_backoff_enabled: bool = True
    prb_partitioning_enabled: bool = True
    carrier_migration_enabled: bool = True
    tier1_tx_backoff_db: float = 6.0
    tier1_ul_sinr_backoff_db: float = 3.0
    tier1_max_tx_backoff_db: float = 12.0
    tier1_min_ue_cqi_floor: float = 6.0
    tier1_min_pusch_snr_floor_db: float = 8.0
    tier2_tx_backoff_db: float = 3.0
    tier2_ul_sinr_backoff_db: float = 1.5
    tier2_guard_prbs: int = 0
    tier1_to_tier2_persist_s: float = 8.0
    tier2_to_tier3_persist_s: float = 15.0
    cooldown_s: float = 5.0
    force_son_plan_on_critical: bool = True


@dataclass(frozen=True)
class DappE3BridgeConfig:
    enabled: bool = False
    socket_path: str = "/run/ocudu/dapp-management.sock"
    instance_id: str = "prb-blanking-0"
    dappctl_bin: Optional[str] = None
    direction: str = "both"
    dry_run: bool = False


@dataclass(frozen=True)
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 8091
    loop_interval_s: float = 1.0
    audit_history_size: int = 500


@dataclass(frozen=True)
class DeconflictionConfig:
    """Validated CND-ICI runtime configuration with full YAML feature toggles."""

    network_id: str
    mission_priority: int = 100
    enabled: bool = True
    cell: CellConfig = field(default_factory=CellConfig)
    oam: OamEndpointConfig = field(default_factory=OamEndpointConfig)
    peer_coordination: PeerCoordinationConfig = field(default_factory=PeerCoordinationConfig)
    detector: DetectorConfig = field(default_factory=DetectorConfig)
    mitigation: MitigationConfig = field(default_factory=MitigationConfig)
    dapp_e3_bridge: DappE3BridgeConfig = field(default_factory=DappE3BridgeConfig)
    server: ServerConfig = field(default_factory=ServerConfig)

    def validate(self) -> None:
        """Validate configuration invariants; raises ValueError on invalid parameters."""
        if not self.network_id or not self.network_id.strip():
            raise ValueError("network_id must be non-empty")
        if self.cell.cell_index < 0:
            raise ValueError("cell.cell_index must be >= 0")
        if not (0 <= self.cell.pci <= 1007):
            raise ValueError(f"cell.pci must be in [0, 1007], got {self.cell.pci}")
        if self.cell.nof_prbs < 2:
            raise ValueError(f"cell.nof_prbs must be >= 2, got {self.cell.nof_prbs}")
        if self.cell.dl_arfcn <= 0:
            raise ValueError(f"cell.dl_arfcn must be > 0, got {self.cell.dl_arfcn}")
        if not self.oam.du_ws_url.startswith(("ws://", "wss://")):
            raise ValueError(f"oam.du_ws_url must start with ws:// or wss://, got {self.oam.du_ws_url!r}")
        if self.oam.cu_cp_ws_url is not None and not self.oam.cu_cp_ws_url.startswith(("ws://", "wss://")):
            raise ValueError(f"oam.cu_cp_ws_url must start with ws:// or wss://, got {self.oam.cu_cp_ws_url!r}")
        if not self.oam.hmac_secret:
            raise ValueError("oam.hmac_secret must be non-empty")
        if self.peer_coordination.num_networks < 2:
            raise ValueError("peer_coordination.num_networks must be >= 2")
        if self.peer_coordination.enabled and not self.peer_coordination.shared_secret:
            raise ValueError("peer_coordination.shared_secret must be non-empty when peer_coordination is enabled")
        if self.peer_coordination.max_skew_ms <= 0:
            raise ValueError("peer_coordination.max_skew_ms must be > 0")
        if not (0.0 < self.detector.ewma_alpha <= 1.0):
            raise ValueError("detector.ewma_alpha must be in (0, 1]")
        if self.detector.onset_dwell_s < 0.0 or self.detector.clear_dwell_s < 0.0:
            raise ValueError("detector dwell timers must be >= 0")
        if not (0.0 < self.detector.mild_dl_bler <= self.detector.severe_dl_bler <= 1.0):
            raise ValueError("detector DL BLER thresholds must satisfy 0 < mild <= severe <= 1")
        if not (0.0 < self.detector.mild_ul_bler <= self.detector.severe_ul_bler <= 1.0):
            raise ValueError("detector UL BLER thresholds must satisfy 0 < mild <= severe <= 1")
        if self.detector.severe_pusch_snr_db > self.detector.mild_pusch_snr_db:
            raise ValueError("detector.severe_pusch_snr_db must be <= mild_pusch_snr_db")
        if self.detector.severe_cqi > self.detector.mild_cqi:
            raise ValueError("detector.severe_cqi must be <= mild_cqi")
        if self.detector.mild_neighbor_rsrp_dbm > self.detector.severe_neighbor_rsrp_dbm:
            raise ValueError("detector.mild_neighbor_rsrp_dbm must be <= severe_neighbor_rsrp_dbm")
        if self.mitigation.tier1_tx_backoff_db < 0.0 or self.mitigation.tier1_ul_sinr_backoff_db < 0.0:
            raise ValueError("mitigation backoff values must be >= 0")
        if self.mitigation.tier2_guard_prbs < 0:
            raise ValueError("mitigation.tier2_guard_prbs must be >= 0")
        usable_prbs = self.cell.nof_prbs - self.mitigation.tier2_guard_prbs * (
            self.peer_coordination.num_networks - 1
        )
        if usable_prbs < self.peer_coordination.num_networks:
            raise ValueError(
                f"Insufficient usable PRBs ({usable_prbs}) for {self.peer_coordination.num_networks} networks "
                f"with guard_prbs={self.mitigation.tier2_guard_prbs}"
            )
        if self.mitigation.cooldown_s < 0.0:
            raise ValueError("mitigation.cooldown_s must be >= 0")
        if self.dapp_e3_bridge.direction not in ("ul", "dl", "both"):
            raise ValueError("dapp_e3_bridge.direction must be 'ul', 'dl', or 'both'")
        if not (0 <= self.server.port <= 65535):
            raise ValueError(f"server.port must be in [0, 65535], got {self.server.port}")
        if self.server.loop_interval_s <= 0.0:
            raise ValueError("server.loop_interval_s must be > 0")

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "DeconflictionConfig":
        if not isinstance(raw, dict):
            raise ValueError("Configuration root must be a YAML mapping")

        cell_raw = raw.get("cell") or {}
        oam_raw = raw.get("oam") or {}
        peer_raw = raw.get("peer_coordination") or {}
        det_raw = raw.get("detector") or {}
        mit_raw = raw.get("mitigation") or {}
        dapp_raw = raw.get("dapp_e3_bridge") or {}
        srv_raw = raw.get("server") or {}

        cfg = cls(
            network_id=str(raw.get("network_id", "")),
            mission_priority=int(raw.get("mission_priority", 100)),
            enabled=bool(raw.get("enabled", True)),
            cell=CellConfig(
                cell_index=int(cell_raw.get("cell_index", 0)),
                gnb_id=int(cell_raw.get("gnb_id", 411)),
                pci=int(cell_raw.get("pci", 1)),
                dl_arfcn=int(cell_raw.get("dl_arfcn", 632628)),
                nof_prbs=int(cell_raw.get("nof_prbs", 51)),
                prach_root_seq_idx=int(cell_raw.get("prach_root_seq_idx", 0)),
            ),
            oam=OamEndpointConfig(
                du_ws_url=str(oam_raw.get("du_ws_url", "ws://127.0.0.1:8001")),
                cu_cp_ws_url=(
                    str(oam_raw["cu_cp_ws_url"]) if oam_raw.get("cu_cp_ws_url") else None
                ),
                actor=str(oam_raw.get("actor", "cnd-ici-operator")),
                role=str(oam_raw.get("role", "operator")),
                hmac_secret=str(oam_raw.get("hmac_secret", "ocudu-cnd-ici-dev-secret")),
                timeout_s=float(oam_raw.get("timeout_s", 5.0)),
            ),
            peer_coordination=PeerCoordinationConfig(
                enabled=bool(peer_raw.get("enabled", True)),
                peer_urls=tuple(str(u) for u in (peer_raw.get("peer_urls") or ())),
                shared_secret=str(peer_raw.get("shared_secret", "cnd-ici-peer-shared-secret")),
                max_skew_ms=int(peer_raw.get("max_skew_ms", 30_000)),
                peer_ttl_s=float(peer_raw.get("peer_ttl_s", 15.0)),
                http_timeout_s=float(peer_raw.get("http_timeout_s", 2.0)),
                num_networks=int(peer_raw.get("num_networks", 2)),
            ),
            detector=DetectorConfig(
                ewma_alpha=float(det_raw.get("ewma_alpha", 0.35)),
                onset_dwell_s=float(det_raw.get("onset_dwell_s", 3.0)),
                clear_dwell_s=float(det_raw.get("clear_dwell_s", 10.0)),
                mild_dl_bler=float(det_raw.get("mild_dl_bler", 0.08)),
                severe_dl_bler=float(det_raw.get("severe_dl_bler", 0.20)),
                mild_ul_bler=float(det_raw.get("mild_ul_bler", 0.08)),
                severe_ul_bler=float(det_raw.get("severe_ul_bler", 0.20)),
                mild_pusch_snr_db=float(det_raw.get("mild_pusch_snr_db", 12.0)),
                severe_pusch_snr_db=float(det_raw.get("severe_pusch_snr_db", 6.0)),
                mild_cqi=float(det_raw.get("mild_cqi", 9.0)),
                severe_cqi=float(det_raw.get("severe_cqi", 5.0)),
                mild_neighbor_rsrp_dbm=float(det_raw.get("mild_neighbor_rsrp_dbm", -95.0)),
                severe_neighbor_rsrp_dbm=float(det_raw.get("severe_neighbor_rsrp_dbm", -82.0)),
                critical_neighbor_rsrp_dbm=float(det_raw.get("critical_neighbor_rsrp_dbm", -75.0)),
                mild_sir_db=float(det_raw.get("mild_sir_db", 12.0)),
                severe_sir_db=float(det_raw.get("severe_sir_db", 5.0)),
            ),
            mitigation=MitigationConfig(
                power_backoff_enabled=bool(mit_raw.get("power_backoff_enabled", True)),
                prb_partitioning_enabled=bool(mit_raw.get("prb_partitioning_enabled", True)),
                carrier_migration_enabled=bool(mit_raw.get("carrier_migration_enabled", True)),
                tier1_tx_backoff_db=float(mit_raw.get("tier1_tx_backoff_db", 6.0)),
                tier1_ul_sinr_backoff_db=float(mit_raw.get("tier1_ul_sinr_backoff_db", 3.0)),
                tier1_max_tx_backoff_db=float(mit_raw.get("tier1_max_tx_backoff_db", 12.0)),
                tier1_min_ue_cqi_floor=float(mit_raw.get("tier1_min_ue_cqi_floor", 6.0)),
                tier1_min_pusch_snr_floor_db=float(mit_raw.get("tier1_min_pusch_snr_floor_db", 8.0)),
                tier2_tx_backoff_db=float(mit_raw.get("tier2_tx_backoff_db", 3.0)),
                tier2_ul_sinr_backoff_db=float(mit_raw.get("tier2_ul_sinr_backoff_db", 1.5)),
                tier2_guard_prbs=int(mit_raw.get("tier2_guard_prbs", 0)),
                tier1_to_tier2_persist_s=float(mit_raw.get("tier1_to_tier2_persist_s", 8.0)),
                tier2_to_tier3_persist_s=float(mit_raw.get("tier2_to_tier3_persist_s", 15.0)),
                cooldown_s=float(mit_raw.get("cooldown_s", 5.0)),
                force_son_plan_on_critical=bool(mit_raw.get("force_son_plan_on_critical", True)),
            ),
            dapp_e3_bridge=DappE3BridgeConfig(
                enabled=bool(dapp_raw.get("enabled", False)),
                socket_path=str(dapp_raw.get("socket_path", "/run/ocudu/dapp-management.sock")),
                instance_id=str(dapp_raw.get("instance_id", "prb-blanking-0")),
                dappctl_bin=str(dapp_raw["dappctl_bin"]) if dapp_raw.get("dappctl_bin") else None,
                direction=str(dapp_raw.get("direction", "both")),
                dry_run=bool(dapp_raw.get("dry_run", False)),
            ),
            server=ServerConfig(
                host=str(srv_raw.get("host", "127.0.0.1")),
                port=int(srv_raw.get("port", 8091)),
                loop_interval_s=float(srv_raw.get("loop_interval_s", 1.0)),
                audit_history_size=int(srv_raw.get("audit_history_size", 500)),
            ),
        )
        cfg.validate()
        return cfg

    @classmethod
    def from_yaml(cls, path: str | Path) -> "DeconflictionConfig":
        p = Path(path)
        raw = yaml.safe_load(p.read_text(encoding="utf-8"))
        return cls.from_dict(raw)

    def to_dict(self) -> dict[str, Any]:
        return {
            "network_id": self.network_id,
            "mission_priority": self.mission_priority,
            "enabled": self.enabled,
            "cell": {
                "cell_index": self.cell.cell_index,
                "gnb_id": self.cell.gnb_id,
                "pci": self.cell.pci,
                "dl_arfcn": self.cell.dl_arfcn,
                "nof_prbs": self.cell.nof_prbs,
                "prach_root_seq_idx": self.cell.prach_root_seq_idx,
            },
            "oam": {
                "du_ws_url": self.oam.du_ws_url,
                "cu_cp_ws_url": self.oam.cu_cp_ws_url,
                "actor": self.oam.actor,
                "role": self.oam.role,
                "timeout_s": self.oam.timeout_s,
            },
            "peer_coordination": {
                "enabled": self.peer_coordination.enabled,
                "peer_urls": list(self.peer_coordination.peer_urls),
                "max_skew_ms": self.peer_coordination.max_skew_ms,
                "peer_ttl_s": self.peer_coordination.peer_ttl_s,
                "http_timeout_s": self.peer_coordination.http_timeout_s,
                "num_networks": self.peer_coordination.num_networks,
            },
            "mitigation": {
                "power_backoff_enabled": self.mitigation.power_backoff_enabled,
                "prb_partitioning_enabled": self.mitigation.prb_partitioning_enabled,
                "carrier_migration_enabled": self.mitigation.carrier_migration_enabled,
                "tier1_tx_backoff_db": self.mitigation.tier1_tx_backoff_db,
                "tier1_ul_sinr_backoff_db": self.mitigation.tier1_ul_sinr_backoff_db,
                "tier2_tx_backoff_db": self.mitigation.tier2_tx_backoff_db,
                "tier2_ul_sinr_backoff_db": self.mitigation.tier2_ul_sinr_backoff_db,
                "tier2_guard_prbs": self.mitigation.tier2_guard_prbs,
                "cooldown_s": self.mitigation.cooldown_s,
            },
            "dapp_e3_bridge": {
                "enabled": self.dapp_e3_bridge.enabled,
                "socket_path": self.dapp_e3_bridge.socket_path,
                "instance_id": self.dapp_e3_bridge.instance_id,
                "direction": self.dapp_e3_bridge.direction,
                "dry_run": self.dapp_e3_bridge.dry_run,
            },
            "server": {
                "host": self.server.host,
                "port": self.server.port,
                "loop_interval_s": self.server.loop_interval_s,
                "audit_history_size": self.server.audit_history_size,
            },
        }

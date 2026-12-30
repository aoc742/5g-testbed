"""Data models, structured logging, and YAML configuration for the Attrition Mesh.

Covers shared types across:
- MOB-MESH-001: Leaderless Autonomous Donor/CU-CP Election & Attrition Failover
- MOB-MESH-002: Distributed Offline Subscriber CRDT & Signed Revocation Gossip
- MOB-MESH-003: RFC 9171-inspired DTN Bundle Store-and-Forward Router
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from enum import Enum, IntEnum
from pathlib import Path
from typing import Any

import yaml

IMSI_RE = re.compile(r"^\d{15}$")
HEX32_RE = re.compile(r"^[0-9a-fA-F]{32}$")
HEX6_RE = re.compile(r"^[0-9a-fA-F]{6}$")


class JsonFormatter(logging.Formatter):
    """Structured single-line JSON log formatter for tactical telemetry."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": round(record.created, 6),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        extra = getattr(record, "structured", None)
        if isinstance(extra, dict):
            payload.update(extra)
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, sort_keys=True, default=str)


def get_logger(name: str) -> logging.Logger:
    """Return a logger configured with structured JSON formatting."""
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(JsonFormatter())
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger


class PaceTier(IntEnum):
    """Tactical PACE (Primary, Alternate, Contingency, Emergency) transport tier."""

    DENIED = 0
    EMERGENCY = 1
    CONTINGENCY = 2
    ALTERNATE = 3
    PRIMARY = 4

    @classmethod
    def from_value(cls, value: PaceTier | str | int) -> PaceTier:
        if isinstance(value, cls):
            return value
        if isinstance(value, int):
            return cls(value)
        normalized = str(value).strip().upper()
        if normalized in cls.__members__:
            return cls[normalized]
        raise ValueError(f"Unknown PACE tier: {value!r}")


class ElectionRole(str, Enum):
    """Consensus role of a vehicle node in the attrition mesh."""

    FOLLOWER = "FOLLOWER"
    CANDIDATE = "CANDIDATE"
    LEADER = "LEADER"


class DonorState(str, Enum):
    """Operational state of a node's local micro-5GC and OCUDU CU-CP."""

    STANDBY_MICRO_CORE = "STANDBY_MICRO_CORE"
    PROMOTING = "PROMOTING"
    ACTIVE_DONOR = "ACTIVE_DONOR"
    ISOLATED_MICRO_CORE = "ISOLATED_MICRO_CORE"
    DECOMMISSIONED = "DECOMMISSIONED"


class BundlePriority(IntEnum):
    """Strict RFC 9171-inspired DTN priority tiers (higher integer = higher priority)."""

    BULK = 0
    NORMAL = 1
    EXPEDITED = 2

    @classmethod
    def from_value(cls, value: BundlePriority | str | int) -> BundlePriority:
        if isinstance(value, cls):
            return value
        if isinstance(value, int):
            return cls(value)
        normalized = str(value).strip().upper()
        if normalized in cls.__members__:
            return cls[normalized]
        raise ValueError(f"Unknown bundle priority: {value!r}")


@dataclass(frozen=True)
class ElectionWeights:
    """Deterministic scoring weights for weighted leader election."""

    satcom_backhaul: float = 45.0
    pace_tier: float = 25.0
    rf_health: float = 20.0
    battery: float = 10.0
    active_ue_bonus_cap: float = 2.0
    active_ue_step: float = 0.2

    def __post_init__(self) -> None:
        if self.satcom_backhaul < 0 or self.pace_tier < 0 or self.rf_health < 0 or self.battery < 0:
            raise ValueError("Election weights must be non-negative")


@dataclass
class NodeCapabilities:
    """Capabilities advertised by each tactical vehicle node in the mesh."""

    node_id: str
    has_satcom_backhaul: bool
    pace_tier: PaceTier
    battery_pct: float
    rf_health_score: float
    active_ue_count: int = 0
    alive: bool = True
    cu_cp_ip: str = "10.53.1.10"
    amf_ip: str = "10.53.1.2"
    gnb_id: int = 411
    du_ids: tuple[int, ...] = (0,)

    def __post_init__(self) -> None:
        if not self.node_id or not self.node_id.strip():
            raise ValueError("node_id must be a non-empty string")
        self.pace_tier = PaceTier.from_value(self.pace_tier)
        self.battery_pct = max(0.0, min(100.0, float(self.battery_pct)))
        self.rf_health_score = max(0.0, min(1.0, float(self.rf_health_score)))
        self.active_ue_count = max(0, int(self.active_ue_count))
        self.du_ids = tuple(int(d) for d in self.du_ids)

    def compute_score(self, weights: ElectionWeights | None = None) -> float:
        """Compute deterministic capability score; dead nodes score -1.0."""
        if not self.alive:
            return -1.0
        w = weights or ElectionWeights()
        satcom_pts = w.satcom_backhaul if self.has_satcom_backhaul else 0.0
        pace_pts = (int(self.pace_tier) / float(PaceTier.PRIMARY)) * w.pace_tier
        rf_pts = self.rf_health_score * w.rf_health
        battery_pts = (self.battery_pct / 100.0) * w.battery
        ue_pts = min(w.active_ue_bonus_cap, self.active_ue_count * w.active_ue_step)
        return round(satcom_pts + pace_pts + rf_pts + battery_pts + ue_pts, 6)

    def ranking_key(self, weights: ElectionWeights | None = None) -> tuple[float, str]:
        """Deterministic total-order ranking key: (score, node_id)."""
        return (self.compute_score(weights), self.node_id)

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "has_satcom_backhaul": self.has_satcom_backhaul,
            "pace_tier": self.pace_tier.name,
            "battery_pct": self.battery_pct,
            "rf_health_score": self.rf_health_score,
            "active_ue_count": self.active_ue_count,
            "alive": self.alive,
            "cu_cp_ip": self.cu_cp_ip,
            "amf_ip": self.amf_ip,
            "gnb_id": self.gnb_id,
            "du_ids": list(self.du_ids),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> NodeCapabilities:
        return cls(
            node_id=str(data["node_id"]),
            has_satcom_backhaul=bool(data.get("has_satcom_backhaul", False)),
            pace_tier=PaceTier.from_value(data.get("pace_tier", PaceTier.CONTINGENCY)),
            battery_pct=float(data.get("battery_pct", 100.0)),
            rf_health_score=float(data.get("rf_health_score", 1.0)),
            active_ue_count=int(data.get("active_ue_count", 0)),
            alive=bool(data.get("alive", True)),
            cu_cp_ip=str(data.get("cu_cp_ip", "10.53.1.10")),
            amf_ip=str(data.get("amf_ip", "10.53.1.2")),
            gnb_id=int(data.get("gnb_id", 411)),
            du_ids=tuple(data.get("du_ids", (0,))),
        )


@dataclass(frozen=True)
class HeartbeatMessage:
    """Periodic leader heartbeat / liveness announcement."""

    term: int
    leader_id: str
    leader_score: float
    timestamp: float
    capabilities: NodeCapabilities
    member_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ElectionProposal:
    """Candidate election proposal broadcast when a leader fails or is absent."""

    term: int
    candidate_id: str
    candidate_score: float
    timestamp: float
    capabilities: NodeCapabilities


@dataclass(frozen=True)
class ElectionVote:
    """Vote cast in response to an ElectionProposal."""

    term: int
    voter_id: str
    candidate_id: str
    granted: bool
    voter_score: float
    reason: str = ""


@dataclass(frozen=True)
class SplitBrainResolution:
    """Audit record emitted when two concurrent leaders reconcile after partition heal."""

    detected_at: float
    local_node_id: str
    local_term: int
    local_score: float
    remote_leader_id: str
    remote_term: int
    remote_score: float
    winner_id: str
    stepped_down: bool
    reason: str


@dataclass
class DuDescriptor:
    """Descriptor for an OCUDU Distributed Unit managed by the mesh."""

    du_id: int
    host_node_id: str
    f1ap_bind_ip: str
    current_cu_cp_ip: str
    cell_pci: int = 1


@dataclass(frozen=True)
class DuReparentAction:
    """Action instructing an OCUDU DU to re-parent its F1-C link to a new Donor CU-CP."""

    action_id: str
    du_id: int
    du_host_node_id: str
    old_cu_cp_ip: str
    new_cu_cp_ip: str
    new_donor_node_id: str
    new_gnb_id: int
    f1ap_port: int = 38472
    reason: str = "donor_failover"
    timestamp: float = field(default_factory=time.monotonic)
    ocudu_config_patch: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class FailoverEvent:
    """Structured record of a Donor/CU-CP failover or isolation transition."""

    event_id: str
    term: int
    previous_donor_id: str | None
    new_donor_id: str
    new_state: DonorState
    failover_duration_s: float
    alive_node_count: int
    autonomous_last_stand: bool
    reparent_actions: tuple[DuReparentAction, ...]
    timestamp: float
    reason: str


@dataclass(frozen=True)
class SubscriberProfile:
    """5G USIM subscriber profile replicated across tactical micro-cores."""

    imsi: str
    k_hex: str
    opc_hex: str
    arp_priority: int = 6
    access_identity: int = 0
    slice_sst: int = 1
    slice_sd: str = "010203"
    plmn_id: str = "00101"
    sequence_number: str = "16f3b3f70fc2"
    msisdn: str = ""
    dnn_list: tuple[str, ...] = ("internet", "ims")

    def __post_init__(self) -> None:
        if not IMSI_RE.match(self.imsi):
            raise ValueError(f"Invalid 15-digit IMSI: {self.imsi!r}")
        if not HEX32_RE.match(self.k_hex):
            raise ValueError(f"Invalid 32-hex USIM K for IMSI {self.imsi}")
        if not HEX32_RE.match(self.opc_hex):
            raise ValueError(f"Invalid 32-hex USIM OPc for IMSI {self.imsi}")
        if not (1 <= int(self.arp_priority) <= 15):
            raise ValueError(f"ARP priority must be 1..15, got {self.arp_priority}")
        if not (0 <= int(self.access_identity) <= 15):
            raise ValueError(f"3GPP access_identity must be 0..15, got {self.access_identity}")
        if not (0 <= int(self.slice_sst) <= 255):
            raise ValueError(f"slice_sst must be 0..255, got {self.slice_sst}")
        if not HEX6_RE.match(self.slice_sd):
            raise ValueError(f"slice_sd must be 6 hex chars (e.g. '010203'), got {self.slice_sd!r}")

    def canonical_dict(self) -> dict[str, Any]:
        return {
            "imsi": self.imsi,
            "k_hex": self.k_hex.lower(),
            "opc_hex": self.opc_hex.lower(),
            "arp_priority": int(self.arp_priority),
            "access_identity": int(self.access_identity),
            "slice_sst": int(self.slice_sst),
            "slice_sd": self.slice_sd.lower(),
            "plmn_id": self.plmn_id,
            "sequence_number": self.sequence_number.lower(),
            "msisdn": self.msisdn,
            "dnn_list": list(self.dnn_list),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SubscriberProfile:
        return cls(
            imsi=str(data["imsi"]),
            k_hex=str(data["k_hex"]).lower(),
            opc_hex=str(data["opc_hex"]).lower(),
            arp_priority=int(data.get("arp_priority", 6)),
            access_identity=int(data.get("access_identity", 0)),
            slice_sst=int(data.get("slice_sst", 1)),
            slice_sd=str(data.get("slice_sd", "010203")).lower(),
            plmn_id=str(data.get("plmn_id", "00101")),
            sequence_number=str(data.get("sequence_number", "16f3b3f70fc2")).lower(),
            msisdn=str(data.get("msisdn", "")),
            dnn_list=tuple(data.get("dnn_list", ("internet", "ims"))),
        )


@dataclass(frozen=True)
class SignedRevocation:
    """HMAC-SHA256 signed compromised-UE revocation tombstone."""

    imsi: str
    revoked_by: str
    reason: str
    timestamp: float
    nonce: str
    key_id: str
    signature_hex: str

    def canonical_message(self) -> bytes:
        """Canonical byte serialization covered by HMAC-SHA256."""
        msg = (
            f"REVOKE|v1|{self.imsi}|{self.revoked_by}|{self.reason}|"
            f"{self.timestamp:.6f}|{self.nonce}|{self.key_id}"
        )
        return msg.encode("utf-8")

    def to_dict(self) -> dict[str, Any]:
        return {
            "imsi": self.imsi,
            "revoked_by": self.revoked_by,
            "reason": self.reason,
            "timestamp": self.timestamp,
            "nonce": self.nonce,
            "key_id": self.key_id,
            "signature_hex": self.signature_hex,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SignedRevocation:
        return cls(
            imsi=str(data["imsi"]),
            revoked_by=str(data["revoked_by"]),
            reason=str(data["reason"]),
            timestamp=float(data["timestamp"]),
            nonce=str(data["nonce"]),
            key_id=str(data["key_id"]),
            signature_hex=str(data["signature_hex"]),
        )


@dataclass
class DtnBundle:
    """RFC 9171-inspired Delay-Tolerant Networking bundle."""

    bundle_id: str
    source_eid: str
    destination_eid: str
    priority: BundlePriority
    payload_type: str
    payload: bytes
    created_at: float
    ttl_seconds: float
    sequence_num: int = 0
    hop_count: int = 0
    hop_limit: int = 8
    custody_requested: bool = True
    custodian_eid: str = ""
    framing_overhead_bytes: int = 64

    def __post_init__(self) -> None:
        self.priority = BundlePriority.from_value(self.priority)
        if self.ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        if self.hop_limit < 1:
            raise ValueError("hop_limit must be >= 1")
        if self.hop_count < 0:
            raise ValueError("hop_count must be >= 0")

    @property
    def expires_at(self) -> float:
        return self.created_at + self.ttl_seconds

    @property
    def wire_size_bytes(self) -> int:
        return len(self.payload) + self.framing_overhead_bytes

    def is_expired(self, now: float) -> bool:
        return now >= self.expires_at


@dataclass(frozen=True)
class CustodyAck:
    """Custody transfer acknowledgment freeing the upstream node's custody store."""

    bundle_id: str
    custodian_eid: str
    accepted_at: float
    hop_count: int
    status: str = "ACCEPTED"


@dataclass(frozen=True)
class ContactWindow:
    """Opportunistic PACE communication contact window for DTN burst draining."""

    peer_node_id: str
    pace_tier: PaceTier
    bandwidth_bps: int
    duration_seconds: float
    max_bytes_override: int | None = None

    @property
    def max_bytes(self) -> int:
        if self.max_bytes_override is not None:
            return max(0, int(self.max_bytes_override))
        return max(0, int((self.bandwidth_bps * self.duration_seconds) // 8))


@dataclass(frozen=True)
class DrainResult:
    """Summary of bundles transmitted during a DTN contact-window burst drain."""

    peer_node_id: str
    budget_bytes: int
    bytes_sent: int
    transmitted_bundles: tuple[DtnBundle, ...]
    remaining_queued: int
    expired_pruned: int
    counts_by_priority: dict[str, int]


@dataclass
class MeshConfig:
    """Top-level configuration loaded from configs/mobile/attrition_mesh.yml."""

    cluster_id: str = "tactical-convoy-mesh-01"
    plmn_id: str = "00101"
    tac: int = 7
    slice_sst: int = 1
    slice_sd: str = "010203"
    election_enabled: bool = True
    crdt_enabled: bool = True
    dtn_enabled: bool = True
    heartbeat_interval_s: float = 0.4
    heartbeat_timeout_s: float = 1.5
    max_failover_window_s: float = 3.0
    election_weights: ElectionWeights = field(default_factory=ElectionWeights)
    nodes: list[NodeCapabilities] = field(default_factory=list)
    revocation_keys: dict[str, bytes] = field(default_factory=dict)
    default_revocation_key_id: str = "tac-rev-k1"
    dtn_max_queue_bytes: int = 10_485_760
    dtn_default_hop_limit: int = 8
    dtn_custody_retransmit_s: float = 5.0
    dtn_priority_ttls_s: dict[str, float] = field(
        default_factory=lambda: {"EXPEDITED": 3600.0, "NORMAL": 1800.0, "BULK": 600.0}
    )

    @classmethod
    def from_yaml(cls, path: str | Path) -> MeshConfig:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"Invalid mesh YAML config at {path}")

        mesh_sec = raw.get("mesh", {})
        elec_sec = raw.get("election", {})
        weights_sec = elec_sec.get("weights", {})
        crdt_sec = raw.get("subscriber_crdt", {})
        dtn_sec = raw.get("dtn", {})

        weights = ElectionWeights(
            satcom_backhaul=float(weights_sec.get("satcom_backhaul", 45.0)),
            pace_tier=float(weights_sec.get("pace_tier", 25.0)),
            rf_health=float(weights_sec.get("rf_health", 20.0)),
            battery=float(weights_sec.get("battery", 10.0)),
            active_ue_bonus_cap=float(weights_sec.get("active_ue_bonus_cap", 2.0)),
            active_ue_step=float(weights_sec.get("active_ue_step", 0.2)),
        )

        nodes = [NodeCapabilities.from_dict(n) for n in raw.get("nodes", [])]
        rev_keys = {
            str(k): str(v).encode("utf-8")
            for k, v in crdt_sec.get("revocation_keys", {}).items()
        }

        return cls(
            cluster_id=str(mesh_sec.get("cluster_id", "tactical-convoy-mesh-01")),
            plmn_id=str(mesh_sec.get("plmn_id", "00101")),
            tac=int(mesh_sec.get("tac", 7)),
            slice_sst=int(mesh_sec.get("slice_sst", 1)),
            slice_sd=str(mesh_sec.get("slice_sd", "010203")),
            election_enabled=bool(elec_sec.get("enabled", True)),
            crdt_enabled=bool(crdt_sec.get("enabled", True)),
            dtn_enabled=bool(dtn_sec.get("enabled", True)),
            heartbeat_interval_s=float(elec_sec.get("heartbeat_interval_s", 0.4)),
            heartbeat_timeout_s=float(elec_sec.get("heartbeat_timeout_s", 1.5)),
            max_failover_window_s=float(elec_sec.get("max_failover_window_s", 3.0)),
            election_weights=weights,
            nodes=nodes,
            revocation_keys=rev_keys,
            default_revocation_key_id=str(crdt_sec.get("default_key_id", "tac-rev-k1")),
            dtn_max_queue_bytes=int(dtn_sec.get("max_queue_bytes", 10_485_760)),
            dtn_default_hop_limit=int(dtn_sec.get("default_hop_limit", 8)),
            dtn_custody_retransmit_s=float(dtn_sec.get("custody_retransmit_s", 5.0)),
            dtn_priority_ttls_s={
                str(k).upper(): float(v)
                for k, v in dtn_sec.get(
                    "priority_ttls_s", {"EXPEDITED": 3600.0, "NORMAL": 1800.0, "BULK": 600.0}
                ).items()
            },
        )

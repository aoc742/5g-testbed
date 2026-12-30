"""Distributed Offline Subscriber CRDT with HMAC-SHA256 Signed Revocations.

Implements MOB-MESH-002:
- LWW-Element-Set + Vector Clock CRDT over 5G USIM SubscriberProfiles.
- Deterministic semilattice merge (commutative, associative, idempotent).
- Fail-closed HMAC-SHA256 SignedRevocation tombstones with strict
  revocation-wins-over-add semantics across split-brain merges.
- Direct export to Intel Aether SD-Core `simapp.yaml` and JSON formats.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

import yaml

from services.attrition_mesh.models import (
    IMSI_RE,
    SignedRevocation,
    SubscriberProfile,
    get_logger,
)

logger = get_logger("attrition_mesh.subscriber_crdt")


class InvalidRevocationSignatureError(ValueError):
    """Raised fail-closed when a SignedRevocation fails HMAC-SHA256 verification."""


@dataclass
class VectorClock:
    """Logical vector clock tracking per-node causality across disconnected islands."""

    clocks: dict[str, int] = field(default_factory=dict)

    def increment(self, node_id: str) -> int:
        self.clocks[node_id] = self.clocks.get(node_id, 0) + 1
        return self.clocks[node_id]

    def merge(self, other: VectorClock | dict[str, int]) -> None:
        other_map = other.clocks if isinstance(other, VectorClock) else other
        for node_id, counter in other_map.items():
            val = int(counter)
            if val > self.clocks.get(node_id, 0):
                self.clocks[node_id] = val

    def dominates(self, other: VectorClock | dict[str, int]) -> bool:
        """True iff self >= other on all keys and strictly > on at least one key."""
        other_map = other.clocks if isinstance(other, VectorClock) else other
        all_keys = set(self.clocks.keys()) | set(other_map.keys())
        ge_all = all(self.clocks.get(k, 0) >= int(other_map.get(k, 0)) for k in all_keys)
        gt_any = any(self.clocks.get(k, 0) > int(other_map.get(k, 0)) for k in all_keys)
        return ge_all and gt_any

    def concurrent_with(self, other: VectorClock | dict[str, int]) -> bool:
        """True iff neither clock dominates the other and they are not equal."""
        other_vc = other if isinstance(other, VectorClock) else VectorClock(dict(other))
        if self.to_dict() == other_vc.to_dict():
            return False
        return not self.dominates(other_vc) and not other_vc.dominates(self)

    def copy(self) -> VectorClock:
        return VectorClock(dict(self.clocks))

    def to_dict(self) -> dict[str, int]:
        return {k: int(v) for k, v in sorted(self.clocks.items()) if int(v) > 0}


@dataclass(frozen=True)
class AddElement:
    """LWW-Element-Set Add entry with vector-clock provenance."""

    profile: SubscriberProfile
    timestamp: float
    origin_node: str
    vector_clock: dict[str, int]

    def tie_break_key(self) -> tuple[float, str, str]:
        """Strict total order for deterministic LWW convergence."""
        canonical = json.dumps(self.profile.canonical_dict(), sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        return (self.timestamp, self.origin_node, digest)

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile": self.profile.canonical_dict(),
            "timestamp": self.timestamp,
            "origin_node": self.origin_node,
            "vector_clock": dict(sorted(self.vector_clock.items())),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AddElement:
        return cls(
            profile=SubscriberProfile.from_dict(data["profile"]),
            timestamp=float(data["timestamp"]),
            origin_node=str(data["origin_node"]),
            vector_clock={str(k): int(v) for k, v in data.get("vector_clock", {}).items()},
        )


@dataclass(frozen=True)
class MergeReport:
    """Audit summary returned after merging a peer's CRDT state."""

    adds_applied: int
    revocations_applied: int
    revocations_rejected: int
    newly_revoked_imsis: tuple[str, ...]
    rejected_imsis: tuple[str, ...]


class RevocationSigner:
    """HMAC-SHA256 signer and fail-closed verifier for compromised-UE revocations."""

    def __init__(
        self,
        keys: dict[str, bytes],
        default_key_id: str | None = None,
    ) -> None:
        if not keys:
            raise ValueError("At least one revocation HMAC key must be configured")
        for key_id, secret in keys.items():
            if not key_id or not secret:
                raise ValueError(f"Invalid revocation key entry: {key_id!r}")
        self._keys: dict[str, bytes] = dict(keys)
        self.default_key_id = default_key_id or next(iter(self._keys))
        if self.default_key_id not in self._keys:
            raise ValueError(f"default_key_id {self.default_key_id!r} not in keys")

    def sign(
        self,
        imsi: str,
        revoked_by: str,
        reason: str,
        timestamp: float | None = None,
        key_id: str | None = None,
        nonce: str | None = None,
    ) -> SignedRevocation:
        """Create an HMAC-SHA256 signed revocation tombstone for a compromised IMSI."""
        if not IMSI_RE.match(imsi):
            raise ValueError(f"Invalid 15-digit IMSI for revocation: {imsi!r}")
        kid = key_id or self.default_key_id
        secret = self._keys.get(kid)
        if not secret:
            raise InvalidRevocationSignatureError(f"Unknown revocation signing key_id: {kid!r}")
        ts = time.time() if timestamp is None else float(timestamp)
        used_nonce = nonce if nonce is not None else secrets.token_hex(12)
        unsigned = SignedRevocation(
            imsi=imsi,
            revoked_by=revoked_by,
            reason=reason,
            timestamp=ts,
            nonce=used_nonce,
            key_id=kid,
            signature_hex="",
        )
        sig = hmac.new(secret, unsigned.canonical_message(), hashlib.sha256).hexdigest()
        return SignedRevocation(
            imsi=imsi,
            revoked_by=revoked_by,
            reason=reason,
            timestamp=ts,
            nonce=used_nonce,
            key_id=kid,
            signature_hex=sig,
        )

    def verify(self, revocation: SignedRevocation) -> bool:
        """Verify HMAC-SHA256 signature in constant time (fail-closed)."""
        if not IMSI_RE.match(revocation.imsi):
            return False
        if not revocation.signature_hex or not revocation.key_id or not revocation.nonce:
            return False
        secret = self._keys.get(revocation.key_id)
        if not secret:
            return False
        expected = hmac.new(secret, revocation.canonical_message(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, revocation.signature_hex.lower())


class SubscriberCRDTStore:
    """LWW-Element-Set + Vector Clock CRDT for offline 5G USIM sync & revocation."""

    def __init__(
        self,
        node_id: str,
        revocation_keys: dict[str, bytes],
        default_key_id: str | None = None,
    ) -> None:
        if not node_id or not node_id.strip():
            raise ValueError("node_id must be non-empty")
        self.node_id = node_id
        self.signer = RevocationSigner(revocation_keys, default_key_id=default_key_id)
        self.vector_clock = VectorClock()
        self.adds: dict[str, AddElement] = {}
        self.revocations: dict[str, SignedRevocation] = {}

    def upsert_subscriber(
        self,
        profile: SubscriberProfile,
        timestamp: float | None = None,
    ) -> AddElement:
        """Add or update a 5G subscriber locally. Revoked IMSIs remain permanently inactive."""
        ts = time.time() if timestamp is None else float(timestamp)
        self.vector_clock.increment(self.node_id)
        elem = AddElement(
            profile=profile,
            timestamp=ts,
            origin_node=self.node_id,
            vector_clock=self.vector_clock.to_dict(),
        )
        self._merge_add_element(elem)
        logger.info(
            "subscriber_upserted",
            extra={
                "structured": {
                    "node_id": self.node_id,
                    "imsi": profile.imsi,
                    "arp_priority": profile.arp_priority,
                    "revoked_tombstone_present": profile.imsi in self.revocations,
                }
            },
        )
        return elem

    def revoke_subscriber(
        self,
        imsi: str,
        reason: str = "compromised_handset",
        timestamp: float | None = None,
        key_id: str | None = None,
        nonce: str | None = None,
    ) -> SignedRevocation:
        """Issue and apply a locally signed HMAC-SHA256 revocation tombstone."""
        rev = self.signer.sign(
            imsi=imsi,
            revoked_by=self.node_id,
            reason=reason,
            timestamp=timestamp,
            key_id=key_id,
            nonce=nonce,
        )
        self.apply_revocation(rev)
        return rev

    def apply_revocation(self, revocation: SignedRevocation) -> bool:
        """Verify and insert a SignedRevocation tombstone fail-closed.

        Raises InvalidRevocationSignatureError if HMAC verification fails.
        Returns True if the IMSI was newly revoked on this node.
        """
        if not self.signer.verify(revocation):
            logger.error(
                "revocation_signature_rejected",
                extra={
                    "structured": {
                        "node_id": self.node_id,
                        "imsi": revocation.imsi,
                        "key_id": revocation.key_id,
                        "revoked_by": revocation.revoked_by,
                    }
                },
            )
            raise InvalidRevocationSignatureError(
                f"Rejected invalid/forged revocation for IMSI {revocation.imsi}"
            )

        self.vector_clock.increment(self.node_id)
        newly_revoked = revocation.imsi not in self.revocations
        self._merge_revocation(revocation)
        logger.warning(
            "subscriber_revoked",
            extra={
                "structured": {
                    "node_id": self.node_id,
                    "imsi": revocation.imsi,
                    "revoked_by": revocation.revoked_by,
                    "reason": revocation.reason,
                    "newly_revoked": newly_revoked,
                }
            },
        )
        return newly_revoked

    def is_revoked(self, imsi: str) -> bool:
        """True iff a verified revocation tombstone exists for this IMSI."""
        return imsi in self.revocations

    def is_active(self, imsi: str) -> bool:
        """Revocation-wins-over-add: active iff in Add-Set AND NOT in Revocation-Set."""
        return imsi in self.adds and imsi not in self.revocations

    def get_active_subscriber(self, imsi: str) -> SubscriberProfile | None:
        """Lookup a subscriber for offline 5G authentication; returns None if revoked/absent."""
        if not self.is_active(imsi):
            return None
        return self.adds[imsi].profile

    def get_active_subscribers(self) -> list[SubscriberProfile]:
        """Return all active (non-revoked) subscribers sorted deterministically by IMSI."""
        return [
            self.adds[imsi].profile
            for imsi in sorted(self.adds.keys())
            if imsi not in self.revocations
        ]

    def export_state(self) -> dict[str, Any]:
        """Serialize complete CRDT state for anti-entropy gossip or DTN transport."""
        return {
            "node_id": self.node_id,
            "vector_clock": self.vector_clock.to_dict(),
            "adds": {imsi: self.adds[imsi].to_dict() for imsi in sorted(self.adds.keys())},
            "revocations": {
                imsi: self.revocations[imsi].to_dict() for imsi in sorted(self.revocations.keys())
            },
        }

    def canonical_state_digest(self) -> str:
        """Deterministic SHA-256 digest of logical CRDT content (excluding local node_id)."""
        payload = {
            "vector_clock": self.vector_clock.to_dict(),
            "adds": {imsi: self.adds[imsi].to_dict() for imsi in sorted(self.adds.keys())},
            "revocations": {
                imsi: self.revocations[imsi].to_dict() for imsi in sorted(self.revocations.keys())
            },
        }
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def merge_state(self, remote_state: dict[str, Any]) -> MergeReport:
        """Merge a peer's exported CRDT state with fail-closed revocation verification.

        Mathematical guarantees:
        - Commutative: merge(A, B) == merge(B, A)
        - Associative: merge(merge(A, B), C) == merge(A, merge(B, C))
        - Idempotent:  merge(A, A) == A
        - Security:    forged/unsigned revocations are strictly rejected without mutating state.
        - Tombstones:  verified revocations permanently dominate any Add element regardless of timestamp.
        """
        adds_applied = 0
        revocations_applied = 0
        revocations_rejected = 0
        newly_revoked: list[str] = []
        rejected_imsis: list[str] = []

        remote_vc = remote_state.get("vector_clock", {})
        if isinstance(remote_vc, dict):
            self.vector_clock.merge(remote_vc)

        for _imsi, raw_add in remote_state.get("adds", {}).items():
            elem = AddElement.from_dict(raw_add)
            if self._merge_add_element(elem):
                adds_applied += 1

        for _imsi, raw_rev in remote_state.get("revocations", {}).items():
            try:
                rev = SignedRevocation.from_dict(raw_rev)
            except (KeyError, TypeError, ValueError):
                revocations_rejected += 1
                rejected_imsis.append(str(_imsi))
                continue

            if not self.signer.verify(rev):
                revocations_rejected += 1
                rejected_imsis.append(rev.imsi)
                logger.error(
                    "gossip_revocation_rejected",
                    extra={
                        "structured": {
                            "node_id": self.node_id,
                            "imsi": rev.imsi,
                            "key_id": rev.key_id,
                        }
                    },
                )
                continue

            was_revoked = rev.imsi in self.revocations
            if self._merge_revocation(rev):
                revocations_applied += 1
            if not was_revoked:
                newly_revoked.append(rev.imsi)

        return MergeReport(
            adds_applied=adds_applied,
            revocations_applied=revocations_applied,
            revocations_rejected=revocations_rejected,
            newly_revoked_imsis=tuple(sorted(newly_revoked)),
            rejected_imsis=tuple(sorted(rejected_imsis)),
        )

    def merge_from(self, peer: SubscriberCRDTStore) -> MergeReport:
        """Convenience wrapper to merge directly from another SubscriberCRDTStore instance."""
        return self.merge_state(peer.export_state())

    def export_aether_simapp_dict(
        self,
        site_name: str = "tactical-mobile",
        gnb_name: str = "gnb1",
        tac: int = 7,
        plmn_mcc: str = "001",
        plmn_mnc: str = "01",
        webui_addr: str = "webui",
        webui_port: int = 5000,
    ) -> dict[str, Any]:
        """Export active (non-revoked) subscribers into Intel Aether SD-Core `simapp.yaml` schema."""
        active = self.get_active_subscribers()

        subscribers_section: list[dict[str, Any]] = []
        slices_map: dict[tuple[int, str], list[SubscriberProfile]] = {}

        for sub in active:
            subscribers_section.append(
                {
                    "ueId-start": sub.imsi,
                    "ueId-end": sub.imsi,
                    "plmnId": sub.plmn_id,
                    "opc": sub.opc_hex,
                    "op": "",
                    "key": sub.k_hex,
                    "sequenceNumber": sub.sequence_number,
                }
            )
            slices_map.setdefault((sub.slice_sst, sub.slice_sd), []).append(sub)

        device_groups: list[dict[str, Any]] = []
        network_slices: list[dict[str, Any]] = []

        for (sst, sd), members in sorted(slices_map.items()):
            group_name = f"tactical-group-sst{sst}-sd{sd}"
            slice_name = f"slice-sst{sst}-sd{sd}"
            min_arp = min(m.arp_priority for m in members)
            imsis = [m.imsi for m in members]
            msisdns = [
                m.msisdn if m.msisdn.startswith("msisdn-") else f"msisdn-{m.msisdn}"
                for m in members
                if m.msisdn
            ]

            ip_domains: list[dict[str, Any]] = [
                {
                    "dnn": "internet",
                    "dns-primary": "8.8.8.8",
                    "dns-secondary": "8.8.4.4",
                    "mtu": 1400,
                    "ue-ip-pool": "10.45.0.0/16",
                    "ue-dnn-qos": {
                        "dnn-mbr-downlink": 1000,
                        "dnn-mbr-uplink": 1000,
                        "bitrate-unit": "Mbps",
                        "traffic-class": {
                            "name": "tactical-data",
                            "qci": 9,
                            "arp": min_arp,
                            "pdb": 300,
                            "pelr": 6,
                        },
                    },
                },
                {
                    "dnn": "ims",
                    "dns-primary": "10.53.20.10",
                    "dns-secondary": "8.8.8.8",
                    "pcscf-primary": "10.53.20.20",
                    "mtu": 1400,
                    "ue-ip-pool": "10.46.0.0/16",
                    "ue-dnn-qos": {
                        "dnn-mbr-downlink": 1000,
                        "dnn-mbr-uplink": 1000,
                        "bitrate-unit": "Mbps",
                        "traffic-class": {
                            "name": "ims-signaling",
                            "qci": 5,
                            "arp": 1,
                            "pdb": 100,
                            "pelr": 6,
                        },
                    },
                },
            ]

            group_entry: dict[str, Any] = {
                "name": group_name,
                "imsis": imsis,
                "ip-domain-name": f"{site_name}-ipdomain",
                "ip-domains": ip_domains,
                "site-info": site_name,
            }
            if msisdns:
                group_entry["msisdns"] = msisdns
            device_groups.append(group_entry)

            network_slices.append(
                {
                    "name": slice_name,
                    "slice-id": {"sst": str(sst), "sd": sd},
                    "site-device-group": [group_name],
                    "application-filtering-rules": [
                        {
                            "rule-name": "allow-all",
                            "priority": 250,
                            "action": "permit",
                            "endpoint": "0.0.0.0/0",
                            "traffic-class": {"qci": 9, "arp": min_arp},
                        }
                    ],
                    "site-info": {
                        "gNodeBs": [{"name": gnb_name, "tac": int(tac)}],
                        "plmn": {"mcc": plmn_mcc, "mnc": plmn_mnc},
                        "site-name": site_name,
                        "upf": {"upf-name": "upf", "upf-port": 8805},
                    },
                }
            )

        return {
            "info": {
                "version": "1.0.0",
                "description": (
                    f"Aether SD-Core SIMApp tactical CRDT export from {self.node_id} "
                    f"(active={len(active)}, revoked={len(self.revocations)})"
                ),
                "http-version": 1,
            },
            "logger": {"APP": {"debugLevel": "info"}},
            "configuration": {
                "max-workers": 10,
                "sub-provision-endpt": {"addr": webui_addr, "port": int(webui_port)},
                "subscribers": subscribers_section,
                "device-groups": device_groups,
                "network-slices": network_slices,
            },
        }

    def export_aether_simapp_yaml(self, **kwargs: Any) -> str:
        """Export active subscribers as Intel Aether `simapp.yaml` YAML text."""
        return yaml.safe_dump(
            self.export_aether_simapp_dict(**kwargs),
            sort_keys=False,
            default_flow_style=False,
        )

    def export_aether_json(self, **kwargs: Any) -> str:
        """Export active subscribers as Intel Aether provisioning JSON text."""
        return json.dumps(self.export_aether_simapp_dict(**kwargs), indent=2, sort_keys=False)

    def _merge_add_element(self, incoming: AddElement) -> bool:
        """Merge an AddElement using deterministic LWW tie-break ordering."""
        existing = self.adds.get(incoming.profile.imsi)
        if existing is None or incoming.tie_break_key() > existing.tie_break_key():
            self.adds[incoming.profile.imsi] = incoming
            return True
        return False

    def _merge_revocation(self, incoming: SignedRevocation) -> bool:
        """Merge a verified SignedRevocation using deterministic earliest-tombstone order."""
        existing = self.revocations.get(incoming.imsi)
        incoming_key = (incoming.timestamp, incoming.nonce, incoming.signature_hex)
        if existing is None:
            self.revocations[incoming.imsi] = incoming
            return True
        existing_key = (existing.timestamp, existing.nonce, existing.signature_hex)
        if incoming_key < existing_key:
            self.revocations[incoming.imsi] = incoming
            return True
        return False

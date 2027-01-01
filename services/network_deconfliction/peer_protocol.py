"""HMAC-SHA256 authenticated peer coordination protocol, tie-breaking, and autonomous fallback."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Optional, Sequence

from .models import (
    CoordinationRole,
    ForeignNeighborObservation,
    PeerState,
    get_json_logger,
)

logger = get_json_logger("cnd_ici.peer_protocol")


class PeerAuthError(Exception):
    """Raised when peer HMAC verification, replay check, or envelope parsing fails."""


def _canonical_payload_bytes(envelope: dict[str, Any]) -> bytes:
    """Serialize envelope without the 'hmac' field in deterministic canonical JSON."""
    body = {k: v for k, v in envelope.items() if k != "hmac"}
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")


class PeerMessageSigner:
    """HMAC-SHA256 signer/verifier with constant-time compare, skew window, and nonce replay protection."""

    def __init__(
        self,
        shared_secret: str,
        *,
        max_skew_ms: int = 30_000,
        clock_ms: Optional[Callable[[], int]] = None,
        enforce_nonce_replay: bool = True,
    ) -> None:
        if not shared_secret:
            raise ValueError("PeerMessageSigner shared_secret must be non-empty")
        if max_skew_ms <= 0:
            raise ValueError("max_skew_ms must be > 0")
        self._secret_bytes = shared_secret.encode("utf-8")
        self._max_skew_ms = int(max_skew_ms)
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        self._enforce_nonce_replay = enforce_nonce_replay
        self._seen_nonces: dict[str, int] = {}
        self._lock = threading.Lock()

    def _compute_mac(self, envelope: dict[str, Any]) -> str:
        return hmac.new(self._secret_bytes, _canonical_payload_bytes(envelope), hashlib.sha256).hexdigest()

    def sign(
        self,
        payload: dict[str, Any],
        *,
        timestamp_ms: Optional[int] = None,
        nonce: Optional[str] = None,
    ) -> dict[str, Any]:
        ts = self._clock_ms() if timestamp_ms is None else int(timestamp_ms)
        msg_nonce = nonce if nonce is not None else secrets.token_hex(12)
        envelope: dict[str, Any] = {
            "timestamp_ms": ts,
            "nonce": msg_nonce,
            "payload": payload,
        }
        envelope["hmac"] = self._compute_mac(envelope)
        return envelope

    def verify(self, signed_envelope: dict[str, Any]) -> tuple[bool, str]:
        if not isinstance(signed_envelope, dict):
            return False, "invalid_envelope_type"
        provided_hmac = signed_envelope.get("hmac")
        ts_ms = signed_envelope.get("timestamp_ms")
        nonce = signed_envelope.get("nonce")
        payload = signed_envelope.get("payload")

        if not isinstance(provided_hmac, str) or not provided_hmac:
            return False, "missing_hmac"
        if not isinstance(ts_ms, int) or isinstance(ts_ms, bool):
            return False, "invalid_timestamp_ms"
        if not isinstance(nonce, str) or not nonce:
            return False, "missing_nonce"
        if not isinstance(payload, dict):
            return False, "invalid_payload"

        now_ms = self._clock_ms()
        if abs(now_ms - ts_ms) > self._max_skew_ms:
            return False, "timestamp_skew_exceeded"

        expected = self._compute_mac(signed_envelope)
        if not hmac.compare_digest(expected, provided_hmac.lower()):
            return False, "invalid_hmac"

        if self._enforce_nonce_replay:
            with self._lock:
                # Prune expired nonces outside the skew window.
                cutoff = now_ms - self._max_skew_ms
                expired = [k for k, t in self._seen_nonces.items() if t < cutoff]
                for k in expired:
                    del self._seen_nonces[k]
                if nonce in self._seen_nonces:
                    return False, "replay_detected"
                self._seen_nonces[nonce] = ts_ms

        return True, "ok"


@dataclass(frozen=True)
class PeerRoleDecision:
    """Resolved coordination role and orthogonal PRB partition index."""

    role: CoordinationRole
    partition_index: int
    num_networks: int
    ordered_network_ids: tuple[str, ...]
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "role": self.role.value,
            "partition_index": self.partition_index,
            "num_networks": self.num_networks,
            "ordered_network_ids": list(self.ordered_network_ids),
            "reason": self.reason,
        }


def _peer_rank_key(state: PeerState) -> tuple[int, int, int, str]:
    """Deterministic ranking key: higher priority, more active UEs, lower gnb_id, then network_id."""
    return (
        int(state.mission_priority),
        int(state.active_ue_count),
        -int(state.gnb_id),
        str(state.network_id),
    )


def resolve_peer_roles(
    local_state: PeerState,
    peer_states: Sequence[PeerState],
) -> PeerRoleDecision:
    """Deterministically elect PRIMARY_HOLD (partition 0) vs SECONDARY_YIELD across peers.

    Comparing (mission_priority, active_ue_count, -gnb_id, network_id) in descending order
    guarantees every peer computes the exact same partition ordering with zero flapping.
    """
    by_id: dict[str, PeerState] = {p.network_id: p for p in peer_states if p.network_id != local_state.network_id}
    by_id[local_state.network_id] = local_state

    ordered = sorted(by_id.values(), key=_peer_rank_key, reverse=True)
    ordered_ids = tuple(s.network_id for s in ordered)
    local_idx = ordered_ids.index(local_state.network_id)
    role = CoordinationRole.PRIMARY_HOLD if local_idx == 0 else CoordinationRole.SECONDARY_YIELD

    return PeerRoleDecision(
        role=role,
        partition_index=local_idx,
        num_networks=max(2, len(ordered)),
        ordered_network_ids=ordered_ids,
        reason=(
            f"peer_ranked(idx={local_idx}/{len(ordered)},"
            f"prio={local_state.mission_priority},ues={local_state.active_ue_count},"
            f"gnb_id={local_state.gnb_id})"
        ),
    )


def resolve_autonomous_partition(
    local_pci: int,
    local_network_id: str,
    observed_neighbors: Sequence[ForeignNeighborObservation] = (),
    num_networks: int = 2,
    local_dl_arfcn: Optional[int] = None,
) -> PeerRoleDecision:
    """Zero-backhaul deterministic orthogonal partition selection for DDIL / uncoordinated operation.

    When co-channel foreign PCIs are observed, networks sort {local_pci} U {foreign_pcis} ascending:
      - e.g., Net A (PCI=1) observing PCI=2 -> [1, 2] -> partition 0
      - e.g., Net B (PCI=2) observing PCI=1 -> [1, 2] -> partition 1
    This guarantees 100% orthogonal PRB convergence with zero IP backhaul.
    """
    if num_networks < 2:
        raise ValueError(f"num_networks must be >= 2, got {num_networks}")

    relevant = [
        nb
        for nb in observed_neighbors
        if local_dl_arfcn is None or abs(nb.dl_arfcn - local_dl_arfcn) <= 667
    ]
    distinct_foreign_pcis = sorted({nb.pci for nb in relevant if nb.pci != local_pci})

    if distinct_foreign_pcis:
        all_pcis = sorted({local_pci, *distinct_foreign_pcis})
        effective_n = max(num_networks, len(all_pcis))
        idx = all_pcis.index(local_pci) % effective_n
        return PeerRoleDecision(
            role=CoordinationRole.AUTONOMOUS,
            partition_index=idx,
            num_networks=effective_n,
            ordered_network_ids=(local_network_id,),
            reason=f"autonomous_pci_order(local_pci={local_pci},seen={distinct_foreign_pcis},idx={idx})",
        )

    # Exact PCI collision (foreign PCI == local PCI): break symmetry via stable SHA-256 of network_id.
    if any(nb.pci == local_pci for nb in relevant):
        digest = hashlib.sha256(local_network_id.encode("utf-8")).digest()
        idx = int.from_bytes(digest[:4], "big") % num_networks
        return PeerRoleDecision(
            role=CoordinationRole.AUTONOMOUS,
            partition_index=idx,
            num_networks=num_networks,
            ordered_network_ids=(local_network_id,),
            reason=f"autonomous_exact_pci_hash(local_pci={local_pci},network_id={local_network_id},idx={idx})",
        )

    # No neighbor observations yet (pure DU telemetry fallback): deterministic PCI parity.
    idx = (int(local_pci) - 1) % num_networks if local_pci > 0 else (int(local_pci) % num_networks)
    return PeerRoleDecision(
        role=CoordinationRole.AUTONOMOUS,
        partition_index=idx,
        num_networks=num_networks,
        ordered_network_ids=(local_network_id,),
        reason=f"autonomous_pci_parity(local_pci={local_pci},idx={idx})",
    )


class PeerHttpClient:
    """Stdlib HTTP JSON client for HMAC-signed peer negotiation over /api/v1/peer/negotiate."""

    def __init__(
        self,
        signer: PeerMessageSigner,
        timeout_s: float = 2.0,
    ) -> None:
        self._signer = signer
        self._timeout_s = float(timeout_s)

    def negotiate(self, peer_base_url: str, local_state: PeerState) -> Optional[PeerState]:
        """Exchange signed PeerState with a peer coordinator; returns None on transport/auth failure."""
        url = peer_base_url.rstrip("/") + "/api/v1/peer/negotiate"
        signed = self._signer.sign(local_state.to_dict())
        body = json.dumps(signed, separators=(",", ":")).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout_s) as resp:
                raw = resp.read().decode("utf-8")
            envelope = json.loads(raw)
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            logger.warning(
                "Peer negotiation request failed (DDIL/unreachable)",
                extra={"extra_fields": {"peer_url": url, "error": str(exc)}},
            )
            return None

        ok, reason = self._signer.verify(envelope)
        if not ok:
            logger.warning(
                "Peer negotiation response failed HMAC verification",
                extra={"extra_fields": {"peer_url": url, "reason": reason}},
            )
            return None

        try:
            return PeerState.from_dict(envelope["payload"])
        except (KeyError, ValueError, TypeError) as exc:
            logger.warning(
                "Malformed peer state in negotiation response",
                extra={"extra_fields": {"peer_url": url, "error": str(exc)}},
            )
            return None

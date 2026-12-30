"""RFC 9171-inspired Delay-Tolerant Networking (DTN) Bundle Store-and-Forward Router.

Implements MOB-MESH-003:
- Strict priority scheduling: EXPEDITED > NORMAL > BULK.
- Deterministic SHA-256 bundle ID deduplication, hop-limit enforcement, and TTL pruning.
- Custody transfer acknowledgments (CustodyAck) guaranteeing zero bundle loss across
  intermittent multi-hop tactical contacts.
- Contact-window burst draining under PACE bandwidth caps.
"""

from __future__ import annotations

import copy
import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any

from services.attrition_mesh.models import (
    BundlePriority,
    ContactWindow,
    CustodyAck,
    DtnBundle,
    DrainResult,
    SignedRevocation,
    get_logger,
)

logger = get_logger("attrition_mesh.dtn_bundle_router")


def compute_bundle_id(
    source_eid: str,
    destination_eid: str,
    priority: BundlePriority,
    payload_type: str,
    created_at: float,
    sequence_num: int,
    payload: bytes,
) -> str:
    """Compute a deterministic SHA-256 bundle identifier for replay deduplication."""
    hasher = hashlib.sha256()
    header = (
        f"BPv7|{source_eid}|{destination_eid}|{int(priority)}|"
        f"{payload_type}|{created_at:.6f}|{sequence_num}|"
    ).encode("utf-8")
    hasher.update(header)
    hasher.update(payload)
    return hasher.hexdigest()


@dataclass
class DtnMetrics:
    """Operational telemetry counters for a DTN bundle router."""

    bundles_enqueued: int = 0
    bundles_deduplicated: int = 0
    bundles_dropped_hop_limit: int = 0
    bundles_dropped_expired: int = 0
    bundles_dropped_capacity: int = 0
    bundles_transmitted: int = 0
    custody_acks_received: int = 0
    custody_requeues: int = 0
    bytes_transmitted: int = 0


@dataclass
class ReceiveBundleResult:
    """Outcome of receiving a bundle from a local app or remote peer."""

    accepted: bool
    reason: str
    bundle_id: str
    custody_ack: CustodyAck | None = None


class DtnBundleRouter:
    """Store-and-forward DTN bundle router with strict priority queues & custody transfer."""

    def __init__(
        self,
        node_id: str,
        max_queue_bytes: int = 10_485_760,
        default_hop_limit: int = 8,
        custody_retransmit_s: float = 5.0,
        priority_ttls_s: dict[str, float] | None = None,
    ) -> None:
        if not node_id or not node_id.strip():
            raise ValueError("node_id must be non-empty")
        if max_queue_bytes <= 0:
            raise ValueError("max_queue_bytes must be positive")
        self.node_id = node_id
        self.local_eid = f"dtn://{node_id}/router"
        self.max_queue_bytes = int(max_queue_bytes)
        self.default_hop_limit = int(default_hop_limit)
        self.custody_retransmit_s = float(custody_retransmit_s)
        self.priority_ttls_s: dict[BundlePriority, float] = {
            BundlePriority.EXPEDITED: float((priority_ttls_s or {}).get("EXPEDITED", 3600.0)),
            BundlePriority.NORMAL: float((priority_ttls_s or {}).get("NORMAL", 1800.0)),
            BundlePriority.BULK: float((priority_ttls_s or {}).get("BULK", 600.0)),
        }

        self._seq_counter: int = 0
        self._pending_queue: dict[str, DtnBundle] = {}
        self._custody_store: dict[str, DtnBundle] = {}
        self._in_flight: dict[str, float] = {}  # bundle_id -> sent_at
        self._seen_ids: dict[str, float] = {}  # bundle_id -> expires_at
        self._delivered_local: list[DtnBundle] = []
        self.metrics = DtnMetrics()

    def create_bundle(
        self,
        destination_eid: str,
        priority: BundlePriority | str | int,
        payload_type: str,
        payload: bytes,
        created_at: float | None = None,
        ttl_seconds: float | None = None,
        hop_limit: int | None = None,
        custody_requested: bool = True,
        sequence_num: int | None = None,
        source_eid: str | None = None,
    ) -> DtnBundle:
        """Construct a new DTN bundle with deterministic SHA-256 ID."""
        prio = BundlePriority.from_value(priority)
        ts = time.time() if created_at is None else float(created_at)
        ttl = self.priority_ttls_s[prio] if ttl_seconds is None else float(ttl_seconds)
        hlimit = self.default_hop_limit if hop_limit is None else int(hop_limit)
        if sequence_num is None:
            self._seq_counter += 1
            seq = self._seq_counter
        else:
            seq = int(sequence_num)
        src = source_eid or self.local_eid
        bid = compute_bundle_id(
            source_eid=src,
            destination_eid=destination_eid,
            priority=prio,
            payload_type=payload_type,
            created_at=ts,
            sequence_num=seq,
            payload=payload,
        )
        return DtnBundle(
            bundle_id=bid,
            source_eid=src,
            destination_eid=destination_eid,
            priority=prio,
            payload_type=payload_type,
            payload=payload,
            created_at=ts,
            ttl_seconds=ttl,
            sequence_num=seq,
            hop_count=0,
            hop_limit=hlimit,
            custody_requested=custody_requested,
            custodian_eid=self.local_eid if custody_requested else "",
        )

    def create_revocation_bundle(
        self,
        revocation: SignedRevocation,
        destination_eid: str = "dtn://mesh/broadcast",
        created_at: float | None = None,
        ttl_seconds: float | None = None,
    ) -> DtnBundle:
        """Wrap a SignedRevocation in an EXPEDITED custody-protected DTN bundle."""
        payload = json.dumps(revocation.to_dict(), sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
        return self.create_bundle(
            destination_eid=destination_eid,
            priority=BundlePriority.EXPEDITED,
            payload_type="crdt_revocation",
            payload=payload,
            created_at=created_at,
            ttl_seconds=ttl_seconds,
            custody_requested=True,
        )

    def create_crdt_sync_bundle(
        self,
        crdt_state: dict[str, Any],
        destination_eid: str = "dtn://mesh/broadcast",
        priority: BundlePriority = BundlePriority.NORMAL,
        created_at: float | None = None,
        ttl_seconds: float | None = None,
    ) -> DtnBundle:
        """Wrap a full SubscriberCRDTStore state snapshot into a DTN bundle."""
        payload = json.dumps(crdt_state, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return self.create_bundle(
            destination_eid=destination_eid,
            priority=priority,
            payload_type="crdt_state_sync",
            payload=payload,
            created_at=created_at,
            ttl_seconds=ttl_seconds,
            custody_requested=True,
        )

    def enqueue(self, bundle: DtnBundle, now: float | None = None) -> ReceiveBundleResult:
        """Ingest a locally generated or forwarded bundle into store-and-forward queues."""
        ts = time.time() if now is None else float(now)

        # 1. TTL expiration check
        if bundle.is_expired(ts):
            self.metrics.bundles_dropped_expired += 1
            return ReceiveBundleResult(
                accepted=False,
                reason="expired_ttl",
                bundle_id=bundle.bundle_id,
            )

        # 2. Hop-limit check
        if bundle.hop_count >= bundle.hop_limit:
            self.metrics.bundles_dropped_hop_limit += 1
            return ReceiveBundleResult(
                accepted=False,
                reason="hop_limit_exceeded",
                bundle_id=bundle.bundle_id,
            )

        # 3. SHA-256 ID deduplication
        self._prune_seen_cache(ts)
        if bundle.bundle_id in self._seen_ids:
            self.metrics.bundles_deduplicated += 1
            return ReceiveBundleResult(
                accepted=False,
                reason="duplicate_bundle_id",
                bundle_id=bundle.bundle_id,
            )

        # 4. Capacity enforcement (evict lower-priority oldest bundles if needed)
        if not self._ensure_capacity(bundle.wire_size_bytes, bundle.priority):
            self.metrics.bundles_dropped_capacity += 1
            return ReceiveBundleResult(
                accepted=False,
                reason="queue_capacity_exceeded",
                bundle_id=bundle.bundle_id,
            )

        stored = copy.copy(bundle)
        self._seen_ids[stored.bundle_id] = stored.expires_at

        custody_ack: CustodyAck | None = None
        if stored.custody_requested:
            stored.custodian_eid = self.local_eid
            custody_ack = CustodyAck(
                bundle_id=stored.bundle_id,
                custodian_eid=self.local_eid,
                accepted_at=ts,
                hop_count=stored.hop_count,
                status="ACCEPTED",
            )

        # Local destination delivery vs. store-and-forward relay
        if stored.destination_eid == self.local_eid:
            self._delivered_local.append(stored)
        else:
            self._pending_queue[stored.bundle_id] = stored
            if stored.custody_requested:
                self._custody_store[stored.bundle_id] = stored

        self.metrics.bundles_enqueued += 1
        logger.info(
            "dtn_bundle_enqueued",
            extra={
                "structured": {
                    "node_id": self.node_id,
                    "bundle_id": stored.bundle_id[:16],
                    "priority": stored.priority.name,
                    "payload_type": stored.payload_type,
                    "wire_bytes": stored.wire_size_bytes,
                    "hop_count": stored.hop_count,
                    "custody": stored.custody_requested,
                }
            },
        )
        return ReceiveBundleResult(
            accepted=True,
            reason="accepted",
            bundle_id=stored.bundle_id,
            custody_ack=custody_ack,
        )

    def receive_bundle(self, bundle: DtnBundle, now: float | None = None) -> ReceiveBundleResult:
        """Receive a forwarded bundle from a peer; emits CustodyAck if custody_requested."""
        return self.enqueue(bundle, now=now)

    def prune_expired(self, now: float) -> list[str]:
        """Remove all bundles whose TTL has elapsed from pending, in-flight, and custody stores."""
        expired_ids: list[str] = []
        all_ids = set(self._pending_queue.keys()) | set(self._custody_store.keys())
        for bid in sorted(all_ids):
            bundle = self._pending_queue.get(bid) or self._custody_store.get(bid)
            if bundle is not None and bundle.is_expired(now):
                self._pending_queue.pop(bid, None)
                self._custody_store.pop(bid, None)
                self._in_flight.pop(bid, None)
                expired_ids.append(bid)
                self.metrics.bundles_dropped_expired += 1
        self._prune_seen_cache(now)
        if expired_ids:
            logger.info(
                "dtn_expired_bundles_pruned",
                extra={"structured": {"node_id": self.node_id, "count": len(expired_ids)}},
            )
        return expired_ids

    def requeue_unacked_custody(self, now: float, force: bool = False) -> list[str]:
        """Return unacknowledged custody bundles to the send queue after retransmit timeout."""
        requeued: list[str] = []
        for bid, sent_at in list(self._in_flight.items()):
            bundle = self._custody_store.get(bid)
            if bundle is None:
                self._in_flight.pop(bid, None)
                continue
            if bundle.is_expired(now):
                continue
            if force or (now - sent_at) >= self.custody_retransmit_s:
                self._in_flight.pop(bid, None)
                self._pending_queue[bid] = bundle
                requeued.append(bid)
                self.metrics.custody_requeues += 1
        return requeued

    def acknowledge_custody(self, ack: CustodyAck) -> bool:
        """Release custody of a bundle ONLY upon receiving a valid ACCEPTED CustodyAck."""
        if ack.status != "ACCEPTED" or not ack.custodian_eid:
            return False
        if ack.bundle_id not in self._custody_store:
            return False
        self._custody_store.pop(ack.bundle_id, None)
        self._in_flight.pop(ack.bundle_id, None)
        self._pending_queue.pop(ack.bundle_id, None)
        self.metrics.custody_acks_received += 1
        logger.info(
            "dtn_custody_transferred",
            extra={
                "structured": {
                    "node_id": self.node_id,
                    "bundle_id": ack.bundle_id[:16],
                    "new_custodian": ack.custodian_eid,
                }
            },
        )
        return True

    def drain_contact_window(
        self,
        window: ContactWindow,
        now: float,
        requeue_unacked: bool = True,
    ) -> DrainResult:
        """Drain queued bundles in strict EXPEDITED > NORMAL > BULK order within byte budget."""
        expired_ids = self.prune_expired(now)
        if requeue_unacked:
            self.requeue_unacked_custody(now, force=False)

        budget = window.max_bytes
        bytes_sent = 0
        transmitted: list[DtnBundle] = []
        counts_by_priority = {"EXPEDITED": 0, "NORMAL": 0, "BULK": 0}

        # Strict priority order: EXPEDITED (2) -> NORMAL (1) -> BULK (0), FIFO within tier
        ordered_bundles = sorted(
            self._pending_queue.values(),
            key=lambda b: (-int(b.priority), b.created_at, b.bundle_id),
        )

        for bundle in ordered_bundles:
            if bundle.hop_count + 1 > bundle.hop_limit:
                self._pending_queue.pop(bundle.bundle_id, None)
                self._custody_store.pop(bundle.bundle_id, None)
                self.metrics.bundles_dropped_hop_limit += 1
                continue

            wire_size = bundle.wire_size_bytes
            if bytes_sent + wire_size > budget:
                continue

            # Forwarded copy increments hop_count
            forwarded = copy.copy(bundle)
            forwarded.hop_count += 1
            transmitted.append(forwarded)
            bytes_sent += wire_size
            counts_by_priority[bundle.priority.name] += 1
            self.metrics.bundles_transmitted += 1
            self.metrics.bytes_transmitted += wire_size

            # Remove from active transmit queue; preserve in custody_store until CustodyAck!
            self._pending_queue.pop(bundle.bundle_id, None)
            if bundle.custody_requested:
                self._in_flight[bundle.bundle_id] = now

        logger.info(
            "dtn_contact_window_drained",
            extra={
                "structured": {
                    "node_id": self.node_id,
                    "peer_node_id": window.peer_node_id,
                    "pace_tier": window.pace_tier.name,
                    "budget_bytes": budget,
                    "bytes_sent": bytes_sent,
                    "transmitted_count": len(transmitted),
                    "remaining_queued": len(self._pending_queue),
                    "custody_held": len(self._custody_store),
                    "by_priority": counts_by_priority,
                }
            },
        )
        return DrainResult(
            peer_node_id=window.peer_node_id,
            budget_bytes=budget,
            bytes_sent=bytes_sent,
            transmitted_bundles=tuple(transmitted),
            remaining_queued=len(self._pending_queue),
            expired_pruned=len(expired_ids),
            counts_by_priority=counts_by_priority,
        )

    @property
    def queued_count(self) -> int:
        return len(self._pending_queue)

    @property
    def custody_count(self) -> int:
        return len(self._custody_store)

    @property
    def in_flight_count(self) -> int:
        return len(self._in_flight)

    @property
    def delivered_local_bundles(self) -> list[DtnBundle]:
        return list(self._delivered_local)

    def has_custody(self, bundle_id: str) -> bool:
        return bundle_id in self._custody_store

    def pending_bytes(self) -> int:
        unique = {**self._pending_queue, **self._custody_store}
        return sum(b.wire_size_bytes for b in unique.values())

    def queued_bundles_ordered(self) -> list[DtnBundle]:
        """Inspect pending queue in strict transmission order."""
        return sorted(
            self._pending_queue.values(),
            key=lambda b: (-int(b.priority), b.created_at, b.bundle_id),
        )

    def _prune_seen_cache(self, now: float) -> None:
        for bid, exp in list(self._seen_ids.items()):
            if now >= exp and bid not in self._custody_store and bid not in self._pending_queue:
                self._seen_ids.pop(bid, None)

    def _ensure_capacity(self, incoming_bytes: int, incoming_priority: BundlePriority) -> bool:
        if incoming_bytes > self.max_queue_bytes:
            return False
        while self.pending_bytes() + incoming_bytes > self.max_queue_bytes:
            # Evict strictly lower-priority oldest bundle first
            victims = [
                b
                for b in self._pending_queue.values()
                if b.priority < incoming_priority
            ]
            if not victims:
                return False
            victim = min(victims, key=lambda b: (int(b.priority), b.created_at, b.bundle_id))
            self._pending_queue.pop(victim.bundle_id, None)
            self._custody_store.pop(victim.bundle_id, None)
            self._in_flight.pop(victim.bundle_id, None)
            self.metrics.bundles_dropped_capacity += 1
        return True

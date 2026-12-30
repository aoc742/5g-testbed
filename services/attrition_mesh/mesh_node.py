"""Unified Tactical Attrition Mesh Node, Cluster Orchestrator, and CLI.

Composes:
- MOB-MESH-001: LeaderElectionNode + DonorFailoverController
- MOB-MESH-002: SubscriberCRDTStore (LWW-Element-Set + Vector Clock + Signed Revocations)
- MOB-MESH-003: DtnBundleRouter (RFC 9171-inspired priority queues + CustodyAck)
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from services.attrition_mesh.donor_failover import DonorFailoverController
from services.attrition_mesh.dtn_bundle_router import DtnBundleRouter, ReceiveBundleResult
from services.attrition_mesh.leader_election import LeaderElectionNode, run_partition_election
from services.attrition_mesh.models import (
    BundlePriority,
    ContactWindow,
    DonorState,
    DtnBundle,
    DuDescriptor,
    ElectionRole,
    FailoverEvent,
    MeshConfig,
    NodeCapabilities,
    PaceTier,
    SignedRevocation,
    SplitBrainResolution,
    SubscriberProfile,
    get_logger,
)
from services.attrition_mesh.subscriber_crdt import (
    InvalidRevocationSignatureError,
    MergeReport,
    SubscriberCRDTStore,
)

logger = get_logger("attrition_mesh.mesh_node")


class AttritionMeshNode:
    """Single tactical vehicle node hosting election, micro-5GC failover, CRDT, and DTN."""

    def __init__(
        self,
        capabilities: NodeCapabilities,
        config: MeshConfig,
        initial_time: float = 0.0,
    ) -> None:
        self.config = config
        self.election = LeaderElectionNode(
            capabilities=capabilities,
            weights=config.election_weights,
            heartbeat_interval_s=config.heartbeat_interval_s,
            heartbeat_timeout_s=config.heartbeat_timeout_s,
            initial_time=initial_time,
        )
        local_dus = [
            DuDescriptor(
                du_id=du_id,
                host_node_id=capabilities.node_id,
                f1ap_bind_ip=capabilities.cu_cp_ip,
                current_cu_cp_ip=capabilities.cu_cp_ip,
                cell_pci=du_id + 1,
            )
            for du_id in capabilities.du_ids
        ]
        self.local_dus: list[DuDescriptor] = local_dus
        self.failover = DonorFailoverController(
            election=self.election,
            managed_dus=local_dus,
            max_failover_window_s=config.max_failover_window_s,
            plmn_id=config.plmn_id,
            tac=config.tac,
            slice_sst=config.slice_sst,
            slice_sd=config.slice_sd,
        )
        rev_keys = config.revocation_keys or {
            config.default_revocation_key_id: b"tactical-default-revocation-key-32b"
        }
        self.crdt = SubscriberCRDTStore(
            node_id=capabilities.node_id,
            revocation_keys=rev_keys,
            default_key_id=config.default_revocation_key_id,
        )
        self.dtn = DtnBundleRouter(
            node_id=capabilities.node_id,
            max_queue_bytes=config.dtn_max_queue_bytes,
            default_hop_limit=config.dtn_default_hop_limit,
            custody_retransmit_s=config.dtn_custody_retransmit_s,
            priority_ttls_s=config.dtn_priority_ttls_s,
        )

    @property
    def node_id(self) -> str:
        return self.election.node_id

    @property
    def alive(self) -> bool:
        return self.election.alive

    def process_dtn_bundle(self, bundle: DtnBundle, now: float) -> ReceiveBundleResult:
        """Receive a DTN bundle and apply embedded CRDT revocations or state sync fail-closed."""
        if not self.config.dtn_enabled:
            return ReceiveBundleResult(
                accepted=False,
                reason="dtn_disabled_in_config",
                bundle_id=bundle.bundle_id,
                custody_ack=None,
            )
        res = self.dtn.receive_bundle(bundle, now=now)
        if not res.accepted:
            return res

        if not self.config.crdt_enabled:
            return res

        if bundle.payload_type == "crdt_revocation":
            try:
                data = json.loads(bundle.payload.decode("utf-8"))
                rev = SignedRevocation.from_dict(data)
                self.crdt.apply_revocation(rev)
            except (UnicodeDecodeError, json.JSONDecodeError, KeyError, ValueError, InvalidRevocationSignatureError) as exc:
                logger.error(
                    "dtn_revocation_payload_rejected",
                    extra={"structured": {"node_id": self.node_id, "error": str(exc)}},
                )
        elif bundle.payload_type == "crdt_state_sync":
            try:
                state = json.loads(bundle.payload.decode("utf-8"))
                self.crdt.merge_state(state)
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                logger.error(
                    "dtn_crdt_sync_payload_rejected",
                    extra={"structured": {"node_id": self.node_id, "error": str(exc)}},
                )
        return res

    def status_snapshot(self) -> dict[str, Any]:
        """Return structured status telemetry for operators and health checks."""
        return {
            "node_id": self.node_id,
            "alive": self.alive,
            "role": self.election.role.value,
            "term": self.election.current_term,
            "leader_id": self.election.leader_id,
            "score": self.election.score,
            "donor_state": self.failover.donor_state.value,
            "cu_cp_ip": self.election.capabilities.cu_cp_ip,
            "du_cu_cp_targets": {du.du_id: du.current_cu_cp_ip for du in self.local_dus},
            "active_subscribers": len(self.crdt.get_active_subscribers()),
            "revoked_subscribers": len(self.crdt.revocations),
            "dtn_queued": self.dtn.queued_count,
            "dtn_custody": self.dtn.custody_count,
        }


@dataclass(frozen=True)
class PartitionHealReport:
    """Summary returned when partitioned islands reconnect."""

    split_brain_resolutions: tuple[SplitBrainResolution, ...]
    winning_leader_id: str | None
    dtn_bundles_delivered: int
    dtn_custody_acks: int
    crdt_merge_reports: dict[str, MergeReport]


class AttritionMeshCluster:
    """Multi-vehicle mesh coordinator supporting attrition, partitioning, and DTN/CRDT sync."""

    def __init__(self, config: MeshConfig, initial_time: float = 0.0) -> None:
        self.config = config
        self.nodes: dict[str, AttritionMeshNode] = {
            caps.node_id: AttritionMeshNode(caps, config=config, initial_time=initial_time)
            for caps in config.nodes
        }
        # Partition map: list of sets of node_ids that can communicate with each other
        self.partitions: list[set[str]] = [set(self.nodes.keys())] if self.nodes else []
        self.failover_log: list[FailoverEvent] = []

    def get_partition_for(self, node_id: str) -> set[str]:
        for island in self.partitions:
            if node_id in island:
                return island
        return {node_id}

    def set_partitions(self, islands: list[set[str]]) -> None:
        """Split the mesh into disconnected tactical islands (e.g., EW jamming / terrain)."""
        all_ids = set(self.nodes.keys())
        seen: set[str] = set()
        cleaned: list[set[str]] = []
        for island in islands:
            valid = set(island) & all_ids
            if valid & seen:
                raise ValueError("Overlapping nodes across partition islands")
            seen |= valid
            if valid:
                cleaned.append(valid)
        missing = all_ids - seen
        if missing:
            cleaned.append(missing)
        self.partitions = cleaned

    def elect_all_partitions(
        self,
        now: float,
        previous_donor_map: dict[str, str | None] | None = None,
        failure_started_at: float | None = None,
        reason: str = "partition_election",
    ) -> list[FailoverEvent]:
        """Run deterministic election independently in every connected partition."""
        events: list[FailoverEvent] = []
        for island in self.partitions:
            island_nodes = [self.nodes[nid] for nid in sorted(island) if self.nodes[nid].alive]
            if not island_nodes:
                continue
            winner_elec = run_partition_election([n.election for n in island_nodes], now=now)
            if winner_elec is None:
                continue
            winner = self.nodes[winner_elec.node_id]
            surviving_dus = [du for n in island_nodes for du in n.local_dus]
            prev_donor = (previous_donor_map or {}).get(winner.node_id)
            event = winner.failover.promote_to_donor(
                now=now,
                previous_donor_id=prev_donor,
                surviving_dus=surviving_dus,
                failure_started_at=failure_started_at,
                reason=reason,
            )
            # Ensure followers in this island are in STANDBY_MICRO_CORE
            for follower in island_nodes:
                if follower.node_id != winner.node_id:
                    follower.failover.demote_to_standby(
                        now=now,
                        winning_donor_id=winner.node_id,
                        winning_cu_cp_ip=winner.election.capabilities.cu_cp_ip,
                        winning_gnb_id=winner.election.capabilities.gnb_id,
                        local_dus=follower.local_dus,
                    )
            events.append(event)
            self.failover_log.append(event)
        return events

    def send_heartbeats(self, now: float) -> None:
        """Deliver heartbeats from each partition's active leader to reachable peers."""
        for island in self.partitions:
            island_nodes = [self.nodes[nid] for nid in sorted(island) if self.nodes[nid].alive]
            leaders = [n for n in island_nodes if n.election.role == ElectionRole.LEADER]
            for leader in leaders:
                hb = leader.election.create_heartbeat(now)
                if hb is None:
                    continue
                for peer in island_nodes:
                    if peer.node_id != leader.node_id:
                        peer.election.receive_heartbeat(hb, now)

    def destroy_node(self, node_id: str, now: float) -> None:
        """Destroy a vehicle node (kinetic loss / catastrophic EW)."""
        node = self.nodes[node_id]
        node.failover.kill(now)

    def tick(self, now: float) -> list[FailoverEvent]:
        """Advance cluster heartbeats, detect timed-out Donors, and trigger autonomous failover."""
        self.send_heartbeats(now)
        events: list[FailoverEvent] = []
        for island in self.partitions:
            island_nodes = [self.nodes[nid] for nid in sorted(island) if self.nodes[nid].alive]
            if not island_nodes:
                continue
            needs = [n for n in island_nodes if n.election.needs_election(now)]
            if not needs:
                continue
            prev_donors = {n.node_id: n.election.leader_id for n in island_nodes}
            failure_ts_candidates = [
                n.election.last_heartbeat_ts
                for n in needs
                if n.election.leader_id is not None
            ]
            failure_started_at = min(failure_ts_candidates) if failure_ts_candidates else now
            for n in needs:
                n.election.detect_leader_timeout(now)
            winner_elec = run_partition_election([n.election for n in island_nodes], now=now)
            if winner_elec is None:
                continue
            winner = self.nodes[winner_elec.node_id]
            surviving_dus = [du for n in island_nodes for du in n.local_dus]
            event = winner.failover.promote_to_donor(
                now=now,
                previous_donor_id=prev_donors.get(winner.node_id),
                surviving_dus=surviving_dus,
                failure_started_at=failure_started_at,
                reason="heartbeat_timeout_failover",
            )
            for follower in island_nodes:
                if follower.node_id != winner.node_id:
                    follower.failover.demote_to_standby(
                        now=now,
                        winning_donor_id=winner.node_id,
                        winning_cu_cp_ip=winner.election.capabilities.cu_cp_ip,
                        winning_gnb_id=winner.election.capabilities.gnb_id,
                        local_dus=follower.local_dus,
                    )
            events.append(event)
            self.failover_log.append(event)
        return events

    def heal_partitions(
        self,
        now: float,
        pace_tier: PaceTier = PaceTier.CONTINGENCY,
        bandwidth_bps: int = 64_000,
        contact_duration_s: float = 5.0,
        sync_crdt: bool = True,
    ) -> PartitionHealReport:
        """Reconnect all surviving nodes, resolve dual-leader split-brain, drain DTN, sync CRDT."""
        alive_nodes = [n for n in self.nodes.values() if n.alive]
        self.partitions = [set(self.nodes.keys())]

        # 1. Reconcile dual-leader split-brain via leader heartbeat exchange
        leaders = [n for n in alive_nodes if n.election.role == ElectionRole.LEADER]
        resolutions: list[SplitBrainResolution] = []
        heartbeats = [
            (leader, leader.election.create_heartbeat(now))
            for leader in leaders
        ]
        for leader, hb in heartbeats:
            if hb is None:
                continue
            for peer in alive_nodes:
                if peer.node_id != leader.node_id:
                    res = peer.election.receive_heartbeat(hb, now)
                    if res is not None:
                        resolutions.append(res)

        remaining_leaders = [n for n in alive_nodes if n.election.role == ElectionRole.LEADER]
        winner: AttritionMeshNode | None = remaining_leaders[0] if remaining_leaders else None
        if winner is None and alive_nodes:
            winner_elec = run_partition_election([n.election for n in alive_nodes], now=now)
            winner = self.nodes[winner_elec.node_id] if winner_elec else None

        if winner is not None:
            # Promote winner to ACTIVE_DONOR (if >=2 alive) or ISOLATED_MICRO_CORE (if 1 alive)
            surviving_dus = [du for n in alive_nodes for du in n.local_dus]
            if winner.failover.donor_state != (
                DonorState.ISOLATED_MICRO_CORE if len(alive_nodes) <= 1 else DonorState.ACTIVE_DONOR
            ):
                winner.failover.promote_to_donor(
                    now=now,
                    previous_donor_id=None,
                    surviving_dus=surviving_dus,
                    failure_started_at=now,
                    reason="split_brain_reconciled_winner",
                )
            for peer in alive_nodes:
                if peer.node_id != winner.node_id:
                    matching_res = next(
                        (r for r in resolutions if r.local_node_id == peer.node_id and r.stepped_down),
                        None,
                    )
                    peer.failover.demote_to_standby(
                        now=now,
                        winning_donor_id=winner.node_id,
                        winning_cu_cp_ip=winner.election.capabilities.cu_cp_ip,
                        winning_gnb_id=winner.election.capabilities.gnb_id,
                        local_dus=peer.local_dus,
                        resolution=matching_res,
                    )

        # 2. Drain DTN bundles across reconnected peers with CustodyAck feedback
        total_delivered = 0
        total_acks = 0
        for sender in alive_nodes:
            for receiver in alive_nodes:
                if sender.node_id == receiver.node_id:
                    continue
                if sender.dtn.queued_count == 0 and sender.dtn.in_flight_count == 0:
                    break
                window = ContactWindow(
                    peer_node_id=receiver.node_id,
                    pace_tier=pace_tier,
                    bandwidth_bps=bandwidth_bps,
                    duration_seconds=contact_duration_s,
                )
                drain = sender.dtn.drain_contact_window(window, now=now, requeue_unacked=True)
                for bundle in drain.transmitted_bundles:
                    rx = receiver.process_dtn_bundle(bundle, now=now)
                    if rx.accepted:
                        total_delivered += 1
                    if rx.custody_ack is not None:
                        if sender.dtn.acknowledge_custody(rx.custody_ack):
                            total_acks += 1

        # 3. Anti-entropy CRDT gossip convergence across all surviving nodes
        merge_reports: dict[str, MergeReport] = {}
        if sync_crdt and len(alive_nodes) > 1:
            # Two-pass gossip guarantees full transitive convergence across all pairs
            for _ in range(2):
                for src in alive_nodes:
                    src_state = src.crdt.export_state()
                    for dst in alive_nodes:
                        if src.node_id != dst.node_id:
                            merge_reports[f"{src.node_id}->{dst.node_id}"] = dst.crdt.merge_state(
                                src_state
                            )

        return PartitionHealReport(
            split_brain_resolutions=tuple(resolutions),
            winning_leader_id=winner.node_id if winner else None,
            dtn_bundles_delivered=total_delivered,
            dtn_custody_acks=total_acks,
            crdt_merge_reports=merge_reports,
        )


def _run_demo(config: MeshConfig, export_simapp: Path | None) -> dict[str, Any]:
    """Run an end-to-end tactical attrition, CRDT revocation, and DTN re-merge demo."""
    t = 100.0
    cluster = AttritionMeshCluster(config, initial_time=t)

    # Seed baseline tactical USIMs matching workspace testbed (001010123456780..782)
    sample_imsis = ["001010123456780", "001010123456781", "001010123456782"]
    for idx, imsi in enumerate(sample_imsis):
        prof = SubscriberProfile(
            imsi=imsi,
            k_hex="00112233445566778899aabbccddeeff",
            opc_hex="63bfa50ee6523365ff14c1f45f88737d",
            arp_priority=1 if idx == 0 else 6,
            access_identity=1 if idx == 0 else 0,
            slice_sst=config.slice_sst,
            slice_sd=config.slice_sd,
            plmn_id=config.plmn_id,
            msisdn=f"900000000{idx + 1}",
        )
        for node in cluster.nodes.values():
            node.crdt.upsert_subscriber(prof, timestamp=t)

    init_events = cluster.elect_all_partitions(now=t, reason="initial_boot")
    initial_donor = init_events[0].new_donor_id if init_events else None

    # Destroy primary donor and verify <3s failover
    t += 0.5
    if initial_donor:
        cluster.destroy_node(initial_donor, now=t)
    t += config.heartbeat_timeout_s + 0.1
    failover_events = cluster.tick(now=t)
    new_donor = failover_events[0].new_donor_id if failover_events else None

    # Revoke captured handset (.782) on surviving donor and export Aether simapp.yaml
    if new_donor:
        rev = cluster.nodes[new_donor].crdt.revoke_subscriber(
            "001010123456782", reason="captured_in_field", timestamp=t + 1.0
        )
        bundle = cluster.nodes[new_donor].dtn.create_revocation_bundle(rev, created_at=t + 1.0)
        cluster.nodes[new_donor].dtn.enqueue(bundle, now=t + 1.0)
        cluster.heal_partitions(now=t + 2.0)
        if export_simapp is not None:
            export_simapp.parent.mkdir(parents=True, exist_ok=True)
            export_simapp.write_text(
                cluster.nodes[new_donor].crdt.export_aether_simapp_yaml(tac=config.tac),
                encoding="utf-8",
            )

    return {
        "cluster_id": config.cluster_id,
        "initial_donor": initial_donor,
        "post_attrition_donor": new_donor,
        "failover_duration_s": failover_events[0].failover_duration_s if failover_events else None,
        "nodes": {nid: n.status_snapshot() for nid, n in cluster.nodes.items()},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="5G-Testbed Leaderless Attrition Failover Mesh, CRDT & DTN Controller"
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("configs/mobile/attrition_mesh.yml"),
        help="Path to attrition_mesh.yml configuration file",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run tactical attrition failover + revocation + DTN demo scenario",
    )
    parser.add_argument(
        "--export-simapp",
        type=Path,
        default=None,
        help="Optional output path to write synced Intel Aether simapp.yaml",
    )
    args = parser.parse_args(argv)

    config = MeshConfig.from_yaml(args.config)
    if args.demo:
        summary = _run_demo(config, args.export_simapp)
        print(json.dumps(summary, indent=2, sort_keys=True))
        return 0

    cluster = AttritionMeshCluster(config, initial_time=time.monotonic())
    cluster.elect_all_partitions(now=time.monotonic(), reason="cli_startup")
    print(
        json.dumps(
            {
                "cluster_id": config.cluster_id,
                "nodes": {nid: n.status_snapshot() for nid, n in cluster.nodes.items()},
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

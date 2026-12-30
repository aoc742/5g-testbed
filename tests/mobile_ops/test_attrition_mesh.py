"""Comprehensive pytest suite for Workstream 4: Attrition Failover Mesh, CRDT & DTN.

Requirements covered:
- MOB-MESH-001: Leaderless Autonomous Donor/CU-CP Election & Attrition Failover
- MOB-MESH-002: Distributed Offline Subscriber CRDT & HMAC-SHA256 Signed Revocation Gossip
- MOB-MESH-003: RFC 9171-inspired DTN Bundle Store-and-Forward Router
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from services.attrition_mesh import (
    AttritionMeshCluster,
    BundlePriority,
    ContactWindow,
    CustodyAck,
    DonorState,
    DtnBundleRouter,
    ElectionRole,
    InvalidRevocationSignatureError,
    LeaderElectionNode,
    MeshConfig,
    NodeCapabilities,
    PaceTier,
    SignedRevocation,
    SubscriberCRDTStore,
    SubscriberProfile,
    VectorClock,
    compute_bundle_id,
    run_partition_election,
)
from services.attrition_mesh.mesh_node import main as cli_main

REF_CONFIG_PATH = REPO_ROOT / "configs" / "mobile" / "attrition_mesh.yml"

REVOCATION_KEYS: dict[str, bytes] = {
    "tac-rev-k1": b"a4f9c2e81b7d3056e19c4b8f2a6d0e3c7b5a9f1d4e8c2b6a0f3d7e1c9b5a2f8e",
    "tac-rev-k2": b"7c1e9b4a2f6d8035c9e1a7b3d5f20846a9c3e7b1d5f90246e8a1c5b9d3f70124",
}


def _make_three_vehicle_config(
    heartbeat_interval_s: float = 0.4,
    heartbeat_timeout_s: float = 1.5,
) -> MeshConfig:
    return MeshConfig(
        cluster_id="test-convoy-mesh",
        plmn_id="00101",
        tac=7,
        slice_sst=1,
        slice_sd="010203",
        heartbeat_interval_s=heartbeat_interval_s,
        heartbeat_timeout_s=heartbeat_timeout_s,
        max_failover_window_s=3.0,
        nodes=[
            NodeCapabilities(
                node_id="veh-alpha",
                has_satcom_backhaul=True,
                pace_tier=PaceTier.PRIMARY,
                battery_pct=92.0,
                rf_health_score=0.95,
                active_ue_count=5,
                cu_cp_ip="10.53.1.10",
                amf_ip="10.53.1.2",
                gnb_id=411,
                du_ids=(0,),
            ),
            NodeCapabilities(
                node_id="veh-bravo",
                has_satcom_backhaul=False,
                pace_tier=PaceTier.ALTERNATE,
                battery_pct=98.0,
                rf_health_score=0.92,
                active_ue_count=8,
                cu_cp_ip="10.53.1.30",
                amf_ip="10.53.1.32",
                gnb_id=412,
                du_ids=(1,),
            ),
            NodeCapabilities(
                node_id="veh-charlie",
                has_satcom_backhaul=False,
                pace_tier=PaceTier.CONTINGENCY,
                battery_pct=80.0,
                rf_health_score=0.82,
                active_ue_count=2,
                cu_cp_ip="10.53.1.40",
                amf_ip="10.53.1.42",
                gnb_id=413,
                du_ids=(2,),
            ),
        ],
        revocation_keys=dict(REVOCATION_KEYS),
        default_revocation_key_id="tac-rev-k1",
    )


def _make_profile(
    imsi: str,
    arp_priority: int = 6,
    access_identity: int = 0,
    slice_sst: int = 1,
    slice_sd: str = "010203",
    msisdn: str = "",
) -> SubscriberProfile:
    return SubscriberProfile(
        imsi=imsi,
        k_hex="00112233445566778899aabbccddeeff",
        opc_hex="63bfa50ee6523365ff14c1f45f88737d",
        arp_priority=arp_priority,
        access_identity=access_identity,
        slice_sst=slice_sst,
        slice_sd=slice_sd,
        plmn_id="00101",
        msisdn=msisdn,
    )


# =============================================================================
# MOB-MESH-001: Leaderless Autonomous Donor/CU-CP Election & Attrition Failover
# =============================================================================


class TestMobMesh001LeaderElectionAndAttrition:
    """Tests for MOB-MESH-001 (leader election, <3s failover, cascading attrition, split-brain)."""

    def test_initial_election_prefers_satcom_backed_node(self) -> None:
        """MOB-MESH-001: Initial election selects SATCOM-backed vehicle despite peer higher battery/UEs."""
        cfg = _make_three_vehicle_config()
        cluster = AttritionMeshCluster(cfg, initial_time=10.0)

        events = cluster.elect_all_partitions(now=10.0, reason="initial_boot")
        assert len(events) == 1
        assert events[0].new_donor_id == "veh-alpha"
        assert events[0].new_state == DonorState.ACTIVE_DONOR

        alpha = cluster.nodes["veh-alpha"]
        bravo = cluster.nodes["veh-bravo"]
        charlie = cluster.nodes["veh-charlie"]

        assert alpha.election.role == ElectionRole.LEADER
        assert alpha.failover.donor_state == DonorState.ACTIVE_DONOR
        assert bravo.election.role == ElectionRole.FOLLOWER
        assert bravo.election.leader_id == "veh-alpha"
        assert bravo.failover.donor_state == DonorState.STANDBY_MICRO_CORE
        assert charlie.election.role == ElectionRole.FOLLOWER
        assert charlie.election.leader_id == "veh-alpha"

        # All DUs are parented to veh-alpha's CU-CP IP (10.53.1.10)
        assert bravo.local_dus[0].current_cu_cp_ip == "10.53.1.10"
        assert charlie.local_dus[0].current_cu_cp_ip == "10.53.1.10"

    def test_primary_donor_destruction_failover_under_3s_and_du_reparenting(self) -> None:
        """MOB-MESH-001: Destroying primary Donor promotes best survivor in <3s & re-parents DUs."""
        cfg = _make_three_vehicle_config(heartbeat_interval_s=0.4, heartbeat_timeout_s=1.5)
        cluster = AttritionMeshCluster(cfg, initial_time=100.0)
        cluster.elect_all_partitions(now=100.0, reason="initial_boot")
        cluster.send_heartbeats(now=100.4)

        # Primary Donor veh-alpha is destroyed at t=100.5
        cluster.destroy_node("veh-alpha", now=100.5)
        assert not cluster.nodes["veh-alpha"].alive
        assert cluster.nodes["veh-alpha"].failover.donor_state == DonorState.DECOMMISSIONED

        # Before timeout (t=101.4, elapsed 1.0s <= 1.5s), no failover yet
        assert cluster.tick(now=101.4) == []

        # After heartbeat timeout (t=102.0, elapsed 1.6s > 1.5s and < 3.0s SLA)
        failover_events = cluster.tick(now=102.0)
        assert len(failover_events) == 1
        ev = failover_events[0]
        assert ev.previous_donor_id == "veh-alpha"
        assert ev.new_donor_id == "veh-bravo"
        assert ev.new_state == DonorState.ACTIVE_DONOR
        assert ev.failover_duration_s < 3.0
        assert ev.alive_node_count == 2
        assert not ev.autonomous_last_stand

        # Verify OCUDU DU F1 re-parenting actions generated for surviving DUs
        assert len(ev.reparent_actions) == 2
        for action in ev.reparent_actions:
            assert action.old_cu_cp_ip == "10.53.1.10"
            assert action.new_cu_cp_ip == "10.53.1.30"
            assert action.new_donor_node_id == "veh-bravo"
            assert action.new_gnb_id == 412
            assert action.f1ap_port == 38472
            assert action.ocudu_config_patch["f1ap"]["cu_cp_addr"] == "10.53.1.30"

        assert cluster.nodes["veh-bravo"].local_dus[0].current_cu_cp_ip == "10.53.1.30"
        assert cluster.nodes["veh-charlie"].local_dus[0].current_cu_cp_ip == "10.53.1.30"

    def test_realtime_failover_completes_well_under_3_seconds(self) -> None:
        """MOB-MESH-001: Real wall-clock failover with short timeout completes well under 3s."""
        cfg = _make_three_vehicle_config(heartbeat_interval_s=0.05, heartbeat_timeout_s=0.2)
        t0 = time.monotonic()
        cluster = AttritionMeshCluster(cfg, initial_time=t0)
        cluster.elect_all_partitions(now=t0, reason="realtime_boot")

        kill_time = time.monotonic()
        cluster.destroy_node("veh-alpha", now=kill_time)

        # Poll real clock until failover fires
        events = []
        deadline = kill_time + 2.5
        while time.monotonic() < deadline and not events:
            time.sleep(0.03)
            events = cluster.tick(now=time.monotonic())

        elapsed = time.monotonic() - kill_time
        assert len(events) == 1
        assert events[0].new_donor_id == "veh-bravo"
        assert elapsed < 3.0
        assert events[0].failover_duration_s < 3.0

    def test_cascading_attrition_3_to_2_to_1_last_man_standing(self) -> None:
        """MOB-MESH-001: Cascading 3 -> 2 -> 1 attrition keeps final vehicle autonomous micro-core."""
        cfg = _make_three_vehicle_config()
        cluster = AttritionMeshCluster(cfg, initial_time=0.0)
        cluster.elect_all_partitions(now=0.0)
        assert cluster.nodes["veh-alpha"].failover.donor_state == DonorState.ACTIVE_DONOR

        # Loss 1: destroy veh-alpha -> 2 survivors -> veh-bravo promoted
        cluster.destroy_node("veh-alpha", now=0.5)
        ev1 = cluster.tick(now=2.1)
        assert len(ev1) == 1
        assert ev1[0].new_donor_id == "veh-bravo"
        assert ev1[0].alive_node_count == 2
        assert ev1[0].new_state == DonorState.ACTIVE_DONOR
        assert cluster.nodes["veh-bravo"].failover.is_operational_micro_core

        # Loss 2: destroy veh-bravo -> 1 survivor -> veh-charlie autonomous last-man-standing
        cluster.destroy_node("veh-bravo", now=2.5)
        ev2 = cluster.tick(now=4.2)
        assert len(ev2) == 1
        assert ev2[0].new_donor_id == "veh-charlie"
        assert ev2[0].alive_node_count == 1
        assert ev2[0].autonomous_last_stand is True
        assert ev2[0].new_state == DonorState.ISOLATED_MICRO_CORE
        assert ev2[0].failover_duration_s < 3.0

        charlie = cluster.nodes["veh-charlie"]
        assert charlie.election.role == ElectionRole.LEADER
        assert charlie.failover.is_operational_micro_core
        assert charlie.local_dus[0].current_cu_cp_ip == "10.53.1.40"
        assert charlie.failover.last_activation is not None
        assert charlie.failover.last_activation.autonomous_mode is True

    def test_split_brain_dual_leader_equal_term_reconciles_by_weight(self) -> None:
        """MOB-MESH-001: Equal-term dual leaders step down lower-weight leader deterministically."""
        cfg = _make_three_vehicle_config()
        cluster = AttritionMeshCluster(cfg, initial_time=10.0)

        # Split into Island A {veh-alpha (SATCOM)} and Island B {veh-bravo, veh-charlie}
        cluster.set_partitions([{"veh-alpha"}, {"veh-bravo", "veh-charlie"}])
        events = cluster.elect_all_partitions(now=10.0, reason="partitioned_boot")
        assert len(events) == 2

        # Both islands now have term=1 leaders (dual-leader split-brain!)
        assert cluster.nodes["veh-alpha"].election.role == ElectionRole.LEADER
        assert cluster.nodes["veh-bravo"].election.role == ElectionRole.LEADER
        assert cluster.nodes["veh-alpha"].election.current_term == 1
        assert cluster.nodes["veh-bravo"].election.current_term == 1

        # Partition heals -> veh-alpha (higher SATCOM weight) wins; veh-bravo steps down cleanly
        report = cluster.heal_partitions(now=15.0)
        assert report.winning_leader_id == "veh-alpha"
        assert len(report.split_brain_resolutions) == 2

        bravo_res = next(
            r for r in report.split_brain_resolutions if r.local_node_id == "veh-bravo"
        )
        assert bravo_res.stepped_down is True
        assert bravo_res.winner_id == "veh-alpha"
        assert bravo_res.reason == "remote_higher_weight"

        leaders = [n.node_id for n in cluster.nodes.values() if n.election.role == ElectionRole.LEADER]
        assert leaders == ["veh-alpha"]
        assert cluster.nodes["veh-bravo"].failover.donor_state == DonorState.STANDBY_MICRO_CORE
        assert cluster.nodes["veh-bravo"].local_dus[0].current_cu_cp_ip == "10.53.1.10"
        assert cluster.nodes["veh-charlie"].local_dus[0].current_cu_cp_ip == "10.53.1.10"

    def test_split_brain_dual_leader_higher_term_wins_and_lower_term_steps_down(self) -> None:
        """MOB-MESH-001: Higher-term leader dominates lower-term leader during split-brain merge."""
        cfg = _make_three_vehicle_config()
        cluster = AttritionMeshCluster(cfg, initial_time=10.0)
        cluster.set_partitions([{"veh-alpha"}, {"veh-bravo", "veh-charlie"}])
        cluster.elect_all_partitions(now=10.0)

        # Island B experiences an extra term bump (term=3 > Island A term=1)
        cluster.nodes["veh-bravo"].election.current_term = 3
        cluster.nodes["veh-charlie"].election.current_term = 3

        report = cluster.heal_partitions(now=20.0)
        assert report.winning_leader_id == "veh-bravo"
        alpha_res = next(
            r for r in report.split_brain_resolutions if r.local_node_id == "veh-alpha"
        )
        assert alpha_res.stepped_down is True
        assert alpha_res.reason == "remote_higher_term"
        assert cluster.nodes["veh-alpha"].election.role == ElectionRole.FOLLOWER
        assert cluster.nodes["veh-alpha"].election.current_term == 3
        assert cluster.nodes["veh-alpha"].failover.donor_state == DonorState.STANDBY_MICRO_CORE
        assert cluster.nodes["veh-alpha"].local_dus[0].current_cu_cp_ip == "10.53.1.30"

    def test_dead_node_cannot_win_election_and_yaml_config_loads(self) -> None:
        """MOB-MESH-001: Dead nodes score -1.0 and cannot win; reference YAML loads cleanly."""
        cfg = MeshConfig.from_yaml(REF_CONFIG_PATH)
        assert cfg.cluster_id == "tactical-convoy-alpha-01"
        assert cfg.plmn_id == "00101"
        assert cfg.slice_sd == "010203"
        assert len(cfg.nodes) == 3

        dead_satcom = NodeCapabilities(
            node_id="dead-alpha",
            has_satcom_backhaul=True,
            pace_tier=PaceTier.PRIMARY,
            battery_pct=100.0,
            rf_health_score=1.0,
            alive=False,
        )
        alive_charlie = NodeCapabilities(
            node_id="alive-charlie",
            has_satcom_backhaul=False,
            pace_tier=PaceTier.EMERGENCY,
            battery_pct=15.0,
            rf_health_score=0.3,
            alive=True,
        )
        assert dead_satcom.compute_score() == -1.0
        n1 = LeaderElectionNode(dead_satcom, initial_time=0.0)
        n2 = LeaderElectionNode(alive_charlie, initial_time=0.0)
        winner = run_partition_election([n1, n2], now=0.0)
        assert winner is not None
        assert winner.node_id == "alive-charlie"

    def test_spoofed_candidate_score_in_proposal_is_ignored(self) -> None:
        """MOB-MESH-001: Voters recompute scores from NodeCapabilities, blocking inflated scores."""
        from services.attrition_mesh import ElectionProposal

        alpha_caps = NodeCapabilities(
            node_id="veh-alpha",
            has_satcom_backhaul=True,
            pace_tier=PaceTier.PRIMARY,
            battery_pct=90.0,
            rf_health_score=0.95,
        )
        rogue_caps = NodeCapabilities(
            node_id="veh-rogue",
            has_satcom_backhaul=False,
            pace_tier=PaceTier.EMERGENCY,
            battery_pct=20.0,
            rf_health_score=0.2,
        )
        voter = LeaderElectionNode(alpha_caps, initial_time=0.0)
        spoofed = ElectionProposal(
            term=1,
            candidate_id="veh-rogue",
            candidate_score=9999.0,  # Inflated claim!
            timestamp=1.0,
            capabilities=rogue_caps,
        )
        vote = voter.handle_proposal(spoofed, now=1.0)
        assert vote.granted is False
        assert "lower_than_best_known" in vote.reason


# =============================================================================
# MOB-MESH-002: Distributed Offline Subscriber CRDT & Signed Revocation Gossip
# =============================================================================


class TestMobMesh002SubscriberCrdtAndRevocation:
    """Tests for MOB-MESH-002 (CRDT laws, HMAC fail-closed revocations, split-brain, Aether export)."""

    def test_crdt_semilattice_commutativity_associativity_idempotency(self) -> None:
        """MOB-MESH-002: 3-node offline subscriber CRDT satisfies commutative/associative/idempotent laws."""
        store_a = SubscriberCRDTStore("veh-alpha", REVOCATION_KEYS)
        store_b = SubscriberCRDTStore("veh-bravo", REVOCATION_KEYS)
        store_c = SubscriberCRDTStore("veh-charlie", REVOCATION_KEYS)

        # Offline writes across 3 disconnected vehicles, including concurrent same-timestamp conflict
        store_a.upsert_subscriber(_make_profile("001010123456780", arp_priority=1), timestamp=100.0)
        store_a.upsert_subscriber(_make_profile("001010123456785", arp_priority=3), timestamp=200.0)

        store_b.upsert_subscriber(_make_profile("001010123456781", arp_priority=4), timestamp=110.0)
        # Same timestamp=200.0 concurrent write to .785 on veh-bravo!
        store_b.upsert_subscriber(_make_profile("001010123456785", arp_priority=2), timestamp=200.0)

        store_c.upsert_subscriber(_make_profile("001010123456782", arp_priority=6), timestamp=120.0)
        store_c.revoke_subscriber(
            "001010123456789",
            reason="lost_usim",
            timestamp=130.0,
            nonce="fixed-nonce-001",
        )

        # Commutativity: merge(A, B) == merge(B, A)
        ab = SubscriberCRDTStore("tmp-ab", REVOCATION_KEYS)
        ab.merge_from(store_a)
        ab.merge_from(store_b)

        ba = SubscriberCRDTStore("tmp-ba", REVOCATION_KEYS)
        ba.merge_from(store_b)
        ba.merge_from(store_a)
        assert ab.canonical_state_digest() == ba.canonical_state_digest()

        # Associativity: merge(merge(A, B), C) == merge(A, merge(B, C))
        ab_c = SubscriberCRDTStore("tmp-ab-c", REVOCATION_KEYS)
        ab_c.merge_from(ab)
        ab_c.merge_from(store_c)

        bc = SubscriberCRDTStore("tmp-bc", REVOCATION_KEYS)
        bc.merge_from(store_b)
        bc.merge_from(store_c)

        a_bc = SubscriberCRDTStore("tmp-a-bc", REVOCATION_KEYS)
        a_bc.merge_from(store_a)
        a_bc.merge_from(bc)
        assert ab_c.canonical_state_digest() == a_bc.canonical_state_digest()

        # Idempotency: merge(X, X) == X
        before_digest = ab_c.canonical_state_digest()
        ab_c.merge_from(ab_c)
        assert ab_c.canonical_state_digest() == before_digest

        # Vector clock tracked causality across all 3 origins
        assert ab_c.vector_clock.clocks["veh-alpha"] == 2
        assert ab_c.vector_clock.clocks["veh-bravo"] == 2
        assert ab_c.vector_clock.clocks["veh-charlie"] == 2
        assert VectorClock({"a": 2, "b": 1}).dominates({"a": 1, "b": 1})
        assert VectorClock({"a": 2, "b": 0}).concurrent_with({"a": 0, "b": 2})

        # Active subscriber set includes all 4 non-revoked IMSIs
        active_imsis = [s.imsi for s in ab_c.get_active_subscribers()]
        assert active_imsis == [
            "001010123456780",
            "001010123456781",
            "001010123456782",
            "001010123456785",
        ]

    def test_forged_unsigned_and_tampered_revocations_rejected_fail_closed(self) -> None:
        """MOB-MESH-002: Unsigned, forged, tampered, or unknown-key revocations are rejected fail-closed."""
        store = SubscriberCRDTStore("veh-alpha", REVOCATION_KEYS)
        imsi = "001010123456780"
        store.upsert_subscriber(_make_profile(imsi), timestamp=100.0)

        # 1. Unsigned revocation
        unsigned = SignedRevocation(
            imsi=imsi,
            revoked_by="attacker",
            reason="forged",
            timestamp=101.0,
            nonce="n1",
            key_id="tac-rev-k1",
            signature_hex="",
        )
        with pytest.raises(InvalidRevocationSignatureError):
            store.apply_revocation(unsigned)

        # 2. Forged signature signed with attacker key
        rogue_store = SubscriberCRDTStore("rogue", {"tac-rev-k1": b"wrong-secret-key"})
        forged = rogue_store.signer.sign(imsi, "rogue", "forged_dos", timestamp=102.0)
        with pytest.raises(InvalidRevocationSignatureError):
            store.apply_revocation(forged)

        # 3. Valid signature then tampered IMSI/reason
        valid = store.signer.sign("001010123456781", "veh-alpha", "lost", timestamp=103.0)
        tampered = SignedRevocation(
            imsi=imsi,  # changed target IMSI!
            revoked_by=valid.revoked_by,
            reason=valid.reason,
            timestamp=valid.timestamp,
            nonce=valid.nonce,
            key_id=valid.key_id,
            signature_hex=valid.signature_hex,
        )
        with pytest.raises(InvalidRevocationSignatureError):
            store.apply_revocation(tampered)

        # 4. Unknown key_id
        unknown_key_rev = SignedRevocation(
            imsi=imsi,
            revoked_by="veh-alpha",
            reason="unknown_key",
            timestamp=104.0,
            nonce="n4",
            key_id="nonexistent-key",
            signature_hex="deadbeef" * 8,
        )
        with pytest.raises(InvalidRevocationSignatureError):
            store.apply_revocation(unknown_key_rev)

        # 5. Poisoned remote gossip payload with forged revocation is rejected on merge
        poisoned_state = {
            "node_id": "rogue",
            "vector_clock": {"rogue": 1},
            "adds": {},
            "revocations": {imsi: forged.to_dict()},
        }
        report = store.merge_state(poisoned_state)
        assert report.revocations_rejected == 1
        assert report.rejected_imsis == (imsi,)
        assert report.revocations_applied == 0

        # Subscriber remains strictly active!
        assert store.is_active(imsi) is True
        assert store.is_revoked(imsi) is False

    def test_split_brain_revocation_strictly_wins_over_newer_add(self) -> None:
        """MOB-MESH-002: Island A revokes captured IMSI at t=200; Island B updates it at t=900 -> revoked wins."""
        captured_imsi = "001010123456782"
        island_a = SubscriberCRDTStore("veh-alpha", REVOCATION_KEYS)
        island_b = SubscriberCRDTStore("veh-bravo", REVOCATION_KEYS)

        # Both islands start with the same unit subscriber
        initial_prof = _make_profile(captured_imsi, arp_priority=6)
        island_a.upsert_subscriber(initial_prof, timestamp=100.0)
        island_b.upsert_subscriber(initial_prof, timestamp=100.0)

        # Partition occurs!
        # Island A revokes captured handset at t=200
        island_a.revoke_subscriber(captured_imsi, reason="handset_captured", timestamp=200.0)
        assert not island_a.is_active(captured_imsi)

        # Disconnected Island B updates the SAME handset at a MUCH LATER timestamp t=900
        island_b.upsert_subscriber(_make_profile(captured_imsi, arp_priority=1), timestamp=900.0)
        assert island_b.is_active(captured_imsi)

        # Merge in BOTH directions (A->B and B->A)
        rep_b = island_b.merge_from(island_a)
        rep_a = island_a.merge_from(island_b)

        assert captured_imsi in rep_b.newly_revoked_imsis
        assert rep_a.revocations_rejected == 0
        assert rep_b.revocations_rejected == 0

        # Revocation strictly wins on ALL nodes regardless of newer Add timestamp!
        assert island_a.is_revoked(captured_imsi) is True
        assert island_b.is_revoked(captured_imsi) is True
        assert island_a.is_active(captured_imsi) is False
        assert island_b.is_active(captured_imsi) is False
        assert island_a.get_active_subscriber(captured_imsi) is None
        assert island_b.get_active_subscriber(captured_imsi) is None

        # Even attempting a subsequent local re-add cannot resurrect a revoked IMSI
        island_b.upsert_subscriber(_make_profile(captured_imsi, arp_priority=1), timestamp=1500.0)
        assert island_b.is_active(captured_imsi) is False

    def test_aether_simapp_yaml_and_json_export_format_valid(self) -> None:
        """MOB-MESH-002: Synced active subscriber set exports cleanly to Intel Aether simapp.yaml & JSON."""
        store = SubscriberCRDTStore("veh-alpha", REVOCATION_KEYS)
        store.upsert_subscriber(
            _make_profile("001010123456780", arp_priority=1, access_identity=1, msisdn="9000000001"),
            timestamp=10.0,
        )
        store.upsert_subscriber(
            _make_profile("001010123456781", arp_priority=5, access_identity=0, msisdn="9000000002"),
            timestamp=11.0,
        )
        store.upsert_subscriber(
            _make_profile("001010123456782", arp_priority=6, access_identity=0, msisdn="9000000003"),
            timestamp=12.0,
        )
        store.revoke_subscriber("001010123456782", reason="compromised", timestamp=15.0)

        simapp_yaml = store.export_aether_simapp_yaml(site_name="tactical-alpha", tac=7)
        simapp_json = store.export_aether_json(site_name="tactical-alpha", tac=7)

        parsed_yaml = yaml.safe_load(simapp_yaml)
        parsed_json = json.loads(simapp_json)
        assert parsed_yaml == parsed_json

        cfg = parsed_yaml["configuration"]
        subs = cfg["subscribers"]
        assert [s["ueId-start"] for s in subs] == ["001010123456780", "001010123456781"]
        assert all(s["plmnId"] == "00101" for s in subs)
        assert all(s["key"] == "00112233445566778899aabbccddeeff" for s in subs)
        assert all(s["opc"] == "63bfa50ee6523365ff14c1f45f88737d" for s in subs)

        # Revoked .782 must NOT appear in subscribers or device-groups
        groups = cfg["device-groups"]
        assert len(groups) == 1
        assert groups[0]["imsis"] == ["001010123456780", "001010123456781"]
        assert "001010123456782" not in groups[0]["imsis"]
        assert groups[0]["msisdns"] == ["msisdn-9000000001", "msisdn-9000000002"]

        slices = cfg["network-slices"]
        assert len(slices) == 1
        assert slices[0]["slice-id"] == {"sst": "1", "sd": "010203"}
        assert slices[0]["site-info"]["gNodeBs"][0]["tac"] == 7

    def test_key_rotation_and_subscriber_profile_validation(self) -> None:
        """MOB-MESH-002: Supports rotated HMAC key_id and rejects malformed USIM parameters."""
        store_a = SubscriberCRDTStore("veh-alpha", REVOCATION_KEYS, default_key_id="tac-rev-k2")
        store_b = SubscriberCRDTStore("veh-bravo", REVOCATION_KEYS, default_key_id="tac-rev-k1")

        imsi = "001010123456784"
        store_b.upsert_subscriber(_make_profile(imsi), timestamp=10.0)
        rev_k2 = store_a.revoke_subscriber(imsi, reason="key_rotated_revoke", timestamp=20.0)
        assert rev_k2.key_id == "tac-rev-k2"

        report = store_b.merge_from(store_a)
        assert report.revocations_rejected == 0
        assert store_b.is_revoked(imsi) is True

        with pytest.raises(ValueError, match="IMSI"):
            _make_profile("12345")
        with pytest.raises(ValueError, match="ARP"):
            _make_profile("001010123456785", arp_priority=99)
        with pytest.raises(ValueError, match="slice_sd"):
            _make_profile("001010123456785", slice_sd="XYZ")


# =============================================================================
# MOB-MESH-003: DTN Bundle Store-and-Forward Router
# =============================================================================


class TestMobMesh003DtnBundleRouter:
    """Tests for MOB-MESH-003 (store-and-forward, TTL pruning, dedup, priority drain, CustodyAck)."""

    def test_store_during_outage_ttl_expiration_and_deduplication(self) -> None:
        """MOB-MESH-003: Stores bundles during 100% outage, prunes expired TTL, deduplicates replays."""
        router = DtnBundleRouter("veh-alpha", default_hop_limit=4)

        b_exp = router.create_bundle(
            destination_eid="dtn://veh-bravo/c2",
            priority=BundlePriority.EXPEDITED,
            payload_type="revocation",
            payload=b"revoke:001010123456782",
            created_at=100.0,
            ttl_seconds=300.0,
            sequence_num=1,
        )
        b_stale = router.create_bundle(
            destination_eid="dtn://veh-bravo/c2",
            priority=BundlePriority.BULK,
            payload_type="isr_clip",
            payload=b"x" * 200,
            created_at=100.0,
            ttl_seconds=10.0,
            sequence_num=2,
        )

        # Store during 100% outage
        r1 = router.enqueue(b_exp, now=100.0)
        r2 = router.enqueue(b_stale, now=100.0)
        assert r1.accepted is True
        assert r2.accepted is True
        assert router.queued_count == 2

        # Replay exact duplicate SHA-256 bundle ID -> deduplicated
        b_exp_replay = router.create_bundle(
            destination_eid="dtn://veh-bravo/c2",
            priority=BundlePriority.EXPEDITED,
            payload_type="revocation",
            payload=b"revoke:001010123456782",
            created_at=100.0,
            ttl_seconds=300.0,
            sequence_num=1,
        )
        assert b_exp_replay.bundle_id == b_exp.bundle_id
        assert b_exp_replay.bundle_id == compute_bundle_id(
            source_eid=router.local_eid,
            destination_eid="dtn://veh-bravo/c2",
            priority=BundlePriority.EXPEDITED,
            payload_type="revocation",
            created_at=100.0,
            sequence_num=1,
            payload=b"revoke:001010123456782",
        )
        dup_res = router.enqueue(b_exp_replay, now=105.0)
        assert dup_res.accepted is False
        assert dup_res.reason == "duplicate_bundle_id"
        assert router.metrics.bundles_deduplicated == 1

        # Hop limit exceeded -> rejected
        b_hop = router.create_bundle(
            destination_eid="dtn://veh-bravo/c2",
            priority=BundlePriority.NORMAL,
            payload_type="cot_track",
            payload=b"cot",
            created_at=105.0,
            ttl_seconds=60.0,
            hop_limit=2,
        )
        b_hop.hop_count = 2
        hop_res = router.enqueue(b_hop, now=105.0)
        assert hop_res.accepted is False
        assert hop_res.reason == "hop_limit_exceeded"
        assert router.metrics.bundles_dropped_hop_limit == 1

        # Advance clock past b_stale TTL (110.0) -> stale pruned, expedited preserved
        pruned = router.prune_expired(now=115.0)
        assert pruned == [b_stale.bundle_id]
        assert router.queued_count == 1
        assert router.has_custody(b_exp.bundle_id) is True
        assert router.has_custody(b_stale.bundle_id) is False

    def test_narrowband_contact_window_drains_expedited_before_normal_and_bulk(self) -> None:
        """MOB-MESH-003: Narrowband PACE link strictly drains EXPEDITED > NORMAL > BULK within byte cap."""
        router = DtnBundleRouter("veh-alpha")

        # Enqueue in reverse priority order (BULK first, then NORMAL, then EXPEDITED)
        bulk_1 = router.create_bundle(
            "dtn://veh-bravo/c2", BundlePriority.BULK, "isr_clip", b"B" * 400, created_at=10.0
        )
        bulk_2 = router.create_bundle(
            "dtn://veh-bravo/c2", BundlePriority.BULK, "logs", b"L" * 400, created_at=11.0
        )
        norm_1 = router.create_bundle(
            "dtn://veh-bravo/c2", BundlePriority.NORMAL, "cot_track", b"C" * 300, created_at=12.0
        )
        norm_2 = router.create_bundle(
            "dtn://veh-bravo/c2", BundlePriority.NORMAL, "c2_chat", b"M" * 300, created_at=13.0
        )
        exp_1 = router.create_bundle(
            "dtn://veh-bravo/c2", BundlePriority.EXPEDITED, "revocation", b"R" * 200, created_at=14.0
        )
        exp_2 = router.create_bundle(
            "dtn://veh-bravo/c2", BundlePriority.EXPEDITED, "fires_alert", b"F" * 200, created_at=15.0
        )
        for b in (bulk_1, bulk_2, norm_1, norm_2, exp_1, exp_2):
            assert router.enqueue(b, now=20.0).accepted

        # Emergency narrowband contact window: 9.6 kbps for 0.8s -> 960 bytes budget
        # Wire sizes: exp_1=264, exp_2=264 (sum=528), norm_1=364 (sum=892 <= 960), norm_2=364 (would exceed)
        window = ContactWindow(
            peer_node_id="veh-bravo",
            pace_tier=PaceTier.EMERGENCY,
            bandwidth_bps=9600,
            duration_seconds=0.8,
        )
        assert window.max_bytes == 960

        drain = router.drain_contact_window(window, now=25.0)
        assert drain.bytes_sent <= window.max_bytes
        assert [b.bundle_id for b in drain.transmitted_bundles] == [
            exp_1.bundle_id,
            exp_2.bundle_id,
            norm_1.bundle_id,
        ]
        assert drain.counts_by_priority == {"EXPEDITED": 2, "NORMAL": 1, "BULK": 0}
        assert drain.remaining_queued == 3
        assert all(b.hop_count == 1 for b in drain.transmitted_bundles)

    def test_custody_transfer_persists_until_valid_custody_ack(self) -> None:
        """MOB-MESH-003: Bundles remain in custody across dropped contacts and clear ONLY on CustodyAck."""
        sender = DtnBundleRouter("veh-alpha", custody_retransmit_s=5.0)
        receiver = DtnBundleRouter("veh-bravo", custody_retransmit_s=5.0)

        bundle = sender.create_bundle(
            destination_eid="dtn://veh-charlie/c2",
            priority=BundlePriority.EXPEDITED,
            payload_type="emergency_alert",
            payload=b"FLASH:CONTACT-NORTH",
            created_at=100.0,
            custody_requested=True,
        )
        assert sender.enqueue(bundle, now=100.0).accepted
        assert sender.has_custody(bundle.bundle_id) is True

        # Contact 1: Transmits bundle, but link drops before CustodyAck arrives!
        win = ContactWindow("veh-bravo", PaceTier.CONTINGENCY, bandwidth_bps=64_000, duration_seconds=1.0)
        drain1 = sender.drain_contact_window(win, now=101.0)
        assert len(drain1.transmitted_bundles) == 1
        assert sender.has_custody(bundle.bundle_id) is True
        assert sender.in_flight_count == 1

        # Reject invalid/non-ACCEPTED ack -> custody MUST remain intact
        rejected_ack = CustodyAck(
            bundle_id=bundle.bundle_id,
            custodian_eid="dtn://veh-bravo/router",
            accepted_at=102.0,
            hop_count=1,
            status="REFUSED",
        )
        assert sender.acknowledge_custody(rejected_ack) is False
        assert sender.has_custody(bundle.bundle_id) is True

        # Contact 2 after retransmit timeout (t=107.0): bundle automatically re-queues & retransmits!
        drain2 = sender.drain_contact_window(win, now=107.0)
        assert len(drain2.transmitted_bundles) == 1
        assert sender.metrics.custody_requeues == 1

        # Peer receives bundle and emits ACCEPTED CustodyAck
        rx = receiver.receive_bundle(drain2.transmitted_bundles[0], now=107.1)
        assert rx.accepted is True
        assert rx.custody_ack is not None
        assert rx.custody_ack.status == "ACCEPTED"
        assert receiver.has_custody(bundle.bundle_id) is True

        # Sender processes CustodyAck -> custody cleanly released!
        assert sender.acknowledge_custody(rx.custody_ack) is True
        assert sender.has_custody(bundle.bundle_id) is False
        assert sender.custody_count == 0
        assert sender.metrics.custody_acks_received == 1

    def test_queue_capacity_evicts_bulk_to_admit_expedited(self) -> None:
        """MOB-MESH-003: Full DTN buffer evicts lowest-priority BULK to protect EXPEDITED traffic."""
        router = DtnBundleRouter("veh-alpha", max_queue_bytes=500)
        bulk = router.create_bundle(
            "dtn://veh-bravo/c2", BundlePriority.BULK, "isr_clip", b"B" * 350, created_at=10.0
        )
        assert router.enqueue(bulk, now=10.0).accepted is True  # 414 bytes

        exp = router.create_bundle(
            "dtn://veh-bravo/c2", BundlePriority.EXPEDITED, "revocation", b"R" * 200, created_at=11.0
        )
        assert router.enqueue(exp, now=11.0).accepted is True  # 264 bytes -> evicts BULK
        assert router.queued_count == 1
        assert router.has_custody(exp.bundle_id) is True
        assert router.has_custody(bulk.bundle_id) is False
        assert router.metrics.bundles_dropped_capacity == 1

        # Incoming BULK cannot evict EXPEDITED
        bulk2 = router.create_bundle(
            "dtn://veh-bravo/c2", BundlePriority.BULK, "logs", b"L" * 350, created_at=12.0
        )
        res = router.enqueue(bulk2, now=12.0)
        assert res.accepted is False
        assert res.reason == "queue_capacity_exceeded"


# =============================================================================
# End-to-End Integrated Attrition + Split-Brain + CRDT + DTN Scenario & CLI
# =============================================================================


class TestEndToEndAttritionCrdtDtnIntegration:
    """Integrated verification combining MOB-MESH-001, MOB-MESH-002, and MOB-MESH-003."""

    def test_partition_attrition_revocation_and_narrowband_remerge(self) -> None:
        """Full tactical scenario: partition, attrition, captured UE revocation, split-brain heal & DTN drain."""
        cfg = _make_three_vehicle_config()
        cluster = AttritionMeshCluster(cfg, initial_time=10.0)

        # Provision 3 tactical UEs across all vehicles before convoy departs
        for idx, imsi in enumerate(["001010123456780", "001010123456781", "001010123456782"]):
            prof = _make_profile(imsi, arp_priority=1 if idx == 0 else 6)
            for node in cluster.nodes.values():
                node.crdt.upsert_subscriber(prof, timestamp=10.0)

        cluster.elect_all_partitions(now=10.0)
        assert cluster.nodes["veh-alpha"].election.role == ElectionRole.LEADER

        # EW jamming splits convoy: Island 1 {veh-alpha}, Island 2 {veh-bravo, veh-charlie}
        cluster.set_partitions([{"veh-alpha"}, {"veh-bravo", "veh-charlie"}])
        cluster.tick(now=12.0)  # Island 2 times out veh-alpha -> promotes veh-bravo!
        assert cluster.nodes["veh-alpha"].election.role == ElectionRole.LEADER
        assert cluster.nodes["veh-bravo"].election.role == ElectionRole.LEADER

        # During partition:
        # Island 1 revokes captured handset .782 and queues EXPEDITED revocation + BULK ISR log in DTN
        rev = cluster.nodes["veh-alpha"].crdt.revoke_subscriber(
            "001010123456782", reason="captured_patrol", timestamp=13.0
        )
        rev_bundle = cluster.nodes["veh-alpha"].dtn.create_revocation_bundle(rev, created_at=13.0)
        bulk_bundle = cluster.nodes["veh-alpha"].dtn.create_bundle(
            "dtn://mesh/broadcast",
            BundlePriority.BULK,
            "isr_clip",
            b"Z" * 8000,
            created_at=12.5,
        )
        cluster.nodes["veh-alpha"].dtn.enqueue(bulk_bundle, now=12.5)
        cluster.nodes["veh-alpha"].dtn.enqueue(rev_bundle, now=13.0)

        # Island 2 (unaware of capture) updates .782 at a newer timestamp t=15.0
        cluster.nodes["veh-bravo"].crdt.upsert_subscriber(
            _make_profile("001010123456782", arp_priority=2), timestamp=15.0
        )

        # Kinetic strike destroys veh-bravo on Island 2 -> veh-charlie promotes autonomously!
        cluster.destroy_node("veh-bravo", now=16.0)
        ev_charlie = cluster.tick(now=18.0)
        assert len(ev_charlie) == 1
        assert ev_charlie[0].new_donor_id == "veh-charlie"
        assert ev_charlie[0].new_state == DonorState.ISOLATED_MICRO_CORE

        # Jamming clears: surviving veh-alpha & veh-charlie reconnect on narrowband link (9.6 kbps * 1s = 1200B)
        # Note: rev_bundle (~300B) fits immediately; bulk_bundle (~8064B) stays queued!
        heal = cluster.heal_partitions(
            now=20.0,
            pace_tier=PaceTier.EMERGENCY,
            bandwidth_bps=9600,
            contact_duration_s=1.0,
            sync_crdt=False,  # Verify revocation arrives strictly via EXPEDITED DTN bundle!
        )

        # Split-brain reconciled: veh-alpha (higher term/weight or veh-charlie higher term) -> single leader
        leaders = [
            n.node_id
            for n in cluster.nodes.values()
            if n.alive and n.election.role == ElectionRole.LEADER
        ]
        assert len(leaders) == 1
        assert heal.winning_leader_id == leaders[0]
        assert heal.dtn_bundles_delivered >= 1
        assert heal.dtn_custody_acks >= 1

        # EXPEDITED revocation delivered via DTN & applied on veh-charlie; BULK stayed queued
        assert cluster.nodes["veh-charlie"].crdt.is_revoked("001010123456782") is True
        assert cluster.nodes["veh-charlie"].crdt.is_active("001010123456782") is False
        assert cluster.nodes["veh-alpha"].dtn.has_custody(rev_bundle.bundle_id) is False
        assert cluster.nodes["veh-alpha"].dtn.has_custody(bulk_bundle.bundle_id) is True

        # Exported Aether simapp.yaml from winning leader excludes captured .782
        winner_node = cluster.nodes[leaders[0]]
        exported = yaml.safe_load(winner_node.crdt.export_aether_simapp_yaml())
        exported_imsis = [s["ueId-start"] for s in exported["configuration"]["subscribers"]]
        assert "001010123456782" not in exported_imsis
        assert "001010123456780" in exported_imsis
        assert "001010123456781" in exported_imsis

    def test_cli_demo_and_simapp_export(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """CLI smoke test verifies reference YAML, attrition demo, and simapp.yaml generation."""
        out_file = tmp_path / "simapp_synced.yaml"
        rc = cli_main(["--config", str(REF_CONFIG_PATH), "--demo", "--export-simapp", str(out_file)])
        assert rc == 0
        captured = capsys.readouterr()
        summary = json.loads(captured.out)
        assert summary["initial_donor"] == "veh-alpha"
        assert summary["post_attrition_donor"] == "veh-bravo"
        assert summary["failover_duration_s"] < 3.0
        assert out_file.exists()
        parsed = yaml.safe_load(out_file.read_text(encoding="utf-8"))
        imsis = [s["ueId-start"] for s in parsed["configuration"]["subscribers"]]
        assert imsis == ["001010123456780", "001010123456781"]

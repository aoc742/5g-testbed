"""Unit tests for HMAC-SHA256 peer protocol, tie-breaking, and zero-backhaul autonomous convergence."""

from __future__ import annotations

from services.network_deconfliction.models import (
    CoordinationRole,
    ForeignNeighborObservation,
    PeerState,
)
from services.network_deconfliction.peer_protocol import (
    PeerMessageSigner,
    resolve_autonomous_partition,
    resolve_peer_roles,
)
from services.network_deconfliction.prb_partitioner import compute_orthogonal_prb_partition


def test_hmac_signing_tampering_skew_and_replay_rejection() -> None:
    """PeerMessageSigner verifies valid messages and rejects tampering, clock skew, and replays."""
    now_ms = 1_700_000_000_000
    signer = PeerMessageSigner(
        shared_secret="super-secret-peer-key",
        max_skew_ms=30_000,
        clock_ms=lambda: now_ms,
    )

    signed = signer.sign({"network_id": "net-a", "pci": 1})
    ok, reason = signer.verify(signed)
    assert ok is True
    assert reason == "ok"

    # Replay of exact same signed envelope must be rejected
    ok_replay, reason_replay = signer.verify(signed)
    assert ok_replay is False
    assert reason_replay == "replay_detected"

    # Payload tampering must fail HMAC check
    tampered = signer.sign({"network_id": "net-a", "pci": 1})
    tampered["payload"] = {"network_id": "net-a", "pci": 99}
    ok_tamper, reason_tamper = signer.verify(tampered)
    assert ok_tamper is False
    assert reason_tamper == "invalid_hmac"

    # Wrong secret must fail HMAC check
    other_signer = PeerMessageSigner(
        shared_secret="wrong-secret-key",
        max_skew_ms=30_000,
        clock_ms=lambda: now_ms,
    )
    bad_sig = other_signer.sign({"network_id": "net-b"})
    ok_wrong, reason_wrong = signer.verify(bad_sig)
    assert ok_wrong is False
    assert reason_wrong == "invalid_hmac"

    # Expired timestamp outside max_skew_ms must fail
    old_msg = signer.sign({"network_id": "net-a"}, timestamp_ms=now_ms - 45_000)
    ok_skew, reason_skew = signer.verify(old_msg)
    assert ok_skew is False
    assert reason_skew == "timestamp_skew_exceeded"


def test_deterministic_peer_tie_breaking_symmetry() -> None:
    """Both peers agree 100% deterministically on PRIMARY_HOLD vs SECONDARY_YIELD across all tie rules."""
    # Case 1: Higher mission priority wins
    a_hi = PeerState(
        network_id="net-a", gnb_id=412, pci=2, dl_arfcn=632628, nof_prbs=51,
        mission_priority=200, active_ue_count=1,
    )
    b_lo = PeerState(
        network_id="net-b", gnb_id=411, pci=1, dl_arfcn=632628, nof_prbs=51,
        mission_priority=100, active_ue_count=10,
    )
    dec_a = resolve_peer_roles(a_hi, [b_lo])
    dec_b = resolve_peer_roles(b_lo, [a_hi])
    assert dec_a.role == CoordinationRole.PRIMARY_HOLD and dec_a.partition_index == 0
    assert dec_b.role == CoordinationRole.SECONDARY_YIELD and dec_b.partition_index == 1

    # Case 2: Equal priority -> more active UEs wins
    a_ues = PeerState(
        network_id="net-a", gnb_id=411, pci=1, dl_arfcn=632628, nof_prbs=51,
        mission_priority=100, active_ue_count=2,
    )
    b_ues = PeerState(
        network_id="net-b", gnb_id=412, pci=2, dl_arfcn=632628, nof_prbs=51,
        mission_priority=100, active_ue_count=5,
    )
    dec_a2 = resolve_peer_roles(a_ues, [b_ues])
    dec_b2 = resolve_peer_roles(b_ues, [a_ues])
    assert dec_b2.role == CoordinationRole.PRIMARY_HOLD and dec_b2.partition_index == 0
    assert dec_a2.role == CoordinationRole.SECONDARY_YIELD and dec_a2.partition_index == 1

    # Case 3: Equal priority & equal active UEs -> lower gnb_id wins (-gnb_id is larger)
    a_tie = PeerState(
        network_id="net-a", gnb_id=411, pci=1, dl_arfcn=632628, nof_prbs=51,
        mission_priority=100, active_ue_count=3,
    )
    b_tie = PeerState(
        network_id="net-b", gnb_id=412, pci=2, dl_arfcn=632628, nof_prbs=51,
        mission_priority=100, active_ue_count=3,
    )
    dec_a3 = resolve_peer_roles(a_tie, [b_tie])
    dec_b3 = resolve_peer_roles(b_tie, [a_tie])
    assert dec_a3.role == CoordinationRole.PRIMARY_HOLD and dec_a3.partition_index == 0
    assert dec_b3.role == CoordinationRole.SECONDARY_YIELD and dec_b3.partition_index == 1
    assert dec_a3.ordered_network_ids == dec_b3.ordered_network_ids == ("net-a", "net-b")


def test_autonomous_zero_backhaul_pci_ordered_orthogonal_convergence() -> None:
    """Two uncoordinated networks seeing each other's PCIs converge to orthogonal PRB halves with zero backhaul."""
    # Network A (PCI=1) observes Network B (PCI=2)
    dec_a = resolve_autonomous_partition(
        local_pci=1,
        local_network_id="network-a",
        observed_neighbors=[ForeignNeighborObservation(pci=2, dl_arfcn=632628, rsrp_dbm=-80.0)],
        num_networks=2,
        local_dl_arfcn=632628,
    )
    # Network B (PCI=2) observes Network A (PCI=1)
    dec_b = resolve_autonomous_partition(
        local_pci=2,
        local_network_id="network-b",
        observed_neighbors=[ForeignNeighborObservation(pci=1, dl_arfcn=632628, rsrp_dbm=-80.0)],
        num_networks=2,
        local_dl_arfcn=632628,
    )

    assert dec_a.role == CoordinationRole.AUTONOMOUS
    assert dec_b.role == CoordinationRole.AUTONOMOUS
    assert dec_a.partition_index == 0
    assert dec_b.partition_index == 1

    plan_a = compute_orthogonal_prb_partition(51, dec_a.num_networks, dec_a.partition_index)
    plan_b = compute_orthogonal_prb_partition(51, dec_b.num_networks, dec_b.partition_index)
    assert set(plan_a.allowed_prbs).isdisjoint(set(plan_b.allowed_prbs))
    assert plan_a.allowed_prbs == tuple(range(0, 26))
    assert plan_b.allowed_prbs == tuple(range(26, 51))


def test_autonomous_three_network_and_no_neighbor_fallbacks() -> None:
    """Three uncoordinated co-located PCIs converge to partitions 0, 1, 2; no-neighbor uses PCI parity."""
    pcis = [10, 25, 42]
    indices = []
    for pci in pcis:
        nbs = [ForeignNeighborObservation(pci=p, dl_arfcn=632628, rsrp_dbm=-82.0) for p in pcis if p != pci]
        dec = resolve_autonomous_partition(
            local_pci=pci,
            local_network_id=f"net-{pci}",
            observed_neighbors=nbs,
            num_networks=3,
            local_dl_arfcn=632628,
        )
        indices.append(dec.partition_index)
    assert indices == [0, 1, 2]

    # Telemetry-only (no neighbors): PCI=1 -> 0, PCI=2 -> 1
    d1 = resolve_autonomous_partition(local_pci=1, local_network_id="net-a", observed_neighbors=(), num_networks=2)
    d2 = resolve_autonomous_partition(local_pci=2, local_network_id="net-b", observed_neighbors=(), num_networks=2)
    assert {d1.partition_index, d2.partition_index} == {0, 1}

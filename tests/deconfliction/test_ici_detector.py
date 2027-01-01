"""Unit tests for IciDetector EWMA smoothing, collision classification, and hysteresis dwell timers."""

from __future__ import annotations

from services.network_deconfliction.ici_detector import IciDetector, analyze_neighbor_collisions
from services.network_deconfliction.models import (
    DetectorConfig,
    ForeignNeighborObservation,
    InterferenceSeverity,
    RanTelemetrySample,
)


def _clean_sample(ts: float = 0.0) -> RanTelemetrySample:
    return RanTelemetrySample(
        timestamp_s=ts,
        dl_bler=0.01,
        ul_bler=0.01,
        pusch_snr_db=22.0,
        dl_cqi=14.0,
        active_ue_count=2,
        serving_rsrp_dbm=-75.0,
    )


def test_du_telemetry_only_ewma_and_onset_clear_dwell() -> None:
    """Detector detects MILD and SEVERE ICI purely from DU telemetry with onset/clear dwell."""
    now = 100.0
    cfg = DetectorConfig(ewma_alpha=0.5, onset_dwell_s=3.0, clear_dwell_s=6.0)
    det = IciDetector(local_pci=1, local_dl_arfcn=632628, config=cfg, clock=lambda: now)

    # Initial clean baseline
    res = det.update(_clean_sample(now))
    assert res.instant_severity == InterferenceSeverity.CLEAN
    assert res.confirmed_severity == InterferenceSeverity.CLEAN

    # Inject mild BLER degradation (0.14): EWMA crosses mild_dl_bler (0.08) after two samples
    mild = RanTelemetrySample(dl_bler=0.14, ul_bler=0.02, pusch_snr_db=15.0, dl_cqi=11.0, active_ue_count=2)
    now += 1.0
    det.update(mild)  # ewma = 0.075 (just below 0.08)
    now += 1.0
    res = det.update(mild)  # ewma = 0.1075 -> instant MILD_ICI, onset starts at t=102
    assert res.instant_severity == InterferenceSeverity.MILD_ICI
    assert res.confirmed_severity == InterferenceSeverity.CLEAN

    # Still within onset dwell (t=104, elapsed=2s < 3s)
    now += 2.0
    res = det.update(mild)
    assert res.confirmed_severity == InterferenceSeverity.CLEAN

    # Crosses onset dwell (t=105, elapsed=3s >= 3s)
    now += 1.0
    res = det.update(mild)
    assert res.confirmed_severity == InterferenceSeverity.MILD_ICI

    # Escalate to severe telemetry (DL BLER 0.45, PUSCH SNR 3.0 dB)
    severe = RanTelemetrySample(dl_bler=0.45, ul_bler=0.35, pusch_snr_db=3.0, dl_cqi=3.0, active_ue_count=2)
    now += 1.0
    res = det.update(severe)
    assert res.instant_severity == InterferenceSeverity.SEVERE_ICI
    assert res.confirmed_severity == InterferenceSeverity.MILD_ICI  # waiting onset dwell

    now += 3.5
    res = det.update(severe)
    assert res.confirmed_severity == InterferenceSeverity.SEVERE_ICI

    # Clean recovery must satisfy clear_dwell_s (6.0s)
    for _ in range(5):
        now += 1.0
        res = det.update(_clean_sample(now))
    # EWMA dropped to clean, still holding during clear dwell
    assert res.instant_severity == InterferenceSeverity.CLEAN
    assert res.confirmed_severity == InterferenceSeverity.SEVERE_ICI

    now += 6.5
    res = det.update(_clean_sample(now))
    assert res.confirmed_severity == InterferenceSeverity.CLEAN


def test_transient_spike_suppressed_by_onset_dwell() -> None:
    """Short interference spikes shorter than onset_dwell_s do not trigger confirmed ICI."""
    now = 50.0
    cfg = DetectorConfig(ewma_alpha=1.0, onset_dwell_s=4.0, clear_dwell_s=5.0)
    det = IciDetector(local_pci=1, local_dl_arfcn=632628, config=cfg, clock=lambda: now)

    det.update(_clean_sample(now))
    now += 1.0
    res = det.update(RanTelemetrySample(dl_bler=0.30, ul_bler=0.30, pusch_snr_db=4.0, dl_cqi=4.0))
    assert res.instant_severity == InterferenceSeverity.SEVERE_ICI
    assert res.confirmed_severity == InterferenceSeverity.CLEAN

    # Recover before onset_dwell_s (only 2s elapsed)
    now += 2.0
    res = det.update(_clean_sample(now))
    assert res.confirmed_severity == InterferenceSeverity.CLEAN
    assert det.flaps_suppressed >= 1


def test_cucp_neighbor_only_proactive_detection() -> None:
    """Strong co-channel foreign neighbor triggers ICI proactively even with zero DU telemetry."""
    now = 10.0
    cfg = DetectorConfig(onset_dwell_s=2.0, clear_dwell_s=5.0)
    det = IciDetector(local_pci=1, local_dl_arfcn=632628, config=cfg, clock=lambda: now)

    # Off-channel neighbor on a different ARFCN must be ignored
    off_channel = ForeignNeighborObservation(pci=1, dl_arfcn=640000, rsrp_dbm=-65.0)
    res = det.update(telemetry=None, neighbors=[off_channel])
    assert res.instant_severity == InterferenceSeverity.CLEAN

    # Co-channel SSB-ARFCN offset (632352 vs carrier F_REF 632628, diff=276 <= 667) must be detected!
    ssb_nb = ForeignNeighborObservation(
        pci=2, dl_arfcn=632352, rsrp_dbm=-78.0, serving_rsrp_dbm=-75.0
    )
    res = det.update(telemetry=None, neighbors=[ssb_nb])
    assert res.instant_severity == InterferenceSeverity.SEVERE_ICI
    assert res.confirmed_severity == InterferenceSeverity.CLEAN
    assert len(res.collision.co_channel_neighbors) == 1

    now += 2.5
    res = det.update(telemetry=None, neighbors=[ssb_nb])
    assert res.confirmed_severity == InterferenceSeverity.SEVERE_ICI
    assert res.collision.worst_sir_db == 3.0


def test_pci_collision_classifications_exact_mod3_mod6_mod30() -> None:
    """Exact, mod-3, mod-6, and mod-30 co-channel PCI collisions are classified accurately."""
    # Exact PCI collision -> CRITICAL_COLLISION immediately after onset dwell
    c_exact = analyze_neighbor_collisions(
        local_pci=1,
        local_dl_arfcn=632628,
        neighbors=[ForeignNeighborObservation(pci=1, dl_arfcn=632628, rsrp_dbm=-98.0)],
    )
    assert c_exact.exact_pci_collision is True

    # Mod-3 only (1 vs 4: 4%3==1, 4%6==4 != 1, 4%30==4 != 1)
    c_mod3 = analyze_neighbor_collisions(
        local_pci=1,
        local_dl_arfcn=632628,
        neighbors=[ForeignNeighborObservation(pci=4, dl_arfcn=632628, rsrp_dbm=-90.0)],
    )
    assert c_mod3.exact_pci_collision is False
    assert c_mod3.mod3_collision is True
    assert c_mod3.mod6_collision is False
    assert c_mod3.mod30_collision is False

    # Mod-6 (1 vs 7: 7%3==1, 7%6==1, 7%30==7 != 1)
    c_mod6 = analyze_neighbor_collisions(
        local_pci=1,
        local_dl_arfcn=632628,
        neighbors=[ForeignNeighborObservation(pci=7, dl_arfcn=632628, rsrp_dbm=-90.0)],
    )
    assert c_mod6.mod3_collision is True
    assert c_mod6.mod6_collision is True
    assert c_mod6.mod30_collision is False

    # Mod-30 (1 vs 31: 31%3==1, 31%6==1, 31%30==1)
    c_mod30 = analyze_neighbor_collisions(
        local_pci=1,
        local_dl_arfcn=632628,
        neighbors=[ForeignNeighborObservation(pci=31, dl_arfcn=632628, rsrp_dbm=-90.0)],
    )
    assert c_mod30.mod3_collision is True
    assert c_mod30.mod6_collision is True
    assert c_mod30.mod30_collision is True


def test_fused_severe_telemetry_and_mod3_escalates_to_critical_collision() -> None:
    """Fused severe DU telemetry + strong co-channel mod-3 neighbor escalates to CRITICAL_COLLISION."""
    now = 0.0
    cfg = DetectorConfig(ewma_alpha=1.0, onset_dwell_s=0.0)
    det = IciDetector(local_pci=1, local_dl_arfcn=632628, config=cfg, clock=lambda: now)

    tel = RanTelemetrySample(dl_bler=0.35, ul_bler=0.30, pusch_snr_db=4.0, dl_cqi=4.0)
    nb = ForeignNeighborObservation(pci=4, dl_arfcn=632628, rsrp_dbm=-80.0)
    res = det.update(telemetry=tel, neighbors=[nb])
    assert res.instant_severity == InterferenceSeverity.CRITICAL_COLLISION
    assert res.confirmed_severity == InterferenceSeverity.CRITICAL_COLLISION

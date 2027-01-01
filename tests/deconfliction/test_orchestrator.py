"""Unit tests for DeconflictionOrchestrator state machine, OAM payloads, and dApp dry-run."""

from __future__ import annotations

from services.network_deconfliction.actuators import (
    DappPrbBlankingActuator,
    DuMetricsSubscriber,
    InMemoryMockActuator,
    OcuduOamActuator,
    parse_du_metrics_frame,
)
from services.network_deconfliction.models import (
    CellConfig,
    CoordinationRole,
    DeconflictionConfig,
    DeconflictionTier,
    DetectorConfig,
    ForeignNeighborObservation,
    InterferenceSeverity,
    MitigationConfig,
    PeerCoordinationConfig,
    PeerState,
    RanTelemetrySample,
)
from services.network_deconfliction.orchestrator import DeconflictionOrchestrator
from services.soldier_c2_console.ocudu_oam_client import (
    MockOAMTransport,
    OAMCommandSigner,
    OAMCredential,
    OcuduOamClient,
    required_role_for_command,
)


def _make_cfg(
    network_id: str = "network-b",
    gnb_id: int = 412,
    pci: int = 2,
    mission_priority: int = 100,
    enabled: bool = True,
    cooldown_s: float = 5.0,
) -> DeconflictionConfig:
    return DeconflictionConfig(
        network_id=network_id,
        mission_priority=mission_priority,
        enabled=enabled,
        cell=CellConfig(cell_index=0, gnb_id=gnb_id, pci=pci, dl_arfcn=632628, nof_prbs=51),
        peer_coordination=PeerCoordinationConfig(enabled=True, num_networks=2),
        detector=DetectorConfig(ewma_alpha=1.0, onset_dwell_s=2.0, clear_dwell_s=4.0),
        mitigation=MitigationConfig(
            tier1_tx_backoff_db=6.0,
            tier1_ul_sinr_backoff_db=3.0,
            tier1_min_ue_cqi_floor=6.0,
            tier1_min_pusch_snr_floor_db=8.0,
            tier2_tx_backoff_db=3.0,
            tier2_ul_sinr_backoff_db=1.5,
            tier1_to_tier2_persist_s=6.0,
            tier2_to_tier3_persist_s=10.0,
            cooldown_s=cooldown_s,
        ),
    )


def test_full_escalation_tier0_to_tier1_to_tier2_to_tier3_and_recovery() -> None:
    """Secondary node escalates Tier 0 -> 1 -> 2 -> 3 under worsening ICI and recovers cleanly to Tier 0."""
    now = 100.0
    cfg = _make_cfg(network_id="network-b", gnb_id=412, pci=2, cooldown_s=2.0)
    mock = InMemoryMockActuator()
    orch = DeconflictionOrchestrator(cfg, mock, clock=lambda: now, wall_clock=lambda: now)

    peer_a = PeerState(
        network_id="network-a", gnb_id=411, pci=1, dl_arfcn=632628, nof_prbs=51,
        mission_priority=100, active_ue_count=2,
    )

    # 1. Clean baseline -> Tier 0
    clean = RanTelemetrySample(dl_bler=0.01, ul_bler=0.01, pusch_snr_db=20.0, dl_cqi=14.0, active_ue_count=2)
    st = orch.step(telemetry=clean, neighbors=[], peer_states=[peer_a])
    assert st.active_tier == DeconflictionTier.TIER_0_NOMINAL
    assert st.role == CoordinationRole.SECONDARY_YIELD

    # 2. Mild ICI -> Tier 1 Power Backoff (after onset_dwell_s=2.0s)
    mild = RanTelemetrySample(dl_bler=0.12, ul_bler=0.03, pusch_snr_db=14.0, dl_cqi=10.0, active_ue_count=2)
    now += 1.0
    orch.step(telemetry=mild, neighbors=[], peer_states=[peer_a])
    assert orch.active_tier == DeconflictionTier.TIER_0_NOMINAL
    now += 2.5
    st = orch.step(telemetry=mild, neighbors=[], peer_states=[peer_a])
    assert st.active_tier == DeconflictionTier.TIER_1_POWER_BACKOFF
    assert mock.tx_backoff_db == 6.0
    assert mock.ul_sinr_backoff_db == 3.0

    # 3. Escalate to Severe ICI -> Tier 2 Orthogonal ICIC (partition 1 masks [0..25])
    severe = RanTelemetrySample(dl_bler=0.30, ul_bler=0.25, pusch_snr_db=4.0, dl_cqi=4.0, active_ue_count=2)
    nb_a = ForeignNeighborObservation(pci=1, dl_arfcn=632628, rsrp_dbm=-79.0, prach_root_seq_idx=0)
    now += 1.0
    orch.step(telemetry=severe, neighbors=[nb_a], peer_states=[peer_a])
    now += 2.5  # onset dwell + cooldown satisfied
    st = orch.step(telemetry=severe, neighbors=[nb_a], peer_states=[peer_a])
    assert st.active_tier == DeconflictionTier.TIER_2_ORTHOGONAL_ICIC
    assert st.partition_plan is not None
    assert st.partition_plan.partition_index == 1
    assert mock.dl_masked_prbs == list(range(0, 26))
    assert mock.ul_masked_prbs == list(range(0, 26))
    assert mock.tx_backoff_db == 3.0

    # 4. Critical PCI collision -> Tier 3 Carrier Migration (son_observe_neighbor + son_plan)
    nb_exact = ForeignNeighborObservation(pci=2, dl_arfcn=632628, rsrp_dbm=-76.0, prach_root_seq_idx=0)
    now += 1.0
    orch.step(telemetry=severe, neighbors=[nb_exact], peer_states=[peer_a])
    now += 3.0
    st = orch.step(telemetry=severe, neighbors=[nb_exact], peer_states=[peer_a])
    assert st.active_tier == DeconflictionTier.TIER_3_CARRIER_MIGRATION
    assert mock.son_plan_count == 1
    assert len(mock.observed_son_neighbors) == 1
    assert mock.observed_son_neighbors[0]["pci"] == 2
    assert st.son_plan_result is not None
    assert st.son_plan_result["recommended_dl_arfcn"] == 636000

    # 5. Auto-recovery to Tier 0 after clear_dwell_s (4.0s) of clean RF
    now += 1.0
    orch.step(telemetry=clean, neighbors=[], peer_states=[peer_a])
    assert orch.active_tier == DeconflictionTier.TIER_3_CARRIER_MIGRATION
    now += 4.5
    st = orch.step(telemetry=clean, neighbors=[], peer_states=[peer_a])
    assert st.active_tier == DeconflictionTier.TIER_0_NOMINAL
    assert mock.dl_masked_prbs == []
    assert mock.ul_masked_prbs == []
    assert mock.tx_backoff_db == 0.0
    assert mock.ul_sinr_backoff_db == 0.0
    assert len(orch.audit_history) == 4


def test_anti_flap_cooldown_blocks_rapid_oscillation() -> None:
    """Cooldown timer suppresses rapid tier oscillation and increments flaps_prevented."""
    now = 10.0
    cfg = _make_cfg(cooldown_s=15.0)
    cfg = DeconflictionConfig(
        network_id=cfg.network_id,
        mission_priority=cfg.mission_priority,
        cell=cfg.cell,
        peer_coordination=PeerCoordinationConfig(enabled=False, num_networks=2),
        detector=DetectorConfig(ewma_alpha=1.0, onset_dwell_s=0.0, clear_dwell_s=0.0),
        mitigation=MitigationConfig(cooldown_s=15.0),
    )
    mock = InMemoryMockActuator()
    orch = DeconflictionOrchestrator(cfg, mock, clock=lambda: now, wall_clock=lambda: now)

    # Immediate escalation to Tier 1 at t=10
    mild = RanTelemetrySample(dl_bler=0.12, ul_bler=0.02, pusch_snr_db=14.0, dl_cqi=10.0)
    st = orch.step(telemetry=mild, neighbors=[])
    assert st.active_tier == DeconflictionTier.TIER_1_POWER_BACKOFF

    # Immediately flip to clean at t=12 (< 15s cooldown) -> blocked!
    now += 2.0
    clean = RanTelemetrySample(dl_bler=0.01, ul_bler=0.01, pusch_snr_db=22.0, dl_cqi=15.0)
    st = orch.step(telemetry=clean, neighbors=[])
    assert st.active_tier == DeconflictionTier.TIER_1_POWER_BACKOFF
    assert st.flaps_prevented >= 1

    # Once cooldown expires (t=26), recovery executes cleanly
    now += 14.0
    st = orch.step(telemetry=clean, neighbors=[])
    assert st.active_tier == DeconflictionTier.TIER_0_NOMINAL


def test_adaptive_tier1_backoff_respects_own_ue_cqi_and_snr_floor() -> None:
    """Tier-1 power backoff scales down to 0 dB if own UE CQI or PUSCH SNR hits floor."""
    now = 0.0
    cfg = DeconflictionConfig(
        network_id="net-floor",
        cell=CellConfig(pci=1, dl_arfcn=632628, nof_prbs=51),
        peer_coordination=PeerCoordinationConfig(enabled=False),
        detector=DetectorConfig(ewma_alpha=1.0, onset_dwell_s=0.0),
        mitigation=MitigationConfig(
            tier1_tx_backoff_db=6.0,
            tier1_ul_sinr_backoff_db=3.0,
            tier1_min_ue_cqi_floor=6.0,
            tier1_min_pusch_snr_floor_db=8.0,
        ),
    )
    mock = InMemoryMockActuator()
    orch = DeconflictionOrchestrator(cfg, mock, clock=lambda: now)

    # Mild BLER, but UE CQI is right at floor (6.0) and PUSCH SNR is at floor (8.0) -> backoff capped at 0.0
    edge_ue = RanTelemetrySample(dl_bler=0.12, ul_bler=0.02, pusch_snr_db=8.0, dl_cqi=6.0)
    st = orch.step(telemetry=edge_ue, neighbors=[])
    assert st.active_tier == DeconflictionTier.TIER_1_POWER_BACKOFF
    assert mock.tx_backoff_db == 0.0
    assert mock.ul_sinr_backoff_db == 0.0


def test_observe_only_when_disabled_zero_oam_mutations() -> None:
    """When enabled=False, orchestrator tracks telemetry/severity but dispatches ZERO OAM commands."""
    now = 0.0
    cfg = DeconflictionConfig(
        network_id="net-observe",
        enabled=False,
        cell=CellConfig(pci=1, dl_arfcn=632628, nof_prbs=51),
        detector=DetectorConfig(ewma_alpha=1.0, onset_dwell_s=0.0),
    )
    mock = InMemoryMockActuator()
    orch = DeconflictionOrchestrator(cfg, mock, clock=lambda: now)

    severe = RanTelemetrySample(dl_bler=0.40, ul_bler=0.40, pusch_snr_db=2.0, dl_cqi=3.0)
    nb = ForeignNeighborObservation(pci=1, dl_arfcn=632628, rsrp_dbm=-70.0)
    st = orch.step(telemetry=severe, neighbors=[nb])
    assert st.enabled is False
    assert st.severity == InterferenceSeverity.CRITICAL_COLLISION
    assert st.active_tier == DeconflictionTier.TIER_0_NOMINAL
    assert mock.calls == []


def test_ocudu_oam_actuator_locked_contracts_and_rbac_roles() -> None:
    """OcuduOamActuator emits exact locked OCUDU WebSocket JSON payloads signed with DEF-OAM-001 HMAC."""
    assert required_role_for_command("icic_mask_set") == "operator"
    assert required_role_for_command("icic_status") == "viewer"
    assert required_role_for_command("son_observe_neighbor") == "operator"
    assert required_role_for_command("son_plan") == "operator"
    assert required_role_for_command("son_status") == "viewer"
    assert required_role_for_command("mobility_observed_neighbors") == "viewer"

    creds = [OAMCredential(actor="cnd-ops", role="operator", secret="0123456789abcdef")]
    signer = OAMCommandSigner(creds, clock_ms=lambda: 1_700_000_000_000)
    du_transport = MockOAMTransport(credentials=creds, clock_ms=lambda: 1_700_000_000_000)
    cucp_transport = MockOAMTransport(credentials=creds, clock_ms=lambda: 1_700_000_000_000)

    dapp = DappPrbBlankingActuator(
        socket_path="/tmp/test-dapp.sock",
        instance_id="prb-test-0",
        direction="both",
        dry_run=True,
    )
    sub = DuMetricsSubscriber("ws://127.0.0.1:8001")
    actuator = OcuduOamActuator(
        du_client=OcuduOamClient(signer, du_transport),
        cu_cp_client=OcuduOamClient(signer, cucp_transport),
        metrics_subscriber=sub,
        dapp_bridge=dapp,
    )

    actuator.set_icic_mask(0, dl_masked_prbs=[26, 27, 28], ul_masked_prbs=[26, 27, 28], clear=False)
    actuator.get_icic_status(0)
    actuator.set_power_backoff(6.0, 3.0)
    actuator.observe_neighbor(pci=2, dl_arfcn=632628, rsrp_dbm=-80.5, prach_root_seq_idx=16, is_friendly_blue=True)
    actuator.trigger_son_plan(force=True)
    actuator.get_son_status()
    actuator.get_observed_neighbors(max_age_ms=30_000)

    cmds = [c["cmd"] for c in du_transport.sent_commands]
    assert cmds == [
        "icic_mask_set",
        "icic_status",
        "stealth_power_set",
        "son_observe_neighbor",
        "son_plan",
        "son_status",
    ]
    assert du_transport.sent_commands[0]["dl_masked_prbs"] == [26, 27, 28]
    assert du_transport.sent_commands[0]["ul_masked_prbs"] == [26, 27, 28]
    assert du_transport.sent_commands[0]["clear"] is False
    assert du_transport.sent_commands[3]["is_friendly_blue"] is True
    assert du_transport.sent_commands[4]["force"] is True

    assert len(cucp_transport.sent_commands) == 1
    assert cucp_transport.sent_commands[0]["cmd"] == "mobility_observed_neighbors"
    assert cucp_transport.sent_commands[0]["max_age_ms"] == 30_000

    # Verify dApp dry-run received properly formatted PRB ranges
    assert len(dapp.executed_commands) == 1
    assert "26-28" in dapp.executed_commands[0]
    assert "--dry-run" in dapp.executed_commands[0]

    # Verify DU metrics frame parsing
    sample = sub.ingest_frame(
        {
            "timestamp": 1234.5,
            "cells": [
                {
                    "ue_list": [
                        {
                            "cqi": 11,
                            "dl_nof_ok": 90,
                            "dl_nof_nok": 10,
                            "ul_nof_ok": 80,
                            "ul_nof_nok": 20,
                            "pusch_snr_db": 10.5,
                            "pusch_rsrp_db": -85.0,
                            "pucch_snr_db": 11.0,
                            "dl_brate": 12_000_000.0,
                            "ul_brate": 4_000_000.0,
                        }
                    ]
                }
            ],
        }
    )
    assert sample is not None
    assert abs(sample.dl_bler - 0.10) < 1e-6
    assert abs(sample.ul_bler - 0.20) < 1e-6
    assert sample.pusch_snr_db == 10.5
    assert sample.dl_cqi == 11.0
    assert sample.active_ue_count == 1
    assert actuator.get_latest_telemetry() == sample
    assert parse_du_metrics_frame({"cmd": "metrics_subscribe", "status": "ok"}) is None


def test_parse_du_metrics_iso8601_and_sentinel_filtering() -> None:
    sample = parse_du_metrics_frame(
        {
            "timestamp": "2027-01-01T04:36:59.154",
            "cells": [
                {
                    "ue_list": [
                        {
                            "cqi": 14,
                            "dl_nof_ok": 100,
                            "dl_nof_nok": 0,
                            "ul_nof_ok": 50,
                            "ul_nof_nok": 0,
                            "pusch_snr_db": 99.9,
                            "pusch_rsrp_db": -99.9,
                            "pucch_snr_db": -99.9,
                        }
                    ]
                }
            ],
        }
    )
    assert sample is not None
    assert sample.timestamp_s > 1_700_000_000.0
    assert sample.pusch_snr_db == 20.0  # Sentinel 99.9 filtered cleanly
    assert sample.pusch_rsrp_dbm is None
    assert sample.pucch_snr_db is None
    assert sample.dl_cqi == 14.0

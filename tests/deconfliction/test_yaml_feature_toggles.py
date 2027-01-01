"""YAML configuration validation and feature toggle tests for CND-ICI."""

from __future__ import annotations

import copy
from pathlib import Path

import yaml

from services.network_deconfliction.actuators import InMemoryMockActuator
from services.network_deconfliction.models import (
    CoordinationRole,
    DeconflictionConfig,
    DeconflictionTier,
    ForeignNeighborObservation,
    PeerState,
    RanTelemetrySample,
)
from services.network_deconfliction.orchestrator import DeconflictionOrchestrator

ROOT = Path(__file__).resolve().parents[2]
NET_A_YML = ROOT / "configs" / "deconfliction" / "network_a.yml"
NET_B_YML = ROOT / "configs" / "deconfliction" / "network_b.yml"


def test_shipped_network_a_and_b_yamls_validate_and_match_topology() -> None:
    """configs/deconfliction/network_{a,b}.yml validate cleanly and carry consistent co-located parameters."""
    cfg_a = DeconflictionConfig.from_yaml(NET_A_YML)
    cfg_b = DeconflictionConfig.from_yaml(NET_B_YML)

    assert cfg_a.enabled is True
    assert cfg_b.enabled is True
    assert cfg_a.cell.gnb_id == 411 and cfg_a.cell.pci == 1
    assert cfg_b.cell.gnb_id == 412 and cfg_b.cell.pci == 2
    assert cfg_a.cell.dl_arfcn == cfg_b.cell.dl_arfcn == 632628
    assert cfg_a.cell.nof_prbs == cfg_b.cell.nof_prbs == 51
    assert cfg_a.oam.du_ws_url == "ws://127.0.0.1:8001"
    assert cfg_a.oam.cu_cp_ws_url == "ws://127.0.0.1:8000"
    assert cfg_b.oam.du_ws_url == "ws://127.0.0.1:8002"
    assert cfg_b.oam.cu_cp_ws_url == "ws://127.0.0.1:8010"
    assert cfg_a.server.port == 8091
    assert cfg_b.server.port == 8092
    assert "http://127.0.0.1:8092" in cfg_a.peer_coordination.peer_urls
    assert "http://127.0.0.1:8091" in cfg_b.peer_coordination.peer_urls
    assert cfg_a.peer_coordination.shared_secret == cfg_b.peer_coordination.shared_secret
    assert cfg_a.dapp_e3_bridge.enabled is False
    assert cfg_b.dapp_e3_bridge.enabled is False


def test_all_yaml_feature_toggles_gate_runtime_behavior() -> None:
    """Every YAML feature toggle independently controls its runtime subsystem."""
    base_raw = yaml.safe_load(NET_B_YML.read_text(encoding="utf-8"))
    base_raw["detector"]["ewma_alpha"] = 1.0
    base_raw["detector"]["onset_dwell_s"] = 0.0
    base_raw["detector"]["clear_dwell_s"] = 0.0
    base_raw["mitigation"]["cooldown_s"] = 0.0

    peer_a = PeerState(
        network_id="network-a", gnb_id=411, pci=1, dl_arfcn=632628, nof_prbs=51,
        mission_priority=100, active_ue_count=2,
    )
    mild = RanTelemetrySample(dl_bler=0.12, ul_bler=0.02, pusch_snr_db=14.0, dl_cqi=10.0, active_ue_count=2)
    severe = RanTelemetrySample(dl_bler=0.35, ul_bler=0.30, pusch_snr_db=4.0, dl_cqi=4.0, active_ue_count=2)
    exact_nb = ForeignNeighborObservation(pci=2, dl_arfcn=632628, rsrp_dbm=-75.0)

    # 1. enabled=False -> observe-only, zero OAM mutations
    r1 = copy.deepcopy(base_raw)
    r1["enabled"] = False
    m1 = InMemoryMockActuator()
    o1 = DeconflictionOrchestrator(DeconflictionConfig.from_dict(r1), m1)
    st1 = o1.step(telemetry=severe, neighbors=[exact_nb], peer_states=[peer_a])
    assert st1.active_tier == DeconflictionTier.TIER_0_NOMINAL
    assert m1.calls == []

    # 2. peer_coordination.enabled=False -> pure autonomous fallback even when peer_states supplied
    r2 = copy.deepcopy(base_raw)
    r2["peer_coordination"]["enabled"] = False
    m2 = InMemoryMockActuator()
    o2 = DeconflictionOrchestrator(DeconflictionConfig.from_dict(r2), m2)
    nb_pci1 = ForeignNeighborObservation(pci=1, dl_arfcn=632628, rsrp_dbm=-80.0)
    st2 = o2.step(telemetry=severe, neighbors=[nb_pci1], peer_states=[peer_a])
    assert st2.role == CoordinationRole.AUTONOMOUS
    assert st2.peer_connected is False
    assert st2.active_tier == DeconflictionTier.TIER_2_ORTHOGONAL_ICIC
    assert st2.partition_plan is not None and st2.partition_plan.partition_index == 1

    # 3. power_backoff_enabled=False -> skips Tier 1 on mild ICI and does not issue stealth_power_set
    r3 = copy.deepcopy(base_raw)
    r3["mitigation"]["power_backoff_enabled"] = False
    m3 = InMemoryMockActuator()
    o3 = DeconflictionOrchestrator(DeconflictionConfig.from_dict(r3), m3)
    st3 = o3.step(telemetry=mild, neighbors=[], peer_states=[peer_a])
    assert st3.active_tier == DeconflictionTier.TIER_2_ORTHOGONAL_ICIC
    assert all(c["cmd"] != "stealth_power_set" for c in m3.calls)

    # 4. prb_partitioning_enabled=False -> skips Tier 2 on severe ICI, falls back to Tier 1 power backoff
    r4 = copy.deepcopy(base_raw)
    r4["mitigation"]["prb_partitioning_enabled"] = False
    m4 = InMemoryMockActuator()
    o4 = DeconflictionOrchestrator(DeconflictionConfig.from_dict(r4), m4)
    st4 = o4.step(telemetry=severe, neighbors=[], peer_states=[peer_a])
    assert st4.active_tier == DeconflictionTier.TIER_1_POWER_BACKOFF
    assert all(c["cmd"] != "icic_mask_set" for c in m4.calls)

    # 5. carrier_migration_enabled=False -> caps at Tier 2 on CRITICAL_COLLISION, never calls son_plan
    r5 = copy.deepcopy(base_raw)
    r5["mitigation"]["carrier_migration_enabled"] = False
    m5 = InMemoryMockActuator()
    o5 = DeconflictionOrchestrator(DeconflictionConfig.from_dict(r5), m5)
    st5 = o5.step(telemetry=severe, neighbors=[exact_nb], peer_states=[peer_a])
    assert st5.active_tier == DeconflictionTier.TIER_2_ORTHOGONAL_ICIC
    assert m5.son_plan_count == 0
    assert all(c["cmd"] != "son_plan" for c in m5.calls)

    # 6. dapp_e3_bridge.enabled=True parses cleanly from YAML
    r6 = copy.deepcopy(base_raw)
    r6["dapp_e3_bridge"]["enabled"] = True
    r6["dapp_e3_bridge"]["dry_run"] = True
    cfg6 = DeconflictionConfig.from_dict(r6)
    assert cfg6.dapp_e3_bridge.enabled is True
    assert cfg6.dapp_e3_bridge.dry_run is True

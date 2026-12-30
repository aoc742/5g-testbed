"""Verification tests for YAML config enable/disable toggles across all Mobile Ops services."""

from __future__ import annotations

import copy
from pathlib import Path

import yaml

from services.attrition_mesh.models import BundlePriority, DtnBundle, MeshConfig
from services.attrition_mesh.mesh_node import AttritionMeshNode
from services.mission_data_load.zero_touch_boot import render_cu_cp_config, render_du_config
from services.pace_orchestrator.models import LinkTelemetry, PacePlanConfig, PaceTier, ProbeMethod
from services.pace_orchestrator.pace_engine import PaceEngine
from services.soldier_c2_console.ab_recovery_manager import ABRecoveryManager
from services.soldier_c2_console.atak_comms_overlay import TakCotEmitter
from services.soldier_c2_console.battle_drills import BattleDrillEngine
from services.soldier_c2_console.c2_server import SoldierC2App
from services.soldier_c2_console.ocudu_oam_client import (
    MockOAMTransport,
    OAMCommandSigner,
    OAMCredential,
    OcuduOamClient,
)

ROOT = Path(__file__).resolve().parents[2]
PACE_YAML = ROOT / "configs" / "mobile" / "pace_plan.yml"
MESH_YAML = ROOT / "configs" / "mobile" / "attrition_mesh.yml"
MDL_YAML = ROOT / "configs" / "mobile" / "mission_manifest.example.yml"


def test_pace_and_traffic_shedding_yaml_toggles() -> None:
    """MOB-PACE-001..003: PACE failover & DSCP shedding can be enabled/disabled cleanly via YAML."""
    raw = yaml.safe_load(PACE_YAML.read_text(encoding="utf-8"))
    cfg_on = PacePlanConfig.from_dict(raw)
    assert cfg_on.enabled is True
    assert cfg_on.traffic_shedding_enabled is True
    assert cfg_on.mcptt_roip_enabled is True
    assert cfg_on.cot_compression_enabled is True

    raw_off = copy.deepcopy(raw)
    raw_off["enabled"] = False
    raw_off["traffic_shedding"] = {"enabled": False}
    raw_off["mcptt_roip_bridge"] = {"enabled": False, "cot_compression_enabled": False}
    cfg_off = PacePlanConfig.from_dict(raw_off)
    assert cfg_off.enabled is False
    assert cfg_off.traffic_shedding_enabled is False
    assert cfg_off.mcptt_roip_enabled is False
    assert cfg_off.cot_compression_enabled is False

    # When enabled=False, degraded telemetry does NOT trigger automatic failover and shedding executes 0 commands.
    now = 100.0
    engine = PaceEngine(cfg_off, dry_run_shedding=True, clock=lambda: now)
    assert engine._last_apply_result is not None
    assert engine._last_apply_result.records == ()
    for _ in range(5):
        now += 5.0
        ev = engine.evaluate(
            {
                PaceTier.PRIMARY: LinkTelemetry(
                    tier=PaceTier.PRIMARY,
                    reachable=False,
                    rtt_ms=9999.0,
                    loss_pct=100.0,
                    jitter_ms=500.0,
                    bw_kbps=0.0,
                    probe_method=ProbeMethod.INJECTED,
                ),
                PaceTier.ALTERNATE: LinkTelemetry(
                    tier=PaceTier.ALTERNATE,
                    reachable=True,
                    rtt_ms=40.0,
                    loss_pct=0.0,
                    jitter_ms=5.0,
                    bw_kbps=10000.0,
                    probe_method=ProbeMethod.INJECTED,
                ),
                PaceTier.CONTINGENT: LinkTelemetry(
                    tier=PaceTier.CONTINGENT,
                    reachable=True,
                    rtt_ms=100.0,
                    loss_pct=1.0,
                    jitter_ms=10.0,
                    bw_kbps=1024.0,
                    probe_method=ProbeMethod.INJECTED,
                ),
                PaceTier.EMERGENCY: LinkTelemetry(
                    tier=PaceTier.EMERGENCY,
                    reachable=True,
                    rtt_ms=500.0,
                    loss_pct=5.0,
                    jitter_ms=50.0,
                    bw_kbps=64.0,
                    probe_method=ProbeMethod.INJECTED,
                ),
            }
        )
        assert ev is None
    assert engine.active_tier == PaceTier.PRIMARY


def test_attrition_mesh_crdt_and_dtn_yaml_toggles(tmp_path: Path) -> None:
    """MOB-MESH-001..003: election, CRDT, and DTN toggles parse from YAML and gate runtime actions."""
    cfg_on = MeshConfig.from_yaml(MESH_YAML)
    assert cfg_on.election_enabled is True
    assert cfg_on.crdt_enabled is True
    assert cfg_on.dtn_enabled is True

    raw = yaml.safe_load(MESH_YAML.read_text(encoding="utf-8"))
    raw["election"]["enabled"] = False
    raw["subscriber_crdt"]["enabled"] = False
    raw["dtn"]["enabled"] = False
    off_path = tmp_path / "attrition_mesh_off.yml"
    off_path.write_text(yaml.safe_dump(raw), encoding="utf-8")

    cfg_off = MeshConfig.from_yaml(off_path)
    assert cfg_off.election_enabled is False
    assert cfg_off.crdt_enabled is False
    assert cfg_off.dtn_enabled is False

    node = AttritionMeshNode(capabilities=cfg_off.nodes[0], config=cfg_off)
    bundle = DtnBundle(
        bundle_id="b-disabled-01",
        source_eid="dtn://veh-bravo",
        destination_eid="dtn://veh-alpha",
        payload_type="cot_event",
        payload=b"<event/>",
        priority=BundlePriority.NORMAL,
        created_at=10.0,
        ttl_seconds=300.0,
    )
    res = node.process_dtn_bundle(bundle, now=12.0)
    assert res.accepted is False
    assert res.reason == "dtn_disabled_in_config"


def test_mdl_unified_features_and_c2_ab_yaml_toggles(tmp_path: Path) -> None:
    """MOB-OPS-001..003: MDL forwards feature flags to OCUDU YAMLs; C2 and A/B managers honor enabled=False."""
    manifest = yaml.safe_load(MDL_YAML.read_text(encoding="utf-8"))
    manifest["features"]["cu_cp"]["revocation_enabled"] = False
    manifest["features"]["cu_cp"]["watchdog_enabled"] = False
    manifest["features"]["du"]["emcon_enabled"] = False
    manifest["features"]["du"]["ooda_enabled"] = False
    manifest["features"]["du"]["pnt_enabled"] = False

    cu_cp = render_cu_cp_config(manifest)
    assert cu_cp["cu_cp"]["security"]["revocation_enabled"] is False
    assert cu_cp["cu_cp"]["security"]["emergency_zeroize_enabled"] is True
    assert cu_cp["watchdog"]["enabled"] is False

    du = render_du_config(manifest)
    assert du["pnt"]["enabled"] is False
    assert du["defense"]["emcon_enabled"] is False
    assert du["defense"]["ooda_enabled"] is False
    assert du["defense"]["antijam_enabled"] is True
    assert du["defense"]["sync_hop_enabled"] is True
    assert du["defense"]["tactical_son_enabled"] is True
    assert du["defense"]["iab_reparent_enabled"] is True
    assert du["defense"]["sidelink_enabled"] is True

    # Soldier C2 Console disabled returns 503 cleanly.
    oam = OcuduOamClient(
        signer=OAMCommandSigner([OAMCredential(actor="ops", role="admin", secret="0123456789abcdef")]),
        transport=MockOAMTransport(),
    )
    ab_off = ABRecoveryManager(tmp_path / "ab_state.json", enabled=False)
    ab_off.stage_update("2.0.0-bad")
    for _ in range(5):
        dec = ab_off.record_health_check(False, detail="forced_fail")
        assert dec.rollback_triggered is False
        assert dec.detail == "ab_recovery_disabled_in_config"

    c2_off = SoldierC2App(
        drill_engine=BattleDrillEngine(oam),
        ab_manager=ab_off,
        tak_emitter=TakCotEmitter("127.0.0.1", 8087),
        enabled=False,
    )
    status_code, body = c2_off.handle_drill({"drill": "radio_silence"})
    assert int(status_code) == 503
    assert "disabled" in body["error"].lower()

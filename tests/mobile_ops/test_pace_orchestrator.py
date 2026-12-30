"""Test suite for MOB-PACE-001 (Multi-Transport PACE Engine) & MOB-PACE-002 (Traffic Shedder)."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import threading
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from services.pace_orchestrator import (  # noqa: E402
    AdmissionAction,
    DdilTransportProfile,
    LinkProber,
    LinkTelemetry,
    LinkThresholds,
    PACE_ORDER,
    PaceApiServer,
    PaceEngine,
    PacePlanConfig,
    PaceTier,
    ProbeMethod,
    TrafficClass,
    TrafficShedder,
    TransportConfig,
    UdpProbeResponder,
    validate_interface_name,
)
from services.pace_orchestrator.cli import main as pace_cli_main  # noqa: E402

PACE_PLAN_YAML = REPO_ROOT / "configs" / "mobile" / "pace_plan.yml"


class FakeClock:
    """Deterministic monotonic clock for hysteresis and dwell-timer testing."""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _healthy_telemetry(config: PacePlanConfig, tier: PaceTier) -> LinkTelemetry:
    cfg = config.transports[tier]
    return LinkTelemetry(
        tier=tier,
        reachable=True,
        rtt_ms=cfg.thresholds.max_rtt_ms * 0.4,
        loss_pct=cfg.thresholds.max_loss_pct * 0.1,
        jitter_ms=cfg.thresholds.max_jitter_ms * 0.2,
        bw_kbps=float(cfg.nominal_bw_kbps),
        probe_method=ProbeMethod.INJECTED,
    )


def _degraded_telemetry(
    config: PacePlanConfig, tier: PaceTier, *, unreachable: bool = False
) -> LinkTelemetry:
    cfg = config.transports[tier]
    if unreachable:
        return LinkTelemetry(
            tier=tier,
            reachable=False,
            rtt_ms=0.0,
            loss_pct=100.0,
            jitter_ms=0.0,
            bw_kbps=0.0,
            probe_method=ProbeMethod.INJECTED,
            error="rf_jammed",
        )
    return LinkTelemetry(
        tier=tier,
        reachable=True,
        rtt_ms=cfg.thresholds.max_rtt_ms * 2.5,
        loss_pct=min(100.0, cfg.thresholds.max_loss_pct * 3.0 + 10.0),
        jitter_ms=cfg.thresholds.max_jitter_ms * 2.0 + 5.0,
        bw_kbps=cfg.thresholds.min_bw_kbps * 0.25,
        probe_method=ProbeMethod.INJECTED,
    )


def _all_healthy(config: PacePlanConfig) -> dict[PaceTier, LinkTelemetry]:
    return {t: _healthy_telemetry(config, t) for t in PACE_ORDER}


# =============================================================================
# MOB-PACE-001: Multi-Transport PACE Engine, Hysteresis, Prober, API & CoT Badge
# =============================================================================


def test_mob_pace_001_load_reference_yaml_plan() -> None:
    """MOB-PACE-001: Reference YAML config loads all 4 PACE tiers and OCUDU DDIL profiles."""
    cfg = PacePlanConfig.from_yaml(PACE_PLAN_YAML)
    assert cfg.node_id == "MOB-NODE-ALPHA-01"
    assert set(cfg.transports.keys()) == set(PACE_ORDER)
    assert cfg.transports[PaceTier.PRIMARY].ddil_profile == DdilTransportProfile.TERRESTRIAL
    assert cfg.transports[PaceTier.ALTERNATE].ddil_profile == DdilTransportProfile.LEO_SATCOM
    assert cfg.transports[PaceTier.CONTINGENT].ddil_profile == DdilTransportProfile.MEO_SATCOM
    assert cfg.transports[PaceTier.EMERGENCY].ddil_profile == DdilTransportProfile.GEO_SATCOM
    for tier in PACE_ORDER:
        th = cfg.transports[tier].thresholds
        assert th.promote_hysteresis >= 1
        assert th.demote_hysteresis >= 1
        assert th.dwell_sec > 0


def test_mob_pace_001_cascading_faildown_p_a_c_e_and_ddil_emission() -> None:
    """MOB-PACE-001: Automatic fail-down P -> A -> C -> E with OCUDU DDIL profile emission."""
    cfg = PacePlanConfig.from_yaml(PACE_PLAN_YAML)
    clock = FakeClock()
    emitted_events = []
    engine = PaceEngine(cfg, clock=clock, on_transition=emitted_events.append)

    assert engine.active_tier == PaceTier.PRIMARY
    assert engine.effective_ddil_action.profile == DdilTransportProfile.TERRESTRIAL

    # 1) Degrade P for demote_hysteresis (3) probes -> demote P -> A (leo_satcom)
    tel = _all_healthy(cfg)
    tel[PaceTier.PRIMARY] = _degraded_telemetry(cfg, PaceTier.PRIMARY)
    assert engine.evaluate(tel) is None  # streak 1
    assert engine.evaluate(tel) is None  # streak 2
    ev1 = engine.evaluate(tel)           # streak 3 -> transition!
    assert ev1 is not None
    assert ev1.from_tier == PaceTier.PRIMARY
    assert ev1.to_tier == PaceTier.ALTERNATE
    assert ev1.ddil_action.profile == DdilTransportProfile.LEO_SATCOM
    assert ev1.ddil_action.sctp_rto_initial_ms == 500
    assert engine.active_tier == PaceTier.ALTERNATE

    # 2) Degrade A while inside dwell timer -> suppressed; once dwell elapses -> A -> C (meo_satcom)
    tel[PaceTier.ALTERNATE] = _degraded_telemetry(cfg, PaceTier.ALTERNATE, unreachable=True)
    for _ in range(3):
        assert engine.evaluate(tel) is None  # Dwell guard holds on A
    assert engine.flaps_prevented >= 1

    clock.advance(cfg.transports[PaceTier.ALTERNATE].thresholds.dwell_sec + 1.0)
    ev2 = engine.evaluate(tel)
    assert ev2 is not None
    assert ev2.from_tier == PaceTier.ALTERNATE
    assert ev2.to_tier == PaceTier.CONTINGENT
    assert ev2.ddil_action.profile == DdilTransportProfile.MEO_SATCOM
    assert ev2.ddil_action.ngap_timeout_ms == 15000
    assert engine.active_tier == PaceTier.CONTINGENT

    # 3) Degrade C past dwell & demote_hysteresis -> C -> E (geo_satcom)
    tel[PaceTier.CONTINGENT] = _degraded_telemetry(cfg, PaceTier.CONTINGENT, unreachable=True)
    clock.advance(cfg.transports[PaceTier.CONTINGENT].thresholds.dwell_sec + 1.0)
    assert engine.evaluate(tel) is None  # streak 1
    assert engine.evaluate(tel) is None  # streak 2
    ev3 = engine.evaluate(tel)           # streak 3 -> transition!
    assert ev3 is not None
    assert ev3.from_tier == PaceTier.CONTINGENT
    assert ev3.to_tier == PaceTier.EMERGENCY
    assert ev3.ddil_action.profile == DdilTransportProfile.GEO_SATCOM
    assert ev3.ddil_action.sctp_rto_max_ms == 15000
    assert engine.active_tier == PaceTier.EMERGENCY
    assert len(emitted_events) == 3


def test_mob_pace_001_hysteresis_anti_flap_guard() -> None:
    """MOB-PACE-001: Intermittent RF fades below hysteresis threshold must not cause tier flapping."""
    cfg = PacePlanConfig.from_yaml(PACE_PLAN_YAML)
    clock = FakeClock()
    engine = PaceEngine(cfg, clock=clock)

    good = _all_healthy(cfg)
    bad_p = dict(good)
    bad_p[PaceTier.PRIMARY] = _degraded_telemetry(cfg, PaceTier.PRIMARY)

    # Repeat 2 bad probes + 1 good probe (demote_hysteresis=3): must stay on PRIMARY with 0 transitions
    for _ in range(5):
        assert engine.evaluate(bad_p) is None
        assert engine.evaluate(bad_p) is None
        assert engine.evaluate(good) is None
        clock.advance(2.0)

    assert engine.active_tier == PaceTier.PRIMARY
    assert len(engine.transitions) == 0
    assert engine.flaps_prevented >= 5


def test_mob_pace_001_recovery_promotion_after_hysteresis_and_dwell() -> None:
    """MOB-PACE-001: Higher-priority transport promotes cleanly once stable past hysteresis & dwell."""
    cfg = PacePlanConfig.from_yaml(PACE_PLAN_YAML)
    clock = FakeClock()
    engine = PaceEngine(cfg, initial_tier=PaceTier.CONTINGENT, clock=clock)

    # First transition into E so dwell timer is active
    all_bad = {t: _degraded_telemetry(cfg, t, unreachable=True) for t in PACE_ORDER}
    all_bad[PaceTier.EMERGENCY] = _healthy_telemetry(cfg, PaceTier.EMERGENCY)
    for _ in range(cfg.transports[PaceTier.CONTINGENT].thresholds.demote_hysteresis):
        engine.evaluate(all_bad)
    assert engine.active_tier == PaceTier.EMERGENCY

    # Primary recovers immediately: must satisfy promote_hysteresis (3) AND dwell_sec (30s)
    recovered = _all_healthy(cfg)
    for _ in range(3):
        assert engine.evaluate(recovered) is None  # Still inside 30s dwell on E
    assert engine.active_tier == PaceTier.EMERGENCY
    assert engine.flaps_prevented >= 1

    # Advance past E dwell_sec -> immediate promotion directly to PRIMARY (highest healthy tier)
    clock.advance(cfg.transports[PaceTier.EMERGENCY].thresholds.dwell_sec + 1.0)
    ev = engine.evaluate(recovered)
    assert ev is not None
    assert ev.from_tier == PaceTier.EMERGENCY
    assert ev.to_tier == PaceTier.PRIMARY
    assert ev.ddil_action.profile == DdilTransportProfile.TERRESTRIAL
    assert engine.active_tier == PaceTier.PRIMARY


def test_mob_pace_001_operator_manual_override_and_clear() -> None:
    """MOB-PACE-001: Manual operator override locks PACE tier and clear_override resumes auto mode."""
    cfg = PacePlanConfig.from_yaml(PACE_PLAN_YAML)
    clock = FakeClock()
    engine = PaceEngine(cfg, clock=clock)

    ev = engine.override_tier(PaceTier.CONTINGENT, reason="EMCON_SATCOM_DENIED", operator="S6-LEAD")
    assert ev.is_override is True
    assert ev.to_tier == PaceTier.CONTINGENT
    assert engine.active_tier == PaceTier.CONTINGENT
    assert engine.get_status()["override_active"] is True

    # Even with all transports healthy for 10 cycles past dwell, override suppresses promotion
    healthy = _all_healthy(cfg)
    clock.advance(120.0)
    for _ in range(10):
        assert engine.evaluate(healthy) is None
    assert engine.active_tier == PaceTier.CONTINGENT

    # Clear override -> next evaluation restores PRIMARY immediately (streak already >= 3)
    assert engine.clear_override(operator="S6-LEAD") is True
    assert engine.get_status()["override_active"] is False
    ev_resume = engine.evaluate(healthy)
    assert ev_resume is not None
    assert ev_resume.is_override is False
    assert ev_resume.to_tier == PaceTier.PRIMARY
    assert engine.active_tier == PaceTier.PRIMARY


def test_mob_pace_001_live_udp_and_tcp_link_prober_and_injected_mode() -> None:
    """MOB-PACE-001: Real LinkProber measures localhost UDP & TCP RTT/loss/jitter and supports injection."""
    responder = UdpProbeResponder(host="127.0.0.1", port=0)
    responder.start()

    # Spin up lightweight TCP listener for live TCP probing
    tcp_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    tcp_srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    tcp_srv.bind(("127.0.0.1", 0))
    tcp_srv.listen(8)
    tcp_port = tcp_srv.getsockname()[1]
    tcp_stop = threading.Event()

    def _accept_loop() -> None:
        tcp_srv.settimeout(0.1)
        while not tcp_stop.is_set():
            try:
                conn, _ = tcp_srv.accept()
                conn.close()
            except socket.timeout:
                continue
            except OSError:
                break

    tcp_thread = threading.Thread(target=_accept_loop, daemon=True)
    tcp_thread.start()

    try:
        th = LinkThresholds(100.0, 5.0, 50.0, 100.0)
        transports = {
            PaceTier.PRIMARY: TransportConfig(
                tier=PaceTier.PRIMARY,
                name="Local-UDP",
                description="Live UDP echo test",
                interface="lo",
                probe_method=ProbeMethod.UDP,
                probe_target="127.0.0.1",
                probe_port=responder.port,
                ddil_profile=DdilTransportProfile.TERRESTRIAL,
                nominal_bw_kbps=50000,
                thresholds=th,
            ),
            PaceTier.ALTERNATE: TransportConfig(
                tier=PaceTier.ALTERNATE,
                name="Local-TCP",
                description="Live TCP connect test",
                interface="lo",
                probe_method=ProbeMethod.TCP,
                probe_target="127.0.0.1",
                probe_port=tcp_port,
                ddil_profile=DdilTransportProfile.LEO_SATCOM,
                nominal_bw_kbps=10000,
                thresholds=th,
            ),
            PaceTier.CONTINGENT: TransportConfig(
                tier=PaceTier.CONTINGENT,
                name="Injected-MANET",
                description="Injected mock probe",
                interface="lo",
                probe_method=ProbeMethod.INJECTED,
                probe_target="127.0.0.1",
                probe_port=0,
                ddil_profile=DdilTransportProfile.MEO_SATCOM,
                nominal_bw_kbps=1024,
                thresholds=th,
            ),
            PaceTier.EMERGENCY: TransportConfig(
                tier=PaceTier.EMERGENCY,
                name="Unreachable-UDP",
                description="Closed UDP port",
                interface="lo",
                probe_method=ProbeMethod.UDP,
                probe_target="127.0.0.1",
                probe_port=1,  # Unreachable/closed port
                ddil_profile=DdilTransportProfile.GEO_SATCOM,
                nominal_bw_kbps=64,
                thresholds=th,
            ),
        }
        prober = LinkProber(transports, samples_per_probe=3, probe_timeout_sec=0.15)
        prober.inject_telemetry(
            PaceTier.CONTINGENT,
            LinkTelemetry(
                tier=PaceTier.CONTINGENT,
                reachable=True,
                rtt_ms=180.0,
                loss_pct=1.0,
                jitter_ms=12.0,
                bw_kbps=900.0,
                probe_method=ProbeMethod.INJECTED,
            ),
        )
        res = prober.probe_all()

        assert res[PaceTier.PRIMARY].reachable is True
        assert res[PaceTier.PRIMARY].loss_pct == 0.0
        assert res[PaceTier.PRIMARY].rtt_ms < 50.0
        assert responder.packets_echoed >= 3

        assert res[PaceTier.ALTERNATE].reachable is True
        assert res[PaceTier.ALTERNATE].loss_pct == 0.0
        assert res[PaceTier.ALTERNATE].rtt_ms < 50.0

        assert res[PaceTier.CONTINGENT].reachable is True
        assert res[PaceTier.CONTINGENT].rtt_ms == 180.0

        assert res[PaceTier.EMERGENCY].reachable is False
        assert res[PaceTier.EMERGENCY].loss_pct == 100.0
    finally:
        tcp_stop.set()
        tcp_srv.close()
        tcp_thread.join(timeout=1.0)
        responder.stop()


def test_mob_pace_001_http_api_and_cot_badge_xml() -> None:
    """MOB-PACE-001: Stdlib HTTP API (/health, /status, /override, /metrics) & CoT PACE badge XML."""
    cfg = PacePlanConfig.from_yaml(PACE_PLAN_YAML)
    engine = PaceEngine(cfg)
    engine.evaluate(_all_healthy(cfg))

    server = PaceApiServer(engine, host="127.0.0.1", port=0)
    server.start()
    try:
        # GET /health
        with urllib.request.urlopen(f"{server.base_url}/health", timeout=2.0) as resp:
            assert resp.status == 200
            health = json.loads(resp.read().decode("utf-8"))
            assert health["status"] == "ok"
            assert health["active_tier"] == "P"

        # GET /status + verify CoT PACE badge XML structure
        with urllib.request.urlopen(f"{server.base_url}/status", timeout=2.0) as resp:
            assert resp.status == 200
            status = json.loads(resp.read().decode("utf-8"))
            assert status["active_tier"] == "P"
            assert status["effective_ddil_profile"] == "terrestrial"
            root = ET.fromstring(status["cot_badge_xml"])
            assert root.tag == "event"
            assert root.attrib["uid"] == "PACE-MOB-NODE-ALPHA-01"
            pace_el = root.find("./detail/pace")
            assert pace_el is not None
            assert pace_el.attrib["tier"] == "P"
            assert pace_el.attrib["ddil_profile"] == "terrestrial"
            assert pace_el.attrib["override"] == "false"

        # POST /override -> force tier E
        req = urllib.request.Request(
            f"{server.base_url}/override",
            data=json.dumps({"tier": "E", "reason": "EW_JAMMING", "operator": "TOC"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            assert resp.status == 200
            ov = json.loads(resp.read().decode("utf-8"))
            assert ov["override_active"] is True
            assert ov["active_tier"] == "E"
            badge = ET.fromstring(ov["status"]["cot_badge_xml"])
            pace_el = badge.find("./detail/pace")
            assert pace_el is not None
            assert pace_el.attrib["tier"] == "E"
            assert pace_el.attrib["ddil_profile"] == "geo_satcom"
            assert pace_el.attrib["override"] == "true"
            assert pace_el.attrib["admitted_classes"] == "EF"

        # GET /metrics -> Prometheus exposition format
        with urllib.request.urlopen(f"{server.base_url}/metrics", timeout=2.0) as resp:
            assert resp.status == 200
            metrics = resp.read().decode("utf-8")
            assert "pace_active_tier_rank" in metrics
            assert "pace_override_active" in metrics
            assert 'tier="E"' in metrics

        # Negative test: invalid tier returns 400 Bad Request
        bad_req = urllib.request.Request(
            f"{server.base_url}/override",
            data=json.dumps({"tier": "Z"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(bad_req, timeout=2.0)
        assert exc_info.value.code == 400

        # Negative test: malformed JSON returns 400
        malformed_req = urllib.request.Request(
            f"{server.base_url}/override",
            data=b"{not-valid-json",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(malformed_req, timeout=2.0)
        assert exc_info.value.code == 400

        # DELETE /override clears manual lock
        del_req = urllib.request.Request(f"{server.base_url}/override", method="DELETE")
        with urllib.request.urlopen(del_req, timeout=2.0) as resp:
            assert resp.status == 200
            cleared = json.loads(resp.read().decode("utf-8"))
            assert cleared["cleared"] is True
            assert cleared["was_override_active"] is True
    finally:
        server.stop()


def test_mob_pace_001_cli_validate_and_plan(capsys: pytest.CaptureFixture[str]) -> None:
    """MOB-PACE-001/002: CLI validate & plan subcommands output valid JSON and shell scripts."""
    rc = pace_cli_main(["--config", str(PACE_PLAN_YAML), "validate"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["valid"] is True
    assert set(out["tiers"].keys()) == {"P", "A", "C", "E"}

    rc_plan = pace_cli_main(
        ["--config", str(PACE_PLAN_YAML), "plan", "--tier", "C", "--format", "shell"]
    )
    assert rc_plan == 0
    script = capsys.readouterr().out
    assert "tc qdisc replace dev eth2 root handle 1: htb" in script
    assert "iptables -t filter -A PACE_SHED_DROP" in script


# =============================================================================
# MOB-PACE-002: Application-Aware Priority Traffic Shedding & Linux TC/DSCP
# =============================================================================


def test_mob_pace_002_per_tier_shedding_matrix_and_budgets() -> None:
    """MOB-PACE-002: Deterministic P/A/C/E shedding matrix and exact bandwidth budget invariants."""
    shedder = TrafficShedder()

    # Tier P: All 4 classes ADMIT
    plan_p = shedder.build_plan(PaceTier.PRIMARY, "eth0", 50000)
    assert all(p.action == AdmissionAction.ADMIT for p in plan_p.policies.values())
    assert plan_p.admitted_bw_kbps == 50000
    assert plan_p.shed_classes == ()

    # Tier A: EF/AF41/AF21 ADMIT; BE (HD ISR/Bulk) THROTTLE with hard ceiling cap
    plan_a = shedder.build_plan(PaceTier.ALTERNATE, "eth1", 10000)
    assert plan_a.policies[TrafficClass.EF].action == AdmissionAction.ADMIT
    assert plan_a.policies[TrafficClass.AF41].action == AdmissionAction.ADMIT
    assert plan_a.policies[TrafficClass.AF21].action == AdmissionAction.ADMIT
    assert plan_a.policies[TrafficClass.BE].action == AdmissionAction.THROTTLE
    assert plan_a.policies[TrafficClass.BE].ceil_kbps == plan_a.policies[TrafficClass.BE].rate_kbps
    assert plan_a.policies[TrafficClass.BE].ceil_kbps <= 1500
    assert plan_a.admitted_bw_kbps == 10000
    assert plan_a.shed_classes == ()

    # Tier C: All ISR video (AF21, BE) DROP; EF + AF41 ADMIT
    plan_c = shedder.build_plan(PaceTier.CONTINGENT, "eth2", 1024)
    assert plan_c.policies[TrafficClass.EF].action == AdmissionAction.ADMIT
    assert plan_c.policies[TrafficClass.AF41].action == AdmissionAction.ADMIT
    assert plan_c.policies[TrafficClass.AF21].action == AdmissionAction.DROP
    assert plan_c.policies[TrafficClass.BE].action == AdmissionAction.DROP
    assert plan_c.policies[TrafficClass.AF21].rate_kbps == 0
    assert plan_c.policies[TrafficClass.BE].rate_kbps == 0
    assert set(plan_c.admitted_classes) == {"EF", "AF41"}
    assert set(plan_c.shed_classes) == {"AF21", "BE"}
    assert plan_c.admitted_bw_kbps == 1024

    # Tier E: Only EF (Compressed CoT / Fires / Emergency bursts) ADMIT; AF41/AF21/BE DROP
    plan_e = shedder.build_plan(PaceTier.EMERGENCY, "eth3", 64)
    assert plan_e.policies[TrafficClass.EF].action == AdmissionAction.ADMIT
    assert plan_e.policies[TrafficClass.EF].rate_kbps == 64
    assert plan_e.policies[TrafficClass.AF41].action == AdmissionAction.DROP
    assert plan_e.policies[TrafficClass.AF21].action == AdmissionAction.DROP
    assert plan_e.policies[TrafficClass.BE].action == AdmissionAction.DROP
    assert plan_e.admitted_classes == ("EF",)
    assert set(plan_e.shed_classes) == {"AF41", "AF21", "BE"}


def test_mob_pace_002_linux_tc_and_iptables_rule_generation_and_apply() -> None:
    """MOB-PACE-002: Validates generated tc HTB/fq_codel/u32 & iptables DSCP/DROP commands."""
    executed_cmds: list[list[str]] = []

    def fake_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        executed_cmds.append(cmd)
        # Simulate non-fatal tc qdisc del failure on clean interface
        rc = 2 if cmd[:3] == ["tc", "qdisc", "del"] else 0
        return subprocess.CompletedProcess(cmd, rc, stdout="", stderr="")

    shedder = TrafficShedder(command_runner=fake_runner)
    plan_c = shedder.build_plan(PaceTier.CONTINGENT, "eth2", 1024)

    # Verify tc commands contain HTB root, EF (0xb8) & AF41 (0x88) filters, and NOT AF21/BE classes
    tc_joined = [" ".join(c) for c in plan_c.tc_commands]
    assert any("tc qdisc replace dev eth2 root handle 1: htb" in s for s in tc_joined)
    assert any("classid 1:10 htb" in s and "prio 1" in s for s in tc_joined)
    assert any("classid 1:20 htb" in s and "prio 2" in s for s in tc_joined)
    assert any("match ip dsfield 0xb8 0xfc flowid 1:10" in s for s in tc_joined)
    assert any("match ip dsfield 0x88 0xfc flowid 1:20" in s for s in tc_joined)
    assert not any("classid 1:30" in s for s in tc_joined)
    assert not any("classid 1:40" in s for s in tc_joined)

    # Verify iptables DROP rules explicitly shed AF21 (DSCP 18) and BE (DSCP 0)
    ipt_joined = [" ".join(c) for c in plan_c.iptables_commands]
    assert any("--set-dscp 46" in s for s in ipt_joined)
    assert any("--dscp 18 -j DROP" in s for s in ipt_joined)
    assert any("--dscp 0 -j DROP" in s for s in ipt_joined)
    assert not any("--dscp 46 -j DROP" in s for s in ipt_joined)

    # dry_run=True executes zero external commands
    dry_res = shedder.apply(plan_c, dry_run=True)
    assert dry_res.success is True
    assert dry_res.dry_run is True
    assert len(executed_cmds) == 0

    # dry_run=False invokes command runner for every rule and tolerates prep tc del rc=2
    live_res = shedder.apply(plan_c, dry_run=False)
    assert live_res.success is True
    assert live_res.dry_run is False
    assert len(executed_cmds) == len(plan_c.all_commands())


def test_mob_pace_001_multi_tier_skip_and_all_down_emergency_fallback() -> None:
    """MOB-PACE-001: Skips degraded Alternate directly to Contingent (P -> C) and falls back to E if all fail."""
    cfg = PacePlanConfig.from_yaml(PACE_PLAN_YAML)
    clock = FakeClock()
    engine = PaceEngine(cfg, clock=clock)

    # Both P and A jammed simultaneously; C is healthy -> P jumps directly to C
    tel = _all_healthy(cfg)
    tel[PaceTier.PRIMARY] = _degraded_telemetry(cfg, PaceTier.PRIMARY, unreachable=True)
    tel[PaceTier.ALTERNATE] = _degraded_telemetry(cfg, PaceTier.ALTERNATE, unreachable=True)
    for _ in range(2):
        assert engine.evaluate(tel) is None
    ev = engine.evaluate(tel)
    assert ev is not None
    assert ev.from_tier == PaceTier.PRIMARY
    assert ev.to_tier == PaceTier.CONTINGENT
    assert ev.ddil_action.profile == DdilTransportProfile.MEO_SATCOM

    # Now ALL 4 tiers degrade -> after dwell & hysteresis, engine falls back to EMERGENCY (E)
    all_down = {t: _degraded_telemetry(cfg, t, unreachable=True) for t in PACE_ORDER}
    clock.advance(cfg.transports[PaceTier.CONTINGENT].thresholds.dwell_sec + 1.0)
    for _ in range(2):
        assert engine.evaluate(all_down) is None
    ev_emg = engine.evaluate(all_down)
    assert ev_emg is not None
    assert ev_emg.to_tier == PaceTier.EMERGENCY
    assert ev_emg.ddil_action.profile == DdilTransportProfile.GEO_SATCOM


def test_mob_pace_001_icmp_prober_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    """MOB-PACE-001: LinkProber ICMP parser handles both healthy ping stats and 100% loss cleanly."""
    th = LinkThresholds(100.0, 5.0, 50.0, 100.0)
    cfg = TransportConfig(
        tier=PaceTier.PRIMARY,
        name="ICMP-Test",
        description="ICMP parser verification",
        interface="lo",
        probe_method=ProbeMethod.ICMP,
        probe_target="127.0.0.1",
        probe_port=0,
        ddil_profile=DdilTransportProfile.TERRESTRIAL,
        nominal_bw_kbps=50000,
        thresholds=th,
    )
    prober = LinkProber({PaceTier.PRIMARY: cfg}, samples_per_probe=3, probe_timeout_sec=0.5)

    def _fake_ping_ok(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        stdout = (
            "PING 127.0.0.1 (127.0.0.1) 56(84) bytes of data.\n"
            "3 packets transmitted, 3 received, 0% packet loss, time 4ms\n"
            "rtt min/avg/max/mdev = 0.041/0.065/0.092/0.021 ms\n"
        )
        return subprocess.CompletedProcess(["ping"], 0, stdout=stdout, stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_ping_ok)
    ok_tel = prober.probe_tier(PaceTier.PRIMARY)
    assert ok_tel.reachable is True
    assert ok_tel.loss_pct == 0.0
    assert pytest.approx(ok_tel.rtt_ms, abs=0.001) == 0.065
    assert pytest.approx(ok_tel.jitter_ms, abs=0.001) == 0.021

    def _fake_ping_loss(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        stdout = "3 packets transmitted, 0 received, 100% packet loss, time 2048ms\n"
        return subprocess.CompletedProcess(["ping"], 1, stdout=stdout, stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_ping_loss)
    bad_tel = prober.probe_tier(PaceTier.PRIMARY)
    assert bad_tel.reachable is False
    assert bad_tel.loss_pct == 100.0


def test_mob_pace_002_rejects_invalid_interface_and_injection() -> None:
    """MOB-PACE-002 Security: Rejects shell metacharacters in interface names & invalid bandwidth."""
    shedder = TrafficShedder()
    for bad_iface in ("eth0; rm -rf /", "eth0 && id", "../etc/passwd", "", "a" * 20):
        with pytest.raises(ValueError):
            validate_interface_name(bad_iface)
        with pytest.raises(ValueError):
            shedder.build_plan(PaceTier.PRIMARY, bad_iface, 1000)

    with pytest.raises(ValueError):
        shedder.build_plan(PaceTier.EMERGENCY, "eth0", 2)

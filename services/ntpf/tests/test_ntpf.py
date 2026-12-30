"""Comprehensive unit and integration tests for NTPF (Nntpf SBA + Collectors + Scenarios)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from ntpf.collectors.duranta_collector import DurantaCollector
from ntpf.collectors.ocudu_collector import OcuduCollector
from ntpf.collectors.open5gs_collector import Open5gsCollector
from ntpf.config import NtpfConfig
from ntpf.geo import (
    bearing_deg,
    compute_broker_attenuation_db,
    compute_delay_samples,
    compute_rf_path_loss_db,
    extrapolate_position,
    geodetic_to_enu,
    haversine_2d_m,
    slant_distance_3d_m,
)
from ntpf.main import create_app
from ntpf.models import (
    GeoPosition,
    GeofenceZone,
    InterfaceType,
    LinkState,
    LmfGeographicArea,
    LmfLocationReport,
    NetworkNode,
    NodeState,
    NodeType,
    Platform,
    PlatformType,
    PositionFixSource,
    PositionReport,
    TopologyLink,
    Velocity3D,
)
from ntpf.store import TopologyPositionStore

REPO_ROOT = Path(__file__).resolve().parents[3]


def _make_test_cfg(default_scenario: str = "iab-2hop-convoy") -> NtpfConfig:
    cfg = NtpfConfig()
    cfg.storage.sqlite_path = ":memory:"
    cfg.nrf.enabled = False
    cfg.collectors.enabled = False
    cfg.simulation.default_scenario = default_scenario
    cfg.simulation.auto_start = False
    cfg.nf.ui_dir = str(REPO_ROOT / "web" / "ntpf-ui")
    return cfg


# ------------------------------------------------------------------
# 1. Geodesy & 3GPP RF Math Tests
# ------------------------------------------------------------------
def test_geodesy_and_3gpp_rf_models() -> None:
    lat0, lon0, alt0 = 38.8977, -77.0365, 15.0
    e, n, u = geodetic_to_enu(lat0, lon0, alt0, lat0, lon0, alt0)
    assert abs(e) < 1e-3 and abs(n) < 1e-3 and abs(u) < 1e-3

    p1 = GeoPosition(lat=lat0, lon=lon0, alt_m=0.0)
    p2 = GeoPosition(lat=lat0, lon=lon0, alt_m=100.0)
    assert abs(slant_distance_3d_m(p1, p2) - 100.0) < 0.1

    # Extrapolate 10 seconds north at 10 m/s = 100m
    p3 = extrapolate_position(p1, Velocity3D(speed_mps=10.0, heading_deg=0.0, vertical_speed_mps=2.0), 10.0)
    assert 98.0 <= haversine_2d_m(p1.lat, p1.lon, p3.lat, p3.lon) <= 102.0
    assert abs(p3.alt_m - 20.0) < 0.1
    assert abs(bearing_deg(p1.lat, p1.lon, p3.lat, p3.lon)) < 1.0

    pl_50 = compute_rf_path_loss_db(50.0)
    pl_500 = compute_rf_path_loss_db(500.0)
    assert pl_500 > pl_50 + 18.0
    assert compute_broker_attenuation_db(50.0, ref_distance_m=50.0) == 0.0
    assert compute_broker_attenuation_db(500.0, ref_distance_m=50.0) > 15.0
    # 300 m -> ~1 us -> ~23 samples at 23.04 Msps
    assert 20 <= compute_delay_samples(300.0) <= 26


# ------------------------------------------------------------------
# 2. Store: Platform Inheritance, Multi-Source Fusion, LMF, TTL Reaping
# ------------------------------------------------------------------
def test_platform_inheritance_and_fusion_priority() -> None:
    store = TopologyPositionStore(_make_test_cfg())
    plat = Platform(
        platform_id="plat-uav-1",
        name="UAV Relay 1",
        platform_type=PlatformType.AIRBORNE_UAV,
        position=GeoPosition(lat=38.9000, lon=-77.0300, alt_m=120.0),
        velocity=Velocity3D(speed_mps=12.0, heading_deg=90.0),
        fix_source=PositionFixSource.RTK_GNSS,
    )
    store.upsert_platform(plat)

    du = store.upsert_node(
        NetworkNode(
            node_id="iab-du-1",
            name="IAB-DU-1",
            node_type=NodeType.IAB_DU,
            platform_id="plat-uav-1",
            bap_address=2,
        )
    )
    assert du.position is not None
    assert du.position.alt_m == 120.0
    assert du.position_inherited_from_platform is True
    assert du.position.enu_e_m is not None

    # Moving the platform propagates automatically to hosted DU
    res = store.ingest_position(
        PositionReport(
            entity_type="platform",
            entity_id="plat-uav-1",
            position=GeoPosition(lat=38.9010, lon=-77.0290, alt_m=135.0),
            fix_source=PositionFixSource.RTK_GNSS,
        )
    )
    assert res["accepted"] is True
    assert "iab-du-1" in res["propagated_node_ids"]
    assert store.nodes["iab-du-1"].position.alt_m == 135.0

    # Lower-priority RF_RANGING fix is suppressed while fresh RTK_GNSS exists
    suppressed = store.ingest_position(
        PositionReport(
            entity_type="node",
            entity_id="iab-du-1",
            position=GeoPosition(lat=38.9050, lon=-77.0200, alt_m=50.0),
            fix_source=PositionFixSource.RF_RANGING,
        )
    )
    assert suppressed["accepted"] is False
    assert store.nodes["iab-du-1"].position.alt_m == 135.0

    # Explicit force_override succeeds
    forced = store.ingest_position(
        PositionReport(
            entity_type="node",
            entity_id="iab-du-1",
            position=GeoPosition(lat=38.9050, lon=-77.0200, alt_m=50.0),
            fix_source=PositionFixSource.RF_RANGING,
            force_override=True,
        )
    )
    assert forced["accepted"] is True
    assert store.nodes["iab-du-1"].position.alt_m == 50.0
    store.close()


def test_lmf_adapter_and_geofence_and_ttl_reaping() -> None:
    store = TopologyPositionStore(_make_test_cfg())
    store.upsert_geofence(
        GeofenceZone(
            zone_id="gf-hq",
            name="HQ Perimeter",
            center_lat=38.8977,
            center_lon=-77.0365,
            radius_m=300.0,
            zone_type="MISSION_BOX",
        )
    )

    # Ingest TS 29.572 LMF report for a UE not yet registered -> auto-creates node & triggers GEOFENCE_ENTER
    lmf_res = store.ingest_lmf_report(
        LmfLocationReport(
            supi="imsi-001010123456799",
            location_estimate=LmfGeographicArea(
                shape="POINT_UNCERTAINTY_CIRCLE",
                lat=38.8978,
                lon=-77.0364,
                altitude=15.0,
                uncertainty=8.5,
                confidence=95,
            ),
            positioning_modes=["DL_TDOA", "MULTI_RTT"],
        )
    )
    assert lmf_res["accepted"] is True
    assert lmf_res["mapped_fix_source"] == "LMF_NRPPA"
    ue_id = lmf_res["entity_id"]
    assert ue_id in store.geofences["gf-hq"].active_node_ids

    # TTL reaping transitions ONLINE -> STALE -> OFFLINE
    node = store.nodes[ue_id]
    node.ttl_seconds = 10
    future_stale = node.last_seen + timedelta(seconds=12)
    assert store.reap_stale_nodes(now=future_stale) == 1
    assert store.nodes[ue_id].state == NodeState.STALE

    future_offline = node.last_seen + timedelta(seconds=25)
    assert store.reap_stale_nodes(now=future_offline) == 1
    assert store.nodes[ue_id].state == NodeState.OFFLINE

    # Heartbeat restores ONLINE
    store.heartbeat_node(ue_id)
    assert store.nodes[ue_id].state == NodeState.ONLINE
    store.close()


# ------------------------------------------------------------------
# 3. Full FastAPI Nntpf SBA Contract & WebSocket Integration Tests
# ------------------------------------------------------------------
def test_full_nntpf_sba_api_and_websocket() -> None:
    app = create_app(_make_test_cfg("iab-2hop-convoy"))
    with TestClient(app) as client:
        # Health & Prometheus metrics
        assert client.get("/healthz").status_code == 200
        assert client.get("/readyz").json()["ready"] is True
        metrics_text = client.get("/metrics").text
        assert "ntpf_nodes_total" in metrics_text
        assert "ntpf_iab_routes_active" in metrics_text

        # Snapshot of 2-hop IAB convoy
        snap = client.get("/nntpf-topology/v1/snapshot").json()
        assert snap["scenario"] == "iab-2hop-convoy"
        assert snap["summary"]["total_nodes"] >= 15
        assert snap["summary"]["total_cells"] == 3
        assert snap["summary"]["total_iab_routes"] == 2

        # Filter by layer and by cell
        du_snap = client.get("/nntpf-topology/v1/snapshot?layer=DU").json()
        assert all(n["layer"] == "DU" for n in du_snap["nodes"])

        by_cell = client.get("/nntpf-topology/v1/by-cell/00101-0x66c003").json()
        assert by_cell["cell"]["pci"] == 3
        assert any(u["node_id"] == "ue-field-01" for u in by_cell["attached_ues"])

        by_route = client.get("/nntpf-topology/v1/by-iab-route/bap:0x001->0x003:p0").json()
        assert by_route["route"]["hop_count"] == 2
        assert by_route["total_distance_m"] > 100.0

        # End-to-end UE -> UPF path trace across 2 wireless IAB hops!
        trace = client.get("/nntpf-topology/v1/path/ue-field-01").json()
        assert trace["reachable"] is True
        assert trace["target_node_id"] == "upf-0"
        assert trace["hop_count"] >= 7
        assert "iab-mt-2" in trace["node_ids"]
        assert "iab-mt-1" in trace["node_ids"]
        assert "du-donor-0" in trace["node_ids"]

        # Proximity search
        prox = client.get("/nntpf-topology/v1/proximity?lat=38.8977&lon=-77.0365&radius_m=5000").json()
        assert prox["count"] >= 10

        # Position ingestion & history
        upd = client.post(
            "/nntpf-position/v1/reports",
            json={
                "entity_type": "node",
                "entity_id": "ue-field-01",
                "position": {"lat": 38.9040, "lon": -77.0220, "alt_m": 20.0},
                "fix_source": "RTK_GNSS",
            },
        )
        assert upd.status_code == 200
        assert upd.json()["accepted"] is True
        hist = client.get("/nntpf-position/v1/nodes/ue-field-01/history").json()
        assert hist["count"] >= 2

        # RF Broker dry-run propagation sync
        rf_sync = client.post("/nntpf-topology/v1/sync-rf-broker?dry_run=true").json()
        assert rf_sync["links_computed"] >= 5

        # Switch to Rel-18 mIAB Inter-Donor scenario and trigger live handover!
        sw = client.post("/nntpf-ops/v1/scenarios/miab-interdonor/load")
        assert sw.status_code == 200
        ho = client.post("/nntpf-ops/v1/simulation/action", json={"action": "trigger_handover"}).json()
        assert ho["ok"] is True
        assert ho["migrated_to_donor2"] is True

        # Switch to NR-DC Dual-Parent scenario and verify failover path stays reachable via SCG!
        assert client.post("/nntpf-ops/v1/scenarios/nrdc-dual-parent/load").status_code == 200
        cut = client.post("/nntpf-ops/v1/simulation/action", json={"action": "cut_bh_link"}).json()
        assert cut["ok"] is True
        nrdc_trace = client.get("/nntpf-topology/v1/path/ue-nrdc-01").json()
        assert nrdc_trace["reachable"] is True
        assert "du-scg" in nrdc_trace["node_ids"]

        # Subscriptions CRUD
        sub = client.post(
            "/nntpf-events/v1/subscriptions",
            json={"callback_uri": "http://127.0.0.1:9999/hook", "event_types": ["HANDOVER_EVENT"]},
        )
        assert sub.status_code == 201
        sub_id = sub.json()["subscription_id"]
        assert client.delete(f"/nntpf-events/v1/subscriptions/{sub_id}").status_code == 200

        # WebSocket initial snapshot stream
        with client.websocket_connect("/nntpf-events/v1/stream") as ws:
            msg = ws.receive_json()
            assert msg["event_type"] == "SNAPSHOT"
            assert msg["payload"]["scenario"] == "nrdc-dual-parent"


# ------------------------------------------------------------------
# 4. Live Stack Collectors against Real Workspace Configs & IAB Log Fixtures
# ------------------------------------------------------------------
def test_live_collectors_parse_workspace_configs_and_iab_logs(tmp_path: Path) -> None:
    store = TopologyPositionStore(_make_test_cfg("live-stack"))
    # Synthesize realistic OCUDU CU-CP IAB log matching iab_topology_manager.cpp format
    log_dir = tmp_path / "logs"
    (log_dir / "ocudu").mkdir(parents=True)
    (log_dir / "open5gs").mkdir(parents=True)
    (log_dir / "duranta").mkdir(parents=True)

    (log_dir / "open5gs" / "amf.log").write_text(
        "gNB-N2 accepted[10.53.1.10]:38412\n[imsi-001010123456780] Registration complete\n",
        encoding="utf-8",
    )
    (log_dir / "ocudu" / "cu_cp.log").write_text(
        "Registered Donor-DU (du_index=0 gnb_du_id=0 bap=0x001 bap_mapping_capable=true)\n"
        "Registered integrated IAB-MT (ue=0 bap=0x002 parent_bap=0x001 parent_du=0)\n"
        "Bound child IAB-DU (du_index=1 gnb_du_id=1 bap=0x002 parent_bap=0x001 bap_mapping_capable=true)\n"
        "Registered NR-DC SCG link child_bap=0x002 -> scg_parent_bap=0x005 (du=2)\n",
        encoding="utf-8",
    )
    (log_dir / "duranta" / "ue.log").write_text(
        "PCI=1 RSRP=-78.5 dBm oaitun_ue1 10.45.0.2\n",
        encoding="utf-8",
    )

    cfg_dir = REPO_ROOT / "configs"
    o5 = Open5gsCollector(cfg_dir, log_dir).collect(store)
    oc = OcuduCollector(cfg_dir, log_dir).collect(store)
    du = DurantaCollector(cfg_dir, log_dir).collect(store)

    assert o5["discovered_ues"] >= 1
    assert oc["cu_cps"] == 1 and oc["dus"] == 1 and oc["iab_routes"] >= 2
    assert du["rsrp_dbm"] == -78.5
    assert "bap:0x001->0x002:p0" in store.iab_routes
    assert "bap:0x001->0x002:p1" in store.iab_routes
    store.close()


# ------------------------------------------------------------------
# 5. External 3GPP AF / NEF API (TS 29.522 / 29.571 / 29.572) & ProblemDetails
# ------------------------------------------------------------------
def test_3gpp_external_af_api_and_problem_details() -> None:
    app = create_app(_make_test_cfg("iab-2hop-convoy"))
    with TestClient(app) as client:
        base = "/3gpp-topology-position/v1/fleet-c2"

        # 1. Topology snapshot in 3GPP camelCase format + ETag / 304 Not Modified
        r1 = client.get(f"{base}/topology")
        assert r1.status_code == 200
        assert "ETag" in r1.headers
        assert "3gpp-Sbi-Sender-Timestamp" in r1.headers
        body = r1.json()
        assert body["afId"] == "fleet-c2"
        assert body["supportedFeatures"] == "000f"
        assert len(body["nodes"]) >= 15
        assert len(body["iabRoutes"]) == 2

        r_304 = client.get(f"{base}/topology", headers={"If-None-Match": r1.headers["ETag"]})
        assert r_304.status_code == 304

        # 2. TS 29.572 LocationData endpoint for mobile UAV IAB-DU
        loc_r = client.get(f"{base}/nodes/iab-du-2/location")
        assert loc_r.status_code == 200
        loc = loc_r.json()
        assert loc["nodeId"] == "iab-du-2"
        assert loc["locationEstimate"]["point"]["altitude"] > 100.0
        assert loc["inheritedFromPlatform"] is True

        # 3. Cell, IAB Route, and End-to-End Path Trace in camelCase
        assert client.get(f"{base}/cells/00101-0x66c003").json()["cell"]["pci"] == 3
        assert client.get(f"{base}/iab-routes/bap:0x001->0x003:p0").json()["route"]["hopCount"] == 2
        tr = client.get(f"{base}/paths/ue-field-01").json()
        assert tr["reachable"] is True
        assert tr["targetNodeId"] == "upf-0"

        # 4. TS 29.522 Subscription lifecycle: 201 Created + Location + self URI -> 204 Delete
        sub_r = client.post(
            f"{base}/subscriptions",
            json={
                "notificationDestination": "https://fleet.example/hooks/ntpf",
                "eventTypes": ["HANDOVER_EVENT", "IAB_ROUTE_UPDATED"],
            },
        )
        assert sub_r.status_code == 201
        assert "Location" in sub_r.headers
        sub_body = sub_r.json()
        assert sub_body["self"] == sub_r.headers["Location"]
        assert client.delete(f"{base}/subscriptions/{sub_body['subscriptionId']}").status_code == 204

        # 5. TS 29.571 RFC 7807 ProblemDetails (application/problem+json) on 404 & 422
        err_404 = client.get(f"{base}/nodes/does-not-exist")
        assert err_404.status_code == 404
        assert err_404.headers["content-type"].startswith("application/problem+json")
        p404 = err_404.json()
        assert p404["status"] == 404
        assert p404["cause"] == "CONTEXT_NOT_FOUND"

        err_422 = client.post(f"{base}/subscriptions", json={})
        assert err_422.status_code == 422
        assert err_422.headers["content-type"].startswith("application/problem+json")
        p422 = err_422.json()
        assert p422["cause"] == "MANDATORY_IE_INCORRECT"
        assert len(p422["invalidParams"]) >= 1


# ------------------------------------------------------------------
# 6. Formal OpenAPI 3.1 Specification Validation
# ------------------------------------------------------------------
def test_openapi_spec_is_valid_yaml() -> None:
    spec_path = REPO_ROOT / "docs" / "ntpf" / "openapi" / "Nntpf_TopologyPosition.yaml"
    if not spec_path.is_file():
        pytest.skip("OpenAPI spec not yet generated")
    doc = yaml.safe_load(spec_path.read_text(encoding="utf-8"))
    assert str(doc.get("openapi", "")).startswith("3.1")
    assert "/nntpf-topology/v1/snapshot" in doc.get("paths", {})
    assert "/nntpf-position/v1/lmf-reports" in doc.get("paths", {})

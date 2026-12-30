"""Deployable Mobile 5G Scenario & Kinematics Engine for NTPF."""

from __future__ import annotations

import asyncio
import logging
import math
from typing import Any

from .config import NtpfConfig
from .geo import bearing_deg, extrapolate_position
from .models import (
    CellInfo,
    CellState,
    GeoPosition,
    GeofenceZone,
    IabRoute,
    InterfaceType,
    LinkState,
    NetworkNode,
    NodeState,
    NodeType,
    Platform,
    PlatformType,
    PositionFixSource,
    PositionReport,
    PositionUncertainty,
    SectorGeometry,
    TopologyLink,
    Velocity3D,
)
from .store import TopologyPositionStore

logger = logging.getLogger("ntpf.scenarios")

SCENARIO_CATALOG = [
    {
        "id": "iab-2hop-convoy",
        "name": "2-Hop Mobile IAB Convoy (Ground + UAV)",
        "description": "Mobile Command Core/Donor-DU + Ground Relay IAB-1 + Orbiting UAV IAB-2 + 3 Mobile Access UEs with dynamic BAP routing.",
        "mode": "simulation",
    },
    {
        "id": "miab-interdonor",
        "name": "Rel-18 Mobile IAB Inter-Donor Migration",
        "description": "Two Donor-CUs over Xn-C with a mobile mIAB vehicle roaming from Donor-1 to Donor-2 while keeping F1 anchored at Donor-CU-1.",
        "mode": "simulation",
    },
    {
        "id": "nrdc-dual-parent",
        "name": "NR-DC Dual-Parent Resilient IAB",
        "description": "Simultaneous MCG + SCG wireless backhaul with DSCP EF steering and fast BH-RLF failover.",
        "mode": "simulation",
    },
    {
        "id": "baseline-sa",
        "name": "5G SA Split RAN Baseline",
        "description": "Standard 5-container OCUDU (CU-CP/CU-UP/DU/RU) + Open5GS Core + mobile Duranta UE.",
        "mode": "simulation",
    },
    {
        "id": "live-stack",
        "name": "Live 5G Stack Collectors",
        "description": "Live telemetry ingested directly from Open5GS, OCUDU, Duranta UE, and ZMQ Virtual RF Broker.",
        "mode": "live",
    },
]


class ScenarioEngine:
    """Drives built-in mobile 5G topologies, live kinematics, and interactive failover/handover actions."""

    def __init__(self, cfg: NtpfConfig, store: TopologyPositionStore, collector_mgr: Any = None) -> None:
        self.cfg = cfg
        self.store = store
        self.collector_mgr = collector_mgr
        self.running: bool = cfg.simulation.auto_start
        self.speed: float = cfg.simulation.speed
        self._tick: int = 0
        self._miab_migrated: bool = False
        self._hop2_direct: bool = False
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()

    def catalog(self) -> dict[str, Any]:
        return {
            "active_scenario": self.store.active_scenario,
            "simulation_running": self.running,
            "simulation_speed": self.speed,
            "scenarios": SCENARIO_CATALOG,
        }

    async def load_scenario(self, scenario_id: str) -> dict[str, Any]:
        valid = {s["id"] for s in SCENARIO_CATALOG}
        if scenario_id not in valid:
            raise ValueError(f"Unknown scenario '{scenario_id}'. Valid: {sorted(valid)}")

        self._tick = 0
        self._miab_migrated = False
        self._hop2_direct = False
        self.store.clear_all(scenario_name=scenario_id)

        if scenario_id == "live-stack":
            self.running = False
            if self.collector_mgr is not None:
                await self.collector_mgr.poll_once()
        elif scenario_id == "baseline-sa":
            self._build_baseline_sa()
        elif scenario_id == "iab-2hop-convoy":
            self._build_iab_2hop_convoy()
        elif scenario_id == "miab-interdonor":
            self._build_miab_interdonor()
        elif scenario_id == "nrdc-dual-parent":
            self._build_nrdc_dual_parent()

        self.store._recompute_all_link_geometries()
        self.store._evaluate_geofences()
        snap = self.store.snapshot()
        self.store._emit(
            "SCENARIO_LOADED",
            f"Loaded scenario '{scenario_id}' ({len(snap.nodes)} nodes, {len(snap.links)} links, {len(snap.iab_routes)} IAB routes)",
            entity_id=scenario_id,
            payload={"scenario": scenario_id, "snapshot": snap.model_dump(mode="json")},
        )
        return {"scenario": scenario_id, "revision": self.store.revision, "summary": snap.summary}

    # ------------------------------------------------------------------
    # Shared 5G Core Builder Helper
    # ------------------------------------------------------------------
    def _add_core_cluster(self, plat_id: str, plat_name: str, lat: float, lon: float, alt: float) -> None:
        self.store.upsert_platform(
            Platform(
                platform_id=plat_id,
                name=plat_name,
                platform_type=PlatformType.GROUND_VEHICLE,
                position=GeoPosition(lat=lat, lon=lon, alt_m=alt),
                velocity=Velocity3D(speed_mps=0.0, heading_deg=90.0),
                uncertainty=PositionUncertainty(horizontal_m=1.2, vertical_m=2.0, confidence_pct=98),
                fix_source=PositionFixSource.RTK_GNSS,
            ),
            emit_event=False,
        )
        core_defs = [
            ("nrf-0", "Open5GS NRF", NodeType.CORE_NRF, ["10.53.1.2", "127.0.0.10"]),
            ("amf-0", "Open5GS AMF", NodeType.CORE_AMF, ["10.53.1.2"]),
            ("smf-0", "Open5GS SMF", NodeType.CORE_SMF, ["127.0.0.4"]),
            ("upf-0", "Open5GS UPF", NodeType.CORE_UPF, ["10.53.1.2", "10.45.0.1"]),
            ("lmf-0", "5GC LMF", NodeType.CORE_LMF, ["10.53.1.9"]),
            ("ntpf-0", f"NTPF ({self.cfg.nf.name})", NodeType.CORE_NTPF, [self.cfg.nf.advertised_ip]),
        ]
        for nid, name, ntype, ips in core_defs:
            self.store.upsert_node(
                NetworkNode(
                    node_id=nid,
                    name=name,
                    node_type=ntype,
                    platform_id=plat_id,
                    plmn=self.cfg.nf.plmn,
                    tac=7,
                    ip_addresses=ips,
                    ttl_seconds=120,
                ),
                emit_event=False,
            )
        for lid, src, dst, iface in [
            ("sbi:amf-0->nrf-0", "amf-0", "nrf-0", InterfaceType.SBI),
            ("sbi:smf-0->nrf-0", "smf-0", "nrf-0", InterfaceType.SBI),
            ("sbi:lmf-0->nrf-0", "lmf-0", "nrf-0", InterfaceType.SBI),
            ("sbi:ntpf-0->nrf-0", "ntpf-0", "nrf-0", InterfaceType.SBI),
            ("sbi:lmf-0->ntpf-0", "lmf-0", "ntpf-0", InterfaceType.SBI),
            ("sbi:amf-0->smf-0", "amf-0", "smf-0", InterfaceType.SBI),
            ("n4:smf-0->upf-0", "smf-0", "upf-0", InterfaceType.N4),
        ]:
            self.store.upsert_link(
                TopologyLink(link_id=lid, source_node_id=src, target_node_id=dst, interface_type=iface),
                emit_event=False,
            )

    # ------------------------------------------------------------------
    # Scenario 1: Baseline 5G SA Split RAN
    # ------------------------------------------------------------------
    def _build_baseline_sa(self) -> None:
        o = self.cfg.reference_origin
        self._add_core_cluster("plat-core", "5GC Portable Core Kit", o.lat, o.lon, o.alt_m)
        self.store.upsert_platform(
            Platform(
                platform_id="plat-ran-site",
                name="Modular gNB Shelter-01",
                platform_type=PlatformType.PORTABLE_KIT,
                position=GeoPosition(lat=o.lat + 0.0012, lon=o.lon + 0.0025, alt_m=o.alt_m + 10.0),
                uncertainty=PositionUncertainty(horizontal_m=1.5, vertical_m=2.5),
                fix_source=PositionFixSource.GNSS,
            ),
            emit_event=False,
        )
        for nid, name, ntype, ips, du_id in [
            ("cu-cp-411", "OCUDU CU-CP (411)", NodeType.CU_CP, ["10.53.1.10"], None),
            ("cu-up-411", "OCUDU CU-UP (411)", NodeType.CU_UP, ["10.53.1.11", "10.53.2.11"], None),
            ("du-411-0", "OCUDU DU-0", NodeType.DU, ["10.53.1.12", "10.53.2.12"], 0),
            ("ru-411-0", "O-RU / ZMQ RF-0", NodeType.RU, ["10.53.1.15"], 0),
        ]:
            self.store.upsert_node(
                NetworkNode(
                    node_id=nid,
                    name=name,
                    node_type=ntype,
                    platform_id="plat-ran-site",
                    plmn=self.cfg.nf.plmn,
                    tac=7,
                    gnb_id=411,
                    gnb_du_id=du_id,
                    ip_addresses=ips,
                    ttl_seconds=120,
                ),
                emit_event=False,
            )

        cell_id = "00101-0x66c000"
        self.store.upsert_cell(
            CellInfo(
                cell_id=cell_id,
                nr_cgi="00101-0x00066c000",
                pci=1,
                plmn="00101",
                tac=7,
                dl_arfcn=632628,
                band=78,
                bandwidth_mhz=20,
                scs_khz=30,
                du_node_id="du-411-0",
                ru_node_id="ru-411-0",
                cu_cp_node_id="cu-cp-411",
                sector=SectorGeometry(azimuth_deg=85.0, beamwidth_deg=120.0, range_m=950.0),
                attached_ue_ids=["ue-001010123456780"],
            ),
            emit_event=False,
        )
        self.store.upsert_node(
            NetworkNode(
                node_id="ue-001010123456780",
                name="Duranta UE-01",
                node_type=NodeType.UE,
                plmn="00101",
                tac=7,
                supi="imsi-001010123456780",
                ip_addresses=["10.45.0.2", "10.53.1.20"],
                serving_cell_id=cell_id,
                position=GeoPosition(lat=o.lat + 0.0022, lon=o.lon + 0.0068, alt_m=o.alt_m + 1.5),
                velocity=Velocity3D(speed_mps=8.5, heading_deg=140.0),
                uncertainty=PositionUncertainty(horizontal_m=4.0, vertical_m=6.0),
                fix_source=PositionFixSource.LMF_NRPPA,
                ttl_seconds=120,
            ),
            emit_event=False,
        )

        for lid, src, dst, iface, cid in [
            ("n2:cu-cp-411->amf-0", "cu-cp-411", "amf-0", InterfaceType.N2, None),
            ("n3:cu-up-411->upf-0", "cu-up-411", "upf-0", InterfaceType.N3, None),
            ("e1:cu-cp-411->cu-up-411", "cu-cp-411", "cu-up-411", InterfaceType.E1, None),
            ("f1c:cu-cp-411->du-411-0", "cu-cp-411", "du-411-0", InterfaceType.F1_C, None),
            ("f1u:cu-up-411->du-411-0", "cu-up-411", "du-411-0", InterfaceType.F1_U, None),
            ("ofh:du-411-0->ru-411-0", "du-411-0", "ru-411-0", InterfaceType.O_FH, cell_id),
            ("uu:ru-411-0->ue-001010123456780", "ru-411-0", "ue-001010123456780", InterfaceType.UU_ACCESS, cell_id),
        ]:
            self.store.upsert_link(
                TopologyLink(link_id=lid, source_node_id=src, target_node_id=dst, interface_type=iface, cell_id=cid),
                emit_event=False,
            )

        self.store.upsert_geofence(
            GeofenceZone(
                zone_id="gf-baseline-aoi",
                name="Primary n78 Sector AOI",
                center_lat=o.lat + 0.0016,
                center_lon=o.lon + 0.0055,
                radius_m=550.0,
                zone_type="COVERAGE_AOI",
            )
        )

    # ------------------------------------------------------------------
    # Scenario 2: 2-Hop Mobile IAB Convoy (Ground + Airborne UAV)
    # ------------------------------------------------------------------
    def _build_iab_2hop_convoy(self) -> None:
        o = self.cfg.reference_origin
        # Platform 0: Mobile Command Center (Core + Donor CU + Donor DU + RU)
        self._add_core_cluster("plat-donor-cmd", "Command Vehicle (Core + Donor)", o.lat, o.lon, o.alt_m)
        for nid, name, ntype, ips, du_id, bap in [
            ("cu-cp-411", "Donor CU-CP (411)", NodeType.CU_CP, ["10.53.1.10"], None, None),
            ("cu-up-411", "Donor CU-UP (411)", NodeType.CU_UP, ["10.53.1.11", "10.53.2.11"], None, None),
            ("du-donor-0", "Donor-DU (BAP 0x001)", NodeType.DONOR_DU, ["10.53.1.12", "10.53.3.1"], 0, 1),
            ("ru-donor-0", "Donor RU (n78)", NodeType.RU, ["10.53.1.15"], 0, None),
        ]:
            self.store.upsert_node(
                NetworkNode(
                    node_id=nid,
                    name=name,
                    node_type=ntype,
                    platform_id="plat-donor-cmd",
                    plmn="00101",
                    tac=7,
                    gnb_id=411,
                    gnb_du_id=du_id,
                    bap_address=bap,
                    ip_addresses=ips,
                    ttl_seconds=120,
                ),
                emit_event=False,
            )

        # Platform 1: Hop-1 Ground Relay Vehicle (IAB-MT-1 + IAB-DU-1 + RU-1)
        self.store.upsert_platform(
            Platform(
                platform_id="plat-iab1-veh",
                name="Relay Vehicle Alpha (Hop-1 IAB)",
                platform_type=PlatformType.GROUND_VEHICLE,
                position=GeoPosition(lat=o.lat + 0.0020, lon=o.lon + 0.0055, alt_m=o.alt_m + 4.0),
                velocity=Velocity3D(speed_mps=6.0, heading_deg=72.0),
                uncertainty=PositionUncertainty(horizontal_m=1.8, vertical_m=2.5),
                fix_source=PositionFixSource.RTK_GNSS,
            ),
            emit_event=False,
        )
        for nid, name, ntype, ips, du_id, supi, scell in [
            ("iab-mt-1", "IAB-MT-1 (0x002)", NodeType.IAB_MT, ["10.53.3.10"], None, "imsi-001010123456780", "00101-0x66c000"),
            ("iab-du-1", "IAB-DU-1 (0x002)", NodeType.IAB_DU, ["10.53.3.10"], 1, None, None),
            ("ru-iab-1", "IAB-1 RU (n78)", NodeType.RU, ["10.53.3.10"], 1, None, None),
        ]:
            self.store.upsert_node(
                NetworkNode(
                    node_id=nid,
                    name=name,
                    node_type=ntype,
                    platform_id="plat-iab1-veh",
                    plmn="00101",
                    tac=7,
                    gnb_id=411,
                    gnb_du_id=du_id,
                    bap_address=2 if ntype != NodeType.RU else None,
                    supi=supi,
                    serving_cell_id=scell,
                    ip_addresses=ips,
                    ttl_seconds=120,
                ),
                emit_event=False,
            )

        # Platform 2: Hop-2 Airborne UAV Relay (IAB-MT-2 + IAB-DU-2 + RU-2) at 120m AGL
        self.store.upsert_platform(
            Platform(
                platform_id="plat-iab2-uav",
                name="Relay UAV Condor-2 (Hop-2 IAB)",
                platform_type=PlatformType.AIRBORNE_UAV,
                position=GeoPosition(lat=o.lat + 0.0046, lon=o.lon + 0.0110, alt_m=o.alt_m + 120.0),
                velocity=Velocity3D(speed_mps=14.0, heading_deg=110.0),
                uncertainty=PositionUncertainty(horizontal_m=2.5, vertical_m=4.0),
                fix_source=PositionFixSource.INS,
            ),
            emit_event=False,
        )
        for nid, name, ntype, ips, du_id, supi, scell in [
            ("iab-mt-2", "IAB-MT-2 (0x003)", NodeType.IAB_MT, ["10.53.3.11"], None, "imsi-001010123456781", "00101-0x66c002"),
            ("iab-du-2", "IAB-DU-2 (0x003)", NodeType.IAB_DU, ["10.53.3.11"], 2, None, None),
            ("ru-iab-2", "IAB-2 UAV RU (n78)", NodeType.RU, ["10.53.3.11"], 2, None, None),
        ]:
            self.store.upsert_node(
                NetworkNode(
                    node_id=nid,
                    name=name,
                    node_type=ntype,
                    platform_id="plat-iab2-uav",
                    plmn="00101",
                    tac=7,
                    gnb_id=411,
                    gnb_du_id=du_id,
                    bap_address=3 if ntype != NodeType.RU else None,
                    supi=supi,
                    serving_cell_id=scell,
                    ip_addresses=ips,
                    ttl_seconds=120,
                ),
                emit_event=False,
            )

        # Cells
        self.store.upsert_cell(
            CellInfo(
                cell_id="00101-0x66c000",
                nr_cgi="00101-0x00066c000",
                pci=1,
                du_node_id="du-donor-0",
                ru_node_id="ru-donor-0",
                cu_cp_node_id="cu-cp-411",
                iab_support=True,
                sector=SectorGeometry(azimuth_deg=65.0, beamwidth_deg=120.0, range_m=950.0),
                attached_ue_ids=["iab-mt-1", "ue-field-03"],
            ),
            emit_event=False,
        )
        self.store.upsert_cell(
            CellInfo(
                cell_id="00101-0x66c002",
                nr_cgi="00101-0x00066c002",
                pci=2,
                du_node_id="iab-du-1",
                ru_node_id="ru-iab-1",
                cu_cp_node_id="cu-cp-411",
                iab_support=True,
                sector=SectorGeometry(azimuth_deg=60.0, beamwidth_deg=130.0, range_m=850.0),
                attached_ue_ids=["iab-mt-2", "ue-field-02"],
            ),
            emit_event=False,
        )
        self.store.upsert_cell(
            CellInfo(
                cell_id="00101-0x66c003",
                nr_cgi="00101-0x00066c003",
                pci=3,
                du_node_id="iab-du-2",
                ru_node_id="ru-iab-2",
                cu_cp_node_id="cu-cp-411",
                iab_support=False,
                sector=SectorGeometry(azimuth_deg=0.0, beamwidth_deg=360.0, range_m=700.0, omni=True),
                attached_ue_ids=["ue-field-01"],
            ),
            emit_event=False,
        )

        # Access UEs
        for nid, name, supi, ip, scell, dlat, dlon, spd, hdg, fsrc in [
            ("ue-field-01", "Forward Recon UE-01", "imsi-001010123456782", "10.45.0.3", "00101-0x66c003", 0.0056, 0.0138, 4.5, 45.0, PositionFixSource.LMF_NRPPA),
            ("ue-field-02", "Convoy Medic UE-02", "imsi-001010123456783", "10.45.0.4", "00101-0x66c002", 0.0005, 0.0078, 5.2, 85.0, PositionFixSource.GNSS),
            ("ue-field-03", "Scout Drone UE-03", "imsi-001010123456784", "10.45.0.5", "00101-0x66c000", -0.0012, 0.0036, 9.0, 35.0, PositionFixSource.LMF_LPP),
        ]:
            self.store.upsert_node(
                NetworkNode(
                    node_id=nid,
                    name=name,
                    node_type=NodeType.UE,
                    plmn="00101",
                    tac=7,
                    supi=supi,
                    ip_addresses=[ip],
                    serving_cell_id=scell,
                    position=GeoPosition(lat=o.lat + dlat, lon=o.lon + dlon, alt_m=o.alt_m + (45.0 if "Drone" in name else 1.5)),
                    velocity=Velocity3D(speed_mps=spd, heading_deg=hdg),
                    uncertainty=PositionUncertainty(horizontal_m=6.0, vertical_m=8.0),
                    fix_source=fsrc,
                    ttl_seconds=120,
                ),
                emit_event=False,
            )

        # Links
        links = [
            ("n2:cu-cp-411->amf-0", "cu-cp-411", "amf-0", InterfaceType.N2, None, None),
            ("n3:cu-up-411->upf-0", "cu-up-411", "upf-0", InterfaceType.N3, None, None),
            ("e1:cu-cp-411->cu-up-411", "cu-cp-411", "cu-up-411", InterfaceType.E1, None, None),
            ("f1c:cu-cp-411->du-donor-0", "cu-cp-411", "du-donor-0", InterfaceType.F1_C, None, None),
            ("f1u:cu-up-411->du-donor-0", "cu-up-411", "du-donor-0", InterfaceType.F1_U, None, None),
            ("ofh:du-donor-0->ru-donor-0", "du-donor-0", "ru-donor-0", InterfaceType.O_FH, "00101-0x66c000", None),
            ("bh-mcg:ru-donor-0->iab-mt-1", "ru-donor-0", "iab-mt-1", InterfaceType.UU_BH_MCG, "00101-0x66c000", 1),
            ("ipc:iab-mt-1->iab-du-1", "iab-mt-1", "iab-du-1", InterfaceType.COLOCATED_IPC, None, None),
            ("ofh:iab-du-1->ru-iab-1", "iab-du-1", "ru-iab-1", InterfaceType.O_FH, "00101-0x66c002", None),
            ("bh-mcg:ru-iab-1->iab-mt-2", "ru-iab-1", "iab-mt-2", InterfaceType.UU_BH_MCG, "00101-0x66c002", 1),
            ("ipc:iab-mt-2->iab-du-2", "iab-mt-2", "iab-du-2", InterfaceType.COLOCATED_IPC, None, None),
            ("ofh:iab-du-2->ru-iab-2", "iab-du-2", "ru-iab-2", InterfaceType.O_FH, "00101-0x66c003", None),
            ("uu:ru-iab-2->ue-field-01", "ru-iab-2", "ue-field-01", InterfaceType.UU_ACCESS, "00101-0x66c003", None),
            ("uu:ru-iab-1->ue-field-02", "ru-iab-1", "ue-field-02", InterfaceType.UU_ACCESS, "00101-0x66c002", None),
            ("uu:ru-donor-0->ue-field-03", "ru-donor-0", "ue-field-03", InterfaceType.UU_ACCESS, "00101-0x66c000", None),
        ]
        for lid, src, dst, iface, cid, rlc in links:
            self.store.upsert_link(
                TopologyLink(
                    link_id=lid,
                    source_node_id=src,
                    target_node_id=dst,
                    interface_type=iface,
                    cell_id=cid,
                    bap_rlc_channel_id=rlc,
                ),
                emit_event=False,
            )

        # BAP Routes
        self.store.upsert_iab_route(
            IabRoute(
                route_id="bap:0x001->0x002:p0",
                bap_routing_id="0x00800",
                source_bap_address=1,
                dest_bap_address=2,
                path_id=0,
                path_role="MCG_PRIMARY",
                state="ACTIVE",
                hop_node_ids=["du-donor-0", "ru-donor-0", "iab-mt-1", "iab-du-1"],
                hop_bap_addresses=[1, 2],
                hop_count=1,
                f1_terminating_cu_id="cu-cp-411",
                tnl_ipv4_addrs=["10.53.3.10"],
            ),
            emit_event=False,
        )
        self.store.upsert_iab_route(
            IabRoute(
                route_id="bap:0x001->0x003:p0",
                bap_routing_id="0x00c00",
                source_bap_address=1,
                dest_bap_address=3,
                path_id=0,
                path_role="MCG_PRIMARY",
                state="ACTIVE",
                hop_node_ids=[
                    "du-donor-0",
                    "ru-donor-0",
                    "iab-mt-1",
                    "iab-du-1",
                    "ru-iab-1",
                    "iab-mt-2",
                    "iab-du-2",
                ],
                hop_bap_addresses=[1, 2, 3],
                hop_count=2,
                f1_terminating_cu_id="cu-cp-411",
                tnl_ipv4_addrs=["10.53.3.11"],
            ),
            emit_event=False,
        )

        self.store.upsert_geofence(
            GeofenceZone(
                zone_id="gf-forward-ops",
                name="Forward Relay Operations Box",
                center_lat=o.lat + 0.0048,
                center_lon=o.lon + 0.0120,
                radius_m=520.0,
                zone_type="MISSION_BOX",
            )
        )
        self.store.upsert_geofence(
            GeofenceZone(
                zone_id="gf-donor-core",
                name="Command Donor Perimeter",
                center_lat=o.lat + 0.0004,
                center_lon=o.lon + 0.0010,
                radius_m=380.0,
                zone_type="COVERAGE_AOI",
            )
        )

    # ------------------------------------------------------------------
    # Scenario 3: Rel-18 Mobile IAB Inter-Donor Migration
    # ------------------------------------------------------------------
    def _build_miab_interdonor(self) -> None:
        o = self.cfg.reference_origin
        self._add_core_cluster("plat-core-hub", "Regional 5G Core Hub", o.lat - 0.0025, o.lon + 0.006, o.alt_m)

        # Donor 1 (F1-Terminating Anchor CU-411)
        self.store.upsert_platform(
            Platform(
                platform_id="plat-donor-1",
                name="Donor Tower West (gNB 411)",
                platform_type=PlatformType.FIXED_SITE,
                position=GeoPosition(lat=o.lat + 0.001, lon=o.lon + 0.001, alt_m=o.alt_m + 25.0),
                fix_source=PositionFixSource.STATIC,
            ),
            emit_event=False,
        )
        # Donor 2 (Target Non-F1-Terminating CU-412)
        self.store.upsert_platform(
            Platform(
                platform_id="plat-donor-2",
                name="Donor Tower East (gNB 412)",
                platform_type=PlatformType.FIXED_SITE,
                position=GeoPosition(lat=o.lat + 0.001, lon=o.lon + 0.013, alt_m=o.alt_m + 25.0),
                fix_source=PositionFixSource.STATIC,
            ),
            emit_event=False,
        )
        # Mobile IAB Transit Vehicle
        self.store.upsert_platform(
            Platform(
                platform_id="plat-miab-bus",
                name="Rel-18 mIAB Transit Vehicle",
                platform_type=PlatformType.GROUND_VEHICLE,
                position=GeoPosition(lat=o.lat + 0.0032, lon=o.lon + 0.0038, alt_m=o.alt_m + 3.5),
                velocity=Velocity3D(speed_mps=12.0, heading_deg=90.0),
                uncertainty=PositionUncertainty(horizontal_m=1.5, vertical_m=2.0),
                fix_source=PositionFixSource.RTK_GNSS,
            ),
            emit_event=False,
        )

        nodes = [
            NetworkNode(node_id="cu-cp-411", name="Donor-1 CU-CP (F1-Anchor)", node_type=NodeType.CU_CP, platform_id="plat-donor-1", gnb_id=411, ip_addresses=["10.53.1.10"], ttl_seconds=120),
            NetworkNode(node_id="cu-up-411", name="Donor-1 CU-UP", node_type=NodeType.CU_UP, platform_id="plat-donor-1", gnb_id=411, ip_addresses=["10.53.1.11", "10.53.2.11"], ttl_seconds=120),
            NetworkNode(node_id="du-donor-1", name="Donor-DU-1 (0x001)", node_type=NodeType.DONOR_DU, platform_id="plat-donor-1", gnb_id=411, gnb_du_id=0, bap_address=1, ip_addresses=["10.53.1.12", "10.53.3.1"], ttl_seconds=120),
            NetworkNode(node_id="ru-donor-1", name="Donor-1 RU (PCI 1)", node_type=NodeType.RU, platform_id="plat-donor-1", gnb_id=411, gnb_du_id=0, ttl_seconds=120),
            NetworkNode(node_id="cu-cp-412", name="Donor-2 CU-CP (Target)", node_type=NodeType.CU_CP, platform_id="plat-donor-2", gnb_id=412, ip_addresses=["10.53.1.30"], ttl_seconds=120),
            NetworkNode(node_id="cu-up-412", name="Donor-2 CU-UP", node_type=NodeType.CU_UP, platform_id="plat-donor-2", gnb_id=412, ip_addresses=["10.53.1.31"], ttl_seconds=120),
            NetworkNode(node_id="du-donor-2", name="Donor-DU-2 (0x005)", node_type=NodeType.DONOR_DU, platform_id="plat-donor-2", gnb_id=412, gnb_du_id=0, bap_address=5, ip_addresses=["10.53.1.32", "10.53.4.1"], ttl_seconds=120),
            NetworkNode(node_id="ru-donor-2", name="Donor-2 RU (PCI 10)", node_type=NodeType.RU, platform_id="plat-donor-2", gnb_id=412, gnb_du_id=0, ttl_seconds=120),
            NetworkNode(node_id="miab-mt-1", name="mIAB-MT (0x002)", node_type=NodeType.MIAB_MT, platform_id="plat-miab-bus", bap_address=2, supi="imsi-001010123456780", serving_cell_id="00101-0x66c000", ip_addresses=["10.53.3.10"], ttl_seconds=120),
            NetworkNode(node_id="miab-du-1", name="mIAB-DU (PCI 20)", node_type=NodeType.MIAB_DU, platform_id="plat-miab-bus", gnb_id=411, gnb_du_id=32, bap_address=2, ip_addresses=["10.53.3.10"], ttl_seconds=120),
            NetworkNode(node_id="ru-miab-1", name="mIAB Cabin RU", node_type=NodeType.RU, platform_id="plat-miab-bus", gnb_id=411, gnb_du_id=32, ttl_seconds=120),
            NetworkNode(node_id="ue-pax-1", name="Onboard UE-Pax-1", node_type=NodeType.UE, platform_id="plat-miab-bus", supi="imsi-001010123456785", serving_cell_id="00101-0x66c020", ip_addresses=["10.45.0.10"], ttl_seconds=120),
            NetworkNode(node_id="ue-pax-2", name="Onboard UE-Pax-2", node_type=NodeType.UE, platform_id="plat-miab-bus", supi="imsi-001010123456786", serving_cell_id="00101-0x66c020", ip_addresses=["10.45.0.11"], ttl_seconds=120),
        ]
        for n in nodes:
            self.store.upsert_node(n, emit_event=False)

        for cell in [
            CellInfo(cell_id="00101-0x66c000", nr_cgi="00101-0x00066c000", pci=1, du_node_id="du-donor-1", ru_node_id="ru-donor-1", cu_cp_node_id="cu-cp-411", iab_support=True, mobile_iab_support=True, sector=SectorGeometry(azimuth_deg=65.0, beamwidth_deg=120.0, range_m=950.0), attached_ue_ids=["miab-mt-1"]),
            CellInfo(cell_id="00101-0x670000", nr_cgi="00101-0x000670000", pci=10, du_node_id="du-donor-2", ru_node_id="ru-donor-2", cu_cp_node_id="cu-cp-412", iab_support=True, mobile_iab_support=True, sector=SectorGeometry(azimuth_deg=295.0, beamwidth_deg=120.0, range_m=950.0), attached_ue_ids=[]),
            CellInfo(cell_id="00101-0x66c020", nr_cgi="00101-0x00066c020", pci=20, du_node_id="miab-du-1", ru_node_id="ru-miab-1", cu_cp_node_id="cu-cp-411", mobile_iab_cell=True, sector=SectorGeometry(azimuth_deg=0.0, beamwidth_deg=360.0, range_m=280.0, omni=True), attached_ue_ids=["ue-pax-1", "ue-pax-2"]),
        ]:
            self.store.upsert_cell(cell, emit_event=False)

        for lid, src, dst, iface, cid in [
            ("n2:cu-cp-411->amf-0", "cu-cp-411", "amf-0", InterfaceType.N2, None),
            ("n2:cu-cp-412->amf-0", "cu-cp-412", "amf-0", InterfaceType.N2, None),
            ("n3:cu-up-411->upf-0", "cu-up-411", "upf-0", InterfaceType.N3, None),
            ("n3:cu-up-412->upf-0", "cu-up-412", "upf-0", InterfaceType.N3, None),
            ("xnc:cu-cp-411->cu-cp-412", "cu-cp-411", "cu-cp-412", InterfaceType.XN_C, None),
            ("e1:cu-cp-411->cu-up-411", "cu-cp-411", "cu-up-411", InterfaceType.E1, None),
            ("e1:cu-cp-412->cu-up-412", "cu-cp-412", "cu-up-412", InterfaceType.E1, None),
            ("f1c:cu-cp-411->du-donor-1", "cu-cp-411", "du-donor-1", InterfaceType.F1_C, None),
            ("f1u:cu-up-411->du-donor-1", "cu-up-411", "du-donor-1", InterfaceType.F1_U, None),
            ("f1c:cu-cp-412->du-donor-2", "cu-cp-412", "du-donor-2", InterfaceType.F1_C, None),
            ("f1u:cu-up-412->du-donor-2", "cu-up-412", "du-donor-2", InterfaceType.F1_U, None),
            ("ofh:du-donor-1->ru-donor-1", "du-donor-1", "ru-donor-1", InterfaceType.O_FH, "00101-0x66c000"),
            ("ofh:du-donor-2->ru-donor-2", "du-donor-2", "ru-donor-2", InterfaceType.O_FH, "00101-0x670000"),
            ("bh-mcg:miab-active", "ru-donor-1", "miab-mt-1", InterfaceType.UU_BH_MCG, "00101-0x66c000"),
            ("ipc:miab-mt-1->miab-du-1", "miab-mt-1", "miab-du-1", InterfaceType.COLOCATED_IPC, None),
            ("ofh:miab-du-1->ru-miab-1", "miab-du-1", "ru-miab-1", InterfaceType.O_FH, "00101-0x66c020"),
            ("uu:ru-miab-1->ue-pax-1", "ru-miab-1", "ue-pax-1", InterfaceType.UU_ACCESS, "00101-0x66c020"),
            ("uu:ru-miab-1->ue-pax-2", "ru-miab-1", "ue-pax-2", InterfaceType.UU_ACCESS, "00101-0x66c020"),
        ]:
            self.store.upsert_link(
                TopologyLink(link_id=lid, source_node_id=src, target_node_id=dst, interface_type=iface, cell_id=cid),
                emit_event=False,
            )

        self.store.upsert_iab_route(
            IabRoute(
                route_id="bap:miab-anchor:p0",
                bap_routing_id="0x00800",
                source_bap_address=1,
                dest_bap_address=2,
                path_id=0,
                path_role="MCG_PRIMARY",
                state="ACTIVE",
                hop_node_ids=["du-donor-1", "ru-donor-1", "miab-mt-1", "miab-du-1"],
                hop_bap_addresses=[1, 2],
                hop_count=1,
                f1_terminating_cu_id="cu-cp-411",
                tnl_ipv4_addrs=["10.53.3.10"],
            ),
            emit_event=False,
        )
        self.store.upsert_geofence(
            GeofenceZone(
                zone_id="gf-xn-handover",
                name="Inter-Donor Xn Handover Boundary",
                center_lat=o.lat + 0.0032,
                center_lon=o.lon + 0.0075,
                radius_m=220.0,
                zone_type="HANDOVER_TRIGGER",
            )
        )

    # ------------------------------------------------------------------
    # Scenario 4: NR-DC Dual-Parent Resilient IAB
    # ------------------------------------------------------------------
    def _build_nrdc_dual_parent(self) -> None:
        o = self.cfg.reference_origin
        self._add_core_cluster("plat-nrdc-core", "5GC Core Cluster", o.lat - 0.0022, o.lon + 0.0045, o.alt_m)
        self.store.upsert_platform(
            Platform(platform_id="plat-mcg", name="MCG Master Donor (gNB 411)", platform_type=PlatformType.FIXED_SITE, position=GeoPosition(lat=o.lat + 0.001, lon=o.lon + 0.001, alt_m=o.alt_m + 20.0), fix_source=PositionFixSource.STATIC),
            emit_event=False,
        )
        self.store.upsert_platform(
            Platform(platform_id="plat-scg", name="SCG Secondary Donor (gNB 412)", platform_type=PlatformType.FIXED_SITE, position=GeoPosition(lat=o.lat + 0.001, lon=o.lon + 0.009, alt_m=o.alt_m + 20.0), fix_source=PositionFixSource.STATIC),
            emit_event=False,
        )
        self.store.upsert_platform(
            Platform(platform_id="plat-nrdc-iab", name="Dual-Parent Mobile IAB Unit", platform_type=PlatformType.GROUND_VEHICLE, position=GeoPosition(lat=o.lat + 0.0045, lon=o.lon + 0.005, alt_m=o.alt_m + 5.0), velocity=Velocity3D(speed_mps=5.0, heading_deg=90.0), fix_source=PositionFixSource.RTK_GNSS),
            emit_event=False,
        )

        for n in [
            NetworkNode(node_id="cu-cp-mn", name="MN CU-CP (411)", node_type=NodeType.CU_CP, platform_id="plat-mcg", gnb_id=411, ip_addresses=["10.53.1.10"], ttl_seconds=120),
            NetworkNode(node_id="cu-up-mn", name="MN CU-UP (411)", node_type=NodeType.CU_UP, platform_id="plat-mcg", gnb_id=411, ip_addresses=["10.53.1.11"], ttl_seconds=120),
            NetworkNode(node_id="du-mcg", name="MCG Donor-DU (0x001)", node_type=NodeType.DONOR_DU, platform_id="plat-mcg", gnb_id=411, gnb_du_id=0, bap_address=1, ip_addresses=["10.53.3.1"], ttl_seconds=120),
            NetworkNode(node_id="ru-mcg", name="MCG Donor RU", node_type=NodeType.RU, platform_id="plat-mcg", gnb_id=411, gnb_du_id=0, ttl_seconds=120),
            NetworkNode(node_id="cu-cp-sn", name="SN CU-CP (412)", node_type=NodeType.CU_CP, platform_id="plat-scg", gnb_id=412, ip_addresses=["10.53.1.30"], ttl_seconds=120),
            NetworkNode(node_id="du-scg", name="SCG Donor-DU (0x005)", node_type=NodeType.DONOR_DU, platform_id="plat-scg", gnb_id=412, gnb_du_id=0, bap_address=5, ip_addresses=["10.53.4.1"], ttl_seconds=120),
            NetworkNode(node_id="ru-scg", name="SCG Donor RU", node_type=NodeType.RU, platform_id="plat-scg", gnb_id=412, gnb_du_id=0, ttl_seconds=120),
            NetworkNode(node_id="iab-mt-nrdc", name="NR-DC IAB-MT (0x002)", node_type=NodeType.IAB_MT, platform_id="plat-nrdc-iab", bap_address=2, supi="imsi-001010123456780", serving_cell_id="00101-0x66c000", ip_addresses=["10.53.3.10", "10.53.4.10"], ttl_seconds=120),
            NetworkNode(node_id="iab-du-nrdc", name="NR-DC IAB-DU (0x002)", node_type=NodeType.IAB_DU, platform_id="plat-nrdc-iab", gnb_id=411, gnb_du_id=1, bap_address=2, ip_addresses=["10.53.3.10"], ttl_seconds=120),
            NetworkNode(node_id="ru-nrdc", name="NR-DC IAB RU", node_type=NodeType.RU, platform_id="plat-nrdc-iab", gnb_id=411, gnb_du_id=1, ttl_seconds=120),
            NetworkNode(node_id="ue-nrdc-01", name="Mission-Critical UE", node_type=NodeType.UE, supi="imsi-001010123456788", serving_cell_id="00101-0x66c002", ip_addresses=["10.45.0.20"], position=GeoPosition(lat=o.lat + 0.0062, lon=o.lon + 0.0055, alt_m=o.alt_m + 1.5), velocity=Velocity3D(speed_mps=4.0, heading_deg=100.0), fix_source=PositionFixSource.LMF_NRPPA, ttl_seconds=120),
        ]:
            self.store.upsert_node(n, emit_event=False)

        for c in [
            CellInfo(cell_id="00101-0x66c000", nr_cgi="00101-0x00066c000", pci=1, du_node_id="du-mcg", ru_node_id="ru-mcg", cu_cp_node_id="cu-cp-mn", iab_support=True, sector=SectorGeometry(azimuth_deg=40.0, beamwidth_deg=110.0, range_m=900.0), attached_ue_ids=["iab-mt-nrdc"]),
            CellInfo(cell_id="00101-0x670000", nr_cgi="00101-0x000670000", pci=10, du_node_id="du-scg", ru_node_id="ru-scg", cu_cp_node_id="cu-cp-sn", iab_support=True, sector=SectorGeometry(azimuth_deg=320.0, beamwidth_deg=110.0, range_m=900.0), attached_ue_ids=["iab-mt-nrdc"]),
            CellInfo(cell_id="00101-0x66c002", nr_cgi="00101-0x00066c002", pci=2, du_node_id="iab-du-nrdc", ru_node_id="ru-nrdc", cu_cp_node_id="cu-cp-mn", iab_support=False, sector=SectorGeometry(azimuth_deg=0.0, beamwidth_deg=360.0, range_m=600.0, omni=True), attached_ue_ids=["ue-nrdc-01"]),
        ]:
            self.store.upsert_cell(c, emit_event=False)

        for lid, src, dst, iface, cid, metric in [
            ("n2:cu-cp-mn->amf-0", "cu-cp-mn", "amf-0", InterfaceType.N2, None, 1),
            ("n3:cu-up-mn->upf-0", "cu-up-mn", "upf-0", InterfaceType.N3, None, 1),
            ("e1:cu-cp-mn->cu-up-mn", "cu-cp-mn", "cu-up-mn", InterfaceType.E1, None, 1),
            ("xnc:cu-cp-mn->cu-cp-sn", "cu-cp-mn", "cu-cp-sn", InterfaceType.XN_C, None, 1),
            ("xnu:cu-up-mn->du-scg", "cu-up-mn", "du-scg", InterfaceType.XN_U, None, 2),
            ("f1c:cu-cp-mn->du-mcg", "cu-cp-mn", "du-mcg", InterfaceType.F1_C, None, 1),
            ("f1u:cu-up-mn->du-mcg", "cu-up-mn", "du-mcg", InterfaceType.F1_U, None, 1),
            ("f1c:cu-cp-sn->du-scg", "cu-cp-sn", "du-scg", InterfaceType.F1_C, None, 1),
            ("ofh:du-mcg->ru-mcg", "du-mcg", "ru-mcg", InterfaceType.O_FH, "00101-0x66c000", 1),
            ("ofh:du-scg->ru-scg", "du-scg", "ru-scg", InterfaceType.O_FH, "00101-0x670000", 1),
            ("bh-mcg:ru-mcg->iab-mt-nrdc", "ru-mcg", "iab-mt-nrdc", InterfaceType.UU_BH_MCG, "00101-0x66c000", 1),
            ("bh-scg:ru-scg->iab-mt-nrdc", "ru-scg", "iab-mt-nrdc", InterfaceType.UU_BH_SCG, "00101-0x670000", 2),
            ("ipc:iab-mt-nrdc->iab-du-nrdc", "iab-mt-nrdc", "iab-du-nrdc", InterfaceType.COLOCATED_IPC, None, 1),
            ("ofh:iab-du-nrdc->ru-nrdc", "iab-du-nrdc", "ru-nrdc", InterfaceType.O_FH, "00101-0x66c002", 1),
            ("uu:ru-nrdc->ue-nrdc-01", "ru-nrdc", "ue-nrdc-01", InterfaceType.UU_ACCESS, "00101-0x66c002", 1),
        ]:
            self.store.upsert_link(
                TopologyLink(link_id=lid, source_node_id=src, target_node_id=dst, interface_type=iface, cell_id=cid, metric=metric),
                emit_event=False,
            )

        self.store.upsert_iab_route(
            IabRoute(route_id="bap:nrdc-mcg:p0", bap_routing_id="0x00800", source_bap_address=1, dest_bap_address=2, path_id=0, path_role="MCG_PRIMARY", state="ACTIVE", hop_node_ids=["du-mcg", "ru-mcg", "iab-mt-nrdc", "iab-du-nrdc"], hop_bap_addresses=[1, 2], hop_count=1, f1_terminating_cu_id="cu-cp-mn", tnl_ipv4_addrs=["10.53.3.10"]),
            emit_event=False,
        )
        self.store.upsert_iab_route(
            IabRoute(route_id="bap:nrdc-scg:p1", bap_routing_id="0x00801", source_bap_address=5, dest_bap_address=2, path_id=1, path_role="SCG_SECONDARY", state="ACTIVE", hop_node_ids=["du-scg", "ru-scg", "iab-mt-nrdc", "iab-du-nrdc"], hop_bap_addresses=[5, 2], hop_count=1, f1_terminating_cu_id="cu-cp-mn", non_f1_terminating_cu_id="cu-cp-sn", dscp_list=[46], tnl_ipv4_addrs=["10.53.4.10"]),
            emit_event=False,
        )

    # ------------------------------------------------------------------
    # Interactive Actions (Handover / BH-RLF / Failover)
    # ------------------------------------------------------------------
    def perform_action(self, action: str) -> dict[str, Any]:
        sc = self.store.active_scenario
        if action == "trigger_handover":
            if sc == "miab-interdonor":
                return self._toggle_miab_donor_handover()
            if sc == "iab-2hop-convoy":
                return self._toggle_hop2_parent_handover()
            return {"ok": False, "message": f"Handover action not applicable in '{sc}'"}

        if action in ("cut_bh_link", "trigger_nrdc_failover"):
            for lid, lnk in self.store.links.items():
                if lnk.interface_type == InterfaceType.UU_BH_MCG and lnk.state == LinkState.UP:
                    lnk.state = LinkState.DOWN
                    self.store.upsert_link(lnk, emit_event=True)
                    # Update matching primary BAP route
                    for r in self.store.iab_routes.values():
                        if r.path_role == "MCG_PRIMARY" and lnk.source_node_id in r.hop_node_ids and lnk.target_node_id in r.hop_node_ids:
                            r.state = "FAILED"
                            self.store.upsert_iab_route(r, emit_event=True)
                    return {"ok": True, "action": action, "link_id": lid, "message": f"Cut BH MCG link {lid} (BH-RLF triggered)"}
            return {"ok": False, "message": "No UP MCG backhaul link found to cut"}

        if action == "restore_bh_link":
            restored = []
            for lid, lnk in self.store.links.items():
                if lnk.interface_type in (InterfaceType.UU_BH_MCG, InterfaceType.UU_BH_SCG) and lnk.state != LinkState.UP:
                    lnk.state = LinkState.UP
                    self.store.upsert_link(lnk, emit_event=True)
                    restored.append(lid)
            for r in self.store.iab_routes.values():
                if r.state != "ACTIVE":
                    r.state = "ACTIVE"
                    self.store.upsert_iab_route(r, emit_event=True)
            return {"ok": True, "action": action, "restored_links": restored}

        raise ValueError(f"Unknown action '{action}'")

    def _toggle_miab_donor_handover(self) -> dict[str, Any]:
        self._miab_migrated = not self._miab_migrated
        target_ru = "ru-donor-2" if self._miab_migrated else "ru-donor-1"
        target_du = "du-donor-2" if self._miab_migrated else "du-donor-1"
        target_cell = "00101-0x670000" if self._miab_migrated else "00101-0x66c000"
        target_bap = 5 if self._miab_migrated else 1
        old_cell = "00101-0x66c000" if self._miab_migrated else "00101-0x670000"

        mt = self.store.nodes.get("miab-mt-1")
        if mt:
            mt.serving_cell_id = target_cell
            mt.ip_addresses = ["10.53.4.10"] if self._miab_migrated else ["10.53.3.10"]
            self.store.upsert_node(mt, emit_event=False)
        if old_cell in self.store.cells and "miab-mt-1" in self.store.cells[old_cell].attached_ue_ids:
            self.store.cells[old_cell].attached_ue_ids.remove("miab-mt-1")
        if target_cell in self.store.cells and "miab-mt-1" not in self.store.cells[target_cell].attached_ue_ids:
            self.store.cells[target_cell].attached_ue_ids.append("miab-mt-1")

        self.store.upsert_link(
            TopologyLink(
                link_id="bh-mcg:miab-active",
                source_node_id=target_ru,
                target_node_id="miab-mt-1",
                interface_type=InterfaceType.UU_BH_MCG,
                cell_id=target_cell,
                state=LinkState.UP,
            ),
            emit_event=False,
        )
        self.store.upsert_iab_route(
            IabRoute(
                route_id="bap:miab-anchor:p0",
                bap_routing_id="0x00800",
                source_bap_address=target_bap,
                dest_bap_address=2,
                path_id=0,
                path_role="MCG_PRIMARY",
                state="ACTIVE",
                hop_node_ids=[target_du, target_ru, "miab-mt-1", "miab-du-1"],
                hop_bap_addresses=[target_bap, 2],
                hop_count=1,
                f1_terminating_cu_id="cu-cp-411",
                non_f1_terminating_cu_id="cu-cp-412" if self._miab_migrated else None,
                tnl_ipv4_addrs=["10.53.4.10"] if self._miab_migrated else ["10.53.3.10"],
            ),
            emit_event=False,
        )
        msg = (
            "mIAB Inter-Donor Handover: mIAB-MT migrated to Donor-DU-2 (PCI 10) while F1 remains anchored at Donor-CU-1"
            if self._miab_migrated
            else "mIAB Returned to Donor-DU-1 (PCI 1)"
        )
        self.store._emit("HANDOVER_EVENT", msg, entity_id="miab-mt-1", payload={"target_cell": target_cell, "target_du": target_du})
        return {"ok": True, "migrated_to_donor2": self._miab_migrated, "message": msg}

    def _toggle_hop2_parent_handover(self) -> dict[str, Any]:
        self._hop2_direct = not self._hop2_direct
        parent_ru = "ru-donor-0" if self._hop2_direct else "ru-iab-1"
        parent_cell = "00101-0x66c000" if self._hop2_direct else "00101-0x66c002"
        old_link = "bh-mcg:ru-iab-1->iab-mt-2" if self._hop2_direct else "bh-mcg:ru-donor-0->iab-mt-2"
        new_link = "bh-mcg:ru-donor-0->iab-mt-2" if self._hop2_direct else "bh-mcg:ru-iab-1->iab-mt-2"

        self.store.delete_link(old_link)
        self.store.upsert_link(
            TopologyLink(
                link_id=new_link,
                source_node_id=parent_ru,
                target_node_id="iab-mt-2",
                interface_type=InterfaceType.UU_BH_MCG,
                cell_id=parent_cell,
                bap_rlc_channel_id=1,
            ),
            emit_event=False,
        )
        mt2 = self.store.nodes.get("iab-mt-2")
        if mt2:
            mt2.serving_cell_id = parent_cell
            self.store.upsert_node(mt2, emit_event=False)
        hop_nodes = (
            ["du-donor-0", "ru-donor-0", "iab-mt-2", "iab-du-2"]
            if self._hop2_direct
            else ["du-donor-0", "ru-donor-0", "iab-mt-1", "iab-du-1", "ru-iab-1", "iab-mt-2", "iab-du-2"]
        )
        hop_baps = [1, 3] if self._hop2_direct else [1, 2, 3]
        self.store.upsert_iab_route(
            IabRoute(
                route_id="bap:0x001->0x003:p0",
                bap_routing_id="0x00c00",
                source_bap_address=1,
                dest_bap_address=3,
                path_id=0,
                path_role="MCG_PRIMARY",
                state="ACTIVE",
                hop_node_ids=hop_nodes,
                hop_bap_addresses=hop_baps,
                hop_count=len(hop_baps) - 1,
                f1_terminating_cu_id="cu-cp-411",
                tnl_ipv4_addrs=["10.53.3.11"],
            ),
            emit_event=False,
        )
        msg = (
            "IAB Parent Migration: UAV IAB-2 migrated directly to Donor-DU (1-hop)"
            if self._hop2_direct
            else "IAB Parent Migration: UAV IAB-2 re-parented via Relay Vehicle IAB-1 (2-hop)"
        )
        self.store._emit("HANDOVER_EVENT", msg, entity_id="iab-mt-2", payload={"hop_bap_addresses": hop_baps})
        return {"ok": True, "hop2_direct": self._hop2_direct, "message": msg}

    # ------------------------------------------------------------------
    # Periodic Kinematics Step
    # ------------------------------------------------------------------
    def step_kinematics(self, dt_s: float = 1.0) -> None:
        sc = self.store.active_scenario
        if sc == "live-stack":
            return
        self._tick += 1
        eff_dt = dt_s * max(0.1, self.speed)
        o = self.cfg.reference_origin

        if sc == "iab-2hop-convoy":
            # Relay Vehicle Alpha drives smoothly along an east-west patrol loop
            phase = self._tick * 0.04 * self.speed
            v1_lat = o.lat + 0.0020 + 0.0008 * math.sin(phase)
            v1_lon = o.lon + 0.0055 + 0.0018 * math.sin(phase * 0.6)
            p1 = self.store.platforms.get("plat-iab1-veh")
            if p1 and p1.position:
                hdg = bearing_deg(p1.position.lat, p1.position.lon, v1_lat, v1_lon)
                self.store.ingest_position(
                    PositionReport(
                        entity_type="platform",
                        entity_id="plat-iab1-veh",
                        position=GeoPosition(lat=round(v1_lat, 7), lon=round(v1_lon, 7), alt_m=o.alt_m + 4.0),
                        velocity=Velocity3D(speed_mps=6.5, heading_deg=round(hdg, 1)),
                        fix_source=PositionFixSource.RTK_GNSS,
                    ),
                    emit_event=True,
                )

            # Airborne UAV Condor-2 orbits in a smooth figure-8 at 120m AGL
            uav_phase = self._tick * 0.07 * self.speed
            uav_lat = o.lat + 0.0046 + 0.0014 * math.sin(uav_phase)
            uav_lon = o.lon + 0.0110 + 0.0018 * math.cos(uav_phase)
            uav_alt = o.alt_m + 120.0 + 12.0 * math.sin(uav_phase * 0.5)
            p2 = self.store.platforms.get("plat-iab2-uav")
            if p2 and p2.position:
                hdg = bearing_deg(p2.position.lat, p2.position.lon, uav_lat, uav_lon)
                self.store.ingest_position(
                    PositionReport(
                        entity_type="platform",
                        entity_id="plat-iab2-uav",
                        position=GeoPosition(lat=round(uav_lat, 7), lon=round(uav_lon, 7), alt_m=round(uav_alt, 1)),
                        velocity=Velocity3D(speed_mps=15.0, heading_deg=round(hdg, 1)),
                        fix_source=PositionFixSource.INS,
                    ),
                    emit_event=True,
                )

            # Mobile UEs patrol around their serving cells
            for uid, clat, clon, rad_lat, rad_lon, freq, alt_off in [
                ("ue-field-01", o.lat + 0.0052, o.lon + 0.0132, 0.0009, 0.0012, 0.06, 1.5),
                ("ue-field-02", o.lat + 0.0008, o.lon + 0.0074, 0.0007, 0.0009, 0.05, 1.5),
                ("ue-field-03", o.lat - 0.0006, o.lon + 0.0036, 0.0010, 0.0011, 0.08, 45.0),
            ]:
                n = self.store.nodes.get(uid)
                if n and n.position:
                    t = self._tick * freq * self.speed
                    nlat = clat + rad_lat * math.cos(t)
                    nlon = clon + rad_lon * math.sin(t)
                    hdg = bearing_deg(n.position.lat, n.position.lon, nlat, nlon)
                    self.store.ingest_position(
                        PositionReport(
                            entity_type="node",
                            entity_id=uid,
                            position=GeoPosition(lat=round(nlat, 7), lon=round(nlon, 7), alt_m=o.alt_m + alt_off),
                            velocity=Velocity3D(speed_mps=5.5, heading_deg=round(hdg, 1)),
                            fix_source=n.fix_source,
                            force_override=True,
                        ),
                        emit_event=False,
                    )

        elif sc == "miab-interdonor":
            # Shuttle mIAB transit vehicle back and forth between Donor-1 and Donor-2
            p = self.store.platforms.get("plat-miab-bus")
            if p and p.position:
                osc = 0.5 - 0.5 * math.cos(self._tick * 0.06 * self.speed)
                new_lon = o.lon + 0.0026 + osc * 0.0094
                new_lat = o.lat + 0.0032 + 0.0004 * math.sin(self._tick * 0.06 * self.speed)
                hdg = bearing_deg(p.position.lat, p.position.lon, new_lat, new_lon)
                self.store.ingest_position(
                    PositionReport(
                        entity_type="platform",
                        entity_id="plat-miab-bus",
                        position=GeoPosition(lat=round(new_lat, 7), lon=round(new_lon, 7), alt_m=o.alt_m + 3.5),
                        velocity=Velocity3D(speed_mps=12.5, heading_deg=round(hdg, 1)),
                        fix_source=PositionFixSource.RTK_GNSS,
                    ),
                    emit_event=True,
                )
                # Auto-trigger Rel-18 Inter-Donor Xn handover when crossing midpoint longitude!
                midpoint_lon = o.lon + 0.0074
                if new_lon > midpoint_lon and not self._miab_migrated:
                    self._toggle_miab_donor_handover()
                elif new_lon < midpoint_lon - 0.0006 and self._miab_migrated:
                    self._toggle_miab_donor_handover()

        elif sc == "nrdc-dual-parent":
            p = self.store.platforms.get("plat-nrdc-iab")
            if p and p.position:
                t = self._tick * 0.05 * self.speed
                nlat = o.lat + 0.0045 + 0.0008 * math.sin(t)
                nlon = o.lon + 0.0050 + 0.0022 * math.sin(t * 0.7)
                hdg = bearing_deg(p.position.lat, p.position.lon, nlat, nlon)
                self.store.ingest_position(
                    PositionReport(
                        entity_type="platform",
                        entity_id="plat-nrdc-iab",
                        position=GeoPosition(lat=round(nlat, 7), lon=round(nlon, 7), alt_m=o.alt_m + 5.0),
                        velocity=Velocity3D(speed_mps=6.0, heading_deg=round(hdg, 1)),
                        fix_source=PositionFixSource.RTK_GNSS,
                    ),
                    emit_event=True,
                )

        elif sc == "baseline-sa":
            ue = self.store.nodes.get("ue-001010123456780")
            if ue and ue.position and ue.velocity:
                t = self._tick * 0.07 * self.speed
                nlat = o.lat + 0.0018 + 0.0016 * math.sin(t)
                nlon = o.lon + 0.0062 + 0.0020 * math.cos(t)
                hdg = bearing_deg(ue.position.lat, ue.position.lon, nlat, nlon)
                self.store.ingest_position(
                    PositionReport(
                        entity_type="node",
                        entity_id=ue.node_id,
                        position=GeoPosition(lat=round(nlat, 7), lon=round(nlon, 7), alt_m=o.alt_m + 1.5),
                        velocity=Velocity3D(speed_mps=8.5, heading_deg=round(hdg, 1)),
                        fix_source=PositionFixSource.LMF_NRPPA,
                        force_override=True,
                    ),
                    emit_event=True,
                )
        else:
            # Generic dead-reckoning fallback for any node with nonzero velocity
            for n in list(self.store.nodes.values()):
                if n.position and n.velocity and n.velocity.speed_mps > 0 and not n.position_inherited_from_platform:
                    nxt = extrapolate_position(n.position, n.velocity, eff_dt)
                    self.store.ingest_position(
                        PositionReport(
                            entity_type="node",
                            entity_id=n.node_id,
                            position=nxt,
                            velocity=n.velocity,
                            fix_source=n.fix_source,
                            force_override=True,
                        ),
                        emit_event=False,
                    )

    async def _loop(self) -> None:
        interval = max(0.25, self.cfg.simulation.tick_interval_s)
        while not self._stop.is_set():
            try:
                if self.running and self.store.active_scenario != "live-stack":
                    self.step_kinematics(interval)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Scenario tick error: %s", exc)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=interval)
                break
            except asyncio.TimeoutError:
                pass

    def start(self) -> None:
        if self._task is None:
            self._stop.clear()
            self._task = asyncio.create_task(self._loop(), name="ntpf-scenario-engine")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

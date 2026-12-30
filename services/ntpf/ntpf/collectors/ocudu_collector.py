"""Live collector for OCUDU CU-CP, CU-UP, DU/IAB-DU/mIAB-DU, RU, Cells, and BAP routes."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from ..models import (
    CellInfo,
    CellState,
    GeoPosition,
    IabRoute,
    InterfaceType,
    LinkState,
    NetworkNode,
    NodeType,
    PositionFixSource,
    SectorGeometry,
    TopologyLink,
)
from ..store import TopologyPositionStore

# Exact log patterns from src/ocudu/lib/cu_cp/iab/iab_topology_manager.cpp
_RE_DONOR_DU = re.compile(
    r"Registered Donor-DU \(du_index=(\d+) gnb_du_id=(\d+) bap=0x([0-9a-fA-F]+)"
)
_RE_CHILD_MT = re.compile(
    r"Registered integrated (\S+) \(ue=(\d+) bap=0x([0-9a-fA-F]+) parent_bap=0x([0-9a-fA-F]+) parent_du=(\d+)\)"
)
_RE_BOUND_DU = re.compile(
    r"Bound child IAB-DU \(du_index=(\d+) gnb_du_id=(\d+) bap=0x([0-9a-fA-F]+) parent_bap=0x([0-9a-fA-F]+)"
)
_RE_SCG_LINK = re.compile(
    r"Registered NR-DC SCG link child_bap=0x([0-9a-fA-F]+) -> scg_parent_bap=0x([0-9a-fA-F]+)"
)
_RE_MIGRATED = re.compile(
    r"Migrated (\S+) \(old_ue=(\d+) -> new_ue=(\d+) bap=0x([0-9a-fA-F]+) new_parent_bap=0x([0-9a-fA-F]+)"
)


class OcuduCollector:
    """Ingests live RAN nodes, cells, RUs, and IAB/mIAB BAP topology from OCUDU configs & logs."""

    def __init__(self, configs_dir: Path | None, logs_dir: Path | None) -> None:
        self.configs_dir = configs_dir
        self.logs_dir = logs_dir
        self.last_stats: dict[str, Any] = {
            "ok": True,
            "cu_cps": 0,
            "cu_ups": 0,
            "dus": 0,
            "cells": 0,
            "iab_routes": 0,
        }

    def collect(self, store: TopologyPositionStore) -> dict[str, Any]:
        origin = store.cfg.reference_origin
        ocudu_cfg_dir = (self.configs_dir / "ocudu") if self.configs_dir else None
        ocudu_log_dir = (self.logs_dir / "ocudu") if self.logs_dir else None

        cu_cp_count = 0
        cu_up_count = 0
        du_count = 0
        cell_count = 0

        # Select active config set: prefer baseline cu_cp.yml/cu_up.yml/du_zmq_broker.yml
        # unless live logs indicate another active topology.
        if ocudu_cfg_dir and ocudu_cfg_dir.is_dir():
            cu_cp_path = ocudu_cfg_dir / "cu_cp.yml"
            if cu_cp_path.is_file():
                cu_cp_count += self._ingest_cu_cp_cfg(cu_cp_path, store, origin.lat, origin.lon, origin.alt_m)

            cu_up_path = ocudu_cfg_dir / "cu_up.yml"
            if cu_up_path.is_file():
                cu_up_count += self._ingest_cu_up_cfg(cu_up_path, store, origin.lat, origin.lon, origin.alt_m)

            du_path = (
                ocudu_cfg_dir / "du_zmq_broker.yml"
                if (ocudu_cfg_dir / "du_zmq_broker.yml").is_file()
                else ocudu_cfg_dir / "du_zmq.yml"
            )
            if du_path.is_file():
                d_cnt, c_cnt = self._ingest_du_cfg(du_path, store, origin.lat, origin.lon, origin.alt_m)
                du_count += d_cnt
                cell_count += c_cnt

        # Parse live CU-CP logs for real-time IAB/mIAB/NR-DC topology events
        iab_routes_found = 0
        if ocudu_log_dir and ocudu_log_dir.is_dir():
            for log_file in sorted(ocudu_log_dir.glob("cu_cp*.log")):
                iab_routes_found += self._parse_cu_cp_iab_log(log_file, store, origin.lat, origin.lon, origin.alt_m)

        self.last_stats = {
            "ok": True,
            "cu_cps": cu_cp_count,
            "cu_ups": cu_up_count,
            "dus": du_count,
            "cells": cell_count,
            "iab_routes": iab_routes_found,
        }
        return self.last_stats

    def _ingest_cu_cp_cfg(
        self, path: Path, store: TopologyPositionStore, lat: float, lon: float, alt: float
    ) -> int:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        gnb_id = int(raw.get("gnb_id", 411))
        cu_cp = raw.get("cu_cp", {})
        amf_cfg = cu_cp.get("amf", {})
        bind_ip = str(amf_cfg.get("bind_addr", "10.53.1.10"))
        node_id = f"cu-cp-{gnb_id}"

        store.upsert_node(
            NetworkNode(
                node_id=node_id,
                name=f"OCUDU CU-CP (gNB {gnb_id})",
                node_type=NodeType.CU_CP,
                plmn=store.cfg.nf.plmn,
                gnb_id=gnb_id,
                ip_addresses=[bind_ip],
                position=GeoPosition(lat=lat + 0.0005, lon=lon + 0.0008, alt_m=alt + 5.0),
                fix_source=PositionFixSource.STATIC,
                metadata={"config_file": path.name},
            ),
            emit_event=False,
        )
        if "amf-0" in store.nodes:
            store.upsert_link(
                TopologyLink(
                    link_id=f"n2:{node_id}->amf-0",
                    source_node_id=node_id,
                    target_node_id="amf-0",
                    interface_type=InterfaceType.N2,
                    state=LinkState.UP,
                ),
                emit_event=False,
            )
        return 1

    def _ingest_cu_up_cfg(
        self, path: Path, store: TopologyPositionStore, lat: float, lon: float, alt: float
    ) -> int:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        gnb_id = int(raw.get("gnb_id", 411))
        cu_up = raw.get("cu_up", {})
        ips: list[str] = []
        for gw in cu_up.get("e1ap", {}).get("gateways", []):
            if gw.get("bind_addrs"):
                ips.append(str(gw["bind_addrs"]))
        for sock in cu_up.get("f1u", {}).get("socket", []):
            if sock.get("bind_addr"):
                ips.append(str(sock["bind_addr"]))

        node_id = f"cu-up-{gnb_id}"
        store.upsert_node(
            NetworkNode(
                node_id=node_id,
                name=f"OCUDU CU-UP (gNB {gnb_id})",
                node_type=NodeType.CU_UP,
                plmn=store.cfg.nf.plmn,
                gnb_id=gnb_id,
                ip_addresses=ips or ["10.53.1.11", "10.53.2.11"],
                position=GeoPosition(lat=lat - 0.0004, lon=lon + 0.0009, alt_m=alt + 5.0),
                fix_source=PositionFixSource.STATIC,
                metadata={"config_file": path.name},
            ),
            emit_event=False,
        )
        cu_cp_id = f"cu-cp-{gnb_id}"
        if cu_cp_id in store.nodes:
            store.upsert_link(
                TopologyLink(
                    link_id=f"e1:{cu_cp_id}->{node_id}",
                    source_node_id=cu_cp_id,
                    target_node_id=node_id,
                    interface_type=InterfaceType.E1,
                    state=LinkState.UP,
                ),
                emit_event=False,
            )
        if "upf-0" in store.nodes:
            store.upsert_link(
                TopologyLink(
                    link_id=f"n3:{node_id}->upf-0",
                    source_node_id=node_id,
                    target_node_id="upf-0",
                    interface_type=InterfaceType.N3,
                    state=LinkState.UP,
                ),
                emit_event=False,
            )
        return 1

    def _ingest_du_cfg(
        self, path: Path, store: TopologyPositionStore, lat: float, lon: float, alt: float
    ) -> tuple[int, int]:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        gnb_id = int(raw.get("gnb_id", 411))
        du_id = int(raw.get("gnb_du_id", 0))
        iab_sec = raw.get("iab", {})
        du_role = str(iab_sec.get("du_role", "standard")).lower()
        bap_addr = int(iab_sec["bap_address"]) if "bap_address" in iab_sec else None

        if du_role == "donor":
            node_type = NodeType.DONOR_DU
        elif du_role == "iab_du":
            node_type = NodeType.IAB_DU
        elif du_role == "miab_du":
            node_type = NodeType.MIAB_DU
        else:
            node_type = NodeType.DU

        f1ap = raw.get("f1ap", {})
        ips = [str(f1ap.get("bind_addr", "10.53.1.12"))]
        for sock in raw.get("f1u", {}).get("socket", []):
            if sock.get("bind_addr"):
                ips.append(str(sock["bind_addr"]))

        du_node_id = f"du-{gnb_id}-{du_id}"
        du_pos = GeoPosition(lat=lat + 0.0003, lon=lon + 0.0022, alt_m=alt + 12.0)
        store.upsert_node(
            NetworkNode(
                node_id=du_node_id,
                name=f"OCUDU DU-{du_id}",
                node_type=node_type,
                plmn=store.cfg.nf.plmn,
                gnb_id=gnb_id,
                gnb_du_id=du_id,
                bap_address=bap_addr,
                ip_addresses=ips,
                position=du_pos,
                fix_source=PositionFixSource.STATIC,
                metadata={"config_file": path.name, "du_role": du_role},
            ),
            emit_event=False,
        )

        cu_cp_id = f"cu-cp-{gnb_id}"
        cu_up_id = f"cu-up-{gnb_id}"
        if cu_cp_id in store.nodes:
            store.upsert_link(
                TopologyLink(
                    link_id=f"f1c:{cu_cp_id}->{du_node_id}",
                    source_node_id=cu_cp_id,
                    target_node_id=du_node_id,
                    interface_type=InterfaceType.F1_C,
                    state=LinkState.UP,
                ),
                emit_event=False,
            )
        if cu_up_id in store.nodes:
            store.upsert_link(
                TopologyLink(
                    link_id=f"f1u:{cu_up_id}->{du_node_id}",
                    source_node_id=cu_up_id,
                    target_node_id=du_node_id,
                    interface_type=InterfaceType.F1_U,
                    state=LinkState.UP,
                ),
                emit_event=False,
            )

        # RU node derived from ru_sdr or ru_ofh
        ru_sdr = raw.get("ru_sdr", {})
        driver = str(ru_sdr.get("device_driver", "zmq"))
        ru_node_id = f"ru-{gnb_id}-{du_id}"
        store.upsert_node(
            NetworkNode(
                node_id=ru_node_id,
                name=f"RU-{du_id} ({driver.upper()})",
                node_type=NodeType.RU,
                plmn=store.cfg.nf.plmn,
                gnb_id=gnb_id,
                gnb_du_id=du_id,
                position=GeoPosition(lat=du_pos.lat + 0.0001, lon=du_pos.lon + 0.0002, alt_m=du_pos.alt_m + 3.0),
                fix_source=PositionFixSource.STATIC,
                metadata={
                    "sdr_driver": driver,
                    "srate_msps": ru_sdr.get("srate", 23.04),
                    "device_args": ru_sdr.get("device_args", ""),
                },
            ),
            emit_event=False,
        )
        store.upsert_link(
            TopologyLink(
                link_id=f"ofh:{du_node_id}->{ru_node_id}",
                source_node_id=du_node_id,
                target_node_id=ru_node_id,
                interface_type=InterfaceType.O_FH,
                state=LinkState.UP,
            ),
            emit_event=False,
        )

        # Cell entity
        cell_cfg = raw.get("cell_cfg", {})
        pci = int(cell_cfg.get("pci", 1))
        sector_id = int(cell_cfg.get("sector_id", du_id))
        nci = (gnb_id << 14) | sector_id
        plmn = str(cell_cfg.get("plmn", store.cfg.nf.plmn))
        cell_id = f"{plmn}-0x{nci:06x}"
        cell_iab = cell_cfg.get("iab", {})
        store.upsert_cell(
            CellInfo(
                cell_id=cell_id,
                nr_cgi=f"{plmn}-0x{nci:09x}",
                pci=pci,
                plmn=plmn,
                tac=int(cell_cfg.get("tac", 7)),
                dl_arfcn=int(cell_cfg.get("dl_arfcn", 632628)),
                band=int(cell_cfg.get("band", 78)),
                bandwidth_mhz=int(cell_cfg.get("channel_bandwidth_MHz", 20)),
                scs_khz=int(cell_cfg.get("common_scs", 30)),
                du_node_id=du_node_id,
                ru_node_id=ru_node_id,
                cu_cp_node_id=cu_cp_id if cu_cp_id in store.nodes else None,
                iab_support=bool(cell_iab.get("iab_support", False)),
                mobile_iab_support=bool(cell_iab.get("mobile_iab_support", False)),
                mobile_iab_cell=bool(cell_iab.get("mobile_iab_cell", False)),
                state=CellState.ACTIVE,
                sector=SectorGeometry(azimuth_deg=90.0, beamwidth_deg=120.0, range_m=900.0),
            ),
            emit_event=False,
        )
        return 1, 1

    def _parse_cu_cp_iab_log(
        self, log_file: Path, store: TopologyPositionStore, lat: float, lon: float, alt: float
    ) -> int:
        text = log_file.read_text(encoding="utf-8", errors="ignore")[-131072:]
        parent_map: dict[int, int] = {}
        scg_map: dict[int, int] = {}
        donor_bap: int = 1
        routes_added = 0

        for m in _RE_DONOR_DU.finditer(text):
            donor_bap = int(m.group(3), 16)
            du_id = int(m.group(2))
            nid = f"iab-donor-du-{du_id}"
            store.upsert_node(
                NetworkNode(
                    node_id=nid,
                    name=f"Donor-DU (BAP 0x{donor_bap:03x})",
                    node_type=NodeType.DONOR_DU,
                    gnb_du_id=du_id,
                    bap_address=donor_bap,
                    position=GeoPosition(lat=lat + 0.0005, lon=lon + 0.002, alt_m=alt + 10.0),
                    fix_source=PositionFixSource.STATIC,
                ),
                emit_event=False,
            )

        for m in _RE_CHILD_MT.finditer(text):
            role_str = m.group(1).lower()
            bap = int(m.group(3), 16)
            parent_bap = int(m.group(4), 16)
            parent_map[bap] = parent_bap
            is_miab = "miab" in role_str or "mobile" in role_str
            nid = f"iab-mt-0x{bap:03x}"
            store.upsert_node(
                NetworkNode(
                    node_id=nid,
                    name=f"{'mIAB' if is_miab else 'IAB'}-MT 0x{bap:03x}",
                    node_type=NodeType.MIAB_MT if is_miab else NodeType.IAB_MT,
                    bap_address=bap,
                    position=GeoPosition(lat=lat + 0.002 * bap, lon=lon + 0.003 * bap, alt_m=alt + 25.0),
                    fix_source=PositionFixSource.UNKNOWN,
                ),
                emit_event=False,
            )

        for m in _RE_MIGRATED.finditer(text):
            bap = int(m.group(4), 16)
            new_parent_bap = int(m.group(5), 16)
            parent_map[bap] = new_parent_bap

        for m in _RE_SCG_LINK.finditer(text):
            child_bap = int(m.group(1), 16)
            scg_parent = int(m.group(2), 16)
            scg_map[child_bap] = scg_parent

        for m in _RE_BOUND_DU.finditer(text):
            du_id = int(m.group(2))
            bap = int(m.group(3), 16)
            parent_bap = int(m.group(4), 16)
            parent_map.setdefault(bap, parent_bap)
            du_nid = f"iab-du-0x{bap:03x}"
            mt_nid = f"iab-mt-0x{bap:03x}"
            store.upsert_node(
                NetworkNode(
                    node_id=du_nid,
                    name=f"IAB-DU 0x{bap:03x}",
                    node_type=NodeType.IAB_DU,
                    gnb_du_id=du_id,
                    bap_address=bap,
                    position=GeoPosition(lat=lat + 0.002 * bap, lon=lon + 0.003 * bap, alt_m=alt + 25.0),
                    fix_source=PositionFixSource.UNKNOWN,
                ),
                emit_event=False,
            )
            if mt_nid in store.nodes:
                store.upsert_link(
                    TopologyLink(
                        link_id=f"ipc:{mt_nid}->{du_nid}",
                        source_node_id=mt_nid,
                        target_node_id=du_nid,
                        interface_type=InterfaceType.COLOCATED_IPC,
                        state=LinkState.UP,
                    ),
                    emit_event=False,
                )

        # Synthesize BAP routes from parent_map
        for child_bap, parent_bap in parent_map.items():
            chain = [child_bap]
            cur = parent_bap
            guard = 0
            while cur and cur not in chain and guard < 8:
                chain.append(cur)
                if cur == donor_bap:
                    break
                cur = parent_map.get(cur, 0)
                guard += 1
            chain.reverse()
            routing_id = (child_bap << 10) | 0
            hop_nodes = []
            for b in chain:
                if b == donor_bap:
                    hop_nodes.append("iab-donor-du-0")
                else:
                    hop_nodes.append(f"iab-mt-0x{b:03x}")
                    if f"iab-du-0x{b:03x}" in store.nodes:
                        hop_nodes.append(f"iab-du-0x{b:03x}")
            store.upsert_iab_route(
                IabRoute(
                    route_id=f"bap:0x{donor_bap:03x}->0x{child_bap:03x}:p0",
                    bap_routing_id=f"0x{routing_id:05x}",
                    source_bap_address=donor_bap,
                    dest_bap_address=child_bap,
                    path_id=0,
                    path_role="MCG_PRIMARY",
                    state="ACTIVE",
                    hop_node_ids=hop_nodes,
                    hop_bap_addresses=chain,
                    hop_count=max(1, len(chain) - 1),
                ),
                emit_event=False,
            )
            routes_added += 1

            if child_bap in scg_map:
                scg_p = scg_map[child_bap]
                scg_rid = (child_bap << 10) | 1
                store.upsert_iab_route(
                    IabRoute(
                        route_id=f"bap:0x{donor_bap:03x}->0x{child_bap:03x}:p1",
                        bap_routing_id=f"0x{scg_rid:05x}",
                        source_bap_address=donor_bap,
                        dest_bap_address=child_bap,
                        path_id=1,
                        path_role="SCG_SECONDARY",
                        state="ACTIVE",
                        hop_node_ids=[f"iab-du-0x{scg_p:03x}", f"iab-mt-0x{child_bap:03x}"],
                        hop_bap_addresses=[scg_p, child_bap],
                        hop_count=1,
                    ),
                    emit_event=False,
                )
                routes_added += 1

        return routes_added

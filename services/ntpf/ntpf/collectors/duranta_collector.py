"""Live collector for Duranta 5G NR UE & IAB-MT configs and runtime logs."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ..models import (
    GeoPosition,
    InterfaceType,
    LinkState,
    NetworkNode,
    NodeType,
    PositionFixSource,
    TopologyLink,
)
from ..store import TopologyPositionStore

_RE_CONF_IMSI = re.compile(r'imsi\s*=\s*"([0-9]+)"')
_RE_LOG_RSRP = re.compile(r"RSRP\s*[=:]\s*(-?\d+(?:\.\d+)?)", re.IGNORECASE)
_RE_LOG_PCI = re.compile(r"(?:PCI|Nid_cell)\s*[=:]\s*(\d+)")
_RE_LOG_IP = re.compile(r"oaitun_ue1.*?([0-9]+\.[0-9]+\.[0-9]+\.[0-9]+)")


class DurantaCollector:
    """Ingests Access UE / IAB-MT state and RF measurements from Duranta configs & logs."""

    def __init__(self, configs_dir: Path | None, logs_dir: Path | None) -> None:
        self.configs_dir = configs_dir
        self.logs_dir = logs_dir
        self.last_stats: dict[str, Any] = {"ok": True, "ues_found": 0}

    def collect(self, store: TopologyPositionStore) -> dict[str, Any]:
        origin = store.cfg.reference_origin
        ues_found = 0
        imsi = "001010123456780"

        if self.configs_dir:
            ue_conf = self.configs_dir / "duranta" / "ue_zmq_broker.conf"
            if not ue_conf.is_file():
                ue_conf = self.configs_dir / "duranta" / "ue_zmq.conf"
            if ue_conf.is_file():
                txt = ue_conf.read_text(encoding="utf-8", errors="ignore")
                m = _RE_CONF_IMSI.search(txt)
                if m:
                    imsi = m.group(1)

        rsrp: float | None = None
        pci: int | None = None
        ue_ip: str | None = None

        if self.logs_dir and (self.logs_dir / "duranta").is_dir():
            for log_file in sorted((self.logs_dir / "duranta").glob("*.log")):
                tail = log_file.read_text(encoding="utf-8", errors="ignore")[-65536:]
                rm = list(_RE_LOG_RSRP.finditer(tail))
                if rm:
                    rsrp = float(rm[-1].group(1))
                pm = list(_RE_LOG_PCI.finditer(tail))
                if pm:
                    pci = int(pm[-1].group(1))
                im = list(_RE_LOG_IP.finditer(tail))
                if im:
                    ue_ip = im[-1].group(1)

        node_id = f"ue-{imsi}"
        serving_cell_id: str | None = None
        target_ru_or_du: str | None = None
        for c in store.cells.values():
            if pci is None or c.pci == pci:
                serving_cell_id = c.cell_id
                target_ru_or_du = c.ru_node_id or c.du_node_id
                if node_id not in c.attached_ue_ids:
                    c.attached_ue_ids.append(node_id)
                break

        existing = store.nodes.get(node_id)
        ips = list(existing.ip_addresses) if existing else []
        if ue_ip and ue_ip not in ips:
            ips.append(ue_ip)

        store.upsert_node(
            NetworkNode(
                node_id=node_id,
                name=f"Duranta UE ({imsi[-4:]})",
                node_type=NodeType.UE,
                plmn=store.cfg.nf.plmn,
                supi=f"imsi-{imsi}",
                ip_addresses=ips or ["10.53.1.20"],
                serving_cell_id=serving_cell_id,
                position=(
                    existing.position
                    if existing and existing.position
                    else GeoPosition(lat=origin.lat + 0.0018, lon=origin.lon + 0.0042, alt_m=origin.alt_m)
                ),
                fix_source=existing.fix_source if existing else PositionFixSource.UNKNOWN,
                metadata={"rsrp_dbm": rsrp, "pci": pci},
            ),
            emit_event=False,
        )
        ues_found += 1

        if target_ru_or_du:
            store.upsert_link(
                TopologyLink(
                    link_id=f"uu:{target_ru_or_du}->{node_id}",
                    source_node_id=target_ru_or_du,
                    target_node_id=node_id,
                    interface_type=InterfaceType.UU_ACCESS,
                    state=LinkState.UP,
                    cell_id=serving_cell_id,
                    rsrp_dbm=rsrp,
                    metadata={"external_rf_metrics": rsrp is not None},
                ),
                emit_event=False,
            )

        self.last_stats = {
            "ok": True,
            "ues_found": ues_found,
            "imsi": imsi,
            "serving_pci": pci,
            "rsrp_dbm": rsrp,
        }
        return self.last_stats

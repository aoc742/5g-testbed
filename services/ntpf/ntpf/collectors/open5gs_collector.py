"""Live collector for Open5GS 5GC configs, logs, and Prometheus metrics."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from ..models import (
    GeoPosition,
    InterfaceType,
    LinkState,
    NetworkNode,
    NodeState,
    NodeType,
    Platform,
    PlatformType,
    PositionFixSource,
    TopologyLink,
)
from ..store import TopologyPositionStore

_RE_GNB_ADDED = re.compile(r"gNB-N2 accepted\[([0-9.]+)\]:(\d+)")
_RE_UE_IMSI = re.compile(r"(?:imsi-|IMSI[=:\s]+)([0-9]{14,15})")
_RE_UE_IP = re.compile(r"UE IP\[([0-9.]+)\]|addr\[([0-9.]+)\]")


class Open5gsCollector:
    """Ingests live 5GC topology (NRF, AMF, SMF, UPF, LMF, NTPF, registered UEs) from Open5GS."""

    def __init__(self, configs_dir: Path | None, logs_dir: Path | None) -> None:
        self.configs_dir = configs_dir
        self.logs_dir = logs_dir
        self.last_stats: dict[str, Any] = {"ok": True, "discovered_ues": 0, "discovered_gnbs": 0}

    def collect(self, store: TopologyPositionStore) -> dict[str, Any]:
        origin = store.cfg.reference_origin
        core_plat = Platform(
            platform_id="plat-5gc-core",
            name="5GC Core Platform (Open5GS)",
            platform_type=PlatformType.PORTABLE_KIT,
            position=GeoPosition(lat=origin.lat, lon=origin.lon, alt_m=origin.alt_m),
            fix_source=PositionFixSource.STATIC,
        )
        store.upsert_platform(core_plat, emit_event=False)

        amf_ip = "10.53.1.2"
        upf_ip = "10.53.1.2"
        plmn = store.cfg.nf.plmn
        tac = 7

        if self.configs_dir and (self.configs_dir / "open5gs" / "amf.yaml").is_file():
            try:
                amf_cfg = yaml.safe_load(
                    (self.configs_dir / "open5gs" / "amf.yaml").read_text(encoding="utf-8")
                ) or {}
                ngap = amf_cfg.get("amf", {}).get("ngap", {}).get("server", [])
                if ngap and isinstance(ngap, list) and "address" in ngap[0]:
                    amf_ip = str(ngap[0]["address"])
                tais = amf_cfg.get("amf", {}).get("tai", [])
                if tais and isinstance(tais, list):
                    p = tais[0].get("plmn_id", {})
                    if p:
                        plmn = f"{int(p.get('mcc', 1)):03d}{int(p.get('mnc', 1)):02d}"
                    tac = int(tais[0].get("tac", tac))
            except Exception:  # noqa: BLE001
                pass

        if self.configs_dir and (self.configs_dir / "open5gs" / "upf.yaml").is_file():
            try:
                upf_cfg = yaml.safe_load(
                    (self.configs_dir / "open5gs" / "upf.yaml").read_text(encoding="utf-8")
                ) or {}
                gtpu = upf_cfg.get("upf", {}).get("gtpu", {}).get("server", [])
                if gtpu and isinstance(gtpu, list) and "address" in gtpu[0]:
                    upf_ip = str(gtpu[0]["address"])
            except Exception:  # noqa: BLE001
                pass

        core_nodes = [
            NetworkNode(
                node_id="nrf-0",
                name="Open5GS NRF",
                node_type=NodeType.CORE_NRF,
                platform_id=core_plat.platform_id,
                plmn=plmn,
                ip_addresses=["127.0.0.10", amf_ip],
            ),
            NetworkNode(
                node_id="amf-0",
                name="Open5GS AMF",
                node_type=NodeType.CORE_AMF,
                platform_id=core_plat.platform_id,
                plmn=plmn,
                tac=tac,
                ip_addresses=[amf_ip, "127.0.0.5"],
            ),
            NetworkNode(
                node_id="smf-0",
                name="Open5GS SMF",
                node_type=NodeType.CORE_SMF,
                platform_id=core_plat.platform_id,
                plmn=plmn,
                ip_addresses=["127.0.0.4"],
            ),
            NetworkNode(
                node_id="upf-0",
                name="Open5GS UPF",
                node_type=NodeType.CORE_UPF,
                platform_id=core_plat.platform_id,
                plmn=plmn,
                ip_addresses=[upf_ip, "10.45.0.1"],
            ),
            NetworkNode(
                node_id="ntpf-0",
                name=f"NTPF ({store.cfg.nf.name})",
                node_type=NodeType.CORE_NTPF,
                platform_id=core_plat.platform_id,
                plmn=plmn,
                ip_addresses=[store.cfg.nf.advertised_ip],
            ),
        ]
        for n in core_nodes:
            store.upsert_node(n, emit_event=False)

        core_links = [
            ("sbi:amf-0->nrf-0", "amf-0", "nrf-0", InterfaceType.SBI),
            ("sbi:smf-0->nrf-0", "smf-0", "nrf-0", InterfaceType.SBI),
            ("sbi:ntpf-0->nrf-0", "ntpf-0", "nrf-0", InterfaceType.SBI),
            ("sbi:amf-0->smf-0", "amf-0", "smf-0", InterfaceType.SBI),
            ("n4:smf-0->upf-0", "smf-0", "upf-0", InterfaceType.N4),
        ]
        for lid, src, dst, iface in core_links:
            store.upsert_link(
                TopologyLink(
                    link_id=lid,
                    source_node_id=src,
                    target_node_id=dst,
                    interface_type=iface,
                    state=LinkState.UP,
                ),
                emit_event=False,
            )

        # Parse live AMF/SMF logs for attached gNBs and UE IMSIs/IPs
        gnbs_seen: set[str] = set()
        ues_seen: dict[str, str | None] = {}
        if self.logs_dir:
            amf_log = self.logs_dir / "open5gs" / "amf.log"
            if amf_log.is_file():
                text = amf_log.read_text(encoding="utf-8", errors="ignore")[-65536:]
                for m in _RE_GNB_ADDED.finditer(text):
                    gnbs_seen.add(m.group(1))
                for m in _RE_UE_IMSI.finditer(text):
                    ues_seen.setdefault(m.group(1), None)

            smf_log = self.logs_dir / "open5gs" / "smf.log"
            if smf_log.is_file():
                text = smf_log.read_text(encoding="utf-8", errors="ignore")[-65536:]
                last_imsi: str | None = None
                for line in text.splitlines():
                    im = _RE_UE_IMSI.search(line)
                    if im:
                        last_imsi = im.group(1)
                        ues_seen.setdefault(last_imsi, None)
                    ipm = _RE_UE_IP.search(line)
                    if ipm and last_imsi:
                        ues_seen[last_imsi] = ipm.group(1) or ipm.group(2)

        for idx, (imsi, ue_ip) in enumerate(sorted(ues_seen.items())):
            node_id = f"ue-{imsi}"
            existing = store.nodes.get(node_id)
            ips = [ue_ip] if ue_ip else []
            if existing:
                if ue_ip and ue_ip not in existing.ip_addresses:
                    existing.ip_addresses.append(ue_ip)
                existing.state = NodeState.ONLINE
                store.upsert_node(existing, emit_event=False)
            else:
                store.upsert_node(
                    NetworkNode(
                        node_id=node_id,
                        name=f"UE {imsi[-4:]}",
                        node_type=NodeType.UE,
                        plmn=plmn,
                        tac=tac,
                        supi=f"imsi-{imsi}",
                        ip_addresses=ips,
                        position=GeoPosition(
                            lat=origin.lat + 0.0012 * (idx + 1),
                            lon=origin.lon + 0.0015 * (idx + 1),
                            alt_m=origin.alt_m,
                        ),
                        fix_source=PositionFixSource.UNKNOWN,
                    ),
                    emit_event=False,
                )

        self.last_stats = {
            "ok": True,
            "amf_ip": amf_ip,
            "upf_ip": upf_ip,
            "discovered_gnbs": len(gnbs_seen),
            "discovered_ues": len(ues_seen),
        }
        return self.last_stats

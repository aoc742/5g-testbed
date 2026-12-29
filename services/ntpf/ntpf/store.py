"""Authoritative Topology & Position Graph Store with SQLite persistence and event bus."""

from __future__ import annotations

import asyncio
import heapq
import json
import logging
import sqlite3
import uuid
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from .config import NtpfConfig
from .geo import (
    compute_broker_attenuation_db,
    enrich_enu,
    estimate_rsrp_dbm,
    haversine_2d_m,
    slant_distance_3d_m,
)
from .models import (
    CellInfo,
    EventSubscription,
    EventSubscriptionCreate,
    EventType,
    FIX_SOURCE_PRIORITY,
    GadShape,
    GeoPosition,
    GeofenceZone,
    IabRoute,
    InterfaceType,
    LinkState,
    LmfLocationReport,
    NetworkNode,
    NodeLayer,
    NodeState,
    NodeType,
    PathHopDetail,
    PathTraceResult,
    Platform,
    PositionFixSource,
    PositionHistoryPoint,
    PositionReport,
    PositionUncertainty,
    TopologyEvent,
    TopologyLink,
    TopologySnapshot,
    utc_now,
)

logger = logging.getLogger("ntpf.store")

RF_INTERFACES = {
    InterfaceType.UU_ACCESS,
    InterfaceType.UU_BH_MCG,
    InterfaceType.UU_BH_SCG,
}


class TopologyPositionStore:
    """In-memory indexed, SQLite-backed topology & kinematic position repository."""

    def __init__(self, cfg: NtpfConfig) -> None:
        self.cfg = cfg
        self.revision: int = 0
        self.active_scenario: str = cfg.simulation.default_scenario
        self.nrf_status_provider: Any = None

        self.platforms: dict[str, Platform] = {}
        self.nodes: dict[str, NetworkNode] = {}
        self.cells: dict[str, CellInfo] = {}
        self.links: dict[str, TopologyLink] = {}
        self.iab_routes: dict[str, IabRoute] = {}
        self.geofences: dict[str, GeofenceZone] = {}
        self.subscriptions: dict[str, EventSubscription] = {}

        self._history: dict[str, deque[PositionHistoryPoint]] = defaultdict(
            lambda: deque(maxlen=self.cfg.storage.history_max_points_per_node)
        )
        self._event_log: deque[TopologyEvent] = deque(
            maxlen=self.cfg.storage.event_history_limit
        )
        self._stream_queues: set[asyncio.Queue[TopologyEvent]] = set()
        self._webhook_tasks: set[asyncio.Task[Any]] = set()
        self._db: sqlite3.Connection | None = None
        self._init_db()

    # ------------------------------------------------------------------
    # SQLite Persistence
    # ------------------------------------------------------------------
    def _init_db(self) -> None:
        db_path = self.cfg.storage.sqlite_path
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(db_path, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL;")
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS entities (
                kind TEXT NOT NULL,
                entity_id TEXT NOT NULL,
                payload TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (kind, entity_id)
            );
            CREATE TABLE IF NOT EXISTS position_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                node_id TEXT NOT NULL,
                lat REAL NOT NULL,
                lon REAL NOT NULL,
                alt_m REAL NOT NULL,
                speed_mps REAL NOT NULL,
                heading_deg REAL NOT NULL,
                fix_source TEXT NOT NULL,
                timestamp TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_pos_hist_node ON position_history(node_id, id DESC);
            """
        )
        self._db.commit()

    def _persist_entity(self, kind: str, entity_id: str, model: Any) -> None:
        if self._db is None:
            return
        self._db.execute(
            """
            INSERT INTO entities (kind, entity_id, payload, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(kind, entity_id) DO UPDATE SET
                payload = excluded.payload,
                updated_at = excluded.updated_at
            """,
            (kind, entity_id, model.model_dump_json(), utc_now().isoformat()),
        )
        self._db.commit()

    def _delete_entity(self, kind: str, entity_id: str) -> None:
        if self._db is None:
            return
        self._db.execute(
            "DELETE FROM entities WHERE kind = ? AND entity_id = ?", (kind, entity_id)
        )
        self._db.commit()

    def _persist_history_point(self, node_id: str, pt: PositionHistoryPoint) -> None:
        if self._db is None:
            return
        self._db.execute(
            """
            INSERT INTO position_history (node_id, lat, lon, alt_m, speed_mps, heading_deg, fix_source, timestamp)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                node_id,
                pt.lat,
                pt.lon,
                pt.alt_m,
                pt.speed_mps,
                pt.heading_deg,
                pt.fix_source.value,
                pt.timestamp.isoformat(),
            ),
        )
        self._db.commit()

    def close(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None

    def clear_all(self, scenario_name: str | None = None) -> None:
        """Reset active graph state (used when switching scenarios or reloading live mode)."""
        self.platforms.clear()
        self.nodes.clear()
        self.cells.clear()
        self.links.clear()
        self.iab_routes.clear()
        self.geofences.clear()
        self._history.clear()
        if scenario_name is not None:
            self.active_scenario = scenario_name
        if self._db is not None:
            self._db.execute("DELETE FROM entities WHERE kind != 'subscription'")
            self._db.execute("DELETE FROM position_history")
            self._db.commit()

    # ------------------------------------------------------------------
    # Event Bus & Subscriptions
    # ------------------------------------------------------------------
    def register_stream(self) -> asyncio.Queue[TopologyEvent]:
        q: asyncio.Queue[TopologyEvent] = asyncio.Queue(maxsize=256)
        self._stream_queues.add(q)
        return q

    def unregister_stream(self, q: asyncio.Queue[TopologyEvent]) -> None:
        self._stream_queues.discard(q)

    def _emit(
        self,
        event_type: EventType,
        summary: str,
        entity_id: str | None = None,
        payload: dict[str, Any] | None = None,
        bump_revision: bool = True,
    ) -> TopologyEvent:
        if bump_revision:
            self.revision += 1
        ev = TopologyEvent(
            event_id=f"ev-{uuid.uuid4().hex[:10]}",
            revision=self.revision,
            timestamp=utc_now(),
            event_type=event_type,
            entity_id=entity_id,
            summary=summary,
            payload=payload or {},
        )
        self._event_log.append(ev)
        for q in list(self._stream_queues):
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:
                try:
                    q.get_nowait()
                    q.put_nowait(ev)
                except asyncio.QueueEmpty:
                    pass
        self._dispatch_webhooks(ev)
        return ev

    def _dispatch_webhooks(self, ev: TopologyEvent) -> None:
        if not self.subscriptions:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        for sub in list(self.subscriptions.values()):
            if ev.event_type not in sub.event_types:
                continue
            if sub.node_filter and ev.entity_id not in sub.node_filter:
                continue
            if sub.layer_filter and ev.entity_id in self.nodes:
                node_layer = self.nodes[ev.entity_id].layer
                if node_layer not in sub.layer_filter:
                    continue
            task = loop.create_task(self._deliver_webhook(sub, ev))
            self._webhook_tasks.add(task)
            task.add_done_callback(self._webhook_tasks.discard)

    async def _deliver_webhook(self, sub: EventSubscription, ev: TopologyEvent) -> None:
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                resp = await client.post(
                    sub.callback_uri,
                    content=ev.model_dump_json(),
                    headers={"Content-Type": "application/json"},
                )
                if 200 <= resp.status_code < 300:
                    sub.delivered_count += 1
                    sub.last_error = None
                else:
                    sub.last_error = f"HTTP {resp.status_code}"
        except Exception as exc:  # noqa: BLE001
            sub.last_error = str(exc)

    def create_subscription(self, req: EventSubscriptionCreate) -> EventSubscription:
        sub = EventSubscription(
            subscription_id=f"sub-{uuid.uuid4().hex[:8]}",
            **req.model_dump(),
        )
        self.subscriptions[sub.subscription_id] = sub
        self._persist_entity("subscription", sub.subscription_id, sub)
        return sub

    def delete_subscription(self, subscription_id: str) -> bool:
        removed = self.subscriptions.pop(subscription_id, None)
        if removed is None:
            return False
        self._delete_entity("subscription", subscription_id)
        return True

    def get_event_history(self, limit: int = 100) -> list[TopologyEvent]:
        items = list(self._event_log)
        return items[-max(1, min(limit, 500)) :]

    # ------------------------------------------------------------------
    # Platform & Node Registry Operations
    # ------------------------------------------------------------------
    def _enrich_pos(self, pos: GeoPosition | None) -> GeoPosition | None:
        if pos is None:
            return None
        origin = self.cfg.reference_origin
        return enrich_enu(pos, origin.lat, origin.lon, origin.alt_m)

    def upsert_platform(self, platform: Platform, emit_event: bool = True) -> Platform:
        if platform.position is not None:
            platform.position = self._enrich_pos(platform.position)
        platform.last_seen = utc_now()
        self.platforms[platform.platform_id] = platform
        self._persist_entity("platform", platform.platform_id, platform)

        # Propagate kinematics to hosted nodes that inherit from this platform
        if platform.position is not None:
            for node in self.nodes.values():
                if node.platform_id == platform.platform_id:
                    self._apply_platform_kinematics_to_node(node, platform, emit_event=False)
            self._recompute_all_link_geometries()
            self._evaluate_geofences()

        if emit_event:
            self._emit(
                "POSITION_UPDATED",
                f"Platform {platform.name} ({platform.platform_id}) updated",
                entity_id=platform.platform_id,
                payload={"platform": platform.model_dump(mode="json")},
            )
        return platform

    def delete_platform(self, platform_id: str) -> bool:
        if platform_id not in self.platforms:
            return False
        del self.platforms[platform_id]
        self._delete_entity("platform", platform_id)
        for node in self.nodes.values():
            if node.platform_id == platform_id:
                node.platform_id = None
                node.position_inherited_from_platform = False
        self._emit("NODE_REMOVED", f"Platform {platform_id} removed", entity_id=platform_id)
        return True

    def _apply_platform_kinematics_to_node(
        self, node: NetworkNode, platform: Platform, emit_event: bool = True
    ) -> bool:
        if platform.position is None:
            return False
        # Do not clobber a strictly higher-priority fresh direct fix on the node
        if (
            not node.position_inherited_from_platform
            and node.position is not None
            and node.position_timestamp is not None
        ):
            age = (utc_now() - node.position_timestamp).total_seconds()
            if (
                age <= self.cfg.lifecycle.position_stale_after_s
                and FIX_SOURCE_PRIORITY[node.fix_source]
                > FIX_SOURCE_PRIORITY[platform.fix_source]
            ):
                return False

        node.position = self._enrich_pos(platform.position)
        node.velocity = platform.velocity
        node.attitude = platform.attitude
        node.uncertainty = platform.uncertainty
        node.fix_source = platform.fix_source
        node.position_timestamp = platform.last_seen
        node.position_inherited_from_platform = True
        node.last_seen = utc_now()
        self._record_history(node)
        self._persist_entity("node", node.node_id, node)
        if emit_event:
            self._emit(
                "POSITION_UPDATED",
                f"Node {node.name} inherited platform {platform.platform_id} position",
                entity_id=node.node_id,
                payload={"node": node.model_dump(mode="json")},
            )
        return True

    def upsert_node(self, node: NetworkNode, emit_event: bool = True) -> NetworkNode:
        node.last_seen = utc_now()
        if node.position is not None:
            node.position = self._enrich_pos(node.position)
            if node.position_timestamp is None:
                node.position_timestamp = node.last_seen
        elif node.platform_id and node.platform_id in self.platforms:
            plat = self.platforms[node.platform_id]
            if plat.position is not None:
                node.position = self._enrich_pos(plat.position)
                node.velocity = plat.velocity
                node.attitude = plat.attitude
                node.uncertainty = plat.uncertainty
                node.fix_source = plat.fix_source
                node.position_timestamp = plat.last_seen
                node.position_inherited_from_platform = True

        self.nodes[node.node_id] = node
        self._record_history(node)
        self._persist_entity("node", node.node_id, node)
        self._recompute_links_for_node(node.node_id)
        self._evaluate_geofences_for_node(node)

        if emit_event:
            self._emit(
                "NODE_UPSERT",
                f"{node.node_type.value} {node.name} ({node.node_id}) registered/updated",
                entity_id=node.node_id,
                payload={"node": node.model_dump(mode="json")},
            )
        return node

    def heartbeat_node(self, node_id: str) -> NetworkNode | None:
        node = self.nodes.get(node_id)
        if node is None:
            return None
        prev_state = node.state
        node.last_seen = utc_now()
        if node.state in (NodeState.STALE, NodeState.OFFLINE):
            node.state = NodeState.ONLINE
        self._persist_entity("node", node.node_id, node)
        if prev_state != node.state:
            self._emit(
                "NODE_STATE_CHANGED",
                f"Node {node.name} recovered: {prev_state.value} -> {node.state.value}",
                entity_id=node.node_id,
                payload={"previous": prev_state.value, "state": node.state.value},
            )
        return node

    def delete_node(self, node_id: str) -> bool:
        removed = self.nodes.pop(node_id, None)
        if removed is None:
            return False
        self._delete_entity("node", node_id)
        # Clean up incident links
        dead_links = [
            lid
            for lid, lnk in self.links.items()
            if lnk.source_node_id == node_id or lnk.target_node_id == node_id
        ]
        for lid in dead_links:
            self.links.pop(lid, None)
            self._delete_entity("link", lid)
        for cell in self.cells.values():
            if node_id in cell.attached_ue_ids:
                cell.attached_ue_ids.remove(node_id)
        for gf in self.geofences.values():
            if node_id in gf.active_node_ids:
                gf.active_node_ids.remove(node_id)
        self._emit(
            "NODE_REMOVED",
            f"Node {removed.name} ({node_id}) deregistered",
            entity_id=node_id,
            payload={"removed_links": dead_links},
        )
        return True

    # ------------------------------------------------------------------
    # Cell, Link, and IAB Route Operations
    # ------------------------------------------------------------------
    def upsert_cell(self, cell: CellInfo, emit_event: bool = True) -> CellInfo:
        cell.last_seen = utc_now()
        self.cells[cell.cell_id] = cell
        self._persist_entity("cell", cell.cell_id, cell)
        if emit_event:
            self._emit(
                "CELL_UPSERT",
                f"Cell PCI={cell.pci} ({cell.nr_cgi}) on {cell.du_node_id}",
                entity_id=cell.cell_id,
                payload={"cell": cell.model_dump(mode="json")},
            )
        return cell

    def delete_cell(self, cell_id: str) -> bool:
        if cell_id not in self.cells:
            return False
        del self.cells[cell_id]
        self._delete_entity("cell", cell_id)
        self._emit("NODE_REMOVED", f"Cell {cell_id} removed", entity_id=cell_id)
        return True

    def upsert_link(self, link: TopologyLink, emit_event: bool = True) -> TopologyLink:
        prev = self.links.get(link.link_id)
        link.last_seen = utc_now()
        self._compute_link_geometry(link)
        self.links[link.link_id] = link
        self._persist_entity("link", link.link_id, link)
        if emit_event:
            if prev is not None and prev.state != link.state:
                self._emit(
                    "LINK_STATE_CHANGED",
                    f"Link {link.interface_type.value} {link.source_node_id}<->{link.target_node_id} {prev.state.value}->{link.state.value}",
                    entity_id=link.link_id,
                    payload={"link": link.model_dump(mode="json")},
                )
            else:
                self._emit(
                    "LINK_UPSERT",
                    f"Link {link.interface_type.value} {link.source_node_id}<->{link.target_node_id}",
                    entity_id=link.link_id,
                    payload={"link": link.model_dump(mode="json")},
                )
        return link

    def delete_link(self, link_id: str) -> bool:
        if link_id not in self.links:
            return False
        del self.links[link_id]
        self._delete_entity("link", link_id)
        self._emit("LINK_STATE_CHANGED", f"Link {link_id} removed", entity_id=link_id)
        return True

    def upsert_iab_route(self, route: IabRoute, emit_event: bool = True) -> IabRoute:
        route.last_seen = utc_now()
        if route.hop_count == 0 and route.hop_bap_addresses:
            route.hop_count = max(0, len(route.hop_bap_addresses) - 1)
        self.iab_routes[route.route_id] = route
        self._persist_entity("iab_route", route.route_id, route)
        if emit_event:
            self._emit(
                "IAB_ROUTE_UPDATED",
                f"IAB route {route.bap_routing_id} ({route.path_role}, {route.hop_count} hops, {route.state})",
                entity_id=route.route_id,
                payload={"route": route.model_dump(mode="json")},
            )
        return route

    def delete_iab_route(self, route_id: str) -> bool:
        if route_id not in self.iab_routes:
            return False
        del self.iab_routes[route_id]
        self._delete_entity("iab_route", route_id)
        self._emit("IAB_ROUTE_UPDATED", f"IAB route {route_id} removed", entity_id=route_id)
        return True

    # ------------------------------------------------------------------
    # Position Ingestion & Multi-Source Fusion
    # ------------------------------------------------------------------
    def _record_history(self, node: NetworkNode) -> None:
        if node.position is None:
            return
        pt = PositionHistoryPoint(
            lat=node.position.lat,
            lon=node.position.lon,
            alt_m=node.position.alt_m,
            speed_mps=node.velocity.speed_mps if node.velocity else 0.0,
            heading_deg=node.velocity.heading_deg if node.velocity else 0.0,
            fix_source=node.fix_source,
            timestamp=node.position_timestamp or utc_now(),
        )
        hist = self._history[node.node_id]
        # Avoid spamming identical consecutive coordinates
        if hist and hist[-1].lat == pt.lat and hist[-1].lon == pt.lon and hist[-1].alt_m == pt.alt_m:
            return
        hist.append(pt)
        self._persist_history_point(node.node_id, pt)

    def ingest_position(
        self, report: PositionReport, emit_event: bool = True
    ) -> dict[str, Any]:
        """Fuse a PositionReport into a Platform or NetworkNode."""
        if report.entity_type == "platform":
            plat = self.platforms.get(report.entity_id)
            if plat is None:
                plat = Platform(
                    platform_id=report.entity_id,
                    name=report.entity_id,
                )
            plat.position = self._enrich_pos(report.position)
            if report.velocity is not None:
                plat.velocity = report.velocity
            if report.attitude is not None:
                plat.attitude = report.attitude
            if report.uncertainty is not None:
                plat.uncertainty = report.uncertainty
            plat.fix_source = report.fix_source
            plat.last_seen = report.timestamp
            self.upsert_platform(plat, emit_event=emit_event)
            affected = [
                n.node_id
                for n in self.nodes.values()
                if n.platform_id == plat.platform_id
            ]
            return {
                "accepted": True,
                "entity_type": "platform",
                "entity_id": plat.platform_id,
                "propagated_node_ids": affected,
                "revision": self.revision,
            }

        # Node report with multi-source priority fusion
        node = self.nodes.get(report.entity_id)
        if node is None:
            return {
                "accepted": False,
                "reason": f"Unknown node_id '{report.entity_id}'",
                "entity_type": "node",
                "entity_id": report.entity_id,
            }

        if not report.force_override and node.position is not None and node.position_timestamp is not None:
            age_s = (report.timestamp - node.position_timestamp).total_seconds()
            incoming_prio = FIX_SOURCE_PRIORITY[report.fix_source]
            current_prio = FIX_SOURCE_PRIORITY[node.fix_source]
            # Reject lower-priority fix if current higher-priority fix is still fresh
            if incoming_prio < current_prio and age_s < self.cfg.lifecycle.position_stale_after_s:
                return {
                    "accepted": False,
                    "reason": (
                        f"Suppressed lower-priority fix ({report.fix_source.value}) "
                        f"while {node.fix_source.value} is fresh ({age_s:.1f}s old)"
                    ),
                    "entity_type": "node",
                    "entity_id": node.node_id,
                    "revision": self.revision,
                }

        node.position = self._enrich_pos(report.position)
        if report.velocity is not None:
            node.velocity = report.velocity
        if report.attitude is not None:
            node.attitude = report.attitude
        if report.uncertainty is not None:
            node.uncertainty = report.uncertainty
        node.fix_source = report.fix_source
        node.position_timestamp = report.timestamp
        node.position_inherited_from_platform = False
        node.last_seen = utc_now()
        if node.state in (NodeState.STALE, NodeState.OFFLINE):
            node.state = NodeState.ONLINE

        self._record_history(node)
        self._persist_entity("node", node.node_id, node)
        self._recompute_links_for_node(node.node_id)
        self._evaluate_geofences_for_node(node)

        if emit_event:
            self._emit(
                "POSITION_UPDATED",
                f"{node.name} moved to ({node.position.lat:.5f}, {node.position.lon:.5f}, {node.position.alt_m:.0f}m) via {node.fix_source.value}",
                entity_id=node.node_id,
                payload={"node": node.model_dump(mode="json")},
            )
        return {
            "accepted": True,
            "entity_type": "node",
            "entity_id": node.node_id,
            "revision": self.revision,
        }

    def ingest_lmf_report(self, lmf: LmfLocationReport) -> dict[str, Any]:
        """Normalize a 3GPP TS 29.572 Nlmf_Location LocationData report into NTPF."""
        target_node: NetworkNode | None = None
        if lmf.node_id and lmf.node_id in self.nodes:
            target_node = self.nodes[lmf.node_id]
        elif lmf.supi:
            for n in self.nodes.values():
                if n.supi == lmf.supi or (n.supi and n.supi.endswith(lmf.supi)):
                    target_node = n
                    break
        if target_node is None:
            # Auto-register UE discovered from LMF
            node_id = lmf.node_id or (
                f"ue-{lmf.supi.replace('imsi-', '')}" if lmf.supi else f"ue-{uuid.uuid4().hex[:6]}"
            )
            target_node = NetworkNode(
                node_id=node_id,
                name=f"UE {lmf.supi or node_id}",
                node_type=NodeType.UE,
                supi=lmf.supi,
                plmn=self.cfg.nf.plmn,
            )
            self.upsert_node(target_node, emit_event=True)

        modes_upper = {m.upper() for m in lmf.positioning_modes}
        if "A_GNSS" in modes_upper or "GNSS" in modes_upper:
            fix_src = PositionFixSource.GNSS
        elif modes_upper & {"DL_TDOA", "UL_TDOA", "MULTI_RTT", "DL_AOD", "UL_AOA", "NR_ECID"}:
            fix_src = PositionFixSource.LMF_NRPPA
        else:
            fix_src = PositionFixSource.LMF_LPP

        est = lmf.location_estimate
        ts = lmf.timestamp - timedelta(seconds=lmf.age_of_location_estimate)
        rep = PositionReport(
            entity_type="node",
            entity_id=target_node.node_id,
            position=GeoPosition(lat=est.lat, lon=est.lon, alt_m=est.altitude),
            velocity=lmf.velocity_estimate,
            uncertainty=PositionUncertainty(
                horizontal_m=est.uncertainty,
                vertical_m=est.uncertainty_altitude,
                confidence_pct=est.confidence,
                gad_shape=GadShape(est.shape),
            ),
            fix_source=fix_src,
            timestamp=ts,
        )
        res = self.ingest_position(rep, emit_event=True)
        res["lmf_modes"] = lmf.positioning_modes
        res["mapped_fix_source"] = fix_src.value
        return res

    def get_position_history(self, node_id: str, limit: int = 120) -> list[PositionHistoryPoint]:
        hist = self._history.get(node_id)
        if not hist:
            return []
        items = list(hist)
        return items[-max(1, min(limit, 500)) :]

    # ------------------------------------------------------------------
    # Link Geometry, Geofences & TTL Reaping
    # ------------------------------------------------------------------
    def _compute_link_geometry(self, link: TopologyLink) -> None:
        src = self.nodes.get(link.source_node_id)
        dst = self.nodes.get(link.target_node_id)
        if src is None or dst is None or src.position is None or dst.position is None:
            return
        dist = slant_distance_3d_m(src.position, dst.position)
        link.distance_m = round(dist, 2)
        if link.interface_type in RF_INTERFACES:
            if not link.metadata.get("external_rf_metrics"):
                link.atten_db = compute_broker_attenuation_db(dist)
                link.rsrp_dbm = estimate_rsrp_dbm(dist)
                # Rough SINR estimate from RSRP
                link.sinr_db = round(max(-5.0, min(30.0, (link.rsrp_dbm + 115.0) * 0.7)), 1)
            # NR air-interface slot + propagation latency estimate
            link.latency_ms = round(1.5 + (dist / 299792.458), 3)
        elif link.interface_type == InterfaceType.COLOCATED_IPC:
            link.latency_ms = 0.05
        elif link.interface_type == InterfaceType.O_FH:
            link.latency_ms = round(0.1 + (dist / 200000.0), 3)
        else:
            # Fiber/IP transport latency estimate
            if link.latency_ms is None:
                link.latency_ms = round(0.5 + (dist / 200000.0), 3)

    def _recompute_links_for_node(self, node_id: str) -> None:
        for link in self.links.values():
            if link.source_node_id == node_id or link.target_node_id == node_id:
                self._compute_link_geometry(link)

    def _recompute_all_link_geometries(self) -> None:
        for link in self.links.values():
            self._compute_link_geometry(link)

    def upsert_geofence(self, zone: GeofenceZone) -> GeofenceZone:
        self.geofences[zone.zone_id] = zone
        self._evaluate_geofences()
        self._persist_entity("geofence", zone.zone_id, zone)
        return zone

    def delete_geofence(self, zone_id: str) -> bool:
        if zone_id not in self.geofences:
            return False
        del self.geofences[zone_id]
        self._delete_entity("geofence", zone_id)
        return True

    def _evaluate_geofences_for_node(self, node: NetworkNode) -> None:
        if node.position is None:
            return
        for gf in self.geofences.values():
            dist = haversine_2d_m(
                node.position.lat, node.position.lon, gf.center_lat, gf.center_lon
            )
            inside = dist <= gf.radius_m
            was_inside = node.node_id in gf.active_node_ids
            if inside and not was_inside:
                gf.active_node_ids.append(node.node_id)
                self._emit(
                    "GEOFENCE_ENTER",
                    f"{node.name} entered geofence '{gf.name}' ({gf.zone_type})",
                    entity_id=node.node_id,
                    payload={"zone_id": gf.zone_id, "zone_name": gf.name, "distance_m": round(dist, 1)},
                )
            elif not inside and was_inside:
                gf.active_node_ids.remove(node.node_id)
                self._emit(
                    "GEOFENCE_EXIT",
                    f"{node.name} exited geofence '{gf.name}' ({gf.zone_type})",
                    entity_id=node.node_id,
                    payload={"zone_id": gf.zone_id, "zone_name": gf.name, "distance_m": round(dist, 1)},
                )

    def _evaluate_geofences(self) -> None:
        for node in self.nodes.values():
            self._evaluate_geofences_for_node(node)

    def reap_stale_nodes(self, now: datetime | None = None) -> int:
        """Transition expired nodes ONLINE -> STALE -> OFFLINE based on ttl_seconds."""
        ref_now = now or utc_now()
        transitions = 0
        for node in self.nodes.values():
            age_s = (ref_now - node.last_seen).total_seconds()
            target_state = node.state
            if age_s > node.ttl_seconds * 2:
                target_state = NodeState.OFFLINE
            elif age_s > node.ttl_seconds:
                target_state = NodeState.STALE
            if target_state != node.state:
                prev = node.state
                node.state = target_state
                transitions += 1
                self._persist_entity("node", node.node_id, node)
                self._emit(
                    "NODE_STATE_CHANGED",
                    f"Node {node.name} TTL transition: {prev.value} -> {target_state.value}",
                    entity_id=node.node_id,
                    payload={"previous": prev.value, "state": target_state.value, "age_s": round(age_s, 1)},
                )
        return transitions

    # ------------------------------------------------------------------
    # Topology Queries, Views & End-to-End Path Tracing
    # ------------------------------------------------------------------
    def _build_summary(self, nodes: list[NetworkNode], cells: list[CellInfo], links: list[TopologyLink], routes: list[IabRoute]) -> dict[str, Any]:
        by_layer: dict[str, int] = defaultdict(int)
        by_state: dict[str, int] = defaultdict(int)
        for n in nodes:
            by_layer[n.layer.value if n.layer else "UNKNOWN"] += 1
            by_state[n.state.value] += 1
        return {
            "total_platforms": len(self.platforms),
            "total_nodes": len(nodes),
            "online_nodes": by_state.get("ONLINE", 0),
            "degraded_nodes": by_state.get("DEGRADED", 0),
            "stale_nodes": by_state.get("STALE", 0),
            "offline_nodes": by_state.get("OFFLINE", 0),
            "by_layer": dict(by_layer),
            "total_cells": len(cells),
            "active_cells": sum(1 for c in cells if c.state.value == "ACTIVE"),
            "total_links": len(links),
            "up_links": sum(1 for l in links if l.state == LinkState.UP),
            "total_iab_routes": len(routes),
            "active_iab_routes": sum(1 for r in routes if r.state == "ACTIVE"),
        }

    def snapshot(
        self,
        layer: str | None = None,
        node_type: str | None = None,
        plmn: str | None = None,
        tac: int | None = None,
        cell_id: str | None = None,
        cu_id: str | None = None,
        du_id: str | None = None,
        bap_address: int | None = None,
        bbox: tuple[float, float, float, float] | None = None,
    ) -> TopologySnapshot:
        nodes = list(self.nodes.values())
        if layer:
            nodes = [n for n in nodes if n.layer and n.layer.value == layer.upper()]
        if node_type:
            nodes = [n for n in nodes if n.node_type.value == node_type.upper()]
        if plmn:
            nodes = [n for n in nodes if n.plmn == plmn]
        if tac is not None:
            nodes = [n for n in nodes if n.tac == tac]
        if cell_id:
            cell = self.cells.get(cell_id)
            keep = set()
            if cell:
                keep.add(cell.du_node_id)
                if cell.ru_node_id:
                    keep.add(cell.ru_node_id)
                if cell.cu_cp_node_id:
                    keep.add(cell.cu_cp_node_id)
                keep.update(cell.attached_ue_ids)
            nodes = [n for n in nodes if n.node_id in keep or n.serving_cell_id == cell_id]
        if cu_id:
            keep = {cu_id}
            for lnk in self.links.values():
                if lnk.source_node_id == cu_id:
                    keep.add(lnk.target_node_id)
                elif lnk.target_node_id == cu_id:
                    keep.add(lnk.source_node_id)
            nodes = [n for n in nodes if n.node_id in keep]
        if du_id:
            keep = {du_id}
            for lnk in self.links.values():
                if lnk.source_node_id == du_id:
                    keep.add(lnk.target_node_id)
                elif lnk.target_node_id == du_id:
                    keep.add(lnk.source_node_id)
            nodes = [n for n in nodes if n.node_id in keep]
        if bap_address is not None:
            nodes = [n for n in nodes if n.bap_address == bap_address]
        if bbox is not None:
            min_lon, min_lat, max_lon, max_lat = bbox
            nodes = [
                n
                for n in nodes
                if n.position is not None
                and min_lon <= n.position.lon <= max_lon
                and min_lat <= n.position.lat <= max_lat
            ]

        node_ids = {n.node_id for n in nodes}
        links = [
            l
            for l in self.links.values()
            if l.source_node_id in node_ids and l.target_node_id in node_ids
        ]
        cells = [
            c
            for c in self.cells.values()
            if (cell_id is None or c.cell_id == cell_id)
            and (c.du_node_id in node_ids or (c.ru_node_id and c.ru_node_id in node_ids))
        ]
        routes = [
            r
            for r in self.iab_routes.values()
            if not r.hop_node_ids or any(h in node_ids for h in r.hop_node_ids)
        ]

        nrf_status = self.nrf_status_provider() if self.nrf_status_provider else {"mode": "STANDALONE", "registered": False}
        return TopologySnapshot(
            revision=self.revision,
            generated_at=utc_now(),
            nf_instance_id=self.cfg.nf.instance_id,
            plmn=self.cfg.nf.plmn,
            scenario=self.active_scenario,
            nrf_status=nrf_status,
            platforms=list(self.platforms.values()),
            nodes=nodes,
            cells=cells,
            links=links,
            iab_routes=routes,
            geofences=list(self.geofences.values()),
            summary=self._build_summary(nodes, cells, links, routes),
        )

    def query_by_cell(self, cell_id: str) -> dict[str, Any] | None:
        cell = self.cells.get(cell_id)
        if cell is None:
            return None
        du_node = self.nodes.get(cell.du_node_id)
        ru_node = self.nodes.get(cell.ru_node_id) if cell.ru_node_id else None
        cu_cp_node = self.nodes.get(cell.cu_cp_node_id) if cell.cu_cp_node_id else None
        attached_ids = set(cell.attached_ue_ids) | {
            n.node_id for n in self.nodes.values() if n.serving_cell_id == cell_id
        }
        attached_ues = [self.nodes[uid] for uid in sorted(attached_ids) if uid in self.nodes]
        relevant_ids = {cell.du_node_id} | attached_ids
        if cell.ru_node_id:
            relevant_ids.add(cell.ru_node_id)
        if cell.cu_cp_node_id:
            relevant_ids.add(cell.cu_cp_node_id)
        links = [
            l
            for l in self.links.values()
            if l.cell_id == cell_id
            or (l.source_node_id in relevant_ids and l.target_node_id in relevant_ids)
        ]
        return {
            "cell": cell,
            "du_node": du_node,
            "ru_node": ru_node,
            "cu_cp_node": cu_cp_node,
            "attached_ues": attached_ues,
            "links": links,
        }

    def query_by_iab_route(self, route_id: str) -> dict[str, Any] | None:
        route = self.iab_routes.get(route_id)
        if route is None:
            return None
        hop_nodes = [self.nodes[nid] for nid in route.hop_node_ids if nid in self.nodes]
        hop_set = set(route.hop_node_ids)
        hop_links: list[TopologyLink] = []
        total_dist = 0.0
        for idx in range(len(route.hop_node_ids) - 1):
            a, b = route.hop_node_ids[idx], route.hop_node_ids[idx + 1]
            for lnk in self.links.values():
                if {lnk.source_node_id, lnk.target_node_id} == {a, b}:
                    hop_links.append(lnk)
                    if lnk.distance_m:
                        total_dist += lnk.distance_m
                    break
        # Include F1/Xn anchor links if present
        if not hop_links:
            hop_links = [
                l
                for l in self.links.values()
                if l.source_node_id in hop_set and l.target_node_id in hop_set
            ]
        return {
            "route": route,
            "nodes": hop_nodes,
            "links": hop_links,
            "total_distance_m": round(total_dist, 2),
        }

    def trace_path_to_core(self, start_node_id: str) -> PathTraceResult:
        """Trace end-to-end active topology path from any UE/IAB-MT/RU/DU up to UPF (or AMF)."""
        if start_node_id not in self.nodes:
            return PathTraceResult(start_node_id=start_node_id, reachable=False)

        # Prefer CORE_UPF for user-plane data path; fall back to CORE_AMF
        targets = [
            n.node_id for n in self.nodes.values() if n.node_type == NodeType.CORE_UPF and n.state != NodeState.OFFLINE
        ]
        if not targets:
            targets = [
                n.node_id for n in self.nodes.values() if n.node_type == NodeType.CORE_AMF and n.state != NodeState.OFFLINE
            ]
        if not targets:
            return PathTraceResult(start_node_id=start_node_id, reachable=False)

        # Build adjacency prioritizing active user-plane + backhaul + IPC links
        iface_weight: dict[InterfaceType, float] = {
            InterfaceType.UU_ACCESS: 10.0,
            InterfaceType.UU_BH_MCG: 12.0,
            InterfaceType.UU_BH_SCG: 15.0,
            InterfaceType.COLOCATED_IPC: 1.0,
            InterfaceType.O_FH: 2.0,
            InterfaceType.F1_U: 5.0,
            InterfaceType.F1_C: 9.0,
            InterfaceType.N3: 5.0,
            InterfaceType.N2: 11.0,
            InterfaceType.E1: 12.0,
            InterfaceType.XN_U: 7.0,
            InterfaceType.XN_C: 12.0,
            InterfaceType.N4: 20.0,
            InterfaceType.SBI: 25.0,
        }

        adj: dict[str, list[tuple[str, TopologyLink, float]]] = defaultdict(list)
        for lnk in self.links.values():
            if lnk.state == LinkState.DOWN:
                continue
            src_n = self.nodes.get(lnk.source_node_id)
            dst_n = self.nodes.get(lnk.target_node_id)
            if not src_n or not dst_n:
                continue
            if src_n.state == NodeState.OFFLINE or dst_n.state == NodeState.OFFLINE:
                continue
            w = iface_weight.get(lnk.interface_type, 20.0) * max(1, lnk.metric)
            if lnk.state == LinkState.DEGRADED:
                w *= 2.0
            adj[lnk.source_node_id].append((lnk.target_node_id, lnk, w))
            adj[lnk.target_node_id].append((lnk.source_node_id, lnk, w))

        # Dijkstra from start_node_id
        dist_map: dict[str, float] = {start_node_id: 0.0}
        prev_map: dict[str, tuple[str, TopologyLink]] = {}
        heap: list[tuple[float, str]] = [(0.0, start_node_id)]
        target_set = set(targets)
        found_target: str | None = None

        while heap:
            cost, curr = heapq.heappop(heap)
            if cost > dist_map.get(curr, float("inf")):
                continue
            if curr in target_set:
                found_target = curr
                break
            for nxt, lnk, w in adj.get(curr, []):
                nc = cost + w
                if nc < dist_map.get(nxt, float("inf")):
                    dist_map[nxt] = nc
                    prev_map[nxt] = (curr, lnk)
                    heapq.heappush(heap, (nc, nxt))

        if found_target is None:
            return PathTraceResult(start_node_id=start_node_id, reachable=False)

        # Reconstruct path
        node_ids: list[str] = [found_target]
        link_ids: list[str] = []
        hops: list[PathHopDetail] = []
        cell_ids: set[str] = set()
        total_dist = 0.0
        total_lat = 0.0

        curr = found_target
        while curr != start_node_id:
            prev_node, lnk = prev_map[curr]
            node_ids.append(prev_node)
            link_ids.append(lnk.link_id)
            if lnk.cell_id:
                cell_ids.add(lnk.cell_id)
            if lnk.distance_m:
                total_dist += lnk.distance_m
            if lnk.latency_ms:
                total_lat += lnk.latency_ms
            hops.append(
                PathHopDetail(
                    from_node_id=prev_node,
                    to_node_id=curr,
                    link_id=lnk.link_id,
                    interface_type=lnk.interface_type,
                    distance_m=lnk.distance_m,
                    latency_ms=lnk.latency_ms,
                )
            )
            curr = prev_node

        node_ids.reverse()
        link_ids.reverse()
        hops.reverse()

        node_set = set(node_ids)
        matched_routes = [
            r.route_id
            for r in self.iab_routes.values()
            if r.state == "ACTIVE"
            and len(r.hop_node_ids) >= 2
            and sum(1 for h in r.hop_node_ids if h in node_set) >= 2
        ]

        return PathTraceResult(
            start_node_id=start_node_id,
            target_node_id=found_target,
            reachable=True,
            hop_count=len(hops),
            node_ids=node_ids,
            link_ids=link_ids,
            cell_ids=sorted(cell_ids),
            iab_route_ids=matched_routes,
            total_distance_m=round(total_dist, 2),
            estimated_latency_ms=round(total_lat, 3),
            hops=hops,
        )

    def query_proximity(
        self, lat: float, lon: float, radius_m: float
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for node in self.nodes.values():
            if node.position is None:
                continue
            d = haversine_2d_m(lat, lon, node.position.lat, node.position.lon)
            if d <= radius_m:
                results.append(
                    {
                        "node_id": node.node_id,
                        "name": node.name,
                        "node_type": node.node_type.value,
                        "layer": node.layer.value if node.layer else None,
                        "distance_m": round(d, 2),
                        "position": node.position.model_dump(mode="json"),
                    }
                )
        results.sort(key=lambda item: item["distance_m"])
        return results

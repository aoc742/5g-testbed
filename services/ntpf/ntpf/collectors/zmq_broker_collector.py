"""Live collector & closed-loop RF propagation synchronizer for tools/zmq-rf-broker."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from ..geo import compute_broker_attenuation_db, compute_delay_samples, slant_distance_3d_m
from ..models import InterfaceType, LinkState, TopologyLink
from ..store import TopologyPositionStore


class ZmqBrokerCollector:
    """Queries zmq-rf-broker TCP JSON control server (port 5555) and optionally syncs RF path loss."""

    def __init__(self, host: str, port: int = 5555, timeout_s: float = 1.0) -> None:
        self.host = host
        self.port = port
        self.timeout_s = timeout_s
        self.last_stats: dict[str, Any] = {"ok": False, "reachable": False, "active_rf_links": 0}

    async def send_command(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port), timeout=self.timeout_s
            )
            writer.write((json.dumps(payload) + "\n").encode("utf-8"))
            await writer.drain()
            raw = await asyncio.wait_for(reader.readline(), timeout=self.timeout_s)
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass
            if not raw:
                return None
            return json.loads(raw.decode("utf-8"))
        except Exception:  # noqa: BLE001
            return None

    async def collect(self, store: TopologyPositionStore) -> dict[str, Any]:
        resp = await self.send_command({"cmd": "status"})
        if not resp or not resp.get("ok"):
            self.last_stats = {"ok": False, "reachable": False, "active_rf_links": 0}
            return self.last_stats

        links = resp.get("links", [])
        # Match broker link pairs onto existing RF links in the store where possible
        updated = 0
        for bl in links:
            tx = str(bl.get("tx", ""))
            rx = str(bl.get("rx", ""))
            atten = float(bl.get("atten_db", 0.0))
            delay_s = int(bl.get("delay_samples", 0))
            for lnk in store.links.values():
                if lnk.interface_type in (
                    InterfaceType.UU_ACCESS,
                    InterfaceType.UU_BH_MCG,
                    InterfaceType.UU_BH_SCG,
                ):
                    if (tx in lnk.source_node_id and rx in lnk.target_node_id) or (
                        tx in lnk.target_node_id and rx in lnk.source_node_id
                    ):
                        lnk.atten_db = atten
                        lnk.state = LinkState.DOWN if bl.get("muted") else LinkState.UP
                        lnk.metadata["broker_delay_samples"] = delay_s
                        lnk.metadata["external_rf_metrics"] = True
                        updated += 1

        self.last_stats = {
            "ok": True,
            "reachable": True,
            "mix_blocks": resp.get("mix_blocks", 0),
            "broker_nodes": len(resp.get("nodes", [])),
            "active_rf_links": len(links),
            "matched_store_links": updated,
        }
        return self.last_stats

    async def sync_rf_from_positions(
        self, store: TopologyPositionStore, dry_run: bool = False
    ) -> dict[str, Any]:
        """Compute 3D distance-derived attenuation & delay for all RF links and optionally push to broker."""
        computed: list[dict[str, Any]] = []
        pushed = 0
        for lnk in store.links.values():
            if lnk.interface_type not in (
                InterfaceType.UU_ACCESS,
                InterfaceType.UU_BH_MCG,
                InterfaceType.UU_BH_SCG,
            ):
                continue
            src = store.nodes.get(lnk.source_node_id)
            dst = store.nodes.get(lnk.target_node_id)
            if not src or not dst or not src.position or not dst.position:
                continue
            dist = slant_distance_3d_m(src.position, dst.position)
            atten = compute_broker_attenuation_db(dist)
            delay_samples = compute_delay_samples(dist)
            item = {
                "link_id": lnk.link_id,
                "a": src.metadata.get("broker_name", src.node_id),
                "b": dst.metadata.get("broker_name", dst.node_id),
                "distance_m": round(dist, 2),
                "atten_db": atten,
                "delay_samples": delay_samples,
                "muted": lnk.state == LinkState.DOWN,
                "pushed": False,
            }
            if not dry_run:
                res = await self.send_command(
                    {
                        "cmd": "set_bidir",
                        "a": item["a"],
                        "b": item["b"],
                        "atten_db": atten,
                        "delay_samples": delay_samples,
                        "muted": item["muted"],
                    }
                )
                if res and res.get("ok"):
                    item["pushed"] = True
                    pushed += 1
            computed.append(item)

        return {
            "dry_run": dry_run,
            "broker_endpoint": f"{self.host}:{self.port}",
            "links_computed": len(computed),
            "links_pushed": pushed,
            "links": computed,
        }

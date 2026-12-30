"""ATAK / TAKX Comms Overlay CoT 2.0 XML Generator & Emitter.

Requirement: MOB-OPS-002
Integrates directly with the existing containerized TAK Server (`tak-server:8087`,
TCP/UDP) provided by `feat/takx-ntpf-plugin`. Generates standards-compliant
Cursor-on-Target (CoT 2.0) XML events for:
  - Live 5G tactical bubble health (GREEN/AMBER/RED), PACE tier (P/A/C/E),
    active Battle-Drill posture, RF coverage ellipse, and A/B boot slot state
  - EW jammer bearing / PRB jamming alerts
  - Watchdog & autonomous A/B rollback alarms
"""

from __future__ import annotations

import json
import logging
import socket
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

logger = logging.getLogger("ocudu.mobile.atak_overlay")

VALID_PACE_TIERS = ("P", "A", "C", "E")
VALID_BUBBLE_HEALTH = ("GREEN", "AMBER", "RED")


def _cot_timestamp(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


@dataclass(frozen=True)
class CommsOverlayState:
    """Snapshot of a tactical 5G node's live comms posture for TAK CoT emission."""

    node_id: str
    callsign: str
    lat: float
    lon: float
    hae_m: float = 0.0
    pace_tier: str = "P"
    bubble_health: str = "GREEN"
    battle_drill: str = "convoy_otm"
    rf_radius_m: float = 2500.0
    active_ues: int = 0
    active_slot: str = "slot_a"
    jammed_prb_ratio: float = 0.0
    group_name: str = "Cyan"
    group_role: str = "HQ"

    def __post_init__(self) -> None:
        if self.pace_tier not in VALID_PACE_TIERS:
            raise ValueError(f"Invalid PACE tier {self.pace_tier!r}; must be one of {VALID_PACE_TIERS}")
        if self.bubble_health not in VALID_BUBBLE_HEALTH:
            raise ValueError(
                f"Invalid bubble_health {self.bubble_health!r}; must be one of {VALID_BUBBLE_HEALTH}"
            )


def build_comms_status_cot(
    state: CommsOverlayState,
    *,
    now_utc: datetime | None = None,
    stale_seconds: int = 60,
) -> str:
    """Build a valid TAK CoT 2.0 XML event representing live 5G bubble & PACE state."""
    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    stale = now + timedelta(seconds=stale_seconds)

    event = ET.Element(
        "event",
        {
            "version": "2.0",
            "uid": f"OCUDU-5G-{state.node_id}",
            "type": "a-f-G-U-C-I",
            "how": "m-g",
            "time": _cot_timestamp(now),
            "start": _cot_timestamp(now),
            "stale": _cot_timestamp(stale),
        },
    )
    ET.SubElement(
        event,
        "point",
        {
            "lat": f"{state.lat:.6f}",
            "lon": f"{state.lon:.6f}",
            "hae": f"{state.hae_m:.1f}",
            "ce": "10.0",
            "le": "10.0",
        },
    )

    detail = ET.SubElement(event, "detail")
    ET.SubElement(detail, "contact", {"callsign": f"{state.callsign} [PACE:{state.pace_tier}]"})
    ET.SubElement(detail, "__group", {"name": state.group_name, "role": state.group_role})
    ET.SubElement(
        detail,
        "status",
        {"readiness": "true" if state.bubble_health != "RED" else "false"},
    )
    ET.SubElement(
        detail,
        "comms_overlay",
        {
            "node_id": state.node_id,
            "pace_tier": state.pace_tier,
            "bubble_health": state.bubble_health,
            "battle_drill": state.battle_drill,
            "rf_radius_m": f"{state.rf_radius_m:.1f}",
            "active_ues": str(state.active_ues),
            "active_slot": state.active_slot,
            "jammed_prb_ratio": f"{state.jammed_prb_ratio:.3f}",
        },
    )

    # Render RF coverage bubble as a CoT shape ellipse for ATAK/TAKX map display.
    shape = ET.SubElement(detail, "shape")
    ET.SubElement(
        shape,
        "ellipse",
        {
            "major": f"{state.rf_radius_m:.1f}",
            "minor": f"{state.rf_radius_m:.1f}",
            "angle": "0.0",
        },
    )

    remarks = ET.SubElement(detail, "remarks")
    remarks.text = (
        f"5G Bubble={state.bubble_health} | PACE={state.pace_tier} | "
        f"Drill={state.battle_drill} | UEs={state.active_ues} | "
        f"RF={state.rf_radius_m:.0f}m | Slot={state.active_slot}"
    )

    return ET.tostring(event, encoding="unicode", xml_declaration=False)


def build_ew_alert_cot(
    *,
    node_id: str,
    callsign: str,
    lat: float,
    lon: float,
    bearing_deg: float,
    jammed_prb_ratio: float,
    severity: str = "HIGH",
    classification: str = "narrowband_jamming",
    now_utc: datetime | None = None,
    stale_seconds: int = 120,
) -> str:
    """Build a TAK CoT 2.0 XML EW jammer bearing & interference alert event."""
    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    stale = now + timedelta(seconds=stale_seconds)
    normalized_bearing = float(bearing_deg) % 360.0

    event = ET.Element(
        "event",
        {
            "version": "2.0",
            "uid": f"OCUDU-EW-{node_id}",
            "type": "a-h-G-E-X-E",
            "how": "h-e",
            "time": _cot_timestamp(now),
            "start": _cot_timestamp(now),
            "stale": _cot_timestamp(stale),
        },
    )
    ET.SubElement(
        event,
        "point",
        {
            "lat": f"{lat:.6f}",
            "lon": f"{lon:.6f}",
            "hae": "0.0",
            "ce": "50.0",
            "le": "50.0",
        },
    )
    detail = ET.SubElement(event, "detail")
    ET.SubElement(detail, "contact", {"callsign": f"EW-JAM-{callsign}"})
    ET.SubElement(
        detail,
        "ew_alert",
        {
            "node_id": node_id,
            "bearing_deg": f"{normalized_bearing:.1f}",
            "jammed_prb_ratio": f"{jammed_prb_ratio:.3f}",
            "severity": severity,
            "classification": classification,
        },
    )
    remarks = ET.SubElement(detail, "remarks")
    remarks.text = (
        f"EW Jammer Detected by {callsign}: class={classification} "
        f"bearing={normalized_bearing:.1f}deg jammed_prbs={jammed_prb_ratio * 100:.1f}% severity={severity}"
    )
    return ET.tostring(event, encoding="unicode", xml_declaration=False)


def build_watchdog_alarm_cot(
    *,
    node_id: str,
    callsign: str,
    lat: float,
    lon: float,
    active_slot: str,
    alarm_type: str,
    detail_msg: str,
    severity: str = "CRITICAL",
    now_utc: datetime | None = None,
    stale_seconds: int = 180,
) -> str:
    """Build a TAK CoT 2.0 XML watchdog / A/B rollback alarm event."""
    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    stale = now + timedelta(seconds=stale_seconds)

    event = ET.Element(
        "event",
        {
            "version": "2.0",
            "uid": f"OCUDU-WD-{node_id}",
            "type": "b-a-o-tbl",
            "how": "m-g",
            "time": _cot_timestamp(now),
            "start": _cot_timestamp(now),
            "stale": _cot_timestamp(stale),
        },
    )
    ET.SubElement(
        event,
        "point",
        {
            "lat": f"{lat:.6f}",
            "lon": f"{lon:.6f}",
            "hae": "0.0",
            "ce": "15.0",
            "le": "15.0",
        },
    )
    detail = ET.SubElement(event, "detail")
    ET.SubElement(detail, "contact", {"callsign": f"WD-{callsign}"})
    ET.SubElement(
        detail,
        "watchdog_alarm",
        {
            "node_id": node_id,
            "active_slot": active_slot,
            "alarm_type": alarm_type,
            "severity": severity,
        },
    )
    remarks = ET.SubElement(detail, "remarks")
    remarks.text = f"[{severity}] {alarm_type} on {callsign} ({active_slot}): {detail_msg}"
    return ET.tostring(event, encoding="unicode", xml_declaration=False)


class TakCotEmitter:
    """Streams TAK CoT 2.0 XML events over UDP or TCP to `tak-server:8087`."""

    def __init__(
        self,
        host: str = "tak-server",
        port: int = 8087,
        protocol: str = "udp",
        timeout_s: float = 2.0,
    ) -> None:
        if protocol not in ("udp", "tcp"):
            raise ValueError(f"Unsupported TAK protocol {protocol!r}; expected 'udp' or 'tcp'")
        self.host = host
        self.port = int(port)
        self.protocol = protocol
        self.timeout_s = float(timeout_s)
        self.tx_count: int = 0
        self.tx_errors: int = 0
        self.last_xml: str | None = None

    def send_udp(self, cot_xml: str) -> int:
        payload = cot_xml.encode("utf-8")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(self.timeout_s)
            sent = sock.sendto(payload, (self.host, self.port))
        self.tx_count += 1
        self.last_xml = cot_xml
        return sent

    def send_tcp(self, cot_xml: str) -> int:
        payload = (cot_xml.strip() + "\n").encode("utf-8")
        with socket.create_connection((self.host, self.port), timeout=self.timeout_s) as sock:
            sock.sendall(payload)
        self.tx_count += 1
        self.last_xml = cot_xml
        return len(payload)

    def emit(self, cot_xml: str, *, suppress_network_errors: bool = False) -> bool:
        """Emit a CoT 2.0 XML event using configured UDP or TCP transport."""
        try:
            if self.protocol == "udp":
                self.send_udp(cot_xml)
            else:
                self.send_tcp(cot_xml)
            logger.info(
                json.dumps(
                    {
                        "event": "tak_cot_emitted",
                        "host": self.host,
                        "port": self.port,
                        "protocol": self.protocol,
                        "bytes": len(cot_xml.encode("utf-8")),
                    },
                    sort_keys=True,
                )
            )
            return True
        except OSError as exc:
            self.tx_errors += 1
            self.last_xml = cot_xml
            logger.warning(
                json.dumps(
                    {
                        "event": "tak_cot_emit_failed",
                        "host": self.host,
                        "port": self.port,
                        "protocol": self.protocol,
                        "error": str(exc),
                    },
                    sort_keys=True,
                )
            )
            if not suppress_network_errors:
                raise
            return False

    def status_dict(self) -> dict[str, Any]:
        return {
            "host": self.host,
            "port": self.port,
            "protocol": self.protocol,
            "tx_count": self.tx_count,
            "tx_errors": self.tx_errors,
        }

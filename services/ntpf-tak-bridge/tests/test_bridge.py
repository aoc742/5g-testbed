"""Unit tests for the Companion NTPF -> TAK / TAKX CoT 2.0 XML Gateway."""

from __future__ import annotations

import socket
import xml.etree.ElementTree as ET
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ntpf_tak_bridge import (  # noqa: E402
    CotTransport,
    build_cell_sector_cot_xml,
    build_geofence_cot_xml,
    build_link_cot_xml,
    build_node_cot_xml,
    resolve_cot_type,
    translate_topology_to_cot_batch,
)


def _sample_topology() -> dict:
    return {
        "afId": "takx-cot-bridge",
        "revision": 42,
        "platforms": [
            {"platformId": "plat-uav", "name": "Condor-2 UAV", "platformType": "AIRBORNE_UAV"},
            {"platformId": "plat-veh", "name": "Alpha Vehicle", "platformType": "GROUND_VEHICLE"},
        ],
        "nodes": [
            {
                "nodeId": "amf-0",
                "name": "Open5GS AMF",
                "nodeType": "CORE_AMF",
                "layer": "CORE",
                "state": "ONLINE",
                "ipAddresses": ["10.53.1.2"],
                "locationData": {
                    "fixSource": "RTK_GNSS",
                    "locationEstimate": {"point": {"lat": 38.8977, "lon": -77.0365, "altitude": 15.0}, "uncertainty": 1.2},
                },
            },
            {
                "nodeId": "iab-du-2",
                "name": "IAB-DU-2 (UAV)",
                "nodeType": "IAB_DU",
                "layer": "DU",
                "state": "ONLINE",
                "platformId": "plat-uav",
                "bapAddress": "0x003",
                "locationData": {
                    "fixSource": "INS",
                    "locationEstimate": {"point": {"lat": 38.9023, "lon": -77.0255, "altitude": 135.0}, "uncertainty": 2.5},
                    "velocityEstimate": {"hSpeed": 15.0, "bearing": 110.0},
                },
            },
            {
                "nodeId": "ue-field-01",
                "name": "Recon UE-01",
                "nodeType": "UE",
                "layer": "UE",
                "state": "ONLINE",
                "supi": "imsi-001010123456782",
                "servingCellId": "00101-0x66c003",
                "locationData": {
                    "fixSource": "LMF_NRPPA",
                    "locationEstimate": {"point": {"lat": 38.9033, "lon": -77.0227, "altitude": 16.5}, "uncertainty": 6.0},
                },
            },
        ],
        "cells": [
            {
                "cellId": "00101-0x66c003",
                "nrCgi": "00101-0x00066c003",
                "pci": 3,
                "band": 78,
                "dlArfcn": 632628,
                "duNodeId": "iab-du-2",
                "iabSupport": True,
                "mobileIabCell": False,
                "sectorGeometry": {"azimuthDeg": 60.0, "beamwidthDeg": 120.0, "rangeM": 700.0, "omni": False},
            }
        ],
        "links": [
            {
                "linkId": "uu:iab-du-2->ue-field-01",
                "sourceNodeId": "iab-du-2",
                "targetNodeId": "ue-field-01",
                "interfaceType": "UU_ACCESS",
                "state": "UP",
                "distanceM": 285.4,
                "rsrpDbm": -76.5,
            }
        ],
        "geofences": [
            {
                "zoneId": "gf-forward",
                "name": "Forward Ops Box",
                "zoneType": "MISSION_BOX",
                "center": {"lat": 38.9025, "lon": -77.0245},
                "radiusM": 500.0,
            }
        ],
    }


def test_cot_type_resolution_and_xml_validity() -> None:
    topo = _sample_topology()
    plats = {p["platformId"]: p for p in topo["platforms"]}
    nodes = {n["nodeId"]: n for n in topo["nodes"]}

    assert resolve_cot_type(nodes["amf-0"], plats) == "a-f-G-I-U-C"
    assert resolve_cot_type(nodes["iab-du-2"], plats) == "a-f-A-M-F-Q"
    assert resolve_cot_type(nodes["ue-field-01"], plats) == "a-f-G-U-U"

    batch = translate_topology_to_cot_batch(topo)
    # 3 nodes + 1 link + 1 cell sector + 1 geofence = 6 valid CoT 2.0 XML docs
    assert len(batch) == 6
    uids = set()
    for xml_str in batch:
        root = ET.fromstring(xml_str)
        assert root.tag == "event"
        assert root.attrib["version"] == "2.0"
        uids.add(root.attrib["uid"])
    assert "ntpf-node-iab-du-2" in uids
    assert "ntpf-link-uu:iab-du-2->ue-field-01" in uids
    assert "ntpf-cell-00101-0x66c003" in uids
    assert "ntpf-zone-gf-forward" in uids


def test_udp_unicast_loopback_emission() -> None:
    recv_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    recv_sock.bind(("127.0.0.1", 0))
    recv_sock.settimeout(2.0)
    port = recv_sock.getsockname()[1]

    tx = CotTransport("udp-unicast", "127.0.0.1", port)
    topo = _sample_topology()
    xml_msg = build_node_cot_xml(topo["nodes"][1], {p["platformId"]: p for p in topo["platforms"]})
    assert xml_msg is not None

    import asyncio

    asyncio.run(tx.send(xml_msg))
    data, _ = recv_sock.recvfrom(8192)
    root = ET.fromstring(data.decode("utf-8"))
    assert root.attrib["uid"] == "ntpf-node-iab-du-2"
    assert root.attrib["type"] == "a-f-A-M-F-Q"

    tx.close()
    recv_sock.close()

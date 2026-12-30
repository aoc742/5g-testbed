package org.ocudu.takx.ntpf;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import gov.tak.api.comms.commo.ICotEventSender;
import gov.tak.api.cot.event.CotEvent;
import gov.takx.api.coordinatesystem.ILocation;
import gov.takx.api.globe.IGlobeDelegate;
import gov.takx.api.globe.IGlobeManager;
import gov.takx.api.mapobject.IMapObject;
import gov.takx.api.mapobject.IShapeCircleMapObject;
import gov.takx.api.mapobject.IShapePathMapObject;
import gov.takx.api.mapobject.IShapeRangeFanMapObject;
import gov.takx.api.plugin.annotations.AppPlugin;
import gov.takx.api.plugin.annotations.AppSwingUIProvider;
import gov.takx.api.plugin.annotations.PluginDescriptor;
import gov.takx.api.plugin.annotations.PluginSpecification;
import gov.takx.api.plugin.app.IAppPluginDelegate;
import gov.takx.api.shapes.IMutableCircle;
import gov.takx.api.shapes.IMutablePolyline;
import gov.takx.api.shapes.IMutableRangeFan;
import gov.takx.api.shapes.IShapeService;
import gov.takx.api.shapes.ShapeOptions;
import gov.takx.api.ui.IUISpaceManager;
import gov.takx.dataservices.shapes.Circle;
import gov.takx.dataservices.shapes.Polyline;
import gov.takx.dataservices.shapes.RangeFan;
import gov.takx.platform.ui.ComponentDescriptor;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Collection;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import org.junit.jupiter.api.Test;
import org.ocudu.takx.ntpf.client.NtpfApiClient;
import org.ocudu.takx.ntpf.cot.NtpfCotMapper;
import org.ocudu.takx.ntpf.model.NtpfModels.GeographicAreaData;
import org.ocudu.takx.ntpf.model.NtpfModels.LocationData;
import org.ocudu.takx.ntpf.model.NtpfModels.NodeData;
import org.ocudu.takx.ntpf.model.NtpfModels.PathTraceData;
import org.ocudu.takx.ntpf.model.NtpfModels.PlatformData;
import org.ocudu.takx.ntpf.model.NtpfModels.PointAltitude;
import org.ocudu.takx.ntpf.model.NtpfModels.ProblemDetailsData;
import org.ocudu.takx.ntpf.model.NtpfModels.TopologyEventData;
import org.ocudu.takx.ntpf.model.NtpfModels.TopologySnapshotData;
import org.ocudu.takx.ntpf.model.NtpfModels.VelocityEstimateData;
import org.ocudu.takx.ntpf.overlay.NtpfGlobeOverlayManager;

/**
 * Unit test suite for the TAKX 5.8.1 5G NTPF Topology &amp; Position Plugin.
 */
class NtpfTakxPluginTest {

    private static final String SAMPLE_TOPOLOGY_JSON = """
            {
              "afId": "takx-plugin",
              "revision": 42,
              "generatedAt": "2026-12-29T14:30:00Z",
              "nfInstanceId": "ntpf-001",
              "plmnId": { "mcc": "001", "mnc": "01" },
              "scenario": "iab-2hop-convoy",
              "supportedFeatures": "000f",
              "platforms": [
                {
                  "platformId": "plat-cmd",
                  "name": "Mobile Command Vehicle",
                  "platformType": "GROUND_VEHICLE",
                  "fixSource": "RTK_GNSS",
                  "position": { "lat": 37.7749, "lon": -122.4194, "altitude": 12.0 }
                },
                {
                  "platformId": "plat-iab1-veh",
                  "name": "Relay Vehicle Alpha",
                  "platformType": "GROUND_VEHICLE",
                  "fixSource": "RTK_GNSS",
                  "position": { "lat": 37.7769, "lon": -122.4139, "altitude": 16.0 }
                },
                {
                  "platformId": "plat-iab2-uav",
                  "name": "Airborne UAV Condor-2",
                  "platformType": "AIRBORNE_UAV",
                  "fixSource": "INS",
                  "position": { "lat": 37.7795, "lon": -122.4084, "altitude": 135.0 }
                }
              ],
              "nodes": [
                {
                  "nodeId": "upf-0",
                  "name": "Aether UPF",
                  "nodeType": "CORE_UPF",
                  "layer": "CORE",
                  "state": "ONLINE",
                  "platformId": "plat-cmd",
                  "ipAddresses": ["10.53.1.3", "10.45.0.1"],
                  "locationData": {
                    "nodeId": "upf-0",
                    "nodeType": "CORE_UPF",
                    "locationEstimate": {
                      "shape": "ELLIPSOID_POINT_ALTITUDE",
                      "point": { "lat": 37.7749, "lon": -122.4194, "altitude": 12.0 },
                      "uncertainty": 1.5,
                      "uncertaintyAltitude": 2.0
                    },
                    "velocityEstimate": { "hSpeed": 0.0, "bearing": 90.0, "vSpeed": 0.0, "vDirection": "UPWARD" },
                    "fixSource": "RTK_GNSS"
                  }
                },
                {
                  "nodeId": "cu-up-411",
                  "name": "OCUDU CU-UP (411)",
                  "nodeType": "CU_UP",
                  "layer": "CU",
                  "state": "ONLINE",
                  "platformId": "plat-cmd",
                  "ipAddresses": ["10.53.1.11"],
                  "locationData": {
                    "nodeId": "cu-up-411",
                    "nodeType": "CU_UP",
                    "locationEstimate": {
                      "shape": "ELLIPSOID_POINT_ALTITUDE",
                      "point": { "lat": 37.7750, "lon": -122.4190, "altitude": 12.0 }
                    },
                    "fixSource": "RTK_GNSS"
                  }
                },
                {
                  "nodeId": "du-donor-0",
                  "name": "Donor DU-0",
                  "nodeType": "DONOR_DU",
                  "layer": "DU",
                  "state": "ONLINE",
                  "platformId": "plat-cmd",
                  "bapAddress": "0x001",
                  "locationData": {
                    "nodeId": "du-donor-0",
                    "nodeType": "DONOR_DU",
                    "locationEstimate": {
                      "shape": "ELLIPSOID_POINT_ALTITUDE",
                      "point": { "lat": 37.7751, "lon": -122.4185, "altitude": 15.0 }
                    },
                    "fixSource": "RTK_GNSS"
                  }
                },
                {
                  "nodeId": "ru-donor-0",
                  "name": "Donor RU-0",
                  "nodeType": "RU",
                  "layer": "RU",
                  "state": "ONLINE",
                  "platformId": "plat-cmd",
                  "locationData": {
                    "nodeId": "ru-donor-0",
                    "nodeType": "RU",
                    "locationEstimate": {
                      "shape": "ELLIPSOID_POINT_ALTITUDE",
                      "point": { "lat": 37.7752, "lon": -122.4184, "altitude": 18.0 }
                    },
                    "fixSource": "RTK_GNSS"
                  }
                },
                {
                  "nodeId": "iab-du-1",
                  "name": "Ground Relay IAB-1",
                  "nodeType": "IAB_DU",
                  "layer": "DU",
                  "state": "ONLINE",
                  "platformId": "plat-iab1-veh",
                  "bapAddress": "0x002",
                  "locationData": {
                    "nodeId": "iab-du-1",
                    "nodeType": "IAB_DU",
                    "locationEstimate": {
                      "shape": "ELLIPSOID_POINT_ALTITUDE",
                      "point": { "lat": 37.7769, "lon": -122.4139, "altitude": 16.0 }
                    },
                    "velocityEstimate": { "hSpeed": 6.5, "bearing": 75.0 },
                    "fixSource": "RTK_GNSS"
                  }
                },
                {
                  "nodeId": "iab-du-2",
                  "name": "UAV Relay IAB-2",
                  "nodeType": "IAB_DU",
                  "layer": "DU",
                  "state": "ONLINE",
                  "platformId": "plat-iab2-uav",
                  "bapAddress": "0x003",
                  "locationData": {
                    "nodeId": "iab-du-2",
                    "nodeType": "IAB_DU",
                    "locationEstimate": {
                      "shape": "ELLIPSOID_POINT_ALTITUDE",
                      "point": { "lat": 37.7795, "lon": -122.4084, "altitude": 135.0 }
                    },
                    "velocityEstimate": { "hSpeed": 15.0, "bearing": 120.0 },
                    "fixSource": "INS"
                  }
                },
                {
                  "nodeId": "ue-field-01",
                  "name": "Field UE-01",
                  "nodeType": "UE",
                  "layer": "UE",
                  "state": "ONLINE",
                  "supi": "imsi-001010123456780",
                  "ipAddresses": ["10.45.0.2"],
                  "servingCellId": "00101-0x66c003",
                  "locationData": {
                    "nodeId": "ue-field-01",
                    "nodeType": "UE",
                    "locationEstimate": {
                      "shape": "ELLIPSOID_POINT_ALTITUDE",
                      "point": { "lat": 37.7801, "lon": -122.4062, "altitude": 13.5 },
                      "uncertainty": 4.0,
                      "uncertaintyAltitude": 6.0
                    },
                    "velocityEstimate": { "hSpeed": 5.5, "bearing": 210.0 },
                    "fixSource": "LMF_NRPPA"
                  }
                }
              ],
              "cells": [
                {
                  "cellId": "00101-0x66c000",
                  "nrCgi": "00101-0x00066c000",
                  "pci": 1,
                  "band": 78,
                  "duNodeId": "du-donor-0",
                  "ruNodeId": "ru-donor-0",
                  "iabSupport": true,
                  "state": "ACTIVE",
                  "sectorGeometry": {
                    "azimuthDeg": 65.0,
                    "beamwidthDeg": 120.0,
                    "rangeM": 950.0,
                    "omni": false
                  }
                },
                {
                  "cellId": "00101-0x66c003",
                  "nrCgi": "00101-0x00066c003",
                  "pci": 3,
                  "band": 78,
                  "duNodeId": "iab-du-2",
                  "iabSupport": false,
                  "mobileIabCell": true,
                  "state": "ACTIVE",
                  "sectorGeometry": {
                    "azimuthDeg": 0.0,
                    "beamwidthDeg": 360.0,
                    "rangeM": 700.0,
                    "omni": true
                  }
                }
              ],
              "links": [
                {
                  "linkId": "n3:cu-up-411->upf-0",
                  "sourceNodeId": "cu-up-411",
                  "targetNodeId": "upf-0",
                  "interfaceType": "N3",
                  "state": "UP",
                  "distanceM": 38.0,
                  "latencyMs": 0.4
                },
                {
                  "linkId": "f1u:cu-up-411->du-donor-0",
                  "sourceNodeId": "cu-up-411",
                  "targetNodeId": "du-donor-0",
                  "interfaceType": "F1_U",
                  "state": "UP",
                  "distanceM": 46.0,
                  "latencyMs": 0.5
                },
                {
                  "linkId": "ofh:du-donor-0->ru-donor-0",
                  "sourceNodeId": "du-donor-0",
                  "targetNodeId": "ru-donor-0",
                  "interfaceType": "O_FH",
                  "state": "UP",
                  "distanceM": 14.0,
                  "latencyMs": 0.1
                },
                {
                  "linkId": "bh-mcg:ru-donor-0->iab-du-1",
                  "sourceNodeId": "ru-donor-0",
                  "targetNodeId": "iab-du-1",
                  "interfaceType": "UU_BH_MCG",
                  "state": "UP",
                  "distanceM": 440.0,
                  "latencyMs": 2.4,
                  "rsrpDbm": -78.5
                },
                {
                  "linkId": "bh-scg:iab-du-1->iab-du-2",
                  "sourceNodeId": "iab-du-1",
                  "targetNodeId": "iab-du-2",
                  "interfaceType": "UU_BH_SCG",
                  "state": "DOWN",
                  "distanceM": 560.0,
                  "latencyMs": 3.1,
                  "rsrpDbm": -108.0
                },
                {
                  "linkId": "uu:iab-du-2->ue-field-01",
                  "sourceNodeId": "iab-du-2",
                  "targetNodeId": "ue-field-01",
                  "interfaceType": "UU_ACCESS",
                  "state": "UP",
                  "distanceM": 240.0,
                  "latencyMs": 1.8,
                  "rsrpDbm": -72.0
                }
              ],
              "iabRoutes": [
                {
                  "routeId": "bap:0x001->0x003:p0",
                  "bapRoutingId": "0x00c00",
                  "pathRole": "MCG_PRIMARY",
                  "state": "ACTIVE",
                  "hopNodeIds": ["du-donor-0", "ru-donor-0", "iab-du-1", "iab-du-2"],
                  "hopCount": 2
                }
              ],
              "geofences": [
                {
                  "zoneId": "gf-aoi-1",
                  "name": "Convoy Operations AOI",
                  "zoneType": "COVERAGE_AOI",
                  "center": { "lat": 37.7770, "lon": -122.4130 },
                  "radiusM": 1200.0
                }
              ]
            }
            """;

    private static final String SAMPLE_PATH_JSON = """
            {
              "afId": "takx-plugin",
              "startNodeId": "ue-field-01",
              "targetNodeId": "upf-0",
              "reachable": true,
              "hopCount": 4,
              "nodeIds": ["ue-field-01", "iab-du-2", "iab-du-1", "ru-donor-0", "du-donor-0", "cu-up-411", "upf-0"],
              "linkIds": ["uu:iab-du-2->ue-field-01", "bh-mcg:ru-donor-0->iab-du-1", "f1u:cu-up-411->du-donor-0", "n3:cu-up-411->upf-0"],
              "cellIds": ["00101-0x66c003", "00101-0x66c000"],
              "iabRouteIds": ["bap:0x001->0x003:p0"],
              "totalDistanceM": 764.0,
              "estimatedLatencyMs": 5.1,
              "hops": [
                {
                  "fromNodeId": "ue-field-01",
                  "toNodeId": "iab-du-2",
                  "linkId": "uu:iab-du-2->ue-field-01",
                  "interfaceType": "UU_ACCESS",
                  "distanceM": 240.0,
                  "latencyMs": 1.8
                },
                {
                  "fromNodeId": "cu-up-411",
                  "toNodeId": "upf-0",
                  "linkId": "n3:cu-up-411->upf-0",
                  "interfaceType": "N3",
                  "distanceM": 38.0,
                  "latencyMs": 0.4
                }
              ]
            }
            """;

    // ------------------------------------------------------------------
    // 1. CoT XML generation, XML escaping, and MIL-STD-2525 type mapping
    // ------------------------------------------------------------------
    @Test
    void testCotTypeSelectionAndXmlEscaping() {
        TopologySnapshotData snap = NtpfApiClient.parseTopologySnapshot(SAMPLE_TOPOLOGY_JSON);
        Map<String, PlatformData> platforms = snap.platformsById();
        Map<String, NodeData> nodes = snap.nodesById();

        assertEquals("a-f-G-I-U-C", NtpfCotMapper.resolveCotType(nodes.get("upf-0"), platforms));
        assertEquals("a-f-G-U-C-S", NtpfCotMapper.resolveCotType(nodes.get("cu-up-411"), platforms));
        assertEquals("a-f-G-E-S-R", NtpfCotMapper.resolveCotType(nodes.get("du-donor-0"), platforms));
        assertEquals("a-f-G-E-S-E", NtpfCotMapper.resolveCotType(nodes.get("ru-donor-0"), platforms));
        assertEquals("a-f-G-E-V", NtpfCotMapper.resolveCotType(nodes.get("iab-du-1"), platforms));
        assertEquals("a-f-A-M-F-Q", NtpfCotMapper.resolveCotType(nodes.get("iab-du-2"), platforms));
        assertEquals("a-f-G-U-U", NtpfCotMapper.resolveCotType(nodes.get("ue-field-01"), platforms));

        // Verify altitude >= 40m promotes IAB node to UAV even without platform lookup
        NodeData highAltRelay = buildNode("miab-air-1", "Relay <Alpha> & \"Bravo\" '1'", "MIAB_DU", "DU", 37.78, -122.41, 45.0);
        highAltRelay.bapAddress = "0x004";
        highAltRelay.servingCellId = "00101-0x66c000";
        assertEquals("a-f-A-M-F-Q", NtpfCotMapper.resolveCotType(highAltRelay));

        String xml = NtpfCotMapper.toCotXml(highAltRelay, Collections.emptyMap(), Instant.parse("2026-12-29T14:30:00Z"), 30);
        assertNotNull(xml);
        assertTrue(xml.contains("uid=\"ntpf-miab-air-1\""));
        assertTrue(xml.contains("type=\"a-f-A-M-F-Q\""));
        assertTrue(xml.contains("how=\"m-g\""));
        assertTrue(xml.contains("callsign=\"Relay &lt;Alpha&gt; &amp; &quot;Bravo&quot; &apos;1&apos;\""));
        assertTrue(xml.contains("<__ntpf "));
        assertTrue(xml.contains("nodeType=\"MIAB_DU\""));
        assertTrue(xml.contains("bap=\"0x004\""));
        assertTrue(xml.contains("fixSource=\"GNSS\""));

        // Must parse cleanly back into a CotEvent with strict XML parser
        CotEvent parsed = CotEvent.parse(xml);
        assertEquals("ntpf-miab-air-1", parsed.getUid());
        assertEquals("a-f-A-M-F-Q", parsed.getType());
        assertEquals(37.78, parsed.getLat(), 1e-6);
        assertEquals(-122.41, parsed.getLon(), 1e-6);
        assertEquals(45.0, parsed.getHae(), 1e-2);

        // Node without position produces null
        NodeData noPos = new NodeData();
        noPos.nodeId = "no-pos";
        noPos.nodeType = "UE";
        assertNull(NtpfCotMapper.toCotXml(noPos));
    }

    // ------------------------------------------------------------------
    // 2. JSON deserialization of NTPF external API, PathTrace, WS & ProblemDetails
    // ------------------------------------------------------------------
    @Test
    void testNtpfJsonDeserialization() {
        TopologySnapshotData snap = NtpfApiClient.parseTopologySnapshot(SAMPLE_TOPOLOGY_JSON);
        assertNotNull(snap);
        assertEquals("takx-plugin", snap.afId);
        assertEquals(42L, snap.revision);
        assertEquals("iab-2hop-convoy", snap.scenario);
        assertEquals("00101", snap.plmnId.asString());
        assertEquals(7, snap.safeNodes().size());
        assertEquals(2, snap.safeCells().size());
        assertEquals(6, snap.safeLinks().size());
        assertEquals(1, snap.safeIabRoutes().size());
        assertEquals(1, snap.safeGeofences().size());

        NodeData ue = snap.nodesById().get("ue-field-01");
        assertNotNull(ue);
        assertEquals("imsi-001010123456780", ue.supi);
        assertEquals("LMF_NRPPA", ue.getFixSource());
        assertEquals(5.5, ue.getSpeedMps(), 1e-6);
        assertEquals(210.0, ue.getBearingDeg(), 1e-6);

        PathTraceData trace = NtpfApiClient.parsePathTrace(SAMPLE_PATH_JSON);
        assertNotNull(trace);
        assertTrue(trace.reachable);
        assertEquals("ue-field-01", trace.startNodeId);
        assertEquals("upf-0", trace.targetNodeId);
        assertEquals(4, trace.hopCount);
        assertEquals(4, trace.safeLinkIds().size());
        assertEquals(764.0, trace.totalDistanceM, 1e-6);
        assertEquals(5.1, trace.estimatedLatencyMs, 1e-6);

        String wsFrame = """
                {
                  "event_id": "evt-99",
                  "revision": 43,
                  "timestamp": "2026-12-29T14:31:00Z",
                  "event_type": "HANDOVER_EVENT",
                  "entity_id": "iab-mt-2",
                  "summary": "UAV IAB-2 re-parented directly to Donor-DU"
                }
                """;
        TopologyEventData event = NtpfApiClient.parseEvent(wsFrame);
        assertEquals("evt-99", event.eventId);
        assertEquals(43L, event.revision);
        assertEquals("HANDOVER_EVENT", event.eventType);
        assertEquals("iab-mt-2", event.entityId);
        assertTrue(event.summary.contains("re-parented"));

        String problemJson = """
                {
                  "type": "urn:3gpp:ntpf:problem:context-not-found",
                  "title": "Resource Not Found",
                  "status": 404,
                  "detail": "Node 'ue-missing' not found",
                  "cause": "CONTEXT_NOT_FOUND"
                }
                """;
        ProblemDetailsData pd = NtpfApiClient.parseProblemDetails(problemJson);
        assertNotNull(pd);
        assertEquals(404, pd.status);
        assertEquals("CONTEXT_NOT_FOUND", pd.cause);
        assertEquals("Node 'ue-missing' not found", pd.detail);
    }

    // ------------------------------------------------------------------
    // 3. NtpfGlobeOverlayManager shapes, CoT broadcast, filtering, path highlight & fly-to
    // ------------------------------------------------------------------
    @Test
    void testOverlayManagerShapesFilteringHighlightingAndFlyTo() {
        InMemoryShapeService shapeService = new InMemoryShapeService();
        RecordingGlobeManager globeManager = new RecordingGlobeManager();
        RecordingCotSender cotSender = new RecordingCotSender();

        NtpfGlobeOverlayManager overlay = new NtpfGlobeOverlayManager(shapeService, globeManager, cotSender);
        TopologySnapshotData snap = NtpfApiClient.parseTopologySnapshot(SAMPLE_TOPOLOGY_JSON);
        overlay.applySnapshot(snap);

        // 6 link polylines + 2 cells (1 directional RangeFan + 1 omni Circle) + 1 geofence Circle = 9 shapes
        assertEquals(9, shapeService.getAllShapes().size());

        // Verify interface colors & DOWN link color
        IShapePathMapObject mcgLink = assertInstanceOf(
                IShapePathMapObject.class,
                shapeService.getShape("ntpf-link-bh-mcg:ru-donor-0->iab-du-1"));
        assertEquals(NtpfGlobeOverlayManager.COLOR_UU_BH_MCG, mcgLink.getPolyline().getStrokeColor());

        IShapePathMapObject downLink = assertInstanceOf(
                IShapePathMapObject.class,
                shapeService.getShape("ntpf-link-bh-scg:iab-du-1->iab-du-2"));
        assertEquals(NtpfGlobeOverlayManager.COLOR_DOWN, downLink.getPolyline().getStrokeColor());
        assertTrue(downLink.getPolyline().isDashed());

        IShapePathMapObject accessLink = assertInstanceOf(
                IShapePathMapObject.class,
                shapeService.getShape("ntpf-link-uu:iab-du-2->ue-field-01"));
        assertEquals(NtpfGlobeOverlayManager.COLOR_UU_ACCESS, accessLink.getPolyline().getStrokeColor());

        // Directional cell -> RangeFan; Omni cell -> Circle
        IShapeRangeFanMapObject donorCell = assertInstanceOf(
                IShapeRangeFanMapObject.class,
                shapeService.getShape("ntpf-cell-00101-0x66c000"));
        assertEquals(65.0, donorCell.getRangeFan().getAzimuthDegrees(), 1e-6);
        assertEquals(120.0, donorCell.getRangeFan().getBeamwidthDegrees(), 1e-6);
        assertEquals(950.0, donorCell.getRangeFan().getRangeMeters(), 1e-6);

        IShapeCircleMapObject uavOmniCell = assertInstanceOf(
                IShapeCircleMapObject.class,
                shapeService.getShape("ntpf-cell-00101-0x66c003"));
        assertEquals(700.0, uavOmniCell.getCircle().getRadiusMeters(), 1e-6);

        // Geofence -> Circle
        IShapeCircleMapObject geofence = assertInstanceOf(
                IShapeCircleMapObject.class,
                shapeService.getShape("ntpf-gf-gf-aoi-1"));
        assertEquals(1200.0, geofence.getCircle().getRadiusMeters(), 1e-6);

        // All 7 nodes broadcast as CoT markers
        assertEquals(7, cotSender.broadcasted.size());

        // Path highlighting emphasizes traced links
        PathTraceData trace = NtpfApiClient.parsePathTrace(SAMPLE_PATH_JSON);
        overlay.highlightPath(trace);
        IShapePathMapObject highlightedAccess = assertInstanceOf(
                IShapePathMapObject.class,
                shapeService.getShape("ntpf-link-uu:iab-du-2->ue-field-01"));
        assertEquals(NtpfGlobeOverlayManager.COLOR_PATH_HIGHLIGHT, highlightedAccess.getPolyline().getStrokeColor());
        assertEquals(5.0f, highlightedAccess.getPolyline().getStrokeWidth(), 1e-3f);

        // Fly-to moves primary globe delegate
        assertTrue(overlay.flyToNode("iab-du-2"));
        assertEquals(37.7795, globeManager.delegate.lastLat, 1e-6);
        assertEquals(-122.4084, globeManager.delegate.lastLon, 1e-6);
        assertTrue(globeManager.delegate.lastAnimate);
        assertFalse(overlay.flyToNode("non-existent-node"));

        // Layer filtering: hide UE layer -> access link removed and UE excluded from CoT broadcast
        cotSender.broadcasted.clear();
        overlay.setLayerEnabled("UE", false);
        assertNull(shapeService.getShape("ntpf-link-uu:iab-du-2->ue-field-01"));
        assertEquals(6, cotSender.broadcasted.size());
        assertTrue(cotSender.broadcasted.stream().noneMatch(e -> "ntpf-ue-field-01".equals(e.getUid())));

        // Clear all removes all managed shapes
        overlay.clearAll();
        assertTrue(shapeService.getAllShapes().isEmpty());
    }

    // ------------------------------------------------------------------
    // 4. NtpfTakxAppPlugin persistence (store/restore) and start/stop lifecycle
    // ------------------------------------------------------------------
    @Test
    void testPluginAnnotationsPersistenceAndLifecycle() {
        assertTrue(NtpfTakxAppPlugin.class.isAnnotationPresent(AppPlugin.class));
        PluginSpecification spec = NtpfTakxAppPlugin.class.getAnnotation(PluginSpecification.class);
        assertNotNull(spec);
        assertEquals("ntpf", spec.family());
        assertEquals("5g-topology", spec.type());
        assertEquals("1.0.0", spec.version());

        PluginDescriptor desc = NtpfTakxAppPlugin.class.getAnnotation(PluginDescriptor.class);
        assertNotNull(desc);
        assertEquals("5G NTPF Topology & Position", desc.name());
        assertEquals("OCUDU-Duranta-5G", desc.vendor());

        AppSwingUIProvider uiAnn = NtpfTakxSwingUiProvider.class.getAnnotation(AppSwingUIProvider.class);
        assertNotNull(uiAnn);
        assertEquals(NtpfTakxAppPlugin.class, uiAnn.forPlugin());

        // Lifecycle + store/restore persistence
        InMemoryUISpaceManager uiSpace = new InMemoryUISpaceManager();
        InMemoryShapeService shapeService = new InMemoryShapeService();
        RecordingGlobeManager globeManager = new RecordingGlobeManager();
        RecordingCotSender cotSender = new RecordingCotSender();
        TestPluginDelegate delegate = new TestPluginDelegate(uiSpace, globeManager, shapeService, cotSender);

        NtpfTakxAppPlugin plugin = new NtpfTakxAppPlugin(delegate);
        plugin.setAutoConnectOnStart(false);

        // Configure custom state and serialize via store()
        plugin.getConfig().ntpfUrl = "http://10.53.1.8:8085";
        plugin.getConfig().afId = "takx-ops-01";
        plugin.getConfig().showGeofences = false;
        plugin.getConfig().broadcastCot = false;
        plugin.getConfig().enabledLayers = Set.of("CORE", "DU", "UE");
        String savedJson = plugin.store();
        assertNotNull(savedJson);
        assertTrue(savedJson.contains("10.53.1.8:8085"));

        // Restore into a fresh plugin instance and start/stop it
        NtpfTakxAppPlugin restored = new NtpfTakxAppPlugin(delegate);
        restored.setAutoConnectOnStart(false);
        restored.restore(savedJson);

        assertEquals("http://10.53.1.8:8085", restored.getConfig().ntpfUrl);
        assertEquals("takx-ops-01", restored.getConfig().afId);
        assertFalse(restored.getConfig().showGeofences);
        assertFalse(restored.getConfig().broadcastCot);
        assertEquals(Set.of("CORE", "DU", "UE"), restored.getConfig().enabledLayers);

        restored.start();
        assertTrue(restored.isRunning());
        assertTrue(uiSpace.hasComponent(NtpfTakxAppPlugin.COMPONENT_ID));
        assertNotNull(restored.getOverlayManager());
        assertFalse(restored.getOverlayManager().isShowGeofences());
        assertFalse(restored.getOverlayManager().isBroadcastCot());

        // UI Provider exposes the docked panel cleanly
        NtpfTakxSwingUiProvider provider = new NtpfTakxSwingUiProvider(restored);
        assertNotNull(provider.getMainComponent());
        assertEquals(NtpfTakxAppPlugin.COMPONENT_ID, provider.getComponentDescriptor().getId());

        // Apply topology, then stop() and verify shapes & UI component are cleaned up
        restored.getOverlayManager().applySnapshot(NtpfApiClient.parseTopologySnapshot(SAMPLE_TOPOLOGY_JSON));
        assertFalse(shapeService.getAllShapes().isEmpty());

        restored.stop();
        assertFalse(restored.isRunning());
        assertFalse(uiSpace.hasComponent(NtpfTakxAppPlugin.COMPONENT_ID));
        assertTrue(shapeService.getAllShapes().isEmpty());
    }

    // ------------------------------------------------------------------
    // Test helpers & lightweight in-memory TAKX platform mocks
    // ------------------------------------------------------------------
    private static NodeData buildNode(
            String id, String name, String type, String layer, double lat, double lon, double alt) {
        NodeData n = new NodeData();
        n.nodeId = id;
        n.name = name;
        n.nodeType = type;
        n.layer = layer;
        n.state = "ONLINE";
        LocationData loc = new LocationData();
        loc.nodeId = id;
        loc.nodeType = type;
        loc.fixSource = "GNSS";
        GeographicAreaData area = new GeographicAreaData();
        area.point = new PointAltitude(lat, lon, alt);
        area.uncertainty = 3.0;
        area.uncertaintyAltitude = 5.0;
        loc.locationEstimate = area;
        VelocityEstimateData vel = new VelocityEstimateData();
        vel.hSpeed = 12.0;
        vel.bearing = 90.0;
        loc.velocityEstimate = vel;
        n.locationData = loc;
        return n;
    }

    private static final class RecordingCotSender implements ICotEventSender {
        final List<CotEvent> broadcasted = new ArrayList<>();

        @Override
        public void broadcastEvent(CotEvent event) {
            broadcasted.add(event);
        }

        @Override
        public void sendEvent(CotEvent event, Collection<String> contactUids) {
            broadcasted.add(event);
        }
    }

    private static final class RecordingGlobeDelegate implements IGlobeDelegate {
        double lastLat;
        double lastLon;
        boolean lastAnimate;

        @Override
        public void goTo(double lat, double lon, boolean animate) {
            this.lastLat = lat;
            this.lastLon = lon;
            this.lastAnimate = animate;
        }
    }

    private static final class RecordingGlobeManager implements IGlobeManager {
        final RecordingGlobeDelegate delegate = new RecordingGlobeDelegate();

        @Override
        public IGlobeDelegate getPrimaryGlobeDelegate() {
            return delegate;
        }
    }

    private static final class InMemoryUISpaceManager implements IUISpaceManager {
        private final Map<String, ComponentDescriptor> components = new LinkedHashMap<>();

        @Override
        public void addComponent(ComponentDescriptor descriptor) {
            components.put(descriptor.getId(), descriptor);
        }

        @Override
        public void removeComponent(String componentId) {
            components.remove(componentId);
        }

        @Override
        public boolean hasComponent(String componentId) {
            return components.containsKey(componentId);
        }
    }

    private static final class TestPluginDelegate implements IAppPluginDelegate {
        private final IUISpaceManager uiSpaceManager;
        private final IGlobeManager globeManager;
        private final IShapeService shapeService;
        private final ICotEventSender cotEventSender;

        TestPluginDelegate(
                IUISpaceManager uiSpaceManager,
                IGlobeManager globeManager,
                IShapeService shapeService,
                ICotEventSender cotEventSender) {
            this.uiSpaceManager = uiSpaceManager;
            this.globeManager = globeManager;
            this.shapeService = shapeService;
            this.cotEventSender = cotEventSender;
        }

        @Override
        public IUISpaceManager getUISpaceManager() {
            return uiSpaceManager;
        }

        @Override
        public IGlobeManager getGlobeManager() {
            return globeManager;
        }

        @Override
        public IShapeService getShapeService() {
            return shapeService;
        }

        @Override
        public ICotEventSender getCotEventSender() {
            return cotEventSender;
        }
    }

    private static final class InMemoryShapeService implements IShapeService {
        private final Map<String, IMapObject> shapes = new LinkedHashMap<>();

        @Override
        public IShapePathMapObject createPolyline(
                String id, String name, List<ILocation> points, ShapeOptions options) {
            Polyline p = new Polyline(id, name, points);
            applyOptions(p, options);
            IShapePathMapObject obj = new PathMapObj(p);
            shapes.put(id, obj);
            return obj;
        }

        @Override
        public IShapePathMapObject updatePolyline(String id, List<ILocation> points, ShapeOptions options) {
            IShapePathMapObject obj = (IShapePathMapObject) shapes.get(id);
            if (obj == null) {
                return createPolyline(id, options != null ? options.getLabel() : id, points, options);
            }
            obj.getPolyline().setPoints(points);
            applyOptions(obj.getPolyline(), options);
            return obj;
        }

        @Override
        public IShapeCircleMapObject createCircle(
                String id, String name, ILocation center, double radiusMeters, ShapeOptions options) {
            Circle c = new Circle(id, name, center, radiusMeters);
            applyOptions(c, options);
            IShapeCircleMapObject obj = new CircleMapObj(c);
            shapes.put(id, obj);
            return obj;
        }

        @Override
        public IShapeCircleMapObject updateCircle(
                String id, ILocation center, double radiusMeters, ShapeOptions options) {
            IShapeCircleMapObject obj = (IShapeCircleMapObject) shapes.get(id);
            if (obj == null) {
                return createCircle(id, options != null ? options.getLabel() : id, center, radiusMeters, options);
            }
            obj.getCircle().setCenter(center);
            obj.getCircle().setRadiusMeters(radiusMeters);
            applyOptions(obj.getCircle(), options);
            return obj;
        }

        @Override
        public IShapeRangeFanMapObject createRangeFan(
                String id,
                String name,
                ILocation origin,
                double azimuthDegrees,
                double beamwidthDegrees,
                double rangeMeters,
                ShapeOptions options) {
            RangeFan rf = new RangeFan(id, name, origin, azimuthDegrees, beamwidthDegrees, rangeMeters);
            applyOptions(rf, options);
            IShapeRangeFanMapObject obj = new RangeFanMapObj(rf);
            shapes.put(id, obj);
            return obj;
        }

        @Override
        public IShapeRangeFanMapObject updateRangeFan(
                String id,
                ILocation origin,
                double azimuthDegrees,
                double beamwidthDegrees,
                double rangeMeters,
                ShapeOptions options) {
            IShapeRangeFanMapObject obj = (IShapeRangeFanMapObject) shapes.get(id);
            if (obj == null) {
                return createRangeFan(
                        id,
                        options != null ? options.getLabel() : id,
                        origin,
                        azimuthDegrees,
                        beamwidthDegrees,
                        rangeMeters,
                        options);
            }
            obj.getRangeFan().setOrigin(origin);
            obj.getRangeFan().setAzimuthDegrees(azimuthDegrees);
            obj.getRangeFan().setBeamwidthDegrees(beamwidthDegrees);
            obj.getRangeFan().setRangeMeters(rangeMeters);
            applyOptions(obj.getRangeFan(), options);
            return obj;
        }

        @Override
        public boolean removeShape(String id) {
            return shapes.remove(id) != null;
        }

        @Override
        public IMapObject getShape(String id) {
            return shapes.get(id);
        }

        @Override
        public Collection<IMapObject> getAllShapes() {
            return Collections.unmodifiableCollection(shapes.values());
        }

        @Override
        public void clear() {
            shapes.clear();
        }

        private static void applyOptions(gov.takx.api.shapes.IMutableShape shape, ShapeOptions opts) {
            if (opts == null) {
                return;
            }
            shape.setStrokeColor(opts.getStrokeColor());
            shape.setFillColor(opts.getFillColor());
            shape.setStrokeWidth(opts.getStrokeWidth());
            shape.setVisible(opts.isVisible());
            if (opts.getLabel() != null && !opts.getLabel().isBlank()) {
                shape.setName(opts.getLabel());
            }
            if (shape instanceof IMutablePolyline p) {
                p.setDashed(opts.isDashed());
            }
        }

        private record PathMapObj(IMutablePolyline polyline) implements IShapePathMapObject {
            @Override
            public IMutablePolyline getPolyline() {
                return polyline;
            }

            @Override
            public String getId() {
                return polyline.getId();
            }

            @Override
            public String getTitle() {
                return polyline.getName();
            }

            @Override
            public boolean isVisible() {
                return polyline.isVisible();
            }

            @Override
            public void setVisible(boolean visible) {
                polyline.setVisible(visible);
            }
        }

        private record CircleMapObj(IMutableCircle circle) implements IShapeCircleMapObject {
            @Override
            public IMutableCircle getCircle() {
                return circle;
            }

            @Override
            public String getId() {
                return circle.getId();
            }

            @Override
            public String getTitle() {
                return circle.getName();
            }

            @Override
            public boolean isVisible() {
                return circle.isVisible();
            }

            @Override
            public void setVisible(boolean visible) {
                circle.setVisible(visible);
            }
        }

        private record RangeFanMapObj(IMutableRangeFan rangeFan) implements IShapeRangeFanMapObject {
            @Override
            public IMutableRangeFan getRangeFan() {
                return rangeFan;
            }

            @Override
            public String getId() {
                return rangeFan.getId();
            }

            @Override
            public String getTitle() {
                return rangeFan.getName();
            }

            @Override
            public boolean isVisible() {
                return rangeFan.isVisible();
            }

            @Override
            public void setVisible(boolean visible) {
                rangeFan.setVisible(visible);
            }
        }
    }
}

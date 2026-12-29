package org.ocudu.takx.ntpf.overlay;

import gov.tak.api.comms.commo.ICotEventSender;
import gov.tak.api.cot.event.CotEvent;
import gov.takx.api.coordinatesystem.ILocation;
import gov.takx.api.globe.IGlobeDelegate;
import gov.takx.api.globe.IGlobeManager;
import gov.takx.api.shapes.IShapeService;
import gov.takx.api.shapes.ShapeOptions;
import gov.takx.dataservices.coordinatesystem.Location;
import java.awt.Color;
import java.util.Arrays;
import java.util.Collection;
import java.util.Collections;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import org.ocudu.takx.ntpf.cot.NtpfCotMapper;
import org.ocudu.takx.ntpf.model.NtpfModels.CellData;
import org.ocudu.takx.ntpf.model.NtpfModels.GeofenceData;
import org.ocudu.takx.ntpf.model.NtpfModels.LinkData;
import org.ocudu.takx.ntpf.model.NtpfModels.NodeData;
import org.ocudu.takx.ntpf.model.NtpfModels.PathTraceData;
import org.ocudu.takx.ntpf.model.NtpfModels.PlatformData;
import org.ocudu.takx.ntpf.model.NtpfModels.SectorGeometryData;
import org.ocudu.takx.ntpf.model.NtpfModels.TopologySnapshotData;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * Manages live TAKX 3D globe overlays (protocol link polylines, NR cell RF footprints, geofence
 * circles, path-trace highlighting, camera fly-to, and optional CoT 2.0 marker broadcasts).
 */
public class NtpfGlobeOverlayManager {

    private static final Logger LOG = LoggerFactory.getLogger(NtpfGlobeOverlayManager.class);

    public static final String LINK_PREFIX = "ntpf-link-";
    public static final String CELL_PREFIX = "ntpf-cell-";
    public static final String GEOFENCE_PREFIX = "ntpf-gf-";

    // Interface palette matching 3GPP planes & NTPF TAK bridge
    public static final Color COLOR_UU_BH_MCG = new Color(0x22, 0xD3, 0xEE);     // Cyan
    public static final Color COLOR_UU_BH_SCG = new Color(0xE8, 0x79, 0xF9);     // Magenta
    public static final Color COLOR_UU_ACCESS = new Color(0x10, 0xB9, 0x81);     // Emerald
    public static final Color COLOR_F1 = new Color(0x3B, 0x82, 0xF6);            // Blue
    public static final Color COLOR_N2_N3 = new Color(0xF5, 0x9E, 0x0B);         // Amber
    public static final Color COLOR_XN_C = new Color(0xA7, 0x8B, 0xFA);          // Violet
    public static final Color COLOR_O_FH = new Color(0x2D, 0xD4, 0xBF);          // Teal
    public static final Color COLOR_DOWN = new Color(0xF4, 0x3F, 0x5E);          // Red
    public static final Color COLOR_DEFAULT_LINK = new Color(0x94, 0xA3, 0xB8);  // Slate
    public static final Color COLOR_PATH_HIGHLIGHT = new Color(0xFF, 0xEA, 0x00);// Bright Gold

    private final IShapeService shapeService;
    private final IGlobeManager globeManager;
    private final ICotEventSender cotEventSender;

    private final Set<String> enabledLayers = new LinkedHashSet<>(
            Arrays.asList("CORE", "CU", "DU", "RU", "UE"));
    private boolean showLinks = true;
    private boolean showCells = true;
    private boolean showGeofences = true;
    private boolean broadcastCot = true;

    private TopologySnapshotData lastSnapshot;
    private final Map<String, NodeData> nodesById = new LinkedHashMap<>();
    private final Map<String, PlatformData> platformsById = new LinkedHashMap<>();
    private final Set<String> activeLinkShapeIds = new HashSet<>();
    private final Set<String> activeCellShapeIds = new HashSet<>();
    private final Set<String> activeGeofenceShapeIds = new HashSet<>();
    private final Set<String> highlightedLinkIds = new HashSet<>();

    public NtpfGlobeOverlayManager(
            IShapeService shapeService,
            IGlobeManager globeManager,
            ICotEventSender cotEventSender) {
        this.shapeService = shapeService;
        this.globeManager = globeManager;
        this.cotEventSender = cotEventSender;
    }

    public synchronized void setEnabledLayers(Collection<String> layers) {
        enabledLayers.clear();
        if (layers != null) {
            for (String l : layers) {
                if (l != null && !l.isBlank()) {
                    enabledLayers.add(l.trim().toUpperCase(Locale.ROOT));
                }
            }
        }
        reapplyLastSnapshot();
    }

    public synchronized void setLayerEnabled(String layer, boolean enabled) {
        if (layer == null || layer.isBlank()) {
            return;
        }
        String key = layer.trim().toUpperCase(Locale.ROOT);
        if (enabled) {
            enabledLayers.add(key);
        } else {
            enabledLayers.remove(key);
        }
        reapplyLastSnapshot();
    }

    public synchronized Set<String> getEnabledLayers() {
        return Collections.unmodifiableSet(new LinkedHashSet<>(enabledLayers));
    }

    public synchronized void setShowLinks(boolean showLinks) {
        this.showLinks = showLinks;
        reapplyLastSnapshot();
    }

    public synchronized boolean isShowLinks() {
        return showLinks;
    }

    public synchronized void setShowCells(boolean showCells) {
        this.showCells = showCells;
        reapplyLastSnapshot();
    }

    public synchronized boolean isShowCells() {
        return showCells;
    }

    public synchronized void setShowGeofences(boolean showGeofences) {
        this.showGeofences = showGeofences;
        reapplyLastSnapshot();
    }

    public synchronized boolean isShowGeofences() {
        return showGeofences;
    }

    public synchronized void setBroadcastCot(boolean broadcastCot) {
        this.broadcastCot = broadcastCot;
    }

    public synchronized boolean isBroadcastCot() {
        return broadcastCot;
    }

    public synchronized TopologySnapshotData getLastSnapshot() {
        return lastSnapshot;
    }

    public synchronized Set<String> getHighlightedLinkIds() {
        return Collections.unmodifiableSet(new HashSet<>(highlightedLinkIds));
    }

    /**
     * Applies a full NTPF topology snapshot to the TAKX 3D globe and optionally broadcasts CoT
     * markers for all visible nodes.
     */
    public synchronized void applySnapshot(TopologySnapshotData snapshot) {
        if (snapshot == null) {
            return;
        }
        this.lastSnapshot = snapshot;
        this.nodesById.clear();
        this.nodesById.putAll(snapshot.nodesById());
        this.platformsById.clear();
        this.platformsById.putAll(snapshot.platformsById());

        renderLinks(snapshot);
        renderCells(snapshot);
        renderGeofences(snapshot);
        if (broadcastCot) {
            broadcastVisibleNodes(snapshot);
        }
    }

    /**
     * Emphasizes the links belonging to a traced UE-to-UPF path on the globe.
     */
    public synchronized void highlightPath(PathTraceData pathTrace) {
        highlightedLinkIds.clear();
        if (pathTrace != null && pathTrace.linkIds != null) {
            highlightedLinkIds.addAll(pathTrace.linkIds);
        }
        if (lastSnapshot != null) {
            renderLinks(lastSnapshot);
        }
    }

    public synchronized void clearPathHighlight() {
        if (!highlightedLinkIds.isEmpty()) {
            highlightedLinkIds.clear();
            if (lastSnapshot != null) {
                renderLinks(lastSnapshot);
            }
        }
    }

    /**
     * Pans and zooms the primary TAKX 3D globe camera to the specified 5G node.
     */
    public synchronized boolean flyToNode(String nodeId) {
        if (nodeId == null || globeManager == null) {
            return false;
        }
        NodeData node = nodesById.get(nodeId);
        if (node == null || !node.hasPosition()) {
            return false;
        }
        IGlobeDelegate globe = globeManager.getPrimaryGlobeDelegate();
        if (globe == null) {
            return false;
        }
        globe.goTo(node.getLatitude(), node.getLongitude(), true);
        return true;
    }

    /**
     * Removes all NTPF shapes from the TAKX globe and clears cached topology state.
     */
    public synchronized void clearAll() {
        if (shapeService != null) {
            for (String id : activeLinkShapeIds) {
                shapeService.removeShape(id);
            }
            for (String id : activeCellShapeIds) {
                shapeService.removeShape(id);
            }
            for (String id : activeGeofenceShapeIds) {
                shapeService.removeShape(id);
            }
        }
        activeLinkShapeIds.clear();
        activeCellShapeIds.clear();
        activeGeofenceShapeIds.clear();
        highlightedLinkIds.clear();
        nodesById.clear();
        platformsById.clear();
        lastSnapshot = null;
    }

    private void reapplyLastSnapshot() {
        if (lastSnapshot != null) {
            applySnapshot(lastSnapshot);
        }
    }

    private void renderLinks(TopologySnapshotData snapshot) {
        if (shapeService == null) {
            return;
        }
        Set<String> nextIds = new HashSet<>();
        if (showLinks) {
            for (LinkData link : snapshot.safeLinks()) {
                if (link == null || link.linkId == null) {
                    continue;
                }
                NodeData src = nodesById.get(link.sourceNodeId);
                NodeData dst = nodesById.get(link.targetNodeId);
                if (src == null || dst == null || !src.hasPosition() || !dst.hasPosition()) {
                    continue;
                }
                if (!isNodeLayerVisible(src) || !isNodeLayerVisible(dst)) {
                    continue;
                }

                String shapeId = LINK_PREFIX + link.linkId;
                boolean highlighted = highlightedLinkIds.contains(link.linkId);
                Color stroke = highlighted ? COLOR_PATH_HIGHLIGHT : resolveLinkColor(link);
                boolean isDown = "DOWN".equalsIgnoreCase(link.state);
                float width = highlighted ? 5.0f : (isRfLink(link.interfaceType) ? 3.0f : 2.0f);

                String label = buildLinkLabel(link);
                ShapeOptions opts = ShapeOptions.defaults()
                        .setStrokeColor(stroke)
                        .setStrokeWidth(width)
                        .setDashed(isDown || "UU_BH_SCG".equalsIgnoreCase(link.interfaceType))
                        .setLabel(label)
                        .setVisible(true);

                List<ILocation> pts = List.of(
                        new Location(src.getLatitude(), src.getLongitude(), src.getAltitude()),
                        new Location(dst.getLatitude(), dst.getLongitude(), dst.getAltitude()));

                if (activeLinkShapeIds.contains(shapeId) && shapeService.getShape(shapeId) != null) {
                    shapeService.updatePolyline(shapeId, pts, opts);
                } else {
                    shapeService.createPolyline(shapeId, label, pts, opts);
                }
                nextIds.add(shapeId);
            }
        }
        pruneStaleShapes(activeLinkShapeIds, nextIds);
    }

    private void renderCells(TopologySnapshotData snapshot) {
        if (shapeService == null) {
            return;
        }
        Set<String> nextIds = new HashSet<>();
        if (showCells) {
            for (CellData cell : snapshot.safeCells()) {
                if (cell == null || cell.cellId == null) {
                    continue;
                }
                NodeData anchor = resolveCellAnchor(cell);
                if (anchor == null || !anchor.hasPosition() || !isNodeLayerVisible(anchor)) {
                    continue;
                }
                SectorGeometryData sector = cell.sectorGeometry != null
                        ? cell.sectorGeometry
                        : new SectorGeometryData();

                double rangeM = sector.rangeM > 0 ? sector.rangeM : 800.0;
                boolean isOmni = sector.omni || sector.beamwidthDeg >= 360.0;
                ILocation origin = new Location(anchor.getLatitude(), anchor.getLongitude(), anchor.getAltitude());

                Color baseColor = cell.iabSupport || cell.mobileIabCell
                        ? COLOR_UU_BH_MCG
                        : COLOR_UU_ACCESS;
                Color fillColor = withAlpha(baseColor, 44);

                String label = String.format(
                        Locale.US, "NR Cell PCI %d (n%d)", cell.pci, cell.band > 0 ? cell.band : 78);
                ShapeOptions opts = ShapeOptions.defaults()
                        .setStrokeColor(baseColor)
                        .setFillColor(fillColor)
                        .setStrokeWidth(1.5f)
                        .setLabel(label)
                        .setVisible(true);

                String shapeId = CELL_PREFIX + cell.cellId;
                boolean exists = activeCellShapeIds.contains(shapeId) && shapeService.getShape(shapeId) != null;

                if (isOmni) {
                    if (exists && shapeService.getShape(shapeId) instanceof gov.takx.api.mapobject.IShapeCircleMapObject) {
                        shapeService.updateCircle(shapeId, origin, rangeM, opts);
                    } else {
                        if (exists) {
                            shapeService.removeShape(shapeId);
                        }
                        shapeService.createCircle(shapeId, label, origin, rangeM, opts);
                    }
                } else {
                    if (exists && shapeService.getShape(shapeId) instanceof gov.takx.api.mapobject.IShapeRangeFanMapObject) {
                        shapeService.updateRangeFan(
                                shapeId, origin, sector.azimuthDeg, sector.beamwidthDeg, rangeM, opts);
                    } else {
                        if (exists) {
                            shapeService.removeShape(shapeId);
                        }
                        shapeService.createRangeFan(
                                shapeId, label, origin, sector.azimuthDeg, sector.beamwidthDeg, rangeM, opts);
                    }
                }
                nextIds.add(shapeId);
            }
        }
        pruneStaleShapes(activeCellShapeIds, nextIds);
    }

    private void renderGeofences(TopologySnapshotData snapshot) {
        if (shapeService == null) {
            return;
        }
        Set<String> nextIds = new HashSet<>();
        if (showGeofences) {
            for (GeofenceData gf : snapshot.safeGeofences()) {
                if (gf == null || gf.zoneId == null || gf.center == null || !gf.center.isValid()) {
                    continue;
                }
                String shapeId = GEOFENCE_PREFIX + gf.zoneId;
                Color stroke = resolveGeofenceColor(gf.zoneType);
                ShapeOptions opts = ShapeOptions.defaults()
                        .setStrokeColor(stroke)
                        .setFillColor(withAlpha(stroke, 36))
                        .setStrokeWidth(2.0f)
                        .setDashed(true)
                        .setLabel(gf.name != null ? gf.name : gf.zoneId)
                        .setVisible(true);

                ILocation center = new Location(gf.center.lat, gf.center.lon, 0.0);
                double radius = gf.radiusM > 0 ? gf.radiusM : 250.0;
                if (activeGeofenceShapeIds.contains(shapeId) && shapeService.getShape(shapeId) != null) {
                    shapeService.updateCircle(shapeId, center, radius, opts);
                } else {
                    shapeService.createCircle(shapeId, opts.getLabel(), center, radius, opts);
                }
                nextIds.add(shapeId);
            }
        }
        pruneStaleShapes(activeGeofenceShapeIds, nextIds);
    }

    private void broadcastVisibleNodes(TopologySnapshotData snapshot) {
        if (cotEventSender == null) {
            return;
        }
        for (NodeData node : snapshot.safeNodes()) {
            if (node == null || !node.hasPosition() || !isNodeLayerVisible(node)) {
                continue;
            }
            try {
                CotEvent event = NtpfCotMapper.toCotEvent(node, platformsById);
                if (event != null) {
                    cotEventSender.broadcastEvent(event);
                }
            } catch (Exception ex) {
                LOG.warn("Failed to broadcast CoT event for node {}: {}", node.nodeId, ex.getMessage());
            }
        }
    }

    private void pruneStaleShapes(Set<String> activeIds, Set<String> nextIds) {
        for (String oldId : activeIds) {
            if (!nextIds.contains(oldId)) {
                shapeService.removeShape(oldId);
            }
        }
        activeIds.clear();
        activeIds.addAll(nextIds);
    }

    private NodeData resolveCellAnchor(CellData cell) {
        if (cell.ruNodeId != null) {
            NodeData ru = nodesById.get(cell.ruNodeId);
            if (ru != null && ru.hasPosition()) {
                return ru;
            }
        }
        if (cell.duNodeId != null) {
            NodeData du = nodesById.get(cell.duNodeId);
            if (du != null && du.hasPosition()) {
                return du;
            }
        }
        return null;
    }

    public boolean isNodeLayerVisible(NodeData node) {
        if (node == null) {
            return false;
        }
        String layer = node.layer;
        if (layer == null || layer.isBlank()) {
            layer = inferLayer(node.nodeType);
        }
        return enabledLayers.contains(layer.toUpperCase(Locale.ROOT));
    }

    public static Color resolveLinkColor(LinkData link) {
        if (link == null) {
            return COLOR_DEFAULT_LINK;
        }
        if ("DOWN".equalsIgnoreCase(link.state)) {
            return COLOR_DOWN;
        }
        if (link.interfaceType == null) {
            return COLOR_DEFAULT_LINK;
        }
        return switch (link.interfaceType.toUpperCase(Locale.ROOT)) {
            case "UU_BH_MCG" -> COLOR_UU_BH_MCG;
            case "UU_BH_SCG" -> COLOR_UU_BH_SCG;
            case "UU_ACCESS" -> COLOR_UU_ACCESS;
            case "F1_C", "F1_U" -> COLOR_F1;
            case "N2", "N3", "N4" -> COLOR_N2_N3;
            case "XN_C", "XN_U", "E1" -> COLOR_XN_C;
            case "O_FH" -> COLOR_O_FH;
            default -> COLOR_DEFAULT_LINK;
        };
    }

    private static Color resolveGeofenceColor(String zoneType) {
        if (zoneType == null) {
            return COLOR_UU_BH_MCG;
        }
        return switch (zoneType.toUpperCase(Locale.ROOT)) {
            case "RESTRICTED" -> COLOR_DOWN;
            case "HANDOVER_TRIGGER" -> COLOR_N2_N3;
            case "MISSION_BOX" -> COLOR_UU_ACCESS;
            case "COVERAGE_AOI" -> COLOR_UU_BH_MCG;
            default -> COLOR_XN_C;
        };
    }

    private static boolean isRfLink(String interfaceType) {
        if (interfaceType == null) {
            return false;
        }
        String upper = interfaceType.toUpperCase(Locale.ROOT);
        return upper.startsWith("UU_");
    }

    private static String buildLinkLabel(LinkData link) {
        StringBuilder sb = new StringBuilder();
        sb.append(link.interfaceType != null ? link.interfaceType : "LINK");
        if (link.state != null && !"UP".equalsIgnoreCase(link.state)) {
            sb.append(" [").append(link.state).append("]");
        }
        if (link.rsrpDbm != null) {
            sb.append(String.format(Locale.US, " %.0fdBm", link.rsrpDbm));
        } else if (link.distanceM != null) {
            sb.append(String.format(Locale.US, " %.0fm", link.distanceM));
        }
        return sb.toString();
    }

    private static String inferLayer(String nodeType) {
        if (nodeType == null) {
            return "UE";
        }
        String t = nodeType.toUpperCase(Locale.ROOT);
        if (t.startsWith("CORE_")) {
            return "CORE";
        }
        if (t.startsWith("CU_")) {
            return "CU";
        }
        if (t.endsWith("_DU") || "DU".equals(t)) {
            return "DU";
        }
        if ("RU".equals(t)) {
            return "RU";
        }
        return "UE";
    }

    private static Color withAlpha(Color color, int alpha) {
        return new Color(color.getRed(), color.getGreen(), color.getBlue(), Math.max(0, Math.min(255, alpha)));
    }
}

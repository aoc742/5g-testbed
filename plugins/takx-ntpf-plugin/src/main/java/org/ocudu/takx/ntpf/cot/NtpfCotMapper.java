package org.ocudu.takx.ntpf.cot;

import gov.tak.api.cot.event.CotEvent;
import java.time.Instant;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import org.ocudu.takx.ntpf.model.NtpfModels.NodeData;
import org.ocudu.takx.ntpf.model.NtpfModels.PlatformData;
import org.ocudu.takx.ntpf.model.NtpfModels.PointAltitude;

/**
 * Converts NTPF 5G Core/RAN/IAB/UE {@link NodeData} records into Cursor-on-Target (CoT 2.0) XML
 * and {@link CotEvent} instances using MIL-STD-2525 type codes.
 */
public final class NtpfCotMapper {

    public static final int DEFAULT_STALE_SECONDS = 30;
    public static final double UAV_ALTITUDE_THRESHOLD_M = 40.0;

    public static final String COT_CORE = "a-f-G-I-U-C";
    public static final String COT_CU = "a-f-G-U-C-S";
    public static final String COT_UAV = "a-f-A-M-F-Q";
    public static final String COT_GROUND_IAB = "a-f-G-E-V";
    public static final String COT_DU = "a-f-G-E-S-R";
    public static final String COT_RU = "a-f-G-E-S-E";
    public static final String COT_UE = "a-f-G-U-U";

    private NtpfCotMapper() {
    }

    /**
     * Resolves the MIL-STD-2525 CoT type string for an NTPF node.
     */
    public static String resolveCotType(NodeData node) {
        return resolveCotType(node, Collections.emptyMap());
    }

    /**
     * Resolves the MIL-STD-2525 CoT type string for an NTPF node, incorporating platform type and
     * altitude heuristics to promote airborne IAB relays to UAV symbols ({@code a-f-A-M-F-Q}).
     */
    public static String resolveCotType(NodeData node, Map<String, PlatformData> platformsById) {
        if (node == null || node.nodeType == null) {
            return COT_UE;
        }
        String type = node.nodeType.trim().toUpperCase(Locale.ROOT);
        if (type.startsWith("CORE_")) {
            return COT_CORE;
        }
        switch (type) {
            case "CU_CP":
            case "CU_UP":
                return COT_CU;
            case "IAB_DU":
            case "MIAB_DU":
            case "IAB_MT":
            case "MIAB_MT":
                return isAirborneUav(node, platformsById) ? COT_UAV : COT_GROUND_IAB;
            case "DONOR_DU":
            case "DU":
                return COT_DU;
            case "RU":
                return COT_RU;
            case "UE":
            default:
                return COT_UE;
        }
    }

    private static boolean isAirborneUav(NodeData node, Map<String, PlatformData> platformsById) {
        if (node.hasPosition() && node.getAltitude() >= UAV_ALTITUDE_THRESHOLD_M) {
            return true;
        }
        if (node.platformId != null && platformsById != null) {
            PlatformData platform = platformsById.get(node.platformId);
            if (platform != null && platform.platformType != null
                    && "AIRBORNE_UAV".equalsIgnoreCase(platform.platformType.trim())) {
                return true;
            }
        }
        if (node.platformId != null && node.platformId.toLowerCase(Locale.ROOT).contains("uav")) {
            return true;
        }
        return false;
    }

    /**
     * Generates a valid TAK CoT 2.0 XML event string for the given node, or {@code null} if the
     * node has no valid WGS-84 position.
     */
    public static String toCotXml(NodeData node) {
        return toCotXml(node, Collections.emptyMap(), Instant.now(), DEFAULT_STALE_SECONDS);
    }

    public static String toCotXml(NodeData node, Map<String, PlatformData> platformsById) {
        return toCotXml(node, platformsById, Instant.now(), DEFAULT_STALE_SECONDS);
    }

    public static String toCotXml(
            NodeData node,
            Map<String, PlatformData> platformsById,
            Instant timestamp,
            int staleSeconds) {
        if (node == null || node.nodeId == null || !node.hasPosition()) {
            return null;
        }

        PointAltitude pt = node.getPoint();
        Instant ts = timestamp != null ? timestamp : Instant.now();
        Instant stale = ts.plusSeconds(Math.max(5, staleSeconds));
        String tsStr = DateTimeFormatter.ISO_INSTANT.format(ts);
        String staleStr = DateTimeFormatter.ISO_INSTANT.format(stale);

        String uid = "ntpf-" + node.nodeId;
        String cotType = resolveCotType(node, platformsById);
        String callsign = node.getDisplayName();
        double speed = node.getSpeedMps();
        double course = node.getBearingDeg();
        double ce = node.getUncertaintyM();
        double le = node.getUncertaintyAltitudeM();

        String remarks = buildRemarks(node);

        StringBuilder sb = new StringBuilder(512);
        sb.append("<event version=\"2.0\"")
                .append(" uid=\"").append(escapeXml(uid)).append("\"")
                .append(" type=\"").append(escapeXml(cotType)).append("\"")
                .append(" how=\"m-g\"")
                .append(" time=\"").append(tsStr).append("\"")
                .append(" start=\"").append(tsStr).append("\"")
                .append(" stale=\"").append(staleStr).append("\">");

        sb.append(String.format(
                Locale.US,
                "<point lat=\"%.7f\" lon=\"%.7f\" hae=\"%.2f\" ce=\"%.1f\" le=\"%.1f\"/>",
                pt.lat, pt.lon, pt.altitude, ce, le));

        sb.append("<detail>");
        sb.append("<contact callsign=\"").append(escapeXml(callsign)).append("\"/>");
        sb.append(String.format(Locale.US, "<track speed=\"%.2f\" course=\"%.1f\"/>", speed, course));
        sb.append("<remarks>").append(escapeXml(remarks)).append("</remarks>");
        sb.append("<__ntpf")
                .append(" nodeType=\"").append(escapeXml(nullToEmpty(node.nodeType))).append("\"")
                .append(" layer=\"").append(escapeXml(nullToEmpty(node.layer))).append("\"")
                .append(" bap=\"").append(escapeXml(nullToEmpty(node.bapAddress))).append("\"")
                .append(" cell=\"").append(escapeXml(nullToEmpty(node.servingCellId))).append("\"")
                .append(" fixSource=\"").append(escapeXml(nullToEmpty(node.getFixSource()))).append("\"")
                .append("/>");
        sb.append("</detail>");
        sb.append("</event>");
        return sb.toString();
    }

    /**
     * Converts an NTPF node directly into a parsed {@link CotEvent}, or {@code null} if the node
     * lacks a valid geographic position.
     */
    public static CotEvent toCotEvent(NodeData node, Map<String, PlatformData> platformsById) {
        String xml = toCotXml(node, platformsById);
        return xml != null ? CotEvent.parse(xml) : null;
    }

    public static String escapeXml(String input) {
        if (input == null || input.isEmpty()) {
            return "";
        }
        StringBuilder out = new StringBuilder(input.length() + 16);
        for (int i = 0; i < input.length(); i++) {
            char c = input.charAt(i);
            switch (c) {
                case '&' -> out.append("&amp;");
                case '<' -> out.append("&lt;");
                case '>' -> out.append("&gt;");
                case '"' -> out.append("&quot;");
                case '\'' -> out.append("&apos;");
                default -> out.append(c);
            }
        }
        return out.toString();
    }

    private static String buildRemarks(NodeData node) {
        List<String> parts = new ArrayList<>();
        parts.add("5G " + nullToEmpty(node.nodeType) + " (" + nullToEmpty(node.layer) + ")");
        if (node.state != null && !node.state.isBlank()) {
            parts.add("State=" + node.state);
        }
        parts.add("Fix=" + node.getFixSource());
        if (node.bapAddress != null && !node.bapAddress.isBlank()) {
            parts.add("BAP=" + node.bapAddress);
        }
        if (node.servingCellId != null && !node.servingCellId.isBlank()) {
            parts.add("Cell=" + node.servingCellId);
        }
        if (node.supi != null && !node.supi.isBlank()) {
            parts.add("SUPI=" + node.supi);
        }
        if (node.ipAddresses != null && !node.ipAddresses.isEmpty()) {
            parts.add("IP=" + String.join(",", node.ipAddresses));
        }
        return String.join(" | ", parts);
    }

    private static String nullToEmpty(String s) {
        return s != null ? s : "";
    }
}

package org.ocudu.takx.ntpf.model;

import com.google.gson.JsonElement;
import com.google.gson.annotations.SerializedName;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Data models matching NTPF 3GPP TS 29.522 / TS 29.571 / TS 29.572 External AF API
 * ({@code /3gpp-topology-position/v1/{afId}/...}) and {@code Nntpf_EventExposure} WebSocket stream
 * ({@code /nntpf-events/v1/stream}).
 */
public final class NtpfModels {

    private NtpfModels() {
    }

    public static class PlmnId {
        public String mcc;
        public String mnc;

        public String asString() {
            return (mcc != null ? mcc : "") + (mnc != null ? mnc : "");
        }
    }

    public static class GlobalRanNodeId {
        public Integer gNbId;
        public Integer gNbDuId;
    }

    public static class PointAltitude {
        public Double lat;
        public Double lon;
        public double altitude;

        public PointAltitude() {
        }

        public PointAltitude(double lat, double lon, double altitude) {
            this.lat = lat;
            this.lon = lon;
            this.altitude = altitude;
        }

        public boolean isValid() {
            return lat != null && lon != null && !lat.isNaN() && !lon.isNaN();
        }
    }

    public static class LatLon {
        public Double lat;
        public Double lon;

        public LatLon() {
        }

        public LatLon(double lat, double lon) {
            this.lat = lat;
            this.lon = lon;
        }

        public boolean isValid() {
            return lat != null && lon != null && !lat.isNaN() && !lon.isNaN();
        }
    }

    public static class LocalEnu {
        public Double eastM;
        public Double northM;
        public Double upM;
    }

    public static class GeographicAreaData {
        public String shape;
        public PointAltitude point;
        public Double uncertainty;
        public Double uncertaintyAltitude;
        public Integer confidence;
        public LocalEnu localEnu;
    }

    public static class VelocityEstimateData {
        public double hSpeed;
        public double bearing;
        public double vSpeed;
        public String vDirection;
    }

    public static class LocationData {
        public String nodeId;
        public String nodeType;
        public String supi;
        public String platformId;
        public GeographicAreaData locationEstimate;
        public VelocityEstimateData velocityEstimate;
        public int ageOfLocationEstimate;
        public String fixSource;
        public boolean inheritedFromPlatform;
        public String servingNrCgi;
        public String timestampOfLocationEstimate;
        public String supportedFeatures;
    }

    public static class PlatformData {
        public String platformId;
        public String name;
        public String platformType;
        public String fixSource;
        public PointAltitude position;
    }

    public static class NodeData {
        public String nodeId;
        public String name;
        public String nodeType;
        public String layer;
        public String state;
        public String platformId;
        public PlmnId plmnId;
        public Integer tac;
        public GlobalRanNodeId globalRanNodeId;
        public String bapAddress;
        public String supi;
        public List<String> ipAddresses;
        public String servingCellId;
        public LocationData locationData;
        public String lastSeen;

        public PointAltitude getPoint() {
            if (locationData == null || locationData.locationEstimate == null) {
                return null;
            }
            PointAltitude pt = locationData.locationEstimate.point;
            return (pt != null && pt.isValid()) ? pt : null;
        }

        public boolean hasPosition() {
            return getPoint() != null;
        }

        public double getLatitude() {
            PointAltitude pt = getPoint();
            return pt != null ? pt.lat : 0.0;
        }

        public double getLongitude() {
            PointAltitude pt = getPoint();
            return pt != null ? pt.lon : 0.0;
        }

        public double getAltitude() {
            PointAltitude pt = getPoint();
            return pt != null ? pt.altitude : 0.0;
        }

        public double getSpeedMps() {
            if (locationData == null || locationData.velocityEstimate == null) {
                return 0.0;
            }
            return locationData.velocityEstimate.hSpeed;
        }

        public double getBearingDeg() {
            if (locationData == null || locationData.velocityEstimate == null) {
                return 0.0;
            }
            return locationData.velocityEstimate.bearing;
        }

        public String getFixSource() {
            if (locationData == null || locationData.fixSource == null) {
                return "UNKNOWN";
            }
            return locationData.fixSource;
        }

        public double getUncertaintyM() {
            if (locationData != null
                    && locationData.locationEstimate != null
                    && locationData.locationEstimate.uncertainty != null) {
                return locationData.locationEstimate.uncertainty;
            }
            return 10.0;
        }

        public double getUncertaintyAltitudeM() {
            if (locationData != null
                    && locationData.locationEstimate != null
                    && locationData.locationEstimate.uncertaintyAltitude != null) {
                return locationData.locationEstimate.uncertaintyAltitude;
            }
            return 15.0;
        }

        public String getDisplayName() {
            return (name != null && !name.isBlank()) ? name : (nodeId != null ? nodeId : "unknown");
        }
    }

    public static class SectorGeometryData {
        public double azimuthDeg;
        public double beamwidthDeg = 120.0;
        public double rangeM = 800.0;
        public double txPowerDbm = 30.0;
        public double tiltDeg = -3.0;
        public boolean omni;
    }

    public static class CellData {
        public String cellId;
        public String nrCgi;
        public int pci;
        public PlmnId plmnId;
        public int tac;
        public int dlArfcn;
        public int band;
        public int bandwidthMhz;
        public int scsKhz;
        public String duNodeId;
        public String ruNodeId;
        public String cuCpNodeId;
        public boolean iabSupport;
        public boolean mobileIabSupport;
        public boolean mobileIabCell;
        public String state;
        public SectorGeometryData sectorGeometry;
        public List<String> attachedUeIds;
    }

    public static class LinkData {
        public String linkId;
        public String sourceNodeId;
        public String targetNodeId;
        public String interfaceType;
        public String plane;
        public String state;
        public String cellId;
        public Double distanceM;
        public Double latencyMs;
        public Double rsrpDbm;
        public Double sinrDb;
        public Double attenDb;
        public Integer bapRlcChannelId;
        public Integer metric;
    }

    public static class IabRouteData {
        public String routeId;
        public String bapRoutingId;
        public String sourceBapAddress;
        public String destBapAddress;
        public int pathId;
        public String direction;
        public String pathRole;
        public String state;
        public List<String> hopNodeIds;
        public List<String> hopBapAddresses;
        public int hopCount;
        public String f1TerminatingCuId;
        public String nonF1TerminatingCuId;
        public List<Integer> dscpList;
        public List<String> tnlIpv4Addrs;
    }

    public static class GeofenceData {
        public String zoneId;
        public String name;
        public String zoneType;
        public LatLon center;
        public double radiusM;
        public List<String> activeNodeIds;
    }

    public static class TopologySnapshotData {
        public String afId;
        public long revision;
        public String generatedAt;
        public String nfInstanceId;
        public PlmnId plmnId;
        public String scenario;
        public String supportedFeatures;
        public List<PlatformData> platforms;
        public List<NodeData> nodes;
        public List<CellData> cells;
        public List<LinkData> links;
        public List<IabRouteData> iabRoutes;
        public List<GeofenceData> geofences;
        public Map<String, Object> summary;

        public List<PlatformData> safePlatforms() {
            return platforms != null ? platforms : Collections.emptyList();
        }

        public List<NodeData> safeNodes() {
            return nodes != null ? nodes : Collections.emptyList();
        }

        public List<CellData> safeCells() {
            return cells != null ? cells : Collections.emptyList();
        }

        public List<LinkData> safeLinks() {
            return links != null ? links : Collections.emptyList();
        }

        public List<IabRouteData> safeIabRoutes() {
            return iabRoutes != null ? iabRoutes : Collections.emptyList();
        }

        public List<GeofenceData> safeGeofences() {
            return geofences != null ? geofences : Collections.emptyList();
        }

        public Map<String, PlatformData> platformsById() {
            Map<String, PlatformData> map = new LinkedHashMap<>();
            for (PlatformData p : safePlatforms()) {
                if (p != null && p.platformId != null) {
                    map.put(p.platformId, p);
                }
            }
            return map;
        }

        public Map<String, NodeData> nodesById() {
            Map<String, NodeData> map = new LinkedHashMap<>();
            for (NodeData n : safeNodes()) {
                if (n != null && n.nodeId != null) {
                    map.put(n.nodeId, n);
                }
            }
            return map;
        }
    }

    public static class PathHopData {
        public String fromNodeId;
        public String toNodeId;
        public String linkId;
        public String interfaceType;
        public Double distanceM;
        public Double latencyMs;
    }

    public static class PathTraceData {
        public String afId;
        public String startNodeId;
        public String targetNodeId;
        public boolean reachable;
        public int hopCount;
        public List<String> nodeIds;
        public List<String> linkIds;
        public List<String> cellIds;
        public List<String> iabRouteIds;
        public double totalDistanceM;
        public double estimatedLatencyMs;
        public List<PathHopData> hops;

        public List<String> safeNodeIds() {
            return nodeIds != null ? nodeIds : Collections.emptyList();
        }

        public List<String> safeLinkIds() {
            return linkIds != null ? linkIds : Collections.emptyList();
        }

        public List<PathHopData> safeHops() {
            return hops != null ? hops : Collections.emptyList();
        }
    }

    public static class TopologyEventData {
        @SerializedName("event_id")
        public String eventId;

        public long revision;

        public String timestamp;

        @SerializedName("event_type")
        public String eventType;

        @SerializedName("entity_id")
        public String entityId;

        public String summary;

        public JsonElement payload;
    }

    public static class InvalidParamData {
        public String param;
        public String reason;
    }

    /**
     * 3GPP TS 29.571 Table 5.2.7.1-1 / RFC 7807 ProblemDetails payload.
     */
    public static class ProblemDetailsData {
        public String type;
        public String title;
        public int status;
        public String detail;
        public String instance;
        public String cause;
        public List<InvalidParamData> invalidParams;
        public String supportedFeatures;
    }

    public static class ActionResponseData {
        public Boolean ok;
        public String action;
        public String scenario;
        public Long revision;
        public String message;
    }
}

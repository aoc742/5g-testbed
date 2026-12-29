"""WGS-84 geodesy, local ENU transforms, 3GPP TR 38.901 path loss, and kinematic utilities."""

from __future__ import annotations

import math

from .models import GeoPosition, Velocity3D

# WGS-84 ellipsoid constants
WGS84_A = 6378137.0
WGS84_F = 1.0 / 298.257223563
WGS84_E2 = WGS84_F * (2.0 - WGS84_F)
SPEED_OF_LIGHT_MPS = 299792458.0


def geodetic_to_ecef(lat_deg: float, lon_deg: float, alt_m: float = 0.0) -> tuple[float, float, float]:
    lat = math.radians(lat_deg)
    lon = math.radians(lon_deg)
    sin_lat = math.sin(lat)
    cos_lat = math.cos(lat)
    n = WGS84_A / math.sqrt(1.0 - WGS84_E2 * sin_lat * sin_lat)
    x = (n + alt_m) * cos_lat * math.cos(lon)
    y = (n + alt_m) * cos_lat * math.sin(lon)
    z = (n * (1.0 - WGS84_E2) + alt_m) * sin_lat
    return x, y, z


def geodetic_to_enu(
    lat_deg: float,
    lon_deg: float,
    alt_m: float,
    ref_lat_deg: float,
    ref_lon_deg: float,
    ref_alt_m: float = 0.0,
) -> tuple[float, float, float]:
    """Convert WGS-84 (lat, lon, alt) to local East-North-Up (meters) relative to origin."""
    x, y, z = geodetic_to_ecef(lat_deg, lon_deg, alt_m)
    x0, y0, z0 = geodetic_to_ecef(ref_lat_deg, ref_lon_deg, ref_alt_m)
    dx, dy, dz = x - x0, y - y0, z - z0

    lat0 = math.radians(ref_lat_deg)
    lon0 = math.radians(ref_lon_deg)
    sin_lat0, cos_lat0 = math.sin(lat0), math.cos(lat0)
    sin_lon0, cos_lon0 = math.sin(lon0), math.cos(lon0)

    e = -sin_lon0 * dx + cos_lon0 * dy
    n = -sin_lat0 * cos_lon0 * dx - sin_lat0 * sin_lon0 * dy + cos_lat0 * dz
    u = cos_lat0 * cos_lon0 * dx + cos_lat0 * sin_lon0 * dy + sin_lat0 * dz
    return round(e, 3), round(n, 3), round(u, 3)


def haversine_2d_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle horizontal distance between two WGS-84 coordinates in meters."""
    r = 6371000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def slant_distance_3d_m(p1: GeoPosition, p2: GeoPosition) -> float:
    """3D Euclidean slant range between two GeoPositions via ECEF (meters)."""
    x1, y1, z1 = geodetic_to_ecef(p1.lat, p1.lon, p1.alt_m)
    x2, y2, z2 = geodetic_to_ecef(p2.lat, p2.lon, p2.alt_m)
    return math.sqrt((x2 - x1) ** 2 + (y2 - y1) ** 2 + (z2 - z1) ** 2)


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Initial forward azimuth from point 1 to point 2 in degrees [0, 360)."""
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def extrapolate_position(pos: GeoPosition, vel: Velocity3D, dt_s: float) -> GeoPosition:
    """Dead-reckoning kinematic step along heading and climb rate over dt_s seconds."""
    dist_h = vel.speed_mps * dt_s
    heading_rad = math.radians(vel.heading_deg)
    d_north = dist_h * math.cos(heading_rad)
    d_east = dist_h * math.sin(heading_rad)

    meters_per_deg_lat = 111132.92 - 559.82 * math.cos(2.0 * math.radians(pos.lat))
    meters_per_deg_lon = max(1.0, 111412.84 * math.cos(math.radians(pos.lat)))

    new_lat = max(-89.9999, min(89.9999, pos.lat + d_north / meters_per_deg_lat))
    new_lon = ((pos.lon + d_east / meters_per_deg_lon + 180.0) % 360.0) - 180.0
    new_alt = max(0.0, pos.alt_m + vel.vertical_speed_mps * dt_s)
    return GeoPosition(lat=round(new_lat, 7), lon=round(new_lon, 7), alt_m=round(new_alt, 2))


def compute_rf_path_loss_db(
    distance_m: float,
    freq_ghz: float = 3.48942,
    model: str = "umi_los",
) -> float:
    """3GPP TR 38.901 UMi-Street Canyon LOS or Free-Space path loss in dB.

    Default frequency matches workspace Band n78 (dl_arfcn 632628 = 3.48942 GHz).
    """
    d = max(1.0, distance_m)
    if model == "fspl":
        return round(32.45 + 20.0 * math.log10(d / 1000.0) + 20.0 * math.log10(freq_ghz * 1000.0), 2)
    # 3GPP TR 38.901 Table 7.4.1-1 UMi-Street Canyon LOS: PL = 32.4 + 21*log10(d_3D) + 20*log10(fc_GHz)
    return round(32.4 + 21.0 * math.log10(d) + 20.0 * math.log10(freq_ghz), 2)


def compute_broker_attenuation_db(
    distance_m: float,
    ref_distance_m: float = 50.0,
    freq_ghz: float = 3.48942,
    max_atten_db: float = 60.0,
) -> float:
    """Relative attenuation delta for ZMQ Virtual RF broker (0 dB at ref_distance_m)."""
    pl_ref = compute_rf_path_loss_db(ref_distance_m, freq_ghz=freq_ghz)
    pl_cur = compute_rf_path_loss_db(max(ref_distance_m, distance_m), freq_ghz=freq_ghz)
    return round(min(max_atten_db, max(0.0, pl_cur - pl_ref)), 2)


def compute_delay_samples(distance_m: float, sample_rate_hz: float = 23.04e6) -> int:
    """Propagation delay in baseband IQ samples (workspace default: 23.04 Msps)."""
    tof_s = max(0.0, distance_m) / SPEED_OF_LIGHT_MPS
    return int(round(tof_s * sample_rate_hz))


def estimate_rsrp_dbm(distance_m: float, tx_power_dbm: float = 30.0, freq_ghz: float = 3.48942) -> float:
    """Approximate SS-RSRP in dBm for a 51-PRB (20 MHz) Band n78 carrier."""
    # Power per RE (~10*log10(51*12) = 27.87 dB below total carrier TX power) + 12 dBi antenna gain
    pl_db = compute_rf_path_loss_db(distance_m, freq_ghz=freq_ghz)
    rsrp = tx_power_dbm - 27.87 + 12.0 - pl_db
    return round(max(-140.0, min(-44.0, rsrp)), 1)


def enrich_enu(pos: GeoPosition, ref_lat: float, ref_lon: float, ref_alt: float) -> GeoPosition:
    """Populate local ENU coordinates on a GeoPosition copy."""
    e, n, u = geodetic_to_enu(pos.lat, pos.lon, pos.alt_m, ref_lat, ref_lon, ref_alt)
    return pos.model_copy(update={"enu_e_m": e, "enu_n_m": n, "enu_u_m": u})

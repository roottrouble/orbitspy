"""Coordinate transforms, observer geometry, and Sun position."""

from __future__ import annotations

from dataclasses import dataclass
from math import acos, asin, atan2, cos, degrees, fmod, pi, radians, sin, sqrt

from .sgp4 import RADIUS_EARTH_KM, gstime

WGS84_A = 6378.137
WGS84_F = 1.0 / 298.257223563
WGS84_E2 = WGS84_F * (2.0 - WGS84_F)
OMEGA_EARTH = 7.2921158553e-5  # rad/s
AU_KM = 149597870.7


def unix_to_jd(ts: float) -> float:
    return ts / 86400.0 + 2440587.5


def gmst_unix(ts: float) -> float:
    return gstime(unix_to_jd(ts))


def teme_to_ecef(r, gmst: float):
    c, s = cos(gmst), sin(gmst)
    return (r[0] * c + r[1] * s, -r[0] * s + r[1] * c, r[2])


def geodetic_to_ecef(lat_deg: float, lon_deg: float, alt_km: float):
    lat, lon = radians(lat_deg), radians(lon_deg)
    sl = sin(lat)
    n = WGS84_A / sqrt(1.0 - WGS84_E2 * sl * sl)
    return (
        (n + alt_km) * cos(lat) * cos(lon),
        (n + alt_km) * cos(lat) * sin(lon),
        (n * (1.0 - WGS84_E2) + alt_km) * sl,
    )


def ecef_to_geodetic(x: float, y: float, z: float):
    """Return (lat_deg, lon_deg, alt_km) on the WGS-84 ellipsoid."""
    lon = atan2(y, x)
    p = sqrt(x * x + y * y)
    lat = atan2(z, p * (1.0 - WGS84_E2))
    alt = 0.0
    for _ in range(8):
        sl = sin(lat)
        n = WGS84_A / sqrt(1.0 - WGS84_E2 * sl * sl)
        alt = p / cos(lat) - n if abs(lat) < 1.4 else z / sl - n * (1.0 - WGS84_E2)
        new = atan2(z, p * (1.0 - WGS84_E2 * n / (n + alt)))
        if abs(new - lat) < 1e-12:
            lat = new
            break
        lat = new
    sl = sin(lat)
    n = WGS84_A / sqrt(1.0 - WGS84_E2 * sl * sl)
    alt = p / cos(lat) - n if abs(lat) < 1.4 else z / sl - n * (1.0 - WGS84_E2)
    lon_deg = degrees(lon)
    return degrees(lat), lon_deg, alt


def subpoint(r_teme, gmst: float):
    x, y, z = teme_to_ecef(r_teme, gmst)
    return ecef_to_geodetic(x, y, z)


@dataclass
class Look:
    az: float  # degrees from north, clockwise
    el: float  # degrees above the horizon
    range_km: float
    range_rate: float  # km/s, positive = receding


class Observer:
    """A ground station."""

    def __init__(self, lat_deg: float, lon_deg: float, alt_m: float = 0.0, name: str = ""):
        self.lat = lat_deg
        self.lon = lon_deg
        self.alt_m = alt_m
        self.name = name
        self._phi = radians(lat_deg)
        self._lam = radians(lon_deg)
        self._sp, self._cp = sin(self._phi), cos(self._phi)
        self._sl, self._cl = sin(self._lam), cos(self._lam)
        self.ecef = geodetic_to_ecef(lat_deg, lon_deg, alt_m / 1000.0)

    def _enu(self, d):
        e = -self._sl * d[0] + self._cl * d[1]
        n = -self._sp * self._cl * d[0] - self._sp * self._sl * d[1] + self._cp * d[2]
        u = self._cp * self._cl * d[0] + self._cp * self._sl * d[1] + self._sp * d[2]
        return e, n, u

    def look_vector(self, enu_vec_ecef_diff):
        e, n, u = self._enu(enu_vec_ecef_diff)
        rng = sqrt(e * e + n * n + u * u)
        az = degrees(atan2(e, n)) % 360.0
        el = degrees(asin(max(-1.0, min(1.0, u / rng))))
        return az, el, rng

    def look(self, r_teme, v_teme, gmst: float) -> Look:
        rx, ry, rz = teme_to_ecef(r_teme, gmst)
        d = (rx - self.ecef[0], ry - self.ecef[1], rz - self.ecef[2])
        az, el, rng = self.look_vector(d)
        # range rate computed in the inertial (TEME) frame
        c, s = cos(gmst), sin(gmst)
        ox = self.ecef[0] * c - self.ecef[1] * s
        oy = self.ecef[0] * s + self.ecef[1] * c
        oz = self.ecef[2]
        rho = (r_teme[0] - ox, r_teme[1] - oy, r_teme[2] - oz)
        vobs = (-OMEGA_EARTH * oy, OMEGA_EARTH * ox, 0.0)
        rel = (v_teme[0] - vobs[0], v_teme[1] - vobs[1], v_teme[2] - vobs[2])
        rr = (rho[0] * rel[0] + rho[1] * rel[1] + rho[2] * rel[2]) / rng
        return Look(az, el, rng, rr)

    def elevation(self, r_teme, gmst: float) -> float:
        """Fast elevation-only computation (degrees)."""
        rx, ry, rz = teme_to_ecef(r_teme, gmst)
        d = (rx - self.ecef[0], ry - self.ecef[1], rz - self.ecef[2])
        _, _, u = self._enu(d)
        rng = sqrt(d[0] ** 2 + d[1] ** 2 + d[2] ** 2)
        return degrees(asin(max(-1.0, min(1.0, u / rng))))

    def sun_elevation(self, sun_teme, gmst: float) -> float:
        rx, ry, rz = teme_to_ecef(sun_teme, gmst)
        d = (rx - self.ecef[0], ry - self.ecef[1], rz - self.ecef[2])
        _, _, u = self._enu(d)
        rng = sqrt(d[0] ** 2 + d[1] ** 2 + d[2] ** 2)
        return degrees(asin(u / rng))


def sun_position(jd: float):
    """Low-precision (about 0.01 deg) geocentric Sun vector in km (mean equator of date)."""
    n = jd - 2451545.0
    L = fmod(280.460 + 0.9856474 * n, 360.0)
    g = radians(fmod(357.528 + 0.9856003 * n, 360.0))
    lam = radians(L + 1.915 * sin(g) + 0.020 * sin(2.0 * g))
    eps = radians(23.439 - 0.0000004 * n)
    R = 1.00014 - 0.01671 * cos(g) - 0.00014 * cos(2.0 * g)
    return (
        R * cos(lam) * AU_KM,
        R * cos(eps) * sin(lam) * AU_KM,
        R * sin(eps) * sin(lam) * AU_KM,
    )


def sun_subpoint(jd: float):
    """(lat_deg, lon_deg) of the point where the Sun is at the zenith."""
    sx, sy, sz = sun_position(jd)
    dec = degrees(atan2(sz, sqrt(sx * sx + sy * sy)))
    ra = atan2(sy, sx)
    lon = degrees(ra - gstime(jd))
    lon = (lon + 180.0) % 360.0 - 180.0
    return dec, lon


def is_sunlit(r_teme, sun_teme) -> bool:
    """Cylindrical Earth-shadow test."""
    sn = sqrt(sun_teme[0] ** 2 + sun_teme[1] ** 2 + sun_teme[2] ** 2)
    sh = (sun_teme[0] / sn, sun_teme[1] / sn, sun_teme[2] / sn)
    proj = r_teme[0] * sh[0] + r_teme[1] * sh[1] + r_teme[2] * sh[2]
    if proj > 0.0:
        return True
    px = r_teme[0] - proj * sh[0]
    py = r_teme[1] - proj * sh[1]
    pz = r_teme[2] - proj * sh[2]
    return sqrt(px * px + py * py + pz * pz) > RADIUS_EARTH_KM


def footprint_angle_deg(alt_km: float, el_deg: float = 0.0) -> float:
    """Earth-central angle from the sub-satellite point to where the satellite is at *el_deg*."""
    el = radians(el_deg)
    ratio = RADIUS_EARTH_KM * cos(el) / (RADIUS_EARTH_KM + alt_km)
    ratio = max(-1.0, min(1.0, ratio))
    return degrees(acos(ratio) - el)


def wrap180(lon: float) -> float:
    return (lon + 180.0) % 360.0 - 180.0

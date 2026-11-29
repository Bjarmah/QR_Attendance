"""Server-side geofence check (design doc section 10)."""
import math
from dataclasses import dataclass

EARTH_RADIUS_M = 6_371_000.0


def haversine_m(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


@dataclass
class GeoResult:
    distance_m: float
    inside: bool             # distance minus accuracy is within the radius
    only_by_accuracy: bool   # inside only because of the accuracy allowance


def check(venue_lat, venue_lon, radius_m, lat, lon, accuracy_m):
    dist = haversine_m(venue_lat, venue_lon, lat, lon)
    inside = (dist - accuracy_m) <= radius_m
    return GeoResult(dist, inside, inside and dist > radius_m)

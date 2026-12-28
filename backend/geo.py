"""Spatial and geographic helpers for the Andhra Pradesh grid."""
import math
from typing import Optional, List, Dict, Any
from sqlalchemy.orm import Session

from backend import db as db_mod
from backend.db import ReferencePoint
from backend.districts import point_in_ap


def is_in_andhra_pradesh(lat: float, lon: float) -> bool:
    """Check if given coordinates fall inside the Andhra Pradesh boundary polygon."""
    return point_in_ap(lat, lon)


def haversine_distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate the great-circle distance between two points on Earth in kilometers."""
    r_earth = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return r_earth * c


def nearest_point(
    lat: float,
    lon: float,
    db: Optional[Session] = None,
    points: Optional[List[Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Find the nearest reference point to (lat, lon) using DB reference_points.

    Returns None if (lat, lon) is outside the Andhra Pradesh polygon or if no
    reference points are available.
    """
    if not is_in_andhra_pradesh(lat, lon):
        return None

    candidates = points
    close_db = False

    if candidates is None:
        if db is None:
            db = db_mod.SessionLocal()
            close_db = True
        try:
            candidates = db.query(ReferencePoint).all()
        finally:
            if close_db:
                db.close()

    if not candidates:
        return None

    best_pt = None
    min_dist = float("inf")

    for pt in candidates:
        pt_lat = pt.lat if hasattr(pt, "lat") else pt["lat"]
        pt_lon = pt.lon if hasattr(pt, "lon") else pt["lon"]
        pt_dist_name = pt.district if hasattr(pt, "district") else pt["district"]
        pt_src = pt.source if hasattr(pt, "source") else pt.get("source", "open-meteo-geocoding")

        dist = haversine_distance_km(lat, lon, pt_lat, pt_lon)
        if dist < min_dist:
            min_dist = dist
            best_pt = {
                "district": pt_dist_name,
                "lat": pt_lat,
                "lon": pt_lon,
                "source": pt_src,
                "distance_km": round(min_dist, 2),
            }

    return best_pt

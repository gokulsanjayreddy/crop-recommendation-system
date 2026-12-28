"""District reference points: GET /api/districts."""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from backend.db import get_db, ReferencePoint
from backend.districts import DISTRICTS
from backend.schemas import DistrictOut

router = APIRouter()


@router.get("/api/districts", response_model=list[DistrictOut])
def get_districts(db: Session = Depends(get_db)):
    """Return all Andhra Pradesh district reference points.

    Reads from the reference_points table when populated; otherwise returns the
    canonical 26-district fallback coordinates from backend/districts.py.
    """
    rows = db.query(ReferencePoint).order_by(ReferencePoint.district).all()
    if rows:
        return rows
    return [
        DistrictOut(
            id=None,
            district=d.district,
            lat=d.fallback_lat,
            lon=d.fallback_lon,
            source="fallback-table",
        )
        for d in sorted(DISTRICTS, key=lambda x: x.district)
    ]

from fastapi import APIRouter, Depends
import pandas as pd
from sqlalchemy.orm import Session
from backend.config import settings
from backend.db import get_db, ReferencePoint
from backend.districts import district_names
from backend.inference import get_ranker, LegacyModelUnavailableError

router = APIRouter()


def _live_weather_districts(db: Session) -> list[str]:
    rows = db.query(ReferencePoint.district).order_by(ReferencePoint.district).all()
    if rows:
        return [r[0] for r in rows]
    return district_names()


@router.get("/api/farmers")
def farmers():
    """All known farmers with names - powers the name autocomplete."""
    path = settings.DATA_DIR / "farmers.csv"
    if not path.is_file():
        return []
    df = pd.read_csv(path)
    return df.to_dict(orient="records")


@router.get("/api/meta")
def meta(db: Session = Depends(get_db)):
    live_districts = _live_weather_districts(db)
    try:
        ranker = get_ranker()
    except LegacyModelUnavailableError:
        return {
            "soil_types": [],
            "states": {},
            "crops": [],
            "live_weather_districts": live_districts,
        }
    locs = ranker.data["soil_data"][["state", "district", "soil_type"]]
    states = {}
    for _, r in locs.iterrows():
        states.setdefault(r["state"], []).append(
            {"district": r["district"], "soil_type": r["soil_type"]})
    master = ranker.data["crop_master"]
    crops = [{"crop_name": r["crop_name"], "crop_family": r["crop_family"],
              "season": r["season"]} for _, r in master.iterrows()]
    return {"soil_types": sorted(locs["soil_type"].unique().tolist()),
            "states": states, "crops": crops,
            "live_weather_districts": live_districts}

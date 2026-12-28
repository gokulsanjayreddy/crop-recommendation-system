"""Loads trained models lazily; exposes the two-stage legacy inference pipeline."""
import os
import sys
from pathlib import Path

from backend.config import settings

ML_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ml")
if ML_DIR not in sys.path:
    sys.path.insert(0, ML_DIR)

REQUIRED_DATA_FILES = (
    "soil_data.csv",
    "weather_data.csv",
    "crop_master.csv",
    "crop_yield_history.csv",
    "market_prices.csv",
    "cost_of_cultivation.csv",
    "farmer_seasons.csv",
)
REQUIRED_MODEL_FILES = ("suitability.pkl", "yield.pkl", "price.pkl")


class LegacyModelUnavailableError(RuntimeError):
    """Raised when legacy CSV datasets or trained .pkl artifacts are absent."""


def legacy_artifacts_available(model_dir=None, data_dir=None) -> bool:
    """Return True if all legacy CSV files and .pkl model artifacts exist."""
    m_dir = Path(model_dir or settings.MODEL_DIR)
    d_dir = Path(data_dir or settings.DATA_DIR)
    return (
        all((d_dir / name).is_file() for name in REQUIRED_DATA_FILES)
        and all((m_dir / name).is_file() for name in REQUIRED_MODEL_FILES)
    )


_ranker = None


def reset_ranker() -> None:
    """Clear the cached Ranker instance (useful in tests)."""
    global _ranker
    _ranker = None


def get_ranker():
    global _ranker
    if _ranker is None:
        if not legacy_artifacts_available():
            raise LegacyModelUnavailableError(
                "Legacy recommendation models or datasets (data/*.csv, models/*.pkl) "
                "are not present. Generate/train legacy artifacts or use the v2 pipeline."
            )
        from ml.rank_profit import Ranker

        _ranker = Ranker(model_dir=settings.MODEL_DIR, data_dir=settings.DATA_DIR)
    return _ranker

"""Database configuration and models using SQLAlchemy 2."""
import os
from datetime import date
import sys
from pathlib import Path
from sqlalchemy import create_engine, Column, Integer, String, Float, Date, UniqueConstraint
from sqlalchemy.orm import declarative_base, sessionmaker
from backend.config import settings

DEFAULT_POSTGRES_URL = "postgresql://postgres:postgres@localhost:5432/crop_db"
DEFAULT_SQLITE_URL = f"sqlite:///{(Path(__file__).resolve().parent / 'app.db').as_posix()}"


def _normalize_db_url(url: str) -> str:
    """Normalize postgres:// and postgresql:// URLs to postgresql+psycopg2://.

    Explicit driver URLs (e.g. postgresql+psycopg://, postgresql+psycopg2://)
    and non-Postgres schemes (e.g. sqlite:///) are left unchanged.
    """
    if url.startswith("postgres://"):
        return "postgresql+psycopg2://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg2://" + url[len("postgresql://"):]
    return url


def resolve_database_url() -> str:
    """Resolve DATABASE_URL reading from environment (Postgres default, SQLite fallback for tests)."""
    env_url = os.getenv("DATABASE_URL")
    if env_url:
        return _normalize_db_url(env_url)

    # SQLite fallback when running tests
    if (
        "pytest" in sys.modules
        or os.getenv("PYTEST_CURRENT_TEST") is not None
        or os.getenv("TESTING", "").lower() in ("1", "true", "yes")
    ):
        return DEFAULT_SQLITE_URL

    configured = getattr(settings, "DATABASE_URL", DEFAULT_POSTGRES_URL)
    return _normalize_db_url(configured)


DATABASE_URL = resolve_database_url()


def create_db_engine(url: str = DATABASE_URL):
    """Create a SQLAlchemy engine configured for SQLite or PostgreSQL."""
    normalized = _normalize_db_url(url)
    connect_args = {"check_same_thread": False} if normalized.startswith("sqlite") else {}
    engine_kwargs = {"connect_args": connect_args}
    if not normalized.startswith("sqlite"):
        engine_kwargs["pool_pre_ping"] = True
    return create_engine(normalized, **engine_kwargs)


engine = create_db_engine(DATABASE_URL)
SessionLocal = sessionmaker(bind=engine, autoflush=False)
Base = declarative_base()


class SeasonLog(Base):
    __tablename__ = "season_logs"
    id = Column(Integer, primary_key=True, autoincrement=True)
    farmer_id = Column(String(32), index=True)
    farmer_name = Column(String(64), nullable=True)
    location_id = Column(Integer)
    season = Column(String(16))
    year = Column(Integer)
    soil_type = Column(String(32))
    previous_crop = Column(String(64), default="")
    outcome = Column(String(8))            # profit | loss
    profit_amount_rs_per_acre = Column(Float, nullable=True)
    next_crop_sown = Column(String(64))


class ReferencePoint(Base):
    __tablename__ = "reference_points"
    id = Column(Integer, primary_key=True, autoincrement=True)
    district = Column(String(64), unique=True, index=True, nullable=False)
    lat = Column(Float, nullable=False)
    lon = Column(Float, nullable=False)
    source = Column(String(64), default="open-meteo", nullable=False)


class WeatherDaily(Base):
    __tablename__ = "weather_daily"
    id = Column(Integer, primary_key=True, autoincrement=True)
    point = Column(String(64), nullable=False)
    date = Column(Date, nullable=False)
    tmax = Column(Float, nullable=True)
    tmin = Column(Float, nullable=True)
    tmean = Column(Float, nullable=True)
    rain_mm = Column(Float, nullable=True)
    humidity = Column(Float, nullable=True)  # relative_humidity_2m_mean
    et0 = Column(Float, nullable=True)  # et0_fao_evapotranspiration (mm)
    soil_moisture = Column(Float, nullable=True)  # soil_moisture_0_to_100cm_mean (m3/m3)
    source = Column(String(64), default="open-meteo", nullable=False)
    __table_args__ = (UniqueConstraint("point", "date", name="uq_weather_daily_point_date"),)


def init_db(target_engine=None):
    Base.metadata.create_all(target_engine or engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

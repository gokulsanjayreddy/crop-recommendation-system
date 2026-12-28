"""Smoke tests for FastAPI endpoints, configuration, and database setup."""
import os
import pytest
import httpx
from sqlalchemy.orm import sessionmaker
from fastapi.testclient import TestClient
from backend.config import settings
from backend.inference import legacy_artifacts_available, reset_ranker
from backend.main import app

_HAS_LEGACY_ARTIFACTS = legacy_artifacts_available()
_HAS_FARMER_CSV = (settings.DATA_DIR / "farmer_seasons.csv").is_file()


def test_config_settings():
    """Verify that pydantic-settings loads expected default keys and timeouts."""
    from pathlib import Path
    assert settings.DATABASE_URL.startswith("sqlite:///") or "postgresql" in settings.DATABASE_URL
    assert settings.BASE_DIR.exists()
    assert settings.FRONTEND_DIR.exists()
    assert isinstance(settings.MODEL_DIR, Path)
    assert isinstance(settings.DATA_DIR, Path)
    assert settings.HTTP_TIMEOUT > 0
    assert settings.OPEN_METEO_TIMEOUT > 0
    assert settings.NASA_POWER_TIMEOUT > 0
    assert settings.SOILGRIDS_TIMEOUT > 0


@pytest.mark.skipif(not _HAS_LEGACY_ARTIFACTS, reason="Legacy data/*.csv or models/*.pkl not present")
def test_get_meta(client):
    """Smoke test: GET /api/meta returns status 200 with soil_types, states, and crops."""
    response = client.get("/api/meta")
    assert response.status_code == 200
    data = response.json()

    assert "soil_types" in data
    assert "states" in data
    assert "crops" in data

    assert isinstance(data["soil_types"], list)
    assert len(data["soil_types"]) > 0
    assert "Black" in data["soil_types"]

    assert isinstance(data["states"], dict)
    assert "Maharashtra" in data["states"]

    assert isinstance(data["crops"], list)
    assert len(data["crops"]) == 20
    crop_names = [c["crop_name"] for c in data["crops"]]
    assert "Cotton" in crop_names


@pytest.mark.skipif(not _HAS_LEGACY_ARTIFACTS, reason="Legacy data/*.csv or models/*.pkl not present")
def test_post_recommend_sample(client):
    """Smoke test: POST /api/recommend with existing README sample payload."""
    payload = {
        "farmer_id": "F1023",
        "soil_type": "Black",
        "state": "Maharashtra",
        "district": "Nagpur",
        "previous_crop": "Cotton",
        "previous_outcome": "loss",
        "previous_profit_amount": -3200.0,
    }

    response = client.post("/api/recommend", json=payload)
    assert response.status_code == 200
    data = response.json()

    assert "recommendations" in data
    assert "generated_at" in data

    recs = data["recommendations"]
    assert len(recs) == 3  # Top-3 recommendations

    for r in recs:
        assert "rank" in r
        assert "crop_name" in r
        assert "predicted_yield_ton_per_acre" in r
        assert "predicted_price_rs_per_quintal" in r
        assert "cost_of_cultivation_rs_per_acre" in r
        assert "predicted_profit_rs_per_acre" in r
        assert "reason" in r
        assert isinstance(r["reason"], str) and len(r["reason"]) > 0

    # Ensure recommendations are ranked in descending order of profit
    profits = [r["predicted_profit_rs_per_acre"] for r in recs]
    assert profits == sorted(profits, reverse=True)


@pytest.mark.skipif(not _HAS_LEGACY_ARTIFACTS, reason="Legacy data/*.csv or models/*.pkl not present")
def test_post_recommend_invalid_district(client):
    """POST /api/recommend with unknown district returns 404."""
    payload = {
        "farmer_id": "F1023",
        "soil_type": "Black",
        "state": "Maharashtra",
        "district": "NonExistentDistrict",
        "previous_crop": "Cotton",
        "previous_outcome": "loss",
        "previous_profit_amount": -1000.0,
    }
    response = client.post("/api/recommend", json=payload)
    assert response.status_code == 404
    assert "unknown district" in response.json()["detail"].lower()


def test_post_recommend_validation_error(client):
    """POST /api/recommend with invalid payload schema returns 422."""
    payload = {
        "farmer_id": "F1023",
        "soil_type": "Black",
        # missing state & district
        "previous_crop": "Cotton",
        "previous_outcome": "invalid_outcome",
    }
    response = client.post("/api/recommend", json=payload)
    assert response.status_code == 422


def test_mocked_http_client_pattern():
    """Verify mocked HTTP request pattern for public API integrations (Open-Meteo, NASA POWER, SoilGrids)."""
    mock_response = {
        "latitude": 16.5,
        "longitude": 80.5,
        "generationtime_ms": 0.1,
        "hourly": {"temperature_2m": [28.5, 29.0]},
    }

    def mock_transport_handler(request: httpx.Request) -> httpx.Response:
        if "open-meteo.com" in str(request.url):
            return httpx.Response(200, json=mock_response)
        return httpx.Response(404, json={"error": "Not mocked"})

    transport = httpx.MockTransport(mock_transport_handler)
    with httpx.Client(transport=transport, timeout=settings.HTTP_TIMEOUT) as http_client:
        resp = http_client.get("https://api.open-meteo.com/v1/forecast?latitude=16.5&longitude=80.5")
        assert resp.status_code == 200
        assert resp.json()["hourly"]["temperature_2m"] == [28.5, 29.0]


@pytest.mark.skipif(not _HAS_FARMER_CSV, reason="farmer_seasons.csv not present")
def test_get_history_seeded_farmer(client):
    """GET /api/history/{farmer_id} returns 200 with seeded history logs from CSV."""
    response = client.get("/api/history/F1001")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    assert len(data) > 0

    first_log = data[0]
    assert first_log["farmer_id"] == "F1001"
    assert "id" in first_log
    assert "season" in first_log
    assert "year" in first_log
    assert "soil_type" in first_log
    assert "outcome" in first_log
    assert "next_crop_sown" in first_log


def test_get_history_unknown_farmer(client):
    """GET /api/history/{farmer_id} for unknown farmer returns empty list."""
    response = client.get("/api/history/UNKNOWN_FARMER_999")
    assert response.status_code == 200
    assert response.json() == []


def test_post_and_get_history_log_season(client):
    """POST /api/history creates a new season log, verified by subsequent GET."""
    import uuid
    new_farmer_id = f"F_TEST_{uuid.uuid4().hex[:6]}"
    payload = {
        "farmer_id": new_farmer_id,
        "farmer_name": "Rao Bahadur",
        "location_id": 10,
        "season": "Kharif",
        "year": 2024,
        "soil_type": "Black",
        "previous_crop": "Cotton",
        "outcome": "profit",
        "profit_amount_rs_per_acre": 9200.0,
        "next_crop_sown": "Soybean",
    }

    post_resp = client.post("/api/history", json=payload)
    assert post_resp.status_code == 200
    created = post_resp.json()
    assert created["farmer_id"] == new_farmer_id
    assert created["id"] > 0
    assert created["outcome"] == "profit"
    assert created["profit_amount_rs_per_acre"] == 9200.0

    # Retrieve and verify persistence
    get_resp = client.get(f"/api/history/{new_farmer_id}")
    assert get_resp.status_code == 200
    logs = get_resp.json()
    assert len(logs) == 1
    assert logs[0]["id"] == created["id"]
    assert logs[0]["farmer_name"] == "Rao Bahadur"
    assert logs[0]["next_crop_sown"] == "Soybean"


def test_database_url_resolution_and_engine():
    """Verify DATABASE_URL resolution, Postgres dialect setup and SQLite fallback."""
    import os
    import sys
    from backend.db import create_db_engine, resolve_database_url, _normalize_db_url, DEFAULT_POSTGRES_URL

    # Test normalization of postgres:// and postgresql:// to postgresql+psycopg2://
    assert _normalize_db_url("postgres://user:pass@host/db") == "postgresql+psycopg2://user:pass@host/db"
    assert _normalize_db_url("postgresql://user:pass@host/db") == "postgresql+psycopg2://user:pass@host/db"
    # Explicit driver URLs and SQLite URLs are left unchanged
    assert _normalize_db_url("postgresql+psycopg2://user:pass@host/db") == "postgresql+psycopg2://user:pass@host/db"
    assert _normalize_db_url("postgresql+psycopg://user:pass@host/db") == "postgresql+psycopg://user:pass@host/db"
    assert _normalize_db_url("sqlite:///backend/app.db") == "sqlite:///backend/app.db"

    # SQLite engine creation
    sqlite_engine = create_db_engine("sqlite:///:memory:")
    assert sqlite_engine.dialect.name == "sqlite"

    # PostgreSQL engine creation with psycopg2 dialect
    pg_engine = create_db_engine("postgresql://postgres:postgres@localhost:5432/crop_db")
    assert pg_engine.dialect.name == "postgresql"
    assert pg_engine.dialect.driver == "psycopg2"

    # Test fallback behavior when no DATABASE_URL is set in test environment
    original_env = os.environ.get("DATABASE_URL")
    try:
        if "DATABASE_URL" in os.environ:
            del os.environ["DATABASE_URL"]
        resolved = resolve_database_url()
        # In pytest, it should resolve to the SQLite fallback
        assert resolved.startswith("sqlite:")
    finally:
        if original_env is not None:
            os.environ["DATABASE_URL"] = original_env


def test_season_log_schema_ddl_compatibility():
    """Verify SeasonLog DDL compiles for both SQLite and PostgreSQL dialects (SQLAlchemy 2)."""
    from sqlalchemy.schema import CreateTable
    from sqlalchemy.dialects import postgresql, sqlite
    from backend.db import SeasonLog

    # Compile table DDL for PostgreSQL
    pg_ddl = str(CreateTable(SeasonLog.__table__).compile(dialect=postgresql.dialect()))
    assert "CREATE TABLE season_logs" in pg_ddl
    assert "farmer_id VARCHAR(32)" in pg_ddl
    assert "location_id INTEGER" in pg_ddl

    # Compile table DDL for SQLite
    sqlite_ddl = str(CreateTable(SeasonLog.__table__).compile(dialect=sqlite.dialect()))
    assert "CREATE TABLE season_logs" in sqlite_ddl
    assert "farmer_id VARCHAR(32)" in sqlite_ddl


@pytest.mark.skipif(not _HAS_FARMER_CSV, reason="farmer_seasons.csv not present")
def test_seed_from_csv_idempotency():
    """Verify seed_from_csv idempotently loads data into an engine."""
    from backend.db import create_db_engine, Base, SeasonLog
    from backend.routers.history import seed_from_csv
    from sqlalchemy.orm import sessionmaker

    test_engine = create_db_engine("sqlite:///:memory:")
    test_session = sessionmaker(bind=test_engine, autoflush=False)

    # First seed
    seed_from_csv(target_engine=test_engine, session_factory=test_session)
    with test_session() as session:
        initial_count = session.query(SeasonLog).count()
        assert initial_count > 0

    # Second seed should be a no-op (idempotent)
    seed_from_csv(target_engine=test_engine, session_factory=test_session)
    with test_session() as session:
        second_count = session.query(SeasonLog).count()
        assert second_count == initial_count


def test_seed_from_csv_skips_when_missing(monkeypatch, tmp_path):
    """Verify seed_from_csv is a safe no-op when farmer_seasons.csv is absent."""
    from backend.db import create_db_engine, SeasonLog
    from backend.routers.history import seed_from_csv

    empty_data_dir = tmp_path / "data"
    empty_data_dir.mkdir()
    monkeypatch.setattr(settings, "DATA_DIR", empty_data_dir)

    test_engine = create_db_engine("sqlite:///:memory:")
    test_session = sessionmaker(bind=test_engine, autoflush=False)
    seed_from_csv(target_engine=test_engine, session_factory=test_session)
    with test_session() as session:
        assert session.query(SeasonLog).count() == 0


def test_app_starts_without_legacy_files(monkeypatch, tmp_path):
    """App starts cleanly and non-legacy endpoints work when data/*.csv and models/*.pkl are absent."""
    from backend.services import weather as weather_service

    empty_data = tmp_path / "data"
    empty_models = tmp_path / "models"
    empty_data.mkdir()
    empty_models.mkdir()

    monkeypatch.setattr(settings, "DATA_DIR", empty_data)
    monkeypatch.setattr(settings, "MODEL_DIR", empty_models)
    reset_ranker()
    weather_service.clear_cache()

    fake_payload = {
        "latitude": 16.19,
        "longitude": 81.14,
        "timezone": "Asia/Kolkata",
        "current": {
            "time": "2026-11-09T12:00",
            "temperature_2m": 29.0,
            "relative_humidity_2m": 70.0,
            "precipitation": 0.0,
        },
        "daily": {
            "time": ["2026-11-09"],
            "temperature_2m_max": [31.0],
            "temperature_2m_min": [22.0],
            "precipitation_sum": [0.0],
        },
    }

    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return fake_payload

    monkeypatch.setattr(weather_service.httpx, "get", lambda *a, **kw: FakeResp())

    try:
        with TestClient(app) as tc:
            # Legacy recommend returns 503 with clear detail
            rec_resp = tc.post("/api/recommend", json={
                "farmer_id": "F1023",
                "soil_type": "Black",
                "state": "Maharashtra",
                "district": "Nagpur",
                "previous_crop": "Cotton",
                "previous_outcome": "loss",
            })
            assert rec_resp.status_code == 503
            assert "not present" in rec_resp.json()["detail"].lower()

            # Non-legacy endpoints keep working
            meta_resp = tc.get("/api/meta")
            assert meta_resp.status_code == 200
            assert len(meta_resp.json()["live_weather_districts"]) == 26
            assert meta_resp.json()["states"] == {}

            assert tc.get("/api/farmers").status_code == 200
            assert tc.get("/api/farmers").json() == []
            assert tc.get("/api/districts").status_code == 200
            assert tc.get("/api/history/F1001").status_code == 200

            wx_resp = tc.get("/api/live-weather", params={"district": "Krishna"})
            assert wx_resp.status_code == 200
            assert wx_resp.json()["district"] == "Krishna"
    finally:
        reset_ranker()
        weather_service.clear_cache()


def test_reference_points_schema_ddl():
    """Verify ReferencePoint DDL compiles for both SQLite and PostgreSQL dialects (SQLAlchemy 2)."""
    from sqlalchemy.schema import CreateTable
    from sqlalchemy.dialects import postgresql, sqlite
    from backend.db import ReferencePoint

    pg_ddl = str(CreateTable(ReferencePoint.__table__).compile(dialect=postgresql.dialect()))
    assert "CREATE TABLE reference_points" in pg_ddl
    assert "district VARCHAR(64)" in pg_ddl
    assert "lat FLOAT" in pg_ddl

    sqlite_ddl = str(CreateTable(ReferencePoint.__table__).compile(dialect=sqlite.dialect()))
    assert "CREATE TABLE reference_points" in sqlite_ddl
    assert "district VARCHAR(64)" in sqlite_ddl


def test_get_districts_endpoint(client):
    """GET /api/districts returns list of Andhra Pradesh district reference points."""
    response = client.get("/api/districts")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    if len(data) > 0:
        first = data[0]
        assert "district" in first
        assert "lat" in first
        assert "lon" in first
        assert "source" in first
        assert isinstance(first["lat"], float)
        assert isinstance(first["lon"], float)


def test_geo_ap_bounding_box():
    """Verify approximate Andhra Pradesh bounding box check."""
    from backend.geo import is_in_andhra_pradesh, check_ap_bounding_box

    # Inside AP coordinates
    assert is_in_andhra_pradesh(16.5074, 80.6466) is True  # Vijayawada
    assert is_in_andhra_pradesh(13.6355, 79.4199) is True  # Tirupati
    assert check_ap_bounding_box(17.6801, 83.2016) is True  # Visakhapatnam
    assert check_ap_bounding_box(14.6778, 77.6081) is True  # Ananthapuramu

    # Outside AP coordinates
    assert is_in_andhra_pradesh(28.6139, 77.2090) is False  # New Delhi
    assert is_in_andhra_pradesh(19.0760, 72.8777) is False  # Mumbai
    assert check_ap_bounding_box(51.5074, -0.1278) is False  # London


def test_geo_nearest_point():
    """Verify nearest_point helper calculates correct distances and nearest district."""
    from backend.geo import nearest_point, haversine_distance_km

    mock_points = [
        {"district": "NTR", "lat": 16.5074, "lon": 80.6466, "source": "open-meteo"},
        {"district": "Visakhapatnam", "lat": 17.6801, "lon": 83.2016, "source": "open-meteo"},
        {"district": "Tirupati", "lat": 13.6355, "lon": 79.4199, "source": "open-meteo"},
    ]

    # Location very close to Vijayawada
    res = nearest_point(16.51, 80.65, points=mock_points)
    assert res is not None
    assert res["district"] == "NTR"
    assert res["distance_km"] < 10.0

    # Location near Visakhapatnam
    res_vizag = nearest_point(17.70, 83.22, points=mock_points)
    assert res_vizag is not None
    assert res_vizag["district"] == "Visakhapatnam"
    assert res_vizag["distance_km"] < 10.0

    # Test empty candidates
    assert nearest_point(16.0, 80.0, points=[]) is None


def test_ingest_points_mocked_http():
    """Verify python -m backend.ingest points pipeline using mocked Open-Meteo geocoding API."""
    from backend.db import create_db_engine, Base, ReferencePoint
    from backend.ingest import ingest_points, AP_DISTRICTS
    from sqlalchemy.orm import sessionmaker

    test_engine = create_db_engine("sqlite:///:memory:")
    Base.metadata.create_all(test_engine)
    test_session = sessionmaker(bind=test_engine, autoflush=False)

    def mock_geocoding_handler(request: httpx.Request) -> httpx.Response:
        name_param = request.url.params.get("name", "Unknown")
        # Return mock AP response for all districts except one failure test
        if name_param == "FAIL_DISTRICT":
            return httpx.Response(200, json={"results": []})
        return httpx.Response(200, json={
            "results": [{
                "name": name_param,
                "latitude": 16.5,
                "longitude": 80.5,
                "country_code": "IN",
                "admin1": "Andhra Pradesh",
            }]
        })

    transport = httpx.MockTransport(mock_geocoding_handler)
    mock_client = httpx.Client(transport=transport, timeout=5.0)

    with test_session() as session:
        saved, failed = ingest_points(db=session, client=mock_client, verbose=False)
        assert len(saved) == len(AP_DISTRICTS)
        assert len(failed) == 0

        # Verify records in database
        count = session.query(ReferencePoint).count()
        assert count == len(AP_DISTRICTS)
        ntr_pt = session.query(ReferencePoint).filter_by(district="NTR").first()
        assert ntr_pt is not None
        assert ntr_pt.lat == 16.5
        assert ntr_pt.source == "open-meteo"

"""Pytest fixtures and configuration for crop-recommendation-system."""
import atexit
import os
import tempfile
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

# Isolate pytest from developer's local backend/app.db unless DATABASE_URL was explicitly set
if "DATABASE_URL" not in os.environ:
    _tmp_dir = tempfile.TemporaryDirectory(prefix="crop_pytest_", ignore_cleanup_errors=True)

    def _cleanup_db_dir():
        try:
            from backend.db import engine
            engine.dispose()
        except Exception:
            pass
        _tmp_dir.cleanup()

    atexit.register(_cleanup_db_dir)
    os.environ["DATABASE_URL"] = f"sqlite:///{(Path(_tmp_dir.name) / 'test_app.db').as_posix()}"

from backend.main import app
from backend.config import Settings, get_settings


@pytest.fixture(scope="session")
def client():
    """FastAPI TestClient fixture with app lifecycle."""
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def test_settings():
    """Settings instance for test inspections."""
    return get_settings()

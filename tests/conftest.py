from __future__ import annotations

from pathlib import Path
import pytest
from fastapi.testclient import TestClient

from app.db.database import Database
from app.main import create_app


@pytest.fixture()
def temp_db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "test_dropi_intel.db")
    db.initialize()
    return db


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    app = create_app(db_path=tmp_path / "api_test_dropi_intel.db")
    return TestClient(app)

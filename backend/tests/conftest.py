import os
import sys
import tempfile
import unittest.mock
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

_TEST_ROOT = Path(tempfile.gettempdir()) / "posterflow-tests"
_TEST_CONFIG_DIR = _TEST_ROOT / "config"
_TEST_LOGS_DIR = _TEST_CONFIG_DIR / "logs"
_TEST_GDRIVE_DIR = _TEST_ROOT / "posters" / "gdrive"

os.environ.setdefault("CONFIG_DIR", str(_TEST_CONFIG_DIR))
os.environ.setdefault("GDRIVE_DIR", str(_TEST_GDRIVE_DIR))
os.environ.setdefault("LOGS_DIR", str(_TEST_LOGS_DIR))
os.environ.setdefault("LOG_FILE", str(_TEST_LOGS_DIR / "posterflow.log"))
os.environ.setdefault("DATABASE_URL", f"sqlite:///{_TEST_CONFIG_DIR / 'posterflow-test.db'}")
os.environ.setdefault("POSTERFLOW_TESTING", "true")

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from fastapi.testclient import TestClient

from database import Base, get_db

# Import models to register with Base
import models.setting  # noqa: F401
import models.drive  # noqa: F401
import models.poster  # noqa: F401
import models.poster_border  # noqa: F401
import models.poster_override  # noqa: F401
import models.poster_reminder  # noqa: F401
import models.artwork_drive  # noqa: F401
import models.artwork  # noqa: F401
import models.job  # noqa: F401
import models.idarr  # noqa: F401
import models.schedule  # noqa: F401
import models.asset_upload  # noqa: F401
import models.server_poster  # noqa: F401
import models.manual_media  # noqa: F401
import models.workflow  # noqa: F401
import models.tool_profile  # noqa: F401
import models.overlay  # noqa: F401

# Use the same DB URL that app SessionLocal uses so startup/middleware queries
# and dependency-overridden route sessions share one schema.
TEST_DATABASE_URL = os.environ["DATABASE_URL"]

# Bootstrap schema before importing main/app (which triggers startup logic).
# Drop and recreate all tables so a stale on-disk DB never causes column
# mismatch errors when models change between test runs.
_bootstrap_engine = create_engine(
    TEST_DATABASE_URL,
    connect_args={"check_same_thread": False},
)
Base.metadata.drop_all(bind=_bootstrap_engine)
Base.metadata.create_all(bind=_bootstrap_engine)
_bootstrap_engine.dispose()

# Import app after models
from main import app

@pytest.fixture(autouse=True)
def _no_webhook_settle_wait(monkeypatch):
    """A webhook job waits for the media servers to settle before it looks. Tests don't sit that
    out; the test of the wait itself sets it back."""
    monkeypatch.setattr("modules.upload.PLEX_WEBHOOK_SETTLE_SECONDS", 0)


@pytest.fixture(autouse=True)
def _overlay_runs_one_at_a_time(monkeypatch):
    """An Overlays run handles several items at once, so they finish in no set order. Tests take
    them one at a time; the tests of the side-by-side run set the workers themselves."""
    monkeypatch.setattr("services.overlays.server.ServerOverlayEngine.RUN_WORKERS", 1)


@pytest.fixture(autouse=True)
def _idarr_looks_up_one_at_a_time(monkeypatch):
    """An IDarr run asks TMDB about several titles at once, so the asks come in no set order. Tests
    take them one at a time; the tests of the side-by-side run set the workers themselves."""
    monkeypatch.setattr("services.idarr_runner.IdarrRunner.LOOKUP_WORKERS", 1)


@pytest.fixture(autouse=True)
def _run_button_holds_no_workflow():
    """The Run button remembers its last workflow job for as long as the app is up, and job ids repeat from test to test."""
    import api.asset_manager as _asset_manager

    _asset_manager._flow_job = None
    yield
    _asset_manager._flow_job = None


@pytest.fixture(autouse=True)
def _no_stop_left_asked():
    """A job's process forgets its stops when it ends. The tests share one process, and job ids repeat from test to test."""
    from core import job_cancel

    yield
    job_cancel._cancel_requested.clear()


@pytest.fixture(autouse=True)
def _clear_upstream_caches():
    """Upstream response caches are process-wide, so one test's fetch must not answer another's.

    Real runs want the cache; tests each set up their own mocked responses.
    """
    import services.maker_tmdb as _maker_tmdb
    import services.tvdb as _tvdb

    _maker_tmdb._cache.clear()
    _tvdb._seasons_cache.clear()
    yield
    _maker_tmdb._cache.clear()
    _tvdb._seasons_cache.clear()


@pytest.fixture(scope="session")
def test_engine():
    """Create test engine once for all tests"""
    engine = create_engine(
        TEST_DATABASE_URL,
        connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(bind=engine)
    yield engine
    engine.dispose()

@pytest.fixture(scope="function")
def test_db(test_engine):
    """Create a new database session for each test"""
    connection = test_engine.connect()
    transaction = connection.begin()
    
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=connection)
    session = TestingSessionLocal()
    
    yield session
    
    session.close()
    transaction.rollback()
    connection.close()

@pytest.fixture(scope="function")
def client(test_db):
    """Create test client with migrations patched out (tables created by Base.metadata.create_all)"""
    def override_get_db():
        try:
            yield test_db
        finally:
            pass
    
    app.dependency_overrides[get_db] = override_get_db
    
    with unittest.mock.patch("main.run_database_migrations"):
        with TestClient(app) as c:
            yield c
    
    app.dependency_overrides.clear()
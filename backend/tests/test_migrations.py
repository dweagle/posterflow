import json
import re
from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config

import main
from core.config import settings
from database import Base
from services.overlays.config import normalize_config

BACKEND = Path(__file__).resolve().parent.parent


def _overlays_config_after_upgrade(tmp_path, monkeypatch, saved):
    """The overlays_config a database holding `saved` at 0026 has once it is at head."""
    db_path = tmp_path / "posterflow.db"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db_path}")  # env.py takes the database from here
    config = Config(str(BACKEND / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND / "alembic"))
    command.upgrade(config, "0026_poster_border_shape")
    engine = sa.create_engine(f"sqlite:///{db_path}")
    with engine.begin() as conn:
        conn.execute(sa.text("insert into settings (key, value) values ('overlays_config', :value)"), {"value": json.dumps(saved)})
    main.run_database_migrations()
    with engine.connect() as conn:
        value = conn.execute(sa.text("select value from settings where key = 'overlays_config'")).scalar_one()
    engine.dispose()
    return json.loads(value)


def test_migrations_run_with_a_percent_sign_in_the_database_path(tmp_path, monkeypatch):
    """Alembic's config treats % as interpolation; an unescaped path used to fail at startup."""
    config_dir = tmp_path / "50% full"
    config_dir.mkdir()
    db_path = config_dir / "posterflow.db"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db_path}")

    main.run_database_migrations()

    engine = sa.create_engine(f"sqlite:///{db_path}")
    with engine.connect() as conn:
        tables = set(sa.inspect(conn).get_table_names())
        assert conn.execute(sa.text("select version_num from alembic_version")).scalar_one()
    engine.dispose()
    assert set(Base.metadata.tables) <= tables


def test_alembic_env_imports_every_model_module():
    """Autogenerate only sees the tables env.py imports; a missing one shows up as a DROP TABLE."""
    env_source = (BACKEND / "alembic" / "env.py").read_text()
    modules = sorted(p.stem for p in (BACKEND / "models").glob("*.py") if p.stem != "__init__")

    missing = [name for name in modules if not re.search(rf"^from models\.{name} import ", env_source, re.M)]

    assert missing == []


def test_streaming_overlays_saved_with_the_plex_logo_follow_the_server(tmp_path, monkeypatch):
    """The Plex logo was the default: an upgrade moves it to the server's own logo, and only it."""
    saved = {"enabled": True, "types": {
        "streaming": {"enabled": True, "overlays": [
            {"name": "Streaming", "options": {"fallback": "plex", "style": "white"}},
            {"name": "Anime", "options": {"fallback": "jellyfin"}},
            {"name": "Kids", "options": {"fallback": "none"}},
        ]},
        "status": {"enabled": True, "overlays": [{"name": "Status", "options": {"fallback": "plex"}}]},
    }}

    after = _overlays_config_after_upgrade(tmp_path, monkeypatch, saved)

    assert [o["options"] for o in after["types"]["streaming"]["overlays"]] == [
        {"fallback": "server", "style": "white"}, {"fallback": "jellyfin"}, {"fallback": "none"}]
    assert after["types"]["status"] == saved["types"]["status"]
    assert after["enabled"] is True


def test_streaming_settings_saved_before_overlays_were_named_follow_the_server(tmp_path, monkeypatch):
    saved = {"enabled": True, "types": {"streaming": {"enabled": True, "options": {"fallback": "plex"}}}}

    after = _overlays_config_after_upgrade(tmp_path, monkeypatch, saved)

    assert [o["options"]["fallback"] for o in normalize_config(after)["types"]["streaming"]["overlays"]] == ["server"]

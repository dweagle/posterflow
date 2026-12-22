import json
import re
from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config

import main
from core.config import settings
from core.job_table import HOOK_LABELS, JOBS, LOG_TYPES, NOTIFICATION_FEATURES, SCHEDULE_TYPES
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


def _database_at(revision, tmp_path, monkeypatch):
    """An engine on a database at `revision`, with its logs folder beside it."""
    db_path = tmp_path / "posterflow.db"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db_path}")
    monkeypatch.setattr(settings, "log_file", str(tmp_path / "logs" / "posterflow.log"))
    config = Config(str(BACKEND / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND / "alembic"))
    command.upgrade(config, revision)
    return sa.create_engine(f"sqlite:///{db_path}")


def _database_before_one_name_per_job(tmp_path, monkeypatch):
    """An engine on a database from before each job had one name."""
    return _database_at("0027_streaming_server_logo", tmp_path, monkeypatch)


def _save_settings(engine, saved):
    with engine.begin() as conn:
        for key, value in saved.items():
            conn.execute(sa.text("insert into settings (key, value) values (:key, :value)"), {"key": key, "value": value if isinstance(value, str) else json.dumps(value)})


def _settings_after_upgrade(engine):
    main.run_database_migrations()
    with engine.connect() as conn:
        after = dict(conn.execute(sa.text("select key, value from settings")).fetchall())
    engine.dispose()
    return after


def test_runs_saved_under_a_title_move_to_the_jobs_name(tmp_path, monkeypatch):
    engine = _database_before_one_name_per_job(tmp_path, monkeypatch)
    titles = ["Poster Workflow", "Poster Renamer", "Border Replacer", "Overlays", "Tools", "Unmatched Detection", "Match Report",
              "Plex Upload", "Plex Upload Single", "Plex Upload Webhook", "idarr"]
    with engine.begin() as conn:
        for title in titles:
            conn.execute(sa.text("insert into jobs (job_type, status) values (:job_type, 'completed')"), {"job_type": title})

    main.run_database_migrations()

    with engine.connect() as conn:
        runs = conn.execute(sa.text("select job_type, target from jobs order by id")).fetchall()
    engine.dispose()
    assert [run[0] for run in runs] == ["workflow", "asset_renamer", "border_replacer", "overlays", "tools", "unmatched_assets", "match_report",
                                       "asset_upload", "asset_upload_single", "asset_upload_webhook", "idarr"]
    assert {run[0] for run in runs} <= {name for job in JOBS for name in job.saved_as}
    assert {run[1] for run in runs} == {None}


def test_a_sync_run_saved_under_a_title_keeps_what_it_ran_on(tmp_path, monkeypatch):
    engine = _database_before_one_name_per_job(tmp_path, monkeypatch)
    titles = {
        "Sync: My Drive": ("sync_one", "My Drive"),
        "gdrive_sync:My Drive": ("sync_one", "My Drive"),
        "gdrive_sync": ("sync_one", None),
        "Sync All (3 drives)": ("sync_all", "all 3 drives"),
        "Sync All (1 drives)": ("sync_all", "all drives"),
        "Sync All": ("sync_all", None),
        "Sync Group (Community)": ("sync_all", "all Community drives"),
        "Artwork Sync: My Art": ("artwork_sync", "My Art"),
        "Artwork Sync All (2 drives)": ("artwork_sync", "all 2 drives"),
        "Artwork Sync All": ("artwork_sync", None),
        # a drive can be named like a title
        "Sync: Sync All": ("sync_one", "Sync All"),
    }
    with engine.begin() as conn:
        for title in titles:
            conn.execute(sa.text("insert into jobs (job_type, status) values (:job_type, 'completed')"), {"job_type": title})

    main.run_database_migrations()

    with engine.connect() as conn:
        runs = [tuple(row) for row in conn.execute(sa.text("select job_type, target from jobs order by id"))]
    engine.dispose()
    assert runs == list(titles.values())
    assert {run[0] for run in runs} <= {name for job in JOBS for name in job.saved_as}


def test_schedules_script_hooks_and_notification_choices_move_to_the_jobs_name(tmp_path, monkeypatch):
    engine = _database_before_one_name_per_job(tmp_path, monkeypatch)
    workflow_hook = {"enabled": True, "script": "after.sh"}
    unmatched_hook = {"enabled": False, "script": "report.sh"}
    renamer_hook = {"enabled": True, "script": "renamed.sh"}
    sync_hook = {"enabled": False, "script": ""}
    upload_choice = {"enabled": True, "events": ["error"]}
    renamer_choice = {"enabled": False}
    sync_choice = {"enabled": True}
    with engine.begin() as conn:
        for name in ("sync", "poster_workflow", "poster_renamer", "idarr"):
            conn.execute(sa.text("insert into schedules (job_type, name, schedule_type) values (:job_type, :job_type, 'daily')"), {"job_type": name})
    _save_settings(engine, {
        "post_job_hooks": {"sync_all": sync_hook, "poster_workflow": workflow_hook, "unmatched": unmatched_hook, "poster_renamer": renamer_hook},
        "discord_notifications_features": {"plex_upload": upload_choice, "sync": sync_choice, "poster_renamer": renamer_choice},
        "apprise_notifications_features": {"poster_renamer": renamer_choice, "plex_upload": upload_choice},
    })

    after = _settings_after_upgrade(engine)

    with engine.connect() as conn:
        schedules = [row[0] for row in conn.execute(sa.text("select job_type from schedules order by id"))]
    engine.dispose()
    assert schedules == ["gdrive_sync", "workflow", "asset_renamer", "idarr"]
    assert set(schedules) <= set(SCHEDULE_TYPES)
    hooks = json.loads(after["post_job_hooks"])
    assert hooks == {"sync_all": sync_hook, "workflow": workflow_hook, "unmatched_assets": unmatched_hook, "asset_renamer": renamer_hook}
    assert set(hooks) <= set(HOOK_LABELS)
    discord = json.loads(after["discord_notifications_features"])
    assert discord == {"asset_upload": upload_choice, "sync": sync_choice, "asset_renamer": renamer_choice}
    assert json.loads(after["apprise_notifications_features"]) == {"asset_renamer": renamer_choice, "asset_upload": upload_choice}
    assert set(discord) <= set(NOTIFICATION_FEATURES)


def test_the_schedulers_saved_timers_are_cleared(tmp_path, monkeypatch):
    engine = _database_before_one_name_per_job(tmp_path, monkeypatch)
    with engine.begin() as conn:
        conn.execute(sa.text("create table apscheduler_jobs (id varchar(191) primary key, next_run_time float, job_state blob not null)"))
        conn.execute(sa.text("insert into apscheduler_jobs (id, next_run_time, job_state) values ('schedule_1', 1.0, x'00')"))

    main.run_database_migrations()

    with engine.connect() as conn:
        assert conn.execute(sa.text("select count(*) from apscheduler_jobs")).scalar() == 0
    engine.dispose()


def test_a_script_hook_already_saved_under_the_new_name_is_kept(tmp_path, monkeypatch):
    engine = _database_before_one_name_per_job(tmp_path, monkeypatch)
    _save_settings(engine, {"post_job_hooks": {"unmatched": {"enabled": False, "script": "old.sh"}, "unmatched_assets": {"enabled": True, "script": "new.sh"}}})

    after = _settings_after_upgrade(engine)

    assert json.loads(after["post_job_hooks"]) == {"unmatched_assets": {"enabled": True, "script": "new.sh"}}


def test_upload_and_renamer_settings_move_to_the_new_names(tmp_path, monkeypatch):
    engine = _database_before_one_name_per_job(tmp_path, monkeypatch)
    overlays = {"enabled": True, "prune_plex_uploads": True}
    _save_settings(engine, {
        "plex_upload_stats": {"uploaded": 4},
        "plex_upload_artwork": "true",
        "plex_upload_instance_library_map": {"Radarr": ["Movies"]},
        "poster_renamer_stats": {"renamed": 2},
        "poster_renamer_last_output": "done",
        # the renamer's older library pick gives way to the one the Asset Manager saves
        "poster_renamer_libraries": ["Movies"],
        "asset_renamer_libraries": ["Movies", "TV"],
        "overlays_config": overlays,
        "plex_url": "http://plex",
    })

    after = _settings_after_upgrade(engine)

    assert {key for key in after if key.startswith(("plex_upload", "poster_renamer"))} == set()
    assert json.loads(after["asset_upload_stats"]) == {"uploaded": 4}
    assert after["asset_upload_artwork"] == "true"
    assert json.loads(after["asset_upload_instance_library_map"]) == {"Radarr": ["Movies"]}
    assert json.loads(after["asset_renamer_stats"]) == {"renamed": 2}
    assert after["asset_renamer_last_output"] == "done"
    assert json.loads(after["asset_renamer_libraries"]) == ["Movies", "TV"]
    assert json.loads(after["overlays_config"]) == overlays
    assert after["plex_url"] == "http://plex"


def test_a_setting_already_saved_under_the_new_name_is_kept(tmp_path, monkeypatch):
    engine = _database_before_one_name_per_job(tmp_path, monkeypatch)
    _save_settings(engine, {"plex_upload_artwork": "false", "asset_upload_artwork": "true"})

    after = _settings_after_upgrade(engine)

    assert {key: value for key, value in after.items() if key.endswith("_artwork")} == {"asset_upload_artwork": "true"}


def test_a_renamer_library_pick_saved_only_under_the_old_name_is_kept(tmp_path, monkeypatch):
    engine = _database_before_one_name_per_job(tmp_path, monkeypatch)
    _save_settings(engine, {"poster_renamer_libraries": ["Plex:1", "Plex:2"]})

    after = _settings_after_upgrade(engine)

    assert {key: json.loads(value) for key, value in after.items() if key.endswith("_renamer_libraries")} == {"asset_renamer_libraries": ["Plex:1", "Plex:2"]}


def test_workflows_and_the_sidebar_keep_their_upload_entry(tmp_path, monkeypatch):
    engine = _database_before_one_name_per_job(tmp_path, monkeypatch)
    steps = {"sync": {"enabled": True, "stop_on_error": False}, "plex_upload": {"enabled": True, "stop_on_error": True}, "rename": {"enabled": False}}
    moved = {"sync": steps["sync"], "asset_upload": steps["plex_upload"], "rename": steps["rename"]}
    sidebar = [{"id": "dashboard", "visible": True, "order": 0}, {"id": "plex-upload", "visible": False, "order": 1}, {"id": "logs", "visible": True, "order": 2},
               {"id": "poster-search", "visible": True, "order": 3}, {"id": "poster-manager", "visible": False, "order": 4}]
    with engine.begin() as conn:
        for name in ("Nightly", "Weekend"):
            conn.execute(sa.text("insert into workflows (name, config, is_default) values (:name, :config, 0)"), {"name": name, "config": json.dumps(steps)})
    _save_settings(engine, {"poster_flow_config": steps, "sidebar_config": sidebar})

    after = _settings_after_upgrade(engine)

    with engine.connect() as conn:
        workflows = [json.loads(row[0]) for row in conn.execute(sa.text("select config from workflows where name in ('Nightly', 'Weekend')"))]
    engine.dispose()
    assert workflows == [moved, moved]
    assert list(workflows[0]) == ["sync", "asset_upload", "rename"]
    assert "poster_flow_config" not in after  # the single flow setting is dropped by a later migration
    assert json.loads(after["sidebar_config"]) == [sidebar[0], {"id": "asset-upload", "visible": False, "order": 1}, sidebar[2],
                                                   {"id": "asset-search", "visible": True, "order": 3}, {"id": "asset-manager", "visible": False, "order": 4}]


def test_upload_records_move_to_the_new_table(tmp_path, monkeypatch):
    engine = _database_before_one_name_per_job(tmp_path, monkeypatch)
    with engine.begin() as conn:
        for path in ("/posters/a.jpg", "/posters/b.jpg"):
            conn.execute(sa.text("insert into plex_upload_records (file_path, file_hash) values (:path, 'abc')"), {"path": path})

    main.run_database_migrations()

    with engine.connect() as conn:
        tables = set(sa.inspect(conn).get_table_names())
        indexes = {index["name"]: (index["column_names"], bool(index["unique"])) for index in sa.inspect(conn).get_indexes("asset_upload_records")}
        records = [tuple(row) for row in conn.execute(sa.text("select file_path, file_hash from asset_upload_records order by id"))]
    engine.dispose()
    assert "plex_upload_records" not in tables
    assert records == [("/posters/a.jpg", "abc"), ("/posters/b.jpg", "abc")]
    assert indexes == {"ix_asset_upload_records_id": (["id"], False), "ix_asset_upload_records_file_path": (["file_path"], True)}


def test_job_logs_move_to_the_new_folders(tmp_path, monkeypatch):
    engine = _database_before_one_name_per_job(tmp_path, monkeypatch)
    engine.dispose()
    logs = tmp_path / "logs"
    for folder, files in (("plex_upload", ("plex_upload.log", "plex_upload.1.log")), ("poster_renamer", ("poster_renamer.log",)), ("workflow", ("workflow.log",))):
        (logs / folder).mkdir(parents=True)
        for name in files:
            (logs / folder / name).write_text(name)

    main.run_database_migrations()

    found = sorted(path.relative_to(logs).as_posix() for path in logs.rglob("*.log"))
    assert found == ["asset_renamer/asset_renamer.log", "asset_upload/asset_upload.1.log", "asset_upload/asset_upload.log", "workflow/workflow.log"]
    assert (logs / "asset_upload" / "asset_upload.1.log").read_text() == "plex_upload.1.log"
    assert not (logs / "plex_upload").exists() and not (logs / "poster_renamer").exists()
    assert {path.name for path in logs.iterdir()} <= set(LOG_TYPES)


def test_job_logs_already_in_the_new_folder_are_left_alone(tmp_path, monkeypatch):
    engine = _database_before_one_name_per_job(tmp_path, monkeypatch)
    engine.dispose()
    logs = tmp_path / "logs"
    for folder in ("plex_upload", "asset_upload"):
        (logs / folder).mkdir(parents=True)
        (logs / folder / f"{folder}.log").write_text(folder)

    main.run_database_migrations()

    assert (logs / "plex_upload" / "plex_upload.log").read_text() == "plex_upload"
    assert (logs / "asset_upload" / "asset_upload.log").read_text() == "asset_upload"


def _database_before_one_name_per_title_kind(tmp_path, monkeypatch):
    """An engine on a database from before the app named a show as the media server does."""
    return _database_at("0028_one_name_per_job", tmp_path, monkeypatch)


def _save_idarr_record(conn, key, asset_type, title, payload=None):
    conn.execute(
        sa.text("insert into idarr_asset_cache (asset_key, title, asset_type, matched, payload_json) values (:key, :title, :type, 1, :payload)"),
        {"key": key, "title": title, "type": asset_type, "payload": json.dumps(payload) if payload is not None else None},
    )


def test_idarr_records_saved_under_its_old_name_for_a_show_move_to_the_servers(tmp_path, monkeypatch):
    engine = _database_before_one_name_per_title_kind(tmp_path, monkeypatch)
    payload = {"type": "tv_series", "title": "Andor", "source_filenames": ["Andor tv_series.jpg"], "candidate_results": [{"media_type": "show"}]}
    with engine.begin() as conn:
        _save_idarr_record(conn, "tv_series::tmdb=83867::scope=t0_demo", "tv_series", "Andor", payload)
        _save_idarr_record(conn, "tv_series::andor::2022", "tv_series", "Andor")
        _save_idarr_record(conn, "movie::tmdb=603", "movie", "The Matrix", {"type": "movie"})
        conn.execute(sa.text("insert into idarr_pending_matches (asset_key, title, asset_type) values ('tv_series::lost::2004::conflict=abc', 'Lost', 'tv_series')"))

    main.run_database_migrations()

    with engine.connect() as conn:
        records = conn.execute(sa.text("select asset_key, asset_type, payload_json from idarr_asset_cache order by asset_key")).fetchall()
        pending = conn.execute(sa.text("select asset_key, asset_type from idarr_pending_matches")).fetchall()
    engine.dispose()
    assert [(key, asset_type, saved and json.loads(saved)) for key, asset_type, saved in records] == [
        ("movie::tmdb=603", "movie", {"type": "movie"}),
        ("show::andor::2022", "show", None),
        ("show::tmdb=83867::scope=t0_demo", "show", {**payload, "type": "show"}),
    ]
    assert [tuple(row) for row in pending] == [("show::lost::2004::conflict=abc", "show")]


def test_an_idarr_record_already_under_the_new_key_gives_way_to_the_renamed_one(tmp_path, monkeypatch):
    engine = _database_before_one_name_per_title_kind(tmp_path, monkeypatch)
    with engine.begin() as conn:
        _save_idarr_record(conn, "show::tmdb=1", "show", "Stale")
        _save_idarr_record(conn, "tv_series::tmdb=1", "tv_series", "Kept")

    main.run_database_migrations()

    with engine.connect() as conn:
        records = conn.execute(sa.text("select asset_key, asset_type, title from idarr_asset_cache")).fetchall()
    engine.dispose()
    assert [tuple(row) for row in records] == [("show::tmdb=1", "show", "Kept")]


def test_idarrs_ignore_list_and_run_history_move_to_the_servers_name_for_a_show(tmp_path, monkeypatch):
    engine = _database_before_one_name_per_title_kind(tmp_path, monkeypatch)
    movie = {"asset_key": "movie::heat::1995", "title": "Heat", "year": 1995, "type": "movie"}
    show = {"asset_key": "tv_series::ghoststories::2000", "alias_keys": ["tv_series::tmdb=35466"], "title": "Ghost Stories", "year": 2000, "type": "tv_series"}
    untouched = {
        "maker_tools_idarr_config": {"source_dir": "/posters/tv_series"},
        "maker_tools_idarr_last_dir": "/posters/tv_series",
        "asset_renamer_last_output": {"type": "tv_series"},
    }
    _save_settings(engine, {"maker_tools_idarr_ignored_titles": [movie, show], **untouched})
    run = {
        "stats": {"by_type": {"tv_series": 2}, "by_key": {"tv_series::tmdb=5": 1}},
        "details": {"enriched_items": [{"type": "tv_series", "asset_key": "tv_series::tmdb=5", "filename": "tv_series.jpg"}]},
        "warnings": ["tv_series::tmdb=5", "no tv_series found"],
    }
    with engine.begin() as conn:
        conn.execute(
            sa.text("insert into idarr_runs (success, unmatched_count, stats_json, details_json, warnings_json) values (1, 0, :stats, :details, :warnings)"),
            {name: json.dumps(saved) for name, saved in run.items()},
        )

    main.run_database_migrations()

    with engine.connect() as conn:
        after = dict(conn.execute(sa.text("select key, value from settings")).fetchall())
        stats, details, warnings = conn.execute(sa.text("select stats_json, details_json, warnings_json from idarr_runs")).one()
    engine.dispose()
    assert json.loads(after["maker_tools_idarr_ignored_titles"]) == [
        movie, {**show, "asset_key": "show::ghoststories::2000", "alias_keys": ["show::tmdb=35466"], "type": "show"}]
    assert {key: after[key] for key in untouched} == {key: value if isinstance(value, str) else json.dumps(value) for key, value in untouched.items()}
    assert json.loads(stats) == {"by_type": {"show": 2}, "by_key": {"show::tmdb=5": 1}}
    assert json.loads(details) == {"enriched_items": [{"type": "show", "asset_key": "show::tmdb=5", "filename": "tv_series.jpg"}]}
    assert json.loads(warnings) == ["show::tmdb=5", "no tv_series found"]


def _unmatched_result(group):
    """An unmatched result as it is saved, with shows under `group`. One library is itself named "series"."""
    counts = {"total": 2, "unmatched": 1}
    return {
        "summary": {"movies": counts, group: counts, "seasons": counts, "by_library": {"series": {"movies": counts, group: counts}}},
        "unmatched": {"movies": [], group: [{"title": "series", "year": 2020}], "collections": []},
    }


def test_saved_results_keep_shows_under_the_new_group_name(tmp_path, monkeypatch):
    engine = _database_before_one_name_per_title_kind(tmp_path, monkeypatch)
    stats = {"total_matched": 3, "movies": 1, "series": 2, "collections": 0, "artwork_by_media": {"movies": 0, "series": 4}, "style_counts": {"series": 1}}
    _save_settings(engine, {
        "poster_unmatched_stats": _unmatched_result("series"),
        "artwork_unmatched_stats": {"logo": _unmatched_result("series"), "card": _unmatched_result("series")},
        "asset_renamer_stats": stats,
        "asset_renamer_last_output": {"movies": [], "series": [{"title": "Andor"}], "collections": []},
        "overlays_config": {"rules": [{"field": "finale", "value": "series"}]},
    })

    after = {key: json.loads(value) for key, value in _settings_after_upgrade(engine).items()}

    assert after["poster_unmatched_stats"] == _unmatched_result("shows")
    assert after["artwork_unmatched_stats"] == {"logo": _unmatched_result("shows"), "card": _unmatched_result("shows")}
    assert after["asset_renamer_stats"] == {**{key: value for key, value in stats.items() if key != "series"}, "shows": 2,
                                            "artwork_by_media": {"movies": 0, "shows": 4}}
    assert list(after["asset_renamer_stats"])[:4] == ["total_matched", "movies", "shows", "collections"]
    assert after["asset_renamer_last_output"] == {"movies": [], "shows": [{"title": "Andor"}], "collections": []}
    assert after["overlays_config"] == {"rules": [{"field": "finale", "value": "series"}]}


def test_a_result_saved_under_both_group_names_is_left_alone(tmp_path, monkeypatch):
    engine = _database_before_one_name_per_title_kind(tmp_path, monkeypatch)
    both = {"movies": [], "series": [{"title": "Old"}], "shows": [{"title": "New"}], "collections": []}
    _save_settings(engine, {"asset_renamer_last_output": both})

    assert json.loads(_settings_after_upgrade(engine)["asset_renamer_last_output"]) == both


def test_the_ignore_list_and_manual_entries_name_a_show_as_the_server_does(tmp_path, monkeypatch):
    engine = _database_before_one_name_per_title_kind(tmp_path, monkeypatch)
    movie = {"media_type": "movie", "title": "series", "year": 1995, "tmdb_id": 949}
    show = {"media_type": "series", "title": "Andor", "year": 2022, "tvdb_id": 393189}
    _save_settings(engine, {"unmatched_ignore_items": [movie, show], "plex_webhook_dedupe_cache": {"_|sonarr|Download|series|id|tvdb-1|2": {"media": "series", "ts": 1}}})
    with engine.begin() as conn:
        for title, media_type in (("Heat", "movie"), ("Andor", "series")):
            conn.execute(sa.text("insert into manual_media_entries (title, media_type) values (:title, :media_type)"), {"title": title, "media_type": media_type})

    main.run_database_migrations()

    with engine.connect() as conn:
        after = dict(conn.execute(sa.text("select key, value from settings")).fetchall())
        entries = conn.execute(sa.text("select title, media_type from manual_media_entries order by id")).fetchall()
    engine.dispose()
    assert json.loads(after["unmatched_ignore_items"]) == [movie, {**show, "media_type": "show"}]
    assert "plex_webhook_dedupe_cache" not in after
    assert [tuple(row) for row in entries] == [("Heat", "movie"), ("Andor", "show")]


def test_saved_tmdb_answers_for_collections_are_dropped_so_they_are_asked_for_again(tmp_path, monkeypatch):
    engine = _database_at("0029_one_name_per_title_kind", tmp_path, monkeypatch)
    _save_settings(engine, {
        "poster_collection_tmdb_cache": {"munaiyixilie": {"tmdb_id": 221544, "poster_url": None, "asked": "zh-CN", "name": "The Mummy (Universal) Collection"}},
        "tmdb_api_key": "kept",
    })

    assert _settings_after_upgrade(engine) == {"tmdb_api_key": "kept"}


def test_the_single_flow_setting_from_before_workflows_is_dropped_and_saved_workflows_stay(tmp_path, monkeypatch):
    engine = _database_at("0033_job_result", tmp_path, monkeypatch)
    steps = {"sync_drives": {"enabled": True, "stop_on_error": True}}
    with engine.begin() as conn:
        conn.execute(sa.text("delete from workflows"))
        conn.execute(sa.text("insert into workflows (name, config, is_default) values ('Nightly', :config, 1)"), {"config": json.dumps(steps)})
    _save_settings(engine, {"poster_flow_config": steps, "tmdb_api_key": "kept"})

    assert _settings_after_upgrade(engine) == {"tmdb_api_key": "kept"}
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'posterflow.db'}")
    with engine.connect() as conn:
        assert [(name, json.loads(config)) for name, config in conn.execute(sa.text("select name, config from workflows"))] == [("Nightly", steps)]
    engine.dispose()


def test_badge_records_keep_their_place_and_gain_the_day_of_the_last_frame_ask(tmp_path, monkeypatch):
    db_path = tmp_path / "posterflow.db"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db_path}")
    config = Config(str(BACKEND / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND / "alembic"))
    command.upgrade(config, "0030_collection_lookups_start_again")
    engine = sa.create_engine(f"sqlite:///{db_path}")
    with engine.begin() as conn:
        conn.execute(sa.text("insert into overlay_items (instance, item_id, source_path) values ('srv', '201', 'server:media://5/thumb1.jpg')"))

    main.run_database_migrations()

    with engine.connect() as conn:
        rows = conn.execute(sa.text("select instance, item_id, source_path, frame_asked from overlay_items")).all()
    engine.dispose()
    assert rows == [("srv", "201", "server:media://5/thumb1.jpg", None)]

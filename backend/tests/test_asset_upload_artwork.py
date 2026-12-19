"""Artwork Plex upload: isolation from posters, discovery, and subtype upload + dedupe."""

from pathlib import Path

from models.setting import Setting
from services.asset_upload import AssetUploadService, artwork_summary_lines
from asset_upload_fakes import reset_wrap_calls, uploads, wrap_item
from util.media_server.types import MediaServerItem


class _FakeArtItem:
    class _FakeServer:
        def __init__(self, mid):
            self.machineIdentifier = mid

    def __init__(self, item_type="movie", title="Inception", year=2010, rating_key="123"):
        self.type = item_type
        self.title = title
        self.year = year
        self.librarySectionTitle = "Movies"
        self.librarySectionID = 1
        self._server = self._FakeServer("srv1")
        self.ratingKey = rating_key


def _svc(db):
    return AssetUploadService(db, upload_delay_ms=0)


def _item_folder(tmp_path, *, poster=False, logo=False, background=False, squareart=False):
    d = tmp_path / "Inception (2010) {tmdb-27205}"
    d.mkdir()
    if poster:
        (d / "poster.jpg").write_bytes(b"p")
    if logo:
        (d / "logo.png").write_bytes(b"l")
    if background:
        (d / "background.jpg").write_bytes(b"b")
    if squareart:
        (d / "square.jpg").write_bytes(b"s")
    return d


# ── isolation: poster discovery must ignore artwork ──────────────────────────

def test_discover_local_assets_skips_artwork(test_db, tmp_path):
    _item_folder(tmp_path, poster=True, logo=True, background=True, squareart=True)
    assets = _svc(test_db)._discover_local_assets(tmp_path)
    assert [Path(a["path"]).name for a in assets] == ["poster.jpg"]


def test_discover_local_assets_flat_skips_artwork(test_db, tmp_path):
    (tmp_path / "Inception (2010) {tmdb-27205}.jpg").write_bytes(b"p")
    (tmp_path / "Inception (2010) {tmdb-27205}-logo.png").write_bytes(b"l")
    assets = _svc(test_db)._discover_local_assets(tmp_path)
    assert [Path(a["path"]).name for a in assets] == ["Inception (2010) {tmdb-27205}.jpg"]


# ── artwork discovery ────────────────────────────────────────────────────────

def test_discover_local_artwork_nested(test_db, tmp_path):
    _item_folder(tmp_path, poster=True, logo=True, background=True)
    arts = _svc(test_db)._discover_local_artwork(tmp_path)
    by = {a["artwork_type"]: a for a in arts}
    assert set(by) == {"logo", "background"}
    assert by["logo"]["folder_year"] == 2010
    assert by["logo"]["media_key"]  # normalized, non-empty


def test_discover_local_artwork_flat(test_db, tmp_path):
    (tmp_path / "Inception (2010) {tmdb-27205}.jpg").write_bytes(b"p")
    (tmp_path / "Inception (2010) {tmdb-27205}-logo.png").write_bytes(b"l")
    (tmp_path / "Inception (2010) {tmdb-27205}-square.jpg").write_bytes(b"s")
    arts = _svc(test_db)._discover_local_artwork(tmp_path)
    by = {a["artwork_type"]: a for a in arts}
    assert set(by) == {"logo", "squareart"}
    assert by["logo"]["folder_year"] == 2010


# ── toggle ───────────────────────────────────────────────────────────────────

def test_artwork_upload_toggle(test_db):
    svc = _svc(test_db)
    assert svc._is_artwork_upload_enabled() is False
    test_db.add(Setting(key="asset_upload_artwork", value="true"))
    test_db.commit()
    assert svc._is_artwork_upload_enabled() is True


# ── upload + dedupe ──────────────────────────────────────────────────────────

def _prep_matching(svc, idx, wrapped, monkeypatch):
    def fake_resolve(index_map, media_key, id_keys, folder_year, folder_name=None):
        return [wrapped] if index_map is idx["movies"] else []
    monkeypatch.setattr(svc, "_resolve_index_candidates", fake_resolve)
    monkeypatch.setattr(svc, "_dedupe_plex_items", lambda items: list(items))


def test_upload_artwork_logo_and_dedupes(test_db, tmp_path, monkeypatch):
    svc = _svc(test_db)
    reset_wrap_calls()
    item = _FakeArtItem()
    wrapped = wrap_item(item)
    idx = {"movies": {}, "shows": {}, "collections": {}}
    _prep_matching(svc, idx, wrapped, monkeypatch)

    d = _item_folder(tmp_path, logo=True)
    asset = {
        "path": str(d / "logo.png"), "media_key": "inception", "display_name": "Inception",
        "asset_type": "main", "season_number": None, "folder_year": 2010, "artwork_type": "logo",
    }
    outcome = svc._upload_artwork_asset(asset, idx, dry_run=False)
    assert outcome.matched and outcome.uploaded == 1
    assert uploads("123") == [("123", "clearLogos", b"l")]

    # Second run (cache cleared → reads persisted record) must skip.
    svc.invalidate_record_cache()
    outcome2 = svc._upload_artwork_asset(asset, idx, dry_run=False)
    assert outcome2.uploaded == 0
    assert uploads("123") == [("123", "clearLogos", b"l")]  # not re-uploaded


def test_upload_artwork_background_uses_uploadart(test_db, tmp_path, monkeypatch):
    svc = _svc(test_db)
    reset_wrap_calls()
    item = _FakeArtItem()
    wrapped = wrap_item(item)
    idx = {"movies": {}, "shows": {}, "collections": {}}
    _prep_matching(svc, idx, wrapped, monkeypatch)

    d = _item_folder(tmp_path, background=True)
    asset = {
        "path": str(d / "background.jpg"), "media_key": "inception", "display_name": "Inception",
        "asset_type": "main", "season_number": None, "folder_year": 2010, "artwork_type": "background",
    }
    outcome = svc._upload_artwork_asset(asset, idx, dry_run=False)
    assert outcome.uploaded == 1 and outcome.matched
    assert uploads("123") == [("123", "arts", b"b")]


def _stub_single_upload(svc, tmp_path, monkeypatch, *, artwork):
    monkeypatch.setattr(svc, "_prepare_upload_context", lambda: (None, tmp_path, {"movies": {}, "shows": {}, "collections": {}}, [{"instance": "x"}]))
    monkeypatch.setattr(svc, "_get_local_assets", lambda dest, **k: [{"asset_type": "main", "path": "p.jpg", "media_key": "inception", "folder_year": 2010, "season_number": None}])
    monkeypatch.setattr(svc, "_get_local_artwork", lambda dest, **k: list(artwork))
    monkeypatch.setattr(svc, "_select_local_assets_for_target", lambda assets, **k: assets)
    monkeypatch.setattr(svc, "_get_arr_availability_index", lambda **k: {})
    monkeypatch.setattr(svc, "_process_assets_for_upload", lambda **k: None)
    monkeypatch.setattr(svc, "_persist_upload_cache", lambda: None)


def test_run_single_upload_processes_artwork_when_enabled(test_db, tmp_path, monkeypatch):
    svc = _svc(test_db)
    art = {"path": "logo.png", "media_key": "inception", "artwork_type": "logo", "asset_type": "main", "folder_year": 2010, "season_number": None, "display_name": "Inception"}
    _stub_single_upload(svc, tmp_path, monkeypatch, artwork=[art])
    calls = []
    monkeypatch.setattr(svc, "_process_artwork_for_upload", lambda **k: calls.append(k))

    result = svc.run_single_upload(media_type="movie", title="Inception", year=2010, include_artwork=True)
    assert result["success"]
    assert len(calls) == 1
    assert calls[0]["artwork_assets"] == [art]
    assert "arr_availability" in calls[0]   # else undownloaded items read as match failures


def test_run_single_upload_skips_artwork_when_disabled(test_db, tmp_path, monkeypatch):
    svc = _svc(test_db)
    got_artwork = []
    _stub_single_upload(svc, tmp_path, monkeypatch, artwork=[])
    monkeypatch.setattr(svc, "_get_local_artwork", lambda dest, **k: got_artwork.append(True) or [])
    calls = []
    monkeypatch.setattr(svc, "_process_artwork_for_upload", lambda **k: calls.append(k))

    result = svc.run_single_upload(media_type="movie", title="Inception", year=2010, include_artwork=False)
    assert result["success"]
    assert calls == []
    assert got_artwork == []  # artwork discovery skipped entirely when disabled


def _stub_cache_gate(svc, tmp_path, monkeypatch):
    poster = {"asset_type": "main", "path": "p.jpg", "media_key": "inception", "folder_year": 2010, "season_number": None}
    art = {"asset_type": "main", "path": "logo.png", "media_key": "inception", "artwork_type": "logo", "folder_year": 2010, "season_number": None, "display_name": "Inception"}
    monkeypatch.setattr(svc, "_prepare_upload_context", lambda: (None, tmp_path, {"movies": {}, "shows": {}, "collections": {}}, [{"instance": "x"}]))
    monkeypatch.setattr(svc, "_get_local_assets", lambda dest, **k: [poster])
    monkeypatch.setattr(svc, "_get_local_artwork", lambda dest, **k: [art])
    monkeypatch.setattr(svc, "_select_local_assets_for_target", lambda assets, **k: assets)
    monkeypatch.setattr(svc, "_get_arr_availability_index", lambda **k: {})


def test_cache_gate_not_cached_when_artwork_pending(test_db, tmp_path, monkeypatch):
    svc = _svc(test_db)
    _stub_cache_gate(svc, tmp_path, monkeypatch)
    # Poster cached, artwork not.
    monkeypatch.setattr(svc, "_is_asset_fully_cached_for_targets", lambda asset, **k: True)
    monkeypatch.setattr(svc, "_is_artwork_cached_for_targets", lambda asset, **k: False)

    assert svc.is_single_target_fully_cached(media_type="movie", title="Inception", year=2010, include_artwork=False) is True
    assert svc.is_single_target_fully_cached(media_type="movie", title="Inception", year=2010, include_artwork=True) is False


def test_cache_gate_cached_when_artwork_present(test_db, tmp_path, monkeypatch):
    svc = _svc(test_db)
    _stub_cache_gate(svc, tmp_path, monkeypatch)
    # Everything cached.
    monkeypatch.setattr(svc, "_is_asset_fully_cached_for_targets", lambda asset, **k: True)
    monkeypatch.setattr(svc, "_is_artwork_cached_for_targets", lambda asset, **k: True)

    assert svc.is_single_target_fully_cached(media_type="movie", title="Inception", year=2010, include_artwork=True) is True


def test_cache_gate_checks_artwork_by_its_own_record(test_db, tmp_path, monkeypatch):
    """Artwork is current once its own record covers the item; the poster's badge and lock are never asked."""
    svc = _svc(test_db)
    reset_wrap_calls()
    wrapped = wrap_item(_FakeArtItem())
    idx = {"movies": {}, "shows": {}, "collections": {}}
    _prep_matching(svc, idx, wrapped, monkeypatch)
    asked = []
    monkeypatch.setattr(svc, "_poster_needs_reupload", lambda *a, **k: asked.append(a) or True)

    d = _item_folder(tmp_path, logo=True)
    asset = {
        "path": str(d / "logo.png"), "media_key": "inception", "display_name": "Inception",
        "asset_type": "main", "season_number": None, "folder_year": 2010, "artwork_type": "logo",
    }
    assert svc._is_artwork_cached_for_targets(asset, index=idx, arr_availability=None) is False
    assert svc._upload_artwork_asset(asset, idx, dry_run=False).uploaded == 1
    assert svc._is_artwork_cached_for_targets(asset, index=idx, arr_availability=None) is True
    assert asked == []


def test_upload_artwork_dry_run_does_not_call_plex(test_db, tmp_path, monkeypatch):
    svc = _svc(test_db)
    reset_wrap_calls()
    item = _FakeArtItem()
    wrapped = wrap_item(item)
    idx = {"movies": {}, "shows": {}, "collections": {}}
    _prep_matching(svc, idx, wrapped, monkeypatch)

    d = _item_folder(tmp_path, squareart=True)
    asset = {
        "path": str(d / "square.jpg"), "media_key": "inception", "display_name": "Inception",
        "asset_type": "main", "season_number": None, "folder_year": 2010, "artwork_type": "squareart",
    }
    outcome = svc._upload_artwork_asset(asset, idx, dry_run=True)
    assert outcome.uploaded == 1 and outcome.matched
    assert uploads("123") == []  # dry run: no actual upload


# ---------------------------------------------------------------------------
# _upload_ready: downscale oversized images so Plex doesn't 500 on them
# ---------------------------------------------------------------------------

import os
from PIL import Image


def test_upload_ready_downscales_oversized_logo(test_db, tmp_path):
    """A 16MP logo (the kind that 500s Plex) is downscaled under the cap, keeping alpha."""
    big = tmp_path / "logo.png"
    Image.new("RGBA", (8101, 2062), (10, 20, 30, 128)).save(big)

    svc = _svc(test_db)
    with svc._upload_ready(str(big)) as up:
        assert up != str(big)                       # a temp copy, not the original
        with Image.open(up) as im:
            assert max(im.size) <= svc.MAX_UPLOAD_DIMENSION
            assert im.mode == "RGBA"                # transparency preserved for logos
        tmp = up
    assert not os.path.exists(tmp)                  # temp cleaned up on exit


def test_upload_ready_passes_normal_image_through(test_db, tmp_path):
    ok = tmp_path / "logo.png"
    Image.new("RGBA", (1500, 500), (0, 0, 0, 0)).save(ok)

    svc = _svc(test_db)
    with svc._upload_ready(str(ok)) as up:
        assert up == str(ok)                        # untouched


def test_upload_ready_preserves_jpeg_for_backgrounds(test_db, tmp_path):
    big = tmp_path / "background.jpg"
    Image.new("RGB", (9000, 5000), (40, 40, 40)).save(big)

    svc = _svc(test_db)
    with svc._upload_ready(str(big)) as up:
        assert up != str(big)
        with Image.open(up) as im:
            assert im.format == "JPEG"
            assert max(im.size) <= svc.MAX_UPLOAD_DIMENSION


def test_upload_ready_yields_original_for_unreadable_file(test_db, tmp_path):
    """A non-image / unreadable path isn't second-guessed — Plex gets the original."""
    bad = tmp_path / "logo.png"
    bad.write_bytes(b"not an image")

    svc = _svc(test_db)
    with svc._upload_ready(str(bad)) as up:
        assert up == str(bad)


def test_upload_ready_downscales_over_byte_cap_under_dimension_cap(test_db, tmp_path):
    """A dense PNG under the 4000px dimension cap but over the ~10MB byte cap (Kometa's
    threshold) is still downscaled — we shrink to fit bytes rather than skip like Kometa."""
    dense = tmp_path / "background.png"
    # Random RGB defeats PNG compression, so 2600x2600 lands well over 10MB while under 4000px.
    Image.frombytes("RGB", (2600, 2600), os.urandom(2600 * 2600 * 3)).save(dense)
    with Image.open(dense) as made:
        assert os.path.getsize(dense) > 10_000_000 and max(made.size) < 4000

    svc = _svc(test_db)
    with svc._upload_ready(str(dense)) as up:
        assert up != str(dense)
        assert os.path.getsize(up) <= svc.MAX_UPLOAD_BYTES   # brought under the byte cap


def _two_libraries(svc, monkeypatch):
    """One movie held by two libraries, as a title on two servers is."""
    from asset_upload_fakes import _FakePlexItem
    items = [_FakePlexItem("movie", "Inception", 2010, "Movies", section_id=1, server_id="srv1", rating_key="two-a"),
             _FakePlexItem("movie", "Inception", 2010, "4k Movies", section_id=2, server_id="srv1", rating_key="two-b")]
    idx = {"movies": {}, "shows": {}, "collections": {}}
    monkeypatch.setattr(svc, "_resolve_index_candidates",
                        lambda index_map, media_key, id_keys, folder_year, folder_name=None: list(items) if index_map is idx["movies"] else [])
    return idx


def _logo_asset(path):
    return {"path": str(path), "media_key": "inception", "display_name": "Inception", "asset_type": "main",
            "season_number": None, "folder_year": 2010, "artwork_type": "logo"}


def test_one_shrunk_copy_serves_every_upload_of_a_file(test_db, tmp_path, monkeypatch):
    big = tmp_path / "logo.png"
    Image.new("RGBA", (4190, 1076), (10, 20, 30, 128)).save(big)
    said = []
    monkeypatch.setattr("services.asset_upload.log_info", lambda tag, message, **kw: said.append(message))

    svc = _svc(test_db)
    with svc._one_shrunk_copy(str(big)):
        with svc._upload_ready(str(big)) as first:
            assert first != str(big)
        assert os.path.exists(first)                 # kept for the next server
        with svc._upload_ready(str(big)) as second:
            assert second == first
    assert not os.path.exists(first)                 # gone once the file is done
    assert len([line for line in said if line.startswith("Downscaled oversized image")]) == 1
    assert svc._shrunk == {}


def test_an_oversized_logo_for_two_libraries_is_shrunk_and_logged_once(test_db, tmp_path, monkeypatch):
    svc = _svc(test_db)
    reset_wrap_calls()
    idx = _two_libraries(svc, monkeypatch)
    big = tmp_path / "logo.png"
    Image.new("RGBA", (4190, 1076), (10, 20, 30, 128)).save(big)
    said = []
    monkeypatch.setattr("services.asset_upload.log_info", lambda tag, message, **kw: said.append(message))

    stats = svc._build_run_stats([], [])
    stats["artwork"]["scanned"] = 1
    svc._process_artwork_for_upload(artwork_assets=[_logo_asset(big)], index=idx, stats=stats, dry_run=False)

    sent = uploads("two-a") + uploads("two-b")
    assert [(key, kind) for key, kind, _data in sent] == [("two-a", "clearLogos"), ("two-b", "clearLogos")]
    assert sent[0][2] == sent[1][2] and sent[0][2] != big.read_bytes()   # both got the one shrunk copy
    assert len([line for line in said if line.startswith("Downscaled oversized image")]) == 1
    assert svc._shrunk == {}


def test_the_artwork_split_counts_files_like_the_line_above_it(test_db, tmp_path, monkeypatch):
    """A logo sent to two libraries is one uploaded file and one logo, not two."""
    svc = _svc(test_db)
    reset_wrap_calls()
    idx = _two_libraries(svc, monkeypatch)
    folder = _item_folder(tmp_path, logo=True)

    stats = svc._build_run_stats([], [])
    stats["artwork"]["scanned"] = 1
    svc._process_artwork_for_upload(artwork_assets=[_logo_asset(folder / "logo.png")], index=idx, stats=stats, dry_run=False)

    art = stats["artwork"]
    assert (art["uploaded"], art["uploaded_files"], art["by_type"]["logo"]) == (2, 1, 1)
    assert artwork_summary_lines(art, dry_run=False)[1:3] == [
        "- 1 uploaded — pushed to your media servers this run",
        "  - 1 logos, 0 backgrounds, 0 squareart",
    ]


# ---------------------------------------------------------------------------
# Reporting: artwork must be surfaced wherever posters are (job message, totals
# log, Discord embed, and the single-item path's summary line).
# ---------------------------------------------------------------------------

import pytest


@pytest.fixture
def logged(monkeypatch):
    """Capture what the service logs."""
    lines = []
    monkeypatch.setattr(
        "services.asset_upload.log_info",
        lambda tag, message, **kw: lines.append(message),
    )
    return lines


def _stats(**artwork):
    art = {
        "scanned": 0, "matched": 0, "uploaded": 0, "would_upload": 0, "skipped": 0, "errors": 0,
        "uploaded_files": 0, "already_current": 0,
        "by_type": {"logo": 0, "background": 0, "squareart": 0},
    }
    art.update(artwork)
    if "uploaded_files" not in artwork:
        art["uploaded_files"] = art["would_upload"] or art["uploaded"]
    return {"artwork": art}


def test_log_artwork_summary_is_logged_again_only_when_it_changed(test_db, monkeypatch, logged):
    """A webhook job's retries end in the same block until a server catches up. While a server
    is still awaited, a block with nothing matched stays out of the INFO log."""
    debugged = []
    monkeypatch.setattr("services.asset_upload.log_debug", lambda tag, message, **kw: debugged.append(message))
    service = AssetUploadService(test_db)
    header = "Outcome per artwork file: 3 scanned"  # a pass's block, not the job's last word

    for _ in range(3):
        service._log_artwork_summary(_stats(scanned=3, already_current=3), dry_run=False)
    assert logged.count(header) == 1

    service._targeted_pending_servers = ["Jellyfin 'J' / Movies"]
    for _ in range(3):
        service._log_artwork_summary(_stats(scanned=3), dry_run=False)
    assert logged.count(header) == 1 and debugged.count(header) == 1

    service._log_artwork_summary(_stats(scanned=3, uploaded=2, already_current=1), dry_run=False)
    assert logged.count(header) == 2


def test_log_artwork_summary_emits_the_shared_block(test_db, logged):
    """The method is a thin wrapper over the shared formatter; this checks it delegates
    and carries the per-type split. Bucket wording itself is covered where it is built."""
    AssetUploadService(test_db)._log_artwork_summary(
        _stats(scanned=6, uploaded=6, by_type={"logo": 3, "background": 2, "squareart": 1}),
        dry_run=False,
    )
    block = "\n".join(logged)
    assert "Outcome per artwork file: 6 scanned" in block
    assert "- 6 uploaded — pushed to your media servers this run" in block
    assert "3 logos, 2 backgrounds, 1 squareart" in block

    logged.clear()
    AssetUploadService(test_db)._log_artwork_summary(
        _stats(scanned=4, matched=0, uploaded=0), dry_run=True,
    )
    quiet = "\n".join(logged)
    assert "- 0 would upload" in quiet          # dry-run verb reaches the wrapper
    assert "- 4 unmatched" in quiet             # a silent run still reports
    assert "logos" not in quiet                 # no per-type row when nothing uploaded


def test_single_upload_path_logs_the_summary_itself():
    """Single runs have no job summary so must log artwork themselves; full runs
    deliberately don't, so the job layer can print it beside the poster block."""
    import inspect

    full = inspect.getsource(AssetUploadService.run_full_upload)
    single = inspect.getsource(AssetUploadService.run_single_upload)

    assert "_log_artwork_summary" in single
    assert "_log_artwork_summary" not in full


# ---------------------------------------------------------------------------
# Job-level reporting
# ---------------------------------------------------------------------------


def _run_upload_job(test_db, monkeypatch, stats):
    """Run the real job with a stubbed service, capturing what it reports."""
    import modules.upload as upload_module
    from models.job import Job

    job = Job(job_type="asset_upload", status="pending", progress=0, message="Queued")
    test_db.add(job)
    test_db.commit()
    test_db.refresh(job)

    class _FakeService:
        def __init__(self, *a, **k):
            pass

        def run_full_upload(self, *a, **k):
            return {"success": True, "stats": stats, "message": "done"}

    logs = []
    monkeypatch.setattr(upload_module, "SessionLocal", lambda: test_db)
    monkeypatch.setattr(test_db, "close", lambda: None, raising=False)
    monkeypatch.setattr(upload_module, "AssetUploadService", _FakeService)
    monkeypatch.setattr(upload_module, "log_info", lambda tag, message, **kw: logs.append(message))
    monkeypatch.setattr(upload_module, "log_success", lambda tag, message, **kw: logs.append(f"{message} {kw}"))
    monkeypatch.setattr(upload_module, "send_notification", lambda *a, **k: logs.append(str(k.get("description", ""))))

    upload_module.run_asset_upload_background_job(job.id, dry_run=False, skip_discord=False)
    return test_db.query(Job).filter(Job.id == job.id).first(), logs


def test_full_upload_job_names_a_server_that_did_not_answer(test_db, monkeypatch):
    import modules.upload as upload_module

    warnings = []
    monkeypatch.setattr(upload_module, "log_warning", lambda tag, message, **kw: warnings.append(message))

    job, _logs = _run_upload_job(test_db, monkeypatch, {**_full_stats(), "servers_skipped": ["Plex 'main'"]})

    assert job.status == "completed"
    assert job.message.endswith("; Plex 'main' did not answer")
    assert any(w.startswith("This run went on without Plex 'main'") for w in warnings)


def test_full_upload_job_says_nothing_about_servers_when_all_answered(test_db, monkeypatch):
    job, _logs = _run_upload_job(test_db, monkeypatch, {**_full_stats(), "servers_skipped": []})

    assert "did not answer" not in job.message


def _full_stats(**artwork):
    art = {
        "scanned": 0, "matched": 0, "uploaded": 0, "would_upload": 0, "skipped": 0, "errors": 0,
        "uploaded_files": 0, "already_current": 0,
        "by_type": {"logo": 0, "background": 0, "squareart": 0},
    }
    art.update(artwork)
    if "uploaded_files" not in artwork:
        art["uploaded_files"] = art["uploaded"]
    return {
        "scanned": 10, "matched": 8, "uploaded": 8, "skipped": 2, "errors": 0,
        "uploaded_files": 8, "already_current": 0, "awaiting_plex": 0,
        "movies": 5, "shows": 3, "seasons": 0, "collections": 0,
        "assets_main": 8, "assets_season": 0,
        "artwork": art,
    }


def test_job_message_counts_artwork_alongside_posters(test_db, monkeypatch):
    stats = _full_stats(scanned=6, matched=6, uploaded=6, by_type={"logo": 3, "background": 2, "squareart": 1})

    job, _ = _run_upload_job(test_db, monkeypatch, stats)

    assert "poster 10 file(s): 8 uploaded" in job.message
    assert "artwork 6 file(s): 6 uploaded" in job.message


def test_job_message_omits_artwork_when_it_was_not_enabled(test_db, monkeypatch):
    """Artwork off means nothing scanned — don't clutter the message with a zero."""
    job, _ = _run_upload_job(test_db, monkeypatch, _full_stats())

    assert "poster 10 file(s): 8 uploaded" in job.message
    assert "artwork" not in job.message.lower()


def test_job_logs_artwork_totals_by_type(test_db, monkeypatch):
    stats = _full_stats(scanned=6, matched=6, uploaded=6, by_type={"logo": 3, "background": 2, "squareart": 1})

    _, logs = _run_upload_job(test_db, monkeypatch, stats)

    outcome = [l for l in logs if "Outcome per artwork file (final)" in l]
    assert len(outcome) == 1
    assert "6 scanned" in outcome[0]

    totals = [l for l in logs if "3 logos" in l]
    assert len(totals) == 1
    assert "2 backgrounds" in totals[0] and "1 squareart" in totals[0]


def test_discord_summary_mentions_artwork(test_db, monkeypatch):
    stats = _full_stats(scanned=6, matched=6, uploaded=6, by_type={"logo": 6, "background": 0, "squareart": 0})

    _, logs = _run_upload_job(test_db, monkeypatch, stats)

    assert any("6 artwork file(s)" in l for l in logs)


def test_artwork_type_split_sits_under_the_uploaded_line():
    """The per-type detail is a sub-bullet of 'uploaded' — appending it instead put it
    under whichever bucket happened to be last (e.g. 'unmatched'), which read as a lie."""
    from services.asset_upload import artwork_summary_lines

    lines = artwork_summary_lines(
        {"scanned": 10, "uploaded_files": 6, "already_current": 2, "errors": 0,
         "by_type": {"logo": 3, "background": 2, "squareart": 1},
         "unmatched_reasons": {"no_plex_match": 2}},
        dry_run=False,
    )

    assert "uploaded" in lines[1]
    assert lines[2] == "  - 3 logos, 2 backgrounds, 1 squareart"
    assert "unmatched" in lines[-2] and "no server match" in lines[-1]


def _art_asset(tmp_path, media_key="inception", year=2010):
    d = _item_folder(tmp_path, logo=True)
    return {
        "path": str(d / "logo.png"), "media_key": media_key, "display_name": "Inception",
        "asset_type": "main", "season_number": None, "folder_year": year, "artwork_type": "logo",
    }


def test_artwork_for_undownloaded_movie_reports_not_downloaded(test_db, tmp_path):
    svc = _svc(test_db)
    idx = {"movies": {}, "shows": {}, "collections": {}}
    arr = {"movies": dict.fromkeys(("inception", "inception::2010"), {"has_file": False})}

    outcome = svc._upload_artwork_asset(
        _art_asset(tmp_path), idx, dry_run=True, arr_availability=arr,
    )

    assert outcome.matched is False
    assert outcome.skip_reason == "not_downloaded"


def test_artwork_for_downloaded_movie_missing_from_plex_still_reports_no_match(test_db, tmp_path):
    """*arr has the file, so a Plex miss really is a match problem — keep saying so."""
    svc = _svc(test_db)
    idx = {"movies": {}, "shows": {}, "collections": {}}
    arr = {"movies": dict.fromkeys(("inception", "inception::2010"), {"has_file": True})}

    outcome = svc._upload_artwork_asset(
        _art_asset(tmp_path), idx, dry_run=True, arr_availability=arr,
    )

    assert outcome.matched is False
    assert outcome.skip_reason == "no_plex_match"


def test_artwork_for_movie_absent_from_arr_reports_no_match(test_db, tmp_path):
    """Artwork-only folders for titles *arr doesn't track get no availability opinion —
    don't invent one (this is the 'artwork but no poster' case)."""
    svc = _svc(test_db)
    idx = {"movies": {}, "shows": {}, "collections": {}}

    outcome = svc._upload_artwork_asset(
        _art_asset(tmp_path), idx, dry_run=True, arr_availability={"movies": {}},
    )

    assert outcome.matched is False
    assert outcome.skip_reason == "no_plex_match"


def test_artwork_for_collection_folder_makes_no_arr_claim(test_db, tmp_path):
    """A collection carries neither year nor ids. One sharing a title with an undownloaded
    movie must not inherit that movie's 'not downloaded' label — *arr never said it."""
    svc = _svc(test_db)
    d = tmp_path / "Inception"          # no year, no ids: collection-shaped
    d.mkdir()
    (d / "logo.png").write_bytes(b"l")
    asset = {
        "path": str(d / "logo.png"), "media_key": "inception", "display_name": "Inception",
        "asset_type": "main", "season_number": None, "folder_year": None, "artwork_type": "logo",
    }
    idx = {"movies": {}, "shows": {}, "collections": {}}
    arr = {"movies": {"inception": {"has_file": False}}}

    outcome = svc._upload_artwork_asset(asset, idx, dry_run=True, arr_availability=arr)

    assert outcome.matched is False
    assert outcome.skip_reason == "no_plex_match"


def test_artwork_with_ids_but_no_year_still_asks_arr(test_db, tmp_path):
    """Year-less folders that carry {tmdb-}/{imdb-}/{tvdb-} ids are real titles, not
    collections — 'The Savant (0)' and friends must get the *arr answer."""
    svc = _svc(test_db)
    d = tmp_path / "The Savant (0) {tvdb-432966}"
    d.mkdir()
    (d / "logo.png").write_bytes(b"l")
    asset = {
        "path": str(d / "logo.png"), "media_key": "thesavant", "display_name": "The Savant",
        "asset_type": "main", "season_number": None, "folder_year": None, "artwork_type": "logo",
    }
    idx = {"movies": {}, "shows": {}, "collections": {}}
    arr = {"shows": {"thesavant": {"has_episodes": False, "seasons": {}}}}

    outcome = svc._upload_artwork_asset(asset, idx, dry_run=True, arr_availability=arr)

    assert outcome.skip_reason == "not_downloaded"


def test_ambiguous_artwork_is_logged_not_silently_dropped(test_db, tmp_path, monkeypatch):
    """type-unresolved artwork returned with no log line at all, so the bucket was a
    dead end — you could see the count but never the files."""
    svc = _svc(test_db)
    messages = []
    monkeypatch.setattr("services.asset_upload.log_info", lambda _t, m, **_k: messages.append(m))
    monkeypatch.setattr(svc, "_resolve_target_media_type", lambda *a, **k: (None, "ARR matched both movie and series"))

    asset = _art_asset(tmp_path)
    outcome = svc._upload_artwork_asset(asset, {"movies": {}, "shows": {}, "collections": {}}, dry_run=True)

    assert outcome.skip_reason == "type_unresolved"
    assert any("Skipping ambiguous no-ID logo" in m and "ARR matched both" in m for m in messages)


def test_artwork_uses_arr_to_disambiguate_movie_vs_show_like_posters_do(test_db, tmp_path, monkeypatch):
    """Movie-vs-show ties need *arr; artwork passed None and was dropped while the
    poster beside it uploaded."""
    svc = _svc(test_db)
    movie = wrap_item(_FakeArtItem(item_type="movie", title="Galaxy Quest", year=1999))
    show = wrap_item(_FakeArtItem(item_type="show", title="Galaxy Quest", year=1999, rating_key="999"))
    idx = {"movies": {"galaxyquest": [movie]}, "shows": {"galaxyquest": [show]}, "collections": {}}
    monkeypatch.setattr(
        svc, "_resolve_index_candidates",
        lambda index_map, *a: [movie] if index_map is idx["movies"] else ([show] if index_map is idx["shows"] else []),
    )

    d = tmp_path / "Galaxy Quest (1999) {tmdb-926}"
    d.mkdir()
    (d / "logo.png").write_bytes(b"l")
    asset = {
        "path": str(d / "logo.png"), "media_key": "galaxyquest", "display_name": "Galaxy Quest",
        "asset_type": "main", "season_number": None, "folder_year": 1999, "artwork_type": "logo",
    }

    # No *arr index: genuinely ambiguous, nothing to upload to.
    assert svc._upload_artwork_asset(asset, idx, dry_run=True).skip_reason == "type_unresolved"

    # With *arr saying "movie", it resolves exactly as the sibling poster does.
    arr = {"movies": {"galaxyquest": {"has_file": True}}, "shows": {}}
    outcome = svc._upload_artwork_asset(asset, idx, dry_run=True, arr_availability=arr)
    assert outcome.matched is True
    assert outcome.uploaded == 1


def test_unavailable_artwork_line_matches_the_poster_wording(test_db, tmp_path, monkeypatch):
    """Same event and same *arr answer as the poster path, so say it the same way."""
    svc = _svc(test_db)
    messages = []
    monkeypatch.setattr("services.asset_upload.log_info", lambda _t, m, **_k: messages.append(m))

    idx = {"movies": {}, "shows": {}, "collections": {}}
    arr = {"movies": dict.fromkeys(("muppet", "muppet::1987"), {"has_file": False})}
    d = tmp_path / "A Muppet Family Christmas (1987) {tmdb-13247}"
    d.mkdir()
    (d / "background.jpg").write_bytes(b"b")
    asset = {
        "path": str(d / "background.jpg"), "media_key": "muppet",
        "display_name": "A Muppet Family Christmas (1987) {tmdb-13247}",
        "asset_type": "main", "season_number": None, "folder_year": 1987,
        "artwork_type": "background",
    }

    outcome = svc._upload_artwork_asset(asset, idx, dry_run=True, arr_availability=arr)

    assert outcome.skip_reason == "not_downloaded"
    line = next(m for m in messages if "Skipping unavailable" in m)
    assert line.startswith("Skipping unavailable background: ")
    assert "(no Radarr file available)" in line          # *arr's own wording, as posters use
    assert "No Plex match" not in line                   # the old hybrid phrasing is gone


def test_unavailable_artwork_uses_sonarr_wording_for_shows(test_db, tmp_path, monkeypatch):
    svc = _svc(test_db)
    messages = []
    monkeypatch.setattr("services.asset_upload.log_info", lambda _t, m, **_k: messages.append(m))

    d = tmp_path / "Gracepoint (2014) {tvdb-276396}"
    d.mkdir()
    (d / "logo.png").write_bytes(b"l")
    asset = {
        "path": str(d / "logo.png"), "media_key": "gracepoint", "display_name": "Gracepoint (2014)",
        "asset_type": "main", "season_number": None, "folder_year": 2014, "artwork_type": "logo",
    }
    arr = {"shows": dict.fromkeys(("gracepoint", "gracepoint::2014"), {"has_episodes": False, "seasons": {}})}

    svc._upload_artwork_asset(asset, {"movies": {}, "shows": {}, "collections": {}},
                              dry_run=True, arr_availability=arr)

    assert any("Skipping unavailable logo: " in m and "no Sonarr episodes available" in m
               for m in messages)


def test_arr_answer_never_overrides_a_real_plex_match(test_db, tmp_path, monkeypatch):
    """Regression: the question spans both *arr namespaces, so asking before matching
    let a stale Radarr record veto artwork whose Plex item exists."""
    svc = _svc(test_db)
    item = wrap_item(_FakeArtItem(item_type="movie", title="Snorks Bubbles of Fun", year=1987))
    idx = {"movies": {}, "shows": {}, "collections": {}}
    _prep_matching(svc, idx, item, monkeypatch)

    d = tmp_path / "Snorks Bubbles of Fun (1987) {tmdb-731506}"
    d.mkdir()
    (d / "logo.png").write_bytes(b"l")
    asset = {
        "path": str(d / "logo.png"), "media_key": "snorks", "display_name": "Snorks Bubbles of Fun",
        "asset_type": "main", "season_number": None, "folder_year": 1987, "artwork_type": "logo",
    }
    arr = {"movies": dict.fromkeys(("snorks", "snorks::1987"), {"has_file": False})}

    outcome = svc._upload_artwork_asset(asset, idx, dry_run=True, arr_availability=arr)

    assert outcome.matched is True, "Plex has the item — *arr must not veto the upload"
    assert outcome.uploaded == 1
    assert outcome.skip_reason is None


def test_artwork_in_shadowed_collection_folder_is_not_applied_to_the_movie(test_db, tmp_path):
    """Same guard as posters: the collection folder's background must not land on the movie
    when the server has no such collection and a year-tagged folder owns the title."""
    svc = _svc(test_db)
    for name in ("The Dark Knight", "The Dark Knight (2008) {tmdb-155}"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "background.jpg").write_bytes(b"b")
    movie = wrap_item(_FakeArtItem(item_type="movie", title="The Dark Knight", year=2008))
    idx = {"movies": {"thedarkknight": [movie]}, "shows": {}, "collections": {}}

    artwork = {Path(a["path"]).parent.name: a for a in svc._discover_local_artwork(tmp_path)}
    outcome = svc._upload_artwork_asset(artwork["The Dark Knight"], idx, dry_run=True)

    assert outcome.matched is False
    assert outcome.skip_reason == "collection_shadowed"


# ── editions and freshly scanned items: artwork follows the poster rules ─────

def test_upload_artwork_follows_the_expected_edition(test_db, tmp_path, monkeypatch):
    """An edition upgrade makes Plex a new item. Artwork must wait for that item like the
    poster does, then land on it and not on the old edition."""
    svc = _svc(test_db)
    reset_wrap_calls()
    old = _FakeArtItem(rating_key="100")
    old.editionTitle = "Theatrical"
    new = _FakeArtItem(rating_key="200")
    new.editionTitle = "Extended Cut"
    old_w, new_w = wrap_item(old), wrap_item(new)
    idx = {"movies": {}, "shows": {}, "collections": {}}
    current: list = []
    monkeypatch.setattr(
        svc, "_resolve_index_candidates",
        lambda index_map, *a, **k: list(current) if index_map is idx["movies"] else [],
    )
    monkeypatch.setattr(svc, "_dedupe_plex_items", lambda items: list(items))

    d = _item_folder(tmp_path, logo=True)
    asset = {
        "path": str(d / "logo.png"), "media_key": "inception", "display_name": "Inception",
        "asset_type": "main", "season_number": None, "folder_year": 2010, "artwork_type": "logo",
    }
    svc.set_expected_edition("Extended Cut")

    current[:] = [old_w]
    outcome = svc._upload_artwork_asset(asset, idx, dry_run=False)
    assert outcome.matched is False and outcome.uploaded == 0
    assert outcome.skip_reason == "edition_pending"
    assert svc.webhook_edition_pending() == "Plex / Movies"
    assert uploads("100") == []

    current[:] = [old_w, new_w]
    outcome = svc._upload_artwork_asset(asset, idx, dry_run=False)
    assert outcome.uploaded == 1
    assert uploads("200") == [("200", "clearLogos", b"l")]
    assert uploads("100") == []


def test_artwork_no_server_took_waits_for_the_edition_and_is_not_called_current(test_db, tmp_path, monkeypatch):
    """Square art for an edition upgrade while Plex has only the old copy, beside a server that
    takes no square art: no server has the file, so it waits for the edition."""
    from types import SimpleNamespace

    svc = _svc(test_db)
    reset_wrap_calls()
    old = _FakeArtItem(rating_key="100")
    old.editionTitle = "Theatrical"
    no_square_art = MediaServerItem(item_id="t1", item_type="movie", title="Inception", year=2010, library_key="t:1", library_name="Movies",
                                    client=SimpleNamespace(server_type="tofa", instance_name="T", server_id="t", supports=lambda capability: False))
    idx = {"movies": {}, "shows": {}, "collections": {}}
    current: list = [wrap_item(old), no_square_art]
    monkeypatch.setattr(svc, "_resolve_index_candidates", lambda index_map, *a, **k: list(current) if index_map is idx["movies"] else [])
    monkeypatch.setattr(svc, "_dedupe_plex_items", lambda items: list(items))
    d = _item_folder(tmp_path, squareart=True)
    asset = {"path": str(d / "square.jpg"), "media_key": "inception", "display_name": "Inception",
             "asset_type": "main", "season_number": None, "folder_year": 2010, "artwork_type": "squareart"}

    svc.set_expected_edition("Extended Cut")
    outcome = svc._upload_artwork_asset(asset, idx, dry_run=False)
    assert (outcome.matched, outcome.uploaded, outcome.skip_reason) == (False, 0, "edition_pending") and uploads() == []
    assert svc.webhook_edition_pending() == "Plex / Movies"

    svc.set_expected_edition(None)  # no upgrade: the copy Plex has takes it
    svc._begin_upload_run(single_target=True)
    plain = svc._upload_artwork_asset(asset, idx, dry_run=False)
    assert (plain.matched, plain.uploaded, plain.skip_reason) == (True, 1, None) and uploads("100") != []


def test_upload_artwork_sees_an_idless_item_by_folder_name(test_db, tmp_path):
    """A freshly scanned item carries no ids yet. Posters reach it by folder name; artwork
    now does too instead of only ever seeing the old id-matched item."""
    svc = _svc(test_db)
    reset_wrap_calls()
    known = wrap_item(_FakeArtItem(rating_key="100"))
    known.provider_ids = {"tmdb": "27205"}
    fresh = wrap_item(_FakeArtItem(rating_key="200"))
    fresh.provider_ids = {}
    fresh.paths = ["/movies/Inception (2010) {tmdb-27205}/Inception.mkv"]
    idx = {"movies": {"inception": [fresh], "id:tmdb:27205": [known]}, "shows": {}, "collections": {}}

    d = _item_folder(tmp_path, logo=True)
    arts = svc._discover_local_artwork(tmp_path)
    assert arts[0]["folder_name"] == d.name

    asset = {**arts[0], "media_key": "inception"}
    outcome = svc._upload_artwork_asset(asset, idx, dry_run=True)
    assert outcome.uploaded == 2


def _show_folder_with_no_ids(svc, tmp_path, show):
    """A show's placed poster and logo in a folder named by Sonarr's year, with no ids in the name."""
    d = tmp_path / "Battlestar Galactica (2005)"
    d.mkdir()
    (d / "poster.jpg").write_bytes(b"p")
    (d / "logo.png").write_bytes(b"l")
    poster, logo = svc._discover_local_assets(tmp_path)[0], svc._discover_local_artwork(tmp_path)[0]
    idx = {"movies": {}, "collections": {},
           "shows": {key: [show] for key in (logo["media_key"], *svc._extract_plex_id_keys(show))}}
    record = {"has_episodes": True, "seasons": {1: True}, "tvdb_id": 73545, "imdb_id": "tt0407362"}
    keys = svc._availability_keys_for_item(
        title="Battlestar Galactica", year=2005, folder="/tv/Battlestar Galactica (2005)",
        tvdb_id=73545, imdb_id="tt0407362",
    )
    return poster, logo, idx, {"movies": {}, "shows": dict.fromkeys(keys, record)}


def test_artwork_in_a_folder_with_no_ids_takes_the_arrs_ids_like_its_poster(test_db, tmp_path):
    """Sonarr's year for a show can differ from the server's (TVDB 2005, TMDB 2004). The poster
    reaches the item by the ids Sonarr holds for the folder; the logo beside it does too."""
    svc = _svc(test_db)
    reset_wrap_calls()
    show = wrap_item(_FakeArtItem(item_type="show", title="Battlestar Galactica", year=2004, rating_key="4893"))
    show.provider_ids = {"tvdb": "73545", "tmdb": "1972", "imdb": "tt0407362"}
    poster, logo, idx, arr = _show_folder_with_no_ids(svc, tmp_path, show)

    assert svc._upload_asset(poster, idx, dry_run=True, arr_availability=arr).matched is True
    assert svc._is_artwork_cached_for_targets(logo, index=idx, arr_availability=arr) is False
    outcome = svc._upload_artwork_asset(logo, idx, dry_run=False, arr_availability=arr)
    assert (outcome.matched, outcome.uploaded, outcome.skip_reason) == (True, 1, None)
    assert svc._is_artwork_cached_for_targets(logo, index=idx, arr_availability=arr) is True


def test_artwork_in_a_folder_with_no_ids_stays_off_a_same_named_show_of_another_year(test_db, tmp_path):
    """The server holds only the 1978 show: other ids, another year. Neither file goes onto it."""
    svc = _svc(test_db)
    reset_wrap_calls()
    show = wrap_item(_FakeArtItem(item_type="show", title="Battlestar Galactica", year=1978, rating_key="77"))
    show.provider_ids = {"tvdb": "71173", "tmdb": "501", "imdb": "tt0076984"}
    poster, logo, idx, arr = _show_folder_with_no_ids(svc, tmp_path, show)

    assert svc._upload_asset(poster, idx, dry_run=True, arr_availability=arr).skip_reason == "year_mismatch"
    outcome = svc._upload_artwork_asset(logo, idx, dry_run=True, arr_availability=arr)
    assert (outcome.matched, outcome.skip_reason) == (False, "year_mismatch")


def test_collection_artwork_stays_on_the_collection_when_an_arr_holds_a_movie_of_that_name(test_db, tmp_path):
    """A collection folder has no ids and no year, so it takes the ids of a same-named movie in
    Radarr. Its logo still goes to the collection alone."""
    svc = _svc(test_db)
    reset_wrap_calls()
    d = tmp_path / "Inception"
    d.mkdir()
    (d / "logo.png").write_bytes(b"l")
    logo = svc._discover_local_artwork(tmp_path)[0]
    collection = wrap_item(_FakeArtItem(item_type="collection", title="Inception", year=None, rating_key="900"))
    movie = wrap_item(_FakeArtItem(rating_key="100"))
    movie.provider_ids = {"tmdb": "27205"}
    idx = {"collections": {logo["media_key"]: [collection]}, "shows": {},
           "movies": {logo["media_key"]: [movie], "id:tmdb:27205": [movie]}}
    arr = {"movies": {logo["media_key"]: {"has_file": True, "tmdb_id": 27205, "imdb_id": None}}, "shows": {}}

    assert svc._arr_id_keys_for_asset(logo, arr) == ["id:tmdb:27205"]
    items, kind, _why = svc._artwork_items(logo, idx, arr)
    assert (items, kind) == ([collection], "collection")


# ── isolation: an episode's card or a season's background is never a poster or artwork ──

def test_discover_skips_episode_cards_in_a_show_folder(test_db, tmp_path):
    show = tmp_path / "Andor (2022) {tvdb-393189}"
    show.mkdir()
    for name in ("poster.jpg", "Season01.jpg", "S01E01.jpg", "S01E02.jpg", "S01E01_background.jpg", "S01E01-background.jpg",
                 "Season01_background.jpg", "Season01-background.jpg", "Season01-fanart.jpg"):
        (show / name).write_bytes(b"p")
    svc = _svc(test_db)
    assert [(Path(a["path"]).name, a["asset_type"]) for a in svc._discover_local_assets(tmp_path)] == [
        ("poster.jpg", "main"), ("Season01.jpg", "season"),
    ]
    assert svc._discover_local_artwork(tmp_path) == []


def test_discover_flat_skips_episode_cards(test_db, tmp_path):
    for name in ("Andor (2022).jpg", "Andor (2022)_Season01.jpg", "Andor (2022)_S01E01.jpg", "Andor (2022)_S01E01-background.jpg",
                 "Andor (2022)_Season01_background.jpg", "Andor (2022)_Season01-background.jpg"):
        (tmp_path / name).write_bytes(b"p")
    svc = _svc(test_db)
    assert sorted(Path(a["path"]).name for a in svc._discover_local_assets(tmp_path)) == [
        "Andor (2022).jpg", "Andor (2022)_Season01.jpg",
    ]
    assert svc._discover_local_artwork(tmp_path) == []


def test_discover_skips_art_under_another_name(test_db, tmp_path):
    show = tmp_path / "Andor (2022) {tvdb-393189}"
    show.mkdir()
    for name in ("poster.jpg", "fanart.jpg", "art.jpg", "backdrop.jpg", "clearlogo.png", "square_art.jpg"):
        (show / name).write_bytes(b"p")
    other_poster_name = tmp_path / "Severance (2022) {tvdb-371980}"
    other_poster_name.mkdir()
    (other_poster_name / "cover.jpg").write_bytes(b"p")
    svc = _svc(test_db)
    assert sorted(Path(a["path"]).name for a in svc._discover_local_assets(tmp_path)) == ["cover.jpg", "poster.jpg"]
    assert svc._discover_local_artwork(tmp_path) == []


def test_discover_flat_skips_art_under_another_name(test_db, tmp_path):
    for name in ("Andor (2022).jpg", "Andor (2022)_background.jpg", "Andor (2022)-fanart.jpg", "Andor (2022)_logo.png",
                 "Andor (2022)-squareArt.jpg", "Pop-Art.jpg", "fanart.jpg"):
        (tmp_path / name).write_bytes(b"p")
    svc = _svc(test_db)
    assert sorted(Path(a["path"]).name for a in svc._discover_local_assets(tmp_path)) == ["Andor (2022).jpg", "Pop-Art.jpg", "fanart.jpg"]
    assert svc._discover_local_artwork(tmp_path) == []


# ── episode cards: found beside the posters, uploaded to their episodes ──────

class _CardServer:
    """A server with one show: its episodes by number, and what was uploaded to which item."""
    server_type = "plex"
    server_id = "srv"
    instance_name = "plexy"

    def __init__(self):
        self.sent = []          # (item id, kind, bytes)
        self.shown = {}         # item id → the key of the image the server shows
        self.listings = 0
        self.show = MediaServerItem(item_id="20", item_type="show", title="Andor", year=2022, library_key="srv:2", library_name="TV",
                                    provider_ids={"tvdb": "393189"}, client=self)
        self.episodes = [self._episode(201, 1, 1), self._episode(202, 1, 2), self._episode(301, 2, 1)]

    def _episode(self, item_id, season, number):
        return MediaServerItem(item_id=str(item_id), item_type="episode", title=f"Episode {number}", library_key="srv:2", index=number,
                               season_index=season, show_id="20", thumb_path=f"/thumb/{item_id}/1", client=self)

    def get_episodes(self, show):
        self.listings += 1
        return list(self.episodes)

    def upload_image(self, item, kind, filepath):
        self.sent.append((item.item_id, kind, Path(filepath).read_bytes()))
        self.shown[item.item_id] = "upload://posters/ours"
        return True

    def selected_poster_key(self, item):
        return self.shown.get(item.item_id, "metadata://card/own")

    def supports(self, capability):
        return True


def _card_show(tmp_path, *names):
    folder = tmp_path / "Andor (2022) {tvdb-393189}"
    folder.mkdir(exist_ok=True)
    for name in names:
        (folder / name).write_bytes(name.encode())
    return folder


def _card_svc(test_db, monkeypatch, server):
    svc = _svc(test_db)
    monkeypatch.setattr(svc, "_resolve_index_candidates", lambda index_map, *a, **k: [server.show] if index_map == "shows" else [])
    monkeypatch.setattr(svc, "_dedupe_plex_items", lambda items: list(items))
    monkeypatch.setattr(type(svc), "overlays", property(lambda self: None))
    return svc, {"movies": "movies", "shows": "shows", "collections": "collections"}


def test_cards_are_found_by_the_poster_walk_with_their_numbers(test_db, tmp_path):
    _card_show(tmp_path, "poster.jpg", "S01E02.jpg", "s2e1.png", "S01E01_background.jpg", "Season01_background.jpg", "fanart.jpg")
    (tmp_path / "Severance (2022)_S01E03.jpg").write_bytes(b"c")
    svc = _svc(test_db)
    cards = svc._get_local_cards(tmp_path)
    assert [(Path(c["path"]).name, c["season_number"], c["episode_number"], c["media_key"], c["folder_year"]) for c in cards] == [
        ("S01E02.jpg", 1, 2, "andor", 2022), ("s2e1.png", 2, 1, "andor", 2022), ("Severance (2022)_S01E03.jpg", 1, 3, "severance", 2022),
    ]
    assert all(c["artwork_type"] == "card" and c["asset_type"] == "episode" for c in cards)
    assert svc._asset_label(cards[0]).endswith(" S01E02")
    assert svc._local_art(tmp_path, artwork=True, cards=False) == [] and len(svc._local_art(tmp_path, artwork=False, cards=True)) == 3


def test_a_card_goes_to_its_episode_once(test_db, tmp_path, monkeypatch):
    server = _CardServer()
    svc, idx = _card_svc(test_db, monkeypatch, server)
    _card_show(tmp_path, "S01E02.jpg", "S03E01.jpg")
    cards = {Path(c["path"]).name: c for c in svc._get_local_cards(tmp_path)}

    outcome = svc._upload_artwork_asset(cards["S01E02.jpg"], idx, dry_run=False)
    assert outcome.matched and outcome.uploaded == 1 and server.sent == [("202", "poster", b"S01E02.jpg")]
    record = svc._get_uploaded_record(cards["S01E02.jpg"]["path"])
    assert record["uploaded_media_types"] == ["episodes"] and record["uploaded_to_rating_keys"] == ["202"]

    svc.invalidate_record_cache()
    again = svc._upload_artwork_asset(cards["S01E02.jpg"], idx, dry_run=False)
    assert again.matched and again.uploaded == 0 and len(server.sent) == 1 and server.listings == 1

    # No such episode on the server yet: the card waits, and counts as waiting.
    waiting = svc._upload_artwork_asset(cards["S03E01.jpg"], idx, dry_run=False)
    assert waiting.matched and waiting.uploaded == 0 and waiting.seasons_missing == 1 and len(server.sent) == 1
    assert waiting.waiting["part"] == "S03E01"


def test_a_card_waits_on_each_server_that_has_not_scanned_its_episode(test_db, tmp_path, monkeypatch):
    plex, jelly = _CardServer(), _CardServer()
    jelly.server_type, jelly.server_id, jelly.instance_name = "jellyfin", "jf", "jelly"
    jelly.episodes = [e for e in jelly.episodes if e.season_index == 1]            # season 2 is not scanned in there yet
    svc, idx = _card_svc(test_db, monkeypatch, plex)
    shows = [plex.show, jelly.show]
    monkeypatch.setattr(svc, "_resolve_index_candidates", lambda index_map, *a, **k: list(shows) if index_map == "shows" else [])
    monkeypatch.setattr(svc, "_prepare_upload_context", lambda **_k: (None, tmp_path, idx, {}))
    monkeypatch.setattr(svc, "_get_arr_availability_index", lambda **_k: None)
    _card_show(tmp_path, "S01E01.jpg", "S02E01.jpg", "S02E02.jpg")
    target = {"title": "Andor", "year": 2022, "tvdb_id": 393189}

    # Plex has S02E01 and Jellyfin does not; S02E02 is on neither; S01E01 is on both; S02E03 has no card.
    assert svc.cards_awaiting_scan([(1, 1), (2, 1), (2, 2), (2, 3)], **target) == {
        "S02E01": ["Jellyfin 'jelly'"], "S02E02": ["Jellyfin 'jelly'", "Plex 'plexy'"],
    }
    assert svc.cards_awaiting_scan([], **target) == {}

    # A second copy of the show on the same server (a 4K library) need not list the episode too.
    shows.append(MediaServerItem(item_id="90", item_type="show", title="Andor", year=2022, library_key="srv:9", library_name="TV 4K",
                                 provider_ids={"tvdb": "393189"}, client=type("_Empty", (_CardServer,), {"get_episodes": lambda self, show: []})()))
    assert svc.cards_awaiting_scan([(1, 1)], **target) == {}

    # Jellyfin scans the season in: only the episode neither server has still waits.
    jelly.episodes = list(plex.episodes)
    svc._episode_list_cache.clear()
    assert svc.cards_awaiting_scan([(2, 1), (2, 2)], **target) == {"S02E02": ["Jellyfin 'jelly'", "Plex 'plexy'"]}


def test_a_card_is_checked_like_a_poster(test_db, tmp_path, monkeypatch):
    server = _CardServer()
    svc, idx = _card_svc(test_db, monkeypatch, server)
    folder = _card_show(tmp_path, "S01E01.jpg")
    card = svc._get_local_cards(tmp_path)[0]
    assert svc._upload_artwork_asset(card, idx, dry_run=False).uploaded == 1

    # The listing's hint moved and an upload still stands (ours, or somebody's own card): nothing is sent.
    server.episodes[0].thumb_path = "/thumb/201/2"
    svc._episode_list_cache.clear()
    assert svc._upload_artwork_asset(card, idx, dry_run=False).uploaded == 0 and len(server.sent) == 1
    # The same hint again costs no question at all.
    asked = []
    monkeypatch.setattr(svc, "_plex_shows_an_upload", lambda item: asked.append(item.item_id) or True)
    assert svc._upload_artwork_asset(card, idx, dry_run=False).uploaded == 0 and asked == []
    assert svc._is_card_cached_for_targets(card, index=idx, arr_availability=None) is True
    # The server shows its own image again: the hint moves and the card goes back up.
    monkeypatch.undo()
    svc, idx = _card_svc(test_db, monkeypatch, server)
    server.episodes[0].thumb_path = "/thumb/201/3"
    server.shown["201"] = "metadata://card/own"
    card = svc._get_local_cards(tmp_path)[0]
    assert svc._is_card_cached_for_targets(card, index=idx, arr_availability=None) is False
    assert svc._upload_artwork_asset(card, idx, dry_run=False).uploaded == 1 and len(server.sent) == 2

    # A changed file goes up again.
    (folder / "S01E01.jpg").write_bytes(b"a new card")
    svc.invalidate_record_cache()
    assert svc._upload_artwork_asset(card, idx, dry_run=False).uploaded == 1 and server.sent[-1] == ("201", "poster", b"a new card")


def test_a_cached_card_goes_up_again_when_its_badge_changed(test_db, tmp_path, monkeypatch):
    server = _CardServer()
    svc, idx = _card_svc(test_db, monkeypatch, server)
    _card_show(tmp_path, "S01E01.jpg")
    card = svc._get_local_cards(tmp_path)[0]
    assert svc._upload_artwork_asset(card, idx, dry_run=False).uploaded == 1

    class Hook:
        stale = True

        def badge_stale(self, instance_name, item, file_path, parent=None):
            return self.stale

        def tracks(self, instance_name, item_id):
            return True

        def compose_for_upload(self, *args, **kwargs):
            return None

        def record_upload(self, *args, **kwargs):
            return None

    hook = Hook()
    monkeypatch.setattr(type(svc), "overlays", property(lambda self: hook))
    assert svc._upload_artwork_asset(card, idx, dry_run=False).uploaded == 1 and len(server.sent) == 2
    hook.stale = False
    assert svc._upload_artwork_asset(card, idx, dry_run=False).uploaded == 0 and len(server.sent) == 2


def test_a_card_reset_forgets_card_uploads_and_nothing_else(test_db, tmp_path, monkeypatch):
    server = _CardServer()
    svc, idx = _card_svc(test_db, monkeypatch, server)
    _card_show(tmp_path, "S01E01.jpg")
    card = svc._get_local_cards(tmp_path)[0]
    assert svc._upload_artwork_asset(card, idx, dry_run=False).uploaded == 1

    assert svc.forget_uploads({"srv:2"}, ["poster", "logo"]) == 0
    assert svc.forget_uploads({"srv:2"}, ["card"]) == 1
    assert svc._upload_artwork_asset(card, idx, dry_run=False).uploaded == 1 and len(server.sent) == 2


def test_cards_are_withheld_from_a_show_matched_by_folder_name_only(test_db, tmp_path, monkeypatch):
    server = _CardServer()
    server.show.provider_ids = {}
    svc = _svc(test_db)
    monkeypatch.setattr(svc, "_dedupe_plex_items", lambda items: list(items))
    monkeypatch.setattr(svc, "_resolve_index_candidates",
                        lambda index_map, media_key, id_keys, folder_year, folder_name=None: [server.show] if index_map == "shows" and folder_name else [])
    _card_show(tmp_path, "S01E01.jpg")
    card = svc._get_local_cards(tmp_path)[0]
    outcome = svc._upload_artwork_asset(card, {"movies": "movies", "shows": "shows", "collections": "collections"}, dry_run=False)
    assert not outcome.matched and outcome.skip_reason == "season_numbering_unverified" and server.sent == []


def test_card_upload_follows_its_own_switch(test_db, tmp_path, monkeypatch):
    svc = _svc(test_db)
    assert svc._is_card_upload_enabled() is False
    test_db.add(Setting(key="asset_upload_cards", value="true"))
    test_db.commit()
    assert svc._is_card_upload_enabled() is True and svc._is_artwork_upload_enabled() is False


def test_a_seasons_job_takes_that_seasons_cards_only(test_db):
    svc = _svc(test_db)
    art = [{"asset_type": "main", "artwork_type": "logo"}, {"asset_type": "episode", "season_number": 1}, {"asset_type": "episode", "season_number": 2}]
    assert svc._cards_of_season(art, None) == art
    assert svc._cards_of_season(art, 2) == [art[0], art[2]]


def test_card_coverage_lists_each_shows_episodes_and_the_ones_with_a_card(test_db, tmp_path, monkeypatch):
    server = _CardServer()
    server.get_library_episodes = lambda library_key: list(server.episodes)
    svc = _svc(test_db)
    index = {"movies": {}, "shows": {"andor": [server.show], "id:tvdb:393189": [server.show]}, "collections": {}}
    monkeypatch.setattr(svc, "_prepare_upload_context", lambda: (None, tmp_path, index, []))
    monkeypatch.setattr(svc, "_resolve_index_candidates", lambda index_map, *a, **k: [server.show] if index_map is index["shows"] else [])
    monkeypatch.setattr(svc, "_dedupe_plex_items", lambda items: list(items))
    _card_show(tmp_path, "poster.jpg", "S01E01.jpg", "S02E01.png", "S05E01.jpg", "S01E02_background.jpg")

    rows = svc.card_coverage()

    assert len(rows) == 1
    assert rows[0]["title"] == "Andor" and rows[0]["provider_ids"] == {"tvdb": "393189"}
    assert rows[0]["episodes"] == {(1, 1), (1, 2), (2, 1)} and rows[0]["carded"] == {(1, 1), (2, 1), (5, 1)}

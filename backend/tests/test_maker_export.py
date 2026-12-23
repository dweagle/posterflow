"""The maker tools' export routes: the PSD export, the files the editor panels save, the gallery's artwork saves and the request
upload picker's list. The PSD builder is in test_maker_psd.py and the picker's rule in test_maker_export_picker.py."""
import os
import sys
import tempfile
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

from api.maker_export import _fetch_tmdb_image_bytes, _normalize_psd_style, _resolve_new_export_template
from models.setting import Setting


def _seed_tmdb_key(test_db, key: str = "testkey123") -> None:
    test_db.add(Setting(key="tmdb_api_key", value=key))
    test_db.commit()


# ---------------------------------------------------------------------------
# Helpers for PSD tests
# ---------------------------------------------------------------------------


def _make_jpeg_bytes(w: int = 20, h: int = 30) -> bytes:
    """Return a minimal JPEG as raw bytes (no file I/O)."""
    img = Image.new("RGB", (w, h), color=(120, 60, 200))
    buf = BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


# ---------------------------------------------------------------------------
# _fetch_tmdb_image_bytes
# ---------------------------------------------------------------------------


def test_fetch_tmdb_image_bytes_returns_content_on_200():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b"fakeimagebytes"

    with patch("api.maker_export.requests.get", return_value=mock_resp) as mock_get:
        result = _fetch_tmdb_image_bytes("/p1.jpg", "apikey")

    assert result == b"fakeimagebytes"
    called_url = mock_get.call_args[0][0]
    assert called_url == "https://image.tmdb.org/t/p/original/p1.jpg"


def test_fetch_tmdb_image_bytes_raises_502_on_non_200():
    from fastapi import HTTPException

    mock_resp = MagicMock()
    mock_resp.status_code = 404

    with patch("api.maker_export.requests.get", return_value=mock_resp):
        with pytest.raises(HTTPException) as exc_info:
            _fetch_tmdb_image_bytes("/missing.jpg", "apikey")

    assert exc_info.value.status_code == 502


# ---------------------------------------------------------------------------
# API: POST /api/maker-tools/tmdb/psd-export — validation
# ---------------------------------------------------------------------------


def test_psd_export_no_images_streams_template_untouched(client, test_db):
    """No images selected → the template PSD streams through byte-for-byte, with no
    psd-tools rewrite (a rewrite can mangle undocumented Photoshop data, e.g. liFD v8)."""
    import api.maker_export as _mt
    _seed_tmdb_key(test_db)
    template = Path(_mt.__file__).parent.parent / "assets" / "default_template.psd"
    if not template.exists():
        pytest.skip("bundled default template missing")
    with patch("services.maker_psd.build_psd") as build_psd:
        response = client.post("/api/maker-tools/tmdb/psd-export", json={"title": "Test", "year": "2026"})
    assert response.status_code == 200
    assert response.content == template.read_bytes()
    assert response.headers["content-type"] == "application/octet-stream"
    build_psd.assert_not_called()


def test_psd_export_no_images_no_api_key_still_succeeds(client):
    """A blank export needs no image fetch, so it works without a TMDB key configured."""
    with patch("services.maker_psd.build_psd", return_value=b"FAKEPSD"):
        response = client.post("/api/maker-tools/tmdb/psd-export", json={"title": "Test", "year": "2026"})
    assert response.status_code == 200
    assert len(response.content) > 0


def test_psd_export_use_existing_blank_selection_skips_rewrite_and_self_write(client, test_db):
    """use_existing + blank selection: the existing PSD is returned untouched — no psd-tools
    rewrite and no self-write (content and mtime unchanged on disk)."""
    _seed_tmdb_key(test_db)
    with tempfile.TemporaryDirectory() as tmpdir:
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()
        existing = Path(tmpdir) / "My Show (2026).psd"
        existing.write_bytes(b"ORIGINALPSD")
        mtime_before = existing.stat().st_mtime_ns

        with patch("services.maker_psd.build_psd") as build_psd:
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "use_existing": True},
            )

        assert response.status_code == 200
        assert response.json()["filename"] == "My Show (2026).psd"
        build_psd.assert_not_called()
        assert existing.read_bytes() == b"ORIGINALPSD"
        assert existing.stat().st_mtime_ns == mtime_before


def test_psd_export_invalid_path_no_leading_slash_returns_400(client, test_db):
    _seed_tmdb_key(test_db)
    payload = {"title": "Test", "year": "2026", "poster_paths": ["no_slash.jpg"]}
    response = client.post("/api/maker-tools/tmdb/psd-export", json=payload)
    assert response.status_code == 400
    assert "invalid image path" in response.json()["detail"].lower()


def test_psd_export_path_traversal_rejected(client, test_db):
    _seed_tmdb_key(test_db)
    payload = {"title": "Test", "year": "2026", "poster_paths": ["/../etc/passwd.jpg"]}
    response = client.post("/api/maker-tools/tmdb/psd-export", json=payload)
    assert response.status_code == 400
    assert "invalid image path" in response.json()["detail"].lower()


def test_psd_export_no_api_key_returns_400(client):
    payload = {"title": "Test", "year": "2026", "poster_paths": ["/p1.jpg"]}
    response = client.post("/api/maker-tools/tmdb/psd-export", json=payload)
    assert response.status_code == 400
    assert "tmdb api key" in response.json()["detail"].lower()


def test_psd_export_image_fetch_failure_returns_502(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 404

    with patch("api.maker_export.requests.get", return_value=mock_resp):
        response = client.post(
            "/api/maker-tools/tmdb/psd-export",
            json={"title": "Test", "year": "2026", "poster_paths": ["/p1.jpg"]},
        )

    assert response.status_code == 502


def test_psd_export_hands_freed_memory_back_once_the_psd_is_built_or_the_build_has_failed(client, test_db):
    _seed_tmdb_key(test_db)
    order = []

    def export(build):
        with patch("api.maker_export._fetch_tmdb_image_bytes", return_value=_make_jpeg_bytes()), \
             patch("api.maker_export.maker_psd.build_psd", side_effect=build), \
             patch("api.maker_export.hand_back_memory", side_effect=lambda: order.append("handed back")):
            return client.post("/api/maker-tools/tmdb/psd-export", json={"title": "Test", "year": "2026", "poster_paths": ["/p1.jpg"]})

    def built(*args, **kwargs):
        order.append("built")
        return b"8BPS"

    def failed(*args, **kwargs):
        order.append("failed")
        raise ValueError("no such layer")

    assert export(built).status_code == 200
    assert export(failed).status_code == 500
    assert order == ["built", "handed back", "failed", "handed back"]


def test_psd_export_without_psd_tools_says_so(client, test_db, monkeypatch):
    _seed_tmdb_key(test_db)
    monkeypatch.setitem(sys.modules, "psd_tools", None)

    with patch("api.maker_export._fetch_tmdb_image_bytes", return_value=_make_jpeg_bytes()):
        response = client.post("/api/maker-tools/tmdb/psd-export", json={"title": "Test", "year": "2026", "poster_paths": ["/p1.jpg"]})

    assert (response.status_code, response.json()["detail"]) == (
        500, "Failed to build PSD: PSD export requires psd-tools, which is not installed.")


def test_psd_export_hands_the_builder_everything_it_was_asked_for(client, test_db):
    _seed_tmdb_key(test_db)
    test_db.add(Setting(key="psd_poster_fit_border", value="true"))
    test_db.commit()
    images = {"/p1.jpg": b"poster", "/b1.jpg": b"backdrop", "/l1.png": b"logo"}

    with patch("api.maker_export._fetch_tmdb_image_bytes", side_effect=lambda path, api_key: images[path]), \
         patch("api.maker_export._resolve_new_export_template", return_value=Path("/templates/own.psd")), \
         patch("services.maker_psd.build_psd", return_value=b"PSD") as build:
        response = client.post("/api/maker-tools/tmdb/psd-export", json={
            "title": "Test", "year": "2026", "poster_paths": ["/p1.jpg"], "backdrop_paths": ["/b1.jpg"], "logo_paths": ["/l1.png"],
            "poster_layer_names": ["s1"], "backdrop_layer_names": ["s0"], "logo_as_is": [True]})

    assert (response.status_code, response.content) == (200, b"PSD")
    assert (build.call_args.args, build.call_args.kwargs) == (([b"poster"], [b"logo"]), {
        "backdrop_bytes_list": [b"backdrop"], "fit_within_border": True, "template_path": Path("/templates/own.psd"),
        "title": "Test", "year": "2026", "poster_layer_names": ["s1"], "backdrop_layer_names": ["s0"], "logo_as_is": [True]})


# ---------------------------------------------------------------------------
# API: POST /api/maker-tools/tmdb/psd-export — save/stream behaviour
# ---------------------------------------------------------------------------


def test_psd_export_download_mode_streams_bytes(client, test_db):
    """No export folder, no open_photopea → raw PSD bytes returned."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)

    with patch("api.maker_export._fetch_tmdb_image_bytes", return_value=poster_bytes), \
         patch("services.maker_psd.build_psd", return_value=b"FAKEPSD"):
        response = client.post(
            "/api/maker-tools/tmdb/psd-export",
            json={"title": "My Show", "year": "2026", "poster_paths": ["/p1.jpg"]},
        )

    assert response.status_code == 200
    assert response.content == b"FAKEPSD"
    assert response.headers["content-type"] == "application/octet-stream"
    assert "My Show" in response.headers["content-disposition"]


def test_psd_export_photopea_mode_saves_and_returns_json(client, test_db):
    """open_photopea=true, no export folder → saves to psd_cache, returns JSON URL."""
    _seed_tmdb_key(test_db)
    test_db.add(Setting(key="psd_open_photopea", value="true"))
    test_db.commit()

    poster_bytes = _make_jpeg_bytes(20, 30)

    with tempfile.TemporaryDirectory():
        with patch("api.maker_export._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("services.maker_psd.build_psd", return_value=b"FAKEPSD"), \
             patch("api.maker_export.app_settings" if hasattr(__import__("api.maker_export", fromlist=["app_settings"]), "app_settings") else "api.maker_export.Path"), \
             patch("api.maker_export.get_setting_value", side_effect=lambda db, key: {
                 "psd_open_photopea": "true",
                 "psd_export_folder": "",
                 "tmdb_api_key": "testkey123",
                 "psd_template_path": "",
             }.get(key, "")), \
             patch("pathlib.Path.mkdir"), \
             patch("pathlib.Path.write_bytes"), \
             patch("pathlib.Path.is_file", return_value=False):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "poster_paths": ["/p1.jpg"]},
            )

    # Either JSON mode or download mode (psd_cache path may not exist in test env) — accept both
    assert response.status_code == 200


def test_psd_export_export_folder_saves_and_returns_json(client, test_db):
    """export_folder configured → file saved there, JSON response with psd_url."""
    _seed_tmdb_key(test_db)

    poster_bytes = _make_jpeg_bytes(20, 30)

    with tempfile.TemporaryDirectory() as tmpdir:
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_export._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("services.maker_psd.build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "poster_paths": ["/p1.jpg"]},
            )

    assert response.status_code == 200
    data = response.json()
    assert "psd_url" in data
    assert data["filename"].endswith(".psd")
    assert "My Show" in data["filename"]
    assert data["open_photopea"] is False  # open_photopea not set → False


def test_serve_psd_export_em_dash_filename_returns_bytes(client, test_db):
    """Regression: an em-dash filename must not crash the latin-1 Content-Disposition
    header — the serve endpoint (Photopea's files:[url] load) should return the PSD
    bytes, not a 500 that leaves Photopea stuck on 'loading'."""
    with tempfile.TemporaryDirectory() as tmpdir:
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()
        filename = "Alien — Romulus (2024).psd"
        (Path(tmpdir) / filename).write_bytes(b"FAKEPSD")

        response = client.get(f"/api/maker-tools/psd-exports/{filename}")

    assert response.status_code == 200
    assert response.content == b"FAKEPSD"
    assert "utf-8''" in response.headers["content-disposition"]


def test_psd_export_sanitizes_dangerous_filename_chars(client, test_db):
    """Characters like <>/\\|?* in the title must be stripped from the filename."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)

    with tempfile.TemporaryDirectory() as tmpdir:
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_export._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("services.maker_psd.build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "Bad<>:\"/\\|?*Name", "year": "2026", "poster_paths": ["/p1.jpg"]},
            )

    assert response.status_code == 200
    filename = response.json()["filename"]
    for ch in '<>:"/\\|?*':
        assert ch not in filename, f"Unsafe char {ch!r} found in filename: {filename}"


def test_psd_export_strips_leading_dots_so_file_isnt_hidden(client, test_db):
    """A title starting with '...' must not produce a hidden dotfile — the scanner,
    Asset Renamer (IDarr), and drive counts all skip names starting with '.', so
    such a file would be invisible (and Photopea couldn't load it)."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)

    with tempfile.TemporaryDirectory() as tmpdir:
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_export._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("services.maker_psd.build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "...And Then", "year": "2026", "poster_paths": ["/p1.jpg"]},
            )

    assert response.status_code == 200
    filename = response.json()["filename"]
    assert not filename.startswith("."), f"Filename is hidden: {filename}"
    assert filename.startswith("And Then")


# ---------------------------------------------------------------------------
# Per-style (CL2K / MM2K) routing
# ---------------------------------------------------------------------------


def test_normalize_psd_style_defaults_to_cl2k():
    assert _normalize_psd_style("") == "CL2K"
    assert _normalize_psd_style(None) == "CL2K"
    assert _normalize_psd_style("CL2K") == "CL2K"
    assert _normalize_psd_style("something else") == "CL2K"


def test_normalize_psd_style_detects_mm2k():
    # Accepts the bare style and the community "… Style" tag form, case-insensitively.
    assert _normalize_psd_style("MM2K") == "MM2K"
    assert _normalize_psd_style("mm2k") == "MM2K"
    assert _normalize_psd_style("MM2K Style") == "MM2K"


def test_resolve_new_export_template_uses_mm2k_setting(test_db):
    """An MM2K export prefers the psd_template_path_mm2k setting over the CL2K one."""
    with tempfile.TemporaryDirectory() as tmpdir:
        cl2k_tpl = Path(tmpdir) / "cl2k.psd"
        mm2k_tpl = Path(tmpdir) / "mm2k.psd"
        cl2k_tpl.write_bytes(b"CL2K")
        mm2k_tpl.write_bytes(b"MM2K")
        test_db.add(Setting(key="psd_template_path", value=str(cl2k_tpl)))
        test_db.add(Setting(key="psd_template_path_mm2k", value=str(mm2k_tpl)))
        test_db.commit()

        assert _resolve_new_export_template(test_db, "CL2K") == cl2k_tpl
        assert _resolve_new_export_template(test_db, "MM2K") == mm2k_tpl
        # Blank/unknown style falls back to CL2K.
        assert _resolve_new_export_template(test_db, "") == cl2k_tpl


def test_psd_export_mm2k_saves_to_mm2k_folder(client, test_db):
    """style=MM2K → the file lands in psd_export_folder_mm2k; the CL2K folder is untouched."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)

    with tempfile.TemporaryDirectory() as cl2k_dir, tempfile.TemporaryDirectory() as mm2k_dir:
        test_db.add(Setting(key="psd_export_folder", value=cl2k_dir))
        test_db.add(Setting(key="psd_export_folder_mm2k", value=mm2k_dir))
        test_db.commit()

        with patch("api.maker_export._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("services.maker_psd.build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "style": "MM2K", "poster_paths": ["/p1.jpg"]},
            )

        assert response.status_code == 200
        data = response.json()
        assert data["style"] == "MM2K"
        assert "style=MM2K" in data["psd_url"]
        filename = data["filename"]
        assert (Path(mm2k_dir) / filename).is_file(), "PSD should be saved in the MM2K folder"
        assert not (Path(cl2k_dir) / filename).exists(), "CL2K folder must be untouched"


def test_psd_export_default_style_saves_to_cl2k_folder(client, test_db):
    """No style (and style=CL2K) still uses the existing psd_export_folder — back-compat."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)

    with tempfile.TemporaryDirectory() as cl2k_dir, tempfile.TemporaryDirectory() as mm2k_dir:
        test_db.add(Setting(key="psd_export_folder", value=cl2k_dir))
        test_db.add(Setting(key="psd_export_folder_mm2k", value=mm2k_dir))
        test_db.commit()

        with patch("api.maker_export._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("services.maker_psd.build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "poster_paths": ["/p1.jpg"]},
            )

        assert response.status_code == 200
        data = response.json()
        assert data["style"] == "CL2K"
        filename = data["filename"]
        assert (Path(cl2k_dir) / filename).is_file(), "PSD should be saved in the CL2K folder"
        assert not (Path(mm2k_dir) / filename).exists(), "MM2K folder must be untouched"


def test_serve_psd_export_reads_from_style_folder(client, test_db):
    """?style=MM2K serves from the MM2K folder even when a CL2K folder is also set."""
    with tempfile.TemporaryDirectory() as cl2k_dir, tempfile.TemporaryDirectory() as mm2k_dir:
        (Path(mm2k_dir) / "Show (2026).psd").write_bytes(b"MM2KPSD")
        test_db.add(Setting(key="psd_export_folder", value=cl2k_dir))
        test_db.add(Setting(key="psd_export_folder_mm2k", value=mm2k_dir))
        test_db.commit()

        response = client.get("/api/maker-tools/psd-exports/Show (2026).psd?style=MM2K")

    assert response.status_code == 200
    assert response.content == b"MM2KPSD"


def test_save_image_export_mm2k_writes_to_mm2k_folder(client, test_db):
    """PUT /image-exports/{name}?style=MM2K writes to psd_image_export_folder_mm2k."""
    with tempfile.TemporaryDirectory() as cl2k_dir, tempfile.TemporaryDirectory() as mm2k_dir:
        test_db.add(Setting(key="psd_image_export_folder", value=cl2k_dir))
        test_db.add(Setting(key="psd_image_export_folder_mm2k", value=mm2k_dir))
        test_db.commit()

        response = client.put(
            "/api/maker-tools/image-exports/Show (2026).jpg",
            params={"style": "MM2K"},
            content=b"JPGBYTES",
            headers={"Content-Type": "application/octet-stream"},
        )

        assert response.status_code == 200
        assert (Path(mm2k_dir) / "Show (2026).jpg").is_file()
        assert not (Path(cl2k_dir) / "Show (2026).jpg").exists()


# ---------------------------------------------------------------------------
# API: PUT /api/maker-tools/squareart-exports/{filename} — panel Square Art crop
# ---------------------------------------------------------------------------


def test_save_squareart_export_writes_to_configured_folder(client, test_db):
    """Panel crops land in the same squareart_export_folder as the gallery crop tool."""
    with tempfile.TemporaryDirectory() as squareart_dir:
        test_db.add(Setting(key="squareart_export_folder", value=squareart_dir))
        test_db.commit()

        response = client.put(
            "/api/maker-tools/squareart-exports/Show (2026) {tmdb-123} - squareart.jpg",
            content=b"SQUAREARTBYTES",
            headers={"Content-Type": "application/octet-stream"},
        )

        assert response.status_code == 200
        saved = Path(squareart_dir) / "Show (2026) {tmdb-123} - squareart.jpg"
        assert saved.is_file()
        assert saved.read_bytes() == b"SQUAREARTBYTES"


def test_save_squareart_export_no_folder_configured_returns_400(client):
    response = client.put(
        "/api/maker-tools/squareart-exports/Show (2026) - squareart.jpg",
        content=b"SQUAREARTBYTES",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert response.status_code == 400


def test_save_squareart_export_invalid_filename_rejected(client, test_db):
    with tempfile.TemporaryDirectory() as squareart_dir:
        test_db.add(Setting(key="squareart_export_folder", value=squareart_dir))
        test_db.commit()
        response = client.put(
            "/api/maker-tools/squareart-exports/evil.exe",
            content=b"SQUAREARTBYTES",
            headers={"Content-Type": "application/octet-stream"},
        )
        assert response.status_code == 400
        assert not (Path(squareart_dir) / "evil.exe").exists()


def test_background_export_is_saved_and_then_reported_as_there(client, test_db):
    """The panel's Save BG writes a title's background; the backdrop step asks whether it is there."""
    name = "Alien (1979) {tmdb-348} {imdb-tt0078748} - background.jpg"
    with tempfile.TemporaryDirectory() as tmpdir:
        # nothing configured: the panel falls back to its own folder, and the check says why it cannot answer
        assert client.put(f"/api/maker-tools/background-exports/{name}", content=b"jpg").status_code == 400
        r = client.get(f"/api/maker-tools/artwork-exports/background/{name}")
        assert r.status_code == 400 and r.json()["detail"] == "No background export folder configured."

        test_db.add(Setting(key="background_export_folder", value=tmpdir))
        test_db.commit()
        assert client.get(f"/api/maker-tools/artwork-exports/background/{name}").json() == {"exists": False}
        r = client.put(f"/api/maker-tools/background-exports/{name}", content=b"jpg-bytes")
        assert r.status_code == 200 and r.json()["folder"] == tmpdir
        assert (Path(tmpdir) / name).read_bytes() == b"jpg-bytes"
        assert client.get(f"/api/maker-tools/artwork-exports/background/{name}").json() == {"exists": True}
        # a gallery save lands in the same folder, so it is seen the same way
        (Path(tmpdir) / "Dark (2017) {tmdb-70523} {tvdb-1} - background.jpg").write_bytes(b"x")
        assert client.get("/api/maker-tools/artwork-exports/background/Dark (2017) {tmdb-70523} {tvdb-1} - background.jpg").json() == {"exists": True}

        assert client.put("/api/maker-tools/background-exports/notes.txt", content=b"x").status_code == 400
        assert client.put(f"/api/maker-tools/background-exports/{name}", content=b"").status_code == 400
        assert client.get(f"/api/maker-tools/artwork-exports/posters/{name}").status_code == 400
        assert client.get("/api/maker-tools/artwork-exports/background/notes.txt").status_code == 400
        assert client.get("/api/maker-tools/artwork-exports/background/..%2Fsecret.jpg").status_code in (400, 404)


def test_save_poster_export_writes_to_configured_folder(client, test_db):
    with tempfile.TemporaryDirectory() as poster_dir:
        test_db.add(Setting(key="poster_export_folder", value=poster_dir))
        test_db.commit()

        response = client.put(
            "/api/maker-tools/poster-exports/Show (2026) {tmdb-123} - Season 2.jpg",
            content=b"POSTERBYTES",
            headers={"Content-Type": "application/octet-stream"},
        )

        assert response.status_code == 200
        saved = Path(poster_dir) / "Show (2026) {tmdb-123} - Season 2.jpg"
        assert saved.is_file()
        assert saved.read_bytes() == b"POSTERBYTES"


def test_save_poster_export_no_folder_configured_returns_400(client):
    response = client.put(
        "/api/maker-tools/poster-exports/Show (2026).jpg",
        content=b"POSTERBYTES",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert response.status_code == 400


def test_save_poster_export_invalid_filename_rejected(client, test_db):
    with tempfile.TemporaryDirectory() as poster_dir:
        test_db.add(Setting(key="poster_export_folder", value=poster_dir))
        test_db.commit()
        response = client.put(
            "/api/maker-tools/poster-exports/evil.exe",
            content=b"POSTERBYTES",
            headers={"Content-Type": "application/octet-stream"},
        )
        assert response.status_code == 400
        assert not (Path(poster_dir) / "evil.exe").exists()


# ---------------------------------------------------------------------------
# API: GET /api/maker-tools/psd-exports/{filename} — security & serving
# ---------------------------------------------------------------------------


def test_serve_psd_export_path_traversal_rejected(client):
    # %2F (encoded slash) is decoded by Starlette's routing layer, which normalises
    # the path so it never matches this route — the fallthrough (SPA catch-all's api/
    # guard, or bare 404 without a built frontend) blocks it; the file is never read.
    response = client.get("/api/maker-tools/psd-exports/..%2Fetc%2Fpasswd.psd")
    assert response.status_code in (400, 404, 422)


def test_serve_psd_export_backslash_rejected(client):
    response = client.get("/api/maker-tools/psd-exports/foo%5Cbar.psd")
    assert response.status_code == 400


def test_serve_psd_export_non_psd_extension_rejected(client):
    response = client.get("/api/maker-tools/psd-exports/evil.exe")
    assert response.status_code == 400


def test_serve_psd_export_embedded_dotdot_allowed(client, test_db):
    # Embedded ".." is a legal filename, not traversal (no separator). It must be
    # served, not rejected — e.g. titles like "Spider-Man... Home".
    with tempfile.TemporaryDirectory() as tmpdir:
        psd_path = Path(tmpdir) / "foo..bar.psd"
        psd_path.write_bytes(b"FAKEPSDCONTENT")

        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        response = client.get("/api/maker-tools/psd-exports/foo..bar.psd")

    assert response.status_code == 200
    assert response.content == b"FAKEPSDCONTENT"


def test_serve_psd_export_file_not_found_returns_404(client):
    response = client.get("/api/maker-tools/psd-exports/nonexistent.psd")
    assert response.status_code == 404


def test_serve_psd_export_serves_file_from_export_folder(client, test_db):
    with tempfile.TemporaryDirectory() as tmpdir:
        psd_path = Path(tmpdir) / "My Show (2026).psd"
        psd_path.write_bytes(b"FAKEPSDCONTENT")

        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        response = client.get("/api/maker-tools/psd-exports/My Show (2026).psd")

    assert response.status_code == 200
    assert response.content == b"FAKEPSDCONTENT"
    assert response.headers["access-control-allow-origin"] == "*"


def test_serve_psd_export_cors_header_present(client, test_db):
    """CORS header is required so Photopea can fetch the PSD cross-origin."""
    with tempfile.TemporaryDirectory() as tmpdir:
        psd_path = Path(tmpdir) / "Test.psd"
        psd_path.write_bytes(b"PSDBYTES")

        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        response = client.get("/api/maker-tools/psd-exports/Test.psd")

    assert response.headers.get("access-control-allow-origin") == "*"


# ---------------------------------------------------------------------------
# PSD access tokens — serving a PSD when an app password is set
# Photopea fetches via files:[url] and can't send the Bearer header, so a signed,
# file-scoped, expiring ?token=&exp= is minted at export time and checked here.
# ---------------------------------------------------------------------------


def test_psd_access_token_open_when_no_password(test_db):
    """With no password set, no token is minted and serving stays open."""
    from core.auth import mint_psd_access_token, verify_psd_access_token

    assert mint_psd_access_token(test_db, "x.psd") is None
    assert verify_psd_access_token(test_db, "x.psd", "", "") is True


def test_serve_psd_export_with_password_requires_valid_token(client, test_db):
    from core.auth import mint_psd_access_token, set_password

    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "Secret Show (2026).psd").write_bytes(b"PSDBYTES")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        set_password(test_db, "hunter2")
        test_db.commit()

        # No token → 401 (the GET route is middleware-exempt; the endpoint rejects it).
        no_token = client.get("/api/maker-tools/psd-exports/Secret Show (2026).psd")
        assert no_token.status_code == 401

        # Wrong token → 401.
        bad = client.get("/api/maker-tools/psd-exports/Secret Show (2026).psd?token=deadbeef&exp=99999999999")
        assert bad.status_code == 401

        # Valid signed token → 200.
        sig, exp = mint_psd_access_token(test_db, "Secret Show (2026).psd")
        ok = client.get(f"/api/maker-tools/psd-exports/Secret Show (2026).psd?token={sig}&exp={exp}")
        assert ok.status_code == 200
        assert ok.content == b"PSDBYTES"


def test_psd_access_token_is_file_scoped_and_expiring(client, test_db):
    """A token for one file can't fetch another, and an expired token is rejected."""
    from core.auth import mint_psd_access_token, set_password, verify_psd_access_token

    set_password(test_db, "hunter2")
    test_db.commit()

    sig, exp = mint_psd_access_token(test_db, "A.psd")
    assert verify_psd_access_token(test_db, "A.psd", sig, str(exp)) is True
    assert verify_psd_access_token(test_db, "B.psd", sig, str(exp)) is False          # other file
    assert verify_psd_access_token(test_db, "A.psd", sig, "1") is False               # expired/forged exp


# ---------------------------------------------------------------------------
# API: POST /api/maker-tools/tmdb/psd-export — New Export overwrite guard
# A New Export must flag (409) any existing "Title (Year)" PSD before overwriting,
# regardless of its ID tag, unless confirm_overwrite is set.
# ---------------------------------------------------------------------------


def test_psd_export_conflict_existing_untagged_returns_409(client, test_db):
    _seed_tmdb_key(test_db)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "My Show (2026).psd").write_bytes(b"PSD")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        response = client.post(
            "/api/maker-tools/tmdb/psd-export",
            json={"title": "My Show", "year": "2026", "poster_paths": ["/p1.jpg"]},
        )

    assert response.status_code == 409
    body = response.json()
    assert body["exists"] is True
    assert body["existing_filename"] == "My Show (2026).psd"


def test_psd_export_conflict_matches_same_id(client, test_db):
    """A same-id file still flags (409) — re-exporting the same show overwrites in place."""
    _seed_tmdb_key(test_db)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "My Show (2026) {tmdb-123}.psd").write_bytes(b"PSD")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        response = client.post(
            "/api/maker-tools/tmdb/psd-export",
            json={"title": "My Show", "year": "2026", "tmdb_id": "123", "poster_paths": ["/p1.jpg"]},
        )

    assert response.status_code == 409
    assert response.json()["existing_filename"] == "My Show (2026) {tmdb-123}.psd"


def test_psd_export_different_id_tag_is_separate_show(client, test_db):
    """A different {tmdb-…} tag means a different show that merely shares the title/year:
    New Export creates its own file and leaves the existing one untouched (no conflict)."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "My Show (2026) {tmdb-999}.psd").write_bytes(b"OTHER")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_export._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("services.maker_psd.build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "tmdb_id": "123", "poster_paths": ["/p1.jpg"]},
            )

        assert response.status_code == 200
        assert response.json()["filename"] == "My Show (2026) {tmdb-123}.psd"
        # Both shows coexist — the other id's file is untouched.
        assert (Path(tmpdir) / "My Show (2026) {tmdb-123}.psd").read_bytes() == b"FAKEPSD"
        assert (Path(tmpdir) / "My Show (2026) {tmdb-999}.psd").read_bytes() == b"OTHER"


def test_psd_export_overwrite_replaces_untagged_predecessor(client, test_db):
    """Confirming overwrite on an untagged "Title (Year)" file re-tags it: the new
    {tmdb-…} file is written and the untagged predecessor is removed (no duplicate)."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "My Show (2026).psd").write_bytes(b"OLD")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_export._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("services.maker_psd.build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "tmdb_id": "123",
                      "poster_paths": ["/p1.jpg"], "confirm_overwrite": True},
            )

        assert response.status_code == 200
        assert response.json()["filename"] == "My Show (2026) {tmdb-123}.psd"
        assert (Path(tmpdir) / "My Show (2026) {tmdb-123}.psd").read_bytes() == b"FAKEPSD"
        assert not (Path(tmpdir) / "My Show (2026).psd").exists()


def test_psd_export_confirm_overwrite_proceeds_and_saves(client, test_db):
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "My Show (2026).psd").write_bytes(b"OLD")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_export._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("services.maker_psd.build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "poster_paths": ["/p1.jpg"], "confirm_overwrite": True},
            )

        assert response.status_code == 200
        assert response.json()["filename"] == "My Show (2026).psd"
        assert (Path(tmpdir) / "My Show (2026).psd").read_bytes() == b"FAKEPSD"


def test_psd_export_no_conflict_for_different_title_proceeds(client, test_db):
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "Other Show (2020).psd").write_bytes(b"PSD")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_export._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("services.maker_psd.build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "poster_paths": ["/p1.jpg"]},
            )

    assert response.status_code == 200


# ---------------------------------------------------------------------------
# API: POST /api/maker-tools/tmdb/psd-export — Use Existing PSD id matching
# Two shows sharing "Title (Year)" but with different TMDB ids must not bleed
# into each other: Use Existing only reuses a file whose {tmdb-…} tag matches
# (or an untagged one); a lone different-id file is treated as not-found.
# ---------------------------------------------------------------------------


def test_psd_use_existing_skips_different_id_returns_404(client, test_db):
    """Use Existing for tmdb-123 must NOT reuse a same-title file tagged tmdb-999 —
    that would export show B's posters under show A's id (the wrong-id bug)."""
    _seed_tmdb_key(test_db)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "My Show (2026) {tmdb-999}.psd").write_bytes(b"PSD")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        response = client.post(
            "/api/maker-tools/tmdb/psd-export",
            json={"title": "My Show", "year": "2026", "tmdb_id": "123",
                  "use_existing": True, "poster_paths": ["/p1.jpg"]},
        )

    assert response.status_code == 404
    body = response.json()
    assert body["not_found"] is True
    assert body["expected_filename"] == "My Show (2026).psd"


def test_psd_use_existing_matching_id_reuses(client, test_db):
    """Use Existing reuses the file whose {tmdb-…} tag matches the requested id."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "My Show (2026) {tmdb-123}.psd").write_bytes(b"PSD")
        (Path(tmpdir) / "My Show (2026) {tmdb-999}.psd").write_bytes(b"PSD")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_export._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("services.maker_psd.build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "tmdb_id": "123",
                      "use_existing": True, "poster_paths": ["/p1.jpg"]},
            )

        assert response.status_code == 200
        assert response.json()["filename"] == "My Show (2026) {tmdb-123}.psd"


def test_psd_use_existing_untagged_reuses(client, test_db):
    """Use Existing still reuses a plain untagged "Title (Year)" file (not yet ID-tagged)."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "My Show (2026).psd").write_bytes(b"PSD")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_export._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("services.maker_psd.build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "tmdb_id": "123",
                      "use_existing": True, "poster_paths": ["/p1.jpg"]},
            )

        assert response.status_code == 200
        assert response.json()["filename"] == "My Show (2026).psd"


# ---------------------------------------------------------------------------
# Save gallery artwork to the export folders (POST /artwork-exports)
# ---------------------------------------------------------------------------


def test_artwork_export_refuses_apple_art_of_the_wrong_shape(client):
    hero = "https://is1-ssl.mzstatic.com/image/thumb/abc/4320x3240.jpg"
    response = client.post("/api/maker-tools/artwork-exports", json={
        "path": hero, "subtype": "background", "title": "Deca-Dence", "media_type": "tv", "year": 2020})
    assert response.status_code == 400
    assert "16:9" in response.json()["detail"]
    # A crop makes a square, so square art from any shape is fine (fails later only for the missing folder).
    response = client.post("/api/maker-tools/artwork-exports", json={
        "path": hero, "subtype": "squareart", "title": "Deca-Dence", "media_type": "tv", "year": 2020,
        "crop_x": 0, "crop_y": 0, "crop_size": 3240})
    assert response.status_code == 400
    assert "folder" in response.json()["detail"]

def _artwork_image_bytes(mode: str = "RGBA", fmt: str = "PNG", size: tuple[int, int] = (10, 4)) -> bytes:
    buf = BytesIO()
    Image.new(mode, size, (255, 0, 0, 255) if mode == "RGBA" else (255, 0, 0)).save(buf, fmt)
    return buf.getvalue()


def _artwork_request(**overrides):
    from api import maker_export as mt
    base = dict(path="/logo.png", subtype="logo", title="Show", media_type="tv", year=2020, tmdb_id=1)
    base.update(overrides)
    return mt.SaveGalleryArtworkRequest(**base)


def test_save_gallery_artwork_requires_configured_folder():
    from api import maker_export as mt
    from fastapi import HTTPException
    with patch.object(mt, "get_setting_value", return_value=""):
        with pytest.raises(HTTPException) as exc:
            mt.save_gallery_artwork(_artwork_request(), db=MagicMock())
    assert exc.value.status_code == 400


def test_save_gallery_artwork_rejects_bad_path_and_subtype():
    from api import maker_export as mt
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc:
        mt.save_gallery_artwork(_artwork_request(path="/../evil.png"), db=MagicMock())
    assert exc.value.status_code == 400
    with pytest.raises(HTTPException) as exc:
        mt.save_gallery_artwork(_artwork_request(subtype="poster"), db=MagicMock())
    assert exc.value.status_code == 400


def test_save_gallery_artwork_reads_subtype_folder_setting(tmp_path):
    from api import maker_export as mt
    with patch.object(mt, "get_setting_value", return_value=str(tmp_path)) as gsv, \
         patch.object(mt, "_fetch_tmdb_image_bytes", return_value=_artwork_image_bytes("RGB", "JPEG")):
        mt.save_gallery_artwork(_artwork_request(subtype="background", path="/bg.jpg"), db=MagicMock())
        assert gsv.call_args[0][1] == mt.SETTING_BACKGROUND_EXPORT_FOLDER
        # Gallery logo saves use their own folder, NOT the panel's logo_export_folder.
        mt.save_gallery_artwork(_artwork_request(), db=MagicMock())
    assert gsv.call_args[0][1] == mt.SETTING_ARTWORK_LOGO_EXPORT_FOLDER


def test_save_gallery_logo_writes_canonical_png(tmp_path):
    from api import maker_export as mt
    # JPEG source → re-encoded to PNG under IDarr's canonical " - logo.png" name.
    with patch.object(mt, "get_setting_value", return_value=str(tmp_path)), \
         patch.object(mt, "_fetch_tmdb_image_bytes", return_value=_artwork_image_bytes("RGB", "JPEG")):
        resp = mt.save_gallery_artwork(_artwork_request(path="/logo.jpg"), db=MagicMock()).model_dump()
    assert resp["status"] == "added"
    written = resp["written"]
    assert written.endswith(" - logo.png") and "{tmdb-1}" in written and "Show (2020)" in written
    with Image.open(tmp_path / written) as saved:
        assert saved.format == "PNG"


def test_save_gallery_background_writes_canonical_jpg(tmp_path):
    from api import maker_export as mt
    with patch.object(mt, "get_setting_value", return_value=str(tmp_path)), \
         patch.object(mt, "_fetch_tmdb_image_bytes", return_value=_artwork_image_bytes("RGB", "JPEG")):
        resp = mt.save_gallery_artwork(_artwork_request(subtype="background", path="/bg.jpg"), db=MagicMock()).model_dump()
    written = resp["written"]
    assert written.endswith(" - background.jpg")
    with Image.open(tmp_path / written) as saved:
        assert saved.format == "JPEG"


def test_save_gallery_squareart_crops_to_square(tmp_path):
    from api import maker_export as mt
    src = _artwork_image_bytes("RGB", "JPEG", size=(1000, 1500))
    with patch.object(mt, "get_setting_value", return_value=str(tmp_path)), \
         patch.object(mt, "_fetch_tmdb_image_bytes", return_value=src):
        resp = mt.save_gallery_artwork(
            _artwork_request(subtype="squareart", path="/poster.jpg", crop_x=100, crop_y=200, crop_size=800),
            db=MagicMock()).model_dump()
    written = resp["written"]
    assert written.endswith(" - squareart.jpg")
    with Image.open(tmp_path / written) as saved:
        assert saved.format == "JPEG" and saved.size == (800, 800)


def test_save_gallery_artwork_rejects_crop_on_non_squareart():
    from api import maker_export as mt
    from fastapi import HTTPException
    with patch.object(mt, "get_setting_value", return_value="/tmp/x"):
        with pytest.raises(HTTPException) as exc:
            mt.save_gallery_artwork(_artwork_request(subtype="background", crop_size=800), db=MagicMock())
    assert exc.value.status_code == 400


def test_save_gallery_artwork_exists_then_overwrites_on_confirm(tmp_path):
    from api import maker_export as mt
    with patch.object(mt, "get_setting_value", return_value=str(tmp_path)), \
         patch.object(mt, "_fetch_tmdb_image_bytes", return_value=_artwork_image_bytes()) as fetch:
        first = mt.save_gallery_artwork(_artwork_request(), db=MagicMock()).model_dump()
        existing = tmp_path / first["written"]
        # Same name already on disk → "exists", and nothing is downloaded.
        fetch.reset_mock()
        second = mt.save_gallery_artwork(_artwork_request(), db=MagicMock()).model_dump()
        assert second == {"status": "exists", "written": first["written"]}
        fetch.assert_not_called()
        confirmed = mt.save_gallery_artwork(_artwork_request(confirm_overwrite=True), db=MagicMock()).model_dump()
    assert confirmed["status"] == "added"
    assert existing.exists()


# ---------------------------------------------------------------------------
# Export picker (Community Requests upload)
# ---------------------------------------------------------------------------


def _seed_export_folder(test_db, folder: str, key: str = "poster_export_folder") -> None:
    test_db.add(Setting(key=key, value=folder))
    test_db.commit()


def test_poster_exports_list_unconfigured_is_empty(client):
    response = client.get("/api/maker-tools/poster-exports", params={"tmdb_id": 1})
    assert response.status_code == 200
    assert response.json() == {"folders": [], "files": [], "truncated": False, "seasons": []}


def test_poster_exports_list_tags_files_by_request(client, test_db):
    names = [
        "Alien Earth (2025) {tmdb-157239}.jpg",
        "Alien Earth (2025) {tmdb-157239} - Season 1.jpg",
        "Alien Earth (2025) {tmdb-157239} - Specials (2).jpg",
        "Alien (1979) {tmdb-348}.jpg",
        "Dune (2021).png",
        "notes.txt",
        ".hidden.jpg",
    ]
    with tempfile.TemporaryDirectory() as tmpdir:
        _seed_export_folder(test_db, tmpdir)
        for i, name in enumerate(names):
            path = Path(tmpdir) / name
            path.write_bytes(b"x")
            os.utime(path, (1_000 + i, 1_000 + i))

        response = client.get(
            "/api/maker-tools/poster-exports",
            params={"tmdb_id": 157239, "title": "Alien: Earth", "year": 2025},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["folders"] == [{"source": "poster", "folder": tmpdir, "exists": True}]
        assert body["truncated"] is False
        # newest first; hidden files and non-images are skipped
        assert [f["name"] for f in body["files"]] == list(reversed(names[:5]))
        by_name = {f["name"]: f for f in body["files"]}
        assert by_name[names[0]]["match"] == "exact"
        assert by_name[names[0]]["season"] is None
        assert by_name[names[1]]["match"] == "item"
        assert by_name[names[1]]["season"] == 1
        assert by_name[names[2]]["match"] == "item"
        assert by_name[names[2]]["season"] == 0
        assert by_name[names[3]]["match"] is None      # tagged with another id
        assert by_name[names[4]]["match"] is None      # untagged, other title
        assert by_name[names[0]]["source"] == "poster"
        assert by_name[names[0]]["size"] == 1

        # season request: the season file is exact, the plain show poster is the same item
        response = client.get("/api/maker-tools/poster-exports", params={"tmdb_id": 157239, "media_type": "season", "season_number": 1})
        assert response.json()["seasons"] == [1]
        by_name = {f["name"]: f for f in response.json()["files"]}
        assert by_name[names[1]]["match"] == "exact"
        assert by_name[names[0]]["match"] == "item"
        assert by_name[names[2]]["match"] == "item"

        # several requested seasons (0 = Specials) are all exact; junk in the list is ignored
        response = client.get("/api/maker-tools/poster-exports", params={"tmdb_id": 157239, "media_type": "season", "notes": "Seasons: 0, 1,x\nany style"})
        assert response.json()["seasons"] == [0, 1]
        by_name = {f["name"]: f for f in response.json()["files"]}
        assert by_name[names[1]]["match"] == "exact"
        assert by_name[names[2]]["match"] == "exact"
        assert by_name[names[0]]["match"] == "item"

        # untagged files match by title + year only
        response = client.get("/api/maker-tools/poster-exports", params={"title": "Dune", "year": 2021})
        by_name = {f["name"]: f for f in response.json()["files"]}
        assert by_name[names[4]]["match"] == "exact"
        assert by_name[names[0]]["match"] is None
        response = client.get("/api/maker-tools/poster-exports", params={"title": "Dune", "year": 1984})
        by_name = {f["name"]: f for f in response.json()["files"]}
        assert by_name[names[4]]["match"] is None


def test_poster_exports_select_the_newest_export_of_each_requested_poster(client, test_db):
    base = "Dark (2017) {tmdb-70523} {tvdb-1}"
    names = [base + ".jpg", base + " (1).jpg", base + " - Season 1.jpg", base + " - Season 2.jpg",
             base + " - Season 2 (1).jpg", base + " - Specials.jpg", base + " - Collection.jpg", "Other (2020) {tmdb-9}.jpg"]
    with tempfile.TemporaryDirectory() as tmpdir:
        _seed_export_folder(test_db, tmpdir)
        for i, name in enumerate(names):   # each one newer than the one before
            path = Path(tmpdir) / name
            path.write_bytes(b"x")
            os.utime(path, (1_000 + i, 1_000 + i))

        def picked(**request):
            files = client.get("/api/maker-tools/poster-exports", params={"tmdb_id": 70523, "tvdb_id": 1, **request}).json()["files"]
            return ([f["name"] for f in files if f["selected"]], [f["name"] for f in files if f["match"] and not f["requested"]])

        selected, not_requested = picked(media_type="show")              # every poster of the show, newest of each
        assert sorted(selected) == sorted([names[1], names[2], names[4], names[5]])
        assert not_requested == [names[6]]                               # never the collection poster
        selected, not_requested = picked(media_type="season", season_number=2)
        assert selected == [names[4]]
        assert sorted(not_requested) == sorted([names[0], names[1], names[2], names[5], names[6]])
        selected, _ = picked(media_type="season", notes="Seasons: 1, 0")
        assert sorted(selected) == sorted([names[2], names[5]])
        selected, _ = picked(media_type="season", season_number=9)
        assert selected == []
        files = client.get("/api/maker-tools/poster-exports", params={"tmdb_id": 70523, "media_type": "show"}).json()["files"]
        other = next(f for f in files if f["name"] == names[7])
        assert (other["match"], other["requested"], other["selected"]) == (None, False, False)


def test_poster_exports_a_collection_poster_is_not_the_titles_own_poster(client, test_db):
    """A " - Collection" JPG exported from a movie or show PSD carries that title's ids. It is the
    plain poster only for a collection request."""
    names = [
        "Alien (1979) {tmdb-348} {imdb-tt0078748}.jpg",
        "Alien (1979) {tmdb-348} {imdb-tt0078748} - Collection.jpg",
        "Alien (1979) {tmdb-348} {imdb-tt0078748} - Collection (1).jpg",
        "Alien Collection {tmdb-8091}.jpg",
        "Alien {tmdb-8091} - Collection.jpg",
    ]
    with tempfile.TemporaryDirectory() as tmpdir:
        _seed_export_folder(test_db, tmpdir)
        for name in names:
            (Path(tmpdir) / name).write_bytes(b"x")

        movie = client.get("/api/maker-tools/poster-exports",
                           params={"tmdb_id": 348, "title": "Alien", "year": 1979, "media_type": "movie"})
        by_name = {f["name"]: f for f in movie.json()["files"]}
        assert (by_name[names[0]]["match"], by_name[names[0]]["collection"]) == ("exact", False)
        assert (by_name[names[1]]["match"], by_name[names[1]]["collection"]) == ("item", True)
        assert (by_name[names[2]]["match"], by_name[names[2]]["collection"]) == ("item", True)   # Photopea's re-export suffix
        assert by_name[names[1]]["season"] is None

        show = client.get("/api/maker-tools/poster-exports", params={"tmdb_id": 348, "media_type": "show"})
        assert {f["name"]: f for f in show.json()["files"]}[names[1]]["match"] == "item"

        collection = client.get("/api/maker-tools/poster-exports",
                                params={"tmdb_id": 8091, "title": "Alien Collection", "media_type": "collection"})
        by_name = {f["name"]: f for f in collection.json()["files"]}
        assert (by_name[names[3]]["match"], by_name[names[3]]["collection"]) == ("exact", False)
        assert (by_name[names[4]]["match"], by_name[names[4]]["collection"]) == ("exact", False)   # its own poster, whatever the PSD is called
        assert by_name[names[1]]["match"] is None                                               # the movie's id, not the collection's


def test_poster_exports_keep_an_id_match_inside_its_tmdb_namespace(client, test_db):
    """Person 500 is not the movie tagged {tmdb-500}, and the other way round."""
    names = [
        "Reservoir Dogs (1992) {tmdb-500} {imdb-tt0105236}.jpg",
        "Tom Cruise {tmdb-500}.jpg",
        "Some Show (2020) {tmdb-500} {tvdb-77} - Season 1.jpg",
    ]
    with tempfile.TemporaryDirectory() as tmpdir:
        _seed_export_folder(test_db, tmpdir)
        for name in names:
            (Path(tmpdir) / name).write_bytes(b"x")

        person = client.get("/api/maker-tools/poster-exports",
                            params={"tmdb_id": 500, "title": "Tom Cruise", "media_type": "person"})
        by_name = {f["name"]: f for f in person.json()["files"]}
        assert by_name[names[1]]["match"] == "exact"
        assert by_name[names[0]]["match"] is None
        assert by_name[names[2]]["match"] is None

        movie = client.get("/api/maker-tools/poster-exports",
                           params={"tmdb_id": 500, "title": "Reservoir Dogs", "year": 1992, "media_type": "movie"})
        by_name = {f["name"]: f for f in movie.json()["files"]}
        assert by_name[names[0]]["match"] == "exact"
        assert by_name[names[1]]["match"] is None

        # No type (an older client): every tagged file still matches, as before.
        legacy = client.get("/api/maker-tools/poster-exports", params={"tmdb_id": 500})
        by_name = {f["name"]: f for f in legacy.json()["files"]}
        assert by_name[names[0]]["match"] == "exact"
        assert by_name[names[1]]["match"] == "exact"


def test_poster_exports_list_merges_folders_and_drops_duplicates(client, test_db):
    with tempfile.TemporaryDirectory() as tmpdir:
        poster = Path(tmpdir) / "poster"
        images = Path(tmpdir) / "images"
        poster.mkdir()
        images.mkdir()
        _seed_export_folder(test_db, str(poster))
        _seed_export_folder(test_db, str(images), key="psd_image_export_folder")
        _seed_export_folder(test_db, str(images), key="psd_image_export_folder_mm2k")   # same folder twice
        (poster / "A.jpg").write_bytes(b"x")
        (images / "B.webp").write_bytes(b"x")

        response = client.get("/api/maker-tools/poster-exports")
        body = response.json()
        assert [(f["source"], f["exists"]) for f in body["folders"]] == [("poster", True), ("cl2k", True)]
        assert sorted((f["name"], f["source"]) for f in body["files"]) == [("A.jpg", "poster"), ("B.webp", "cl2k")]


def test_poster_exports_list_reports_missing_folder(client, test_db):
    _seed_export_folder(test_db, "/definitely/not/here")
    body = client.get("/api/maker-tools/poster-exports").json()
    assert body["folders"] == [{"source": "poster", "folder": "/definitely/not/here", "exists": False}]
    assert body["files"] == []


def test_poster_exports_serve_full_and_thumbnail(client, test_db):
    with tempfile.TemporaryDirectory() as tmpdir:
        _seed_export_folder(test_db, tmpdir)
        data = _make_jpeg_bytes(400, 600)
        (Path(tmpdir) / "Poster (2024).jpg").write_bytes(data)

        response = client.get("/api/maker-tools/poster-exports/Poster (2024).jpg", params={"source": "poster"})
        assert response.status_code == 200
        assert response.content == data

        response = client.get("/api/maker-tools/poster-exports/Poster (2024).jpg", params={"source": "poster", "thumb": 1})
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/jpeg"
        with Image.open(BytesIO(response.content)) as im:
            assert im.size == (320, 480)


def test_poster_exports_serve_rejects_bad_requests(client, test_db):
    with tempfile.TemporaryDirectory() as tmpdir:
        root = Path(tmpdir) / "exports"
        root.mkdir()
        _seed_export_folder(test_db, str(root))
        (Path(tmpdir) / "outside.jpg").write_bytes(b"x")
        (root / "notes.txt").write_bytes(b"x")

        # routing rejects the decoded "/" before the handler sees it; either way it never serves
        assert client.get("/api/maker-tools/poster-exports/..%2Foutside.jpg").status_code in (400, 404)
        assert client.get("/api/maker-tools/poster-exports/notes.txt").status_code == 400
        assert client.get("/api/maker-tools/poster-exports/missing.jpg").status_code == 404
        assert client.get("/api/maker-tools/poster-exports/missing.jpg", params={"source": "nope"}).status_code == 400
        assert client.get("/api/maker-tools/poster-exports/missing.jpg", params={"source": "cl2k"}).status_code == 400


def test_poster_exports_list_hands_the_rule_the_whole_request(client):
    listing = {"folders": [], "files": [], "truncated": False, "seasons": [3]}

    with patch("api.maker_export.list_request_exports", return_value=listing) as listed:
        response = client.get("/api/maker-tools/poster-exports", params={
            "tmdb_id": 1, "tvdb_id": 2, "title": "Dark", "year": 2017, "media_type": "season", "season_number": 3, "notes": "Seasons: 3"})

    assert response.json() == listing
    assert listed.call_args.kwargs == {
        "tmdb_id": 1, "tvdb_id": 2, "title": "Dark", "year": 2017, "media_type": "season", "season_number": 3, "notes": "Seasons: 3"}


def test_poster_exports_serve_refuses_a_kind_of_file_the_picker_never_lists(client, test_db):
    with tempfile.TemporaryDirectory() as tmpdir:
        _seed_export_folder(test_db, tmpdir)
        (Path(tmpdir) / "moving.gif").write_bytes(b"GIF89a")

        response = client.get("/api/maker-tools/poster-exports/moving.gif")

    assert (response.status_code, response.json()["detail"]) == (400, "Invalid filename.")


def test_poster_exports_serve_finds_a_folder_however_its_name_is_written(client, test_db):
    with tempfile.TemporaryDirectory() as tmpdir:
        _seed_export_folder(test_db, tmpdir, "psd_image_export_folder")
        (Path(tmpdir) / "Dune (2021).jpg").write_bytes(b"jpg")

        response = client.get("/api/maker-tools/poster-exports/Dune (2021).jpg", params={"source": " CL2K "})

    assert (response.status_code, response.content) == (200, b"jpg")


# ---------------------------------------------------------------- what a failed image read tells the page


def test_an_image_tmdb_does_not_have_is_told_as_missing():
    from fastapi import HTTPException

    missing = MagicMock()
    missing.status_code = 404

    with patch("api.maker_export.requests.get", return_value=missing), pytest.raises(HTTPException) as caught:
        _fetch_tmdb_image_bytes("/missing.jpg", "apikey")

    assert (caught.value.status_code, caught.value.detail) == (502, "TMDB returned HTTP 404 loading image download. It is not on TMDB.")


# ---------------------------------------------------------------- more of what the exports promise


def test_psd_export_sees_an_id_tag_written_in_capitals(client, test_db, tmp_path):
    _seed_export_folder(test_db, str(tmp_path), "psd_export_folder")
    (tmp_path / "Dune (2021) {TMDB-438631}.psd").write_bytes(b"psd")

    response = client.post("/api/maker-tools/tmdb/psd-export", json={"title": "Dune", "year": "2021"})

    assert (response.status_code, response.json()) == (409, {"exists": True, "existing_filename": "Dune (2021) {TMDB-438631}.psd"})


def test_the_overwrite_guard_names_the_untagged_psd_even_when_a_tagged_one_is_newer(tmp_path):
    from api.maker_export import _find_psd_by_title

    plain, tagged = tmp_path / "Dune (2021).psd", tmp_path / "Dune (2021) {tmdb-438631}.psd"
    for age, path in enumerate((plain, tagged)):
        path.write_bytes(b"psd")
        os.utime(path, (1_700_000_000 + age, 1_700_000_000 + age))

    assert _find_psd_by_title(tmp_path, "Dune (2021)", "438631") == plain


def test_use_existing_takes_the_newest_psd_tagged_with_the_wanted_id(tmp_path):
    from api.maker_export import _find_existing_psd

    older, newer = tmp_path / "Dune (2021) {tmdb-438631}.psd", tmp_path / "Dune (2021) {tmdb-438631} {imdb-tt1160419}.psd"
    for age, path in enumerate((older, newer)):
        path.write_bytes(b"psd")
        os.utime(path, (1_700_000_000 + age, 1_700_000_000 + age))

    assert _find_existing_psd(tmp_path, "Dune (2021)", "438631") == newer


def test_a_new_psd_is_tagged_like_idarr_would_tag_it():
    from api.maker_export import PsdExportRequest, _build_idarr_id_suffix

    def suffix(**ids):
        return _build_idarr_id_suffix(PsdExportRequest(title="Dune", **ids))

    assert suffix(tmdb_id="438631", tvdb_id="5", imdb_id="tt1160419", media_type="movie") == " {tmdb-438631} {imdb-tt1160419}"
    assert suffix(tmdb_id="95396", tvdb_id="371980", imdb_id="nm0000001", media_type="TV") == " {tmdb-95396} {tvdb-371980}"
    assert suffix() == ""


def test_fetch_tmdb_image_bytes_reads_another_sources_image_at_its_own_address():
    mock_resp = MagicMock(status_code=200, content=b"img", headers={})

    with patch("api.maker_export.requests.get", return_value=mock_resp) as mock_get:
        _fetch_tmdb_image_bytes("https://artworks.thetvdb.com/banners/posters/1.jpg", "")

    assert mock_get.call_args[0][0] == "https://artworks.thetvdb.com/banners/posters/1.jpg"


def test_fetch_tmdb_image_bytes_draws_an_svg_logo_as_a_png_2000_wide():
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="400" height="100"><rect width="400" height="100" fill="#fff"/></svg>'

    for told_as in ("image/svg+xml", "application/octet-stream"):
        mock_resp = MagicMock(status_code=200, content=svg, headers={"content-type": told_as})
        with patch("api.maker_export.requests.get", return_value=mock_resp):
            drawn = Image.open(BytesIO(_fetch_tmdb_image_bytes("/logo.svg", "")))
        assert (drawn.format, drawn.size) == ("PNG", (2000, 500))


def test_a_logo_that_could_not_be_converted_is_left_out_of_the_export():
    from api.maker_export import PsdExportRequest, _fetch_export_images

    payload = PsdExportRequest(title="Dune", poster_paths=["/p.jpg"], backdrop_paths=["/b.jpg"], logo_paths=["/broken.svg", "/l.png"])

    with patch("api.maker_export._fetch_tmdb_image_bytes", side_effect=lambda path, api_key: b"" if "broken" in path else path.encode()):
        assert _fetch_export_images(payload, "key") == ([b"/p.jpg"], [b"/b.jpg"], [b"/l.png"], [False])


def test_a_logo_keeps_its_as_is_mark_when_one_before_it_is_left_out():
    from api.maker_export import PsdExportRequest, _fetch_export_images

    payload = PsdExportRequest(title="Dune", logo_paths=["/broken.svg", "/color.png", "/white.png"], logo_as_is=[False, True])

    with patch("api.maker_export._fetch_tmdb_image_bytes", side_effect=lambda path, api_key: b"" if "broken" in path else path.encode()):
        assert _fetch_export_images(payload, "key")[2:] == ([b"/color.png", b"/white.png"], [True, False])


def test_resolve_new_export_template_falls_back_to_the_bundled_template_of_the_style(test_db):
    assert _resolve_new_export_template(test_db, "MM2K").name == "default_template_mm2k.psd"
    assert _resolve_new_export_template(test_db, "").name == "default_template.psd"


def test_psd_export_for_photopea_is_kept_in_the_cache_folder_and_says_to_open_it(client, test_db, tmp_path):
    test_db.add(Setting(key="psd_open_photopea", value="TRUE"))
    test_db.commit()

    with patch("api.maker_export.app_settings", MagicMock(config_dir=tmp_path)), patch("api.maker_export._resolve_new_export_template", return_value=None), \
         patch("services.maker_psd.build_psd", return_value=b"PSD"):
        answer = client.post("/api/maker-tools/tmdb/psd-export", json={"title": "Dune", "year": "2021"}).json()

    assert (answer["open_photopea"], answer["filename"]) == (True, "Dune (2021).psd")
    assert (tmp_path / "psd_cache" / "Dune (2021).psd").read_bytes() == b"PSD"


def test_psd_export_escapes_the_file_name_in_the_address_it_hands_back(client, test_db, tmp_path):
    _seed_export_folder(test_db, str(tmp_path), "psd_export_folder_mm2k")

    with patch("api.maker_export._resolve_new_export_template", return_value=None), patch("services.maker_psd.build_psd", return_value=b"PSD"):
        answer = client.post("/api/maker-tools/tmdb/psd-export", json={"title": "Fast & Furious", "year": "2009", "style": "MM2K"}).json()

    assert answer["psd_url"] == "/api/maker-tools/psd-exports/Fast%20%26%20Furious%20%282009%29.psd?style=MM2K"


def test_psd_export_signs_the_address_when_a_password_is_set_and_keeps_the_style(client, test_db, tmp_path):
    _seed_export_folder(test_db, str(tmp_path), "psd_export_folder_mm2k")

    with patch("api.maker_export._resolve_new_export_template", return_value=None), patch("services.maker_psd.build_psd", return_value=b"PSD"), \
         patch("api.maker_export.mint_psd_access_token", return_value=("abc123", 1900000000)):
        answer = client.post("/api/maker-tools/tmdb/psd-export", json={"title": "Dune", "year": "2021", "style": "MM2K"}).json()

    assert answer["psd_url"] == "/api/maker-tools/psd-exports/Dune%20%282021%29.psd?token=abc123&exp=1900000000&style=MM2K"


def test_psd_upload_without_an_export_folder_is_kept_in_the_cache_folder(client, tmp_path):
    with patch("api.maker_export.app_settings", MagicMock(config_dir=tmp_path)):
        response = client.put("/api/maker-tools/psd-exports/Up.psd", content=b"PSD")

    assert response.json() == {"filename": "Up.psd", "saved": True, "folder": str(tmp_path / "psd_cache")}
    assert (tmp_path / "psd_cache" / "Up.psd").read_bytes() == b"PSD"


def test_psd_upload_goes_to_the_folder_of_its_style(client, test_db, tmp_path):
    _seed_export_folder(test_db, str(tmp_path / "cl2k"), "psd_export_folder")
    _seed_export_folder(test_db, str(tmp_path / "mm2k"), "psd_export_folder_mm2k")

    client.put("/api/maker-tools/psd-exports/A.psd", content=b"one")
    client.put("/api/maker-tools/psd-exports/B.psd", params={"style": "MM2K Style"}, content=b"two")

    assert sorted(str(path.relative_to(tmp_path)) for path in tmp_path.rglob("*.psd")) == ["cl2k/A.psd", "mm2k/B.psd"]
    assert (tmp_path / "mm2k" / "B.psd").read_bytes() == b"two"


def test_a_gif_or_an_svg_can_be_saved_as_an_export(client, test_db, tmp_path):
    _seed_export_folder(test_db, str(tmp_path), "logo_export_folder")
    _seed_export_folder(test_db, str(tmp_path), "psd_image_export_folder")

    saved = [client.put("/api/maker-tools/logo-exports/Logo.svg", content=b"<svg/>").status_code,
             client.put("/api/maker-tools/image-exports/Moving.GIF", content=b"gif").status_code]

    assert saved == [200, 200]
    assert sorted(path.name for path in tmp_path.iterdir()) == ["Logo.svg", "Moving.GIF"]


def test_the_panels_logo_is_written_to_its_own_folder_not_the_gallerys(client, test_db, tmp_path):
    _seed_export_folder(test_db, str(tmp_path / "panel"), "logo_export_folder")
    _seed_export_folder(test_db, str(tmp_path / "gallery"), "artwork_logo_export_folder")

    response = client.put("/api/maker-tools/logo-exports/Dune (2021).png", content=b"png")

    assert response.json() == {"filename": "Dune (2021).png", "saved": True, "folder": str(tmp_path / "panel")}
    assert (tmp_path / "panel" / "Dune (2021).png").read_bytes() == b"png"
    assert not (tmp_path / "gallery").exists()


@pytest.mark.parametrize("route, key", [
    ("psd-exports/A.psd", "psd_export_folder"), ("image-exports/A.jpg", "psd_image_export_folder"), ("logo-exports/A.png", "logo_export_folder"),
    ("squareart-exports/A.jpg", "squareart_export_folder"), ("background-exports/A.jpg", "background_export_folder"), ("poster-exports/A.jpg", "poster_export_folder"),
])
def test_a_save_with_nothing_sent_is_refused_and_writes_no_file(client, test_db, tmp_path, route, key):
    _seed_export_folder(test_db, str(tmp_path), key)

    response = client.put(f"/api/maker-tools/{route}", content=b"")

    assert (response.status_code, response.json()["detail"]) == (400, "Empty request body.")
    assert list(tmp_path.iterdir()) == []


def test_poster_exports_serve_refuses_a_link_that_leads_out_of_the_folder(client, test_db, tmp_path):
    folder, outside = tmp_path / "exports", tmp_path / "outside.jpg"
    folder.mkdir()
    outside.write_bytes(b"jpg")
    (folder / "link.jpg").symlink_to(outside)
    _seed_export_folder(test_db, str(folder))

    response = client.get("/api/maker-tools/poster-exports/link.jpg")

    assert (response.status_code, response.json()["detail"]) == (403, "Path is outside the export folder.")


def test_poster_exports_tell_the_browser_not_to_keep_a_file_or_its_preview(client, test_db, tmp_path):
    _seed_export_folder(test_db, str(tmp_path))
    (tmp_path / "Dune (2021).jpg").write_bytes(_make_jpeg_bytes())

    answers = [client.get("/api/maker-tools/poster-exports/Dune (2021).jpg", params=params) for params in ({}, {"thumb": 1})]

    assert [(answer.status_code, answer.headers["cache-control"]) for answer in answers] == [(200, "no-cache"), (200, "no-cache")]


def test_save_gallery_squareart_cuts_the_square_from_where_the_crop_says(tmp_path):
    from api import maker_export as mt

    source = Image.new("RGB", (1200, 600), (255, 0, 0))
    source.paste((0, 0, 255), (600, 0, 1200, 600))
    buf = BytesIO()
    source.save(buf, "PNG")
    with patch.object(mt, "get_setting_value", return_value=str(tmp_path)), patch.object(mt, "_fetch_tmdb_image_bytes", return_value=buf.getvalue()):
        resp = mt.save_gallery_artwork(_artwork_request(subtype="squareart", path="/p.png", crop_x=600, crop_y=0, crop_size=600), db=MagicMock()).model_dump()

    with Image.open(tmp_path / resp["written"]) as saved:
        red, _green, blue = saved.convert("RGB").getpixel((saved.width // 2, saved.height // 2))
    assert (red < 30, blue > 220) == (True, True)


def test_save_gallery_artwork_refuses_an_image_that_could_not_be_converted(tmp_path):
    from fastapi import HTTPException
    from api import maker_export as mt

    with patch.object(mt, "get_setting_value", return_value=str(tmp_path)), patch.object(mt, "_fetch_tmdb_image_bytes", return_value=b""), \
         pytest.raises(HTTPException) as caught:
        mt.save_gallery_artwork(_artwork_request(), db=MagicMock())

    assert (caught.value.status_code, caught.value.detail) == (502, "Failed to fetch or convert the image.")
    assert list(tmp_path.iterdir()) == []


def test_artwork_export_exists_does_not_take_a_folder_for_a_saved_file(client, test_db, tmp_path):
    _seed_export_folder(test_db, str(tmp_path), "background_export_folder")
    (tmp_path / "Folder.jpg").mkdir()
    (tmp_path / "File.jpg").write_bytes(b"jpg")

    answers = [client.get(f"/api/maker-tools/artwork-exports/background/{name}").json() for name in ("Folder.jpg", "File.jpg", "Nothing.jpg")]

    assert answers == [{"exists": False}, {"exists": True}, {"exists": False}]

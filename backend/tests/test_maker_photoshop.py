"""The maker tools' Photoshop routes: the plugin download, and the queue of exported PSDs the panel opens."""
from io import BytesIO
from unittest.mock import MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# Photoshop open queue
# ---------------------------------------------------------------------------

def _ps_queue_reset():
    from api import maker_photoshop as ps
    ps._PS_OPEN_QUEUE.clear()


def _answer(resp) -> dict:
    """What a route called as a plain function answered with."""
    return resp.model_dump()


def test_photoshop_queue_enqueue_then_poll_claims_and_empties():
    from api import maker_photoshop as ps
    _ps_queue_reset()
    with patch.object(ps, "mint_psd_access_token", return_value=None):
        resp = ps.enqueue_photoshop_open(
            ps.PhotoshopQueueRequest(filename="Show (2020) {tmdb-1}.psd", style="MM2K", name="Show (2020) {tmdb-1}"),
            db=MagicMock(),
        )
    assert _answer(resp) == {"queued": True, "pending": 1}

    polled = _answer(ps.poll_photoshop_queue(client="ps-1"))
    assert len(polled["items"]) == 1
    item = polled["items"][0]
    assert item["filename"] == "Show (2020) {tmdb-1}.psd"
    assert item["style"] == "MM2K"
    assert item["psd_url"].startswith("/api/maker-tools/psd-exports/Show%20%282020%29%20%7Btmdb-1%7D.psd?style=MM2K")
    assert "token=" not in item["psd_url"]   # no password → no signed token

    # the poll CLAIMED the item — a second poll gets nothing
    assert _answer(ps.poll_photoshop_queue()) == {"items": []}


def test_photoshop_queue_reenqueue_replaces_pending_entry():
    from api import maker_photoshop as ps
    _ps_queue_reset()
    with patch.object(ps, "mint_psd_access_token", return_value=None):
        for _ in range(2):
            ps.enqueue_photoshop_open(ps.PhotoshopQueueRequest(filename="A.psd", style="CL2K"), db=MagicMock())
        resp = ps.enqueue_photoshop_open(ps.PhotoshopQueueRequest(filename="B.psd", style="CL2K"), db=MagicMock())
    assert _answer(resp)["pending"] == 2   # A replaced itself; A + B remain
    polled = _answer(ps.poll_photoshop_queue())
    assert [it["filename"] for it in polled["items"]] == ["A.psd", "B.psd"]


def test_photoshop_queue_signs_download_url_when_password_set():
    from api import maker_photoshop as ps
    _ps_queue_reset()
    with patch.object(ps, "mint_psd_access_token", return_value=("sig123", 1900000000)):
        ps.enqueue_photoshop_open(ps.PhotoshopQueueRequest(filename="A.psd", style=""), db=MagicMock())
    item = _answer(ps.poll_photoshop_queue())["items"][0]
    assert item["style"] == "CL2K"   # blank style normalizes to the default
    assert "token=sig123" in item["psd_url"] and "exp=1900000000" in item["psd_url"]


def test_photoshop_queue_rejects_bad_filenames():
    from api import maker_photoshop as ps
    from fastapi import HTTPException
    _ps_queue_reset()
    for bad in ("../evil.psd", "x/evil.psd", "notapsd.txt"):
        with pytest.raises(HTTPException):
            ps.enqueue_photoshop_open(ps.PhotoshopQueueRequest(filename=bad), db=MagicMock())


def test_photoshop_plugin_ccx_contains_manifest_and_excludes_tests():
    import zipfile as _zipfile
    from api import maker_photoshop as ps
    resp = ps.download_photoshop_plugin()
    zf = _zipfile.ZipFile(BytesIO(resp.body))
    names = zf.namelist()
    assert "manifest.json" in names
    assert "main.js" in names and "remote.js" in names
    assert any(n.startswith("icons/") for n in names)
    assert not any(n.startswith("test/") for n in names)
    assert not any(n.endswith(".md") for n in names)


# ---------------------------------------------------------------- more of what the routes promise

QUEUE, PLUGIN = "/api/maker-tools/photoshop-queue", "/api/maker-tools/photoshop-plugin.ccx"


class _Clock:
    """A clock that stands still until it is moved on."""

    now = 1_000_000.0

    def time(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch):
    """The queue emptied, and its clock in the test's hands."""
    from api import maker_photoshop as ps
    _ps_queue_reset()
    stand_in = _Clock()
    monkeypatch.setattr(ps, "time", stand_in)
    yield stand_in
    _ps_queue_reset()


def test_a_file_queued_by_its_name_alone_is_handed_to_the_panel_once_as_a_cl2k_file_named_after_it(client, clock):
    assert client.post(QUEUE, json={"filename": "Show (2020) {tmdb-1}.psd"}).json() == {"queued": True, "pending": 1}
    assert client.get(QUEUE, params={"client": "ps-1"}).json() == {"items": [{
        "filename": "Show (2020) {tmdb-1}.psd", "style": "CL2K", "name": "Show (2020) {tmdb-1}",
        "psd_url": "/api/maker-tools/psd-exports/Show%20%282020%29%20%7Btmdb-1%7D.psd?style=CL2K"}]}
    assert client.get(QUEUE).json() == {"items": []}


def test_a_file_queued_in_both_styles_waits_once_in_each_under_its_trimmed_name(client, clock):
    for style in ("CL2K", "MM2K", "CL2K"):
        pending = client.post(QUEUE, json={"filename": "A.psd", "style": style, "name": "  Alien  "}).json()["pending"]
    assert pending == 2
    assert [(it["style"], it["name"]) for it in client.get(QUEUE).json()["items"]] == [("MM2K", "Alien"), ("CL2K", "Alien")]


def test_a_queued_file_waits_ten_minutes_for_the_panel_and_no_longer(client, clock):
    client.post(QUEUE, json={"filename": "Old.psd"})
    clock.now += 601
    # a file that ran out no longer counts when another is queued
    assert client.post(QUEUE, json={"filename": "New.psd"}).json()["pending"] == 1
    clock.now += 599
    assert [it["filename"] for it in client.get(QUEUE).json()["items"]] == ["New.psd"]
    client.post(QUEUE, json={"filename": "Late.psd"})
    clock.now += 601
    assert client.get(QUEUE).json() == {"items": []}


def test_with_a_password_set_the_queued_link_is_signed_for_that_file_only(test_db, clock):
    from urllib.parse import parse_qs, urlsplit
    from api import maker_photoshop as ps
    from core.auth import APP_PASSWORD_HASH_KEY, verify_psd_access_token
    from models.setting import Setting
    test_db.add(Setting(key=APP_PASSWORD_HASH_KEY, value="a-password-hash"))
    test_db.commit()
    ps.enqueue_photoshop_open(ps.PhotoshopQueueRequest(filename="A.psd"), db=test_db)
    link = parse_qs(urlsplit(_answer(ps.poll_photoshop_queue())["items"][0]["psd_url"]).query)
    assert verify_psd_access_token(test_db, "A.psd", link["token"][0], link["exp"][0])
    assert not verify_psd_access_token(test_db, "B.psd", link["token"][0], link["exp"][0])


def test_the_plugin_download_is_a_ccx_file_to_save(client):
    import zipfile as _zipfile
    resp = client.get(PLUGIN)
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/octet-stream"
    assert resp.headers["content-disposition"] == 'attachment; filename="posterflow-photoshop.ccx"'
    assert "manifest.json" in _zipfile.ZipFile(BytesIO(resp.content)).namelist()


def test_the_plugin_download_leaves_out_tests_caches_and_notes_and_packs_no_folders(client, tmp_path, monkeypatch):
    import zipfile as _zipfile
    from api import maker_photoshop as ps
    for name in ("manifest.json", "main.js", "README.md", "docs/guide.md", "docs/keep.txt", "test/smoke.js", "__pycache__/x.pyc", "icons/a.png"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(name)
    (tmp_path / "empty").mkdir()
    monkeypatch.setattr(ps, "_photoshop_plugin_dir", lambda: tmp_path)
    packed = _zipfile.ZipFile(BytesIO(client.get(PLUGIN).content))
    assert packed.namelist() == ["docs/keep.txt", "icons/a.png", "main.js", "manifest.json"]


def test_the_plugin_download_says_so_when_the_build_has_no_plugin(client, monkeypatch):
    from api import maker_photoshop as ps
    monkeypatch.setattr(ps, "_photoshop_plugin_dir", lambda: None)
    resp = client.get(PLUGIN)
    assert (resp.status_code, resp.json()["detail"]) == (404, "Photoshop plugin files are not bundled in this build.")


def test_the_plugin_folder_is_looked_for_beside_the_code_then_a_level_up_and_needs_its_manifest(tmp_path, monkeypatch):
    from api import maker_photoshop as ps
    app = tmp_path.resolve() / "app"
    monkeypatch.setattr(ps, "__file__", str(app / "backend" / "api" / "maker_photoshop.py"))
    near, far = app / "backend" / "photoshop-posterflow", app / "photoshop-posterflow"
    assert ps._photoshop_plugin_dir() is None
    near.mkdir(parents=True)
    far.mkdir()
    assert ps._photoshop_plugin_dir() is None   # a folder without its manifest is not the plugin
    (far / "manifest.json").write_text("{}")
    assert ps._photoshop_plugin_dir() == far
    (near / "manifest.json").write_text("{}")
    assert ps._photoshop_plugin_dir() == near


def test_a_queue_request_needs_a_file_name_and_a_bad_one_is_refused_in_these_words(client, clock):
    refused = client.post(QUEUE, json={"style": "MM2K"})
    assert refused.status_code == 422 and refused.json()["detail"][0]["loc"] == ["body", "filename"]
    for bad in ("../evil.psd", "x\\evil.psd", "notes.txt", ".."):
        refused = client.post(QUEUE, json={"filename": bad})
        assert (refused.status_code, refused.json()) == (400, {"detail": "Invalid filename."})
    assert client.get(QUEUE).json() == {"items": []}


def test_a_file_queued_with_a_community_style_tag_is_handed_over_as_that_style(client, clock):
    client.post(QUEUE, json={"filename": "A.psd", "style": "mm2k style", "name": "A"})
    assert client.get(QUEUE).json() == {"items": [{
        "filename": "A.psd", "style": "MM2K", "name": "A", "psd_url": "/api/maker-tools/psd-exports/A.psd?style=MM2K"}]}

"""What each stats route answers with, whole: the dashboard's counts, its recent lists and activity card, and the two searches."""
from datetime import datetime, timedelta, timezone
from pathlib import Path

from models.artwork import Artwork
from models.artwork_drive import ArtworkDrive
from models.drive import Drive
from models.job import JOB_STATUS_COMPLETED, JOB_TYPE_ASSET_RENAMER, JOB_TYPE_BORDER_REPLACER, JOB_TYPE_SYNC_ALL, JOB_TYPE_SYNC_ONE, Job
from models.poster import Poster

# A made-up root: the searches only check that a path sits inside its drive's folder
ROOT = Path("/srv/posterflow-answers-test")


def test_the_dashboard_counts_answer_with_these_fields_and_no_others(client, test_db):
    test_db.add_all([
        Drive(name="CL One", drive_id="answers-cl", style_type="CL2K", subscribed=True, last_synced=datetime.now(timezone.utc)),
        Drive(name="MM One", drive_id="answers-mm", style_type="MM2K", subscribed=False),
        Drive(name="Own", drive_id="answers-own", style_type="Custom", subscribed=True, is_custom=True),
        Poster(drive_id="answers-cl", file_name="a.jpg", file_path="/x/a.jpg"),
        Poster(drive_id="answers-cl", file_name="b.jpg", file_path="/x/b.jpg"),
        Poster(drive_id="answers-mm", file_name="c.jpg", file_path="/x/c.jpg"),
        Poster(drive_id="answers-own", file_name="d.jpg", file_path="/x/d.jpg"),
    ])
    test_db.commit()
    assert client.get("/api/stats/").json() == {
        "total_posters": 4,
        "subscribed_posters": 3,
        "posters_by_type": {"cl2k": 2, "mm2k": 0, "custom": 1},
        "drives": {"total": 3, "subscribed": 2, "synced": 1, "by_type": {"cl2k": 1, "mm2k": 1, "custom": 1}},
        "subscribed_drives_by_type": {"cl2k": 1, "mm2k": 0, "custom": 1},
    }


def test_with_no_drives_the_dashboard_counts_are_all_zero(client):
    assert client.get("/api/stats/").json() == {
        "total_posters": 0,
        "subscribed_posters": 0,
        "posters_by_type": {"cl2k": 0, "mm2k": 0, "custom": 0},
        "drives": {"total": 0, "subscribed": 0, "synced": 0, "by_type": {"cl2k": 0, "mm2k": 0, "custom": 0}},
        "subscribed_drives_by_type": {"cl2k": 0, "mm2k": 0, "custom": 0},
    }


def test_a_poster_search_answers_with_these_fields_and_no_others(client, test_db):
    test_db.add_all([
        Drive(name="Zed Drive", drive_id="answers-z", style_type="MM2K", subscribed=True, custom_path=str(ROOT / "z")),
        Drive(name="Own Drive", drive_id="answers-o", style_type="Custom", subscribed=True, is_custom=True, custom_path=str(ROOT / "o")),
    ])
    in_z = Poster(drive_id="answers-z", file_name="Heat (1995).jpg", file_path=str(ROOT / "z" / "Heat (1995).jpg"))
    in_o = Poster(drive_id="answers-o", file_name="Heat (1995).png", file_path=str(ROOT / "o" / "Heat (1995).png"))
    test_db.add_all([in_z, in_o])
    test_db.commit()
    assert client.get("/api/stats/poster-search", params={"q": " heat "}).json() == {
        "query": "heat",
        "count": 1,
        "items": [{
            "poster_name": "Heat (1995)",
            "drives": [
                {"drive_id": "answers-o", "drive_name": "Own Drive", "drive_type": "custom", "style_type": "Custom", "is_custom": True,
                 "poster_id": in_o.id, "image_url": f"/api/stats/posters/{in_o.id}/image", "file_path": "/srv/posterflow-answers-test/o/Heat (1995).png"},
                {"drive_id": "answers-z", "drive_name": "Zed Drive", "drive_type": "mm2k", "style_type": "MM2K", "is_custom": False,
                 "poster_id": in_z.id, "image_url": f"/api/stats/posters/{in_z.id}/image", "file_path": "/srv/posterflow-answers-test/z/Heat (1995).jpg"},
            ],
            "drive_count": 2,
        }],
    }


def test_a_search_for_nothing_answers_with_no_items(client):
    for route in ("poster-search", "artwork-search"):
        assert client.get(f"/api/stats/{route}", params={"q": "   "}).json() == {"query": "", "count": 0, "items": []}
        assert client.get(f"/api/stats/{route}", params={"q": "!?"}).json() == {"query": "!?", "count": 0, "items": []}
        assert client.get(f"/api/stats/{route}", params={"q": "nothing here"}).json() == {"query": "nothing here", "count": 0, "items": []}
        refused = client.get(f"/api/stats/{route}")
        assert refused.status_code == 422 and refused.json()["detail"][0]["loc"] == ["query", "q"]


def test_an_artwork_search_answers_with_these_fields_and_no_others(client, test_db):
    test_db.add_all([
        ArtworkDrive(name="Art A", display_name="Art Drive A", drive_id="answers-art-a", subscribed=True, custom_path=str(ROOT / "art-a")),
        ArtworkDrive(name="Art Own", drive_id="answers-art-own", subscribed=True, is_custom=True, custom_path=str(ROOT / "art-own")),
    ])
    logo_a = Artwork(artwork_drive_id="answers-art-a", artwork_type="logo", file_name="Heat (1995).png",
                     file_path=str(ROOT / "art-a" / "logos" / "Heat (1995).png"))
    logo_own = Artwork(artwork_drive_id="answers-art-own", artwork_type="logo", file_name="Heat (1995).png",
                       file_path=str(ROOT / "art-own" / "logos" / "Heat (1995).png"))
    card = Artwork(artwork_drive_id="answers-art-a", artwork_type="card", file_name="Heat (1995) - S01E01.jpg",
                   file_path=str(ROOT / "art-a" / "cards" / "Heat (1995) - S01E01.jpg"))
    test_db.add_all([logo_a, logo_own, card])
    test_db.commit()
    assert client.get("/api/stats/artwork-search", params={"q": "heat"}).json() == {
        "query": "heat",
        "count": 1,
        "items": [{
            "artwork_name": "Heat (1995)",
            "artwork_type": "logo",
            "drives": [
                {"drive_id": "answers-art-a", "drive_name": "Art Drive A", "drive_type": "artwork", "is_custom": False, "artwork_id": logo_a.id,
                 "image_url": f"/api/stats/artwork/{logo_a.id}/image", "file_path": "/srv/posterflow-answers-test/art-a/logos/Heat (1995).png"},
                {"drive_id": "answers-art-own", "drive_name": "Art Own", "drive_type": "custom", "is_custom": True, "artwork_id": logo_own.id,
                 "image_url": f"/api/stats/artwork/{logo_own.id}/image", "file_path": "/srv/posterflow-answers-test/art-own/logos/Heat (1995).png"},
            ],
            "drive_count": 2,
        }],
    }
    # episode cards come only when asked for
    asked = client.get("/api/stats/artwork-search", params={"q": "heat", "types": "card"}).json()
    assert asked == {
        "query": "heat",
        "count": 1,
        "items": [{
            "artwork_name": "Heat (1995) - S01E01",
            "artwork_type": "card",
            "drives": [{"drive_id": "answers-art-a", "drive_name": "Art Drive A", "drive_type": "artwork", "is_custom": False, "artwork_id": card.id,
                        "image_url": f"/api/stats/artwork/{card.id}/image",
                        "file_path": "/srv/posterflow-answers-test/art-a/cards/Heat (1995) - S01E01.jpg"}],
            "drive_count": 1,
        }],
    }


def test_the_recent_posters_answer_with_these_fields_and_no_others(client, test_db):
    drive = Drive(name="Recent Drive", drive_id="answers-recent", style_type="CL2K", subscribed=True)
    test_db.add(drive)
    test_db.flush()
    root = drive.get_local_path(validate=False)
    root.mkdir(parents=True, exist_ok=True)
    (root / "new.jpg").write_bytes(b"x")
    (root / "old.jpg").write_bytes(b"x")
    new = Poster(drive_id="answers-recent", file_name="new.jpg", file_path=str(root / "new.jpg"), file_mtime=1771236000.5,
                 downloaded_at=datetime(2026, 2, 16, 12, 0, 0, tzinfo=timezone.utc))
    old = Poster(drive_id="answers-recent", file_name="old.jpg", file_path=str(root / "old.jpg"),
                 downloaded_at=datetime(2025, 1, 1, 8, 30, 0, tzinfo=timezone.utc))
    gone = Poster(drive_id="answers-recent", file_name="gone.jpg", file_path=str(root / "gone.jpg"), file_mtime=1771239999.0)
    test_db.add_all([new, old, gone])
    test_db.commit()
    answer = client.get("/api/stats/recent-posters").json()
    assert answer == {
        "items": [
            {"id": new.id, "file_name": "new.jpg", "drive_id": "answers-recent", "drive_name": "Recent Drive",
             "downloaded_at": "2026-02-16T12:00:00+00:00", "file_mtime": 1771236000.5, "image_url": f"/api/stats/posters/{new.id}/image"},
            {"id": old.id, "file_name": "old.jpg", "drive_id": "answers-recent", "drive_name": "Recent Drive",
             "downloaded_at": "2025-01-01T08:30:00+00:00", "file_mtime": None, "image_url": f"/api/stats/posters/{old.id}/image"},
        ],
        "count": 2,
    }
    assert client.get("/api/stats/recent-posters", params={"limit": 1}).json()["count"] == 1


def test_the_recent_artwork_answers_like_the_recent_posters_and_needs_a_known_type(client, test_db):
    drive = ArtworkDrive(name="Recent Art", drive_id="answers-recent-art", subscribed=True)
    test_db.add(drive)
    test_db.flush()
    logo = drive.get_local_path(validate=False) / "logos" / "Dune (2021) - logo.png"
    logo.parent.mkdir(parents=True, exist_ok=True)
    logo.write_bytes(b"x")
    row = Artwork(artwork_drive_id="answers-recent-art", artwork_type="logo", file_name=logo.name, file_path=str(logo), file_mtime=1771236000.0,
                  downloaded_at=datetime(2026, 2, 16, 12, 0, 0, tzinfo=timezone.utc))
    test_db.add(row)
    test_db.commit()
    answer = client.get("/api/stats/recent-artwork", params={"type": "logo"}).json()
    assert answer == {
        "items": [{"id": row.id, "file_name": "Dune (2021) - logo.png", "drive_id": "answers-recent-art", "drive_name": "Recent Art",
                   "downloaded_at": "2026-02-16T12:00:00+00:00", "file_mtime": 1771236000.0, "image_url": f"/api/stats/artwork/{row.id}/image"}],
        "count": 1,
    }
    assert client.get("/api/stats/recent-artwork", params={"type": "background"}).json() == {"items": [], "count": 0}
    refused = client.get("/api/stats/recent-artwork", params={"type": "poster"})
    assert (refused.status_code, refused.json()) == (400, {"detail": "Unknown artwork type: poster"})
    refused = client.get("/api/stats/recent-artwork")
    assert refused.status_code == 422 and refused.json()["detail"][0]["loc"] == ["query", "type"]


def test_the_activity_card_answers_with_these_fields_and_no_others(client, test_db):
    now = datetime.now(timezone.utc)
    done = lambda job_type, message, days_ago=0: Job(job_type=job_type, status=JOB_STATUS_COMPLETED, completed_at=now - timedelta(days=days_ago),
                                                     message=message)
    test_db.add_all([
        done(JOB_TYPE_ASSET_RENAMER, "7 posters organized"),
        done(JOB_TYPE_ASSET_RENAMER, "70 posters organized", days_ago=3),
        done(JOB_TYPE_BORDER_REPLACER, "Border replacer complete: 3 changed"),
        done(JOB_TYPE_BORDER_REPLACER, "Border replacer complete: 30 changed", days_ago=3),
        done(JOB_TYPE_SYNC_ONE, "5 added, 2 updated, 1 deleted"),
        done(JOB_TYPE_SYNC_ALL, "10 added"),
        done(JOB_TYPE_SYNC_ALL, "100 added, 20 updated, 3 deleted", days_ago=3),
        done(JOB_TYPE_SYNC_ONE, "1000 added, 200 updated, 30 deleted", days_ago=20),
        done(JOB_TYPE_SYNC_ONE, "9000 added, 9000 updated, 9000 deleted", days_ago=40),
        Poster(drive_id="answers-activity", file_name="p.jpg", file_path="/x/p.jpg", last_processed=now),
        Poster(drive_id="answers-activity", file_name="q.jpg", file_path="/x/q.jpg", last_processed=now - timedelta(days=3)),
        Poster(drive_id="answers-activity", file_name="r.jpg", file_path="/x/r.jpg", last_processed=now - timedelta(days=20)),
    ])
    test_db.commit()
    assert client.get("/api/stats/poster-daily-activity").json() == {
        "posters_matched_today": 7,
        "posters_renamed_today": 1,
        "posters_renamed_week": 2,
        "posters_borders_replaced_today": 3,
        "synced_new_today": 15,
        "synced_replaced_today": 2,
        "synced_deleted_today": 1,
        "synced_new_week": 115,
        "synced_replaced_week": 22,
        "synced_deleted_week": 4,
        "synced_new_month": 1115,
        "synced_replaced_month": 222,
        "synced_deleted_month": 34,
    }

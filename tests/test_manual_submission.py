from datetime import date

from fastapi.testclient import TestClient
from sqlalchemy import select

from connie.db.models import ManualSubmission, Placement
from connie.discovery import playlist_insights
from connie.services import operations as ops, submissions
from connie.web.app import create_app


def test_manual_form_through_verified_placement(tmp_path, monkeypatch):
    app = create_app(f"sqlite:///{tmp_path}/isolated.sqlite")
    factory = app.state.session_factory
    with factory.begin() as db:
        artist = ops.seed_pilot(db)
        db.flush()
        track = artist.releases[0].tracks[0]
        campaign = ops.create_campaign(db, track_id=track.id, platform="spotify", name="Release",
                                       target_date=None, baseline_listens=None)
        playlist = ops.add_playlist(db, platform="spotify", canonical_id="p"*22, name="Room",
                                    matching_tracks=track.title, source="cyanite", remember_source=True)
        ops._link_match(db, track, playlist)
        cid, pid, tid = campaign.id, playlist.id, track.id
    payload = {"spotifyId": "p"*22, "followers": {"total": 0}, "listenerData": {"min": 4, "max": 8},
               "tracks": {"items": []}, "contactData": {"submitlink": "https://example.org/submit"}}
    monkeypatch.setattr(playlist_insights, "lookup", lambda _: payload)
    client = TestClient(app)
    base = f"/campaigns/{cid}/playlists/{pid}/work"
    page = client.post(f"{base}/refresh")
    assert "Followers 0" in page.text and "4–8" in page.text
    page = client.post(f"/tracks/{tid}/playlists/{pid}/contact")
    assert "https://example.org/submit" in page.text
    page = client.post(f"/tracks/{tid}/playlists/{pid}/confirm",
                       data={"kind": "form", "address": "https://example.org/submit"})
    assert "Open submission form" in page.text
    monkeypatch.setattr(submissions, "today", lambda: date(2026, 11, 30))
    for _ in range(2):
        assert "Awaiting reply or placement" in client.post(f"{base}/submitted").text
    with factory() as db:
        assert len(db.scalars(select(ManualSubmission)).all()) == 1
    monkeypatch.setattr(submissions, "today", lambda: date(2026, 12, 9))
    assert "Review 1 overdue submission" in client.get("/").text
    assert "Curator replied" in client.post(f"{base}/reply").text
    assert not submissions.refresh_all(factory)
    with factory() as db:
        assert not db.scalars(select(Placement)).all()
    payload["tracks"]["items"] = [{"spotifyId": ops.FOCUS_TRACK_ID}]
    for _ in range(2):
        assert not submissions.refresh_all(factory)
    assert "Placement observed" in client.get(f"/campaigns/{cid}/outreach").text
    with factory() as db:
        placement = db.scalars(select(Placement)).one()
        assert (placement.track_id, placement.playlist_id, placement.campaign_id) == (tid, pid, cid)


def test_placement_is_checked_only_after_submission_and_only_once(tmp_path, monkeypatch):
    app = create_app(f"sqlite:///{tmp_path}/once.sqlite")
    factory = app.state.session_factory
    with factory.begin() as db:
        artist = ops.seed_pilot(db)
        db.flush()
        track = artist.releases[0].tracks[0]
        campaign = ops.create_campaign(db, track_id=track.id, platform="spotify", name="Release",
                                       target_date=None, baseline_listens=None)
        playlist = ops.add_playlist(db, platform="spotify", canonical_id="q"*22, name="Room",
                                    matching_tracks=track.title, source="cyanite", remember_source=True)
        ops._link_match(db, track, playlist)
        cid, pid, tid = campaign.id, playlist.id, track.id
    payload = {"spotifyId": "q"*22, "followers": {"total": 3}, "listenerData": {"min": 1, "max": 2},
               "tracks": {"items": [{"spotifyId": ops.FOCUS_TRACK_ID}]}, "contactData": {}}
    monkeypatch.setattr(playlist_insights, "lookup", lambda _: payload)
    client = TestClient(app)
    base = f"/campaigns/{cid}/playlists/{pid}/work"
    early = client.post(f"{base}/refresh", follow_redirects=False)
    assert "Playlist%20analytics%20refreshed" in early.headers["location"]
    with factory() as db:
        assert not db.scalars(select(Placement)).all()
    client.post(f"/tracks/{tid}/playlists/{pid}/confirm", data={"kind": "form", "address": "https://example.org/submit"})
    client.post(f"{base}/submitted", follow_redirects=False)
    found = client.post(f"{base}/refresh", follow_redirects=False)
    assert "Placement%20confirmed%20for%20Room" in found.headers["location"]
    again = client.post(f"{base}/refresh", follow_redirects=False)
    assert "Playlist%20analytics%20refreshed" in again.headers["location"]
    with factory() as db:
        assert len(db.scalars(select(Placement)).all()) == 1
    page = client.get(f"/campaigns/{cid}/playlists")
    assert "Placement confirmed" in page.text
    assert "Refresh analytics and check placement" not in page.text

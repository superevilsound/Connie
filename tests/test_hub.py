from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from connie.db.models import AuditEvent, PlaylistInsight
from connie.db.session import create_schema, make_engine, make_session_factory
from connie.services import operations as ops
from connie.web.app import create_app


@pytest.fixture()
def session(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path}/hub.sqlite")
    create_schema(engine)
    factory = make_session_factory(engine)
    db = factory()
    try:
        yield db
        db.commit()
    finally:
        db.close()


def _song(session):
    artist = ops.seed_pilot(session)
    session.flush()
    track = artist.releases[0].tracks[0]
    ops.add_comparison(
        session,
        track_id=track.id,
        kind="production",
        reference_artist="Night Birds",
        reference_track="Lantern",
        link="https://open.spotify.com/track/aaaaaaaaaaaaaaaaaaaaaa",
        following_source="",
        following_figure=None,
        following_as_of=None,
        evidence="",
        playlists_note="",
        approved_by="",
        fit_score=None,
    )
    session.flush()
    session.expire(track, ["comparisons"])
    return track


def test_home_refreshes_the_library_after_a_day(tmp_path, monkeypatch):
    monkeypatch.setenv("CYANITE_ACCESS_TOKEN", "present")

    class Library:
        def library_tracks(self):
            return []

    monkeypatch.setattr("connie.web.app.client_from_env", lambda: Library())
    app = create_app(f"sqlite:///{tmp_path}/home.sqlite")
    client = TestClient(app)
    first = client.get("/")
    assert "Cyanite library synced" in first.text
    second = client.get("/")
    assert "Cyanite library synced" not in second.text
    with app.state.session_factory() as db:
        event = db.scalar(select(AuditEvent).where(AuditEvent.action == "cyanite_sync"))
        event.created_at = datetime.now(timezone.utc) - timedelta(days=2)
        db.commit()
    third = client.get("/")
    assert "Cyanite library synced" in third.text


def test_a_library_title_keeps_its_playlist_matches(session):
    from connie.discovery.cyanite import LibraryTrackRef

    artist = ops.seed_pilot(session)
    session.flush()
    track = artist.releases[0].tracks[0]
    playlist = ops.add_playlist(
        session,
        platform="spotify",
        canonical_id="g" * 22,
        name="Kept",
        source="cyanite",
        remember_source=True,
        matching_tracks="Focus track",
    )
    ops._ensure_library_track(session, LibraryTrackRef("lib-seed", "Elzera - String Garden", ops.FOCUS_TRACK_ID))
    session.flush()
    names = [row["playlist"].name for row in ops.identified_playlists(session, track, source="cyanite")]
    assert track.title == "String Garden"
    assert names == ["Kept"]
    assert "String Garden" in playlist.matching_tracks


def test_overlap_then_listeners_then_followers(session):
    track = _song(session)
    close = ops.add_playlist(session, platform="spotify", canonical_id="a" * 22, name="Close", source="cyanite", remember_source=True, follower_count=10)
    quiet = ops.add_playlist(session, platform="spotify", canonical_id="b" * 22, name="Quiet", source="cyanite", remember_source=True, follower_count=900)
    unknown = ops.add_playlist(session, platform="spotify", canonical_id="c" * 22, name="Unknown", source="cyanite", remember_source=True, follower_count=5000)
    for playlist in (close, quiet, unknown):
        ops._link_match(session, track, playlist)
    session.add(PlaylistInsight(playlist_id=close.id, details={"listeners": {"min": 4, "max": 6}, "followers": 10}))
    session.add(PlaylistInsight(playlist_id=quiet.id, details={"listeners": {"min": 40, "max": 60}, "followers": 900}))
    ops.note_overlap(session, track, close, {"tracks": {"items": [{"spotifyId": "aaaaaaaaaaaaaaaaaaaaaa"}]}})
    ops.note_overlap(session, track, quiet, {"tracks": {"items": [{"spotifyId": "aaaaaaaaaaaaaaaaaaaaaa"}]}})
    rows = ops.identified_playlists(session, track, sort="overlap", source="cyanite")
    assert [row["playlist"].name for row in rows] == ["Quiet", "Close", "Unknown"]
    assert rows[0]["overlap_titles"] == ["Night Birds — Lantern"]


def test_routes_use_artist_tools_before_the_web(session):
    track = _song(session)
    playlist = ops.add_playlist(
        session,
        platform="spotify",
        canonical_id="d" * 22,
        name="Desk",
        source="cyanite",
        remember_source=True,
        activity_note="Send it to ada@example.com",
        owner_name="Ada",
        owner_id="ada",
    )
    ops._link_match(session, track, playlist)
    session.add(PlaylistInsight(playlist_id=playlist.id, details={"routes": [{"url": "https://example.org/submit", "address": "", "title": "Submit", "kind": "form"}]}))
    session.flush()
    called = []
    ops.search_playlist_contact(session, playlist.id, fetch=lambda _query: called.append(1) or "")
    sources = [item["source"] for item in playlist.contact_candidates]
    assert sources == ["artist.tools", "playlist description", "spotify owner"]
    assert called == []


def test_playlist_page_shows_the_shared_curator(tmp_path):
    app = create_app(f"sqlite:///{tmp_path}/page.sqlite")
    with app.state.session_factory.begin() as db:
        track = _song(db)
        campaign = ops.create_campaign(db, track_id=track.id, platform="spotify", name="Release", target_date=None, baseline_listens=None)
        first = ops.add_playlist(db, platform="spotify", canonical_id="e" * 22, name="Night Desk", source="cyanite", remember_source=True, owner_name="Ada", owner_id="ada")
        second = ops.add_playlist(db, platform="spotify", canonical_id="f" * 22, name="Day Desk", source="cyanite", remember_source=True, owner_name="Ada", owner_id="ada")
        ops._link_match(db, track, first)
        ops._link_match(db, track, second)
        cid, pid = campaign.id, first.id
    page = TestClient(app).get(f"/campaigns/{cid}/playlists/{pid}")
    assert page.status_code == 200
    assert "Spotify owner Ada · ada" in page.text
    assert "Shared curator" in page.text
    assert "Day Desk" in page.text
    table = TestClient(app).get(f"/campaigns/{cid}/playlists")
    assert "<table>" in table.text
    assert "Similar songs" in table.text
    assert table.text.index("Day Desk") < table.text.index("Night Desk")

from datetime import date, timedelta

from fastapi.testclient import TestClient

from sqlalchemy import select

from connie.db.models import Lead, MetricSnapshot, Pitch, Placement
from connie.platforms.spotify import SpotifyAccessError, SpotifyClient, SpotifyError
from connie.services import operations as ops
from connie.web.app import create_app


def _desk(tmp_path):
    app = create_app(f"sqlite:///{tmp_path}/desk.sqlite")
    session = app.state.session_factory()
    artist = ops.seed_pilot(session)
    session.flush()
    track = artist.releases[0].tracks[0]
    campaign = ops.create_campaign(
        session,
        track_id=track.id,
        platform="spotify",
        name="Elzera focus",
        target_date=date(2027, 5, 28),
        baseline_listens=None,
    )
    playlist = ops.add_playlist(
        session,
        platform="spotify",
        canonical_id="nightrooms",
        name="Night Rooms",
        legitimacy="legitimate",
        route_status="confirmed",
        curator_name="Ada",
        curator_email="ada@example.com",
    )
    session.flush()
    return app, session, track, campaign, playlist


def test_promotion_board_and_room_show_results(tmp_path):
    app, session, track, campaign, playlist = _desk(tmp_path)
    ops.record_placement(
        session,
        track_id=track.id,
        playlist_id=playlist.id,
        campaign_id=campaign.id,
        evidence_type="curator_confirmation",
        evidence_note="Added last week.",
        first_known=date(2026, 11, 1),
        last_known=date(2026, 11, 1),
    )
    lead = Lead(campaign_id=campaign.id, playlist_id=playlist.id, status="sent")
    session.add(lead)
    session.flush()
    pitch = Pitch(lead_id=lead.id, subject="For Night Rooms", body="A note.", status="sent")
    session.add(pitch)
    session.flush()
    ops.record_reply(session, pitch.id, "It is on the playlist.", "ada@example.com")
    other = ops.add_playlist(
        session,
        platform="spotify",
        canonical_id="otherroom",
        name="Other Room",
        legitimacy="legitimate",
        route_status="confirmed",
    )
    waiting = Lead(campaign_id=campaign.id, playlist_id=other.id, status="sent")
    session.add(waiting)
    session.flush()
    session.add(Pitch(lead_id=waiting.id, subject="Second note", body="Waiting.", status="sent"))
    session.commit()
    track_id = track.id
    session.close()

    client = TestClient(app)
    board = client.get("/")
    assert board.status_code == 200
    assert "promotions" in board.text
    assert "Elzera focus" in board.text
    assert "1 waiting on a reply" in board.text
    room = client.get(f"/tracks/{track_id}")
    assert "Night Rooms" in room.text
    assert "unchecked" in room.text
    assert "Ada" in room.text
    assert "It is on the playlist." in room.text
    assert "placed" in room.text


def test_spotify_refresh_saves_artwork_and_does_not_invent_streams(tmp_path):
    app, session, track, campaign, playlist = _desk(tmp_path)
    placement = ops.record_placement(
        session,
        track_id=track.id,
        playlist_id=playlist.id,
        campaign_id=campaign.id,
        evidence_type="curator_confirmation",
        evidence_note="",
        first_known=date.today() - timedelta(days=3),
        last_known=date.today() - timedelta(days=3),
    )
    session.commit()

    def get(path):
        if path.startswith("/v1/tracks/"):
            return {
                "name": "String Garden",
                "artists": [{"name": "Elzera"}],
                "album": {"images": [{"url": "https://img.example/art.jpg"}]},
            }
        raise SpotifyAccessError("closed")

    client = SpotifyClient("client", "secret", token_post=lambda: "token", get=get)
    notice = ops.refresh_spotify_track(session, track.id, client, date.today())
    session.flush()
    assert "not readable" in notice
    assert track.artwork_url == "https://img.example/art.jpg"
    assert session.get(Placement, placement.id).lineup_status == "not_readable"
    assert session.scalars(select(MetricSnapshot)).all() == []
    session.close()


def test_spotify_credentials_are_required():
    try:
        SpotifyClient(" ", " ")
    except SpotifyError as exc:
        assert "SPOTIFY_CLIENT_ID" in str(exc)
    else:
        raise AssertionError("missing credentials should fail")

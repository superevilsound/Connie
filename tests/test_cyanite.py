import hashlib
import hmac
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from connie.db.models import Comparison, PlatformId, Playlist, SubmissionRoute
from connie.web.app import create_app
from connie.db.session import create_schema, make_engine, make_session_factory
from connie.discovery.cyanite import CyaniteClient, CyaniteError
from connie.services import operations as ops


@pytest.fixture()
def session(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path}/cyanite.sqlite")
    create_schema(engine)
    factory = make_session_factory(engine)
    db = factory()
    try:
        yield db
        db.commit()
    finally:
        db.close()


class FakeCyanite:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def __call__(self, query, variables):
        self.calls.append(variables)
        if "libraryTracks" in query:
            return self.responses["library"]
        if "advancedSearch" in query:
            return self.responses["similar"]
        return self.responses["playlists"]


def _client():
    fake = FakeCyanite(
        {
            "library": {"data": {"libraryTracks": {"edges": [{"node": {"id": "lib-1", "title": "Focus", "externalId": "abc"}}]}}},
            "similar": {
                "data": {
                    "advancedSearch": {
                        "__typename": "AdvancedSearchConnection",
                        "edges": [
                            {
                                "node": {
                                    "score": 0.82,
                                    "track": {"__typename": "AdvancedSearchNodeSpotifyTrack", "id": "similar1", "title": "Night Birds - Lantern"},
                                }
                            }
                        ],
                    }
                }
            },
            "playlists": {
                "data": {
                    "playlistMatching": {
                        "__typename": "PlaylistMatchingConnection",
                        "edges": [
                            {
                                "node": {
                                    "id": "pl-good",
                                    "name": "Night Rooms",
                                    "description": "Slow songs.",
                                    "url": "https://open.spotify.com/playlist/goodroom",
                                }
                            },
                            {
                                "node": {
                                    "id": "pl-bot",
                                    "name": "Guaranteed streams",
                                    "description": "We guarantee placement.",
                                    "url": "https://open.spotify.com/playlist/botroom",
                                }
                            },
                        ],
                    }
                }
            },
        }
    )
    return CyaniteClient("test-token", post=fake), fake


def test_cyanite_matches_stay_unapproved_and_block_guaranteed_playlists(session):
    artist = ops.seed_pilot(session)
    session.flush()
    track = artist.releases[0].tracks[0]
    client, _fake = _client()
    notice = ops.import_cyanite_matches(session, track.id, client)
    session.flush()
    assert "1 similar" in notice
    comparison = session.scalar(select(Comparison))
    assert comparison.status == "pending"
    assert comparison.reference_artist == "Night Birds"
    assert comparison.reference_track == "Lantern"
    assert comparison.following_figure is None
    assert comparison.link.endswith("similar1")
    good = session.scalar(select(Playlist).where(Playlist.canonical_id == "goodroom"))
    bot = session.scalar(select(Playlist).where(Playlist.canonical_id == "botroom"))
    good_route = session.scalar(select(SubmissionRoute).where(SubmissionRoute.playlist_id == good.id))
    assert good.legitimacy == "unknown"
    assert good_route.status == "unknown"
    assert bot.legitimacy == "illegitimate"
    assert session.scalar(select(PlatformId).where(PlatformId.platform == "cyanite")).external_id == "lib-1"
    campaign = ops.create_campaign(
        session,
        track_id=track.id,
        platform="spotify",
        name="Elzera",
        target_date=date(2027, 5, 28),
        baseline_listens=None,
    )
    session.flush()
    ops.save_voice_guide(session, tone="Human.", guidance="", phrases_to_avoid="", approved_by="operator")
    leads = {lead.playlist.name: lead for lead in ops.rank_campaign(session, campaign.id)}
    assert leads["Night Rooms"].status == "held"
    assert leads["Guaranteed streams"].status == "held"


def test_missing_library_track_is_explained():
    client = CyaniteClient("test-token", post=lambda query, variables: {"data": {"libraryTracks": {"edges": []}}})
    with pytest.raises(CyaniteError, match="library"):
        client.matches_for_spotify_track("abc")


def test_ineligible_similarity_still_returns_playlist_fits():
    def post(query, variables):
        if "advancedSearch" in query:
            return {"data": {"advancedSearch": {"__typename": "AdvancedSearchError", "code": "notEligible", "message": "Your account is not eligible for doing an advanced search."}}}
        if "playlistMatching" in query:
            return {
                "data": {
                    "playlistMatching": {
                        "__typename": "PlaylistMatchingConnection",
                        "edges": [{"node": {"id": "pl", "name": "Night Rooms", "description": "Slow.", "url": "https://open.spotify.com/playlist/good"}}],
                    }
                }
            }
        return {"data": {"libraryTracks": {"edges": []}}}

    matches = CyaniteClient("test-token", post=post).matches_for_spotify_track("abc", library_track_id="lib-1")
    assert matches.songs == []
    assert matches.playlists[0].name == "Night Rooms"
    assert "not eligible" in matches.notice


def test_token_is_required():
    with pytest.raises(CyaniteError, match="CYANITE_ACCESS_TOKEN"):
        CyaniteClient("  ")


def test_webhook_checks_the_cyanite_signature(tmp_path, monkeypatch):
    monkeypatch.setenv("CYANITE_WEBHOOK_SECRET", "secret")
    app = create_app(f"sqlite:///{tmp_path}/webhook.sqlite")
    client = TestClient(app)
    body = b'{"type":"AudioAnalysisV6","data":{"libraryTrackId":"1"}}'
    signature = hmac.new(b"secret", body, hashlib.sha512).hexdigest()
    signed = client.post("/webhooks/cyanite", content=body, headers={"Signature": signature})
    unsigned = client.post("/webhooks/cyanite", content=body)
    test_event = client.post("/webhooks/cyanite", content=b'{"type":"TEST"}')
    assert signed.status_code == 200
    assert unsigned.status_code == 400
    assert test_event.status_code == 200

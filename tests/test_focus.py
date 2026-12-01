from datetime import date

import pytest
from sqlalchemy import select

from connie.db.models import PlatformId, Playlist, Track
from connie.db.session import create_schema, make_engine, make_session_factory
from connie.discovery.cyanite import CyaniteClient, CyaniteError
from connie.platforms.spotify import PlaylistSearchHit
from connie.services import operations as ops

TODAY = date(2026, 11, 29)


@pytest.fixture()
def session(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path}/focus.sqlite")
    create_schema(engine)
    factory = make_session_factory(engine)
    db = factory()
    try:
        yield db
        db.commit()
    finally:
        db.close()


class Dispatch:
    def __init__(self, responses):
        self.responses = responses

    def __call__(self, query, variables):
        if "fileUploadRequest" in query:
            return self.responses["upload"]
        if "libraryTrackCreate" in query:
            return self.responses["create"]
        if "audioAnalysisV6" in query:
            return self.responses["analysis"]
        if "advancedSearch" in query:
            return self.responses["similar"]
        if "playlistMatching" in query:
            return self.responses["playlists"]
        return self.responses["library"]


def _cyanite():
    responses = {
        "library": {
            "data": {
                "libraryTracks": {
                    "edges": [
                        {"node": {"id": "lib-new", "title": "Elzera - Palo Santo", "externalId": ""}},
                        {"node": {"id": "lib-seed", "title": "Focus track", "externalId": "6n3DnARRFaXveC5nY7cpkh"}},
                    ]
                }
            }
        },
        "analysis": {
            "data": {
                "libraryTrack": {
                    "__typename": "LibraryTrack",
                    "id": "lib-seed",
                    "title": "Focus track",
                    "audioAnalysisV6": {
                        "__typename": "AudioAnalysisV6Finished",
                        "result": {"bpm": 92, "key": "A minor", "moodTags": ["hazy"], "genreTags": []},
                    },
                }
            }
        },
        "similar": {
            "data": {
                "advancedSearch": {
                    "__typename": "AdvancedSearchConnection",
                    "edges": [
                        {
                            "node": {
                                "score": 0.8,
                                "track": {
                                    "__typename": "AdvancedSearchNodeSpotifyTrack",
                                    "id": "sim-1",
                                    "title": "Night Birds - Lantern",
                                },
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
                                "id": "pl-1",
                                "name": "Night Rooms",
                                "description": "Slow songs.",
                                "url": "https://open.spotify.com/playlist/goodroom",
                            }
                        }
                    ],
                }
            }
        },
        "upload": {"data": {"fileUploadRequest": {"__typename": "FileUploadRequest", "id": "up-1", "uploadUrl": "https://upload.test/mp3"}}},
        "create": {
            "data": {
                "libraryTrackCreate": {
                    "__typename": "LibraryTrackCreateSuccess",
                    "createdLibraryTrack": {"id": "lib-upload", "title": "New Room"},
                }
            }
        },
    }
    return CyaniteClient("token", post=Dispatch(responses), upload=lambda url, data: None)


class FakeSearch:
    def search_playlists(self, query, limit=5):
        assert query == "Night Birds"
        return [
            PlaylistSearchHit("goodroom", "Night Rooms", "https://open.spotify.com/playlist/goodroom", "Ada", 1200),
            PlaylistSearchHit("extra-1", "Night Birds radio", "https://open.spotify.com/playlist/extra-1", "Sam", None),
        ]


def test_library_sync_links_seed_and_adds_a_focus_track(session):
    ops.seed_pilot(session)
    session.flush()
    notice = ops.sync_cyanite_library(session, _cyanite())
    titles = {track.title for track in ops.cyanite_focus_tracks(session)}
    assert "Focus track" in titles
    assert "Palo Santo" in titles
    assert "new focus" in notice
    seed = session.scalar(select(Track).where(Track.title == "Focus track"))
    linked = session.scalar(select(PlatformId).where(PlatformId.track_id == seed.id, PlatformId.platform == "cyanite"))
    assert linked.external_id == "lib-seed"


def test_upload_rejects_a_non_mp3_and_accepts_an_mp3(session):
    client = _cyanite()
    with pytest.raises(CyaniteError):
        client.upload_master("song.wav", b"123", title="New Room")
    ref = client.upload_master("song.mp3", b"123", title="New Room", external_id="spot-9")
    track, created = ops._ensure_library_track(session, ref)
    assert created is True
    assert track.is_focus is True
    assert track.title == "New Room"


def test_pull_analysis_playlists_and_unverified_candidates(session):
    ops.seed_pilot(session)
    session.flush()
    ops.sync_cyanite_library(session, _cyanite())
    track = session.scalar(select(Track).where(Track.title == "Focus track"))
    notice = ops.pull_cyanite_analysis(session, track.id, _cyanite(), FakeSearch())
    session.refresh(track)
    assert track.analysis["fields"]["bpm"] == "92"
    assert track.analysis_notice == ""
    assert track.analysis["fields"]["genres"] == ""
    assert "not eligible" not in notice
    cyanite = session.scalar(select(Playlist).where(Playlist.canonical_id == "goodroom"))
    extra = session.scalar(select(Playlist).where(Playlist.canonical_id == "extra-1"))
    assert cyanite.source == "cyanite"
    assert extra.source == "spotify_keyword"
    assert extra.unverified is True
    assert extra.follower_count is None
    assert "unverified" in notice
    cyanite.follower_count = 50
    rows = ops.identified_playlists(session, track, sort="followers")
    assert rows[0]["playlist"].canonical_id == "goodroom"
    assert rows[-1]["playlist"].canonical_id == "extra-1"
    with pytest.raises(ValueError):
        ops.launch_selected_campaign(
            session,
            track.id,
            name="Elzera focus",
            target_date=TODAY,
            baseline_listens=None,
            tracked_spend_cents=0,
        )
    opened = ops.create_campaign(
        session,
        track_id=track.id,
        platform="spotify",
        name="Elzera focus",
        target_date=TODAY,
        baseline_listens=None,
    )
    ops.set_playlist_selected(session, opened.id, extra.id, True)
    ops.confirm_playlist_contact(
        session,
        extra.id,
        address="sam@example.com",
        kind="email",
        fee="none",
        curator_name="Sam",
    )
    confirmed = ops.identified_playlists(session, track, contact="confirmed")
    assert [row["playlist"].id for row in confirmed] == [extra.id]
    campaign = ops.launch_selected_campaign(
        session,
        track.id,
        name="Elzera focus",
        target_date=TODAY,
        baseline_listens=None,
        tracked_spend_cents=0,
    )
    assert campaign.id == opened.id
    assert campaign.track_id == track.id
    lead = {item.playlist_id: item for item in campaign.leads}[extra.id]
    assert lead.status == "held"


def test_contact_search_and_paid_fee_stay_blocked(session):
    ops.seed_pilot(session)
    session.flush()
    track = session.scalar(select(Track).where(Track.title == "Focus track"))
    playlist = ops.add_playlist(
        session,
        platform="spotify",
        canonical_id="paid-room",
        name="Paid Room",
        matching_tracks=track.title,
        legitimacy="legitimate",
        route_status="unknown",
        source="cyanite",
        remember_source=True,
    )
    ops.search_playlist_contact(
        session,
        playlist.id,
        fetch=lambda query: 'See <a href="https://example.com/submit">submit</a> at ada@example.com',
    )
    session.refresh(playlist)
    assert playlist.contact_candidates[0]["address"] == "ada@example.com"
    ops.confirm_playlist_contact(
        session,
        playlist.id,
        address="ada@example.com",
        kind="email",
        fee="paid",
        curator_name="Ada",
    )
    opened = ops.create_campaign(
        session,
        track_id=track.id,
        platform="spotify",
        name="Elzera focus",
        target_date=TODAY,
        baseline_listens=None,
    )
    ops.set_playlist_selected(session, opened.id, playlist.id, True)
    campaign = ops.launch_selected_campaign(
        session,
        track.id,
        name="Elzera focus",
        target_date=TODAY,
        baseline_listens=None,
        tracked_spend_cents=0,
    )
    lead = campaign.leads[0]
    assert "paid submission is above the ceiling" in lead.rank_inputs["blocked_reasons"]


def test_trusted_placement_closes_the_lead(session):
    ops.seed_pilot(session)
    session.flush()
    track = session.scalar(select(Track).where(Track.title == "Focus track"))
    playlist = ops.add_playlist(
        session,
        platform="spotify",
        canonical_id="night-rooms",
        name="Night Rooms",
        matching_tracks=track.title,
        legitimacy="legitimate",
        route_status="confirmed",
        route_kind="email",
        route_address="ada@example.com",
        curator_name="Ada",
        curator_email="ada@example.com",
        fee="none",
    )
    campaign = ops.create_campaign(
        session,
        track_id=track.id,
        platform="spotify",
        name="Elzera focus",
        target_date=TODAY,
        baseline_listens=None,
    )
    session.flush()
    lead = ops.rank_campaign(session, campaign.id)[0]
    lead.status = "sent"
    ops.record_placement(
        session,
        track_id=track.id,
        playlist_id=playlist.id,
        campaign_id=campaign.id,
        evidence_type="curator_confirmation",
        evidence_note="On the playlist.",
        first_known=TODAY,
        last_known=TODAY,
    )
    session.refresh(lead)
    assert lead.status == "placed"
    ops.rank_campaign(session, campaign.id)
    session.refresh(lead)
    assert lead.status == "placed"

from datetime import date

from fastapi.testclient import TestClient
from sqlalchemy import select

from connie.db.models import Artist, AuditEvent, Lead, Playlist, Release, Track
from connie.db.session import create_schema, make_engine, make_session_factory
from connie.services import operations as ops
from connie.web.app import create_app

TODAY = date(2026, 11, 30)


def test_selection_stays_on_one_campaign(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path}/share.sqlite")
    create_schema(engine)
    session = make_session_factory(engine)()
    artist = Artist(name="Elzera")
    release = Release(artist=artist, title="String Garden")
    first = Track(release=release, title="One")
    second = Track(release=release, title="Two")
    session.add(artist)
    session.flush()
    left = ops.create_campaign(session, track_id=first.id, platform="spotify", name="One", target_date=TODAY, baseline_listens=None)
    right = ops.create_campaign(session, track_id=second.id, platform="spotify", name="Two", target_date=TODAY, baseline_listens=None)
    shared = ops.add_playlist(
        session,
        platform="spotify",
        canonical_id="shared-room",
        name="Shared Room",
        matching_tracks="One, Two",
        legitimacy="legitimate",
        route_status="confirmed",
        route_kind="email",
        route_address="ada@example.com",
        curator_name="Ada",
        curator_email="ada@example.com",
        fee="none",
    )
    ops.set_playlist_selected(session, left.id, shared.id, True)
    session.flush()
    other = session.scalar(select(Lead).where(Lead.campaign_id == right.id, Lead.playlist_id == shared.id))
    chosen = session.scalar(select(Lead).where(Lead.campaign_id == left.id, Lead.playlist_id == shared.id))
    assert chosen.selected is True
    assert other is None
    assert shared.selected is False
    ops.launch_selected_campaign(session, first.id, name="One", target_date=TODAY, baseline_listens=None, tracked_spend_cents=0)
    session.refresh(chosen)
    assert chosen.selected is True
    assert session.scalar(select(Lead).where(Lead.campaign_id == right.id, Lead.playlist_id == shared.id)) is None
    session.close()


def test_repeated_promote_returns_the_open_campaign_until_it_is_archived(tmp_path):
    app = create_app(f"sqlite:///{tmp_path}/promote.sqlite")
    session = app.state.session_factory()
    artist = ops.seed_pilot(session)
    session.commit()
    track_id = artist.releases[0].tracks[0].id
    session.close()
    client = TestClient(app)
    first = client.post(
        f"/tracks/{track_id}/campaigns",
        data={"platform": "spotify", "name": "Elzera focus", "target_date": "", "baseline_listens": "", "tracked_spend_cents": "0"},
        follow_redirects=False,
    )
    second = client.post(
        f"/tracks/{track_id}/campaigns",
        data={"platform": "spotify", "name": "Another", "target_date": "", "baseline_listens": "", "tracked_spend_cents": "0"},
        follow_redirects=False,
    )
    assert first.headers["location"].split("?")[0] == second.headers["location"].split("?")[0]
    campaign_id = first.headers["location"].split("/")[2].split("?")[0]
    opened = client.get(f"/tracks/{track_id}/promote", follow_redirects=False)
    assert opened.headers["location"] == f"/campaigns/{campaign_id}"
    client.post(f"/campaigns/{campaign_id}/archive", follow_redirects=False)
    third = client.post(
        f"/tracks/{track_id}/campaigns",
        data={"platform": "spotify", "name": "Later", "target_date": "", "baseline_listens": "", "tracked_spend_cents": "0"},
        follow_redirects=False,
    )
    assert third.headers["location"].split("/")[2].split("?")[0] != campaign_id


def test_a_lead_from_another_campaign_cannot_be_drafted(tmp_path):
    app = create_app(f"sqlite:///{tmp_path}/guard.sqlite")
    session = app.state.session_factory()
    artist = Artist(name="Elzera")
    release = Release(artist=artist, title="String Garden")
    first = Track(release=release, title="One")
    second = Track(release=release, title="Two")
    session.add(artist)
    session.flush()
    left = ops.create_campaign(session, track_id=first.id, platform="spotify", name="One", target_date=TODAY, baseline_listens=None)
    right = ops.create_campaign(session, track_id=second.id, platform="spotify", name="Two", target_date=TODAY, baseline_listens=None)
    playlist = Playlist(platform="spotify", canonical_id="room", name="Room")
    session.add(playlist)
    session.flush()
    lead = Lead(campaign_id=left.id, playlist_id=playlist.id, status="held")
    session.add(lead)
    session.commit()
    lead_id = lead.id
    right_id = right.id
    session.close()
    client = TestClient(app)
    response = client.post("/outreach/draft", data={"campaign": right_id, "lead_id": lead_id}, follow_redirects=False)
    assert response.status_code == 303
    assert "part%20of%20this%20campaign" in response.headers["location"]
    session = app.state.session_factory()
    assert session.get(Lead, lead_id).pitches == []
    session.close()


def test_global_selection_copies_only_when_one_campaign_owns_the_playlist(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path}/migrate.sqlite")
    create_schema(engine)
    session = make_session_factory(engine)()
    artist = Artist(name="Elzera")
    release = Release(artist=artist, title="String Garden")
    owned = Track(release=release, title="Owned")
    shared_a = Track(release=release, title="Shared A")
    shared_b = Track(release=release, title="Shared B")
    session.add(artist)
    session.flush()
    campaign = ops.create_campaign(
        session, track_id=owned.id, platform="spotify", name="Owned", target_date=TODAY, baseline_listens=None
    )
    left = ops.create_campaign(
        session, track_id=shared_a.id, platform="spotify", name="A", target_date=TODAY, baseline_listens=None
    )
    right = ops.create_campaign(
        session, track_id=shared_b.id, platform="spotify", name="B", target_date=TODAY, baseline_listens=None
    )
    clear = Playlist(platform="spotify", canonical_id="clear", name="Clear", selected=True, matching_tracks="Owned")
    ambiguous = Playlist(
        platform="spotify", canonical_id="ambiguous", name="Ambiguous", selected=True, matching_tracks="Shared A, Shared B"
    )
    session.add_all([clear, ambiguous])
    session.commit()
    ops.migrate_playlist_selection(session)
    session.commit()
    copied = session.scalar(select(Lead).where(Lead.campaign_id == campaign.id, Lead.playlist_id == clear.id))
    assert copied is not None and copied.selected is True
    assert session.scalar(select(Lead).where(Lead.campaign_id == left.id, Lead.playlist_id == ambiguous.id)) is None
    assert session.scalar(select(Lead).where(Lead.campaign_id == right.id, Lead.playlist_id == ambiguous.id)) is None
    assert clear.selected is True
    note = session.scalar(select(AuditEvent).where(AuditEvent.action == "selection_unresolved"))
    assert note is not None
    ops.migrate_playlist_selection(session)
    assert session.scalar(select(Lead).where(Lead.campaign_id == campaign.id, Lead.playlist_id == clear.id)).selected is True
    session.close()

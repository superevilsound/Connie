from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from connie.db.models import Artist, Message, MetricSnapshot, Release, SendAttempt, Suppression, Track
from connie.db.session import create_schema, make_engine, make_session_factory
from connie.domain.metrics import required_pace
from connie.mail.simulator import SimulatedMailbox
from connie.services import operations as ops
from connie.worker.loop import run_available

TODAY = date(2026, 11, 29)
TARGET = TODAY + timedelta(days=180)
EVIDENCE = "Night Birds listeners already live in these slow, nocturnal rooms."


@pytest.fixture()
def session(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path}/connie.sqlite")
    create_schema(engine)
    factory = make_session_factory(engine)
    db = factory()
    try:
        yield db
        db.commit()
    finally:
        db.close()


def _pilot(session):
    artist = ops.seed_pilot(session)
    session.flush()
    track = artist.releases[0].tracks[0]
    ops.save_voice_guide(
        session,
        tone="Short, human, and specific.",
        guidance="Sound like a person at Super Evil.",
        phrases_to_avoid="guaranteed streams\nbot playlist",
        approved_by="operator",
    )
    ops.add_comparison(
        session,
        track_id=track.id,
        kind="listener_facing",
        reference_artist="Night Birds",
        reference_track="Lantern",
        link="https://open.spotify.com/track/example",
        following_source="Spotify for Artists",
        following_figure=250_000,
        following_as_of=TODAY,
        evidence=EVIDENCE,
        playlists_note="Night Rooms",
        approved_by="operator",
        fit_score=90,
    )
    return artist, track


def _playlist(session, **kwargs):
    defaults = dict(
        platform="spotify",
        owner_name="A curator",
        source_url="https://open.spotify.com/playlist/example",
        checked_at=TODAY,
        activity_score=70,
        legitimacy="legitimate",
        route_status="confirmed",
        route_kind="email",
        curator_relationship="none",
        is_goal=False,
    )
    defaults.update(kwargs)
    return ops.add_playlist(session, **defaults)


def _campaign(session, track, spend=0):
    campaign = ops.create_campaign(
        session,
        track_id=track.id,
        platform="spotify",
        name="Elzera focus",
        target_date=TARGET,
        baseline_listens=20_000,
        tracked_spend_cents=spend,
    )
    session.flush()
    ops.approve_policy(
        session,
        campaign.id,
        sender="desk@superevil.example",
        daily_cap=5,
        followup_business_days=7,
        paid_ceiling_cents=0,
        cooldown_days=30,
        approved_by="operator",
    )
    return campaign


def test_seed_is_only_the_focus_track(session):
    artist = ops.seed_pilot(session)
    session.flush()
    assert artist.name == "Elzera"
    assert artist.releases[0].title == "String Garden"
    track = artist.releases[0].tracks[0]
    assert track.direct_link.endswith("6n3DnARRFaXveC5nY7cpkh")
    assert session.scalar(select(func.count()).select_from(Artist)) == 1
    again = ops.seed_pilot(session)
    assert again.id == artist.id


def test_required_pace_matches_the_planning_example():
    status, pace, shortfall = required_pace(100_000, 1_000_000, date(2026, 5, 1), date(2025, 11, 2))
    # 180 calendar days from 2025-11-02 is 2026-05-01.
    assert (date(2026, 5, 1) - date(2025, 11, 2)).days == 180
    assert status == "in_progress"
    assert pace == 5_000
    assert shortfall is None
    assert required_pace(1_000_000, 1_000_000, TARGET, TODAY)[0] == "achieved"
    status, pace, shortfall = required_pace(100_000, 1_000_000, TODAY - timedelta(days=1), TODAY)
    assert status == "expired"
    assert shortfall == 900_000
    assert pace is None


def test_blocked_routes_never_enter_the_queue_and_pitches_stay_specific(session):
    _artist, track = _pilot(session)
    good = _playlist(
        session,
        canonical_id="good-1",
        name="Night Rooms",
        route_address="night@example.com",
        curator_name="Ada",
        curator_email="night@example.com",
        matching_tracks="Lantern",
        is_goal=True,
    )
    _playlist(
        session,
        canonical_id="bot-1",
        name="Bot Farm",
        legitimacy="illegitimate",
        illegitimate_reason="Sold as guaranteed streams.",
        route_status="illegitimate",
        route_address="farm@example.com",
        curator_email="farm@example.com",
    )
    _playlist(
        session,
        canonical_id="stale-1",
        name="Old Signal",
        route_status="stale",
        route_address="old@example.com",
        curator_email="old@example.com",
    )
    _playlist(
        session,
        canonical_id="goal-1",
        name="Unrouted Goal",
        route_status="unknown",
        route_kind="manual",
        route_address="",
        is_goal=True,
    )
    campaign = _campaign(session, track)
    leads = {lead.playlist.name: lead for lead in ops.rank_campaign(session, campaign.id)}
    assert leads["Night Rooms"].status == "recommended"
    assert "Night Birds" in leads["Night Rooms"].rank_reason
    assert "250,000" in leads["Night Rooms"].rank_reason
    assert leads["Bot Farm"].status == "held"
    assert leads["Old Signal"].status == "held"
    assert leads["Unrouted Goal"].status == "held"
    assert good.id

    pitch = ops.draft_for_lead(session, leads["Night Rooms"].id)
    assert pitch.status == "draft"
    assert "Night Rooms" in pitch.body
    assert EVIDENCE in pitch.body
    assert track.direct_link in pitch.body
    assert pitch.voice_guide_version == 1

    pitch.subject = "New music"
    pitch.body = "Please listen to my song."
    rejected = ops.approve_pitch(session, pitch.id, "operator")
    assert rejected.status == "rejected"
    assert "playlist-specific" in rejected.rejection_reason

    redraft = ops.draft_for_lead(session, leads["Night Rooms"].id)
    approved = ops.approve_pitch(session, redraft.id, "operator")
    assert approved.status == "approved"
    ops.enqueue_pitch(session, approved.id)
    bot_pitch = ops.draft_for_lead(session, leads["Bot Farm"].id)
    assert bot_pitch.status == "rejected"
    with pytest.raises(ValueError):
        ops.enqueue_pitch(session, bot_pitch.id)


def test_simulated_send_is_idempotent_and_uncertain_sends_are_held(session):
    _artist, track = _pilot(session)
    _playlist(
        session,
        canonical_id="good-1",
        name="Night Rooms",
        route_address="night@example.com",
        curator_name="Ada",
        curator_email="night@example.com",
    )
    campaign = _campaign(session, track)
    lead = ops.rank_campaign(session, campaign.id)[0]
    pitch = ops.draft_for_lead(session, lead.id)
    ops.approve_pitch(session, pitch.id, "operator")
    attempt = ops.enqueue_pitch(session, pitch.id)
    session.commit()

    transport = SimulatedMailbox()
    assert run_available(session, transport) == ["sent"]
    assert transport.calls == [attempt.idempotency_key]
    assert session.scalar(select(func.count()).select_from(Message)) == 1
    assert run_available(session, transport) == []
    assert transport.calls == [attempt.idempotency_key]

    # A second pitch proves a crash after acceptance cannot send again.
    _playlist(
        session,
        canonical_id="good-2",
        name="Amber List",
        route_address="amber@example.com",
        curator_name="Bea",
        curator_email="amber@example.com",
        activity_score=40,
    )
    leads = {item.playlist.name: item for item in ops.rank_campaign(session, campaign.id)}
    second = ops.draft_for_lead(session, leads["Amber List"].id)
    ops.approve_pitch(session, second.id, "operator")
    crashed = ops.enqueue_pitch(session, second.id)
    crashed.provider_message_id = f"sim-{crashed.idempotency_key}"
    crashed.status = "pending"
    from connie.db.models import Job

    job = session.get(Job, crashed.job_id)
    job.status = "leased"
    job.lease_until = datetime.now(timezone.utc) - timedelta(minutes=5)
    session.commit()
    spy = SimulatedMailbox()
    assert run_available(session, spy) == ["sent"]
    assert spy.calls == []
    assert session.scalar(select(func.count()).select_from(Message).where(Message.provider_message_id == crashed.provider_message_id)) == 1

    _playlist(
        session,
        canonical_id="good-3",
        name="Quiet Index",
        route_address="quiet@example.com",
        curator_email="quiet@example.com",
        curator_name="Cy",
    )
    leads = {item.playlist.name: item for item in ops.rank_campaign(session, campaign.id)}
    third = ops.draft_for_lead(session, leads["Quiet Index"].id)
    ops.approve_pitch(session, third.id, "operator")
    ops.enqueue_pitch(session, third.id)
    session.commit()
    uncertain = SimulatedMailbox(mode="uncertain")
    assert run_available(session, uncertain) == ["held"]
    assert len(uncertain.calls) == 1
    assert run_available(session, uncertain) == []
    assert len(uncertain.calls) == 1


def test_opt_out_covers_every_artist(session):
    _artist, track = _pilot(session)
    _playlist(
        session,
        canonical_id="shared-1",
        name="Shared Room",
        route_address="shared@example.com",
        curator_email="shared@example.com",
        curator_name="Dee",
    )
    campaign = _campaign(session, track)
    lead = ops.rank_campaign(session, campaign.id)[0]
    pitch = ops.draft_for_lead(session, lead.id)
    ops.approve_pitch(session, pitch.id, "operator")
    ops.enqueue_pitch(session, pitch.id)

    other = Artist(name="Marble Twin")
    release = Release(artist=other, title="Other Release")
    other_track = Track(release=release, title="Other Song", direct_link="https://example.test/other")
    session.add(other)
    session.flush()
    ops.add_comparison(
        session,
        track_id=other_track.id,
        kind="listener_facing",
        reference_artist="Night Birds",
        reference_track="Lantern",
        link="",
        following_source="Spotify for Artists",
        following_figure=10_000,
        following_as_of=TODAY,
        evidence=EVIDENCE,
        playlists_note="",
        approved_by="operator",
        fit_score=70,
    )
    other_campaign = ops.create_campaign(
        session,
        track_id=other_track.id,
        platform="spotify",
        name="Marble Twin",
        target_date=TARGET,
        baseline_listens=None,
    )
    session.flush()
    ops.approve_policy(
        session,
        other_campaign.id,
        sender="desk@superevil.example",
        daily_cap=5,
        followup_business_days=7,
        paid_ceiling_cents=0,
        cooldown_days=30,
        approved_by="operator",
    )
    other_lead = ops.rank_campaign(session, other_campaign.id)[0]
    other_pitch = ops.draft_for_lead(session, other_lead.id)
    ops.approve_pitch(session, other_pitch.id, "operator")
    ops.enqueue_pitch(session, other_pitch.id)
    session.commit()

    ops.suppress_email(session, "shared@example.com", "opt_out")
    session.commit()
    transport = SimulatedMailbox()
    assert run_available(session, transport) == []
    assert transport.calls == []
    statuses = set(session.scalars(select(SendAttempt.status)).all())
    assert statuses == {"suppressed"}
    assert session.scalar(select(Suppression).where(Suppression.email == "shared@example.com"))


def test_guaranteed_play_offer_is_suppressed_and_excluded(session):
    _artist, track = _pilot(session)
    playlist = _playlist(
        session,
        canonical_id="good-1",
        name="Night Rooms",
        route_address="night@example.com",
        curator_email="night@example.com",
        curator_name="Ada",
    )
    campaign = _campaign(session, track)
    lead = ops.rank_campaign(session, campaign.id)[0]
    pitch = ops.draft_for_lead(session, lead.id)
    ops.approve_pitch(session, pitch.id, "operator")
    ops.enqueue_pitch(session, pitch.id)
    run_available(session, SimulatedMailbox())
    ops.record_reply(session, pitch.id, "We can guarantee streams if you pay.", "night@example.com")
    session.flush()
    assert session.scalar(select(Suppression).where(Suppression.email == "night@example.com")).reason == "guaranteed_play"
    session.refresh(playlist)
    assert playlist.legitimacy == "illegitimate"


def test_placement_reimport_and_artist_scoped_report(session):
    artist, track = _pilot(session)
    playlist = _playlist(
        session,
        canonical_id="good-1",
        name="Night Rooms",
        route_address="night@example.com",
        curator_email="night@example.com",
        curator_name="Ada",
    )
    bot = _playlist(
        session,
        canonical_id="bot-1",
        name="Bot Farm",
        legitimacy="illegitimate",
        illegitimate_reason="Bot playlist.",
        route_status="illegitimate",
        route_address="farm@example.com",
        curator_email="farm@example.com",
    )
    campaign = _campaign(session, track, spend=5_000)
    lead = {item.playlist.name: item for item in ops.rank_campaign(session, campaign.id)}["Night Rooms"]
    pitch = ops.draft_for_lead(session, lead.id)
    ops.approve_pitch(session, pitch.id, "operator")
    ops.enqueue_pitch(session, pitch.id)
    run_available(session, SimulatedMailbox())

    placement = ops.record_placement(
        session,
        track_id=track.id,
        playlist_id=playlist.id,
        campaign_id=campaign.id,
        evidence_type="curator_confirmation",
        evidence_note="Curator confirmed the add.",
        first_known=TODAY,
        last_known=None,
    )
    session.flush()
    assert placement.trusted is True
    board = ops.dashboard_for_track(session, track.id, TODAY)
    assert board["confirmed_adds"] == 1
    assert board["report"].lifetime is None

    ops.import_metrics_csv(
        session,
        "\n".join(
            [
                "platform,track_key,playlist_key,metric,value,interval_start,interval_end,as_of,source,trusted",
                "spotify,6n3DnARRFaXveC5nY7cpkh,,lifetime_streams,100000,,,2026-11-01,spotify_for_artists,true",
                "spotify,6n3DnARRFaXveC5nY7cpkh,,streams_28d,28000,2026-10-04,2026-10-31,2026-11-01,spotify_for_artists,true",
                "spotify,6n3DnARRFaXveC5nY7cpkh,,saves,,,,,spotify_for_artists,true",
                "spotify,6n3DnARRFaXveC5nY7cpkh,good-1,playlist_streams,500,2026-10-01,2026-10-28,2026-11-01,spotify_for_artists,true",
                "spotify,6n3DnARRFaXveC5nY7cpkh,good-1,playlist_streams,900,2026-10-15,2026-11-10,2026-11-12,spotify_for_artists,true",
                "spotify,6n3DnARRFaXveC5nY7cpkh,bot-1,playlist_streams,999999,2026-10-01,2026-10-28,2026-11-01,bot farm,true",
            ]
        ),
        "sample.csv",
    )
    ops.import_metrics_csv(
        session,
        "\n".join(
            [
                "platform,track_key,playlist_key,metric,value,interval_start,interval_end,as_of,source,trusted",
                "spotify,6n3DnARRFaXveC5nY7cpkh,,lifetime_streams,,,,2026-11-01,spotify_for_artists,true",
                "spotify,6n3DnARRFaXveC5nY7cpkh,,saves,,,,,spotify_for_artists,true",
            ]
        ),
        "again.csv",
    )
    lifetime = session.scalar(
        select(MetricSnapshot).where(MetricSnapshot.metric_kind == "lifetime_streams", MetricSnapshot.trusted.is_(True))
    )
    assert lifetime.value == 100_000
    saves = session.scalar(select(MetricSnapshot).where(MetricSnapshot.metric_kind == "saves"))
    assert saves.availability == "unknown"
    assert saves.value is None
    bot_row = session.scalar(select(MetricSnapshot).where(MetricSnapshot.playlist_id == bot.id))
    assert bot_row.trusted is False

    board = ops.dashboard_for_track(session, track.id, TODAY)
    report = board["report"]
    assert report.target == 1_000_000
    assert report.lifetime == 100_000
    assert report.required_daily == 5_000
    assert report.pace_28 == 1_000
    assert report.sample_size == 1
    assert report.as_of == date(2026, 11, 1)
    assert report.streams_per_10 == 9_000
    assert round(report.cost_per_thousand, 2) == round(50 / 900 * 1000, 2)
    assert "too thin" in report.review
    windows = session.scalars(
        select(MetricSnapshot).where(MetricSnapshot.metric_kind == "playlist_streams", MetricSnapshot.playlist_id == playlist.id)
    ).all()
    assert len(windows) == 2

    other = Artist(name="Marble Twin")
    session.add(other)
    session.flush()
    exported = ops.export_artist_csv(session, artist.id, TODAY)
    assert "Elzera" in exported
    assert "1000000" in exported
    assert "5000" in exported
    assert "Marble Twin" not in exported
    assert "Bot Farm" not in exported

import os
from datetime import datetime, timezone

from sqlalchemy import select

from connie.db.models import Campaign, Lead, ManualSubmission, Placement, Playlist, PlaylistInsight
from connie.discovery import playlist_insights as insights
from connie.domain.calendar import add_business_days, as_ny_date
from connie.services import operations as ops


def today():
    return as_ny_date(datetime.now(timezone.utc))


def refresh(session, playlist):
    data = insights.lookup(playlist.canonical_id)
    details = insights.snapshot(data)
    record = session.get(PlaylistInsight, playlist.id) or PlaylistInsight(playlist_id=playlist.id)
    record.details = details
    record.fetched_at = datetime.now(timezone.utc)
    session.add(record)
    playlist.follower_count = details["followers"]
    if details["owner"]:
        playlist.owner_name = details["owner"]
    return data


def record(session, campaign, playlist):
    lead = ops.campaign_playlist(session, campaign.id, playlist.id)
    if session.get(ManualSubmission, lead.id):
        return
    route = ops._latest_route(session, playlist.id)
    if not route or route.status != "confirmed" or route.kind not in {"email", "form"} or not route.address:
        raise ValueError("Confirm the submission email or form first.")
    policy = ops.current_policy(session, campaign.id)
    day = today()
    session.add(ManualSubmission(lead=lead, destination=route.address, submitted_on=day,
                                 due_on=add_business_days(day, policy.followup_business_days if policy else 7)))
    session.flush()


def awaiting_placement(session, campaign):
    """Selected playlists that were submitted and are not on the song yet."""
    return session.scalars(
        select(ManualSubmission)
        .join(Lead)
        .where(
            Lead.campaign_id == campaign.id,
            Lead.selected.is_(True),
            ManualSubmission.placed_on.is_(None),
        )
    ).all()


def can_check_placement():
    return bool(os.getenv("ARTIST_TOOLS_API_KEY"))


def watch_placements(session, campaign):
    """Check submitted selections once. Stop after the recording is found."""
    if not can_check_placement():
        return []
    confirmed = []
    for item in awaiting_placement(session, campaign):
        try:
            data = refresh(session, item.lead.playlist)
        except ValueError:
            continue
        ops.note_overlap(session, campaign.track, item.lead.playlist, data)
        ops.remember_spotify_owner(session, item.lead.playlist)
        if check(session, item, data):
            confirmed.append(item.lead.playlist.name)
    return confirmed


def check(session, item, data):
    if item.placed_on:
        return False
    day = today()
    spotify_id = ops._spotify_id(session, item.lead.campaign.track)
    if not spotify_id:
        item.last_check = f"{day} · Link this recording’s Spotify ID to check placement."
        return False
    tracks = data.get("tracks") or {}
    seen = any(isinstance(row, dict) and row.get("spotifyId") == spotify_id for row in tracks.get("items") or [])
    item.last_check = f"{day} · No matching recording in the returned lineup."
    if not tracks.get("items"):
        item.last_check = f"{day} · Lineup unavailable."
    if seen and not item.placed_on:
        item.placed_on = day
        ops.record_placement(session, track_id=item.lead.campaign.track_id, playlist_id=item.lead.playlist_id,
                             campaign_id=item.lead.campaign_id, evidence_type="verified_lineup",
                             evidence_note=f"artist.tools playlist lineup; retrieved {day}; source updated {data.get('dataUpdatedAt') or 'unspecified'}",
                             first_known=day, last_known=day)
    if seen:
        item.last_check = f"{day} · Recording found in the returned lineup."
        return True
    return False


def timeline(session, campaign):
    rows = session.scalars(select(ManualSubmission).join(Lead).where(Lead.campaign_id == campaign.id)
                           .order_by(ManualSubmission.due_on)).all()
    day = today()
    result = []
    for item in rows:
        placement = session.scalar(select(Placement.id).where(Placement.campaign_id == campaign.id,
                                   Placement.playlist_id == item.lead.playlist_id,
                                   Placement.track_id == campaign.track_id,
                                   Placement.evidence_type.in_(["verified_lineup", "platform_report"])))
        if item.placed_on or placement:
            status = "Placement observed"
        elif item.replied_on:
            status = "Curator replied"
        elif item.followed_on:
            status = "Follow-up recorded"
        elif day >= item.due_on:
            status = "Follow-up review due"
        else:
            status = "Awaiting reply or placement"
        result.append((item, status, (day - item.submitted_on).days))
    return result


def refresh_all(factory):
    with factory() as session:
        ids = list(session.scalars(select(Playlist.id).where(Playlist.source == "cyanite")))
    issues = []
    for playlist_id in ids:
        with factory.begin() as session:
            playlist = session.get(Playlist, playlist_id)
            try:
                data = refresh(session, playlist)
            except ValueError as exc:
                issues.append(f"{playlist.name}: {exc}")
                continue
            for item in session.scalars(select(ManualSubmission).join(Lead).join(Campaign)
                                       .where(Lead.playlist_id == playlist_id, Lead.selected.is_(True),
                                              Campaign.status != "archived",
                                              ManualSubmission.placed_on.is_(None))):
                check(session, item, data)
    return issues

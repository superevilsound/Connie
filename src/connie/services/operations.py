from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from connie.db.models import (
    Artist,
    AuditEvent,
    Campaign,
    Comparison,
    Curator,
    ImportBatch,
    Job,
    Lead,
    Message,
    MetricSnapshot,
    Pitch,
    Placement,
    PlatformId,
    Playlist,
    PlaylistInsight,
    CyanitePlaylistMatch,
    Policy,
    RankingRule,
    Release,
    SendAttempt,
    SubmissionRoute,
    Suppression,
    Track,
    TrackGoal,
    VoiceGuide,
    ApprovedExample,
    utcnow,
)
from connie.domain.calendar import add_business_days, as_ny_date, next_business_morning
from connie.discovery.contacts import EMAIL, find_public_contacts
from connie.discovery.playlist_insights import form_url
from connie.discovery.cyanite import CyaniteClient, CyaniteMatches, LibraryTrackRef
from connie.domain.legitimacy import classify_reply, looks_illegitimate, source_is_untrusted
from connie.domain.metrics import (
    PaceReport,
    cost_per_thousand,
    required_pace,
    streams_per_ten,
    weekly_review,
)
from connie.domain.pitches import PitchFacts, validate_pitch
from connie.domain.ranking import RankInput, Weights, choose_exploration_id, score_lead
from connie.drafts.base import DraftModel, TemplateDrafter, VoiceContext
from connie.imports.csv_import import parse_bool, parse_date, parse_optional_int, read_dicts

FOCUS_TRACK_ID = "6n3DnARRFaXveC5nY7cpkh"
FOCUS_TRACK_URL = f"https://open.spotify.com/track/{FOCUS_TRACK_ID}"


def audit(session: Session, action: str, entity_type: str, entity_id: str, detail: str, actor: str = "operator") -> None:
    session.add(
        AuditEvent(
            actor=actor,
            action=action,
            entity_type=entity_type,
            entity_id=str(entity_id),
            detail=detail,
        )
    )


def seed_pilot(session: Session) -> Artist:
    """Elzera, the String Garden release, and the focus track id. Nothing else."""
    existing = session.scalar(select(Artist).where(Artist.name == "Elzera"))
    if existing is not None:
        return existing
    artist = Artist(name="Elzera")
    release = Release(artist=artist, title="String Garden")
    track = Track(
        release=release,
        title="Focus track",
        is_focus=True,
        direct_link=FOCUS_TRACK_URL,
    )
    session.add(artist)
    session.flush()
    session.add(PlatformId(track_id=track.id, platform="spotify", external_id=FOCUS_TRACK_ID, url=FOCUS_TRACK_URL))
    session.add(TrackGoal(track_id=track.id, platform="spotify", target_listens=1_000_000))
    audit(session, "seed", "artist", str(artist.id), "Seeded Elzera / String Garden focus track")
    return artist


def current_voice(session: Session) -> VoiceGuide | None:
    return session.scalar(select(VoiceGuide).where(VoiceGuide.is_current.is_(True)).order_by(VoiceGuide.version.desc()))


def save_voice_guide(
    session: Session,
    *,
    tone: str,
    guidance: str,
    phrases_to_avoid: str,
    approved_by: str,
) -> VoiceGuide:
    current = current_voice(session)
    version = 1 if current is None else current.version + 1
    if current is not None:
        current.is_current = False
    guide = VoiceGuide(
        version=version,
        tone=tone.strip(),
        guidance=guidance.strip(),
        phrases_to_avoid=phrases_to_avoid.strip(),
        approved_by=approved_by.strip() or "operator",
        approved_at=utcnow(),
        is_current=True,
    )
    session.add(guide)
    audit(session, "approve_voice", "voice_guide", str(version), tone[:180])
    return guide


def add_example(session: Session, *, subject: str, body: str, note: str) -> ApprovedExample:
    guide = current_voice(session)
    if guide is None:
        raise ValueError("Approve a voice guide before adding examples.")
    example = ApprovedExample(voice_guide_id=guide.id, subject=subject.strip(), body=body.strip(), note=note.strip())
    session.add(example)
    return example


def update_artist_notes(session: Session, artist_id: int, *, voice_notes: str, audience_notes: str, aliases: str, genres: str) -> Artist:
    artist = session.get(Artist, artist_id)
    if artist is None:
        raise ValueError("Artist not found.")
    artist.voice_notes = voice_notes.strip()
    artist.audience_notes = audience_notes.strip()
    artist.aliases = aliases.strip()
    artist.genres = genres.strip()
    audit(session, "update_artist", "artist", str(artist.id), artist.name)
    return artist


def add_comparison(
    session: Session,
    *,
    track_id: int,
    kind: str,
    reference_artist: str,
    reference_track: str,
    link: str,
    following_source: str,
    following_figure: int | None,
    following_as_of: date | None,
    evidence: str,
    playlists_note: str,
    approved_by: str,
    fit_score: float | None,
) -> Comparison:
    if kind not in {"listener_facing", "production"}:
        raise ValueError("Comparison kind must be listener-facing or production.")
    credible = bool(following_source.strip()) and following_figure is not None
    if kind == "listener_facing" and not credible:
        status = "pending"
        score = 0
    else:
        status = "approved" if approved_by.strip() else "pending"
        score = fit_score if fit_score is not None else (80.0 if credible and kind == "listener_facing" else 0.0)
    row = Comparison(
        track_id=track_id,
        kind=kind,
        reference_artist=reference_artist.strip(),
        reference_track=reference_track.strip(),
        link=link.strip(),
        following_source=following_source.strip(),
        following_figure=following_figure,
        following_as_of=following_as_of,
        evidence=evidence.strip(),
        playlists_note=playlists_note.strip(),
        approved_by=approved_by.strip(),
        approved_at=utcnow() if status == "approved" else None,
        status=status,
        fit_score=score,
    )
    session.add(row)
    audit(session, "add_comparison", "comparison", reference_artist, f"{kind} {status}")
    return row


def add_playlist(
    session: Session,
    *,
    platform: str,
    canonical_id: str,
    name: str,
    owner_name: str = "",
    owner_id: str = "",
    source_url: str = "",
    checked_at: date | None = None,
    activity_score: float = 0,
    activity_note: str = "",
    legitimacy: str = "unknown",
    illegitimate_reason: str = "",
    matching_tracks: str = "",
    is_goal: bool = False,
    route_status: str = "unknown",
    route_kind: str = "email",
    route_address: str = "",
    route_instructions: str = "",
    curator_name: str = "",
    curator_email: str = "",
    curator_relationship: str = "none",
    accepts_followups: bool = False,
    source: str | None = None,
    follower_count: int | None = None,
    listener_count: int | None = None,
    unverified: bool | None = None,
    fee: str = "unknown",
    remember_source: bool = False,
    remember_counts: bool = False,
) -> Playlist:
    platform = platform.strip().lower()
    canonical_id = canonical_id.strip()
    if legitimacy not in {"legitimate", "illegitimate", "suspicious", "unknown"}:
        raise ValueError("Unknown legitimacy value.")
    if route_status not in {"confirmed", "stale", "blocked", "unknown", "illegitimate"}:
        raise ValueError("Unknown route status.")
    if fee not in {"none", "paid", "unknown"}:
        raise ValueError("Unknown fee.")
    playlist = session.scalar(
        select(Playlist).where(Playlist.platform == platform, Playlist.canonical_id == canonical_id)
    )
    if playlist is None:
        playlist = Playlist(platform=platform, canonical_id=canonical_id, name=name.strip())
        session.add(playlist)
        session.flush()
    playlist.name = name.strip() or playlist.name
    playlist.owner_name = owner_name.strip()
    if owner_id.strip():
        playlist.owner_id = owner_id.strip()
    playlist.source_url = source_url.strip()
    playlist.checked_at = checked_at
    playlist.activity_score = activity_score
    playlist.activity_note = activity_note.strip()
    playlist.legitimacy = legitimacy
    playlist.illegitimate_reason = illegitimate_reason.strip()
    playlist.matching_tracks = matching_tracks.strip()
    playlist.is_goal = is_goal or playlist.is_goal
    if remember_source and source is not None:
        playlist.source = source
    elif playlist.source in {"", None}:
        playlist.source = source or "manual"
    if remember_counts:
        playlist.follower_count = follower_count
        playlist.listener_count = listener_count
    if unverified is not None:
        playlist.unverified = unverified
    curator = None
    if curator_email.strip() or curator_name.strip():
        email = curator_email.strip().lower()
        curator = None
        if email:
            curator = session.scalar(select(Curator).where(Curator.email == email))
        if curator is None:
            curator = Curator(name=curator_name.strip(), email=email)
            session.add(curator)
            session.flush()
        curator.name = curator_name.strip() or curator.name
        curator.relationship = curator_relationship if curator_relationship in {"none", "established"} else "none"
        curator.accepts_followups = accepts_followups
    route = SubmissionRoute(
        playlist_id=playlist.id,
        curator_id=curator.id if curator else None,
        kind=route_kind if route_kind in {"email", "form", "manual"} else "manual",
        address=route_address.strip(),
        instructions=route_instructions.strip(),
        status=route_status,
        fee=fee,
        checked_at=checked_at,
    )
    session.add(route)
    session.flush()
    return playlist


def import_playlist_csv(session: Session, text: str, filename: str = "") -> ImportBatch:
    batch = ImportBatch(source="playlist_leads", filename=filename, note="playlist lead import")
    session.add(batch)
    for row in read_dicts(text):
        add_playlist(
            session,
            platform=row.get("platform", "spotify"),
            canonical_id=row.get("canonical_id", ""),
            name=row.get("name", ""),
            owner_name=row.get("owner", ""),
            source_url=row.get("source_url", ""),
            checked_at=parse_date(row.get("checked_at")),
            activity_score=float(row.get("activity_score") or 0),
            legitimacy=row.get("legitimacy") or "unknown",
            illegitimate_reason=row.get("illegitimate_reason", ""),
            matching_tracks=row.get("matching_tracks", ""),
            is_goal=parse_bool(row.get("is_goal")),
            route_status=row.get("route_status") or "unknown",
            route_kind=row.get("route_kind") or "email",
            route_address=row.get("route_address", ""),
            route_instructions=row.get("route_instructions", ""),
            curator_name=row.get("curator_name", ""),
            curator_email=row.get("curator_email", ""),
            curator_relationship=row.get("curator_relationship") or "none",
            accepts_followups=parse_bool(row.get("accepts_followups")),
        )
    audit(session, "import_playlists", "import_batch", filename, f"{filename}")
    return batch


def create_campaign(
    session: Session,
    *,
    track_id: int,
    platform: str,
    name: str,
    target_date: date | None,
    baseline_listens: int | None,
    tracked_spend_cents: int = 0,
) -> Campaign:
    track = session.get(Track, track_id)
    if track is None:
        raise ValueError("Track not found.")
    platform = platform.strip().lower()
    existing = session.scalar(
        select(Campaign).where(
            Campaign.track_id == track.id,
            Campaign.platform == platform,
            Campaign.status != "archived",
        )
    )
    if existing is not None:
        return existing
    release = track.release
    campaign = Campaign(
        artist_id=release.artist_id,
        release_id=release.id,
        track_id=track.id,
        name=name.strip() or f"{release.artist.name} — {track.title}",
        platform=platform,
        target_date=target_date,
        baseline_listens=baseline_listens,
        tracked_spend_cents=tracked_spend_cents,
        status="active",
    )
    session.add(campaign)
    goal = session.scalar(
        select(TrackGoal).where(TrackGoal.track_id == track.id, TrackGoal.platform == campaign.platform)
    )
    if goal is None:
        session.add(TrackGoal(track_id=track.id, platform=campaign.platform, target_listens=1_000_000, target_date=target_date))
    elif target_date is not None:
        goal.target_date = target_date
    audit(session, "create_campaign", "campaign", campaign.name, campaign.platform)
    session.flush()
    return campaign


def approve_policy(
    session: Session,
    campaign_id: int,
    *,
    sender: str,
    daily_cap: int,
    followup_business_days: int,
    paid_ceiling_cents: int,
    cooldown_days: int,
    approved_by: str,
) -> Policy:
    campaign = session.get(Campaign, campaign_id)
    if campaign is None:
        raise ValueError("Campaign not found.")
    for existing in campaign.policies:
        existing.is_current = False
    version = 1 + max((item.version for item in campaign.policies), default=0)
    policy = Policy(
        campaign_id=campaign.id,
        version=version,
        sender=sender.strip(),
        daily_cap=daily_cap,
        followup_business_days=followup_business_days,
        paid_ceiling_cents=paid_ceiling_cents,
        cooldown_days=cooldown_days,
        approved_by=approved_by.strip() or "operator",
        approved_at=utcnow(),
        is_current=True,
    )
    session.add(policy)
    campaign.status = "active"
    audit(session, "approve_policy", "policy", str(version), f"cap {daily_cap}")
    return policy


def current_policy(session: Session, campaign_id: int) -> Policy | None:
    return session.scalar(
        select(Policy).where(Policy.campaign_id == campaign_id, Policy.is_current.is_(True)).order_by(Policy.version.desc())
    )


def update_ranking_rule(
    session: Session, *, fit_weight: float, activity_weight: float, relationship_weight: float, exploration_share: float
) -> RankingRule:
    rule = session.scalar(select(RankingRule).order_by(RankingRule.id))
    if rule is None:
        rule = RankingRule()
        session.add(rule)
    rule.fit_weight = fit_weight
    rule.activity_weight = activity_weight
    rule.relationship_weight = relationship_weight
    rule.exploration_share = exploration_share
    rule.updated_at = utcnow()
    return rule


def ranking_weights(session: Session) -> tuple[RankingRule, Weights]:
    rule = session.scalar(select(RankingRule).order_by(RankingRule.id))
    if rule is None:
        rule = RankingRule()
        session.add(rule)
        session.flush()
    weights = Weights(rule.fit_weight, rule.activity_weight, rule.relationship_weight, rule.exploration_share)
    return rule, weights


def _best_comparison(session: Session, track_id: int) -> Comparison | None:
    rows = session.scalars(
        select(Comparison).where(
            Comparison.track_id == track_id,
            Comparison.kind == "listener_facing",
            Comparison.status == "approved",
        )
    ).all()
    credible = [row for row in rows if row.following_source and row.following_figure is not None]
    if not credible:
        return rows[0] if rows else None
    return max(credible, key=lambda row: row.fit_score)


def _latest_route(session: Session, playlist_id: int) -> SubmissionRoute | None:
    return session.scalar(
        select(SubmissionRoute).where(SubmissionRoute.playlist_id == playlist_id).order_by(SubmissionRoute.id.desc())
    )


def rank_campaign(session: Session, campaign_id: int, playlist_ids: set[int] | None = None) -> list[Lead]:
    campaign = session.get(Campaign, campaign_id)
    if campaign is None:
        raise ValueError("Campaign not found.")
    _rule, weights = ranking_weights(session)
    comparison = _best_comparison(session, campaign.track_id)
    policy = current_policy(session, campaign.id)
    playlists = session.scalars(select(Playlist).where(Playlist.platform == campaign.platform)).all()
    if playlist_ids is not None:
        playlists = [playlist for playlist in playlists if playlist.id in playlist_ids]
    leads: list[Lead] = []
    for playlist in playlists:
        route = _latest_route(session, playlist.id)
        curator = route.curator if route is not None else None
        relationship = 100.0 if curator is not None and curator.relationship == "established" else 0.0
        following_known = bool(
            comparison
            and comparison.status == "approved"
            and comparison.following_source
            and comparison.following_figure is not None
        )
        fit = comparison.fit_score if following_known and comparison is not None else 0.0
        item = RankInput(
            fit=fit,
            activity=playlist.activity_score or 0,
            relationship=relationship,
            route_status=route.status if route else "unknown",
            legitimacy=playlist.legitimacy,
            route_kind=route.kind if route else "manual",
            comparison_approved=bool(comparison and comparison.status == "approved"),
            following_known=following_known,
            reference_artist=comparison.reference_artist if comparison else "",
            following_source=comparison.following_source if comparison else "",
            following_figure=comparison.following_figure if comparison else None,
            stale=route.status == "stale" if route else False,
            fee=route.fee if route else "unknown",
            paid_allowed=not (route and route.fee == "paid" and (policy is None or policy.paid_ceiling_cents <= 0)),
        )
        result = score_lead(item, weights)
        lead = session.scalar(select(Lead).where(Lead.campaign_id == campaign.id, Lead.playlist_id == playlist.id))
        if lead is None:
            lead = Lead(campaign_id=campaign.id, playlist_id=playlist.id)
            session.add(lead)
        lead.comparison_id = comparison.id if comparison else None
        lead.fit_score = item.fit
        lead.activity_score = item.activity
        lead.relationship_score = item.relationship
        lead.rank_score = result.score
        lead.rank_reason = result.reason
        lead.rank_inputs = result.inputs
        if lead.status not in {"queued", "sent", "suppressed", "placed", "replied"}:
            lead.status = "recommended" if result.sendable else "held"
        leads.append(lead)
    session.flush()
    chosen = choose_exploration_id(leads, weights.exploration_share)
    for lead in leads:
        lead.exploration = lead.id == chosen
    leads.sort(key=lambda row: row.rank_score, reverse=True)
    audit(session, "rank", "campaign", str(campaign.id), f"{len(leads)} playlists")
    return leads


def _voice_context(session: Session, artist: Artist) -> VoiceContext:
    guide = current_voice(session)
    phrases = []
    examples = []
    if guide is not None:
        phrases = [line.strip() for line in guide.phrases_to_avoid.splitlines() if line.strip()]
        examples = [example.body for example in guide.examples]
    return VoiceContext(
        version=guide.version if guide else None,
        tone=guide.tone if guide else "",
        guidance=guide.guidance if guide else "",
        phrases_to_avoid=phrases,
        examples=examples,
    )


def draft_for_lead(session: Session, lead_id: int, drafter: DraftModel | None = None) -> Pitch:
    lead = session.scalar(
        select(Lead)
        .where(Lead.id == lead_id)
        .options(selectinload(Lead.playlist), selectinload(Lead.campaign), selectinload(Lead.comparison))
    )
    if lead is None:
        raise ValueError("Lead not found.")
    campaign = lead.campaign
    track = campaign.track
    artist = campaign.artist
    route = _latest_route(session, lead.playlist_id)
    curator_name = ""
    if route is not None and route.curator is not None:
        curator_name = route.curator.name
    comparison = lead.comparison
    if comparison and comparison.evidence.strip():
        reason = comparison.evidence.strip()
    elif comparison and comparison.reference_artist:
        figure = comparison.following_figure
        source = comparison.following_source
        reason = (
            f"{comparison.reference_artist} already reaches this audience"
            + (f" ({figure:,} via {source})" if figure is not None and source else "")
            + "."
        )
    else:
        reason = ""
    facts = PitchFacts(
        playlist_name=lead.playlist.name,
        curator_name=curator_name,
        reason=reason,
        track_title=track.title,
        artist_name=artist.name,
        track_link=track.direct_link,
        route_status=route.status if route else "unknown",
        legitimacy=lead.playlist.legitimacy,
        voice_notes=artist.voice_notes,
    )
    voice = _voice_context(session, artist)
    draft = (drafter or TemplateDrafter()).write(facts, voice)
    errors = validate_pitch(
        subject=draft.subject,
        body=draft.body,
        facts=draft.facts,
        voice_guide_version=draft.voice_guide_version,
        phrases_to_avoid=voice.phrases_to_avoid,
    )
    pitch = Pitch(
        lead_id=lead.id,
        voice_guide_version=draft.voice_guide_version,
        subject=draft.subject,
        body=draft.body,
        facts=draft.facts,
        status="draft" if not errors else "rejected",
        rejection_reason="; ".join(errors),
    )
    session.add(pitch)
    session.flush()
    audit(session, "draft_pitch", "lead", str(lead.id), pitch.status)
    return pitch


def approve_pitch(session: Session, pitch_id: int, approved_by: str) -> Pitch:
    pitch = session.get(Pitch, pitch_id)
    if pitch is None:
        raise ValueError("Pitch not found.")
    guide = current_voice(session)
    phrases = [line.strip() for line in guide.phrases_to_avoid.splitlines() if line.strip()] if guide else []
    errors = validate_pitch(
        subject=pitch.subject,
        body=pitch.body,
        facts=pitch.facts or {},
        voice_guide_version=pitch.voice_guide_version,
        phrases_to_avoid=phrases,
    )
    if errors:
        pitch.status = "rejected"
        pitch.rejection_reason = "; ".join(errors)
        return pitch
    blocked = (pitch.facts or {}).get("blocked_reasons") or []
    if blocked:
        pitch.status = "rejected"
        pitch.rejection_reason = "; ".join(blocked)
        return pitch
    pitch.status = "approved"
    pitch.approved_by = approved_by.strip() or "operator"
    pitch.approved_at = utcnow()
    pitch.rejection_reason = ""
    audit(session, "approve_pitch", "pitch", str(pitch.id), pitch.approved_by)
    return pitch


def destination_for_lead(session: Session, lead: Lead) -> str:
    route = _latest_route(session, lead.playlist_id)
    if route is None:
        return ""
    address = (route.address or "").strip().lower()
    if "@" in address:
        return address
    if route.curator and route.curator.email:
        return route.curator.email.strip().lower()
    return address


def enqueue_pitch(session: Session, pitch_id: int, actor: str = "operator") -> SendAttempt:
    pitch = session.get(Pitch, pitch_id)
    if pitch is None:
        raise ValueError("Pitch not found.")
    if pitch.status != "approved":
        raise ValueError("Only an approved pitch can be queued.")
    lead = pitch.lead
    if lead.status == "placed":
        raise ValueError("This song is already on the playlist. Outreach is closed.")
    campaign = lead.campaign
    if campaign.paused:
        raise ValueError("Campaign is paused.")
    policy = current_policy(session, campaign.id)
    if policy is None:
        raise ValueError("Approve a send policy before queueing.")
    guide = current_voice(session)
    phrases = [line.strip() for line in guide.phrases_to_avoid.splitlines() if line.strip()] if guide else []
    errors = validate_pitch(
        subject=pitch.subject,
        body=pitch.body,
        facts=pitch.facts or {},
        voice_guide_version=pitch.voice_guide_version,
        phrases_to_avoid=phrases,
    )
    inputs = lead.rank_inputs or {}
    if inputs.get("blocked_reasons"):
        errors.append("lead is blocked")
    if errors:
        raise ValueError("; ".join(errors))
    destination = destination_for_lead(session, lead)
    if session.scalar(select(Suppression).where(Suppression.email == destination)):
        raise ValueError("That address is suppressed for the whole roster.")
    key = f"send:{pitch.id}"
    existing = session.scalar(select(SendAttempt).where(SendAttempt.idempotency_key == key))
    if existing is not None:
        return existing
    job = Job(kind="send_pitch", idempotency_key=key, status="queued", payload={"pitch_id": pitch.id})
    session.add(job)
    session.flush()
    attempt = SendAttempt(
        pitch_id=pitch.id,
        job_id=job.id,
        idempotency_key=key,
        status="pending",
        policy_version=policy.version,
        voice_guide_version=pitch.voice_guide_version,
        authorized_by=actor,
    )
    session.add(attempt)
    lead.status = "queued"
    audit(session, "enqueue", "pitch", str(pitch.id), destination)
    return attempt


def suppress_email(session: Session, email: str, reason: str, actor: str = "operator") -> Suppression:
    cleaned = email.strip().lower()
    if not cleaned:
        raise ValueError("An address is required.")
    row = session.scalar(select(Suppression).where(Suppression.email == cleaned))
    if row is None:
        row = Suppression(email=cleaned, reason=reason)
        session.add(row)
    else:
        row.reason = reason
    pending = session.scalars(select(SendAttempt).where(SendAttempt.status.in_(("pending", "held")))).all()
    for attempt in pending:
        lead = attempt.pitch.lead
        if destination_for_lead(session, lead) != cleaned:
            continue
        attempt.status = "suppressed"
        attempt.updated_at = utcnow()
        lead.status = "suppressed"
        if attempt.job_id:
            job = session.get(Job, attempt.job_id)
            if job is not None and job.status in {"queued", "leased", "held"}:
                job.status = "cancelled"
                job.last_error = f"suppressed: {reason}"
    audit(session, "suppress", "suppression", cleaned, reason, actor=actor)
    return row


def record_reply(session: Session, pitch_id: int, body: str, from_addr: str) -> Message:
    pitch = session.get(Pitch, pitch_id)
    if pitch is None:
        raise ValueError("Pitch not found.")
    intent = classify_reply(body)
    message = Message(
        pitch_id=pitch.id,
        campaign_id=pitch.lead.campaign_id,
        direction="inbound",
        thread_key=f"pitch-{pitch.id}",
        subject=pitch.subject,
        body=body,
        from_addr=from_addr.strip(),
        to_addr="",
        intent=intent,
    )
    session.add(message)
    lead = pitch.lead
    if intent in {"opt_out", "guaranteed_play", "bounce"}:
        reason = {"opt_out": "opt_out", "guaranteed_play": "guaranteed_play", "bounce": "bounce"}[intent]
        address = from_addr.strip().lower() or destination_for_lead(session, lead)
        suppress_email(session, address, reason, actor="reply")
        lead.status = "exception" if intent != "opt_out" else "suppressed"
        if intent == "guaranteed_play":
            lead.playlist.legitimacy = "illegitimate"
            lead.playlist.illegitimate_reason = "Offered guaranteed or artificial plays."
    elif intent in {"fee", "removal"}:
        lead.status = "exception"
    else:
        lead.status = "replied"
        for attempt in pitch.attempts:
            if attempt.status == "sent":
                attempt.outcome_reply = True
    audit(session, "reply", "pitch", str(pitch.id), intent)
    return message


def record_placement(
    session: Session,
    *,
    track_id: int,
    playlist_id: int,
    campaign_id: int | None,
    evidence_type: str,
    evidence_note: str,
    first_known: date | None,
    last_known: date | None,
) -> Placement:
    if evidence_type not in {"curator_confirmation", "verified_lineup", "platform_report"}:
        raise ValueError("Unknown evidence type.")
    playlist = session.get(Playlist, playlist_id)
    if playlist is None:
        raise ValueError("Playlist not found.")
    trusted = playlist.legitimacy == "legitimate"
    placement = Placement(
        track_id=track_id,
        playlist_id=playlist_id,
        campaign_id=campaign_id,
        evidence_type=evidence_type,
        evidence_note=evidence_note.strip(),
        first_known=first_known,
        last_known=last_known,
        trusted=trusted,
    )
    if campaign_id is not None:
        pitch = session.scalar(
            select(Pitch)
            .join(Lead)
            .where(Lead.campaign_id == campaign_id, Lead.playlist_id == playlist_id, Pitch.status == "sent")
            .order_by(Pitch.id.desc())
        )
        if pitch is not None:
            placement.pitch_id = pitch.id
            for attempt in pitch.attempts:
                if attempt.status == "sent":
                    attempt.outcome_add = trusted
    session.add(placement)
    if trusted:
        lead_query = select(Lead).where(Lead.playlist_id == playlist_id)
        if campaign_id is not None:
            lead_query = lead_query.where(Lead.campaign_id == campaign_id)
        for lead in session.scalars(lead_query).all():
            lead.status = "placed"
    audit(session, "placement", "playlist", str(playlist_id), evidence_type)
    session.flush()
    return placement


def _intervals_overlap(left: MetricSnapshot, right: MetricSnapshot) -> bool:
    if left.interval_start is None or left.interval_end is None or right.interval_start is None or right.interval_end is None:
        return True
    return left.interval_start <= right.interval_end and left.interval_end >= right.interval_start


def import_metrics_csv(session: Session, text: str, filename: str = "") -> ImportBatch:
    batch = ImportBatch(source="metrics", filename=filename, note="metric import")
    session.add(batch)
    session.flush()
    for row in read_dicts(text):
        platform = (row.get("platform") or "spotify").strip().lower()
        track_key = row.get("track_key", "")
        track = _track_from_key(session, platform, track_key)
        if track is None:
            raise ValueError(f"No track matches {track_key!r}.")
        playlist = None
        playlist_key = row.get("playlist_key", "")
        if playlist_key:
            playlist = session.scalar(
                select(Playlist).where(
                    Playlist.platform == platform,
                    (Playlist.canonical_id == playlist_key) | (Playlist.name == playlist_key),
                )
            )
            if playlist is None:
                raise ValueError(f"No playlist matches {playlist_key!r}.")
        value = parse_optional_int(row.get("value"))
        source = row.get("source", "")
        trusted = parse_bool(row.get("trusted", "true"))
        if source_is_untrusted(source):
            trusted = False
        if playlist is not None and playlist.legitimacy in {"illegitimate", "suspicious"}:
            trusted = False
        start = parse_date(row.get("interval_start"))
        end = parse_date(row.get("interval_end"))
        as_of = parse_date(row.get("as_of"))
        kind = row.get("metric", "").strip()
        if not kind:
            raise ValueError("Metric kind is required.")
        existing = _same_window(session, track.id, playlist.id if playlist else None, platform, kind, start, end)
        if existing is not None:
            if value is None:
                continue
            existing.value = value
            existing.availability = "known"
            existing.as_of = as_of
            existing.trusted = trusted
            existing.source_label = source
            existing.import_batch_id = batch.id
            continue
        session.add(
            MetricSnapshot(
                track_id=track.id,
                playlist_id=playlist.id if playlist else None,
                platform=platform,
                metric_kind=kind,
                value=value,
                availability="unknown" if value is None else "known",
                interval_start=start,
                interval_end=end,
                as_of=as_of,
                import_batch_id=batch.id,
                trusted=trusted,
                source_label=source,
            )
        )
    audit(session, "import_metrics", "import_batch", str(batch.id), filename)
    return batch


def _track_from_key(session: Session, platform: str, track_key: str) -> Track | None:
    by_platform = session.scalar(
        select(Track)
        .join(PlatformId)
        .where(PlatformId.platform == platform, PlatformId.external_id == track_key)
    )
    if by_platform is not None:
        return by_platform
    return session.scalar(select(Track).where(Track.title == track_key))


def _same_window(session, track_id, playlist_id, platform, kind, start, end) -> MetricSnapshot | None:
    query = select(MetricSnapshot).where(
        MetricSnapshot.track_id == track_id,
        MetricSnapshot.platform == platform,
        MetricSnapshot.metric_kind == kind,
    )
    if playlist_id is None:
        query = query.where(MetricSnapshot.playlist_id.is_(None))
    else:
        query = query.where(MetricSnapshot.playlist_id == playlist_id)
    for column, value in (
        (MetricSnapshot.interval_start, start),
        (MetricSnapshot.interval_end, end),
    ):
        if value is None:
            query = query.where(column.is_(None))
        else:
            query = query.where(column == value)
    return session.scalar(query)


def _latest_metric(session: Session, track_id: int, platform: str, kind: str, playlist_id: int | None = None) -> MetricSnapshot | None:
    query = select(MetricSnapshot).where(
        MetricSnapshot.track_id == track_id,
        MetricSnapshot.platform == platform,
        MetricSnapshot.metric_kind == kind,
        MetricSnapshot.trusted.is_(True),
        MetricSnapshot.availability == "known",
    )
    if playlist_id is None:
        query = query.where(MetricSnapshot.playlist_id.is_(None))
    else:
        query = query.where(MetricSnapshot.playlist_id == playlist_id)
    rows = session.scalars(query).all()
    if not rows:
        return None
    return max(rows, key=lambda row: (row.as_of or date.min, row.id))


def counted_playlist_streams(session: Session, track_id: int, platform: str, playlist_ids: set[int]) -> tuple[int | None, int]:
    """Sum the latest non-overlapping trusted window for each pitched playlist."""
    if not playlist_ids:
        return None, 0
    total = 0
    covered = 0
    any_known = False
    for playlist_id in playlist_ids:
        rows = session.scalars(
            select(MetricSnapshot).where(
                MetricSnapshot.track_id == track_id,
                MetricSnapshot.platform == platform,
                MetricSnapshot.playlist_id == playlist_id,
                MetricSnapshot.metric_kind == "playlist_streams",
                MetricSnapshot.trusted.is_(True),
                MetricSnapshot.availability == "known",
            )
        ).all()
        chosen: list[MetricSnapshot] = []
        for snap in sorted(rows, key=lambda row: (row.as_of or date.min, row.id), reverse=True):
            if any(_intervals_overlap(snap, other) for other in chosen):
                continue
            chosen.append(snap)
        if chosen:
            any_known = True
            covered += 1
            total += sum(snap.value or 0 for snap in chosen)
    if not any_known:
        return None, 0
    return total, covered


STALE_PLACEMENT_DAYS = 14
DECLINED_INTENTS = {"opt_out", "guaranteed_play", "removal", "fee", "bounce"}
PITCH_STAGES = ("placed", "replied", "sent", "queued", "declined", "draft")


def placement_standing(placement: Placement, today: date) -> str:
    status = placement.lineup_status or "unchecked"
    if status == "not_readable":
        return "lineup not readable"
    if status == "absent":
        return "not on the playlist"
    if status == "confirmed":
        return "on playlist"
    if placement.last_known is None or (today - placement.last_known).days > STALE_PLACEMENT_DAYS:
        return "unchecked"
    return "on playlist"


def _curator_name(session: Session, playlist: Playlist) -> str:
    route = session.scalar(
        select(SubmissionRoute).where(SubmissionRoute.playlist_id == playlist.id).order_by(SubmissionRoute.id.desc())
    )
    if route is not None and route.curator is not None and route.curator.name:
        return route.curator.name
    return playlist.owner_name


def _pitch_stage(pitch: Pitch, placed_ids: set[int]) -> str:
    inbound = [message for message in pitch.messages if message.direction == "inbound"]
    if pitch.status == "sent" and pitch.lead.playlist_id in placed_ids:
        return "placed"
    if inbound and inbound[-1].intent in DECLINED_INTENTS:
        return "declined"
    if inbound:
        return "replied"
    if pitch.status == "sent":
        return "sent"
    if pitch.status == "approved" or any(attempt.status == "pending" for attempt in pitch.attempts):
        return "queued"
    return "draft"


def _playlist_rows(session: Session, placements: list[Placement], today: date) -> list[dict]:
    rows = []
    for placement in placements:
        playlist = session.get(Playlist, placement.playlist_id)
        if playlist is None:
            continue
        rows.append(
            {
                "name": playlist.name,
                "curator": _curator_name(session, playlist),
                "first_known": placement.first_known,
                "last_known": placement.last_known,
                "evidence": placement.evidence_type.replace("_", " "),
                "standing": placement_standing(placement, today),
                "illegitimate": playlist.legitimacy == "illegitimate",
            }
        )
    return rows


def _pitch_groups(session: Session, track_id: int, placed_ids: set[int]) -> dict[str, list[dict]]:
    groups = {stage: [] for stage in PITCH_STAGES}
    pitches = session.scalars(
        select(Pitch).join(Lead).join(Campaign).where(Campaign.track_id == track_id).order_by(Pitch.id.desc())
    ).all()
    for pitch in pitches:
        inbound = [message for message in pitch.messages if message.direction == "inbound"]
        groups[_pitch_stage(pitch, placed_ids)].append(
            {
                "campaign_id": pitch.lead.campaign_id,
                "simulated": any((a.provider_message_id or "").startswith("sim-") for a in pitch.attempts),
                "playlist": pitch.lead.playlist.name,
                "subject": pitch.subject,
                "reply": inbound[-1].body if inbound else "",
                "illegitimate": pitch.lead.playlist.legitimacy == "illegitimate",
            }
        )
    return groups


def dashboard_for_track(session: Session, track_id: int, today: date | None = None) -> dict:
    today = today or datetime.now(timezone.utc).date()
    track = session.get(Track, track_id)
    if track is None:
        raise ValueError("Track not found.")
    platform = "spotify"
    campaign = session.scalar(select(Campaign).where(Campaign.track_id == track_id).order_by(Campaign.id.desc()))
    if campaign is not None:
        platform = campaign.platform
    goal = session.scalar(select(TrackGoal).where(TrackGoal.track_id == track_id, TrackGoal.platform == platform))
    target = goal.target_listens if goal else 1_000_000
    target_date = goal.target_date if goal else None
    if campaign is not None and campaign.target_date is not None:
        target_date = campaign.target_date
    lifetime_row = _latest_metric(session, track_id, platform, "lifetime_streams")
    window_row = _latest_metric(session, track_id, platform, "streams_28d")
    lifetime = lifetime_row.value if lifetime_row else None
    as_of = lifetime_row.as_of if lifetime_row else None
    status, pace, shortfall = required_pace(lifetime, target, target_date, today)
    pace_28 = None
    if window_row and window_row.value is not None:
        pace_28 = window_row.value / 28
    sent_leads = session.scalars(
        select(Lead)
        .join(Campaign)
        .where(
            Campaign.track_id == track_id,
            Campaign.platform == platform,
            Lead.status.in_(("sent", "replied", "exception", "placed")),
        )
    ).all()
    first_pitch_ids = set()
    for lead in sent_leads:
        sent = [pitch for pitch in lead.pitches if pitch.status == "sent"]
        if sent:
            first_pitch_ids.add(min(pitch.id for pitch in sent))
    playlist_ids = {lead.playlist_id for lead in sent_leads}
    reported, covered = counted_playlist_streams(session, track_id, platform, playlist_ids)
    per_ten = streams_per_ten(reported, len(first_pitch_ids))
    spend = campaign.tracked_spend_cents if campaign else 0
    cost = cost_per_thousand(spend, reported)
    saves_row = _latest_metric(session, track_id, platform, "saves")
    listeners_row = _latest_metric(session, track_id, platform, "listeners")
    spl_row = _latest_metric(session, track_id, platform, "streams_per_listener")
    replies = session.scalar(
        select(Message).where(Message.direction == "inbound", Message.campaign_id == (campaign.id if campaign else -1))
    )
    reply_count = len(
        session.scalars(
            select(Message).where(
                Message.direction == "inbound",
                Message.campaign_id == (campaign.id if campaign else -1),
                Message.intent == "routine",
            )
        ).all()
    )
    all_placements = list(session.scalars(select(Placement).where(Placement.track_id == track_id)).all())
    placements = [item for item in all_placements if item.trusted]
    promising = None
    weak = None
    if reported and reported > 0 and playlist_ids:
        named = session.get(Playlist, next(iter(playlist_ids)))
        promising = named.name if named else None
    held = session.scalar(select(Lead).join(Campaign).where(Campaign.track_id == track_id, Lead.status == "held"))
    if held is not None:
        weak = held.playlist.name
    review = weekly_review(
        replies=reply_count,
        first_pitches=len(first_pitch_ids),
        trusted_playlist_streams=reported,
        promising_playlist=promising,
        weak_playlist=weak,
    )
    coverage = (covered / len(first_pitch_ids)) if first_pitch_ids else None
    on_pace = None
    if pace_28 is not None and pace is not None:
        on_pace = pace_28 >= pace
    placed_ids = {item.playlist_id for item in placements}
    report = PaceReport(
        target=target,
        lifetime=lifetime,
        as_of=as_of,
        pace_28=pace_28,
        required_daily=pace,
        status=status,
        shortfall=shortfall,
        sample_size=len(first_pitch_ids),
        coverage=coverage,
        streams_per_10=per_ten,
        cost_per_thousand=cost,
        saves=saves_row.value if saves_row else None,
        listeners=listeners_row.value if listeners_row else None,
        streams_per_listener=float(spl_row.value) if spl_row and spl_row.value is not None else None,
        review=review,
    )
    return {
        "track": track,
        "artist": track.release.artist,
        "release": track.release,
        "platform": platform,
        "campaign": campaign,
        "report": report,
        "placements": placements,
        "confirmed_adds": len({(item.track_id, item.playlist_id) for item in placements}),
        "baseline": campaign.baseline_listens if campaign else None,
        "unused_reply_probe": replies,
        "playlist_rows": _playlist_rows(session, all_placements, today),
        "pitch_groups": _pitch_groups(session, track_id, placed_ids),
        "on_pace": on_pace,
    }


def next_action(session: Session, campaign: Campaign, attention: int | None = None) -> tuple[str, str]:
    from connie.services.submissions import timeline

    due = sum(status == "Follow-up review due" for _, status, _ in timeline(session, campaign))
    if due:
        return f"/campaigns/{campaign.id}/outreach", f"Review {due} overdue submission{'s' if due != 1 else ''}"
    if attention is None:
        board = dashboard_for_track(session, campaign.track_id)
        attention = len(board["pitch_groups"]["sent"]) + len(board["pitch_groups"]["replied"])
    selected = session.scalar(select(Lead).where(Lead.campaign_id == campaign.id, Lead.selected.is_(True)))
    if attention:
        return f"/campaigns/{campaign.id}/outreach", "Reply"
    if selected is None:
        return f"/campaigns/{campaign.id}/playlists", "Choose playlists"
    return f"/campaigns/{campaign.id}/outreach", "Review pitches"


def promotion_cards(
    session: Session,
    today: date | None = None,
    *,
    status: str = "active",
    query: str = "",
) -> list[dict]:
    today = today or datetime.now(timezone.utc).date()
    campaigns = session.scalars(
        select(Campaign).where(Campaign.platform == "spotify").order_by(Campaign.id.desc())
    ).all()
    needle = query.strip().lower()
    cards = []
    for campaign in campaigns:
        label = "paused" if campaign.paused or campaign.status == "paused" else campaign.status
        if status == "archived" and label != "archived":
            continue
        if status == "paused" and label != "paused":
            continue
        if status == "active" and label in {"paused", "archived"}:
            continue
        board = dashboard_for_track(session, campaign.track_id, today)
        if needle and needle not in board["artist"].name.lower() and needle not in board["track"].title.lower():
            continue
        report: PaceReport = board["report"]
        from connie.services.submissions import timeline
        history = timeline(session, campaign)
        waiting = sum(status in {"Awaiting reply or placement", "Follow-up review due", "Follow-up recorded"} for _, status, _ in history)
        attention = sum(status == "Follow-up review due" for _, status, _ in history)
        legacy_sent = sum(row["campaign_id"] == campaign.id and not row["simulated"] for row in board["pitch_groups"]["sent"])
        waiting += legacy_sent
        next_href, next_label = next_action(session, campaign, attention or legacy_sent)
        cards.append(
            {
                "id": campaign.id,
                "name": campaign.name,
                "artist": board["artist"].name,
                "title": board["track"].title,
                "track_id": campaign.track_id,
                "artwork_url": board["track"].artwork_url or "",
                "lifetime": report.lifetime,
                "target": report.target,
                "pace_28": report.pace_28,
                "required_daily": report.required_daily,
                "as_of": report.as_of,
                "on_pace": board["on_pace"],
                "playlists": board["confirmed_adds"],
                "waiting": waiting,
                "attention": attention,
                "status": label,
                "next_href": next_href,
                "next_label": next_label,
            }
        )
    cards.sort(key=lambda card: (0 if card["attention"] else 1, card["artist"].lower(), card["title"].lower()))
    return cards


def refresh_spotify_track(session: Session, track_id: int, client, today: date | None = None) -> str:
    today = today or datetime.now(timezone.utc).date()
    track = session.get(Track, track_id)
    if track is None:
        raise ValueError("Track not found.")
    spotify_id = _spotify_id(session, track)
    if not spotify_id:
        raise ValueError("This track needs a Spotify track id before Spotify can identify it.")
    identity = client.identity(spotify_id)
    track.artwork_url = identity.artwork_url
    checked = 0
    unreadable = 0
    placements = session.scalars(select(Placement).where(Placement.track_id == track.id)).all()
    for placement in placements:
        playlist = session.get(Playlist, placement.playlist_id)
        if playlist is None or playlist.platform != "spotify":
            continue
        result = client.lineup(playlist.canonical_id, spotify_id)
        checked += 1
        placement.lineup_status = result if result in {"present", "absent", "not_readable", "unchecked"} else "unchecked"
        if result == "present":
            placement.lineup_status = "confirmed"
            placement.last_known = today
        elif result == "not_readable":
            unreadable += 1
    audit(session, "spotify_refresh", "track", str(track.id), f"{checked} playlists")
    return (
        f"Spotify artwork saved. Checked {checked} playlists; {unreadable} lineups are not readable. "
        "Stream counts still come from a Spotify for Artists import."
    )


def export_artist_csv(session: Session, artist_id: int, today: date | None = None) -> str:
    artist = session.get(Artist, artist_id)
    if artist is None:
        raise ValueError("Artist not found.")
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    tracks = session.scalars(select(Track).join(Release).where(Release.artist_id == artist_id)).all()
    writer.writerow(["section", "field", "value"])
    writer.writerow(["artist", "name", artist.name])
    for track in tracks:
        board = dashboard_for_track(session, track.id, today)
        report: PaceReport = board["report"]
        writer.writerow(["track", "title", track.title])
        writer.writerow(["track", "target_listens", report.target])
        writer.writerow(["track", "lifetime_listens", "" if report.lifetime is None else report.lifetime])
        writer.writerow(["track", "as_of", report.as_of.isoformat() if report.as_of else ""])
        writer.writerow(["track", "pace_28", "" if report.pace_28 is None else round(report.pace_28, 2)])
        writer.writerow(["track", "required_daily", "" if report.required_daily is None else round(report.required_daily, 2)])
        writer.writerow(["track", "status", report.status])
        writer.writerow(["track", "shortfall", "" if report.shortfall is None else report.shortfall])
        writer.writerow(["track", "sample_size", report.sample_size])
        writer.writerow(["track", "coverage", "" if report.coverage is None else round(report.coverage, 2)])
        writer.writerow(["track", "freshness", report.as_of.isoformat() if report.as_of else "unknown"])
        for placement in board["placements"]:
            playlist = session.get(Playlist, placement.playlist_id)
            writer.writerow(["placement", playlist.name if playlist else placement.playlist_id, placement.evidence_type])
    other_names = [row.name for row in session.scalars(select(Artist).where(Artist.id != artist_id)).all()]
    for name in other_names:
        if name and name in buffer.getvalue():
            raise RuntimeError("Artist export included another artist.")
    return buffer.getvalue()


def set_paused(session: Session, campaign_id: int, paused: bool) -> Campaign:
    campaign = session.get(Campaign, campaign_id)
    if campaign is None:
        raise ValueError("Campaign not found.")
    if campaign.status == "archived":
        raise ValueError("An archived promotion stays closed.")
    campaign.paused = paused
    campaign.status = "paused" if paused else "active"
    audit(session, "pause" if paused else "resume", "campaign", str(campaign.id), campaign.name)
    return campaign


def archive_campaign(session: Session, campaign_id: int) -> Campaign:
    campaign = session.get(Campaign, campaign_id)
    if campaign is None:
        raise ValueError("Campaign not found.")
    campaign.status = "archived"
    campaign.paused = False
    audit(session, "archive", "campaign", str(campaign.id), campaign.name)
    return campaign


def open_campaign(session: Session, track_id: int, platform: str = "spotify") -> Campaign | None:
    return session.scalar(
        select(Campaign).where(
            Campaign.track_id == track_id,
            Campaign.platform == platform,
            Campaign.status != "archived",
        )
    )


def followup_due(sent_on: date, today: date, business_days: int, replied: bool, accepts_followups: bool) -> bool:
    if replied or not accepts_followups:
        return False
    return today >= add_business_days(sent_on, business_days)


def sends_on_day(session: Session, moment: datetime) -> int:
    day = as_ny_date(moment)
    count = 0
    for attempt in session.scalars(select(SendAttempt).where(SendAttempt.status == "sent")).all():
        if attempt.updated_at is not None and as_ny_date(attempt.updated_at) == day:
            count += 1
    return count


def defer_until(moment: datetime) -> datetime:
    return next_business_morning(moment)


def _spotify_id(session: Session, track: Track) -> str:
    row = session.scalar(
        select(PlatformId).where(PlatformId.track_id == track.id, PlatformId.platform == "spotify")
    )
    if row and row.external_id:
        return row.external_id
    marker = "/track/"
    if marker in (track.direct_link or ""):
        return track.direct_link.split(marker, 1)[1].split("?")[0].split("/")[0]
    return ""


def _remember_cyanite_id(session: Session, track_id: int, library_id: str) -> None:
    row = session.scalar(
        select(PlatformId).where(PlatformId.track_id == track_id, PlatformId.platform == "cyanite")
    )
    if row is None:
        session.add(PlatformId(track_id=track_id, platform="cyanite", external_id=library_id))
        return
    row.external_id = library_id


def _split_cyanite_title(title: str) -> tuple[str, str]:
    if " - " in title:
        artist, song = title.split(" - ", 1)
        return artist.strip(), song.strip()
    return "", title.strip()


def _playlist_canonical_id(fit_id: str, url: str) -> str:
    marker = "/playlist/"
    if marker in url:
        return url.split(marker, 1)[1].split("?")[0].split("/")[0]
    return fit_id


def import_cyanite_matches(session: Session, track_id: int, client: CyaniteClient, *, library_track_id: str = "") -> str:
    track = session.get(Track, track_id)
    if track is None:
        raise ValueError("Track not found.")
    spotify_id = _spotify_id(session, track)
    if not spotify_id:
        raise ValueError("This track needs a Spotify track id before Cyanite can search.")
    stored = session.scalar(
        select(PlatformId).where(PlatformId.track_id == track.id, PlatformId.platform == "cyanite")
    )
    library_id = library_track_id.strip() or (stored.external_id if stored else "")
    matches: CyaniteMatches = client.matches_for_spotify_track(spotify_id, library_track_id=library_id)
    _remember_cyanite_id(session, track.id, matches.library_track_id)
    songs = _store_cyanite_songs(session, track, matches)
    playlists = _store_cyanite_playlists(session, track, matches)
    campaign = session.scalar(
        select(Campaign).where(Campaign.track_id == track.id, Campaign.platform == "spotify").order_by(Campaign.id.desc())
    )
    if campaign is not None:
        rank_campaign(session, campaign.id)
    audit(session, "cyanite_import", "track", str(track.id), f"{songs} songs, {playlists} playlists")
    notice = (
        f"Cyanite returned {songs} similar songs and {playlists} playlists. "
        "Songs stay pending until a following is sourced. Playlists stay unsendsable until a route is confirmed."
    )
    if matches.notice:
        notice = f"{notice} {matches.notice}"
    return notice


def _store_cyanite_songs(session: Session, track: Track, matches: CyaniteMatches) -> int:
    added = 0
    for song in matches.songs:
        link = f"https://open.spotify.com/track/{song.spotify_id}"
        existing = session.scalar(
            select(Comparison).where(Comparison.track_id == track.id, Comparison.link == link)
        )
        if existing is not None:
            continue
        artist_name, song_title = _split_cyanite_title(song.title)
        score = song.score
        fit = round(score * 100, 1) if score is not None and score <= 1 else score
        evidence = f"Cyanite similarity for {track.title}."
        if score is not None:
            evidence = f"Cyanite similarity score {score:g} for {track.title}."
        add_comparison(
            session,
            track_id=track.id,
            kind="listener_facing",
            reference_artist=artist_name,
            reference_track=song_title,
            link=link,
            following_source="",
            following_figure=None,
            following_as_of=None,
            evidence=evidence,
            playlists_note="Found by Cyanite. Confirm the audience before using this in a pitch.",
            approved_by="",
            fit_score=fit,
        )
        added += 1
    return added


def _link_match(session, track, playlist):
    if session.get(CyanitePlaylistMatch, (track.id, playlist.id)) is None:
        session.add(CyanitePlaylistMatch(track_id=track.id, playlist_id=playlist.id))
        session.flush()


def _store_cyanite_playlists(session: Session, track: Track, matches: CyaniteMatches) -> int:
    added = 0
    for fit in matches.playlists:
        text = f"{fit.name}\n{fit.description}"
        illegitimate = looks_illegitimate(text)
        canonical = _playlist_canonical_id(fit.playlist_id, fit.url)
        existing = session.scalar(
            select(Playlist).where(Playlist.platform == "spotify", Playlist.canonical_id == canonical)
        )
        if existing is not None:
            if existing.source != "cyanite":
                existing.source = "cyanite"
            _link_match(session, track, existing)
            existing.name = fit.name
            existing.activity_note = fit.description
            _note_match(existing, track.title)
            if illegitimate:
                existing.legitimacy = "illegitimate"
                existing.illegitimate_reason = "Cyanite description offers artificial or guaranteed plays."
            continue
        playlist = add_playlist(
            session,
            platform="spotify",
            canonical_id=canonical,
            name=fit.name,
            source_url=fit.url,
            checked_at=datetime.now(timezone.utc).date(),
            legitimacy="illegitimate" if illegitimate else "unknown",
            illegitimate_reason="Cyanite description offers artificial or guaranteed plays." if illegitimate else "",
            matching_tracks=track.title,
            activity_note=fit.description,
            route_status="illegitimate" if illegitimate else "unknown",
            route_kind="manual",
            route_instructions="Cyanite suggestion. Confirm the curator and the submission route before pitching.",
            source="cyanite",
            remember_source=True,
        )
        _link_match(session, track, playlist)
        added += 1
    return added


def _note_match(playlist: Playlist, title: str) -> None:
    names = [part.strip() for part in (playlist.matching_tracks or "").split(",") if part.strip()]
    if title not in names:
        names.append(title)
    playlist.matching_tracks = ", ".join(names)


def _rename_library_track(session: Session, track: Track, title: str) -> None:
    new_title = title.strip()
    old_title = track.title
    if not new_title or new_title == old_title:
        return
    track.title = new_title
    for playlist in session.scalars(select(Playlist)).all():
        names = [part.strip() for part in (playlist.matching_tracks or "").split(",") if part.strip()]
        if old_title not in names:
            continue
        playlist.matching_tracks = ", ".join(dict.fromkeys(new_title if name == old_title else name for name in names))
        _link_match(session, track, playlist)


def cyanite_focus_tracks(session: Session) -> list[Track]:
    return list(
        session.scalars(
            select(Track)
            .join(PlatformId)
            .where(PlatformId.platform == "cyanite")
            .order_by(Track.title)
        ).all()
    )


def _ensure_library_track(session: Session, ref: LibraryTrackRef) -> tuple[Track, bool]:
    linked = session.scalar(
        select(PlatformId).where(PlatformId.platform == "cyanite", PlatformId.external_id == ref.library_id)
    )
    if linked is not None:
        track = session.get(Track, linked.track_id)
        if track is None:
            raise ValueError("The Cyanite library id points at a missing track.")
        if track.title == "Focus track" and ref.title:
            _rename_library_track(session, track, _split_cyanite_title(ref.title)[1])
        track.is_focus = True
        return track, False
    if ref.external_id:
        spotify = session.scalar(
            select(PlatformId).where(PlatformId.platform == "spotify", PlatformId.external_id == ref.external_id)
        )
        if spotify is not None:
            track = session.get(Track, spotify.track_id)
            if track is None:
                raise ValueError("The Spotify id points at a missing track.")
            _remember_cyanite_id(session, track.id, ref.library_id)
            if track.title == "Focus track" and ref.title:
                _rename_library_track(session, track, _split_cyanite_title(ref.title)[1])
            track.is_focus = True
            return track, False
    artist_name, song = _split_cyanite_title(ref.title)
    artist_name = artist_name or "Cyanite library"
    song = song or ref.title or "Untitled"
    artist = session.scalar(select(Artist).where(Artist.name == artist_name))
    if artist is None:
        artist = Artist(name=artist_name)
        session.add(artist)
        session.flush()
    release = session.scalar(select(Release).where(Release.artist_id == artist.id, Release.title == song))
    if release is None:
        release = Release(artist_id=artist.id, title=song)
        session.add(release)
        session.flush()
    track = Track(release_id=release.id, title=song, is_focus=True)
    if ref.external_id:
        track.direct_link = f"https://open.spotify.com/track/{ref.external_id}"
    session.add(track)
    session.flush()
    session.add(PlatformId(track_id=track.id, platform="cyanite", external_id=ref.library_id))
    if ref.external_id:
        session.add(PlatformId(track_id=track.id, platform="spotify", external_id=ref.external_id))
    return track, True


def sync_cyanite_library(session: Session, client: CyaniteClient) -> str:
    created = 0
    linked = 0
    for ref in client.library_tracks():
        _track, is_new = _ensure_library_track(session, ref)
        if is_new:
            created += 1
        else:
            linked += 1
    audit(session, "cyanite_sync", "library", "", f"{created} new")
    session.flush()
    return f"Cyanite library synced. {created} new focus tracks, {linked} already linked."


def cyanite_sync_due(session: Session, now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    latest = session.scalar(select(AuditEvent).where(AuditEvent.action == "cyanite_sync").order_by(AuditEvent.id.desc()))
    if latest is None or latest.created_at is None:
        return True
    moment = latest.created_at
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return now - moment >= timedelta(days=1)


def upload_focus_track(
    session: Session,
    client: CyaniteClient,
    *,
    filename: str,
    data: bytes,
    title: str,
    external_id: str = "",
) -> str:
    ref = client.upload_master(filename, data, title=title.strip() or filename, external_id=external_id.strip())
    track, _is_new = _ensure_library_track(session, ref)
    track.analysis_notice = "Uploaded to Cyanite. Pull analysis after it finishes."
    audit(session, "cyanite_upload", "track", str(track.id), ref.library_id)
    return f"Uploaded {track.title} to Cyanite. Pull analysis after it finishes."


def note_cyanite_library_event(session: Session, library_id: str) -> None:
    if not library_id.strip():
        return
    row = session.scalar(
        select(PlatformId).where(PlatformId.platform == "cyanite", PlatformId.external_id == library_id.strip())
    )
    if row is None:
        return
    track = session.get(Track, row.track_id)
    if track is None:
        return
    track.analysis_notice = "Cyanite finished work on this library track. Pull analysis to load it."


def pull_cyanite_analysis(session: Session, track_id: int, client: CyaniteClient, spotify_client=None) -> str:
    track = session.get(Track, track_id)
    if track is None:
        raise ValueError("Track not found.")
    stored = session.scalar(
        select(PlatformId).where(PlatformId.track_id == track.id, PlatformId.platform == "cyanite")
    )
    if stored is None or not stored.external_id:
        raise ValueError("This track is not in the Cyanite library yet.")
    report = client.analysis(stored.external_id)
    if report.status != "finished":
        track.analysis_notice = report.notice or "Cyanite has not finished this analysis yet."
        return track.analysis_notice
    track.analysis = report.details
    track.analysis_notice = ""
    spotify_id = _spotify_id(session, track)
    if spotify_id:
        matches = client.matches_for_spotify_track(spotify_id, library_track_id=stored.external_id)
    else:
        matches = CyaniteMatches(
            library_track_id=stored.external_id,
            songs=[],
            playlists=client.playlist_matches(stored.external_id),
            notice="Add a Spotify track id to search for similar songs.",
        )
    songs = _store_cyanite_songs(session, track, matches)
    playlists = _store_cyanite_playlists(session, track, matches)
    extra = ""
    if spotify_client is not None and matches.songs:
        extra = _keyword_playlists(session, track, spotify_client, matches)
    campaign = session.scalar(
        select(Campaign).where(Campaign.track_id == track.id, Campaign.platform == "spotify").order_by(Campaign.id.desc())
    )
    if campaign is not None:
        matched = identified_playlists(session, track, source="cyanite")
        rank_campaign(session, campaign.id, playlist_ids={row["playlist"].id for row in matched})
    notice = (
        f"Analysis saved. Cyanite returned {songs} similar songs and {playlists} playlist matches. "
        "Playlist matches stay unsendsable until a contact is confirmed."
    )
    if matches.notice:
        track.analysis_notice = matches.notice
        notice = f"{notice} {matches.notice}"
    return notice + extra


def _keyword_playlists(session: Session, track: Track, spotify_client, matches: CyaniteMatches) -> str:
    names: list[str] = []
    for song in matches.songs:
        artist_name, _song = _split_cyanite_title(song.title)
        if artist_name and artist_name not in names:
            names.append(artist_name)
    added = 0
    for name in names:
        for hit in spotify_client.search_playlists(name):
            existing = session.scalar(
                select(Playlist).where(Playlist.platform == "spotify", Playlist.canonical_id == hit.playlist_id)
            )
            if existing is not None:
                continue
            add_playlist(
                session,
                platform="spotify",
                canonical_id=hit.playlist_id,
                name=hit.name,
                owner_name=hit.owner,
                source_url=hit.url,
                matching_tracks=track.title,
                legitimacy="unknown",
                activity_note=f"Spotify search for {name}. The artist was not verified on this playlist.",
                route_status="unknown",
                route_kind="manual",
                route_instructions="Keyword candidate. The similar artist was not verified on this playlist.",
                source="spotify_keyword",
                follower_count=hit.follower_count,
                remember_source=True,
                remember_counts=True,
                unverified=True,
            )
            added += 1
    return f" Spotify keyword search added {added} unverified playlists."


def similar_songs(session: Session, track: Track) -> dict[str, str]:
    songs: dict[str, str] = {}
    for comparison in track.comparisons:
        link = comparison.link or ""
        if "/track/" not in link:
            continue
        spotify_id = link.rsplit("/", 1)[-1].split("?")[0]
        label = " — ".join(part for part in (comparison.reference_artist, comparison.reference_track) if part)
        songs[spotify_id] = label or spotify_id
    return songs


def note_overlap(session: Session, track: Track, playlist: Playlist, data: dict) -> int | None:
    items = (data.get("tracks") or {}).get("items")
    if not isinstance(items, list):
        return None
    songs = similar_songs(session, track)
    found: list[str] = []
    for row in items:
        if not isinstance(row, dict):
            continue
        title = songs.get(row.get("spotifyId"))
        if title and title not in found:
            found.append(title)
    match = session.get(CyanitePlaylistMatch, (track.id, playlist.id))
    if match is None:
        match = CyanitePlaylistMatch(track_id=track.id, playlist_id=playlist.id)
        session.add(match)
    match.overlap_count = len(found)
    match.overlap_titles = found
    session.flush()
    return len(found)


def remember_spotify_owner(session: Session, playlist: Playlist) -> None:
    from connie.platforms.spotify import SpotifyError
    from connie.platforms.spotify import client_from_env as spotify_client_from_env

    try:
        owner_id, name = spotify_client_from_env().owner(playlist.canonical_id)
    except SpotifyError:
        return
    if owner_id:
        playlist.owner_id = owner_id
    if name:
        playlist.owner_name = name


def shared_curator_playlists(session: Session, playlist: Playlist) -> list[Playlist]:
    found: dict[int, Playlist] = {}
    if playlist.owner_id:
        for other in session.scalars(select(Playlist).where(Playlist.owner_id == playlist.owner_id, Playlist.id != playlist.id)).all():
            found[other.id] = other
    route = _latest_route(session, playlist.id)
    address = (route.address or "").strip() if route is not None and route.status == "confirmed" else ""
    if address:
        matches = session.scalars(
            select(Playlist)
            .join(SubmissionRoute, SubmissionRoute.playlist_id == Playlist.id)
            .where(SubmissionRoute.status == "confirmed", SubmissionRoute.address == address, Playlist.id != playlist.id)
        ).all()
        for other in matches:
            found[other.id] = other
    return list(found.values())


def identified_playlists(
    session: Session,
    track: Track,
    *,
    sort: str = "followers",
    source: str = "",
    legitimacy: str = "",
    fee: str = "",
    contact: str = "",
) -> list[dict]:
    rows = []
    unique_title = len(session.scalars(select(Track.id).where(Track.title == track.title)).all()) == 1
    for playlist in session.scalars(select(Playlist).where(Playlist.platform == "spotify")).all():
        if source == "cyanite":
            linked = session.get(CyanitePlaylistMatch, (track.id, playlist.id))
            legacy = not session.scalar(select(CyanitePlaylistMatch.track_id).where(
                CyanitePlaylistMatch.playlist_id == playlist.id))
            names = [part.strip() for part in (playlist.matching_tracks or "").split(",") if part.strip()]
            if not linked and not (legacy and unique_title and track.title in names):
                continue
        elif track.title not in [part.strip() for part in (playlist.matching_tracks or "").split(",")]:
            continue
        if source and playlist.source != source:
            continue
        if legitimacy and playlist.legitimacy != legitimacy:
            continue
        route = _latest_route(session, playlist.id)
        route_fee = route.fee if route else "unknown"
        if fee and route_fee != fee:
            continue
        confirmed = bool(
            route
            and route.status == "confirmed"
            and ((route.address or "").strip() or (route.curator and route.curator.email))
        )
        if contact == "confirmed" and not confirmed:
            continue
        if contact == "missing" and confirmed:
            continue
        match = session.get(CyanitePlaylistMatch, (track.id, playlist.id))
        insight = session.get(PlaylistInsight, playlist.id)
        rows.append(
            {
                "playlist": playlist,
                "route": route,
                "insight": insight,
                "confirmed": confirmed,
                "fee": route_fee,
                "overlap": match.overlap_count if match is not None else None,
                "overlap_titles": list(match.overlap_titles or []) if match is not None else [],
            }
        )

    def listener_value(row: dict):
        bounds = row["insight"].details.get("listeners", {}) if row["insight"] else {}
        low = bounds.get("min")
        high = bounds.get("max")
        if isinstance(low, (int, float)) and isinstance(high, (int, float)):
            return (low + high) / 2
        if isinstance(low, (int, float)):
            return low
        return row["playlist"].listener_count

    def sort_key(row: dict):
        playlist = row["playlist"]
        if sort == "contact":
            return (0 if row["confirmed"] else 1, playlist.name.lower())
        if sort == "overlap":
            listeners = listener_value(row)
            followers = playlist.follower_count
            return (
                row["overlap"] is None,
                -(row["overlap"] or 0),
                listeners is None,
                -(listeners or 0),
                followers is None,
                -(followers or 0),
                playlist.name.lower(),
            )
        if sort == "listeners":
            bounds = row["insight"].details.get("listeners", {}) if row["insight"] else {}
            value = bounds.get("min", playlist.listener_count)
        elif sort == "activity":
            latest = row["insight"].details.get("last_add") if row["insight"] else None
            value = date.fromisoformat(latest[:10]).toordinal() if latest else playlist.activity_score or None
        else:
            value = playlist.follower_count
        return (value is None, -(value or 0), playlist.name.lower())

    rows.sort(key=sort_key)
    return rows


def set_playlist_selected(session: Session, campaign_id: int, playlist_id: int, selected: bool) -> str:
    campaign = session.get(Campaign, campaign_id)
    if campaign is None:
        raise ValueError("Campaign not found.")
    if campaign.status == "archived":
        raise ValueError("This promotion is archived.")
    playlist = session.get(Playlist, playlist_id)
    if playlist is None:
        raise ValueError("Playlist not found.")
    if playlist.platform != campaign.platform:
        raise ValueError("That playlist is on a different platform.")
    lead = session.scalar(select(Lead).where(Lead.campaign_id == campaign.id, Lead.playlist_id == playlist.id))
    if lead is None:
        lead = Lead(campaign_id=campaign.id, playlist_id=playlist.id, status="held")
        session.add(lead)
    lead.selected = selected
    session.flush()
    return f"{playlist.name} {'selected' if selected else 'removed from the selection'}."


def campaign_lead(session: Session, campaign_id: int, lead_id: int) -> Lead:
    lead = session.get(Lead, lead_id)
    if lead is None or lead.campaign_id != campaign_id:
        raise ValueError("That lead is not part of this campaign.")
    return lead


def campaign_pitch(session: Session, campaign_id: int, pitch_id: int) -> Pitch:
    pitch = session.get(Pitch, pitch_id)
    if pitch is None or pitch.lead.campaign_id != campaign_id:
        raise ValueError("That pitch is not part of this campaign.")
    return pitch


def campaign_playlist(session: Session, campaign_id: int, playlist_id: int) -> Lead:
    lead = session.scalar(select(Lead).where(Lead.campaign_id == campaign_id, Lead.playlist_id == playlist_id))
    if lead is None:
        raise ValueError("That playlist is not part of this campaign.")
    return lead


def search_playlist_contact(session: Session, playlist_id: int, fetch=None) -> str:
    playlist = session.get(Playlist, playlist_id)
    if playlist is None:
        raise ValueError("Playlist not found.")
    route = _latest_route(session, playlist.id)
    curator = route.curator.name if route is not None and route.curator is not None else playlist.owner_name
    insight = session.get(PlaylistInsight, playlist_id)
    candidates = []
    for route in (insight.details.get("routes", []) if insight else []):
        if isinstance(route, dict):
            item = dict(route)
            item["source"] = "artist.tools"
            candidates.append(item)
    description = playlist.activity_note or ""

    for email in EMAIL.findall(description):
        candidates.append({"url": "", "address": email, "title": "Email in playlist description", "kind": "email", "source": "playlist description"})
    for url in re.findall(r"https?://[^\s<>]+", description):
        if form_url(url):
            candidates.append({"url": url, "address": "", "title": "Link in playlist description", "kind": "form", "source": "playlist description"})
    if playlist.owner_name or playlist.owner_id:
        label = playlist.owner_name or playlist.owner_id
        extra = f" · {playlist.owner_id}" if playlist.owner_id and playlist.owner_name else ""
        candidates.append(
            {
                "url": f"https://open.spotify.com/user/{playlist.owner_id}" if playlist.owner_id else "",
                "address": "",
                "title": f"Spotify owner {label}{extra}",
                "kind": "profile",
                "source": "spotify owner",
            }
        )
    if not candidates:
        try:
            found = find_public_contacts(playlist.name, curator, fetch=fetch)
        except OSError as exc:
            raise ValueError("Contact search is unavailable. Try again or enter the curator’s published submission route.") from exc
        for item in found:
            item["source"] = "web search"
            candidates.append(item)
    playlist.contact_candidates = candidates
    audit(session, "contact_search", "playlist", str(playlist.id), str(len(playlist.contact_candidates)))
    session.flush()
    return (
        f"Found {len(playlist.contact_candidates)} possible submission routes for {playlist.name}. "
        "Review the curator and confirm the email or submission link."
    )


def confirm_playlist_contact(
    session: Session,
    playlist_id: int,
    *,
    address: str,
    kind: str,
    fee: str,
    curator_name: str = "",
) -> str:
    playlist = session.get(Playlist, playlist_id)
    if playlist is None:
        raise ValueError("Playlist not found.")
    if kind not in {"email", "form"}:
        raise ValueError("Say whether the route is an email or a form.")
    if fee not in {"none", "paid", "unknown"}:
        raise ValueError("Record whether there is a fee.")

    address = address.strip()
    if kind == "form" and not form_url(address):
        raise ValueError("Enter the curator’s submission form URL.")
    if kind == "email" and not EMAIL.fullmatch(address):
        raise ValueError("Enter the curator’s submission email.")
    add_playlist(
        session,
        platform=playlist.platform,
        canonical_id=playlist.canonical_id,
        name=playlist.name,
        owner_name=playlist.owner_name,
        source_url=playlist.source_url,
        checked_at=playlist.checked_at,
        activity_score=playlist.activity_score or 0,
        activity_note=playlist.activity_note,
        legitimacy=playlist.legitimacy,
        illegitimate_reason=playlist.illegitimate_reason,
        matching_tracks=playlist.matching_tracks,
        is_goal=playlist.is_goal,
        route_status="confirmed",
        route_kind=kind,
        route_address=address,
        curator_name=curator_name or playlist.owner_name,
        fee=fee,
        source=playlist.source,
        follower_count=playlist.follower_count,
        listener_count=playlist.listener_count,
        unverified=playlist.unverified,
        remember_source=True,
        remember_counts=True,
    )
    audit(session, "confirm_contact", "playlist", str(playlist.id), kind)
    if kind == "form":
        return f"Contact confirmed for {playlist.name}. Form routes stay a manual task."
    if fee == "paid":
        return f"Contact confirmed for {playlist.name}. A fee does not send unless the campaign ceiling allows it."
    return f"Contact confirmed for {playlist.name}."


def launch_selected_campaign(
    session: Session,
    track_id: int,
    *,
    name: str,
    target_date: date | None,
    baseline_listens: int | None,
    tracked_spend_cents: int,
) -> Campaign:
    track = session.get(Track, track_id)
    if track is None:
        raise ValueError("Track not found.")
    campaign = open_campaign(session, track.id, "spotify")
    if campaign is None:
        raise ValueError("Open a promotion before launching.")
    chosen = []
    for lead in session.scalars(select(Lead).where(Lead.campaign_id == campaign.id, Lead.selected.is_(True))).all():
        route = _latest_route(session, lead.playlist_id)
        confirmed = bool(
            route
            and route.status == "confirmed"
            and ((route.address or "").strip() or (route.curator and route.curator.email))
        )
        if confirmed:
            chosen.append(lead.playlist)
    if not chosen:
        raise ValueError("Select playlists with a confirmed contact before launching.")
    rank_campaign(session, campaign.id, {playlist.id for playlist in chosen})
    return campaign


def migrate_playlist_selection(session: Session) -> None:
    """Copy a global playlist selection onto a lead only when one campaign owns it."""
    done = session.scalar(select(AuditEvent).where(AuditEvent.action == "selection_migrated"))
    if done is not None:
        return
    for playlist in session.scalars(select(Playlist).where(Playlist.selected.is_(True))).all():
        leads = session.scalars(select(Lead).where(Lead.playlist_id == playlist.id)).all()
        if len(leads) == 1:
            leads[0].selected = True
            continue
        if len(leads) > 1:
            audit(
                session,
                "selection_unresolved",
                "playlist",
                str(playlist.id),
                "More than one campaign already has this playlist.",
            )
            continue
        titles = {part.strip() for part in (playlist.matching_tracks or "").split(",") if part.strip()}
        owners = []
        if titles:
            for campaign in session.scalars(select(Campaign).where(Campaign.status != "archived")).all():
                if campaign.platform == playlist.platform and campaign.track.title in titles:
                    owners.append(campaign)
        if len(owners) == 1:
            session.add(Lead(campaign_id=owners[0].id, playlist_id=playlist.id, selected=True, status="held"))
        else:
            audit(
                session,
                "selection_unresolved",
                "playlist",
                str(playlist.id),
                "No single campaign owns this selected playlist.",
            )
    audit(session, "selection_migrated", "playlist", "", "Global selections copied onto leads.")
    session.flush()


def campaign_list(session: Session) -> list[Campaign]:
    return list(session.scalars(select(Campaign).order_by(Campaign.id.desc())).all())


def load_roster(session: Session) -> list[Artist]:
    return list(
        session.scalars(select(Artist).options(selectinload(Artist.releases).selectinload(Release.tracks))).all()
    )

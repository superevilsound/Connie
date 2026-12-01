"""SQLite records for the Phase 1 pilot.

The schema is platform-aware so later mailboxes and stores can reuse it.
Illegitimate playlists stay in the database and out of the send queue.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import JSON


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Artist(Base):
    __tablename__ = "artists"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    aliases: Mapped[str] = mapped_column(Text, default="")
    genres: Mapped[str] = mapped_column(Text, default="")
    audience_notes: Mapped[str] = mapped_column(Text, default="")
    voice_notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    releases: Mapped[list[Release]] = relationship(back_populates="artist")
    campaigns: Mapped[list[Campaign]] = relationship(back_populates="artist")


class Release(Base):
    __tablename__ = "releases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id"), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    release_date: Mapped[datetime | None] = mapped_column(Date, nullable=True)

    artist: Mapped[Artist] = relationship(back_populates="releases")
    tracks: Mapped[list[Track]] = relationship(back_populates="release")


class Track(Base):
    __tablename__ = "tracks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    release_id: Mapped[int] = mapped_column(ForeignKey("releases.id"), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    is_focus: Mapped[bool] = mapped_column(Boolean, default=False)
    isrc: Mapped[str] = mapped_column(String(32), default="")
    direct_link: Mapped[str] = mapped_column(Text, default="")
    artwork_url: Mapped[str] = mapped_column(Text, default="")
    analysis: Mapped[dict] = mapped_column(JSON, default=dict)
    analysis_notice: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    release: Mapped[Release] = relationship(back_populates="tracks")
    platform_ids: Mapped[list[PlatformId]] = relationship(back_populates="track")
    goals: Mapped[list[TrackGoal]] = relationship(back_populates="track")
    comparisons: Mapped[list[Comparison]] = relationship(back_populates="track")


class PlatformId(Base):
    __tablename__ = "platform_ids"
    __table_args__ = (UniqueConstraint("track_id", "platform"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id"), nullable=False)
    platform: Mapped[str] = mapped_column(String(40), nullable=False)
    external_id: Mapped[str] = mapped_column(String(120), default="")
    url: Mapped[str] = mapped_column(Text, default="")

    track: Mapped[Track] = relationship(back_populates="platform_ids")


class TrackGoal(Base):
    __tablename__ = "track_goals"
    __table_args__ = (UniqueConstraint("track_id", "platform"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id"), nullable=False)
    platform: Mapped[str] = mapped_column(String(40), nullable=False)
    target_listens: Mapped[int] = mapped_column(Integer, default=1_000_000)
    target_date: Mapped[datetime | None] = mapped_column(Date, nullable=True)

    track: Mapped[Track] = relationship(back_populates="goals")


class VoiceGuide(Base):
    __tablename__ = "voice_guides"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    tone: Mapped[str] = mapped_column(Text, default="")
    guidance: Mapped[str] = mapped_column(Text, default="")
    phrases_to_avoid: Mapped[str] = mapped_column(Text, default="")
    approved_by: Mapped[str] = mapped_column(String(120), default="")
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_current: Mapped[bool] = mapped_column(Boolean, default=False)

    examples: Mapped[list[ApprovedExample]] = relationship(back_populates="voice_guide")


class ApprovedExample(Base):
    __tablename__ = "approved_examples"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    voice_guide_id: Mapped[int] = mapped_column(ForeignKey("voice_guides.id"), nullable=False)
    subject: Mapped[str] = mapped_column(String(300), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    note: Mapped[str] = mapped_column(Text, default="")

    voice_guide: Mapped[VoiceGuide] = relationship(back_populates="examples")


class Comparison(Base):
    __tablename__ = "comparisons"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id"), nullable=False)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)  # listener_facing | production
    reference_artist: Mapped[str] = mapped_column(String(200), default="")
    reference_track: Mapped[str] = mapped_column(String(300), default="")
    link: Mapped[str] = mapped_column(Text, default="")
    following_source: Mapped[str] = mapped_column(String(200), default="")
    following_figure: Mapped[int | None] = mapped_column(Integer, nullable=True)
    following_as_of: Mapped[datetime | None] = mapped_column(Date, nullable=True)
    evidence: Mapped[str] = mapped_column(Text, default="")
    playlists_note: Mapped[str] = mapped_column(Text, default="")
    approved_by: Mapped[str] = mapped_column(String(120), default="")
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(40), default="pending")  # pending | approved | rejected
    fit_score: Mapped[float] = mapped_column(Float, default=0)

    track: Mapped[Track] = relationship(back_populates="comparisons")


class Curator(Base):
    __tablename__ = "curators"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    email: Mapped[str] = mapped_column(String(320), default="")
    relationship: Mapped[str] = mapped_column(String(40), default="none")  # none | established
    accepts_followups: Mapped[bool] = mapped_column(Boolean, default=False)
    contact_preference: Mapped[str] = mapped_column(Text, default="")


class Playlist(Base):
    __tablename__ = "playlists"
    __table_args__ = (UniqueConstraint("platform", "canonical_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    platform: Mapped[str] = mapped_column(String(40), nullable=False)
    canonical_id: Mapped[str] = mapped_column(String(200), nullable=False)
    name: Mapped[str] = mapped_column(String(300), nullable=False)
    owner_name: Mapped[str] = mapped_column(String(200), default="")
    owner_id: Mapped[str] = mapped_column(String(120), default="")
    source_url: Mapped[str] = mapped_column(Text, default="")
    checked_at: Mapped[datetime | None] = mapped_column(Date, nullable=True)
    activity_score: Mapped[float] = mapped_column(Float, default=0)
    activity_note: Mapped[str] = mapped_column(Text, default="")
    legitimacy: Mapped[str] = mapped_column(String(40), default="unknown")
    # legitimate | illegitimate | suspicious | unknown
    illegitimate_reason: Mapped[str] = mapped_column(Text, default="")
    matching_tracks: Mapped[str] = mapped_column(Text, default="")
    is_goal: Mapped[bool] = mapped_column(Boolean, default=False)
    source: Mapped[str] = mapped_column(String(40), default="manual")
    follower_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    listener_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    selected: Mapped[bool] = mapped_column(Boolean, default=False)
    unverified: Mapped[bool] = mapped_column(Boolean, default=False)
    contact_candidates: Mapped[list] = mapped_column(JSON, default=list)

    routes: Mapped[list[SubmissionRoute]] = relationship(back_populates="playlist")


class SubmissionRoute(Base):
    __tablename__ = "submission_routes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    playlist_id: Mapped[int] = mapped_column(ForeignKey("playlists.id"), nullable=False)
    curator_id: Mapped[int | None] = mapped_column(ForeignKey("curators.id"), nullable=True)
    kind: Mapped[str] = mapped_column(String(40), default="email")  # email | form | manual
    address: Mapped[str] = mapped_column(String(320), default="")
    instructions: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(40), default="unknown")
    # confirmed | stale | blocked | unknown | illegitimate
    fee: Mapped[str] = mapped_column(String(20), default="unknown")
    # none | paid | unknown
    checked_at: Mapped[datetime | None] = mapped_column(Date, nullable=True)

    playlist: Mapped[Playlist] = relationship(back_populates="routes")
    curator: Mapped[Curator | None] = relationship()


class Campaign(Base):
    __tablename__ = "campaigns"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id"), nullable=False)
    release_id: Mapped[int] = mapped_column(ForeignKey("releases.id"), nullable=False)
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(300), nullable=False)
    platform: Mapped[str] = mapped_column(String(40), nullable=False)
    target_date: Mapped[datetime | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(40), default="draft")
    paused: Mapped[bool] = mapped_column(Boolean, default=False)
    tracked_spend_cents: Mapped[int] = mapped_column(Integer, default=0)
    baseline_listens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    artist: Mapped[Artist] = relationship(back_populates="campaigns")
    release: Mapped[Release] = relationship()
    track: Mapped[Track] = relationship()
    policies: Mapped[list[Policy]] = relationship(back_populates="campaign")
    leads: Mapped[list[Lead]] = relationship(back_populates="campaign")


class Policy(Base):
    __tablename__ = "policies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    sender: Mapped[str] = mapped_column(String(320), default="")
    daily_cap: Mapped[int] = mapped_column(Integer, default=5)
    followup_business_days: Mapped[int] = mapped_column(Integer, default=7)
    paid_ceiling_cents: Mapped[int] = mapped_column(Integer, default=0)
    cooldown_days: Mapped[int] = mapped_column(Integer, default=30)
    approved_by: Mapped[str] = mapped_column(String(120), default="")
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_current: Mapped[bool] = mapped_column(Boolean, default=False)

    campaign: Mapped[Campaign] = relationship(back_populates="policies")


class RankingRule(Base):
    __tablename__ = "ranking_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    fit_weight: Mapped[float] = mapped_column(Float, default=0.5)
    activity_weight: Mapped[float] = mapped_column(Float, default=0.3)
    relationship_weight: Mapped[float] = mapped_column(Float, default=0.2)
    exploration_share: Mapped[float] = mapped_column(Float, default=0.2)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Lead(Base):
    __tablename__ = "leads"
    __table_args__ = (UniqueConstraint("campaign_id", "playlist_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id"), nullable=False)
    playlist_id: Mapped[int] = mapped_column(ForeignKey("playlists.id"), nullable=False)
    comparison_id: Mapped[int | None] = mapped_column(ForeignKey("comparisons.id"), nullable=True)
    fit_score: Mapped[float] = mapped_column(Float, default=0)
    activity_score: Mapped[float] = mapped_column(Float, default=0)
    relationship_score: Mapped[float] = mapped_column(Float, default=0)
    rank_score: Mapped[float] = mapped_column(Float, default=0)
    rank_reason: Mapped[str] = mapped_column(Text, default="")
    rank_inputs: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(40), default="held")
    selected: Mapped[bool] = mapped_column(Boolean, default=False)
    exploration: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    campaign: Mapped[Campaign] = relationship(back_populates="leads")
    playlist: Mapped[Playlist] = relationship()
    comparison: Mapped[Comparison | None] = relationship()
    pitches: Mapped[list[Pitch]] = relationship(back_populates="lead")


class Pitch(Base):
    __tablename__ = "pitches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id"), nullable=False)
    voice_guide_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    subject: Mapped[str] = mapped_column(String(300), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    facts: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(40), default="draft")
    # draft | approved | rejected | sent
    approved_by: Mapped[str] = mapped_column(String(120), default="")
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rejection_reason: Mapped[str] = mapped_column(Text, default="")

    lead: Mapped[Lead] = relationship(back_populates="pitches")
    attempts: Mapped[list[SendAttempt]] = relationship(back_populates="pitch")
    messages: Mapped[list[Message]] = relationship(back_populates="pitch")


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    pitch_id: Mapped[int | None] = mapped_column(ForeignKey("pitches.id"), nullable=True)
    campaign_id: Mapped[int | None] = mapped_column(ForeignKey("campaigns.id"), nullable=True)
    direction: Mapped[str] = mapped_column(String(20), nullable=False)  # outbound | inbound
    thread_key: Mapped[str] = mapped_column(String(200), default="")
    subject: Mapped[str] = mapped_column(String(300), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    from_addr: Mapped[str] = mapped_column(String(320), default="")
    to_addr: Mapped[str] = mapped_column(String(320), default="")
    provider_message_id: Mapped[str | None] = mapped_column(String(200), nullable=True, unique=True)
    intent: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    pitch: Mapped[Pitch | None] = relationship(back_populates="messages")


class SendAttempt(Base):
    __tablename__ = "send_attempts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    pitch_id: Mapped[int] = mapped_column(ForeignKey("pitches.id"), nullable=False)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    status: Mapped[str] = mapped_column(String(40), default="pending")
    # pending | sent | held | failed | suppressed
    provider_message_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    policy_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    voice_guide_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    authorized_by: Mapped[str] = mapped_column(String(120), default="")
    outcome_reply: Mapped[bool] = mapped_column(Boolean, default=False)
    outcome_add: Mapped[bool] = mapped_column(Boolean, default=False)
    outcome_listens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    pitch: Mapped[Pitch] = relationship(back_populates="attempts")


class Placement(Base):
    __tablename__ = "placements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id"), nullable=False)
    playlist_id: Mapped[int] = mapped_column(ForeignKey("playlists.id"), nullable=False)
    campaign_id: Mapped[int | None] = mapped_column(ForeignKey("campaigns.id"), nullable=True)
    pitch_id: Mapped[int | None] = mapped_column(ForeignKey("pitches.id"), nullable=True)
    evidence_type: Mapped[str] = mapped_column(String(40), nullable=False)
    # curator_confirmation | verified_lineup | platform_report
    evidence_note: Mapped[str] = mapped_column(Text, default="")
    first_known: Mapped[datetime | None] = mapped_column(Date, nullable=True)
    last_known: Mapped[datetime | None] = mapped_column(Date, nullable=True)
    trusted: Mapped[bool] = mapped_column(Boolean, default=True)
    lineup_status: Mapped[str] = mapped_column(String(40), default="unchecked")
    # unchecked | confirmed | not_readable | absent
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ImportBatch(Base):
    __tablename__ = "import_batches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(120), default="")
    filename: Mapped[str] = mapped_column(String(300), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MetricSnapshot(Base):
    __tablename__ = "metric_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id"), nullable=False)
    playlist_id: Mapped[int | None] = mapped_column(ForeignKey("playlists.id"), nullable=True)
    platform: Mapped[str] = mapped_column(String(40), nullable=False)
    metric_kind: Mapped[str] = mapped_column(String(60), nullable=False)
    value: Mapped[int | None] = mapped_column(Integer, nullable=True)
    availability: Mapped[str] = mapped_column(String(20), default="unknown")  # known | unknown
    interval_start: Mapped[datetime | None] = mapped_column(Date, nullable=True)
    interval_end: Mapped[datetime | None] = mapped_column(Date, nullable=True)
    as_of: Mapped[datetime | None] = mapped_column(Date, nullable=True)
    import_batch_id: Mapped[int | None] = mapped_column(ForeignKey("import_batches.id"), nullable=True)
    trusted: Mapped[bool] = mapped_column(Boolean, default=True)
    source_label: Mapped[str] = mapped_column(String(200), default="")


class Suppression(Base):
    __tablename__ = "suppressions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)
    curator_id: Mapped[int | None] = mapped_column(ForeignKey("curators.id"), nullable=True)
    reason: Mapped[str] = mapped_column(String(40), nullable=False)
    # opt_out | bounce | guaranteed_play | bot
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    status: Mapped[str] = mapped_column(String(40), default="queued")
    # queued | leased | done | held | failed | cancelled
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    not_before: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditEvent(Base):
    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    actor: Mapped[str] = mapped_column(String(120), default="operator")
    action: Mapped[str] = mapped_column(String(80), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(80), default="")
    entity_id: Mapped[str] = mapped_column(String(80), default="")
    detail: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PlaylistInsight(Base):
    __tablename__ = "playlist_insights"
    playlist_id: Mapped[int] = mapped_column(ForeignKey("playlists.id"), primary_key=True)
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ManualSubmission(Base):
    __tablename__ = "manual_submissions"
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id"), primary_key=True)
    lead: Mapped[Lead] = relationship()
    destination: Mapped[str] = mapped_column(Text)
    submitted_on: Mapped[datetime] = mapped_column(Date)
    due_on: Mapped[datetime] = mapped_column(Date)
    replied_on: Mapped[datetime | None] = mapped_column(Date)
    followed_on: Mapped[datetime | None] = mapped_column(Date)
    placed_on: Mapped[datetime | None] = mapped_column(Date)
    last_check: Mapped[str] = mapped_column(Text, default="")


class CyanitePlaylistMatch(Base):
    __tablename__ = "cyanite_playlist_matches"
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id"), primary_key=True)
    playlist_id: Mapped[int] = mapped_column(ForeignKey("playlists.id"), primary_key=True)
    overlap_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    overlap_titles: Mapped[list] = mapped_column(JSON, default=list)

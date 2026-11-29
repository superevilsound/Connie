from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from connie.db.models import Job, Message, Pitch, Policy, SendAttempt, Suppression, utcnow
from connie.mail.simulator import MailTransport, TransportResult
from connie.services.operations import _latest_route, current_policy, destination_for_lead, sends_on_day

LEASE = timedelta(seconds=60)


def claim_next_job(session: Session, now: datetime | None = None) -> Job | None:
    now = now or utcnow()
    job = session.scalar(
        select(Job)
        .where(
            or_(
                and_(
                    Job.status == "queued",
                    or_(Job.not_before.is_(None), Job.not_before <= now),
                ),
                and_(
                    Job.status == "leased",
                    Job.lease_until.is_not(None),
                    Job.lease_until < now,
                ),
            )
        )
        .order_by(Job.id)
        .limit(1)
    )
    if job is None:
        return None
    job.status = "leased"
    job.lease_until = now + LEASE
    job.attempts += 1
    session.commit()
    return job


def process_claimed_job(session: Session, job: Job, transport: MailTransport, now: datetime | None = None) -> str:
    now = now or utcnow()
    if job.kind != "send_pitch":
        job.status = "failed"
        job.last_error = f"unsupported job {job.kind}"
        return "failed"
    attempt = session.scalar(select(SendAttempt).where(SendAttempt.idempotency_key == job.idempotency_key))
    if attempt is None:
        job.status = "failed"
        job.last_error = "send attempt is missing"
        return "failed"
    if attempt.status == "suppressed":
        job.status = "cancelled"
        job.last_error = "suppressed"
        return "suppressed"
    if attempt.provider_message_id or attempt.status == "sent":
        _finalize_sent(session, job, attempt)
        return "sent"
    if attempt.status == "held":
        job.status = "held"
        job.last_error = "held for review"
        return "held"

    decision = _preflight(session, attempt, now)
    if decision == "deferred":
        job.status = "queued"
        job.lease_until = None
        job.not_before = _next_morning(now)
        job.last_error = "daily cap reached"
        return "deferred"
    if decision:
        attempt.status = "suppressed" if decision == "suppressed" else "held"
        attempt.updated_at = utcnow()
        job.status = "cancelled" if decision == "suppressed" else "held"
        job.last_error = decision
        return decision

    pitch = attempt.pitch
    destination = destination_for_lead(session, pitch.lead)
    result: TransportResult = transport.deliver(
        idempotency_key=attempt.idempotency_key,
        to_addr=destination,
        subject=pitch.subject,
        body=pitch.body,
    )
    if result.state != "confirmed" or not result.message_id:
        attempt.status = "held"
        attempt.updated_at = utcnow()
        job.status = "held"
        job.last_error = "provider acceptance uncertain; reconcile before another send"
        return "held"

    attempt.provider_message_id = result.message_id
    session.commit()
    _finalize_sent(session, job, attempt)
    return "sent"


def run_available(session: Session, transport: MailTransport, *, limit: int = 20, now: datetime | None = None) -> list[str]:
    outcomes: list[str] = []
    for _ in range(limit):
        job = claim_next_job(session, now)
        if job is None:
            break
        outcomes.append(process_claimed_job(session, job, transport, now))
        session.commit()
    return outcomes


def _finalize_sent(session: Session, job: Job, attempt: SendAttempt) -> None:
    existing = session.scalar(select(Message).where(Message.provider_message_id == attempt.provider_message_id))
    pitch: Pitch = attempt.pitch
    if existing is None and attempt.provider_message_id:
        policy: Policy | None = current_policy(session, pitch.lead.campaign_id)
        sender = policy.sender if policy else ""
        session.add(
            Message(
                pitch_id=pitch.id,
                campaign_id=pitch.lead.campaign_id,
                direction="outbound",
                thread_key=f"pitch-{pitch.id}",
                subject=pitch.subject,
                body=pitch.body,
                from_addr=sender,
                to_addr=destination_for_lead(session, pitch.lead),
                provider_message_id=attempt.provider_message_id,
                intent="pitch",
            )
        )
    attempt.status = "sent"
    attempt.updated_at = utcnow()
    pitch.status = "sent"
    pitch.lead.status = "sent"
    job.status = "done"
    job.lease_until = None
    job.last_error = ""


def _preflight(session: Session, attempt: SendAttempt, now: datetime) -> str:
    pitch = attempt.pitch
    campaign = pitch.lead.campaign
    if campaign.paused:
        return "paused"
    policy = current_policy(session, campaign.id)
    if policy is None or policy.approved_at is None:
        return "policy not approved"
    destination = destination_for_lead(session, pitch.lead)
    if not destination:
        return "missing destination"
    if session.scalar(select(Suppression).where(Suppression.email == destination)):
        return "suppressed"
    blocked = (pitch.lead.rank_inputs or {}).get("blocked_reasons") or []
    if blocked:
        return "blocked route"
    facts = pitch.facts or {}
    if facts.get("legitimacy") != "legitimate" or facts.get("route_status") != "confirmed":
        return "blocked route"
    route = _latest_route(session, pitch.lead.playlist_id)
    if route is not None and route.fee == "paid" and policy.paid_ceiling_cents <= 0:
        return "paid submission blocked"
    if sends_on_day(session, now) >= policy.daily_cap:
        return "deferred"
    return ""


def _next_morning(now: datetime) -> datetime:
    from connie.services.operations import defer_until

    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return defer_until(now)

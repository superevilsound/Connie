from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass
class PaceReport:
    target: int
    lifetime: int | None
    as_of: date | None
    pace_28: float | None
    required_daily: float | None
    status: str
    shortfall: int | None
    sample_size: int
    coverage: float | None
    streams_per_10: float | None
    cost_per_thousand: float | None
    saves: int | None
    listeners: int | None
    streams_per_listener: float | None
    review: str


def required_pace(lifetime: int | None, target: int, target_date: date | None, today: date) -> tuple[str, float | None, int | None]:
    if lifetime is None:
        return "unknown", None, None
    if lifetime >= target:
        return "achieved", None, None
    if target_date is None:
        return "no_target_date", None, None
    days = (target_date - today).days
    remaining = target - lifetime
    if days < 0:
        return "expired", None, remaining
    if days == 0:
        return "due_today", float(remaining), None
    return "in_progress", remaining / days, None


def streams_per_ten(reported_streams: int | None, first_pitches: int) -> float | None:
    if reported_streams is None or first_pitches <= 0:
        return None
    return reported_streams * 10 / first_pitches


def cost_per_thousand(spend_cents: int, reported_streams: int | None) -> float | None:
    if reported_streams is None or reported_streams <= 0:
        return None
    return (spend_cents / 100) / reported_streams * 1000


def weekly_review(
    *,
    replies: int,
    first_pitches: int,
    trusted_playlist_streams: int | None,
    promising_playlist: str | None,
    weak_playlist: str | None,
) -> str:
    if first_pitches < 5:
        sample = (
            f"Sample is {first_pitches} first pitch{'es' if first_pitches != 1 else ''}. "
            "That is too thin to call a tactic a winner."
        )
    else:
        sample = f"Sample is {first_pitches} first pitches."
    if replies > 0 and (trusted_playlist_streams is None or trusted_playlist_streams <= 0):
        fit = " Replies are landing and reported listens are not, so the audience fit needs another look."
    elif trusted_playlist_streams and trusted_playlist_streams > 0:
        fit = " Real listens are showing up on legitimate playlists."
    else:
        fit = " No trusted playlist listens are in yet."
    promising = (
        f" Promising segment: {promising_playlist}."
        if promising_playlist
        else " No playlist segment has earned a repeat yet."
    )
    weak = f" Weak or stale target: {weak_playlist}." if weak_playlist else ""
    change = " One change to test: keep the closest audience match and drop any playlist that cannot show a real route."
    return f"{sample}{fit}{promising}{weak}{change}"

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Weights:
    fit: float = 0.5
    activity: float = 0.3
    relationship: float = 0.2
    exploration_share: float = 0.2

    def normalized(self) -> Weights:
        total = self.fit + self.activity + self.relationship
        if total <= 0:
            return Weights(0.5, 0.3, 0.2, self.exploration_share)
        return Weights(
            self.fit / total,
            self.activity / total,
            self.relationship / total,
            self.exploration_share,
        )


@dataclass
class RankInput:
    fit: float
    activity: float
    relationship: float
    route_status: str
    legitimacy: str
    route_kind: str
    comparison_approved: bool
    following_known: bool
    reference_artist: str = ""
    following_source: str = ""
    following_figure: int | None = None
    stale: bool = False
    fee: str = ""
    paid_allowed: bool = True


@dataclass
class RankResult:
    score: float
    sendable: bool
    reason: str
    blocked_reasons: list[str] = field(default_factory=list)
    inputs: dict = field(default_factory=dict)


def score_lead(item: RankInput, weights: Weights) -> RankResult:
    weights = weights.normalized()
    blocked: list[str] = []
    if item.legitimacy != "legitimate":
        blocked.append(f"playlist is {item.legitimacy or 'unreviewed'}")
    if item.route_status != "confirmed":
        blocked.append(f"submission route is {item.route_status or 'missing'}")
    if item.route_kind == "form":
        blocked.append("form submissions stay manual tasks")
    if item.stale or item.route_status == "stale":
        if "submission route is stale" not in blocked:
            blocked.append("evidence is stale")
    if not item.comparison_approved or not item.following_known:
        blocked.append("no approved comparison with a credible following")
    if item.fee == "paid" and not item.paid_allowed:
        blocked.append("paid submission is above the ceiling")

    score = (
        item.fit * weights.fit
        + item.activity * weights.activity
        + item.relationship * weights.relationship
    )
    artist = item.reference_artist or "an unnamed reference"
    if item.following_known:
        figure = f"{item.following_figure:,}" if item.following_figure is not None else "a reported"
        fit_clause = (
            f"Audience fit comes from {artist} ({figure} via {item.following_source or 'a named source'})."
        )
    else:
        fit_clause = "Audience fit is incomplete because the reference following is not sourced."
    reason = (
        f"{fit_clause} Activity {item.activity:.0f}, relationship {item.relationship:.0f}, "
        f"score {score:.1f}."
    )
    if blocked:
        reason = f"{reason} Held: {'; '.join(blocked)}."
    return RankResult(
        score=round(score, 2),
        sendable=not blocked,
        reason=reason,
        blocked_reasons=blocked,
        inputs={
            "fit": item.fit,
            "activity": item.activity,
            "relationship": item.relationship,
            "weights": {
                "fit": weights.fit,
                "activity": weights.activity,
                "relationship": weights.relationship,
            },
            "reference_artist": item.reference_artist,
            "following_source": item.following_source,
            "following_figure": item.following_figure,
            "route_status": item.route_status,
            "legitimacy": item.legitimacy,
            "blocked_reasons": blocked,
        },
    )


def choose_exploration_id(leads: list, exploration_share: float) -> int | None:
    """Pick one new curator when the queue is mostly people the label already knows."""
    sendable = [lead for lead in leads if not (lead.rank_inputs or {}).get("blocked_reasons")]
    if not sendable or exploration_share <= 0:
        return None
    established = [lead for lead in sendable if lead.relationship_score >= 100]
    if len(established) / len(sendable) <= (1 - exploration_share):
        return None
    newcomers = [lead for lead in sendable if lead.relationship_score < 100]
    if not newcomers:
        return None
    chosen = max(newcomers, key=lambda lead: (lead.fit_score, lead.id or 0))
    return chosen.id


def mark_exploration(sendable_relationship_scores: list[float], exploration_share: float) -> bool:
    """True when this new-curator lead should be kept in the mix.

    Phase 1 does not hide established curators. It flags a zero-relationship lead
    so the operator still spends part of the queue on new, well-matched people.
    """
    if exploration_share <= 0:
        return False
    if not sendable_relationship_scores:
        return False
    established = sum(1 for score in sendable_relationship_scores if score >= 100)
    return established / len(sendable_relationship_scores) > (1 - exploration_share)

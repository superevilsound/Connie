from __future__ import annotations

from dataclasses import dataclass

from connie.domain.legitimacy import looks_illegitimate


@dataclass
class PitchFacts:
    playlist_name: str
    curator_name: str
    reason: str
    track_title: str
    artist_name: str
    track_link: str
    route_status: str
    legitimacy: str
    voice_notes: str = ""

    def as_dict(self) -> dict:
        return {
            "playlist_name": self.playlist_name,
            "curator_name": self.curator_name,
            "reason": self.reason,
            "track_title": self.track_title,
            "artist_name": self.artist_name,
            "track_link": self.track_link,
            "route_status": self.route_status,
            "legitimacy": self.legitimacy,
            "voice_notes": self.voice_notes,
        }


@dataclass
class PitchDraft:
    subject: str
    body: str
    facts: dict
    voice_guide_version: int | None


def validate_pitch(
    *,
    subject: str,
    body: str,
    facts: dict,
    voice_guide_version: int | None,
    phrases_to_avoid: list[str],
) -> list[str]:
    errors: list[str] = []
    playlist = (facts.get("playlist_name") or "").strip()
    reason = (facts.get("reason") or "").strip()
    link = (facts.get("track_link") or "").strip()
    text = f"{subject}\n{body}"
    if voice_guide_version is None:
        errors.append("voice guide version is missing")
    if not playlist or playlist not in text:
        errors.append("pitch has no playlist-specific fact")
    if not reason or reason not in body:
        errors.append("pitch is missing the verified reason")
    if not link or link not in body:
        errors.append("pitch is missing the direct track link")
    if facts.get("route_status") != "confirmed" or facts.get("legitimacy") != "legitimate":
        errors.append("pitch cites a blocked source")
    if looks_illegitimate(text):
        errors.append("pitch offers guaranteed or artificial plays")
    for phrase in phrases_to_avoid:
        cleaned = phrase.strip()
        if cleaned and cleaned.lower() in text.lower():
            errors.append(f"pitch uses a avoided phrase: {cleaned}")
    return errors


def render_template(facts: PitchFacts) -> tuple[str, str]:
    curator = facts.curator_name.strip() or "there"
    subject = f"{facts.track_title} for {facts.playlist_name}"
    voice = facts.voice_notes.strip()
    voice_line = f"\n{voice}\n" if voice else "\n"
    body = (
        f"Hi {curator},\n\n"
        f"I've been sitting with {facts.playlist_name}. {facts.reason}\n"
        f"{voice_line}"
        f"{facts.artist_name} — “{facts.track_title}” — feels like it belongs in that room. "
        f"The song is here, on its own:\n\n"
        f"{facts.track_link}\n\n"
        f"If it isn't the right fit, leave it. Thank you for listening.\n\n"
        f"— Super Evil"
    )
    return subject, body

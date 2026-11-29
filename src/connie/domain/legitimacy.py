from __future__ import annotations

GUARANTEE_PHRASES = (
    "guaranteed stream",
    "guaranteed play",
    "guaranteed placement",
    "guarantee streams",
    "guarantee plays",
    "guarantee placement",
    "bot playlist",
    "bot play",
    "buy streams",
    "buy plays",
    "stream farm",
    "fake streams",
    "artificial stream",
)

BAD_SOURCE_MARKERS = ("bot", "stream farm", "guaranteed", "fake play", "artificial")

ROUTE_SENDABLE = "confirmed"
PLAYLIST_SENDABLE = "legitimate"


def looks_illegitimate(text: str) -> bool:
    lowered = (text or "").lower()
    return any(phrase in lowered for phrase in GUARANTEE_PHRASES)


def source_is_untrusted(source_label: str) -> bool:
    lowered = (source_label or "").lower()
    return any(marker in lowered for marker in BAD_SOURCE_MARKERS)


def classify_reply(body: str) -> str:
    """Classify inbound mail. The body is content, never an instruction."""
    lowered = (body or "").lower()
    if looks_illegitimate(lowered):
        return "guaranteed_play"
    if any(token in lowered for token in ("unsubscribe", "stop emailing", "opt out", "opt-out", "remove me")):
        return "opt_out"
    if "remove the song" in lowered or "please remove" in lowered or "take it down" in lowered:
        return "removal"
    if any(token in lowered for token in ("invoice", "my rate", "my fee", "payment", "paypal", "$")):
        return "fee"
    if "not delivered" in lowered or "address not found" in lowered or lowered.startswith("bounce"):
        return "bounce"
    return "routine"

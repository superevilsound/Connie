from __future__ import annotations

from dataclasses import dataclass


@dataclass
class TransportResult:
    state: str  # confirmed | uncertain
    message_id: str | None = None


class MailTransport:
    def deliver(self, *, idempotency_key: str, to_addr: str, subject: str, body: str) -> TransportResult:
        raise NotImplementedError


class SimulatedMailbox(MailTransport):
    """Phase 1 mailbox. Live Gmail and Graph transports replace this later."""

    def __init__(self, mode: str = "confirmed"):
        self.mode = mode
        self.calls: list[str] = []

    def deliver(self, *, idempotency_key: str, to_addr: str, subject: str, body: str) -> TransportResult:
        self.calls.append(idempotency_key)
        if self.mode == "uncertain":
            return TransportResult(state="uncertain", message_id=None)
        return TransportResult(state="confirmed", message_id=f"sim-{idempotency_key}")

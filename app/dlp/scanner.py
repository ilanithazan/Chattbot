"""The DLP scan used on every outgoing payload and every model response."""
from __future__ import annotations

from dataclasses import dataclass

from app.dlp import patterns
from app.dlp.known import KnownIdentifiers


@dataclass(frozen=True)
class Finding:
    """What was found and where. Deliberately has no field for the value."""

    kind: str  # israeli_id | phone | email | full_date | client_name | known_value
    start: int
    end: int


class DlpBlocked(Exception):
    """Raised instead of sending or showing text that contains an identifier.
    Carries only the kinds of finding, so it is safe to log."""

    def __init__(self, stage: str, findings: list[Finding]) -> None:
        self.stage = stage
        self.reasons = sorted({f.kind for f in findings})
        super().__init__(f"DLP blocked at {stage}: {', '.join(self.reasons)}")


class DlpScanner:
    def __init__(self, known: KnownIdentifiers | None = None) -> None:
        self.known = known or KnownIdentifiers()

    def scan(self, text: str) -> list[Finding]:
        findings = [Finding("israeli_id", s, e) for s, e in patterns.find_israeli_ids(text)]
        findings += [Finding("phone", s, e) for s, e in patterns.find_phones(text)]
        findings += [Finding("email", s, e) for s, e in patterns.find_emails(text)]
        findings += [Finding("full_date", s, e) for s, e in patterns.find_full_dates(text)]
        findings += [Finding("known_value", s, e) for s, e in self.known.find_values(text)]
        findings += [Finding("client_name", h.start, h.end) for h in self.known.find_names(text)]
        return findings

    def assert_clean(self, text: str, stage: str) -> None:
        findings = self.scan(text)
        if findings:
            raise DlpBlocked(stage, findings)

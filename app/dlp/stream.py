"""DLP for a streamed response. Text is released to the browser only after it
has been scanned together with what follows it, so an identifier split across
two chunks is caught before any part of it is shown."""
from __future__ import annotations

from app.dlp.scanner import DlpScanner

# Longer than any identifier we look for (split ID, phone, full name, e-mail).
HOLDBACK = 96


class StreamGuard:
    def __init__(self, scanner: DlpScanner, stage: str = "response", holdback: int = HOLDBACK) -> None:
        self._scanner = scanner
        self._stage = stage
        self._holdback = holdback
        self._context = ""  # tail of what was already released
        self._pending = ""  # received, not yet released

    def feed(self, chunk: str) -> str:
        """Add a chunk; returns the text that is now safe to release (may be empty).
        Raises DlpBlocked on a finding; nothing from the pending text is released."""
        self._pending += chunk
        self._scanner.assert_clean(self._context + self._pending, self._stage)
        cut = len(self._pending) - self._holdback
        if cut <= 0:
            return ""
        # Release whole words only, so token rewriting downstream sees them intact.
        boundary = max(self._pending.rfind(" ", 0, cut), self._pending.rfind("\n", 0, cut))
        if boundary >= 0:
            cut = boundary + 1
        elif len(self._pending) < 4 * self._holdback:
            return ""
        return self._release(cut)

    def finish(self) -> str:
        self._scanner.assert_clean(self._context + self._pending, self._stage)
        return self._release(len(self._pending))

    def _release(self, cut: int) -> str:
        out, self._pending = self._pending[:cut], self._pending[cut:]
        self._context = (self._context + out)[-self._holdback :]
        return out

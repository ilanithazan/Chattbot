"""File parsers for uploaded Mislaka and Har HaBituach files.

Pure Python: bytes in, ``ParseResult`` out. No database, no LLM code, no
temporary files. Field mapping: docs/field-mapping.md.
"""
from app.importer.har_habituach import parse_har_habituach
from app.importer.mislaka import parse_mislaka
from app.importer.model import (
    ParsedClient,
    ParsedCoverage,
    ParsedOwner,
    ParsedPolicy,
    ParseResult,
    RejectedRow,
)

__all__ = [
    "ParsedClient",
    "ParsedCoverage",
    "ParsedOwner",
    "ParsedPolicy",
    "ParseResult",
    "RejectedRow",
    "parse_har_habituach",
    "parse_mislaka",
]

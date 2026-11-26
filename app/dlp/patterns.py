"""Pattern detectors: Israeli ID numbers, phone numbers, e-mail addresses.
Each returns (start, end) spans. Nothing here ever returns or logs the value."""
from __future__ import annotations

import re
from collections.abc import Iterator

from app.dlp.israeli_id import is_valid_israeli_id

Span = tuple[int, int]

# Characters people (or a text renderer) put inside a number: space, hyphens,
# the Hebrew maqaf, and invisible direction/zero-width marks.
_SEP = r"[ \t\-־‐-― ​-‏‪-‮⁦-⁩]"
_DIGIT_GROUPS = re.compile(rf"\d+(?:{_SEP}{{1,3}}\d+)*")
_GROUP = re.compile(r"\d+")
_MAX_GROUPS = 24

_PHONE = re.compile(
    rf"(?<!\d)(?:\+?972{_SEP}?0?|0)(?:[57]\d|[23489]){_SEP}?\d{{3}}{_SEP}?\d{{4}}(?!\d)"
)
# A full calendar date (day, month and year). Only month/year may leave the
# server, so a full date is treated as an identifier (it may be a birth date).
_DATE_DMY = re.compile(r"(?<!\d)(\d{1,2})([./\-])(\d{1,2})\2(\d{4}|\d{2})(?![\d])")
_DATE_YMD = re.compile(r"(?<!\d)((?:19|20)\d{2})([./\-])(\d{1,2})\2(\d{1,2})(?![\d])")
_EMAIL = re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+")


def ascii_digits(text: str) -> str:
    """Map every Unicode decimal digit to 0-9. Length is preserved."""
    if text.isascii():
        return text
    return "".join(str(int(ch)) if ch.isdecimal() and not ch.isascii() else ch for ch in text)


def _looks_like_year(group: str) -> bool:
    return len(group) == 4 and group[:2] in ("19", "20")


def digit_candidates(text: str) -> Iterator[tuple[str, int, int]]:
    """Every digit string that could be one number: each run of digits, and
    each concatenation of neighbouring runs separated only by spaces/hyphens
    ("12345678-2", "123 456 782"). `text` must already be ascii_digits()."""
    for m in _DIGIT_GROUPS.finditer(text):
        groups = [(g.group(), m.start() + g.start(), m.start() + g.end())
                  for g in _GROUP.finditer(m.group())][:_MAX_GROUPS]
        for i in range(len(groups)):
            joined = ""
            for j in range(i, len(groups)):
                joined += groups[j][0]
                if len(joined) > 12:
                    break
                # "2012-2018" is a year range, not a split number.
                if j == i + 1 and _looks_like_year(groups[i][0]) and _looks_like_year(groups[j][0]):
                    continue
                yield joined, groups[i][1], groups[j][2]


def find_israeli_ids(text: str) -> list[Span]:
    """8- or 9-digit numbers that pass the check digit (8 digits covers an ID
    written without its leading zero), including IDs split by spaces or
    hyphens and IDs glued to letters."""
    spans = []
    for digits, start, end in digit_candidates(ascii_digits(text)):
        if len(digits) in (8, 9) and is_valid_israeli_id(digits):
            spans.append((start, end))
    return spans


def find_phones(text: str) -> list[Span]:
    return [m.span() for m in _PHONE.finditer(ascii_digits(text))]


def find_emails(text: str) -> list[Span]:
    return [m.span() for m in _EMAIL.finditer(text)]


def find_full_dates(text: str) -> list[Span]:
    text = ascii_digits(text)
    spans = []
    for m in _DATE_DMY.finditer(text):
        if 1 <= int(m.group(1)) <= 31 and 1 <= int(m.group(3)) <= 12:
            spans.append(m.span())
    for m in _DATE_YMD.finditer(text):
        if 1 <= int(m.group(3)) <= 12 and 1 <= int(m.group(4)) <= 31:
            spans.append(m.span())
    return spans

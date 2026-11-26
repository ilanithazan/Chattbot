"""Matching against values we know are identifiers: the names, ID numbers,
phones, e-mails and policy numbers of the agency's own clients.

The object lives in memory for one request. It is never logged or serialized."""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache

from app.dlp.patterns import ascii_digits, digit_candidates
from app.settings import CONFIG_DIR

_NIQQUD = re.compile(r"[֑-ׇ]")
_WORD = re.compile(r"(?:[^\W\d_]|[֑-ׇ])+(?:['’׳\"״](?:[^\W\d_]|[֑-ׇ])+)*")
_ANY_TOKEN = re.compile(r"(?:client|policy)_[0-9a-f]+")
# Hebrew one-letter prefixes that attach to a name: ו/ב/ל/מ/ש/ה/כ ("לדנה", "ושל...").
_PREFIX_LETTERS = set("ובלמשהכ")
_MAX_PREFIX = 2


def norm_word(word: str) -> str:
    word = _NIQQUD.sub("", unicodedata.normalize("NFKC", word)).casefold()
    return word.replace("׳", "'").replace("’", "'").replace("״", '"')


def split_name(name: str | None) -> tuple[str, ...]:
    return tuple(norm_word(m.group()) for m in _WORD.finditer(name or ""))


@lru_cache
def load_word_list(filename: str) -> frozenset[str]:
    """One entry per line; '#' starts a comment. Multi-word entries contribute each word."""
    words: set[str] = set()
    for line in (CONFIG_DIR / filename).read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            words.update(split_name(line))
    return frozenset(words)


@dataclass(frozen=True)
class NameHit:
    start: int
    end: int
    prefix_len: int  # length of an attached Hebrew prefix letter(s) at the start
    client_tokens: frozenset[str]


@dataclass(frozen=True)
class ClientRecord:
    client_token: str
    first_name: str | None = None
    last_name: str | None = None


class KnownIdentifiers:
    def __init__(
        self,
        clients: list[ClientRecord] = (),
        *,
        digit_values: set[str] = frozenset(),
        literals: set[str] = frozenset(),
        exempt_words: frozenset[str] | None = None,
    ) -> None:
        # Words that are both a first name and an everyday or domain word
        # ("אור", "טל", "הראל", "מגדל"). On their own they are not treated as a
        # client's name; as part of a full name they still are.
        if exempt_words is None:
            exempt_words = load_word_list("ambiguous_name_words.txt") | load_word_list(
                "dlp_vocabulary.txt"
            )
        self._full: dict[tuple[str, ...], set[str]] = defaultdict(set)
        self._part: dict[tuple[str, ...], set[str]] = defaultdict(set)
        for c in clients:
            first, last = split_name(c.first_name), split_name(c.last_name)
            if first and last:
                self._full[first + last].add(c.client_token)
                self._full[last + first].add(c.client_token)
            for part in (first, last):
                if not part or sum(map(len, part)) < 2:
                    continue
                if len(part) == 1 and part[0] in exempt_words:
                    continue
                self._part[part].add(c.client_token)
        self._max_words = max((len(k) for k in (*self._full, *self._part)), default=0)
        self._digits = {d for d in digit_values if len(d) >= 5}
        self._literals = sorted({s.casefold() for s in literals if len(s) >= 6})

    def find_names(self, text: str) -> list[NameHit]:
        if not self._max_words:
            return []
        # Our own tokens are hex strings; do not read letters inside them as words.
        text = _ANY_TOKEN.sub(lambda m: " " * len(m.group()), text)
        words = [(norm_word(m.group()), m.start(), m.end()) for m in _WORD.finditer(text)]
        hits: list[NameHit] = []
        i = 0
        while i < len(words):
            hit = self._match_at(words, i)
            if hit is None:
                i += 1
            else:
                hits.append(hit[0])
                i += hit[1]
        return hits

    def _match_at(self, words, i) -> tuple[NameHit, int] | None:
        first = words[i][0]
        variants = [(first, 0)]
        for n in range(1, _MAX_PREFIX + 1):
            if len(first) > n + 1 and set(first[:n]) <= _PREFIX_LETTERS:
                variants.append((first[n:], n))
        for length in range(min(self._max_words, len(words) - i), 0, -1):
            rest = tuple(w for w, _, _ in words[i + 1 : i + length])
            for table in (self._full, self._part):
                for head, prefix_len in variants:
                    tokens = table.get((head, *rest))
                    if tokens:
                        hit = NameHit(words[i][1], words[i + length - 1][2], prefix_len, frozenset(tokens))
                        return hit, length
        return None

    def find_values(self, text: str) -> list[tuple[int, int]]:
        """Known ID numbers, phone numbers, policy numbers and e-mails."""
        spans = []
        if self._digits:
            for digits, start, end in digit_candidates(ascii_digits(text)):
                if digits in self._digits:
                    spans.append((start, end))
        if self._literals:
            folded = text.casefold()
            for literal in self._literals:
                at = folded.find(literal)
                if at >= 0:
                    spans.append((at, at + len(literal)))
        return spans


def digit_variants_of_id(id_number: str) -> set[str]:
    return {id_number, id_number.lstrip("0")}


def digit_variants_of_phone(phone: str) -> set[str]:
    digits = "".join(ch for ch in ascii_digits(phone) if ch.isdigit())
    if digits.startswith("972"):
        digits = "0" + digits[3:].lstrip("0")
    national = digits.lstrip("0")
    return {"0" + national, national, "972" + national}

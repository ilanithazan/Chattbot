"""Step 1 of the chat flow: check the agent's question before anything else
happens with it."""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from app.dlp import patterns
from app.dlp.known import _MAX_PREFIX, _PREFIX_LETTERS, _WORD, KnownIdentifiers, load_word_list, norm_word


class QuestionStatus(StrEnum):
    OK = "ok"
    BLOCKED = "blocked"  # contains an identifier: ask the agent to pick the client from the list
    NEEDS_CONFIRMATION = "needs_confirmation"  # looks like it contains a first name


@dataclass(frozen=True)
class QuestionCheck:
    status: QuestionStatus
    text: str | None = None  # the tokenized question; only set when status is OK
    reason: str | None = None  # a category, never the value


def check_question(
    question: str,
    known: KnownIdentifiers,
    selected_tokens: set[str],
    *,
    name_warning_confirmed: bool = False,
) -> QuestionCheck:
    """`selected_tokens`: the client picked in the UI, or in "all my clients"
    mode every client the agent may see."""
    for reason, spans in (
        ("israeli_id", patterns.find_israeli_ids(question)),
        ("phone", patterns.find_phones(question)),
        ("email", patterns.find_emails(question)),
        ("full_date", patterns.find_full_dates(question)),
        ("known_value", known.find_values(question)),
    ):
        if spans:
            return QuestionCheck(QuestionStatus.BLOCKED, reason=reason)

    hits = known.find_names(question)
    for hit in hits:
        if len(hit.client_tokens) != 1:
            return QuestionCheck(QuestionStatus.BLOCKED, reason="ambiguous_client_name")
        if not hit.client_tokens <= selected_tokens:
            return QuestionCheck(QuestionStatus.BLOCKED, reason="name_of_unselected_client")

    # Replace right-to-left so earlier spans stay valid.
    text = question
    for hit in sorted(hits, key=lambda h: h.start, reverse=True):
        (token,) = hit.client_tokens
        text = text[: hit.start + hit.prefix_len] + token + text[hit.end :]

    if not name_warning_confirmed and _has_common_first_name(text):
        return QuestionCheck(QuestionStatus.NEEDS_CONFIRMATION, reason="possible_first_name")
    return QuestionCheck(QuestionStatus.OK, text=text)


def _has_common_first_name(text: str) -> bool:
    """A common Hebrew first name that is not one of the agency's clients
    (those were handled above). Names that are also everyday words count only
    when written without an attached prefix letter."""
    vocabulary = load_word_list("dlp_vocabulary.txt")
    names = load_word_list("hebrew_first_names.txt") - vocabulary
    ambiguous = load_word_list("ambiguous_name_words.txt")
    for m in _WORD.finditer(text):
        word = norm_word(m.group())
        if word in names:
            return True
        for n in range(1, _MAX_PREFIX + 1):
            rest = word[n:]
            if len(rest) > 1 and set(word[:n]) <= _PREFIX_LETTERS and rest in names and rest not in ambiguous:
                return True
    return False

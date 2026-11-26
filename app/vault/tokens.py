"""Tokens are random. They are never derived from the ID number or any other
personal value: a hash of a 9-digit ID can be brute-forced in seconds."""
from __future__ import annotations

import re
import secrets

CLIENT_TOKEN_RE = re.compile(r"client_[0-9a-f]{12}(?![0-9a-f])")
POLICY_TOKEN_RE = re.compile(r"policy_[0-9a-f]{12}(?![0-9a-f])")


_LONG_DIGIT_RUN = re.compile(r"\d{5}")


def _random_part() -> str:
    """12 random hex characters that cannot be mistaken for a number: no run of
    5+ digits and a letter at the end. Otherwise a token could, by chance,
    contain something that passes the ID check digit and trip the DLP scan."""
    while True:
        part = secrets.token_hex(6)
        if not _LONG_DIGIT_RUN.search(part) and part[-1] in "abcdef":
            return part


def new_client_token() -> str:
    return "client_" + _random_part()


def new_policy_token() -> str:
    return "policy_" + _random_part()

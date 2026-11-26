"""Tokens are random. They are never derived from the ID number or any other
personal value: a hash of a 9-digit ID can be brute-forced in seconds."""
from __future__ import annotations

import re
import secrets

CLIENT_TOKEN_RE = re.compile(r"client_[0-9a-f]{12}(?![0-9a-f])")
POLICY_TOKEN_RE = re.compile(r"policy_[0-9a-f]{12}(?![0-9a-f])")


def new_client_token() -> str:
    return "client_" + secrets.token_hex(6)


def new_policy_token() -> str:
    return "policy_" + secrets.token_hex(6)

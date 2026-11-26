"""Per-request policy aliases. Stored data uses stable policy tokens; what is
sent to the LLM uses policy_1, policy_2, ... assigned in a fresh random order
for every request, so a policy has no lasting name outside our servers."""
from __future__ import annotations

import re
import secrets

from app.vault.tokens import POLICY_TOKEN_RE

ALIAS_RE = re.compile(r"policy_\d{1,4}(?![0-9a-f_])")


class PolicyAliaser:
    def __init__(self, policy_tokens: list[str]) -> None:
        order = list(dict.fromkeys(policy_tokens))
        secrets.SystemRandom().shuffle(order)
        self._alias = {token: f"policy_{i}" for i, token in enumerate(order, 1)}
        self._token = {alias: token for token, alias in self._alias.items()}

    def _alias_for(self, token: str) -> str:
        if token not in self._alias:  # e.g. a policy mentioned in an earlier turn
            alias = f"policy_{len(self._alias) + 1}"
            self._alias[token], self._token[alias] = alias, token
        return self._alias[token]

    def to_aliases(self, text: str) -> str:
        return POLICY_TOKEN_RE.sub(lambda m: self._alias_for(m.group()), text)

    def to_tokens(self, text: str) -> str:
        return ALIAS_RE.sub(lambda m: self._token.get(m.group(), m.group()), text)

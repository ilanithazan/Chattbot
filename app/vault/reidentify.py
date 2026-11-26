"""Re-identification: tokens back to names and policy numbers, for display
only. Runs on Zone.REID, where Postgres returns only clients the principal may
see; a token the principal has no right to stays a token."""
from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import text

from app.auth import Principal
from app.db import Zone, connect
from app.settings import get_settings
from app.vault.crypto import FieldCipher
from app.vault.tokens import CLIENT_TOKEN_RE, POLICY_TOKEN_RE


def _display_name(token: str, first: str | None, last: str | None) -> str:
    name = " ".join(p for p in (first, last) if p)
    # A client known only by ID number (Har HaBituach, or an insured who is not
    # the policy owner) has no name yet. Never fall back to the ID number.
    return name or f"לקוח ללא שם ({token[-4:]})"


def client_names(principal: Principal, tokens: Iterable[str] | None = None) -> dict[str, str]:
    """token -> "first last". With tokens=None, every client visible to the principal."""
    cipher = FieldCipher(get_settings().vault_encryption_key)
    sql = "SELECT client_token, first_name_enc, last_name_enc FROM vault.client_identity"
    params: dict = {}
    if tokens is not None:
        wanted = sorted(set(tokens))
        if not wanted:
            return {}
        sql += " WHERE client_token = ANY(:tokens)"
        params["tokens"] = wanted
    with connect(Zone.REID, principal) as conn:
        rows = conn.execute(text(sql), params).all()
    return {
        t: _display_name(t, cipher.decrypt(f, f"{t}:first_name"), cipher.decrypt(l, f"{t}:last_name"))
        for t, f, l in rows
    }


def policy_numbers(principal: Principal, tokens: Iterable[str]) -> dict[str, tuple[str, str]]:
    """token -> (managing company, policy number)."""
    wanted = sorted(set(tokens))
    if not wanted:
        return {}
    cipher = FieldCipher(get_settings().vault_encryption_key)
    with connect(Zone.REID, principal) as conn:
        rows = conn.execute(
            text(
                "SELECT policy_token, managing_company, policy_number_enc"
                " FROM vault.policy_identity WHERE policy_token = ANY(:tokens)"
            ),
            {"tokens": wanted},
        ).all()
    return {t: (c, cipher.decrypt(n, f"{t}:policy_number")) for t, c, n in rows}


def policy_labels(principal: Principal, tokens: Iterable[str]) -> dict[str, str]:
    """token -> "company policy-number"."""
    return {t: f"{c} {n}" for t, (c, n) in policy_numbers(principal, tokens).items()}


def reidentify_text(principal: Principal, tokenized: str) -> str:
    """Replace every token in the text with its display value. The result is
    for the browser only and must never be stored or logged."""
    names = client_names(principal, CLIENT_TOKEN_RE.findall(tokenized))
    labels = policy_labels(principal, POLICY_TOKEN_RE.findall(tokenized))
    out = CLIENT_TOKEN_RE.sub(lambda m: names.get(m.group(), m.group()), tokenized)
    return POLICY_TOKEN_RE.sub(lambda m: labels.get(m.group(), m.group()), out)


class Reidentifier:
    """Re-identifies a stream of text chunks for one principal, looking each
    token up once. Holds names in memory only for the life of the request."""

    def __init__(self, principal: Principal) -> None:
        self._principal = principal
        self._clients: dict[str, str] = {}
        self._policies: dict[str, str] = {}

    def __call__(self, tokenized: str) -> str:
        new_clients = set(CLIENT_TOKEN_RE.findall(tokenized)) - self._clients.keys()
        if new_clients:
            found = client_names(self._principal, new_clients)
            self._clients |= {t: found.get(t, t) for t in new_clients}
        new_policies = set(POLICY_TOKEN_RE.findall(tokenized)) - self._policies.keys()
        if new_policies:
            found = policy_labels(self._principal, new_policies)
            self._policies |= {t: found.get(t, t) for t in new_policies}
        out = CLIENT_TOKEN_RE.sub(lambda m: self._clients[m.group()], tokenized)
        return POLICY_TOKEN_RE.sub(lambda m: self._policies[m.group()], out)

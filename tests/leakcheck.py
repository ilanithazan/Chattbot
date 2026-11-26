"""Leak detection helpers shared by the tests and scripts/e2e_real_api.py.
Kept free of pytest and of tests/conftest.py, which rewrites the environment
for the test database."""
from __future__ import annotations

import json

from sqlalchemy import text

from app.settings import get_settings
from app.vault.crypto import FieldCipher


def all_vault_values(owner) -> set[str]:
    """Every identifier held in the vault, for every agency, decrypted, plus
    common re-formattings. Read as the schema owner, straight from the tables."""
    cipher = FieldCipher(get_settings().vault_encryption_key)
    values: set[str] = set()
    rows = owner.execute(text("SELECT * FROM vault.client_identity")).mappings().all()
    assert rows, "vault is empty: the test would prove nothing"
    for row in rows:
        token = row["client_token"]
        dec = lambda f: cipher.decrypt(row[f"{f}_enc"], f"{token}:{f}")  # noqa: E731
        id_number, phone, dob = dec("id_number"), dec("phone"), dec("date_of_birth")
        values |= {id_number, dec("first_name"), dec("last_name"), dec("email"), dec("address"),
                   row["id_lookup_hmac"].hex()}
        if id_number.isdigit():
            values |= {id_number.lstrip("0"), f"{id_number[:8]}-{id_number[8]}"}
        if phone:
            phone_digits = "".join(ch for ch in phone if ch.isdigit())
            values |= {phone, phone_digits, phone_digits[1:]}
        if dob:
            y, m, d = dob.split("-")
            values |= {dob, f"{d}/{m}/{y}", f"{d}.{m}.{y}"}
    for row in owner.execute(text("SELECT * FROM vault.policy_identity")).mappings().all():
        values.add(cipher.decrypt(row["policy_number_enc"], f"{row['policy_token']}:policy_number"))
        for column, field in (("owner_id_enc", "owner_id"), ("owner_name_enc", "owner_name")):
            if row[column]:  # a policy owner who is not the insured
                values.add(cipher.decrypt(row[column], f"{row['policy_token']}:{field}"))
        values.add(row["policy_token"])  # stable policy tokens stay home too
        values.add(row["policy_lookup_hmac"].hex())
    return {v for v in values if v}


def leaks(requests: list[dict], vault_values: set[str]) -> list[str]:
    """Kinds of leak found (never the values, so a failure is safe to print in CI)."""
    found = []
    for n, request in enumerate(requests):
        for form in (
            json.dumps(request, ensure_ascii=False, default=vars),
            json.dumps(request, default=vars),
            repr(request),
        ):
            hits = sum(1 for v in vault_values if v in form or v.casefold() in form.casefold())
            if hits:
                found.append(f"request #{n}: {hits} vault value(s) present")
                break
    return found

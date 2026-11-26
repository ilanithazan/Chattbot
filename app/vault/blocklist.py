"""Builds the in-memory list of the agency's real identifiers for the DLP
scan. Reads the vault on the dedicated DLP role (agency-wide, read-only,
no access to the lookup HMAC or dates of birth)."""
from __future__ import annotations

from sqlalchemy import text

from app.auth import Principal
from app.db import Zone, connect
from app.dlp.known import ClientRecord, KnownIdentifiers, digit_variants_of_id, digit_variants_of_phone
from app.settings import get_settings
from app.vault.crypto import FieldCipher


def load_known_identifiers(principal: Principal) -> KnownIdentifiers:
    cipher = FieldCipher(get_settings().vault_encryption_key)
    with connect(Zone.DLP, principal) as conn:
        clients = conn.execute(
            text(
                "SELECT client_token, id_number_enc, first_name_enc, last_name_enc, phone_enc,"
                " email_enc, address_enc FROM vault.client_identity"
            )
        ).all()
        policies = conn.execute(
            text("SELECT policy_token, policy_number_enc FROM vault.policy_identity")
        ).all()

    records: list[ClientRecord] = []
    digits: set[str] = set()
    literals: set[str] = set()
    for token, id_enc, first, last, phone, email, address in clients:
        dec = lambda blob, field: cipher.decrypt(blob, f"{token}:{field}")  # noqa: E731
        records.append(ClientRecord(token, dec(first, "first_name"), dec(last, "last_name")))
        digits |= digit_variants_of_id(dec(id_enc, "id_number"))
        if phone:
            digits |= digit_variants_of_phone(dec(phone, "phone"))
        for blob, field in ((email, "email"), (address, "address")):
            if blob:
                literals.add(dec(blob, field))
    for token, number_enc in policies:
        number = cipher.decrypt(number_enc, f"{token}:policy_number")
        only_digits = "".join(ch for ch in number if ch.isdigit())
        if len(only_digits) >= 7:
            digits.add(only_digits)
        literals.add(number)
    return KnownIdentifiers(records, digit_values=digits, literals=literals)

"""Write side of the identity vault. Used only by the import service, on a
connection opened with Zone.IMPORT."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import Connection, text

from app.settings import get_settings
from app.vault.crypto import FieldCipher, lookup_hmac, normalize_id_number, normalize_policy_number
from app.vault.tokens import new_client_token, new_policy_token


@dataclass(frozen=True)
class ClientIdentity:
    id_number: str
    first_name: str | None = None
    last_name: str | None = None
    phone: str | None = None
    email: str | None = None
    address: str | None = None
    date_of_birth: date | None = None
    id_type: str = "israeli_id"  # or "passport"


@dataclass(frozen=True)
class PolicyOwner:
    """The policy owner, when a person other than the insured member."""

    id_number: str
    id_type: str = "israeli_id"
    name: str | None = None


_CLIENT_FIELDS = ("id_number", "first_name", "last_name", "phone", "email", "address", "date_of_birth")


def _cipher() -> FieldCipher:
    return FieldCipher(get_settings().vault_encryption_key)


def upsert_client(conn: Connection, agency_id: str, identity: ClientIdentity) -> tuple[str, bool]:
    """Returns (client_token, created). A client already known to this agency
    (same ID number) keeps their token and gets their details refreshed."""
    id_number = normalize_id_number(identity.id_number, identity.id_type)
    # Israeli IDs keep the original lookup label; other types get their own namespace.
    kind = "id" if identity.id_type == "israeli_id" else f"id:{identity.id_type}"
    lookup = lookup_hmac(get_settings().vault_hmac_key, kind, id_number)
    token = conn.execute(
        text(
            "SELECT client_token FROM vault.client_identity"
            " WHERE agency_id = :a AND id_lookup_hmac = :h"
        ),
        {"a": agency_id, "h": lookup},
    ).scalar()
    created = token is None
    if created:
        token = new_client_token()

    cipher = _cipher()
    values = {
        "id_number": id_number,
        "first_name": identity.first_name,
        "last_name": identity.last_name,
        "phone": identity.phone,
        "email": identity.email,
        "address": identity.address,
        "date_of_birth": identity.date_of_birth.isoformat() if identity.date_of_birth else None,
    }
    params = {f: cipher.encrypt(values[f], f"{token}:{f}") for f in _CLIENT_FIELDS}
    params |= {"t": token, "a": agency_id, "h": lookup, "id_type": identity.id_type}
    if created:
        conn.execute(
            text(
                "INSERT INTO vault.client_identity (client_token, agency_id, id_lookup_hmac, id_type,"
                " id_number_enc, first_name_enc, last_name_enc, phone_enc, email_enc, address_enc,"
                " date_of_birth_enc) VALUES (:t, :a, :h, :id_type, :id_number, :first_name, :last_name,"
                " :phone, :email, :address, :date_of_birth)"
            ),
            params,
        )
    else:
        conn.execute(
            text(
                # A later file with fewer details (Har HaBituach has only the ID)
                # must not erase what an earlier file supplied.
                "UPDATE vault.client_identity SET id_number_enc = :id_number,"
                " first_name_enc = coalesce(CAST(:first_name AS bytea), first_name_enc),"
                " last_name_enc = coalesce(CAST(:last_name AS bytea), last_name_enc),"
                " phone_enc = coalesce(CAST(:phone AS bytea), phone_enc), email_enc = coalesce(CAST(:email AS bytea), email_enc),"
                " address_enc = coalesce(CAST(:address AS bytea), address_enc),"
                " date_of_birth_enc = coalesce(CAST(:date_of_birth AS bytea), date_of_birth_enc),"
                " updated_at = now() WHERE client_token = :t AND agency_id = :a"
            ),
            {k: v for k, v in params.items() if k not in ("h", "id_type")},
        )
    return token, created


def upsert_policy(
    conn: Connection,
    agency_id: str,
    client_token: str,
    managing_company: str,
    policy_number: str,
    owner: PolicyOwner | None = None,
) -> tuple[str, bool]:
    """Returns (policy_token, created). The same policy number at the same
    managing company, uploaded twice, maps to the same token."""
    number = normalize_policy_number(policy_number)
    lookup = lookup_hmac(get_settings().vault_hmac_key, "policy", number)
    token = conn.execute(
        text(
            "SELECT policy_token FROM vault.policy_identity"
            " WHERE agency_id = :a AND managing_company = :c AND policy_lookup_hmac = :h"
        ),
        {"a": agency_id, "c": managing_company, "h": lookup},
    ).scalar()
    created = token is None
    cipher = _cipher()
    if created:
        token = new_policy_token()
        conn.execute(
            text(
                "INSERT INTO vault.policy_identity (policy_token, agency_id, client_token,"
                " managing_company, policy_number_enc, policy_lookup_hmac)"
                " VALUES (:p, :a, :t, :c, :n, :h)"
            ),
            {
                "p": token, "a": agency_id, "t": client_token, "c": managing_company,
                "n": cipher.encrypt(number, f"{token}:policy_number"), "h": lookup,
            },
        )
    if owner is not None:
        conn.execute(
            text(
                "UPDATE vault.policy_identity SET owner_id_enc = :i, owner_id_type = :ty,"
                " owner_name_enc = :n WHERE policy_token = :p AND agency_id = :a"
            ),
            {
                "p": token, "a": agency_id, "ty": owner.id_type,
                "i": cipher.encrypt(normalize_id_number(owner.id_number, owner.id_type), f"{token}:owner_id"),
                "n": cipher.encrypt(owner.name, f"{token}:owner_name"),
            },
        )
    return token, created

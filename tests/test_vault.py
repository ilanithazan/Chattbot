from __future__ import annotations

import dataclasses

import pytest
from cryptography.exceptions import InvalidTag
from sqlalchemy import text

from app.dlp.israeli_id import is_valid_israeli_id
from app.settings import get_settings
from app.vault import reidentify
from app.vault.crypto import FieldCipher, lookup_hmac, normalize_id_number
from app.vault.tokens import CLIENT_TOKEN_RE, POLICY_TOKEN_RE, new_client_token
from tests.conftest import ADMIN_A, ADMIN_B, AGENT_A1, AGENT_A2
from tests.factories import identity, seed_client


def test_cipher_round_trip_and_row_binding():
    cipher = FieldCipher(b"k" * 32)
    blob = cipher.encrypt("רות", "client_x:first_name")
    assert "רות".encode() not in blob
    assert cipher.decrypt(blob, "client_x:first_name") == "רות"
    assert cipher.encrypt("רות", "client_x:first_name") != blob  # fresh nonce every time
    with pytest.raises(InvalidTag):
        cipher.decrypt(blob, "client_y:first_name")
    with pytest.raises(InvalidTag):
        FieldCipher(b"z" * 32).decrypt(blob, "client_x:first_name")
    assert cipher.encrypt(None, "c") is None and cipher.decrypt(None, "c") is None


def test_tokens_are_random_and_unrelated_to_the_id_number():
    ident = identity(1, "אביגיל", "סינתטי")
    a = seed_client(ADMIN_A, ident)
    b = seed_client(ADMIN_B, ident)  # same person, other agency
    assert CLIENT_TOKEN_RE.fullmatch(a.token) and CLIENT_TOKEN_RE.fullmatch(b.token)
    assert a.token != b.token
    assert all(POLICY_TOKEN_RE.fullmatch(p.token) for p in a.policies)
    # Not a hash of the ID in any obvious form.
    id_number = normalize_id_number(ident.id_number)
    hmac_hex = lookup_hmac(get_settings().vault_hmac_key, "id", id_number).hex()
    assert a.token.removeprefix("client_") not in hmac_hex
    assert id_number not in a.token
    assert len({new_client_token() for _ in range(1000)}) == 1000


def test_same_client_and_policy_uploaded_twice_update_not_duplicate(owner):
    ident = identity(2, "נועה", "בדיוני")
    first = seed_client(ADMIN_A, ident, n=2)
    moved = dataclasses.replace(ident, phone="054-5559999", id_number=ident.id_number.lstrip("0"))
    second = seed_client(ADMIN_A, moved, n=2)
    assert second.token == first.token
    assert [p.token for p in second.policies] == [p.token for p in first.policies]
    assert owner.execute(text("SELECT count(*) FROM vault.client_identity")).scalar() == 1
    assert owner.execute(text("SELECT count(*) FROM vault.policy_identity")).scalar() == 3

    blob = owner.execute(text("SELECT phone_enc FROM vault.client_identity")).scalar()
    cipher = FieldCipher(get_settings().vault_encryption_key)
    assert cipher.decrypt(blob, f"{first.token}:phone") == "054-5559999"


def test_vault_rows_hold_no_plaintext(owner):
    c = seed_client(ADMIN_A, identity(3, "תמר", "מדומה"), n=3)
    dump = repr(owner.execute(text("SELECT * FROM vault.client_identity")).all()).encode()
    dump += repr(owner.execute(text("SELECT * FROM vault.policy_identity")).all()).encode()
    i = c.identity
    secrets_ = [i.id_number, i.first_name, i.last_name, i.phone, i.email, i.address,
                i.date_of_birth.isoformat()] + [p.number for p in c.policies]
    for value in secrets_:
        assert repr(value.encode())[2:-1].encode() not in dump
        assert value.encode() not in dump


def test_analytics_zone_holds_no_identifiers(owner):
    c = seed_client(ADMIN_A, identity(4, "יעל", "דמיוני"), n=4)
    dump = ""
    for table in ["client_profile", "policies", "coverages", "client_assignment"]:
        dump += repr(owner.execute(text(f"SELECT * FROM analytics.{table}")).all())
    i = c.identity
    for value in [i.id_number, i.first_name, i.last_name, i.phone, i.email, i.address,
                  i.date_of_birth.isoformat()] + [p.number for p in c.policies]:
        assert value not in dump


def test_reidentify_text_for_display():
    c = seed_client(AGENT_A1, identity(5, "שירה", "פיקטיבי"), n=5)
    p = c.policies[0]
    tokenized = f"ל-{c.token} יש את {p.token} עם דמי ניהול 0.22%"
    shown = reidentify.reidentify_text(AGENT_A1, tokenized)
    assert shown == f"ל-שירה פיקטיבי יש את {p.company} {p.number} עם דמי ניהול 0.22%"
    assert reidentify.reidentify_text(ADMIN_A, tokenized) == shown


def test_reidentify_refuses_tokens_the_principal_may_not_see():
    c = seed_client(AGENT_A1, identity(6, "מיכל", "בדוי"), n=6)
    tokenized = f"{c.token} / {c.policies[0].token} / client_000000000000"
    for outsider in (AGENT_A2, ADMIN_B):
        assert reidentify.reidentify_text(outsider, tokenized) == tokenized
        assert reidentify.client_names(outsider) == {}


def test_synthetic_ids_are_valid():
    assert is_valid_israeli_id(identity(7, "a", "b").id_number)


def test_dlp_blocklist_covers_the_whole_agency_and_only_it():
    from app.dlp.scanner import DlpScanner
    from app.vault.blocklist import load_known_identifiers

    mine = seed_client(AGENT_A1, identity(8, "אביגיל", "סינתטי"), n=8)
    colleague = seed_client(AGENT_A2, identity(9, "נועה", "בדיוני"), n=9)
    foreign = seed_client(ADMIN_B, identity(10, "תמר", "מדומה"), n=10)

    scanner = DlpScanner(load_known_identifiers(AGENT_A1))
    for c in (mine, colleague):  # a colleague's client must be caught too
        i = c.identity
        for value in [c.full_name, i.last_name, i.id_number, i.phone, i.phone.replace("-", ""),
                      i.email, i.address, c.policies[0].number]:
            assert scanner.scan(f"טקסט {value} טקסט"), value
    # Another agency's names are not in this agency's list.
    assert [f for f in scanner.scan(foreign.full_name) if f.kind == "client_name"] == []


def test_tokens_never_look_like_numbers():
    """A random token must not be able to trip the ID or phone detectors."""
    import re

    from app.dlp.scanner import DlpScanner
    from app.vault.tokens import new_policy_token

    scanner = DlpScanner()
    for _ in range(5000):
        for token in (new_client_token(), new_policy_token()):
            assert not re.search(r"\d{5}", token) and token[-1] in "abcdef"
            assert scanner.scan(f"{token} 2012") == []

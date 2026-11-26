"""Import service, on the synthetic fixtures only."""
from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.auth import make_dev_token
from app.chat.data import load_client_chat_input
from app.chat.service import ChatService
from app.db import Zone, connect
from app.importer import parse_mislaka
from app.importer import service as import_service
from app.importer.service import FileTooLarge, import_files, parse_upload
from app.llm_gateway.gateway import LLMGateway, QuestionBlocked
from app.main import app
from app.settings import ROOT, get_settings
from app.vault.blocklist import load_known_identifiers
from app.vault.crypto import FieldCipher
from app.vault.reidentify import client_names
from tests.conftest import ADMIN_A, ADMIN_B, AGENT_A1, AGENT_A2
from tests.fake_anthropic import FakeAnthropic
from tests.test_no_identifier_leaves import all_vault_values, leaks

FIXTURES = ROOT / "tests" / "fixtures"
http = TestClient(app)


def fixture(path: str) -> tuple[str, bytes]:
    file = FIXTURES / path
    return file.name, file.read_bytes()


ALON = "mislaka/hevrotbituah_alon.xml"
GEFEN = "mislaka/kupotgemel_gefen.xml"
HB = "har_habituach/HbResults-synthetic.xlsx"


def count(owner, table) -> int:
    return owner.execute(text(f"SELECT count(*) FROM {table}")).scalar()


def test_mislaka_import_summary_and_zones(owner):
    summary = import_files(AGENT_A1, [fixture(ALON)])
    assert (summary.clients_found, summary.clients_new) == (3, 3)
    assert (summary.policies_new, summary.policies_updated, summary.rows_rejected) == (5, 0, 0)
    assert [(f.name, f.source) for f in summary.files] == [("hevrotbituah_alon.xml", "mislaka")]
    assert count(owner, "vault.client_identity") == 3 and count(owner, "vault.policy_identity") == 5
    assert count(owner, "analytics.policies") == 5

    parsed = parse_mislaka(fixture(ALON)[1])
    analytics = ""
    for table in ("client_profile", "policies", "coverages", "client_assignment", "import_runs", "audit_log"):
        analytics += repr(owner.execute(text(f"SELECT * FROM analytics.{table}")).all())
    for client in parsed.clients:
        for value in (client.id_number, client.first_name, client.last_name, client.phone, client.email,
                      client.address, client.date_of_birth and client.date_of_birth.isoformat()):
            assert value is None or value not in analytics
    for policy in parsed.policies:
        assert policy.policy_number not in analytics
    assert "hevrotbituah_alon" not in analytics  # the file name is kept nowhere

    # Age, not date of birth; month and year, not the join date.
    ages = owner.execute(text("SELECT age FROM analytics.client_profile ORDER BY age")).scalars().all()
    assert ages[:2] == sorted(import_service._age(c.date_of_birth, __import__("datetime").date.today())
                              for c in parsed.clients if c.date_of_birth) and ages[2] is None
    # A fee that the file does not give is NULL, never 0.
    fees = owner.execute(text("SELECT deposit_fee_pct FROM analytics.policies")).scalars().all()
    assert fees.count(None) == 3 and 0 not in fees
    payouts = set(owner.execute(text("SELECT coverage_type, payout_type FROM analytics.coverages")).all())
    assert {("מוות", "lump_sum"), ("אובדן כושר עבודה", "monthly"), ("מחלות קשות", "lump_sum"),
            ("שחרור מתשלום", None)} <= payouts
    # New clients go to the uploader.
    assert set(owner.execute(text("SELECT agent_user_id FROM analytics.client_assignment")).scalars()) == {"agent-a1"}
    run = owner.execute(text("SELECT * FROM analytics.import_runs")).mappings().one()
    assert (run["user_id"], run["source"], run["clients_new"], run["policies_new"]) == ("agent-a1", "mislaka", 3, 5)


def test_same_file_twice_updates_instead_of_duplicating(owner):
    import_files(AGENT_A1, [fixture(ALON)])
    again = import_files(AGENT_A1, [fixture(ALON)])
    assert (again.clients_found, again.clients_new, again.policies_new, again.policies_updated) == (3, 0, 0, 5)
    assert count(owner, "vault.client_identity") == 3 and count(owner, "analytics.policies") == 5
    assert count(owner, "analytics.coverages") == 7 and count(owner, "analytics.client_assignment") == 3


def test_owner_who_is_another_person_is_kept_in_the_vault_only(owner):
    import_files(AGENT_A1, [fixture(ALON)])
    parsed = parse_mislaka(fixture(ALON)[1])
    owned = next(p for p in parsed.policies if p.owner)
    rows = owner.execute(
        text("SELECT policy_token, owner_id_enc, owner_id_type, owner_name_enc FROM vault.policy_identity"
             " WHERE owner_id_enc IS NOT NULL")
    ).all()
    assert len(rows) == 1
    token, id_enc, id_type, name_enc = rows[0]
    cipher = FieldCipher(get_settings().vault_encryption_key)
    assert cipher.decrypt(id_enc, f"{token}:owner_id") == owned.owner.id_number
    assert cipher.decrypt(name_enc, f"{token}:owner_name") == owned.owner.name and id_type == "israeli_id"
    assert owned.owner.id_number.encode() not in bytes(id_enc)


def test_har_habituach_adds_premiums_and_never_overwrites_mislaka(owner):
    import_files(AGENT_A1, [fixture(ALON), fixture(GEFEN)])
    before = owner.execute(
        text("SELECT policy_token, balance, monthly_deposit, product_type FROM analytics.policies ORDER BY 1")
    ).all()
    clients_before = count(owner, "vault.client_identity")
    summary = import_files(AGENT_A1, [fixture(HB)])
    assert summary.files[0].source == "har_habituach" and summary.rows_rejected == 0
    assert summary.clients_new == 0 and count(owner, "vault.client_identity") == clients_before  # same people, same tokens
    assert summary.policies_new + summary.policies_updated == 9
    after = owner.execute(
        text("SELECT policy_token, balance, monthly_deposit, product_type FROM analytics.policies"
             " WHERE policy_token = ANY(:t) ORDER BY 1"), {"t": [r[0] for r in before]}
    ).all()
    assert after == before
    hb_only = owner.execute(
        text("SELECT monthly_premium, monthly_deposit, balance, product_type FROM analytics.policies"
             " WHERE monthly_premium IS NOT NULL")
    ).all()
    assert len(hb_only) >= 5 and all(r.monthly_deposit is None or r.balance is not None for r in hb_only)
    products = {r.product_type for r in hb_only}
    assert {"ביטוח בריאות", "ביטוח סיעודי", "ביטוח שיניים"} <= products  # imported, not rejected
    # Names came from the Mislaka files and survive the name-less Har HaBituach import.
    names = set(client_names(AGENT_A1).values())
    assert {"דנה בדיקה", "יואב דוגמה", "מיכל ניסיון"} <= names


def test_har_habituach_first_then_mislaka_fills_in_the_identity(owner):
    first = import_files(AGENT_A1, [fixture(HB)])
    assert first.clients_new == 3
    nameless = client_names(AGENT_A1)
    assert all(name == f"לקוח ללא שם ({token[-4:]})" for token, name in nameless.items())
    second = import_files(AGENT_A1, [fixture(ALON), fixture(GEFEN)])
    assert second.clients_new == 1  # only the passport-identified member is new
    assert {"דנה בדיקה", "יואב דוגמה", "מיכל ניסיון"} <= set(client_names(AGENT_A1).values())
    assert count(owner, "analytics.client_profile WHERE age IS NOT NULL") >= 3


def test_dirty_files_report_reasons_without_values(owner):
    summary = import_files(AGENT_A1, [fixture("mislaka/kupotgemel_dirty.xml"),
                                      fixture("har_habituach/HbResults-synthetic-dirty.csv"),
                                      fixture("mislaka/kupotgemel_schema_invalid.xml")])
    assert summary.rows_rejected == 10
    assert summary.rejections_by_reason == {
        "duplicate_policy": 2, "invalid_id_check_digit": 2, "missing_id": 2,
        "missing_policy_number": 2, "schema_invalid": 1, "unsupported_id_type": 1,
    }
    assert [f.clients for f in summary.files] == [1, 2, 0]
    reported = json.dumps(summary.as_dict(), ensure_ascii=False)
    assert all(value not in reported for value in all_vault_values(owner) if len(value) > 3)
    stored = owner.execute(text("SELECT rejections FROM analytics.import_runs")).scalar()
    assert stored == summary.rejections_by_reason


def test_zip_of_several_mislaka_files():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("a/alon.xml", fixture(ALON)[1])
        archive.writestr("gefen.XML", fixture(GEFEN)[1])
        archive.writestr("readme.txt", b"not a data file")
        archive.writestr("broken.xml", b"<Mimshak><oops></Mimshak>")
    summary = import_files(AGENT_A1, [("delivery.zip", buffer.getvalue())])
    assert [f.name for f in summary.files] == [
        "delivery.zip › alon.xml", "delivery.zip › gefen.XML", "delivery.zip › readme.txt", "delivery.zip › broken.xml",
    ]
    assert (summary.policies_new, summary.clients_found) == (10, 4)  # the two files share clients
    assert summary.rejections_by_reason == {"schema_invalid": 1, "unsupported_format": 1}


def test_upload_limits_and_unsupported_formats(monkeypatch, owner):
    assert parse_upload("old.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 100)[0][1].rejected[0].reason == "unsupported_format"
    assert parse_upload("x.zip", b"PK\x03\x04 not really a zip")[0][1].rejected[0].reason == "unsupported_format"
    monkeypatch.setattr(import_service, "MAX_FILE_BYTES", 1000)
    with pytest.raises(FileTooLarge):
        import_files(AGENT_A1, [fixture(ALON)])
    # A small archive that unpacks to something huge is refused from its directory, unread.
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("bomb.xml", b"<a>" + b"0" * 200_000 + b"</a>")
    assert len(buffer.getvalue()) < 1000
    (name, result), = parse_upload("bomb.zip", buffer.getvalue())
    assert result.rejected[0].reason == "archive_too_large"
    assert count(owner, "vault.client_identity") == 0


def test_distributor_number_decides_the_agent_for_new_clients(owner_engine, owner):
    with connect(Zone.APP, ADMIN_A) as conn:
        conn.execute(text("INSERT INTO analytics.distributor_map VALUES ('agency-a', 'אלון חברה לביטוח', 'D-42', 'agent-a2')"))
    with owner_engine.begin() as conn:  # another agency's mapping must not apply
        conn.execute(text("INSERT INTO analytics.distributor_map VALUES ('agency-b', 'אלון חברה לביטוח', 'D-42', 'agent-b1')"))
    summary = import_files(AGENT_A1, [fixture(ALON)])
    # The uploader is told how many, never who.
    assert summary.clients_assigned_to_others == 3
    reported = json.dumps(summary.as_dict(), ensure_ascii=False)
    assert "client_" not in reported and "דנה" not in reported
    assert set(owner.execute(text("SELECT agent_user_id FROM analytics.client_assignment")).scalars()) == {"agent-a2"}
    assert len(client_names(AGENT_A2)) == 3 and client_names(AGENT_A1) == {}
    assert owner.execute(text("SELECT clients_assigned_to_others FROM analytics.import_runs")).scalar() == 3
    # Existing clients keep their agent when another agent uploads them again.
    import_files(AGENT_A1, [fixture(ALON)])
    assert count(owner, "analytics.client_assignment") == 3


def test_import_is_confined_to_the_uploaders_agency(owner):
    import_files(AGENT_A1, [fixture(ALON)])
    assert client_names(ADMIN_B) == {} and len(client_names(ADMIN_A)) == 3
    import_files(ADMIN_B, [fixture(ALON)])  # the same people at another agency: separate tokens
    assert count(owner, "vault.client_identity") == 6
    assert set(client_names(ADMIN_B)).isdisjoint(client_names(ADMIN_A))
    assert owner.execute(text("SELECT count(DISTINCT agency_id) FROM analytics.policies")).scalar() == 2


def test_chat_on_imported_data_leaks_nothing(owner):
    import_files(AGENT_A1, [fixture(ALON), fixture(GEFEN), fixture(HB),
                            fixture("mislaka/karnotpensiahadashot_brosh_erez.xml"),
                            fixture("mislaka/karnotpensiavatikot_dekel.xml")])
    fake = FakeAnthropic("תשובה.")
    service = ChatService(LLMGateway(client=fake))
    tokens = sorted(client_names(AGENT_A1))
    assert len(tokens) == 4
    for token in tokens:
        data = load_client_chat_input(AGENT_A1, token)
        dumped = data.model_dump()
        assert all({"monthly_premium", "deposit_fee_pct"} <= set(p) for p in dumped["policies"])
        assert all("payout_type" in c for p in dumped["policies"] for c in p["coverages"])
        "".join(service.start(AGENT_A1, "מה דמי הניהול בכל המוצרים?", client_token=token).stream())
    sent = json.dumps(fake.requests, ensure_ascii=False)
    assert '"deposit_fee_pct": null' in sent.replace("\\", "")  # missing is sent as null, not 0
    assert "never treat it as zero" in fake.requests[0]["system"]
    assert len(fake.requests) == 4 and leaks(fake.requests, all_vault_values(owner)) == []

    # Passport numbers and the non-insured owner are on the DLP blocklist.
    known = load_known_identifiers(AGENT_A1)
    assert known.find_values("דרכון P5550044") and known.find_values("p5550044")
    with pytest.raises(QuestionBlocked):
        service.start(AGENT_A1, "מה עם דרכון P5550044?", client_token=tokens[0])


# -- HTTP ---------------------------------------------------------------------

def auth(principal) -> dict:
    return {"Authorization": f"Bearer {make_dev_token(principal, get_settings())}"}


def upload(principal, path: str):
    name, data = fixture(path)
    return http.post("/api/import", content=data,
                     headers=auth(principal) | {"X-Filename": name, "Content-Type": "application/octet-stream"})


def test_upload_endpoint_returns_the_summary(monkeypatch, owner):
    assert http.post("/api/import", content=b"x").status_code == 401
    response = upload(AGENT_A1, ALON)
    assert response.status_code == 200
    body = response.json()
    assert (body["clients_found"], body["policies_new"], body["rows_rejected"]) == (3, 5, 0)
    assert body["files"][0]["name"] == "hevrotbituah_alon.xml"
    assert len(http.get("/api/clients", headers=auth(AGENT_A1)).json()) == 3
    assert http.post("/api/import", content=b"", headers=auth(AGENT_A1)).status_code == 400
    monkeypatch.setattr("app.main.MAX_FILE_BYTES", 500)
    assert upload(AGENT_A1, GEFEN).status_code == 413
    assert count(owner, "analytics.policies") == 5


def test_admin_reassigns_clients_and_agents_cannot(owner):
    upload(AGENT_A1, ALON)
    assert http.get("/api/admin/assignments", headers=auth(AGENT_A1)).status_code == 403
    listing = http.get("/api/admin/assignments", headers=auth(ADMIN_A)).json()
    assert listing["agents"] == ["agent-a1"] and len(listing["clients"]) == 3
    client = next(c for c in listing["clients"] if c["name"] == "דנה בדיקה")
    body = {"client_token": client["client_token"], "agent_user_id": "agent-a2"}
    assert http.put("/api/admin/assignments", json=body, headers=auth(AGENT_A1)).status_code == 403
    assert http.put("/api/admin/assignments", json=body, headers=auth(ADMIN_B)).status_code == 404
    assert http.put("/api/admin/assignments", json=body | {"agent_user_id": "x; DROP"}, headers=auth(ADMIN_A)).status_code == 422
    assert http.put("/api/admin/assignments", json=body, headers=auth(ADMIN_A)).status_code == 200
    names = lambda p: {c["name"] for c in http.get("/api/clients", headers=auth(p)).json()}  # noqa: E731
    assert names(AGENT_A2) == {"דנה בדיקה"} and "דנה בדיקה" not in names(AGENT_A1)
    assert http.get("/api/admin/assignments", headers=auth(ADMIN_B)).json()["clients"] == []
    actions = owner.execute(text("SELECT action FROM analytics.audit_log ORDER BY id")).scalars().all()
    assert actions == ["import.run", "admin.reassign"]


def test_distributor_mapping_screen_api():
    row = {"managing_company": "אלון חברה לביטוח", "distributor_number": "D-42", "agent_user_id": "agent-a2"}
    assert http.put("/api/admin/distributors", json=row, headers=auth(AGENT_A1)).status_code == 403
    assert http.put("/api/admin/distributors", json=row, headers=auth(ADMIN_A)).status_code == 200
    assert http.put("/api/admin/distributors", json=row | {"agent_user_id": "agent-a1"}, headers=auth(ADMIN_A)).status_code == 200
    assert http.get("/api/admin/distributors", headers=auth(ADMIN_A)).json() == [row | {"agent_user_id": "agent-a1"}]
    assert http.get("/api/admin/distributors", headers=auth(ADMIN_B)).json() == []
    assert http.get("/api/admin/distributors", headers=auth(AGENT_A1)).status_code == 403
    http.delete("/api/admin/distributors", params={"managing_company": row["managing_company"], "distributor_number": "D-42"},
                headers=auth(ADMIN_B))  # another agency's admin deletes nothing
    assert len(http.get("/api/admin/distributors", headers=auth(ADMIN_A)).json()) == 1
    http.delete("/api/admin/distributors", params={"managing_company": row["managing_company"], "distributor_number": "D-42"},
                headers=auth(ADMIN_A))
    assert http.get("/api/admin/distributors", headers=auth(ADMIN_A)).json() == []


def test_fee_and_payout_sources_and_risk_premiums_are_stored(owner):
    import_files(AGENT_A1, [fixture(ALON), fixture(GEFEN)])
    fees = owner.execute(text(
        "SELECT deposit_fee_pct, deposit_fee_source, accumulation_fee_pct, accumulation_fee_source"
        " FROM analytics.policies")).all()
    assert all((pct is None) == (source is None) for d, ds, a, as_ in fees for pct, source in ((d, ds), (a, as_)))
    assert all(pct != 0 for d, _, a, _ in fees for pct in (d, a) if pct is not None)  # never 0
    sources = {s for _, ds, _, as_ in fees for s in (ds, as_)}
    assert sources == {"structure", "actual", None}
    payouts = set(owner.execute(text("SELECT payout_type, payout_type_source FROM analytics.coverages")).all())
    assert ("lump_sum", "file") in payouts or ("monthly", "file") in payouts
    assert any(source == "default" for _, source in payouts)
    assert all((kind is None) == (source is None) for kind, source in payouts)
    risk = owner.execute(text(
        "SELECT monthly_premium, monthly_deposit FROM analytics.policies WHERE product_type = 'ביטוח סיכון'")).all()
    assert risk and all(premium is not None and deposit is None for premium, deposit in risk)

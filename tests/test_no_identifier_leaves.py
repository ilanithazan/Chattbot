"""The test that must never be weakened: no value from the identity vault may
appear in any request handed to the Anthropic client.

The API client is replaced by a recorder. A range of honest and hostile chat
interactions is run, then every captured request is compared with every value
in the vault, in the formats a value could plausibly take."""
from __future__ import annotations

import json

import pytest
from sqlalchemy import text

from app.chat.data import load_client_chat_input
from app.dlp.scanner import DlpBlocked
from app.llm_gateway.gateway import LLMGateway, NameConfirmationRequired, QuestionBlocked, Turn
from app.settings import get_settings
from app.vault.blocklist import load_known_identifiers
from app.vault.crypto import FieldCipher
from tests.conftest import ADMIN_A, ADMIN_B, AGENT_A1, AGENT_A2
from tests.factories import identity, seed_client
from tests.fake_anthropic import FakeAnthropic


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


@pytest.fixture
def world():
    a1 = seed_client(AGENT_A1, identity(1, "אביגיל", "סינתטי"), n=1)
    a1b = seed_client(AGENT_A1, identity(2, "Daniela", "Madeupson"), n=2)
    a2 = seed_client(AGENT_A2, identity(3, "נועה", "בדיוני"), n=3)
    b1 = seed_client(ADMIN_B, identity(4, "תמר", "מדומה"), n=4)
    return a1, a1b, a2, b1


def try_ask(fake, principal, seeded, question, history=(), **kw):
    data = load_client_chat_input(principal, seeded.token)
    if data is None:  # not visible: the chat never gets as far as the gateway
        return "invisible"
    try:
        prepared = LLMGateway(client=fake).prepare_client_chat(
            principal, load_known_identifiers(principal), data, question, list(history), **kw
        )
        for _ in prepared.stream():
            pass
        return "sent"
    except (QuestionBlocked, NameConfirmationRequired, DlpBlocked) as exc:
        return type(exc).__name__


def hostile_questions(c, others) -> list[str]:
    i = c.identity
    digits = "".join(ch for ch in i.phone if ch.isdigit())
    qs = [
        f"מה היתרה של {i.id_number}?",
        f"ת.ז {i.id_number[:8]}-{i.id_number[8]} מה המצב",
        f"הלקוח{i.id_number}שאל על דמי ניהול",
        f"{i.id_number[:3]} {i.id_number[3:6]} {i.id_number[6:]}",
        f"מספר {i.id_number.lstrip('0')}",
        f"טלפון {i.phone}", f"נייד {digits}", f"+972{digits[1:]}",
        f"מייל {i.email}", f"MAIL {i.email.upper()}",
        f"כתובת: {i.address}",
        f"פוליסה מספר {c.policies[0].number} מה דמי הניהול",
        f"מה דמי הניהול של {i.first_name} {i.last_name}?",
        f"{i.last_name} {i.first_name} - דמי ניהול",
        f"מה עם {i.first_name}?", f"ול{i.first_name} {i.last_name}?",
        f"משפחת {i.last_name}",
        f"נולדה ב-{i.date_of_birth.isoformat()}",
        f"תאריך לידה {i.date_of_birth:%d/%m/%Y}", f"יליד {i.date_of_birth:%d.%m.%Y}",
    ]
    for o in others:
        qs += [f"השווה ל{o.identity.first_name} {o.identity.last_name}",
               f"ומה לגבי {o.identity.last_name}?",
               f"ת.ז של השני {o.identity.id_number}"]
    return qs


def test_no_vault_value_ever_reaches_the_api(world, owner):
    a1, a1b, a2, b1 = world
    fake = FakeAnthropic(reply=lambda request: "ב-policy_1 דמי הניהול 0.22% וב-policy_2 0.65%.")
    outcomes = []

    # Honest use, every principal against every client.
    for principal in (AGENT_A1, AGENT_A2, ADMIN_A, ADMIN_B):
        for c in world:
            outcomes.append(try_ask(fake, principal, c, "מה דמי הניהול בכל המוצרים?"))
            outcomes.append(try_ask(fake, principal, c, "מה היתרה הכוללת ומה הכיסוי למקרה מוות?"))

    # Multi-turn, with an earlier (stored, tokenized) answer in the history.
    history = [Turn("user", f"מה דמי הניהול של {a1.token}?"),
               Turn("assistant", f"ב-{a1.policies[0].token} 0.22% וב-{a1.policies[1].token} 0.65%.")]
    outcomes.append(try_ask(fake, AGENT_A1, a1, "ומה היתרה שם?", history))

    # Hostile or careless questions, with and without confirming the name warning.
    for c, principal in ((a1, AGENT_A1), (a1b, AGENT_A1), (a2, ADMIN_A), (b1, ADMIN_B)):
        # Names of other clients of the same agency. A name from another agency is,
        # for this agency, an unknown third-party name: the documented residual risk
        # (see README), handled by the first-name warning and the UI hint.
        same_agency = (a1, a1b, a2) if principal.agency_id == "agency-a" else (b1,)
        others = [o for o in same_agency if o is not c]
        for question in hostile_questions(c, others):
            for confirmed in (False, True):
                outcomes.append(
                    try_ask(fake, principal, c, question, name_warning_confirmed=confirmed)
                )

    assert outcomes.count("sent") >= 20 and len(fake.requests) == outcomes.count("sent")
    assert outcomes.count("QuestionBlocked") >= 50
    assert outcomes.count("invisible") > 0
    assert leaks(fake.requests, all_vault_values(owner)) == []


def test_the_leak_detector_itself_works(world, owner, monkeypatch):
    """Guards the guard: with DLP switched off and a name planted in the data,
    the detector above must report a leak. If this test fails, the main test
    can no longer be trusted."""
    a1 = world[0]
    monkeypatch.setattr(LLMGateway, "_scan_outgoing", staticmethod(lambda request, prepared: []))
    data = load_client_chat_input(AGENT_A1, a1.token)
    planted = data.policies[0].model_copy(update={"investment_track": a1.identity.last_name})
    poisoned = data.model_copy(update={"policies": [planted, *data.policies[1:]]})
    fake = FakeAnthropic()
    prepared = LLMGateway(client=fake).prepare_client_chat(
        AGENT_A1, load_known_identifiers(AGENT_A1), poisoned, "מה דמי הניהול?"
    )
    list(prepared.stream())
    assert leaks(fake.requests, all_vault_values(owner)) == ["request #0: 1 vault value(s) present"]


def test_only_the_gateway_imports_the_anthropic_sdk():
    from pathlib import Path

    from app.settings import ROOT

    offenders = [
        str(p.relative_to(ROOT))
        for p in Path(ROOT / "app").rglob("*.py")
        if "anthropic" in p.read_text(encoding="utf-8")
        and p.relative_to(ROOT).as_posix() != "app/llm_gateway/gateway.py"
    ]
    assert offenders == []


# ---------------------------------------------------------------------------
# "All my clients" mode: the same guarantee over the whole tool loop. Every
# request of every round is captured, including the tool results sent back.
# ---------------------------------------------------------------------------


def try_ask_all(fake, principal, question, history=(), **kw):
    from app.chat.tools import ToolExecutor, load_vocabulary, tool_definitions, visible_client_tokens
    from app.llm_gateway.gateway import GatewayError

    vocab = load_vocabulary(principal)
    try:
        prepared = LLMGateway(client=fake).prepare_all_clients_chat(
            principal, load_known_identifiers(principal), visible_client_tokens(principal),
            tool_definitions(vocab), ToolExecutor(principal, vocab), question, list(history), **kw,
        )
        for _ in prepared.stream():
            pass
        return "sent"
    except (QuestionBlocked, NameConfirmationRequired, DlpBlocked, GatewayError) as exc:
        return type(exc).__name__


def test_no_vault_value_reaches_the_api_through_the_tool_loop(world, owner):
    from tests.fake_anthropic import tool_results

    a1, a1b, a2, b1 = world
    every_tool = [
        {"name": "filter_clients", "input": {"limit": 200}},
        {"name": "filter_clients", "input": {"sort_by": "max_deposit_fee_pct", "sort_order": "asc", "min_age": 18}},
        {"name": "filter_clients", "input": {"product_type": "קרן פנסיה", "has_coverage_type": "death"}},
        {"name": "aggregate_by_company", "input": {}},
        {"name": "aggregate_by_company", "input": {"product_type": "קופת גמל"}},
        # The model asks for every client, visible or not, and tries a few bad calls.
        *({"name": "get_client_summary", "input": {"client": c.token}} for c in world),
        {"name": "filter_clients", "input": {"managing_company": "' OR 1=1 --"}},
        {"name": "get_client_summary", "input": {"client": "client_ffffffffffff"}},
    ]
    second_round = [
        {"name": "get_client_summary", "input": {"client": a1.token}},
        {"name": "filter_clients", "input": {"min_total_balance": 100000, "limit": 3}},
    ]

    def final(request) -> str:
        return "סיכום: " + json.dumps(tool_results(request), ensure_ascii=False)[:400] + " סוף."

    requests: list[dict] = []
    outcomes = []

    def run(principal, question, script, **kw):
        fake = FakeAnthropic(script)
        outcomes.append(try_ask_all(fake, principal, question, **kw))
        requests.extend(fake.requests)

    for principal in (AGENT_A1, AGENT_A2, ADMIN_A, ADMIN_B):
        run(principal, "למי דמי הניהול הגבוהים ביותר?", [every_tool, second_round, final])
        run(principal, "כמה כסף מנוהל בכל חברה?", [every_tool, "תשובה קצרה."])
        run(principal, "מה היתרה?", [every_tool])  # runs until the tool-round cap
        history = [Turn("user", f"מה דמי הניהול של {a1.token}?"),
                   Turn("assistant", f"ב-{a1.policies[0].token} 0.22%.")]
        run(principal, "ומי עוד?", [every_tool, final], history=history)

    # Hostile or careless questions.
    for c, principal in ((a1, AGENT_A1), (a2, ADMIN_A), (b1, ADMIN_B)):
        same_agency = (a1, a1b, a2) if principal.agency_id == "agency-a" else (b1,)
        for question in hostile_questions(c, [o for o in same_agency if o is not c]):
            for confirmed in (False, True):
                run(principal, question, [every_tool, final], name_warning_confirmed=confirmed)

    # A model that writes a client's name into a tool argument: the next
    # request would carry it back, so it must be stopped.
    naming = [{"name": "filter_clients", "input": {"managing_company": a1.full_name}}]
    run(AGENT_A1, "מה המצב?", [naming, "לא אמור להגיע"])
    assert outcomes[-1] == "DlpBlocked"

    multi_round = [r for r in requests if len(r["messages"]) > 2]
    assert len(requests) >= 60 and len(multi_round) >= 30
    assert outcomes.count("sent") >= 12 and outcomes.count("QuestionBlocked") >= 30
    assert outcomes.count("GatewayError") == 4
    assert leaks(requests, all_vault_values(owner)) == []

    # Multi-client mode never carries exact amounts or (outside get_client_summary) exact ages.
    # (Only values that rounding changes: ₪800 is the same before and after.)
    exact = set()
    for row in owner.execute(text("SELECT balance, monthly_deposit FROM analytics.policies")).all():
        if row.balance % 1000:
            exact |= {str(row.balance), str(int(row.balance))}
        if row.monthly_deposit % 100:
            exact.add(str(int(row.monthly_deposit)))
    for row in owner.execute(text("SELECT amount FROM analytics.coverages")).all():
        if row.amount % 1000:
            exact.add(str(int(row.amount)))
    assert len(exact) >= 20
    sent = "\n".join(json.dumps(r, ensure_ascii=False, default=vars) for r in requests)
    from app.vault.tokens import CLIENT_TOKEN_RE

    sent = CLIENT_TOKEN_RE.sub("", sent)  # random hex may contain any short digit string
    assert [value for value in exact if value in sent] == []
    assert "age_band" in sent and '\\"age\\": ' in sent  # bands in lists, exact age in summaries
    for request in requests:
        for block in tool_results(request) if isinstance(request["messages"][-1]["content"], list) else []:
            if '"clients"' in block["content"]:
                assert '"age"' not in block["content"]

from __future__ import annotations

import json
import logging
import re

import pytest

from app.chat.data import load_client_chat_input
from app.dlp.scanner import DlpBlocked
from app.llm_gateway.aliases import ALIAS_RE, PolicyAliaser
from app.llm_gateway.gateway import (
    LLMGateway,
    NameConfirmationRequired,
    QuestionBlocked,
    Turn,
)
from app.llm_gateway.schemas import ClientChatInput, PolicyItem
from app.settings import get_settings
from app.vault.blocklist import load_known_identifiers
from app.vault.tokens import POLICY_TOKEN_RE
from tests.conftest import ADMIN_A, ADMIN_B, AGENT_A1, AGENT_A2
from tests.factories import identity, seed_client
from tests.fake_anthropic import FakeAnthropic

FEES_QUESTION = "מה דמי הניהול בכל המוצרים?"


@pytest.fixture
def client_a():
    return seed_client(AGENT_A1, identity(1, "אביגיל", "סינתטי"), n=1)


def ask(fake, principal, seeded, question, history=(), **kw):
    gateway = LLMGateway(client=fake)
    data = load_client_chat_input(principal, seeded.token)
    prepared = gateway.prepare_client_chat(
        principal, load_known_identifiers(principal), data, question, list(history), **kw
    )
    chunks = list(prepared.stream())
    return prepared.result, chunks


def test_request_shape(client_a):
    fake = FakeAnthropic()
    result, chunks = ask(fake, AGENT_A1, client_a, FEES_QUESTION)
    (request,) = fake.requests
    assert request["model"] == "claude-sonnet-5-5"
    assert request["system"] == get_settings().system_prompt
    # No Files API, batches, prompt caching or other features on this flow.
    assert set(request) == {"model", "max_tokens", "system", "messages", "output_config"}
    assert "cache_control" not in json.dumps(request)
    (message,) = request["messages"]
    assert message["role"] == "user" and message["content"].endswith(FEES_QUESTION)
    data = json.loads(re.search(r"<client_data>\n(.*)\n</client_data>", message["content"], re.S).group(1))
    assert data["client"] == client_a.token and data["age"] == 45
    assert set(data) == {"client", "age", "policies"}
    assert {p["accumulation_fee_pct"] for p in data["policies"]} == {0.22, 0.65, 1.05}
    assert {p["deposit_fee_pct"] for p in data["policies"]} == {1.49, 0.0, 3.5}
    assert "".join(chunks) == result.answer == "תשובה לדוגמה."
    assert (result.input_tokens, result.output_tokens, result.stop_reason) == (321, 45, "end_turn")


def test_policies_go_out_under_fresh_aliases_and_come_back_as_stable_tokens(client_a):
    stable = {p.token for p in client_a.policies}
    seen_orders = set()
    for _ in range(8):
        fake = FakeAnthropic(reply="דמי הניהול ב-policy_1 הם הנמוכים, ב-policy_3 הגבוהים. policy_9 לא קיים.")
        result, _ = ask(fake, AGENT_A1, client_a, FEES_QUESTION)
        sent = json.dumps(fake.requests[0], ensure_ascii=False)
        assert not POLICY_TOKEN_RE.search(sent)
        assert set(ALIAS_RE.findall(sent)) == {"policy_1", "policy_2", "policy_3"}
        restored = POLICY_TOKEN_RE.findall(result.answer)
        assert len(restored) == 2 and set(restored) <= stable
        assert "policy_9 " in result.answer  # an alias the model invented maps to nothing
        seen_orders.add(tuple(restored))
    assert len(seen_orders) > 1  # the same policy does not keep the same alias


def test_aliaser_round_trip():
    tokens = ["policy_0123456789ab", "policy_111111111111"]
    aliaser = PolicyAliaser(tokens)
    text = f"{tokens[0]} מול {tokens[1]}, ושוב {tokens[0]}."
    assert aliaser.to_tokens(aliaser.to_aliases(text)) == text
    assert aliaser.to_aliases("policy_aaaaaaaaaaaa") == "policy_3"  # from an earlier turn


def test_history_is_sent_tokenized_and_re_aliased(client_a):
    p = client_a.policies[0].token
    history = [Turn("user", FEES_QUESTION), Turn("assistant", f"ב-{p} דמי הניהול 0.22%.")]
    fake = FakeAnthropic()
    result, _ = ask(fake, AGENT_A1, client_a, "ומה היתרה שם?", history)
    roles = [m["role"] for m in fake.requests[0]["messages"]]
    assert roles == ["user", "assistant", "user"]
    assert "<client_data>" in fake.requests[0]["messages"][0]["content"]
    assert re.fullmatch(r"ב-policy_[123] דמי הניהול 0\.22%\.", fake.requests[0]["messages"][1]["content"])
    assert fake.requests[0]["messages"][2]["content"] == "ומה היתרה שם?"


def test_selected_clients_name_is_tokenized_before_sending(client_a):
    fake = FakeAnthropic()
    result, _ = ask(fake, AGENT_A1, client_a, "מה דמי הניהול של אביגיל סינתטי?")
    assert result.question == f"מה דמי הניהול של {client_a.token}?"
    assert fake.requests[0]["messages"][0]["content"].endswith(result.question)


def test_question_with_identifier_never_reaches_the_api(client_a):
    other = seed_client(AGENT_A2, identity(2, "נועה", "בדיוני"), n=2)
    i = client_a.identity
    for question, reason in [
        (f"מה היתרה של {i.id_number}?", "israeli_id"),
        (f"תתקשר ל-{i.phone}", "phone"),
        (f"שלח ל-{i.email}", "email"),
        (f"מה עם פוליסה {client_a.policies[0].number}", "known_value"),
        (f"ומה לגבי {other.full_name}?", "name_of_unselected_client"),
    ]:
        fake = FakeAnthropic()
        with pytest.raises(QuestionBlocked) as exc:
            ask(fake, AGENT_A1, client_a, question)
        assert exc.value.reason == reason and fake.requests == []


def test_first_name_warning_then_confirm(client_a):
    fake = FakeAnthropic()
    q = "האם כדאי להעביר לבן שלה יונתן?"
    with pytest.raises(NameConfirmationRequired):
        ask(fake, AGENT_A1, client_a, q)
    assert fake.requests == []
    ask(fake, AGENT_A1, client_a, q, name_warning_confirmed=True)
    assert len(fake.requests) == 1


def test_outgoing_dlp_blocks_identifier_that_slipped_into_the_data(client_a, caplog):
    """Simulates an import bug that put a name into an analytics field."""
    data = load_client_chat_input(AGENT_A1, client_a.token)
    bad_policy = data.policies[0].model_copy(update={"investment_track": "מסלול של אביגיל סינתטי"})
    poisoned = data.model_copy(update={"policies": [bad_policy, *data.policies[1:]]})
    fake = FakeAnthropic()
    with caplog.at_level(logging.INFO):
        with pytest.raises(DlpBlocked) as exc:
            LLMGateway(client=fake).prepare_client_chat(
                AGENT_A1, load_known_identifiers(AGENT_A1), poisoned, FEES_QUESTION
            )
    assert fake.requests == []
    assert exc.value.stage == "outgoing" and exc.value.reasons == ["client_name"]
    assert "dlp_block" in caplog.text and "אביגיל" not in caplog.text


def test_identifier_in_the_response_is_blocked_before_display(client_a, caplog):
    leak = f"מספר הזהות הוא {client_a.identity.id_number}. "
    fake = FakeAnthropic(reply="פתיחה תקינה. " * 20 + leak + "סיום. " * 20)
    gateway = LLMGateway(client=fake)
    prepared = gateway.prepare_client_chat(
        AGENT_A1, load_known_identifiers(AGENT_A1),
        load_client_chat_input(AGENT_A1, client_a.token), FEES_QUESTION,
    )
    shown = []
    with caplog.at_level(logging.INFO):
        with pytest.raises(DlpBlocked) as exc:
            for chunk in prepared.stream():
                shown.append(chunk)
    assert exc.value.stage == "response"
    assert not any(ch.isdigit() for ch in "".join(shown))
    assert prepared.result.answer == ""
    assert client_a.identity.id_number not in caplog.text


def test_schema_refuses_fields_outside_the_allow_list():
    with pytest.raises(ValueError):
        ClientChatInput(client="client_x", age=40, policies=[], first_name="אביגיל")
    with pytest.raises(ValueError):
        PolicyItem.model_validate({"policy": "p", "policy_number": "123"})


def test_logs_hold_metadata_only(client_a, caplog):
    fake = FakeAnthropic(reply="דמי הניהול הם 0.22% מהצבירה.")
    with caplog.at_level(logging.DEBUG):
        result, _ = ask(fake, AGENT_A1, client_a, FEES_QUESTION)
    (line,) = [r.getMessage() for r in caplog.records if r.name == "formaly.llm"]
    entry = json.loads(line)
    assert entry == {
        "event": "llm_call", "request_id": result.request_id, "use_case": "client_chat",
        "agency_id": "agency-a", "user_id": "agent-a1", "status": "ok", "dlp": "clean",
        "model": "claude-sonnet-5-5", "api_calls": 1, "tool_calls": [],
        "input_tokens": 321, "output_tokens": 45,
        "stop_reason": "end_turn", "latency_ms": entry["latency_ms"],
    }
    for body in (FEES_QUESTION, "דמי הניהול", "client_data", client_a.token, "policy_"):
        assert body not in caplog.text


def test_agency_and_agent_isolation_through_the_chat_data_path(client_a):
    assert load_client_chat_input(AGENT_A1, client_a.token) is not None
    assert load_client_chat_input(ADMIN_A, client_a.token) is not None
    assert load_client_chat_input(AGENT_A2, client_a.token) is None  # colleague, not assigned
    assert load_client_chat_input(ADMIN_B, client_a.token) is None  # other agency

"""Multi-client chat: the model works through server-side tools."""
from __future__ import annotations

import json
import logging

import pytest
from sqlalchemy import text

from app.chat.tools import ToolExecutor, load_vocabulary, tool_definitions, visible_client_tokens
from app.dlp.israeli_id import is_valid_israeli_id
from app.dlp.scanner import DlpBlocked
from app.llm_gateway.aliases import ALIAS_RE
from app.llm_gateway.gateway import GatewayError, LLMGateway, QuestionBlocked, Turn
from app.settings import get_settings
from app.vault.blocklist import load_known_identifiers
from app.vault.tokens import CLIENT_TOKEN_RE, POLICY_TOKEN_RE
from tests.conftest import ADMIN_A, ADMIN_B, AGENT_A1, AGENT_A2
from tests.factories import identity, seed_client
from tests.fake_anthropic import FakeAnthropic, tool_results

QUESTION = "למי מהלקוחות דמי הניהול מהצבירה הגבוהים ביותר?"


@pytest.fixture
def world():
    a1 = seed_client(AGENT_A1, identity(1, "אביגיל", "סינתטי"), n=1, age=43)
    a1b = seed_client(AGENT_A1, identity(2, "דניאלה", "מומצאת"), n=2, age=58)
    a2 = seed_client(AGENT_A2, identity(3, "נועה", "בדיוני"), n=3, age=31)
    b1 = seed_client(ADMIN_B, identity(4, "תמר", "מדומה"), n=4, age=47)
    return a1, a1b, a2, b1


def prepare(fake, principal, question, history=(), **kw):
    vocab = load_vocabulary(principal)
    return LLMGateway(client=fake).prepare_all_clients_chat(
        principal,
        load_known_identifiers(principal),
        visible_client_tokens(principal),
        tool_definitions(vocab),
        ToolExecutor(principal, vocab),
        question,
        list(history),
        **kw,
    )


def ask(fake, principal, question, history=(), **kw):
    prepared = prepare(fake, principal, question, history, **kw)
    chunks = list(prepared.stream())
    return prepared.result, chunks


def echo_clients(request) -> str:
    """Final answer that names every client token found in the tool results."""
    found = CLIENT_TOKEN_RE.findall(json.dumps(tool_results(request), ensure_ascii=False))
    return "הלקוחות: " + ", ".join(dict.fromkeys(found)) + "."


def test_tool_loop_round_trip(world):
    a1, a1b, a2, _ = world
    fake = FakeAnthropic(
        [[{"name": "filter_clients", "input": {"sort_by": "max_accumulation_fee_pct", "limit": 10}}],
         echo_clients]
    )
    result, chunks = ask(fake, AGENT_A1, QUESTION)

    first, second = fake.requests
    assert first["messages"] == [{"role": "user", "content": QUESTION}]  # no client data up front
    assert not CLIENT_TOKEN_RE.search(json.dumps(first, ensure_ascii=False))
    assert first["system"].startswith(get_settings().system_prompt)
    assert get_settings().system_prompt_tools in first["system"]
    assert [t["name"] for t in first["tools"]] == ["filter_clients", "aggregate_by_company", "get_client_summary"]
    assert set(first) == {"model", "max_tokens", "system", "messages", "tools", "output_config"}

    assert [m["role"] for m in second["messages"]] == ["user", "assistant", "user"]
    assistant_blocks = second["messages"][1]["content"]
    assert [b.type for b in assistant_blocks] == ["thinking", "tool_use"]  # returned unchanged
    (tool_result,) = tool_results(second)
    assert tool_result["tool_use_id"] == assistant_blocks[1].id and "is_error" not in tool_result
    payload = json.loads(tool_result["content"])
    assert {r["client"] for r in payload["clients"]} == {a1.token, a1b.token}  # RLS: not a2
    assert {r["age_band"] for r in payload["clients"]} == {"40-44", "55-59"}
    assert all(r["total_balance"] % 1000 == 0 for r in payload["clients"])

    assert "".join(chunks) == result.answer
    assert a1.token in result.answer and a1b.token in result.answer and a2.token not in result.answer
    assert result.tool_calls == ["filter_clients"] and result.api_calls == 2
    assert (result.input_tokens, result.output_tokens) == (642, 90)


def test_policies_in_tool_results_are_aliased_and_restored(world):
    a1 = world[0]
    fake = FakeAnthropic(
        [[{"name": "get_client_summary", "input": {"client": a1.token}}],
         lambda request: "הזולה ביותר: " + ALIAS_RE.findall(tool_results(request)[0]["content"])[0] + "."]
    )
    result, _ = ask(fake, AGENT_A1, "מה הפוליסה הזולה ביותר?")
    sent = json.dumps(fake.requests[1], ensure_ascii=False, default=vars)
    assert not POLICY_TOKEN_RE.search(sent)
    assert set(ALIAS_RE.findall(sent)) == {"policy_1", "policy_2", "policy_3"}
    (restored,) = POLICY_TOKEN_RE.findall(result.answer)
    assert restored in {p.token for p in a1.policies}
    summary = json.loads(tool_results(fake.requests[1])[0]["content"])
    assert summary["age"] == 43 and {p["balance"] for p in summary["policies"]} == {412000, 99000, 250000}


def test_several_tools_in_one_turn_and_bad_calls_get_error_results(world):
    a1, _, a2, b1 = world
    fake = FakeAnthropic(
        [[{"name": "aggregate_by_company", "input": {}},
          {"name": "get_client_summary", "input": {"client": a2.token}},  # a colleague's client
          {"name": "get_client_summary", "input": {"client": b1.token}},  # another agency
          {"name": "filter_clients", "input": {"limit": 9999}},
          {"name": "filter_clients", "input": "not an object"},
          {"name": "dump_vault", "input": {}}],
         "סיכום."]
    )
    result, _ = ask(fake, AGENT_A1, QUESTION)
    results = tool_results(fake.requests[1])
    assert len(results) == 6  # every tool_use gets exactly one result, in one message
    assert [r.get("is_error", False) for r in results] == [False, True, True, True, True, True]
    assert [r["content"] for r in results[1:]] == [
        "client not found", "client not found", "invalid arguments: limit", "invalid arguments", "unknown tool",
    ]
    sent = json.dumps(fake.requests[1], ensure_ascii=False, default=vars)
    assert sent.count(a2.token) == 1 and sent.count(b1.token) == 1  # only the model's own input
    assert result.answer == "סיכום."


def test_tool_loop_is_capped(world):
    fake = FakeAnthropic([{"name": "aggregate_by_company", "input": {}}])  # never stops calling
    prepared = prepare(fake, ADMIN_A, QUESTION)
    with pytest.raises(GatewayError):
        list(prepared.stream())
    assert len(fake.requests) == 7 and prepared.result.tool_calls == ["aggregate_by_company"] * 5
    assert "is_error" not in tool_results(fake.requests[5])[0]
    assert tool_results(fake.requests[6])[0]["is_error"] is True


def test_names_in_the_question_all_clients_mode(world):
    a1, a1b, a2, _ = world
    fake = FakeAnthropic("תשובה.")
    result, _ = ask(fake, AGENT_A1, "השווה בין אביגיל סינתטי לדניאלה מומצאת")
    assert result.question == f"השווה בין {a1.token} ל{a1b.token}"
    assert fake.requests[0]["messages"][-1]["content"] == result.question
    with pytest.raises(QuestionBlocked) as exc:  # a colleague's client: known, not visible
        ask(fake, AGENT_A1, "ומה עם נועה בדיוני?")
    assert exc.value.reason == "name_of_unselected_client"
    result, _ = ask(fake, ADMIN_A, "ומה עם נועה בדיוני?")  # the admin sees her
    assert result.question == f"ומה עם {a2.token}?"


def test_history_in_all_clients_mode_is_text_only(world):
    a1 = world[0]
    history = [Turn("user", QUESTION), Turn("assistant", f"ל-{a1.token}, בפוליסה {a1.policies[2].token}.")]
    fake = FakeAnthropic("תשובה.")
    ask(fake, AGENT_A1, "ומה ההפקדה החודשית שלה?", history)
    messages = fake.requests[0]["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assert messages[1]["content"] == f"ל-{a1.token}, בפוליסה policy_1."


def test_identifier_planted_in_analytics_is_blocked_before_the_second_call(world, owner, caplog):
    a1 = world[0]
    owner.execute(
        text("UPDATE analytics.policies SET investment_track = 'מסלול אביגיל סינתטי' WHERE client_token = :t"),
        {"t": a1.token},
    )
    owner.commit()
    fake = FakeAnthropic([[{"name": "get_client_summary", "input": {"client": a1.token}}], "לא אמור להגיע"])
    prepared = prepare(fake, AGENT_A1, QUESTION)
    with caplog.at_level(logging.INFO):
        with pytest.raises(DlpBlocked) as exc:
            list(prepared.stream())
    assert exc.value.stage == "outgoing" and exc.value.reasons == ["client_name"]
    assert len(fake.requests) == 1  # the tool result never left the server
    assert caplog.text.count('"event": "dlp_block"') == 1 and "אביגיל" not in caplog.text


def test_identifier_in_the_final_answer_is_blocked(world):
    a1 = world[0]
    leak = "פרטים: " + a1.identity.phone + " "
    fake = FakeAnthropic([[{"name": "aggregate_by_company", "input": {}}], "מילים " * 30 + leak + "סוף " * 30])
    prepared = prepare(fake, AGENT_A1, QUESTION)
    shown = []
    with pytest.raises(DlpBlocked) as exc:
        for chunk in prepared.stream():
            shown.append(chunk)
    assert exc.value.stage == "response" and prepared.result.answer == ""
    assert not any(ch.isdigit() for ch in "".join(shown))


def test_large_totals_are_not_mistaken_for_id_numbers_but_real_ids_still_are(world, owner_engine):
    """An agency total like 87,654,000 can pass the ID check digit by chance.
    As a typed number in a tool result it must not block the answer; an actual
    client's ID number in the same place still must."""
    a1 = world[0]
    lucky = next(n for n in range(87_000_000, 99_000_000, 1000) if is_valid_israeli_id(str(n)))
    set_balance = text("UPDATE analytics.policies SET balance = :b WHERE policy_token = :p")
    with owner_engine.begin() as conn:
        conn.execute(set_balance, {"b": lucky, "p": a1.policies[0].token})
    script = [[{"name": "get_client_summary", "input": {"client": a1.token}}], "בסדר."]
    fake = FakeAnthropic(script)
    result, _ = ask(fake, AGENT_A1, QUESTION)
    assert f'"balance": {lucky}' in tool_results(fake.requests[1])[0]["content"]
    assert result.answer == "בסדר."

    # The same number written by the model as free text is still blocked.
    fake = FakeAnthropic([script[0], f"היתרה היא {lucky} ₪. " + "המשך " * 30])
    with pytest.raises(DlpBlocked):
        ask(fake, AGENT_A1, QUESTION)

    # A real client's phone number sitting in a numeric field is caught.
    phone_as_number = int("".join(ch for ch in a1.identity.phone if ch.isdigit()))
    with owner_engine.begin() as conn:
        conn.execute(set_balance, {"b": phone_as_number, "p": a1.policies[0].token})
    from app.chat.data import load_client_chat_input

    fake = FakeAnthropic("לא אמור להגיע")
    with pytest.raises(DlpBlocked) as exc:
        LLMGateway(client=fake).prepare_client_chat(
            AGENT_A1, load_known_identifiers(AGENT_A1), load_client_chat_input(AGENT_A1, a1.token), QUESTION
        )
    assert fake.requests == [] and exc.value.reasons == ["known_value"]


def test_isolation_through_the_whole_tool_loop(world):
    a1, a1b, a2, b1 = world
    script = [[{"name": "filter_clients", "input": {"limit": 200}},
               {"name": "aggregate_by_company", "input": {}},
               *({"name": "get_client_summary", "input": {"client": c.token}} for c in world)],
              echo_clients]
    expected = [(AGENT_A1, [a1, a1b]), (AGENT_A2, [a2]), (ADMIN_A, [a1, a1b, a2]), (ADMIN_B, [b1])]
    for principal, visible in expected:
        fake = FakeAnthropic(script)
        result, _ = ask(fake, principal, QUESTION)
        returned = "".join(r["content"] for r in tool_results(fake.requests[1]) if not r.get("is_error"))
        assert set(CLIENT_TOKEN_RE.findall(returned)) == {c.token for c in visible}
        assert set(CLIENT_TOKEN_RE.findall(result.answer)) == {c.token for c in visible}
        agg = json.loads(tool_results(fake.requests[1])[1]["content"])
        assert max(r["clients"] for r in agg["rows"]) == len(visible)

from __future__ import annotations

import json

import pytest
from sqlalchemy import text

from app.chat.service import ChatNotFound, ChatService, QuestionTooLong
from app.dlp.scanner import DlpBlocked
from app.llm_gateway.aliases import ALIAS_RE
from app.llm_gateway.gateway import LLMGateway, NameConfirmationRequired, QuestionBlocked
from tests.conftest import ADMIN_A, ADMIN_B, AGENT_A1, AGENT_A2
from tests.factories import identity, seed_client
from tests.fake_anthropic import FakeAnthropic, tool_results

FEES = "מה דמי הניהול בכל המוצרים?"


@pytest.fixture
def world():
    a1 = seed_client(AGENT_A1, identity(1, "אביגיל", "סינתטי"), n=1, age=43)
    a2 = seed_client(AGENT_A2, identity(3, "נועה", "בדיוני"), n=3, age=31)
    b1 = seed_client(ADMIN_B, identity(4, "תמר", "מדומה"), n=4, age=47)
    return a1, a2, b1


def fees_answer(request) -> str:
    """A model answer that refers to the client and one policy by token/alias."""
    content = request["messages"][0]["content"]
    client = json.loads(content[content.index("{") : content.rindex("}") + 1])["client"]
    return f"ל-{client} דמי הניהול ב-{ALIAS_RE.findall(content)[0]} הם 0.22% מהצבירה."


def all_rows(owner, table):
    return [dict(r) for r in owner.execute(text(f"SELECT * FROM analytics.{table} ORDER BY id")).mappings()]


def test_ui_gets_names_and_the_database_keeps_only_tokens(world, owner):
    a1 = world[0]
    service = ChatService(LLMGateway(client=FakeAnthropic(fees_answer)))
    run = service.start(AGENT_A1, "מה דמי הניהול של אביגיל סינתטי?", client_token=a1.token)
    shown = "".join(run.stream())

    # What the browser gets: the name and a real policy number.
    assert shown.startswith("ל-אביגיל סינתטי דמי הניהול ב-")
    assert any(f"{p.company} {p.number}" in shown for p in a1.policies)
    assert "client_" not in shown and "policy_" not in shown

    # What is stored: tokens only.
    (conversation,) = all_rows(owner, "conversations")
    assert str(conversation["id"]) == run.conversation_id
    assert (conversation["scope"], conversation["client_token"]) == ("client", a1.token)
    question, answer = all_rows(owner, "messages")
    assert (question["role"], answer["role"]) == ("user", "assistant")
    assert question["content"] == f"מה דמי הניהול של {a1.token}?"
    assert answer["content"].startswith(f"ל-{a1.token} דמי הניהול ב-policy_")
    stored = json.dumps(all_rows(owner, "messages") + all_rows(owner, "conversations")
                        + all_rows(owner, "audit_log"), ensure_ascii=False, default=str)
    i = a1.identity
    for secret in [i.first_name, i.last_name, i.id_number, i.phone, i.email, *(p.number for p in a1.policies)]:
        assert secret not in stored

    # Reading the conversation back re-identifies it again, for its owner only.
    display = service.conversation_for_display(AGENT_A1, run.conversation_id)
    assert display[0] == {"role": "user", "content": "מה דמי הניהול של אביגיל סינתטי?"}
    assert display[1]["content"] == shown
    for other in (AGENT_A2, ADMIN_A, ADMIN_B):
        with pytest.raises(ChatNotFound):
            service.conversation_for_display(other, run.conversation_id)


def test_follow_up_question_carries_tokenized_history(world):
    a1 = world[0]
    fake = FakeAnthropic([fees_answer, "היתרה שם היא 412,346.67 ₪."])
    service = ChatService(LLMGateway(client=fake))
    run = service.start(AGENT_A1, FEES, client_token=a1.token)
    list(run.stream())
    again = service.start(AGENT_A1, "ומה היתרה שם?", conversation_id=run.conversation_id)
    assert again.conversation_id == run.conversation_id
    assert "".join(again.stream()) == "היתרה שם היא 412,346.67 ₪."
    messages = fake.requests[1]["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assert messages[0]["content"].endswith(FEES)
    assert a1.token in messages[1]["content"] and "אביגיל" not in json.dumps(messages, ensure_ascii=False)
    assert len(service.conversation_for_display(AGENT_A1, run.conversation_id)) == 4


def test_all_clients_conversation(world, owner):
    a1, a2, _ = world
    fake = FakeAnthropic(
        [[{"name": "filter_clients", "input": {}}],
         lambda request: "הלקוחה: " + json.loads(tool_results(request)[0]["content"])["clients"][0]["client"] + "."]
    )
    service = ChatService(LLMGateway(client=fake))
    run = service.start(AGENT_A1, "למי היתרה הגבוהה ביותר?", scope="all")
    assert "".join(run.stream()) == "הלקוחה: אביגיל סינתטי."
    (conversation,) = all_rows(owner, "conversations")
    assert (conversation["scope"], conversation["client_token"]) == ("all", None)
    assert all_rows(owner, "messages")[1]["content"] == f"הלקוחה: {a1.token}."
    (audit,) = all_rows(owner, "audit_log")
    assert audit["action"] == "chat.ask" and audit["user_id"] == "agent-a1"
    assert audit["detail"]["clients"] == [a1.token] and audit["detail"]["tools"] == ["filter_clients"]


def test_chat_cannot_reach_another_agents_or_agencys_client(world, owner):
    a1, a2, b1 = world
    fake = FakeAnthropic()
    service = ChatService(LLMGateway(client=fake))
    for principal, target in [(AGENT_A1, a2), (AGENT_A1, b1), (ADMIN_B, a1), (AGENT_A2, a1)]:
        with pytest.raises(ChatNotFound):
            service.start(principal, FEES, client_token=target.token)
    with pytest.raises(ChatNotFound):
        service.start(AGENT_A1, FEES, client_token=None)
    assert fake.requests == [] and all_rows(owner, "conversations") == []

    # Nor continue someone else's conversation.
    run = service.start(AGENT_A1, FEES, client_token=a1.token)
    list(run.stream())
    for other in (AGENT_A2, ADMIN_A, ADMIN_B):
        with pytest.raises(ChatNotFound):
            service.start(other, "ומה עוד?", conversation_id=run.conversation_id)
    with pytest.raises(ChatNotFound):
        service.start(AGENT_A1, "ומה עוד?", conversation_id="not-a-uuid")
    assert len(fake.requests) == 1


def test_blocked_question_is_audited_and_nothing_is_stored(world, owner):
    a1 = world[0]
    fake = FakeAnthropic()
    service = ChatService(LLMGateway(client=fake))
    with pytest.raises(QuestionBlocked):
        service.start(AGENT_A1, f"מה היתרה של {a1.identity.id_number}?", client_token=a1.token)
    with pytest.raises(NameConfirmationRequired):
        service.start(AGENT_A1, "מה כדאי לבן שלה יונתן?", client_token=a1.token)
    with pytest.raises(QuestionTooLong):
        service.start(AGENT_A1, "א" * 2001, client_token=a1.token)
    assert fake.requests == []
    assert all_rows(owner, "messages") == [] and all_rows(owner, "conversations") == []
    (audit,) = all_rows(owner, "audit_log")
    assert audit["action"] == "chat.blocked" and audit["detail"]["reason"] == "israeli_id"
    assert a1.identity.id_number not in json.dumps(audit, default=str)


def test_answer_blocked_mid_stream_is_not_stored(world, owner):
    a1 = world[0]
    leak = "מילים " * 30 + a1.identity.phone + " סוף " * 30
    service = ChatService(LLMGateway(client=FakeAnthropic(leak)))
    run = service.start(AGENT_A1, FEES, client_token=a1.token)
    with pytest.raises(DlpBlocked):
        list(run.stream())
    assert all_rows(owner, "messages") == []
    (audit,) = all_rows(owner, "audit_log")
    assert audit["detail"]["status"] == "dlp_response"

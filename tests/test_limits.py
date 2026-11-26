from __future__ import annotations

import logging

import pytest
from sqlalchemy import text

from app.chat import limits
from app.chat.limits import ChatDisabled, RateLimited, SpendLimitReached
from app.chat.service import ChatService
from app.llm_gateway.gateway import LLMGateway
from app.retention import purge_old_conversations
from tests.conftest import ADMIN_A, ADMIN_B, AGENT_A1, AGENT_A2
from tests.factories import identity, seed_client
from tests.fake_anthropic import FakeAnthropic

FEES = "מה דמי הניהול בכל המוצרים?"


@pytest.fixture
def clients():
    return (seed_client(AGENT_A1, identity(1, "אביגיל", "סינתטי"), n=1),
            seed_client(ADMIN_B, identity(4, "תמר", "מדומה"), n=4))


def configure(owner_engine, agency, **values):
    columns = {"chatbot_enabled": True, "rate_limit_per_minute": 30, "daily_spend_limit_usd": 50} | values
    with owner_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO analytics.agency_settings VALUES (:a, :chatbot_enabled,"
                " :rate_limit_per_minute, :daily_spend_limit_usd)"
            ),
            {"a": agency} | columns,
        )


def ask(fake, principal, client):
    run = ChatService(LLMGateway(client=fake)).start(principal, FEES, client_token=client.token)
    return "".join(run.stream())


def test_feature_flag_turns_the_chatbot_off_for_one_agency_only(clients, owner_engine):
    a1, b1 = clients
    configure(owner_engine, "agency-a", chatbot_enabled=False)
    fake = FakeAnthropic()
    with pytest.raises(ChatDisabled):
        ask(fake, AGENT_A1, a1)
    with pytest.raises(ChatDisabled):
        ChatService(LLMGateway(client=fake)).start(ADMIN_A, FEES, scope="all")
    assert fake.requests == []
    assert ask(fake, ADMIN_B, b1) and len(fake.requests) == 1


def test_rate_limit_is_per_agency(clients, owner_engine):
    a1, b1 = clients
    configure(owner_engine, "agency-a", rate_limit_per_minute=3)
    fake = FakeAnthropic()
    for _ in range(3):
        ask(fake, AGENT_A1, a1)
    with pytest.raises(RateLimited):
        ask(fake, AGENT_A1, a1)
    with pytest.raises(RateLimited):  # a colleague shares the agency's limit
        limits.check_and_count(AGENT_A2)
    assert len(fake.requests) == 3
    ask(fake, ADMIN_B, b1)  # another agency is unaffected (default limit)
    # A new minute starts a new window.
    with owner_engine.begin() as conn:
        conn.execute(text("UPDATE analytics.rate_windows SET window_start = window_start - interval '1 minute'"))
    ask(fake, AGENT_A1, a1)


def test_usage_is_counted_and_spend_limit_blocks_and_alerts_once(clients, owner_engine, caplog):
    a1, b1 = clients
    # Each fake call reports 321 input + 45 output tokens = $0.001092 at $2 / $10 per MTok.
    configure(owner_engine, "agency-a", daily_spend_limit_usd=0.01)
    fake = FakeAnthropic()
    with caplog.at_level(logging.ERROR, logger="formaly.alerts"):
        for _ in range(9):
            ask(fake, AGENT_A1, a1)
        assert "daily_spend_limit_reached" not in caplog.text
        ask(fake, AGENT_A1, a1)  # the 10th call crosses $0.01
        assert caplog.text.count("daily_spend_limit_reached") == 1
        with pytest.raises(SpendLimitReached):
            ask(fake, AGENT_A1, a1)
        with pytest.raises(SpendLimitReached):
            limits.check_and_count(ADMIN_A)
        assert caplog.text.count("daily_spend_limit_reached") == 1
    assert len(fake.requests) == 10
    with owner_engine.begin() as conn:
        row = conn.execute(text("SELECT * FROM analytics.usage_counters WHERE agency_id = 'agency-a'")).one()
    assert (row.requests, row.input_tokens, row.output_tokens, row.cost_micro_usd) == (10, 3210, 450, 10920)
    ask(fake, ADMIN_B, b1)  # other agencies keep working


def test_conversations_older_than_retention_are_deleted(clients, owner_engine):
    a1, _ = clients
    service = ChatService(LLMGateway(client=FakeAnthropic()))
    old = service.start(AGENT_A1, FEES, client_token=a1.token)
    list(old.stream())
    recent = service.start(AGENT_A1, FEES, client_token=a1.token)
    list(recent.stream())
    with owner_engine.begin() as conn:
        for table, key in (("conversations", "id"), ("messages", "conversation_id")):
            conn.execute(
                text(f"UPDATE analytics.{table} SET created_at = now() - interval '91 days' WHERE {key} = :c"),
                {"c": old.conversation_id},
            )
    assert purge_old_conversations(owner_engine) == 1
    with owner_engine.begin() as conn:
        assert conn.execute(text("SELECT count(*) FROM analytics.conversations")).scalar() == 1
        assert conn.execute(text("SELECT count(*) FROM analytics.messages")).scalar() == 2
        assert conn.execute(text("SELECT count(*) FROM analytics.audit_log")).scalar() == 2  # audit is kept

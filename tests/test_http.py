"""The HTTP layer end to end, with the fake API client behind it."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app.auth import make_dev_token
from app.chat.service import ChatService
from app.llm_gateway.gateway import LLMGateway
from app.main import app, get_chat_service
from app.settings import get_settings
from tests.conftest import ADMIN_A, ADMIN_B, AGENT_A1, AGENT_A2
from tests.factories import identity, seed_client
from tests.fake_anthropic import FakeAnthropic
from tests.test_chat_service import fees_answer

http = TestClient(app)
FEES = "מה דמי הניהול בכל המוצרים?"


def auth(principal) -> dict:
    return {"Authorization": f"Bearer {make_dev_token(principal, get_settings())}"}


@pytest.fixture
def fake():
    fake = FakeAnthropic(fees_answer)
    app.dependency_overrides[get_chat_service] = lambda: ChatService(LLMGateway(client=fake))
    yield fake
    app.dependency_overrides.clear()


@pytest.fixture
def world():
    return (seed_client(AGENT_A1, identity(1, "אביגיל", "סינתטי"), n=1, age=43),
            seed_client(AGENT_A2, identity(3, "נועה", "בדיוני"), n=3, age=31),
            seed_client(ADMIN_B, identity(4, "תמר", "מדומה"), n=4, age=47))


def events(response) -> list[tuple[str, dict]]:
    out = []
    for block in response.text.strip().split("\n\n"):
        event, data = block.split("\n")
        out.append((event.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return out


def post_chat(principal, **body):
    return http.post("/api/chat", headers=auth(principal), json=body)


def test_page_and_static_files_are_served_with_a_strict_csp():
    page = http.get("/")
    assert page.status_code == 200 and 'dir="rtl"' in page.text and 'lang="he"' in page.text
    assert "אין להקליד שמות או מספרי זהות" in page.text
    assert page.headers["content-security-policy"].startswith("default-src 'self'")
    assert "http://" not in page.text and "https://" not in page.text  # no third-party requests
    assert http.get("/static/app.js").status_code == 200
    css = http.get("/static/app.css").text
    assert "Heebo" in css and "https://" not in css
    assert http.get("/static/fonts/heebo-hebrew.woff2").status_code == 200
    assert "נוצר על ידי AI" in http.get("/static/app.js").text


def test_every_api_route_requires_a_token():
    for path in ["/api/me", "/api/clients", "/api/portfolio", "/api/clients/client_x/data",
                 "/api/conversations/x", "/api/admin/audit"]:
        assert http.get(path).status_code == 401
    assert http.post("/api/chat", json={"question": "x"}).status_code == 401


def test_chat_streams_names_to_the_browser(world, fake):
    a1 = world[0]
    response = post_chat(AGENT_A1, question=FEES, client_token=a1.token)
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/event-stream")
    stream = events(response)
    assert stream[0][0] == "meta" and stream[-1] == ("done", {})
    shown = "".join(data["text"] for event, data in stream if event == "delta")
    assert shown.startswith("ל-אביגיל סינתטי דמי הניהול ב-") and "client_" not in shown
    assert "אביגיל" not in json.dumps(fake.requests, ensure_ascii=False)

    conversation_id = stream[0][1]["conversation_id"]
    history = http.get(f"/api/conversations/{conversation_id}", headers=auth(AGENT_A1)).json()
    assert [m["role"] for m in history] == ["user", "assistant"] and history[1]["content"] == shown
    assert http.get(f"/api/conversations/{conversation_id}", headers=auth(ADMIN_A)).status_code == 404


def test_refusals_are_json_with_a_category_and_no_value(world, fake):
    a1, a2, b1 = world
    blocked = post_chat(AGENT_A1, question=f"מה היתרה של {a1.identity.id_number}?", client_token=a1.token)
    assert blocked.status_code == 422
    assert blocked.json() == {"error": "question_blocked", "reason": "israeli_id"}
    confirm = post_chat(AGENT_A1, question="מה כדאי לבן שלה יונתן?", client_token=a1.token)
    assert (confirm.status_code, confirm.json()) == (409, {"error": "name_confirmation"})
    assert post_chat(AGENT_A1, question="מה כדאי לבן שלה יונתן?", client_token=a1.token,
                     confirm_name=True).status_code == 200
    # Agency and agent isolation through the API.
    for principal, target in [(AGENT_A1, a2), (AGENT_A1, b1), (ADMIN_B, a1)]:
        assert post_chat(principal, question=FEES, client_token=target.token).status_code == 404
    assert post_chat(AGENT_A1, question=FEES).status_code == 404  # no client selected
    assert len(fake.requests) == 1


def test_answer_blocked_mid_stream_ends_with_a_generic_error_event(world):
    a1 = world[0]
    leak = FakeAnthropic("מילים " * 30 + a1.identity.id_number + " סוף " * 30)
    app.dependency_overrides[get_chat_service] = lambda: ChatService(LLMGateway(client=leak))
    try:
        stream = events(post_chat(AGENT_A1, question=FEES, client_token=a1.token))
    finally:
        app.dependency_overrides.clear()
    assert stream[-1] == ("error", {"code": "blocked"})
    assert a1.identity.id_number not in json.dumps(stream, ensure_ascii=False)


def test_data_panel_shows_exact_values_only_to_those_allowed(world):
    a1, a2, b1 = world
    data = http.get(f"/api/clients/{a1.token}/data", headers=auth(AGENT_A1)).json()
    assert data["name"] == "אביגיל סינתטי" and data["age"] == 43
    pension = next(p for p in data["policies"] if p["product_type"] == "קרן פנסיה")
    assert pension["balance"] == 412346.67 and pension["policy_number"] == a1.policies[0].number
    assert "policy" not in pension
    for principal in (AGENT_A2, ADMIN_B):
        assert http.get(f"/api/clients/{a1.token}/data", headers=auth(principal)).status_code == 404

    names = lambda principal: {r["name"] for r in http.get("/api/portfolio", headers=auth(principal)).json()}  # noqa: E731
    assert names(AGENT_A1) == {"אביגיל סינתטי"}
    assert names(ADMIN_A) == {"אביגיל סינתטי", "נועה בדיוני"}
    assert names(ADMIN_B) == {"תמר מדומה"}
    row = http.get("/api/portfolio", headers=auth(AGENT_A1)).json()[0]
    assert row["total_balance"] == 761114.1 and row["policies"] == 3


def test_audit_log_is_for_agency_admins_and_shows_who_asked_about_whom(world, fake):
    a1 = world[0]
    post_chat(AGENT_A1, question=FEES, client_token=a1.token)
    assert http.get("/api/admin/audit", headers=auth(AGENT_A1)).status_code == 403
    (entry,) = http.get("/api/admin/audit", headers=auth(ADMIN_A)).json()
    assert entry["user_id"] == "agent-a1" and entry["action"] == "chat.ask"
    assert entry["client_token"] == a1.token and entry["client_name"] == "אביגיל סינתטי"
    assert entry["at"] and entry["detail"]["status"] == "ok"
    assert http.get("/api/admin/audit", headers=auth(ADMIN_B)).json() == []

from fastapi.testclient import TestClient

from app.auth import make_dev_token
from app.main import app
from app.settings import get_settings
from tests.conftest import AGENT_A1

client = TestClient(app)


def test_health():
    assert client.get("/healthz").json() == {"status": "ok"}


def test_me_requires_a_valid_token():
    assert client.get("/api/me").status_code == 401
    assert client.get("/api/me", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_me_returns_the_principal_from_the_token():
    token = make_dev_token(AGENT_A1, get_settings())
    body = client.get("/api/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert body == {"user_id": "agent-a1", "agency_id": "agency-a", "role": "agent"}

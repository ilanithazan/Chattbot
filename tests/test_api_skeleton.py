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


def _get_clients(principal):
    token = make_dev_token(principal, get_settings())
    return client.get("/api/clients", headers={"Authorization": f"Bearer {token}"}).json()


def test_client_list_is_scoped_by_role_and_agency():
    from tests.conftest import ADMIN_A, ADMIN_B, AGENT_A2
    from tests.factories import identity, seed_client

    mine = seed_client(AGENT_A1, identity(1, "אביגיל", "סינתטי"), n=1)
    other = seed_client(AGENT_A2, identity(2, "נועה", "בדיוני"), n=2)

    assert _get_clients(AGENT_A1) == [{"client_token": mine.token, "name": "אביגיל סינתטי"}]
    assert {c["name"] for c in _get_clients(ADMIN_A)} == {"אביגיל סינתטי", "נועה בדיוני"}
    assert {c["client_token"] for c in _get_clients(AGENT_A2)} == {other.token}
    assert _get_clients(ADMIN_B) == []

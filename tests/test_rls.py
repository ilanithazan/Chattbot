"""Isolation is enforced by Postgres, not by application filters.
These tests seed rows as the schema owner, then read through each runtime role."""
from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.db import Zone, connect
from tests.conftest import ADMIN_A, ADMIN_B, AGENT_A1, AGENT_A2, AGENT_B1


def seed_client(conn, agency: str, token: str, agents: list[str]) -> None:
    conn.execute(
        text("INSERT INTO analytics.client_profile (client_token, agency_id, age) VALUES (:t, :a, 40)"),
        {"t": token, "a": agency},
    )
    conn.execute(
        text(
            "INSERT INTO analytics.policies (policy_token, client_token, agency_id, product_type,"
            " managing_company, balance) VALUES (:p, :t, :a, 'pension', 'company-x', 1000)"
        ),
        {"p": f"policy_{token}", "t": token, "a": agency},
    )
    conn.execute(
        text(
            "INSERT INTO analytics.coverages (policy_token, client_token, agency_id, coverage_type, amount)"
            " VALUES (:p, :t, :a, 'death', 500)"
        ),
        {"p": f"policy_{token}", "t": token, "a": agency},
    )
    conn.execute(
        text(
            "INSERT INTO vault.client_identity (client_token, agency_id, id_number_enc, id_lookup_hmac)"
            " VALUES (:t, :a, :b, :b)"
        ),
        {"t": token, "a": agency, "b": token.encode()},
    )
    conn.execute(
        text(
            "INSERT INTO vault.policy_identity (policy_token, agency_id, client_token, managing_company,"
            " policy_number_enc, policy_lookup_hmac) VALUES (:p, :a, :t, 'company-x', :b, :b)"
        ),
        {"p": f"policy_{token}", "t": token, "a": agency, "b": token.encode()},
    )
    for agent in agents:
        conn.execute(
            text("INSERT INTO analytics.client_assignment VALUES (:t, :u, :a)"),
            {"t": token, "u": agent, "a": agency},
        )


@pytest.fixture
def seeded(owner):
    seed_client(owner, "agency-a", "client_a1", ["agent-a1"])
    seed_client(owner, "agency-a", "client_a2", ["agent-a2"])
    seed_client(owner, "agency-a", "client_a3", [])
    seed_client(owner, "agency-b", "client_b1", ["agent-b1"])
    owner.commit()


def tokens(zone, principal, table) -> set[str]:
    with connect(zone, principal) as conn:
        return set(conn.execute(text(f"SELECT client_token FROM {table}")).scalars())


CLIENT_TABLES = ["analytics.client_profile", "analytics.policies", "analytics.coverages"]


@pytest.mark.parametrize("table", CLIENT_TABLES)
def test_agent_sees_only_assigned_clients(seeded, table):
    assert tokens(Zone.APP, AGENT_A1, table) == {"client_a1"}
    assert tokens(Zone.APP, AGENT_A2, table) == {"client_a2"}


@pytest.mark.parametrize("table", CLIENT_TABLES)
def test_admin_sees_whole_agency_and_nothing_else(seeded, table):
    assert tokens(Zone.APP, ADMIN_A, table) == {"client_a1", "client_a2", "client_a3"}
    assert tokens(Zone.APP, ADMIN_B, table) == {"client_b1"}


@pytest.mark.parametrize("table", CLIENT_TABLES)
def test_other_agency_is_invisible_even_when_asked_by_token(seeded, table):
    with connect(Zone.APP, ADMIN_B) as conn:
        rows = conn.execute(
            text(f"SELECT 1 FROM {table} WHERE client_token = 'client_a1'")
        ).all()
    assert rows == []
    assert tokens(Zone.APP, AGENT_B1, table) == {"client_b1"}


def test_no_request_context_means_no_rows(seeded, owner_engine):
    from app.db import _engine

    with _engine(Zone.APP).begin() as conn:
        for table in CLIENT_TABLES:
            assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar() == 0


def test_unknown_role_sees_nothing(seeded):
    from app.db import _engine

    with _engine(Zone.APP).begin() as conn:
        conn.execute(
            text(
                "SELECT set_config('app.agency_id','agency-a',true),"
                " set_config('app.user_id','agent-a1',true), set_config('app.role','superuser',true)"
            )
        )
        assert conn.execute(text("SELECT count(*) FROM analytics.policies")).scalar() == 0


@pytest.mark.parametrize("table", ["vault.client_identity", "vault.policy_identity"])
def test_app_role_cannot_touch_the_vault(seeded, table):
    with pytest.raises(DBAPIError, match="permission denied"):
        with connect(Zone.APP, ADMIN_A) as conn:
            conn.execute(text(f"SELECT * FROM {table}")).all()


def test_app_role_cannot_write_client_data(seeded):
    with pytest.raises(DBAPIError, match="permission denied"):
        with connect(Zone.APP, ADMIN_A) as conn:
            conn.execute(text("UPDATE analytics.policies SET balance = 0"))


@pytest.mark.parametrize("table", ["vault.client_identity", "vault.policy_identity"])
def test_reidentification_follows_the_same_visibility(seeded, table):
    assert tokens(Zone.REID, AGENT_A1, table) == {"client_a1"}
    assert tokens(Zone.REID, ADMIN_A, table) == {"client_a1", "client_a2", "client_a3"}
    assert tokens(Zone.REID, ADMIN_B, table) == {"client_b1"}


def test_dlp_role_reads_whole_agency_but_never_another(seeded):
    assert tokens(Zone.DLP, AGENT_A1, "vault.client_identity") == {
        "client_a1",
        "client_a2",
        "client_a3",
    }
    assert tokens(Zone.DLP, AGENT_B1, "vault.client_identity") == {"client_b1"}


def test_dlp_role_cannot_read_lookup_hmac_or_dob(seeded):
    for column in ["id_lookup_hmac", "date_of_birth_enc"]:
        with pytest.raises(DBAPIError, match="permission denied"):
            with connect(Zone.DLP, ADMIN_A) as conn:
                conn.execute(text(f"SELECT {column} FROM vault.client_identity")).all()


def test_import_role_is_confined_to_its_agency(seeded):
    assert tokens(Zone.IMPORT, AGENT_A1, "vault.client_identity") == {
        "client_a1",
        "client_a2",
        "client_a3",
    }
    with pytest.raises(DBAPIError, match="row-level security"):
        with connect(Zone.IMPORT, AGENT_A1) as conn:
            conn.execute(
                text(
                    "INSERT INTO analytics.client_profile (client_token, agency_id)"
                    " VALUES ('client_x', 'agency-b')"
                )
            )
    with connect(Zone.IMPORT, AGENT_A1) as conn:
        changed = conn.execute(
            text("UPDATE analytics.policies SET balance = 0 WHERE client_token = 'client_b1'")
        ).rowcount
    assert changed == 0


def test_only_admin_can_reassign_and_only_inside_own_agency(seeded):
    insert = text("INSERT INTO analytics.client_assignment VALUES (:t, :u, :a)")
    with pytest.raises(DBAPIError, match="row-level security"):
        with connect(Zone.APP, AGENT_A1) as conn:
            conn.execute(insert, {"t": "client_a2", "u": "agent-a1", "a": "agency-a"})
    with pytest.raises(DBAPIError, match="row-level security"):
        with connect(Zone.APP, ADMIN_B) as conn:
            conn.execute(insert, {"t": "client_a2", "u": "agent-b1", "a": "agency-a"})

    with connect(Zone.APP, ADMIN_A) as conn:
        conn.execute(insert, {"t": "client_a2", "u": "agent-a1", "a": "agency-a"})
    assert tokens(Zone.APP, AGENT_A1, "analytics.policies") == {"client_a1", "client_a2"}

    with connect(Zone.APP, AGENT_A1) as conn:
        deleted = conn.execute(text("DELETE FROM analytics.client_assignment")).rowcount
    assert deleted == 0
    with connect(Zone.APP, ADMIN_A) as conn:
        conn.execute(
            text(
                "DELETE FROM analytics.client_assignment"
                " WHERE client_token = 'client_a2' AND agent_user_id = 'agent-a1'"
            )
        )
    assert tokens(Zone.APP, AGENT_A1, "analytics.policies") == {"client_a1"}


def test_agent_sees_only_own_assignment_rows(seeded):
    with connect(Zone.APP, AGENT_A1) as conn:
        rows = conn.execute(text("SELECT agent_user_id FROM analytics.client_assignment")).scalars().all()
    assert rows == ["agent-a1"]


def test_conversations_are_private_to_their_user(seeded):
    new = text(
        "INSERT INTO analytics.conversations (agency_id, user_id, scope, client_token)"
        " VALUES (:a, :u, 'client', 'client_a1') RETURNING id"
    )
    with connect(Zone.APP, AGENT_A1) as conn:
        cid = conn.execute(new, {"a": "agency-a", "u": "agent-a1"}).scalar()
        conn.execute(
            text(
                "INSERT INTO analytics.messages (conversation_id, agency_id, user_id, role, content)"
                " VALUES (:c, 'agency-a', 'agent-a1', 'user', 'q')"
            ),
            {"c": cid},
        )
    for other in (AGENT_A2, ADMIN_A, ADMIN_B):
        with connect(Zone.APP, other) as conn:
            assert conn.execute(text("SELECT count(*) FROM analytics.conversations")).scalar() == 0
            assert conn.execute(text("SELECT count(*) FROM analytics.messages")).scalar() == 0
    with pytest.raises(DBAPIError, match="row-level security"):
        with connect(Zone.APP, AGENT_A2) as conn:
            conn.execute(new, {"a": "agency-a", "u": "agent-a1"})


def test_audit_log_write_own_read_admin_only(seeded):
    insert = text(
        "INSERT INTO analytics.audit_log (agency_id, user_id, action, client_token)"
        " VALUES (:a, :u, 'chat.ask', 'client_a1')"
    )
    with connect(Zone.APP, AGENT_A1) as conn:
        conn.execute(insert, {"a": "agency-a", "u": "agent-a1"})
    with pytest.raises(DBAPIError, match="row-level security"):
        with connect(Zone.APP, AGENT_A1) as conn:
            conn.execute(insert, {"a": "agency-a", "u": "someone-else"})
    count = text("SELECT count(*) FROM analytics.audit_log")
    with connect(Zone.APP, AGENT_A1) as conn:
        assert conn.execute(count).scalar() == 0
    with connect(Zone.APP, ADMIN_A) as conn:
        assert conn.execute(count).scalar() == 1
    with connect(Zone.APP, ADMIN_B) as conn:
        assert conn.execute(count).scalar() == 0


def test_dlp_and_reid_roles_are_read_only(seeded):
    for zone in (Zone.DLP, Zone.REID):
        for statement in (
            "UPDATE vault.client_identity SET agency_id = 'agency-b'",
            "DELETE FROM vault.policy_identity",
            "INSERT INTO vault.client_identity (client_token, agency_id, id_number_enc, id_lookup_hmac)"
            " VALUES ('client_z', 'agency-a', '', '')",
        ):
            with pytest.raises(DBAPIError, match="permission denied"):
                with connect(zone, ADMIN_A) as conn:
                    conn.execute(text(statement))

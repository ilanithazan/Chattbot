"""Test setup. Needs a local Postgres prepared with scripts/dev_db.sh.
All data here is synthetic; no real client file is ever used in tests."""
from __future__ import annotations

import base64
import os

_DB = os.environ.get("TEST_DATABASE", "localhost:5432/formaly_test")
for _name, _role in [
    ("MIGRATE", "formaly_owner"),
    ("APP", "formaly_app"),
    ("IMPORT", "formaly_import"),
    ("REID", "formaly_reid"),
    ("DLP", "formaly_dlp"),
]:
    os.environ[f"DATABASE_URL_{_name}"] = f"postgresql+psycopg://{_role}:dev@{_DB}"
os.environ["APP_ENV"] = "test"
os.environ["JWT_SECRET"] = "test-secret-not-used-anywhere-else-0123456789"
os.environ["VAULT_ENCRYPTION_KEY"] = base64.b64encode(b"E" * 32).decode()
os.environ["VAULT_HMAC_KEY"] = base64.b64encode(b"H" * 32).decode()
os.environ.pop("ANTHROPIC_API_KEY", None)  # tests never call the real API
os.environ.pop("ALERT_WEBHOOK_URL", None)

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

from app.auth import Principal, Role  # noqa: E402
from app.db import dispose_engines  # noqa: E402
from app.settings import ROOT, get_settings  # noqa: E402

TABLES = [
    "analytics.messages",
    "analytics.conversations",
    "analytics.audit_log",
    "analytics.usage_counters",
    "analytics.agency_settings",
    "analytics.rate_windows",
    "analytics.distributor_map",
    "analytics.import_runs",
    "analytics.coverages",
    "analytics.policies",
    "analytics.client_assignment",
    "analytics.client_profile",
    "vault.policy_identity",
    "vault.client_identity",
]

ADMIN_A = Principal("admin-a", "agency-a", Role.AGENCY_ADMIN)
AGENT_A1 = Principal("agent-a1", "agency-a", Role.AGENT)
AGENT_A2 = Principal("agent-a2", "agency-a", Role.AGENT)
ADMIN_B = Principal("admin-b", "agency-b", Role.AGENCY_ADMIN)
AGENT_B1 = Principal("agent-b1", "agency-b", Role.AGENT)


@pytest.fixture(scope="session")
def owner_engine():
    """Schema owner: runs migrations and seeds data. Bypasses RLS."""
    engine = create_engine(get_settings().db_url_migrate)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS vault CASCADE"))
        conn.execute(text("DROP SCHEMA IF EXISTS analytics CASCADE"))
        conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    yield engine
    dispose_engines()
    engine.dispose()


@pytest.fixture(autouse=True)
def clean_db(owner_engine):
    yield
    with owner_engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {', '.join(TABLES)} RESTART IDENTITY CASCADE"))


@pytest.fixture
def owner(owner_engine):
    with owner_engine.begin() as conn:
        yield conn

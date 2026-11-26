"""Local demo server. DEV ONLY: throwaway keys, synthetic clients, and (unless
ANTHROPIC_API_KEY is set) a scripted stand-in for the model so the screen can
be tried without an API key.

    sudo -u postgres scripts/dev_db.sh      # once
    python scripts/dev_server.py            # then open http://127.0.0.1:8000/dev/login

The stand-in goes through the real gateway: same DLP, same tools, same
re-identification. Only the model's wording is canned."""
from __future__ import annotations

import base64
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DB = os.environ.get("DEV_DATABASE", "localhost:5432/formaly_dev")
for name, role in [("MIGRATE", "formaly_owner"), ("APP", "formaly_app"), ("IMPORT", "formaly_import"),
                   ("REID", "formaly_reid"), ("DLP", "formaly_dlp")]:
    os.environ.setdefault(f"DATABASE_URL_{name}", f"postgresql+psycopg://{role}:dev@{DB}")
os.environ.setdefault("APP_ENV", "dev")
os.environ.setdefault("JWT_SECRET", "dev-only-secret-do-not-use-anywhere-else")
os.environ.setdefault("VAULT_ENCRYPTION_KEY", base64.b64encode(b"dev-only-encryption-key-32bytes!").decode())
os.environ.setdefault("VAULT_HMAC_KEY", base64.b64encode(b"dev-only-hmac-key-32-bytes-long!").decode())

import uvicorn  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.responses import HTMLResponse  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

from app.auth import Principal, Role, make_dev_token  # noqa: E402
from app.chat.service import ChatService  # noqa: E402
from app.llm_gateway.gateway import LLMGateway  # noqa: E402
from app.main import app, get_chat_service  # noqa: E402
from app.settings import get_settings  # noqa: E402
from tests.factories import identity, seed_client  # noqa: E402
from tests.fake_anthropic import FakeAnthropic, tool_results  # noqa: E402

AGENT = Principal("demo-agent", "demo-agency", Role.AGENT)
ADMIN = Principal("demo-admin", "demo-agency", Role.AGENCY_ADMIN)
SYNTHETIC = [("אביגיל", "סינתטי", 43), ("נועה", "בדיוני", 31), ("תמר", "מדומה", 58),
             ("מיכל", "פיקטיבי", 47), ("שירה", "דמיוני", 36)]


def seed() -> None:
    engine = create_engine(get_settings().db_url_migrate)
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    with engine.begin() as conn:
        conn.execute(text(
            "TRUNCATE analytics.messages, analytics.conversations, analytics.audit_log,"
            " analytics.usage_counters, analytics.rate_windows, analytics.coverages, analytics.policies,"
            " analytics.client_assignment, analytics.client_profile, vault.policy_identity,"
            " vault.client_identity CASCADE"))
    for n, (first, last, age) in enumerate(SYNTHETIC, start=1):
        seed_client(AGENT, identity(n, first, last), n=n, age=age)
    with engine.begin() as conn:  # make the synthetic clients differ from one another
        conn.execute(text(
            "UPDATE analytics.policies p SET"
            " balance = round(balance * (0.55 + 0.23 * k.i), 2),"
            " accumulation_fee_pct = accumulation_fee_pct + 0.07 * ((k.i * 3) % 5),"
            " deposit_fee_pct = greatest(deposit_fee_pct - 0.25 * (k.i % 3), 0)"
            " FROM (SELECT client_token, row_number() OVER (ORDER BY client_token) AS i"
            "       FROM analytics.client_profile) k WHERE k.client_token = p.client_token"))
    engine.dispose()


def demo_model(request: dict):
    """Canned stand-in for the model. Sees exactly what the model would see."""
    messages = request["messages"]
    if "tools" in request:
        results = tool_results(request) if isinstance(messages[-1]["content"], list) else []
        if not results:
            return [{"name": "filter_clients",
                     "input": {"sort_by": "max_accumulation_fee_pct", "sort_order": "desc", "limit": 5}}]
        rows = json.loads(results[0]["content"])["clients"]
        lines = [f"{i}. {r['client']}: דמי ניהול מהצבירה עד {r['max_accumulation_fee_pct']}%, "
                 f"יתרה כוללת כ-{r['total_balance']:,} ₪, גיל {r['age_band']}"
                 for i, r in enumerate(rows, 1)]
        return ("הלקוחות עם דמי הניהול מהצבירה הגבוהים ביותר:\n" + "\n".join(lines)
                + "\n\nהסכומים מעוגלים לאלף ₪ הקרוב.")
    block = re.search(r"<client_data>\n(.*)\n</client_data>", messages[0]["content"], re.S)
    data = json.loads(block.group(1))
    fee = lambda value: "לא זמין" if value is None else f"{value}%"  # noqa: E731
    lines = [f"• {p['product_type']} ב{p['managing_company']} ({p['policy']}): "
             f"מההפקדה {fee(p['deposit_fee_pct'])}, מהצבירה {fee(p['accumulation_fee_pct'])}"
             for p in data["policies"]]
    known = [p for p in data["policies"] if p["accumulation_fee_pct"] is not None]
    answer = f"דמי הניהול של {data['client']} בכל המוצרים:\n" + "\n".join(lines)
    if known:
        top = max(known, key=lambda p: p["accumulation_fee_pct"])
        answer += f"\n\nדמי הניהול מהצבירה הגבוהים ביותר הם ב-{top['policy']} ({top['accumulation_fee_pct']}%)."
    return answer


@app.get("/dev/login")
def dev_login(role: str = "agent") -> HTMLResponse:
    token = make_dev_token(ADMIN if role == "admin" else AGENT, get_settings(), ttl_seconds=8 * 3600)
    return HTMLResponse(f'<meta http-equiv="refresh" content="0; url=/#token={token}">')


if __name__ == "__main__":
    seed()
    if not os.environ.get("ANTHROPIC_API_KEY"):
        demo = ChatService(LLMGateway(client=FakeAnthropic(demo_model, chunk_size=6)))
        app.dependency_overrides[get_chat_service] = lambda: demo
        print("No ANTHROPIC_API_KEY: answers come from the canned dev stand-in, not from Claude.")
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", "8000")), log_level="warning")

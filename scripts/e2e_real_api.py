"""End-to-end check against the real Claude API, on SYNTHETIC data only.

    python scripts/e2e_real_api.py            # needs ANTHROPIC_API_KEY (dev key)

Imports the synthetic fixtures into the dev database, asks three single-client
and two multi-client questions through the real chat service and gateway, and
reports for each: the answer, tool rounds, tokens, cost and any DLP block.
Every request handed to the SDK is also recorded and compared with every
value in the vault (the same check as tests/test_no_identifier_leaves.py)."""
from __future__ import annotations

import base64
import copy
import json
import os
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

import anthropic  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

from app.auth import Principal, Role  # noqa: E402
from app.chat.service import ChatService  # noqa: E402
from app.dlp.scanner import DlpBlocked  # noqa: E402
from app.importer.service import import_files  # noqa: E402
from app.llm_gateway.gateway import GatewayError, LLMGateway, NameConfirmationRequired, QuestionBlocked  # noqa: E402
from app.settings import get_settings  # noqa: E402
from app.vault.reidentify import client_names  # noqa: E402
from tests.leakcheck import all_vault_values, leaks  # noqa: E402

AGENT = Principal("e2e-agent", "e2e-agency", Role.AGENT)
FIXTURES = ["mislaka/hevrotbituah_alon.xml", "mislaka/kupotgemel_gefen.xml",
            "mislaka/karnotpensiahadashot_brosh_erez.xml", "mislaka/karnotpensiavatikot_dekel.xml",
            "har_habituach/HbResults-synthetic.xlsx"]
SINGLE = ["מה דמי הניהול בכל המוצרים?", "אילו כיסויים ביטוחיים יש ומה הסכומים?", "מה סך החיסכון הצבור בכל המוצרים?"]
MULTI = ["לאילו לקוחות דמי הניהול מהצבירה הגבוהים ביותר?", "כמה כסף מנוהל בכל חברה מנהלת, ומה דמי הניהול הממוצעים בה?"]


class Recorder:
    """Wraps the real client; keeps a copy of every request exactly as sent."""

    def __init__(self, client) -> None:
        self._client, self.requests, self.messages = client, [], self

    def stream(self, **request):
        self.requests.append(copy.deepcopy(request))
        return self._client.messages.stream(**request)


HINTS = {
    401: "The API key was rejected. Copy the key again (the whole sk-ant-... value) and re-export it.",
    403: "The key is valid but not allowed to do this. Check the workspace and permissions of the key.",
    404: "The model name is not available to this key. Set LLM_MODEL to a model the key can use.",
    400: "The request was rejected. If the message mentions credit or billing, add credit in the Console.",
    429: "Rate or spend limit reached on the key. Wait a minute or check the limits in the Console.",
}


def check_key_and_model(client, model: str) -> dict | None:
    """One tiny request with no client data at all ("ping"), to tell a key or
    model problem apart from a problem in the chat flow. None when it works."""
    try:
        client.messages.create(model=model, max_tokens=16, messages=[{"role": "user", "content": "ping"}])
        return None
    except anthropic.APIStatusError as exc:
        return {"error_class": type(exc).__name__, "http_status": exc.status_code,
                "api_message": str(getattr(exc, "message", ""))[:300],
                "what_to_do": HINTS.get(exc.status_code, "See the message above.")}
    except anthropic.APIConnectionError as exc:
        return {"error_class": type(exc).__name__, "http_status": None,
                "what_to_do": "Could not reach api.anthropic.com. Check the internet connection, VPN or proxy."}


def main() -> int:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY is not set. Export the dev key and run again.", file=sys.stderr)
        return 2
    settings = get_settings()
    engine = create_engine(settings.db_url_migrate)
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    with engine.begin() as conn:
        conn.execute(text(
            "TRUNCATE analytics.messages, analytics.conversations, analytics.audit_log,"
            " analytics.usage_counters, analytics.rate_windows, analytics.import_runs,"
            " analytics.distributor_map, analytics.coverages, analytics.policies,"
            " analytics.client_assignment, analytics.client_profile, vault.policy_identity,"
            " vault.client_identity CASCADE"))
    fixtures = ROOT / "tests" / "fixtures"
    summary = import_files(AGENT, [(Path(f).name, (fixtures / f).read_bytes()) for f in FIXTURES])
    names = client_names(AGENT)
    target = next(token for token, name in names.items() if name == "דנה בדיקה")

    client = anthropic.Anthropic()
    preflight = check_key_and_model(client, settings.llm_model)
    if preflight is not None:
        print(json.dumps({"preflight_failed": preflight}, ensure_ascii=False, indent=2))
        return 3
    recorder = Recorder(client)
    service = ChatService(LLMGateway(client=recorder))
    report, start = [], 0
    for scope, question in [("client", q) for q in SINGLE] + [("all", q) for q in MULTI]:
        entry = {"mode": "single-client" if scope == "client" else "all-clients", "question": question}
        try:
            run = service.start(AGENT, question, scope=scope, client_token=target if scope == "client" else None)
            entry["answer"] = "".join(run.stream())
            result = run._prepared.result
            cost = (result.input_tokens * settings.price_input_per_mtok_usd
                    + result.output_tokens * settings.price_output_per_mtok_usd) / 1_000_000
            entry |= {"api_calls": result.api_calls, "tool_rounds": result.api_calls - 1,
                      "tools": result.tool_calls, "input_tokens": result.input_tokens,
                      "output_tokens": result.output_tokens, "cost_usd": round(cost, 5),
                      "stop_reason": result.stop_reason, "dlp_block": None}
        except (QuestionBlocked, NameConfirmationRequired) as exc:
            entry["dlp_block"] = f"question: {getattr(exc, 'reason', 'name_confirmation')}"
        except DlpBlocked as exc:
            entry["dlp_block"] = f"{exc.stage}: {', '.join(exc.reasons)}"
        except GatewayError as exc:
            entry["error"] = {"message": str(exc), "error_class": exc.error_class,
                              "http_status": exc.status_code, "api_error_type": exc.api_error_type}
        entry["requests_sent"] = len(recorder.requests) - start
        start = len(recorder.requests)
        report.append(entry)

    with engine.begin() as conn:
        found = leaks(recorder.requests, all_vault_values(conn))
    out = {
        "model": settings.llm_model, "effort": settings.llm_effort,
        "import": {k: v for k, v in summary.as_dict().items() if k != "files"},
        "selected_client": names[target],
        "questions": report,
        "requests_total": len(recorder.requests),
        "vault_values_found_in_requests": found,
        "total_cost_usd": round(sum(e.get("cost_usd", 0) for e in report), 5),
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 1 if found or any(e.get("dlp_block") or e.get("error") for e in report) else 0


if __name__ == "__main__":
    raise SystemExit(main())

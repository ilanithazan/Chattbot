"""HTTP layer. Browser-facing JSON here is the only place where names and
policy numbers appear; they come from the re-identification step and are
never stored, logged or sent to the LLM."""
from __future__ import annotations

import json
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.auth import Principal, Role, current_principal
from app.chat.data import load_client_chat_input, load_portfolio
from app.chat.limits import ChatDisabled, RateLimited, SpendLimitReached
from app.chat.service import ChatNotFound, ChatService, QuestionTooLong
from app.db import Zone, connect
from app.dlp.scanner import DlpBlocked
from app.llm_gateway.gateway import GatewayError, LLMGateway, NameConfirmationRequired, QuestionBlocked
from app.vault.reidentify import client_names, policy_numbers

WEB = Path(__file__).parent / "web"

app = FastAPI(title="Formaly pension chat", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=WEB / "static"), name="static")


@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@lru_cache
def get_chat_service() -> ChatService:
    return ChatService(LLMGateway())


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/")
def index() -> FileResponse:
    return FileResponse(WEB / "index.html")


@app.get("/api/me")
def me(principal: Principal = Depends(current_principal)) -> dict:
    return {
        "user_id": principal.user_id,
        "agency_id": principal.agency_id,
        "role": principal.role.value,
    }


@app.get("/api/clients")
def list_clients(principal: Principal = Depends(current_principal)) -> list[dict]:
    """The client picker. Tokens come from analytics (RLS decides which);
    names are attached for display by the re-identification step."""
    with connect(Zone.APP, principal) as conn:
        tokens = conn.execute(text("SELECT client_token FROM analytics.client_profile")).scalars().all()
    names = client_names(principal, tokens)
    return sorted(
        ({"client_token": t, "name": names.get(t, t)} for t in tokens), key=lambda c: c["name"]
    )


@app.get("/api/clients/{client_token}/data")
def client_data(client_token: str, principal: Principal = Depends(current_principal)) -> dict:
    """Data panel for one client: exact values from our database."""
    data = load_client_chat_input(principal, client_token)
    if data is None:
        raise HTTPException(404, "not found")
    numbers = policy_numbers(principal, [p.policy for p in data.policies])
    policies = []
    for p in data.policies:
        row = p.model_dump()
        row["policy_number"] = numbers.get(p.policy, ("", ""))[1]
        del row["policy"]
        policies.append(row)
    return {
        "name": client_names(principal, [client_token]).get(client_token, ""),
        "age": data.age,
        "policies": policies,
    }


@app.get("/api/portfolio")
def portfolio(principal: Principal = Depends(current_principal)) -> list[dict]:
    """Data panel for "all my clients": exact totals per client."""
    rows = load_portfolio(principal)
    names = client_names(principal, [r["client_token"] for r in rows])
    for r in rows:
        r["name"] = names.get(r["client_token"], r["client_token"])
    return sorted(rows, key=lambda r: -r["total_balance"])


@app.get("/api/conversations/{conversation_id}")
def conversation(
    conversation_id: str,
    principal: Principal = Depends(current_principal),
    service: ChatService = Depends(get_chat_service),
) -> list[dict]:
    try:
        return service.conversation_for_display(principal, conversation_id)
    except ChatNotFound:
        raise HTTPException(404, "not found") from None


@app.get("/api/admin/audit")
def audit(limit: int = 100, principal: Principal = Depends(current_principal)) -> list[dict]:
    """Who asked about which client, when. Agency admins only (also enforced by RLS)."""
    if principal.role is not Role.AGENCY_ADMIN:
        raise HTTPException(403, "forbidden")
    with connect(Zone.APP, principal) as conn:
        rows = conn.execute(
            text(
                "SELECT at, user_id, action, client_token, request_id, detail"
                " FROM analytics.audit_log ORDER BY at DESC LIMIT :n"
            ),
            {"n": max(1, min(limit, 500))},
        ).mappings().all()
    names = client_names(principal, [r["client_token"] for r in rows if r["client_token"]])
    return [
        dict(r) | {"at": r["at"].isoformat(), "client_name": names.get(r["client_token"])} for r in rows
    ]


class ChatRequest(BaseModel):
    question: str = Field(max_length=4000)
    scope: Literal["client", "all"] = "client"
    client_token: str | None = None
    conversation_id: str | None = None
    confirm_name: bool = False


def _refuse(status: int, code: str, **extra) -> JSONResponse:
    return JSONResponse({"error": code, **extra}, status_code=status)


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@app.post("/api/chat")
def chat(
    body: ChatRequest,
    principal: Principal = Depends(current_principal),
    service: ChatService = Depends(get_chat_service),
):
    """Refusals come back as JSON before any streaming. An accepted question
    streams Server-Sent Events: meta, delta..., then done or error."""
    try:
        run = service.start(
            principal,
            body.question,
            scope=body.scope,
            client_token=body.client_token,
            conversation_id=body.conversation_id,
            name_warning_confirmed=body.confirm_name,
        )
    except QuestionBlocked as exc:
        return _refuse(422, "question_blocked", reason=exc.reason)
    except NameConfirmationRequired:
        return _refuse(409, "name_confirmation")
    except DlpBlocked:
        return _refuse(422, "blocked")  # generic on purpose; the reason is in the log
    except ChatDisabled:
        return _refuse(403, "chat_disabled")
    except RateLimited:
        return _refuse(429, "rate_limited")
    except SpendLimitReached:
        return _refuse(429, "spend_limit")
    except ChatNotFound:
        return _refuse(404, "not_found")
    except QuestionTooLong:
        return _refuse(400, "question_too_long")

    def events() -> Iterator[str]:
        yield _sse("meta", {"conversation_id": run.conversation_id})
        try:
            for chunk in run.stream():
                yield _sse("delta", {"text": chunk})
            yield _sse("done", {})
        except DlpBlocked:
            yield _sse("error", {"code": "blocked"})
        except GatewayError:
            yield _sse("error", {"code": "llm_error"})

    return StreamingResponse(
        events(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
    )

"""HTTP layer. Browser-facing JSON here is the only place where names and
policy numbers appear; they come from the re-identification step and are
never stored, logged or sent to the LLM."""
from __future__ import annotations

import json
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from typing import Literal

from urllib.parse import unquote

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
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
from app.importer.service import MAX_FILE_BYTES, FileTooLarge, import_files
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


# -- file import -------------------------------------------------------------


@app.post("/api/import")
async def import_file(request: Request, principal: Principal = Depends(current_principal)):
    """One file per request, sent as the raw request body (not a multipart
    form: form parsers spool large uploads to a temporary file on disk, and a
    raw client file must never touch the disk). The body is read into memory
    with a hard size limit, imported, and dropped."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_FILE_BYTES:
        return _refuse(413, "file_too_large")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_FILE_BYTES:
            return _refuse(413, "file_too_large")
        chunks.append(chunk)
    if not size:
        return _refuse(400, "empty_file")
    filename = unquote(request.headers.get("x-filename", "file"))[:200]
    try:
        summary = await run_in_threadpool(import_files, principal, [(filename, b"".join(chunks))])
    except FileTooLarge:
        return _refuse(413, "file_too_large")
    return summary.as_dict()


# -- agency admin: assignments and distributor numbers ------------------------

AGENT_ID = Field(min_length=1, max_length=100, pattern=r"^[\w.@\-]+$")


def _admin(principal: Principal) -> Principal:
    if principal.role is not Role.AGENCY_ADMIN:
        raise HTTPException(403, "forbidden")
    return principal


class Assignment(BaseModel):
    client_token: str = Field(pattern=r"^client_[0-9a-f]{12}$")
    agent_user_id: str = AGENT_ID


class Distributor(BaseModel):
    managing_company: str = Field(min_length=1, max_length=120)
    distributor_number: str = Field(min_length=1, max_length=40, pattern=r"^[\w\-/]+$")
    agent_user_id: str = AGENT_ID


@app.get("/api/admin/assignments")
def assignments(principal: Principal = Depends(current_principal)) -> dict:
    _admin(principal)
    with connect(Zone.APP, principal) as conn:
        rows = conn.execute(
            text(
                "SELECT c.client_token, coalesce(array_agg(a.agent_user_id ORDER BY a.agent_user_id)"
                " FILTER (WHERE a.agent_user_id IS NOT NULL), '{}') AS agents"
                " FROM analytics.client_profile c"
                " LEFT JOIN analytics.client_assignment a USING (client_token)"
                " GROUP BY c.client_token"
            )
        ).all()
        known = conn.execute(
            text(
                "SELECT agent_user_id FROM analytics.client_assignment"
                " UNION SELECT agent_user_id FROM analytics.distributor_map ORDER BY 1"
            )
        ).scalars().all()
    names = client_names(principal, [r.client_token for r in rows])
    clients = [
        {"client_token": r.client_token, "name": names.get(r.client_token, r.client_token), "agents": list(r.agents)}
        for r in rows
    ]
    return {"clients": sorted(clients, key=lambda c: c["name"]), "agents": known}


@app.put("/api/admin/assignments")
def reassign(body: Assignment, principal: Principal = Depends(current_principal)) -> dict:
    """Move a client to one agent. RLS allows this only to an admin of the client's agency."""
    _admin(principal)
    with connect(Zone.APP, principal) as conn:
        visible = conn.execute(
            text("SELECT 1 FROM analytics.client_profile WHERE client_token = :t"), {"t": body.client_token}
        ).first()
        if visible is None:
            raise HTTPException(404, "not found")
        conn.execute(
            text("DELETE FROM analytics.client_assignment WHERE client_token = :t"), {"t": body.client_token}
        )
        conn.execute(
            text("INSERT INTO analytics.client_assignment VALUES (:t, :u, :a)"),
            {"t": body.client_token, "u": body.agent_user_id, "a": principal.agency_id},
        )
        conn.execute(
            text(
                "INSERT INTO analytics.audit_log (agency_id, user_id, action, client_token, detail)"
                " VALUES (:a, :u, 'admin.reassign', :t, CAST(:d AS jsonb))"
            ),
            {"a": principal.agency_id, "u": principal.user_id, "t": body.client_token,
             "d": json.dumps({"agent_user_id": body.agent_user_id})},
        )
    return {"ok": True}


@app.get("/api/admin/distributors")
def distributors(principal: Principal = Depends(current_principal)) -> list[dict]:
    _admin(principal)
    with connect(Zone.APP, principal) as conn:
        rows = conn.execute(
            text(
                "SELECT managing_company, distributor_number, agent_user_id"
                " FROM analytics.distributor_map ORDER BY managing_company, distributor_number"
            )
        ).mappings().all()
    return [dict(r) for r in rows]


@app.put("/api/admin/distributors")
def set_distributor(body: Distributor, principal: Principal = Depends(current_principal)) -> dict:
    _admin(principal)
    with connect(Zone.APP, principal) as conn:
        conn.execute(
            text(
                "INSERT INTO analytics.distributor_map VALUES (:a, :c, :n, :u)"
                " ON CONFLICT (agency_id, managing_company, distributor_number)"
                " DO UPDATE SET agent_user_id = excluded.agent_user_id"
            ),
            {"a": principal.agency_id, "c": body.managing_company.strip(), "n": body.distributor_number,
             "u": body.agent_user_id},
        )
    return {"ok": True}


@app.delete("/api/admin/distributors")
def delete_distributor(
    managing_company: str, distributor_number: str, principal: Principal = Depends(current_principal)
) -> dict:
    _admin(principal)
    with connect(Zone.APP, principal) as conn:
        conn.execute(
            text(
                "DELETE FROM analytics.distributor_map"
                " WHERE managing_company = :c AND distributor_number = :n"
            ),
            {"c": managing_company, "n": distributor_number},
        )
    return {"ok": True}

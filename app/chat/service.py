"""The chat use case: one question, from the agent's click to the stored,
tokenized conversation. Feature code never calls the LLM itself; it goes
through LLMGateway.

What is stored (analytics.messages) is the tokenized question and answer.
Names and policy numbers are put back only in the text handed to the browser."""
from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import text

from app.auth import Principal
from app.chat import limits
from app.chat.data import load_client_chat_input
from app.chat.tools import ToolExecutor, load_vocabulary, tool_definitions, visible_client_tokens
from app.db import Zone, connect
from app.dlp.scanner import DlpBlocked
from app.llm_gateway.gateway import (
    GatewayError,
    LLMGateway,
    NameConfirmationRequired,
    PreparedChat,
    QuestionBlocked,
    Turn,
)
from app.vault.blocklist import load_known_identifiers
from app.vault.reidentify import Reidentifier
from app.vault.tokens import CLIENT_TOKEN_RE

Scope = Literal["client", "all"]
MAX_HISTORY_MESSAGES = 20
MAX_QUESTION_CHARS = 2000


class ChatNotFound(Exception):
    """Unknown conversation or client, or one this user may not see."""


class QuestionTooLong(Exception):
    pass


@dataclass
class ChatRun:
    conversation_id: str
    _service: "ChatService"
    _principal: Principal
    _prepared: PreparedChat
    _client_token: str | None

    def stream(self) -> Iterator[str]:
        """Yields the answer re-identified for display. On success the
        tokenized question and answer are stored; on failure nothing is."""
        return self._service._run(self)


class ChatService:
    def __init__(self, gateway: LLMGateway) -> None:
        self._gateway = gateway

    def start(
        self,
        principal: Principal,
        question: str,
        *,
        scope: Scope = "client",
        client_token: str | None = None,
        conversation_id: str | None = None,
        name_warning_confirmed: bool = False,
    ) -> ChatRun:
        """Everything that can refuse the question happens here, before any
        streaming starts. Raises ChatDisabled, SpendLimitReached, RateLimited,
        ChatNotFound, QuestionBlocked, NameConfirmationRequired, DlpBlocked,
        QuestionTooLong."""
        question = question.strip()
        if not question or len(question) > MAX_QUESTION_CHARS:
            raise QuestionTooLong()
        limits.check_and_count(principal)
        history: list[Turn] = []
        if conversation_id is not None:
            scope, client_token, history = self._load_conversation(principal, conversation_id)

        known = load_known_identifiers(principal)
        try:
            if scope == "client":
                data = load_client_chat_input(principal, client_token) if client_token else None
                if data is None:
                    raise ChatNotFound()
                prepared = self._gateway.prepare_client_chat(
                    principal, known, data, question, history,
                    name_warning_confirmed=name_warning_confirmed,
                )
            else:
                client_token = None
                vocab = load_vocabulary(principal)
                prepared = self._gateway.prepare_all_clients_chat(
                    principal, known, visible_client_tokens(principal), tool_definitions(vocab),
                    ToolExecutor(principal, vocab), question, history,
                    name_warning_confirmed=name_warning_confirmed,
                )
        except QuestionBlocked as exc:
            self._audit(principal, "chat.blocked", client_token, None, {"scope": scope, "reason": exc.reason})
            raise
        except DlpBlocked as exc:
            self._audit(principal, "chat.blocked", client_token, None, {"scope": scope, "reason": "dlp_outgoing", "kinds": exc.reasons})
            raise

        if conversation_id is None:
            conversation_id = self._create_conversation(principal, scope, client_token)
        return ChatRun(conversation_id, self, principal, prepared, client_token)

    # -- streaming ----------------------------------------------------------

    def _run(self, run: ChatRun) -> Iterator[str]:
        principal, prepared, result = run._principal, run._prepared, run._prepared.result
        reidentify = Reidentifier(principal)
        status = "ok"
        try:
            for chunk in prepared.stream():
                yield reidentify(chunk)
        except DlpBlocked as exc:
            status = f"dlp_{exc.stage}"
            raise
        except GatewayError:
            status = "llm_error"
            raise
        finally:
            if status == "ok":
                self._store_turn(principal, run.conversation_id, result.question, result.answer)
            if result.input_tokens or result.output_tokens:  # failed calls cost money too
                limits.record_usage(principal, result.input_tokens, result.output_tokens)
            # Who asked about which client, when. In "all my clients" mode: the
            # clients named in the question or the answer.
            clients = sorted(set(CLIENT_TOKEN_RE.findall(result.question + " " + result.answer)))
            self._audit(
                principal, "chat.ask", run._client_token, result.request_id,
                {
                    "scope": "client" if run._client_token else "all",
                    "status": status,
                    "conversation_id": run.conversation_id,
                    "clients": clients,
                    "tools": result.tool_calls,
                    "input_tokens": result.input_tokens,
                    "output_tokens": result.output_tokens,
                },
            )

    # -- storage ------------------------------------------------------------

    def _load_conversation(self, principal: Principal, conversation_id: str):
        with connect(Zone.APP, principal) as conn:
            try:
                row = conn.execute(
                    text("SELECT scope, client_token FROM analytics.conversations WHERE id = :id"),
                    {"id": conversation_id},
                ).first()
            except Exception:  # not a UUID
                row = None
            if row is None:
                raise ChatNotFound()
            messages = conn.execute(
                text(
                    "SELECT role, content FROM (SELECT id, role, content FROM analytics.messages"
                    " WHERE conversation_id = :id ORDER BY id DESC LIMIT :n) m ORDER BY id"
                ),
                {"id": conversation_id, "n": MAX_HISTORY_MESSAGES},
            ).all()
        return row.scope, row.client_token, [Turn(m.role, m.content) for m in messages]

    def _create_conversation(self, principal: Principal, scope: Scope, client_token: str | None) -> str:
        with connect(Zone.APP, principal) as conn:
            return str(
                conn.execute(
                    text(
                        "INSERT INTO analytics.conversations (agency_id, user_id, scope, client_token)"
                        " VALUES (:a, :u, :s, :c) RETURNING id"
                    ),
                    {"a": principal.agency_id, "u": principal.user_id, "s": scope, "c": client_token},
                ).scalar()
            )

    def _store_turn(self, principal: Principal, conversation_id: str, question: str, answer: str) -> None:
        insert = text(
            "INSERT INTO analytics.messages (conversation_id, agency_id, user_id, role, content)"
            " VALUES (:c, :a, :u, :r, :t)"
        )
        base = {"c": conversation_id, "a": principal.agency_id, "u": principal.user_id}
        with connect(Zone.APP, principal) as conn:
            conn.execute(insert, base | {"r": "user", "t": question})
            conn.execute(insert, base | {"r": "assistant", "t": answer})

    def conversation_for_display(self, principal: Principal, conversation_id: str) -> list[dict]:
        """Stored turns, re-identified for the browser."""
        _, _, turns = self._load_conversation(principal, conversation_id)
        reidentify = Reidentifier(principal)
        return [{"role": t.role, "content": reidentify(t.content)} for t in turns]

    def _audit(self, principal, action: str, client_token, request_id, detail: dict) -> None:
        with connect(Zone.APP, principal) as conn:
            conn.execute(
                text(
                    "INSERT INTO analytics.audit_log (agency_id, user_id, action, client_token,"
                    " request_id, detail) VALUES (:a, :u, :act, :c, :r, CAST(:d AS jsonb))"
                ),
                {
                    "a": principal.agency_id, "u": principal.user_id, "act": action,
                    "c": client_token, "r": request_id, "d": json.dumps(detail),
                },
            )

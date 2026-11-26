"""The one door out. This is the only module that imports the Anthropic SDK;
feature code hands it a question and an allow-list data object.

Flow for every request:
  1. check the question (block identifiers, tokenize the selected client's name)
  2. build the payload from the allow-list schema; swap policy tokens for
     per-request aliases
  3. DLP-scan the complete outgoing payload; any finding blocks the call
  4. call the API (streaming; no Files API, no batches, no prompt caching)
  5. DLP-scan the response as it streams, releasing text only after it is scanned
  6. map aliases back to stable tokens; the caller stores and re-identifies

Logs carry metadata only: never the prompt, the answer or any mapping."""
from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Literal

import anthropic

from app.alerts import alert
from app.auth import Principal
from app.dlp.known import KnownIdentifiers
from app.dlp.question import QuestionStatus, check_question
from app.dlp.scanner import DlpBlocked, DlpScanner
from app.dlp.stream import StreamGuard
from app.llm_gateway.aliases import PolicyAliaser
from app.llm_gateway.schemas import ClientChatInput
from app.settings import Settings, get_settings
from app.vault.tokens import POLICY_TOKEN_RE

log = logging.getLogger("formaly.llm")

_ALLOWED_REQUEST_KEYS = {"model", "max_tokens", "system", "messages", "output_config"}


class QuestionBlocked(Exception):
    """The question contains an identifier. The agent should select the client
    from the list instead. `reason` is a category, never the value."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class NameConfirmationRequired(Exception):
    """The question seems to contain a first name; the agent edits or confirms."""


class GatewayError(Exception):
    """The API call failed. Details are in the metadata log."""


@dataclass(frozen=True)
class Turn:
    """An earlier turn of this conversation, as stored: tokens only."""

    role: Literal["user", "assistant"]
    content: str


@dataclass
class ChatResult:
    request_id: str
    question: str  # tokenized question, safe to store
    answer: str = ""  # tokenized answer, safe to store
    input_tokens: int = 0
    output_tokens: int = 0
    stop_reason: str | None = None


@dataclass
class PreparedChat:
    """A request that passed every outgoing check. Iterate `stream()` to send
    it and receive the answer in scanned chunks; then read `result`."""

    _gateway: "LLMGateway"
    _principal: Principal
    _request: dict
    _aliaser: PolicyAliaser
    _scanner: DlpScanner
    result: ChatResult
    _sent: bool = field(default=False)

    def stream(self) -> Iterator[str]:
        if self._sent:
            raise RuntimeError("a prepared request can be sent once")
        self._sent = True
        return self._gateway._send(self)


class LLMGateway:
    def __init__(self, client: "anthropic.Anthropic | None" = None, settings: Settings | None = None):
        self._settings = settings or get_settings()
        # The API key comes from the environment (the secrets manager in
        # staging/production). It never appears in code, logs or the browser.
        self._client = client or anthropic.Anthropic()

    # -- steps 1-3 ----------------------------------------------------------

    def prepare_client_chat(
        self,
        principal: Principal,
        known: KnownIdentifiers,
        data: ClientChatInput,
        question: str,
        history: list[Turn] = (),
        *,
        name_warning_confirmed: bool = False,
    ) -> PreparedChat:
        request_id = uuid.uuid4().hex
        check = check_question(
            question, known, {data.client}, name_warning_confirmed=name_warning_confirmed
        )
        if check.status is QuestionStatus.BLOCKED:
            self._log(principal, request_id, "client_chat", status="question_blocked", dlp=check.reason)
            raise QuestionBlocked(check.reason)
        if check.status is QuestionStatus.NEEDS_CONFIRMATION:
            raise NameConfirmationRequired()

        aliaser = PolicyAliaser([p.policy for p in data.policies])
        data_json = json.dumps(data.model_dump(), ensure_ascii=False, indent=1)
        first_question = history[0].content if history else check.text
        later = [*history[1:], Turn("user", check.text)] if history else []
        messages = [
            {
                "role": "user",
                "content": f"<client_data>\n{data_json}\n</client_data>\n\n{first_question}",
            },
            *({"role": t.role, "content": t.content} for t in later),
        ]
        request = {
            "model": self._settings.llm_model,
            "max_tokens": self._settings.llm_max_tokens,
            "system": self._settings.system_prompt,
            "messages": [
                {"role": m["role"], "content": aliaser.to_aliases(m["content"])} for m in messages
            ],
            "output_config": {"effort": self._settings.llm_effort},
        }

        scanner = DlpScanner(known)
        try:
            self._check_outgoing(request, scanner)
        except DlpBlocked as blocked:
            self._dlp_blocked(principal, request_id, "client_chat", blocked)
            raise
        return PreparedChat(
            self, principal, request, aliaser, scanner, ChatResult(request_id, check.text)
        )

    @staticmethod
    def _check_outgoing(request: dict, scanner: DlpScanner) -> None:
        """Runs on the exact object that is handed to the SDK."""
        if set(request) - _ALLOWED_REQUEST_KEYS:
            raise RuntimeError("request uses an API feature that is not approved for this flow")
        payload = json.dumps(request, ensure_ascii=False)
        if POLICY_TOKEN_RE.search(payload):
            raise RuntimeError("stable policy token in outgoing payload")
        scanner.assert_clean(payload, "outgoing")

    # -- steps 4-6 ----------------------------------------------------------

    def _send(self, prepared: PreparedChat) -> Iterator[str]:
        result, principal = prepared.result, prepared._principal
        guard = StreamGuard(prepared._scanner, stage="response")
        started = time.monotonic()
        status = "ok"
        try:
            with self._client.messages.stream(**prepared._request) as stream:
                for text in stream.text_stream:
                    yield from self._emit(prepared, guard.feed(text))
                final = stream.get_final_message()
            yield from self._emit(prepared, guard.finish())
            result.input_tokens = final.usage.input_tokens
            result.output_tokens = final.usage.output_tokens
            result.stop_reason = final.stop_reason
        except DlpBlocked as blocked:
            status = "dlp_blocked"
            result.answer = ""  # nothing from a blocked answer is kept
            self._dlp_blocked(principal, result.request_id, "client_chat", blocked)
            raise
        except anthropic.APIError as exc:
            status = f"api_error:{type(exc).__name__}"
            raise GatewayError("LLM call failed") from None
        finally:
            self._log(
                principal,
                result.request_id,
                "client_chat",
                status=status,
                dlp="blocked" if status == "dlp_blocked" else "clean",
                model=prepared._request["model"],
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                stop_reason=result.stop_reason,
                latency_ms=int((time.monotonic() - started) * 1000),
            )

    @staticmethod
    def _emit(prepared: PreparedChat, released: str) -> Iterator[str]:
        if released:
            text = prepared._aliaser.to_tokens(released)
            prepared.result.answer += text
            yield text

    # -- logging ------------------------------------------------------------

    def _dlp_blocked(self, principal: Principal, request_id: str, use_case: str, blocked: DlpBlocked) -> None:
        meta = dict(
            request_id=request_id,
            use_case=use_case,
            agency_id=principal.agency_id,
            user_id=principal.user_id,
            stage=blocked.stage,
            reasons=blocked.reasons,
        )
        if blocked.stage == "outgoing":
            self._log(principal, request_id, use_case, status="dlp_blocked", dlp=",".join(blocked.reasons))
        alert("dlp_block", **meta)

    @staticmethod
    def _log(principal: Principal, request_id: str, use_case: str, **meta) -> None:
        """Metadata only. Do not add prompt, answer or token-map fields here."""
        log.info(
            json.dumps(
                {
                    "event": "llm_call",
                    "request_id": request_id,
                    "use_case": use_case,
                    "agency_id": principal.agency_id,
                    "user_id": principal.user_id,
                    **meta,
                }
            )
        )

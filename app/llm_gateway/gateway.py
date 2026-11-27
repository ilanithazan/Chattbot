"""The one door out. This is the only module that imports the Anthropic SDK;
feature code hands it a question and an allow-list data object.

Flow for every request:
  1. check the question (block identifiers, tokenize the selected client's name)
  2. build the payload from the allow-list schema; swap policy tokens for
     per-request aliases
  3. DLP-scan the complete outgoing payload; any finding blocks the call
  4. call the API (streaming; no Files API, no batches, no prompt caching,
     no structured outputs / strict tools)
  5. DLP-scan the response as it streams, releasing text only after it is scanned
  6. map aliases back to stable tokens; the caller stores and re-identifies

In "all my clients" mode the model may call server-side tools. Each tool
result must be one of the allow-list result types, and steps 2-3 run again on
the complete request before every further call.

Logs carry metadata only: never the prompt, the answer or any mapping."""
from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import Callable, Iterator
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
from app.llm_gateway.schemas import TOOL_RESULT_TYPES, ClientChatInput, ToolInputError
from app.settings import Settings, get_settings
from app.vault.tokens import POLICY_TOKEN_RE

log = logging.getLogger("formaly.llm")

_ALLOWED_REQUEST_KEYS = {"model", "max_tokens", "system", "messages", "output_config", "tools"}
# Opaque values produced by the API itself (block ids, thinking signatures).
# They are returned unchanged and are not text anyone wrote.
_OPAQUE_KEYS = {"id", "tool_use_id", "signature"}
_TOOL_LIMIT_MESSAGE = "tool call limit reached; answer with the data you already have"

ToolExecutor = Callable[[str, dict], object]


def _plain(obj):
    """SDK response blocks -> plain dicts, for scanning only."""
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    return vars(obj)



class QuestionBlocked(Exception):
    """The question contains an identifier. The agent should select the client
    from the list instead. `reason` is a category, never the value."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class NameConfirmationRequired(Exception):
    """The question seems to contain a first name; the agent edits or confirms."""


class GatewayError(Exception):
    """The API call failed. Carries only what is safe to log or show to an
    operator: the SDK exception class, the HTTP status and the API's error
    category. Never the request or the API's message text."""

    def __init__(self, message: str, *, error_class: str | None = None,
                 status_code: int | None = None, api_error_type: str | None = None) -> None:
        super().__init__(message)
        self.error_class = error_class
        self.status_code = status_code
        self.api_error_type = api_error_type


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
    api_calls: int = 0
    tool_calls: list[str] = field(default_factory=list)  # tool names, for the audit log


@dataclass
class PreparedChat:
    """A request that passed every outgoing check. Iterate `stream()` to send
    it and receive the answer in scanned chunks; then read `result`."""

    _gateway: "LLMGateway"
    _principal: Principal
    _use_case: str
    _request: dict
    _aliaser: PolicyAliaser
    _scanner: DlpScanner
    # Message strings that embed a data object built from an allow-list schema:
    # exact string -> (the free text in it, the data object).
    _data_blocks: dict[str, tuple[str, object]]
    result: ChatResult
    _tool_executor: ToolExecutor | None = None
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
        """One selected client: the client's data is attached to the request."""
        request_id, question = self._checked_question(
            principal, "client_chat", known, question, {data.client}, name_warning_confirmed
        )
        aliaser = PolicyAliaser([p.policy for p in data.policies])
        data_json = aliaser.to_aliases(json.dumps(data.model_dump(), ensure_ascii=False, indent=1))
        turns = [*history, Turn("user", question)]
        first_text = aliaser.to_aliases(turns[0].content)
        first = f"<client_data>\n{data_json}\n</client_data>\n\n{first_text}"
        request = {
            "model": self._settings.llm_model,
            "max_tokens": self._settings.llm_max_tokens,
            "system": self._settings.system_prompt,
            "messages": [
                {"role": "user", "content": first},
                *({"role": t.role, "content": aliaser.to_aliases(t.content)} for t in turns[1:]),
            ],
            "output_config": {"effort": self._settings.llm_effort},
        }
        prepared = PreparedChat(
            self, principal, "client_chat", request, aliaser, DlpScanner(known),
            {first: (first_text, json.loads(data_json))}, ChatResult(request_id, question),
        )
        self._check_outgoing(prepared)
        return prepared

    def prepare_all_clients_chat(
        self,
        principal: Principal,
        known: KnownIdentifiers,
        visible_clients: set[str],
        tools: list[dict],
        tool_executor: ToolExecutor,
        question: str,
        history: list[Turn] = (),
        *,
        name_warning_confirmed: bool = False,
    ) -> PreparedChat:
        """"All my clients": no data is attached. The model asks for what it
        needs through the tools; only tokenized, rounded results go back."""
        request_id, question = self._checked_question(
            principal, "all_clients_chat", known, question, visible_clients, name_warning_confirmed
        )
        aliaser = PolicyAliaser([])
        request = {
            "model": self._settings.llm_model,
            "max_tokens": self._settings.llm_max_tokens,
            "system": f"{self._settings.system_prompt}\n\n{self._settings.system_prompt_tools}",
            "messages": [
                {"role": t.role, "content": aliaser.to_aliases(t.content)}
                for t in [*history, Turn("user", question)]
            ],
            "tools": tools,
            "output_config": {"effort": self._settings.llm_effort},
        }
        prepared = PreparedChat(
            self, principal, "all_clients_chat", request, aliaser, DlpScanner(known), {},
            ChatResult(request_id, question), tool_executor,
        )
        self._check_outgoing(prepared)
        return prepared

    def _checked_question(
        self, principal, use_case, known, question, selected: set[str], confirmed: bool
    ) -> tuple[str, str]:
        request_id = uuid.uuid4().hex
        check = check_question(question, known, selected, name_warning_confirmed=confirmed)
        if check.status is QuestionStatus.BLOCKED:
            self._log(principal, request_id, use_case, status="question_blocked", dlp=check.reason)
            raise QuestionBlocked(check.reason)
        if check.status is QuestionStatus.NEEDS_CONFIRMATION:
            raise NameConfirmationRequired()
        return request_id, check.text

    def _check_outgoing(self, prepared: PreparedChat) -> None:
        """Runs on the exact object handed to the SDK, before every API call."""
        request = prepared._request
        if set(request) - _ALLOWED_REQUEST_KEYS:
            raise RuntimeError("request uses an API feature that is not approved for this flow")
        if POLICY_TOKEN_RE.search(json.dumps(request, ensure_ascii=False, default=_plain)):
            raise RuntimeError("stable policy token in outgoing payload")
        findings = self._scan_outgoing(request, prepared)
        if findings:
            blocked = DlpBlocked("outgoing", findings)
            self._dlp_blocked(prepared._principal, prepared.result.request_id, prepared._use_case, blocked)
            raise blocked

    @staticmethod
    def _scan_outgoing(request: dict, prepared: PreparedChat) -> list:
        """Every string in the request gets the full scan. Inside data objects
        that were built from an allow-list schema, typed numbers (balances,
        totals) skip the check-digit heuristic, which would otherwise block
        one in ten large amounts, but are still compared with every known ID,
        phone and policy number of the agency."""
        scanner, findings = prepared._scanner, []

        def scan_data(node) -> None:
            if isinstance(node, str):
                findings.extend(scanner.scan(node))
            elif isinstance(node, bool) or node is None:
                return
            elif isinstance(node, (int, float)):
                from app.dlp.scanner import Finding

                findings.extend(
                    Finding("known_value", s, e) for s, e in scanner.known.find_values(repr(node))
                )
            elif isinstance(node, dict):
                for value in node.values():
                    scan_data(value)
            else:
                for value in node:
                    scan_data(value)

        def walk(node) -> None:
            if isinstance(node, str):
                if node in prepared._data_blocks:
                    free_text, data = prepared._data_blocks[node]
                    findings.extend(scanner.scan(free_text))
                    scan_data(data)
                else:
                    findings.extend(scanner.scan(node))
            elif isinstance(node, dict):
                for key, value in node.items():
                    if key not in _OPAQUE_KEYS:
                        walk(value)
            elif isinstance(node, (list, tuple)):
                for value in node:
                    walk(value)
            elif node is not None and not isinstance(node, (int, float, bool)):
                walk(_plain(node))

        walk(request)
        return findings

    # -- steps 4-6 ----------------------------------------------------------

    def _send(self, prepared: PreparedChat) -> Iterator[str]:
        result, principal, request = prepared.result, prepared._principal, prepared._request
        guard = StreamGuard(prepared._scanner, stage="response")
        max_tool_rounds = self._settings.llm_max_tool_rounds
        started = time.monotonic()
        status = "ok"
        try:
            while True:
                if result.api_calls:  # the first request was checked in prepare_*
                    self._check_outgoing(prepared)
                result.api_calls += 1
                with self._client.messages.stream(**request) as stream:
                    for text in stream.text_stream:
                        yield from self._emit(prepared, guard.feed(text))
                    final = stream.get_final_message()
                result.input_tokens += final.usage.input_tokens
                result.output_tokens += final.usage.output_tokens
                result.stop_reason = final.stop_reason
                if final.stop_reason == "refusal":
                    raise GatewayError("the model declined to answer")
                if final.stop_reason != "tool_use" or prepared._tool_executor is None:
                    break
                if result.api_calls > max_tool_rounds + 1:
                    raise GatewayError("tool loop did not finish")
                allow_tools = result.api_calls <= max_tool_rounds
                # Blocks go back exactly as received (the API requires it).
                request["messages"].append({"role": "assistant", "content": final.content})
                request["messages"].append(
                    {
                        "role": "user",
                        "content": [
                            self._tool_result(prepared, block, allow_tools)
                            for block in final.content
                            if block.type == "tool_use"
                        ],
                    }
                )
            yield from self._emit(prepared, guard.finish())
        except DlpBlocked as blocked:
            status = "dlp_blocked"
            result.answer = ""  # nothing from a blocked answer is kept
            if blocked.stage == "response":
                self._dlp_blocked(principal, result.request_id, prepared._use_case, blocked)
            raise
        except GatewayError:
            status = f"stopped:{result.stop_reason}"
            raise
        except anthropic.APIError as exc:
            status_code = getattr(exc, "status_code", None)
            body = getattr(exc, "body", None)
            error = body.get("error") if isinstance(body, dict) else None
            api_error_type = error.get("type") if isinstance(error, dict) else None
            status = f"api_error:{type(exc).__name__}:{status_code}:{api_error_type}"
            raise GatewayError(
                "LLM call failed", error_class=type(exc).__name__, status_code=status_code,
                api_error_type=api_error_type if isinstance(api_error_type, str) else None,
            ) from None
        finally:
            self._log(
                principal,
                result.request_id,
                prepared._use_case,
                status=status,
                dlp="blocked" if status == "dlp_blocked" else "clean",
                model=request["model"],
                api_calls=result.api_calls,
                tool_calls=result.tool_calls,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                stop_reason=result.stop_reason,
                latency_ms=int((time.monotonic() - started) * 1000),
            )

    def _tool_result(self, prepared: PreparedChat, block, allow_tools: bool) -> dict:
        out = {"type": "tool_result", "tool_use_id": block.id}
        if not allow_tools:
            return out | {"content": _TOOL_LIMIT_MESSAGE, "is_error": True}
        prepared.result.tool_calls.append(str(block.name)[:40])
        try:
            if not isinstance(block.input, dict):
                raise ToolInputError("invalid arguments")
            value = prepared._tool_executor(block.name, block.input)
        except ToolInputError as exc:
            return out | {"content": str(exc), "is_error": True}
        if not isinstance(value, TOOL_RESULT_TYPES):
            raise RuntimeError("tool returned a type that is not on the allow-list")
        content = prepared._aliaser.to_aliases(json.dumps(value.model_dump(), ensure_ascii=False))
        prepared._data_blocks[content] = ("", json.loads(content))
        return out | {"content": content}

    @staticmethod
    def _emit(prepared: PreparedChat, released: str) -> Iterator[str]:
        if released:
            text = prepared._aliaser.to_tokens(released)
            prepared.result.answer += text
            yield text

    # -- logging ------------------------------------------------------------

    def _dlp_blocked(self, principal: Principal, request_id: str, use_case: str, blocked: DlpBlocked) -> None:
        if blocked.stage == "outgoing":
            self._log(principal, request_id, use_case, status="dlp_blocked", dlp=",".join(blocked.reasons))
        alert(
            "dlp_block",
            request_id=request_id,
            use_case=use_case,
            agency_id=principal.agency_id,
            user_id=principal.user_id,
            stage=blocked.stage,
            reasons=blocked.reasons,
        )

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

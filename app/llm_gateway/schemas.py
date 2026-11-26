"""Allow-list schemas: the only shapes of client data that may be sent to the
LLM. One schema per use case. A field that is not declared here cannot be
sent (extra="forbid"), and builders copy field by field, never whole rows.

See docs/llm-guidelines.md, "What may and may not be sent"."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CoverageItem(_Strict):
    coverage_type: str
    amount: float | None


class PolicyItem(_Strict):
    policy: str  # policy token; replaced by a per-request alias before sending
    product_type: str
    managing_company: str
    status: str | None
    balance: float | None  # exact: single-client mode only
    monthly_deposit: float | None
    deposit_fee_pct: float | None
    accumulation_fee_pct: float | None
    investment_track: str | None
    join_month: int | None  # month and year only, never a full date
    join_year: int | None
    coverages: list[CoverageItem]


class ClientChatInput(_Strict):
    """Use case `client_chat`: one selected client."""

    client: str  # client token
    age: int | None  # age in years, never the date of birth
    policies: list[PolicyItem]

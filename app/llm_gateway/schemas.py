"""Allow-list schemas: the only shapes of client data that may be sent to the
LLM. One schema per use case. A field that is not declared here cannot be
sent (extra="forbid"), and builders copy field by field, never whole rows.

See docs/llm-guidelines.md, "What may and may not be sent"."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ToolInputError(Exception):
    """A tool call that cannot be served. The message is returned to the model,
    so it must never contain the arguments or any data."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CoverageItem(_Strict):
    coverage_type: str
    amount: float | None
    payout_type: str | None  # "monthly" (a monthly benefit) or "lump_sum"
    payout_type_source: str | None  # "file" (stated in the source) or "default" (our estimate by cover type)


class PolicyItem(_Strict):
    policy: str  # policy token; replaced by a per-request alias before sending
    product_type: str
    managing_company: str
    status: str | None
    balance: float | None  # exact: single-client mode only
    monthly_deposit: float | None
    monthly_premium: float | None  # insurance premium (Har HaBituach), not a pension deposit
    deposit_fee_pct: float | None  # None = not available in the source; never means 0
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


# ---------------------------------------------------------------------------
# Use case `all_clients_chat`: no rows are sent up front. The model calls
# server-side tools; these are the only shapes a tool may return.
# Amounts are rounded before they get here: balances and coverage amounts to
# the nearest ₪1,000, monthly deposits to the nearest ₪100.
# ---------------------------------------------------------------------------


class FilterClientsRow(_Strict):
    client: str
    age_band: str | None  # 5-year band, e.g. "40-44"; never the exact age
    policies: int
    total_balance: int
    max_accumulation_fee_pct: float | None
    max_deposit_fee_pct: float | None
    total_monthly_deposit: int


class FilterClientsResult(_Strict):
    clients: list[FilterClientsRow]
    total_matching: int
    truncated: bool


class CompanyAggregateRow(_Strict):
    managing_company: str
    product_type: str
    clients: int
    policies: int
    total_balance: int
    avg_accumulation_fee_pct: float | None
    min_accumulation_fee_pct: float | None
    max_accumulation_fee_pct: float | None
    avg_deposit_fee_pct: float | None
    max_deposit_fee_pct: float | None


class AggregateByCompanyResult(_Strict):
    rows: list[CompanyAggregateRow]
    truncated: bool


class SummaryCoverage(_Strict):
    coverage_type: str
    amount: int | None
    payout_type: str | None
    payout_type_source: str | None


class SummaryPolicy(_Strict):
    policy: str
    product_type: str
    managing_company: str
    status: str | None
    balance: int | None
    monthly_deposit: int | None
    monthly_premium: int | None
    deposit_fee_pct: float | None
    accumulation_fee_pct: float | None
    investment_track: str | None
    join_month: int | None
    join_year: int | None
    coverages: list[SummaryCoverage]


class ClientSummaryResult(_Strict):
    client: str
    age: int | None
    policies: list[SummaryPolicy]


TOOL_RESULT_TYPES = (FilterClientsResult, AggregateByCompanyResult, ClientSummaryResult)

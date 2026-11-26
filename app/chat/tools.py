"""Server-side tools for "all my clients" mode. The model chooses a tool and
its arguments; this module validates the arguments, runs the query on
Zone.APP (so Postgres RLS limits it to the clients the asking user may see)
and returns an allow-list result object with rounded, tokenized data.

Tool arguments are enums and numeric ranges only. Nothing the model writes is
ever placed into SQL text."""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import text

from app.auth import Principal
from app.db import Zone, connect
from app.llm_gateway.schemas import (
    AggregateByCompanyResult,
    ClientSummaryResult,
    CompanyAggregateRow,
    FilterClientsResult,
    FilterClientsRow,
    SummaryCoverage,
    SummaryPolicy,
    ToolInputError,
)
from app.settings import get_settings


def round_to(value, step: int) -> int | None:
    if value is None:
        return None
    return int((Decimal(str(value)) / step).quantize(Decimal(1), ROUND_HALF_UP)) * step


def age_band(age: int | None) -> str | None:
    if age is None:
        return None
    low = age // 5 * 5
    return f"{low}-{low + 4}"


def _pct(value) -> float | None:
    return None if value is None else round(float(value), 2)


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


_SORT_COLUMNS = {
    "total_balance": "total_balance",
    "max_accumulation_fee_pct": "max_acc",
    "max_deposit_fee_pct": "max_dep",
    "total_monthly_deposit": "total_dep",
}


class FilterClientsInput(_Input):
    product_type: str | None = None
    managing_company: str | None = None
    has_coverage_type: str | None = None
    min_age: int | None = Field(None, ge=0, le=120)
    max_age: int | None = Field(None, ge=0, le=120)
    min_total_balance: float | None = Field(None, ge=0)
    max_total_balance: float | None = Field(None, ge=0)
    min_accumulation_fee_pct: float | None = Field(None, ge=0, le=100)
    min_deposit_fee_pct: float | None = Field(None, ge=0, le=100)
    sort_by: Literal[
        "total_balance", "max_accumulation_fee_pct", "max_deposit_fee_pct", "total_monthly_deposit"
    ] = "total_balance"
    sort_order: Literal["desc", "asc"] = "desc"
    limit: int = Field(50, ge=1, le=200)


class AggregateByCompanyInput(_Input):
    product_type: str | None = None


class ClientSummaryInput(_Input):
    client: str = Field(pattern=r"^client_[0-9a-f]{12}$")


class Vocabulary(BaseModel):
    """The values that actually occur in the data the user may see. They become
    the enums of the tool schemas, and arguments are checked against them."""

    product_types: list[str]
    managing_companies: list[str]
    coverage_types: list[str]


def load_vocabulary(principal: Principal) -> Vocabulary:
    with connect(Zone.APP, principal) as conn:
        distinct = lambda col, table: sorted(  # noqa: E731
            conn.execute(text(f"SELECT DISTINCT {col} FROM analytics.{table}")).scalars()
        )
        return Vocabulary(
            product_types=distinct("product_type", "policies"),
            managing_companies=distinct("managing_company", "policies"),
            coverage_types=distinct("coverage_type", "coverages"),
        )


def visible_client_tokens(principal: Principal) -> set[str]:
    with connect(Zone.APP, principal) as conn:
        return set(conn.execute(text("SELECT client_token FROM analytics.client_profile")).scalars())


def tool_definitions(vocab: Vocabulary) -> list[dict]:
    def enum(values: list[str], description: str) -> dict:
        schema: dict = {"type": "string", "description": description}
        if values:
            schema["enum"] = values
        return schema

    number = lambda description: {"type": "number", "description": description}  # noqa: E731
    return [
        {
            "name": "filter_clients",
            "description": (
                "Find and rank the agent's clients. Returns one row per client with totals "
                "over the client's policies (only policies matching product_type / "
                "managing_company when those are given). Balances are rounded to ₪1,000, "
                "deposits to ₪100, ages are 5-year bands. At most 200 rows."
            ),
            "input_schema": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "product_type": enum(vocab.product_types, "Only policies of this product type."),
                    "managing_company": enum(vocab.managing_companies, "Only policies at this company."),
                    "has_coverage_type": enum(vocab.coverage_types, "Only clients with this coverage."),
                    "min_age": {"type": "integer", "description": "Minimum age in years."},
                    "max_age": {"type": "integer", "description": "Maximum age in years."},
                    "min_total_balance": number("Minimum total balance in ₪."),
                    "max_total_balance": number("Maximum total balance in ₪."),
                    "min_accumulation_fee_pct": number("Highest accumulation fee is at least this %."),
                    "min_deposit_fee_pct": number("Highest deposit fee is at least this %."),
                    "sort_by": {"type": "string", "enum": list(_SORT_COLUMNS)},
                    "sort_order": {"type": "string", "enum": ["desc", "asc"]},
                    "limit": {"type": "integer", "description": "1-200, default 50."},
                },
            },
        },
        {
            "name": "aggregate_by_company",
            "description": (
                "Totals and fee statistics per managing company and product type across all "
                "the agent's clients: number of clients and policies, total balance (rounded "
                "to ₪1,000), average / min / max accumulation fee %, average / max deposit fee %."
            ),
            "input_schema": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "product_type": enum(vocab.product_types, "Only this product type."),
                },
            },
        },
        {
            "name": "get_client_summary",
            "description": (
                "All policies and coverages of one client, by client token. Exact age; "
                "balances and coverage amounts rounded to ₪1,000, deposits to ₪100."
            ),
            "input_schema": {
                "type": "object",
                "additionalProperties": False,
                "properties": {"client": {"type": "string", "description": "Client token, client_..."}},
                "required": ["client"],
            },
        },
    ]


class ToolExecutor:
    """Bound to one principal for one request."""

    def __init__(self, principal: Principal, vocab: Vocabulary) -> None:
        self._principal = principal
        self._vocab = vocab
        self._cap = get_settings().tool_row_cap

    def __call__(self, name: str, raw_input: dict):
        try:
            if name == "filter_clients":
                return self._filter_clients(FilterClientsInput.model_validate(raw_input))
            if name == "aggregate_by_company":
                return self._aggregate(AggregateByCompanyInput.model_validate(raw_input))
            if name == "get_client_summary":
                return self._summary(ClientSummaryInput.model_validate(raw_input))
        except ValidationError as exc:
            fields = sorted({str(e["loc"][0]) if e["loc"] else "input" for e in exc.errors()})
            raise ToolInputError(f"invalid arguments: {', '.join(fields)}") from None
        raise ToolInputError("unknown tool")

    def _check_enum(self, value: str | None, allowed: list[str], field: str) -> None:
        if value is not None and value not in allowed:
            raise ToolInputError(f"invalid arguments: {field}")

    def _filter_clients(self, q: FilterClientsInput) -> FilterClientsResult:
        self._check_enum(q.product_type, self._vocab.product_types, "product_type")
        self._check_enum(q.managing_company, self._vocab.managing_companies, "managing_company")
        self._check_enum(q.has_coverage_type, self._vocab.coverage_types, "has_coverage_type")
        policy_where, where, params = [], [], {}

        def add(clauses: list[str], clause: str, key: str, value) -> None:
            if value is not None:
                clauses.append(clause)
                params[key] = value

        add(policy_where, "product_type = :product", "product", q.product_type)
        add(policy_where, "managing_company = :company", "company", q.managing_company)
        # Numeric filters are snapped to the granularity of the output (5-year age
        # bands, ₪1,000 balances) and compared with the same rounded figure the
        # model is shown. Two queries that differ by less than one step therefore
        # return the same clients, so repeated questions cannot narrow down an
        # exact age or balance.
        add(where, "c.age >= :min_age", "min_age", None if q.min_age is None else q.min_age // 5 * 5)
        add(where, "c.age <= :max_age", "max_age", None if q.max_age is None else q.max_age // 5 * 5 + 4)
        add(where, "round(p.total_balance, -3) >= :min_bal", "min_bal", round_to(q.min_total_balance, 1000))
        add(where, "round(p.total_balance, -3) <= :max_bal", "max_bal", round_to(q.max_total_balance, 1000))
        add(where, "p.max_acc >= :min_acc", "min_acc", _pct(q.min_accumulation_fee_pct))
        add(where, "p.max_dep >= :min_dep", "min_dep", _pct(q.min_deposit_fee_pct))
        add(
            where,
            "EXISTS (SELECT 1 FROM analytics.coverages v"
            " WHERE v.client_token = c.client_token AND v.coverage_type = :coverage)",
            "coverage",
            q.has_coverage_type,
        )
        limit = min(q.limit, self._cap)
        # Column and direction come from fixed maps, never from the model's text.
        order = f"p.{_SORT_COLUMNS[q.sort_by]} {'ASC' if q.sort_order == 'asc' else 'DESC'}"
        sql = f"""
            WITH p AS (
              SELECT client_token, count(*) AS policies,
                     coalesce(sum(balance), 0) AS total_balance,
                     max(accumulation_fee_pct) AS max_acc, max(deposit_fee_pct) AS max_dep,
                     coalesce(sum(monthly_deposit), 0) AS total_dep
                FROM analytics.policies
               {"WHERE " + " AND ".join(policy_where) if policy_where else ""}
               GROUP BY client_token)
            SELECT c.client_token, c.age, p.policies, p.total_balance, p.max_acc, p.max_dep,
                   p.total_dep, count(*) OVER () AS total_matching
              FROM analytics.client_profile c JOIN p USING (client_token)
             {"WHERE " + " AND ".join(where) if where else ""}
             ORDER BY {order} NULLS LAST, c.client_token
             LIMIT :limit"""
        with connect(Zone.APP, self._principal) as conn:
            rows = conn.execute(text(sql), params | {"limit": limit}).all()
        total = rows[0].total_matching if rows else 0
        return FilterClientsResult(
            clients=[
                FilterClientsRow(
                    client=r.client_token,
                    age_band=age_band(r.age),
                    policies=r.policies,
                    total_balance=round_to(r.total_balance, 1000),
                    max_accumulation_fee_pct=_pct(r.max_acc),
                    max_deposit_fee_pct=_pct(r.max_dep),
                    total_monthly_deposit=round_to(r.total_dep, 100),
                )
                for r in rows
            ],
            total_matching=total,
            truncated=total > len(rows),
        )

    def _aggregate(self, q: AggregateByCompanyInput) -> AggregateByCompanyResult:
        self._check_enum(q.product_type, self._vocab.product_types, "product_type")
        params: dict = {"limit": self._cap + 1}
        where = ""
        if q.product_type is not None:
            where, params["product"] = "WHERE product_type = :product", q.product_type
        sql = f"""
            SELECT managing_company, product_type, count(DISTINCT client_token) AS clients,
                   count(*) AS policies, coalesce(sum(balance), 0) AS total_balance,
                   avg(accumulation_fee_pct) AS avg_acc, min(accumulation_fee_pct) AS min_acc,
                   max(accumulation_fee_pct) AS max_acc, avg(deposit_fee_pct) AS avg_dep,
                   max(deposit_fee_pct) AS max_dep
              FROM analytics.policies {where}
             GROUP BY managing_company, product_type
             ORDER BY total_balance DESC, managing_company, product_type
             LIMIT :limit"""
        with connect(Zone.APP, self._principal) as conn:
            rows = conn.execute(text(sql), params).all()
        return AggregateByCompanyResult(
            rows=[
                CompanyAggregateRow(
                    managing_company=r.managing_company,
                    product_type=r.product_type,
                    clients=r.clients,
                    policies=r.policies,
                    total_balance=round_to(r.total_balance, 1000),
                    avg_accumulation_fee_pct=_pct(r.avg_acc),
                    min_accumulation_fee_pct=_pct(r.min_acc),
                    max_accumulation_fee_pct=_pct(r.max_acc),
                    avg_deposit_fee_pct=_pct(r.avg_dep),
                    max_deposit_fee_pct=_pct(r.max_dep),
                )
                for r in rows[: self._cap]
            ],
            truncated=len(rows) > self._cap,
        )

    def _summary(self, q: ClientSummaryInput) -> ClientSummaryResult:
        from app.chat.data import load_client_chat_input

        data = load_client_chat_input(self._principal, q.client)
        if data is None:  # unknown, or not visible to this user: same answer
            raise ToolInputError("client not found")
        return ClientSummaryResult(
            client=data.client,
            age=data.age,
            policies=[
                SummaryPolicy(
                    policy=p.policy,
                    product_type=p.product_type,
                    managing_company=p.managing_company,
                    status=p.status,
                    balance=round_to(p.balance, 1000),
                    monthly_deposit=round_to(p.monthly_deposit, 100),
                    monthly_premium=round_to(p.monthly_premium, 100),
                    deposit_fee_pct=p.deposit_fee_pct,
                    accumulation_fee_pct=p.accumulation_fee_pct,
                    investment_track=p.investment_track,
                    join_month=p.join_month,
                    join_year=p.join_year,
                    coverages=[
                        SummaryCoverage(
                            coverage_type=c.coverage_type,
                            # A monthly benefit of a few thousand ₪ would vanish at ₪1,000 steps.
                            amount=round_to(c.amount, 100 if c.payout_type == "monthly" else 1000),
                            payout_type=c.payout_type,
                            payout_type_source=c.payout_type_source,
                        )
                        for c in p.coverages
                    ],
                )
                for p in data.policies[: self._cap]
            ],
        )

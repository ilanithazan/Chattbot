"""Step 2 of the chat flow: load the selected client's data from the
analytics zone only. Runs on Zone.APP, which has no access to the vault and
returns nothing for a client the principal may not see."""
from __future__ import annotations

from sqlalchemy import text

from app.auth import Principal
from app.db import Zone, connect
from app.llm_gateway.schemas import ClientChatInput, CoverageItem, PolicyItem


def _num(value) -> float | None:
    return None if value is None else float(value)


def load_client_chat_input(principal: Principal, client_token: str) -> ClientChatInput | None:
    """None when the client does not exist or is not visible to the principal
    (the two are indistinguishable on purpose)."""
    with connect(Zone.APP, principal) as conn:
        profile = conn.execute(
            text("SELECT age FROM analytics.client_profile WHERE client_token = :t"),
            {"t": client_token},
        ).first()
        if profile is None:
            return None
        policies = conn.execute(
            text(
                "SELECT policy_token, product_type, managing_company, status, balance,"
                " monthly_deposit, monthly_premium, deposit_fee_pct, accumulation_fee_pct, investment_track,"
                " join_month, join_year FROM analytics.policies"
                " WHERE client_token = :t ORDER BY managing_company, product_type, policy_token"
            ),
            {"t": client_token},
        ).all()
        coverages = conn.execute(
            text(
                "SELECT policy_token, coverage_type, amount, payout_type, payout_type_source FROM analytics.coverages"
                " WHERE client_token = :t ORDER BY coverage_type, payout_type, id"
            ),
            {"t": client_token},
        ).all()

    by_policy: dict[str, list[CoverageItem]] = {}
    for policy_token, coverage_type, amount, payout_type, payout_type_source in coverages:
        by_policy.setdefault(policy_token, []).append(
            CoverageItem(
                coverage_type=coverage_type,
                amount=_num(amount),
                payout_type=payout_type,
                payout_type_source=payout_type_source,
            )
        )
    return ClientChatInput(
        client=client_token,
        age=profile.age,
        policies=[
            PolicyItem(
                policy=p.policy_token,
                product_type=p.product_type,
                managing_company=p.managing_company,
                status=p.status,
                balance=_num(p.balance),
                monthly_deposit=_num(p.monthly_deposit),
                monthly_premium=_num(p.monthly_premium),
                deposit_fee_pct=_num(p.deposit_fee_pct),
                accumulation_fee_pct=_num(p.accumulation_fee_pct),
                investment_track=p.investment_track,
                join_month=p.join_month,
                join_year=p.join_year,
                coverages=by_policy.get(p.policy_token, []),
            )
            for p in policies
        ]
    )


def load_portfolio(principal: Principal) -> list[dict]:
    """Exact per-client totals for the data panel in "all my clients" mode.
    For display from our own database only; never sent to the LLM."""
    with connect(Zone.APP, principal) as conn:
        rows = conn.execute(
            text(
                "SELECT c.client_token, c.age, count(p.policy_token) AS policies,"
                " coalesce(sum(p.balance), 0) AS total_balance,"
                " coalesce(sum(p.monthly_deposit), 0) AS total_monthly_deposit"
                " FROM analytics.client_profile c"
                " LEFT JOIN analytics.policies p USING (client_token)"
                " GROUP BY c.client_token, c.age"
            )
        ).all()
    return [
        {
            "client_token": r.client_token,
            "age": r.age,
            "policies": r.policies,
            "total_balance": float(r.total_balance),
            "total_monthly_deposit": float(r.total_monthly_deposit),
        }
        for r in rows
    ]

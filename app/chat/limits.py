"""Per-agency controls: the chatbot feature flag, a requests-per-minute limit
and a daily spend limit with an alert. Settings live in
analytics.agency_settings; an agency without a row gets the defaults."""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text

from app.alerts import alert
from app.auth import Principal
from app.db import Zone, connect
from app.settings import get_settings


class ChatDisabled(Exception):
    """The chatbot is switched off for this agency."""


class RateLimited(Exception):
    pass


class SpendLimitReached(Exception):
    pass


@dataclass(frozen=True)
class AgencyLimits:
    chatbot_enabled: bool = True
    rate_limit_per_minute: int = 30
    daily_spend_limit_usd: float = 50.0


def _limits(conn) -> AgencyLimits:
    row = conn.execute(
        text(
            "SELECT chatbot_enabled, rate_limit_per_minute, daily_spend_limit_usd"
            " FROM analytics.agency_settings"
        )
    ).first()  # RLS returns only the caller's agency
    if row is None:
        return AgencyLimits()
    return AgencyLimits(row.chatbot_enabled, row.rate_limit_per_minute, float(row.daily_spend_limit_usd))


def check_and_count(principal: Principal) -> None:
    """Call before every question. Raises ChatDisabled, SpendLimitReached or
    RateLimited; otherwise counts the request."""
    with connect(Zone.APP, principal) as conn:
        limits = _limits(conn)
        if not limits.chatbot_enabled:
            raise ChatDisabled()
        spent = conn.execute(
            text("SELECT cost_micro_usd FROM analytics.usage_counters WHERE day = current_date")
        ).scalar() or 0
        if spent >= limits.daily_spend_limit_usd * 1_000_000:
            raise SpendLimitReached()
        conn.execute(
            text("DELETE FROM analytics.rate_windows WHERE window_start < now() - interval '1 hour'")
        )
        requests = conn.execute(
            text(
                "INSERT INTO analytics.rate_windows (agency_id, window_start, requests)"
                " VALUES (:a, date_trunc('minute', now()), 1)"
                " ON CONFLICT (agency_id, window_start)"
                " DO UPDATE SET requests = analytics.rate_windows.requests + 1 RETURNING requests"
            ),
            {"a": principal.agency_id},
        ).scalar()
    if requests > limits.rate_limit_per_minute:  # the attempt stays counted
        raise RateLimited()


def record_usage(principal: Principal, input_tokens: int, output_tokens: int) -> None:
    """Add one question's tokens and cost to today's counter. Sends one alert
    when the agency crosses its daily spend limit."""
    s = get_settings()
    cost = round(input_tokens * s.price_input_per_mtok_usd + output_tokens * s.price_output_per_mtok_usd)
    with connect(Zone.APP, principal) as conn:
        limit_micro = _limits(conn).daily_spend_limit_usd * 1_000_000
        total = conn.execute(
            text(
                "INSERT INTO analytics.usage_counters (agency_id, day, requests, input_tokens,"
                " output_tokens, cost_micro_usd) VALUES (:a, current_date, 1, :i, :o, :c)"
                " ON CONFLICT (agency_id, day) DO UPDATE SET"
                " requests = analytics.usage_counters.requests + 1,"
                " input_tokens = analytics.usage_counters.input_tokens + :i,"
                " output_tokens = analytics.usage_counters.output_tokens + :o,"
                " cost_micro_usd = analytics.usage_counters.cost_micro_usd + :c"
                " RETURNING cost_micro_usd"
            ),
            {"a": principal.agency_id, "i": input_tokens, "o": output_tokens, "c": cost},
        ).scalar()
    if total >= limit_micro > total - cost:
        alert(
            "daily_spend_limit_reached",
            agency_id=principal.agency_id,
            limit_usd=limit_micro / 1_000_000,
            spent_usd=round(total / 1_000_000, 4),
        )

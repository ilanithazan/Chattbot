from __future__ import annotations

import json

import pytest
from sqlalchemy import text

from app.chat.tools import ToolExecutor, age_band, load_vocabulary, round_to, tool_definitions
from app.llm_gateway.schemas import TOOL_RESULT_TYPES, ToolInputError
from tests.conftest import ADMIN_A, ADMIN_B, AGENT_A1, AGENT_A2
from tests.factories import identity, seed_client


@pytest.fixture
def world():
    a1 = seed_client(AGENT_A1, identity(1, "אביגיל", "סינתטי"), n=1, age=43)
    a1b = seed_client(AGENT_A1, identity(2, "דניאלה", "מומצאת"), n=2, age=58)
    a2 = seed_client(AGENT_A2, identity(3, "נועה", "בדיוני"), n=3, age=31)
    b1 = seed_client(ADMIN_B, identity(4, "תמר", "מדומה"), n=4, age=47)
    return a1, a1b, a2, b1


def run(principal, tool, **args):
    return ToolExecutor(principal, load_vocabulary(principal))(tool, args)


def test_rounding_and_age_bands():
    assert round_to(412345.67, 1000) == 412000 and round_to(412500, 1000) == 413000
    assert round_to(2150, 100) == 2200 and round_to(2149.99, 100) == 2100
    assert round_to(499, 1000) == 0 and round_to(None, 1000) is None
    assert [age_band(a) for a in (40, 44, 45, 0, 99, None)] == ["40-44", "40-44", "45-49", "0-4", "95-99", None]


def test_filter_clients_returns_rounded_totals_and_age_bands_only(world):
    a1, a1b, *_ = world
    result = run(AGENT_A1, "filter_clients")
    assert isinstance(result, TOOL_RESULT_TYPES)
    rows = {r.client: r for r in result.clients}
    assert set(rows) == {a1.token, a1b.token}
    row = rows[a1.token]
    assert row.age_band == "40-44" and rows[a1b.token].age_band == "55-59"
    assert row.policies == 3
    assert row.total_balance == 761000  # 412,346.67 + 98,766.43 + 250,001.00
    assert row.total_monthly_deposit == 4200  # 4,150 to the nearest 100
    assert (row.max_accumulation_fee_pct, row.max_deposit_fee_pct) == (1.05, 3.5)
    assert (result.total_matching, result.truncated) == (2, False)
    dumped = result.model_dump()
    assert set(dumped["clients"][0]) == {
        "client", "age_band", "policies", "total_balance", "max_accumulation_fee_pct",
        "max_deposit_fee_pct", "total_monthly_deposit",
    }
    text_ = json.dumps(dumped, ensure_ascii=False).replace(a1.token, "").replace(a1b.token, "")
    for exact in ("43", "58", "412346", "761114", "4150", "policy_"):
        assert exact not in text_


def test_filter_clients_filters_sorting_and_limit(world):
    a1, a1b, a2, _ = world
    by_product = run(ADMIN_A, "filter_clients", product_type="קופת גמל")
    assert {r.policies for r in by_product.clients} == {1}
    assert {r.total_balance for r in by_product.clients} == {99000}
    assert [r.client for r in run(ADMIN_A, "filter_clients", min_age=50).clients] == [a1b.token]
    assert [r.client for r in run(ADMIN_A, "filter_clients", max_age=31).clients] == [a2.token]
    assert run(ADMIN_A, "filter_clients", min_total_balance=10_000_000).clients == []
    assert len(run(ADMIN_A, "filter_clients", min_accumulation_fee_pct=1.0).clients) == 3
    assert run(ADMIN_A, "filter_clients", min_deposit_fee_pct=3.6).clients == []
    assert len(run(ADMIN_A, "filter_clients", has_coverage_type="death").clients) == 3

    top = run(ADMIN_A, "filter_clients", sort_by="total_balance", sort_order="desc", limit=1)
    assert [r.client for r in top.clients] == [a2.token]  # n=3 has the largest balances
    assert (top.total_matching, top.truncated) == (3, True)
    low = run(ADMIN_A, "filter_clients", sort_by="total_balance", sort_order="asc", limit=1)
    assert [r.client for r in low.clients] == [a1.token]


def test_row_cap_applies_whatever_the_model_asks_for(world):
    executor = ToolExecutor(ADMIN_A, load_vocabulary(ADMIN_A))
    executor._cap = 2
    result = executor("filter_clients", {"limit": 200})
    assert len(result.clients) == 2 and result.truncated and result.total_matching == 3
    agg = executor("aggregate_by_company", {})
    assert len(agg.rows) == 2 and agg.truncated


def test_aggregate_by_company_has_no_tokens(world):
    result = run(ADMIN_A, "aggregate_by_company")
    assert {(r.managing_company, r.product_type) for r in result.rows} == {
        ("מנורה מבטחים", "קרן פנסיה"), ("אלטשולר שחם", "קופת גמל"), ("הפניקס", "ביטוח מנהלים"),
    }
    pension = next(r for r in result.rows if r.product_type == "קרן פנסיה")
    assert (pension.clients, pension.policies) == (3, 3)
    assert pension.total_balance == 1237000  # 3 x 412,345.67 + 6
    assert pension.avg_accumulation_fee_pct == pension.max_accumulation_fee_pct == 0.22
    dumped = json.dumps(result.model_dump(), ensure_ascii=False)
    assert "client_" not in dumped and "policy_" not in dumped
    only = run(ADMIN_A, "aggregate_by_company", product_type="קופת גמל")
    assert [r.product_type for r in only.rows] == ["קופת גמל"]
    assert run(AGENT_A1, "aggregate_by_company").rows[0].clients == 2


def test_get_client_summary_exact_age_rounded_amounts(world):
    a1 = world[0]
    result = run(AGENT_A1, "get_client_summary", client=a1.token)
    assert result.client == a1.token and result.age == 43
    pension = next(p for p in result.policies if p.product_type == "קרן פנסיה")
    assert (pension.balance, pension.monthly_deposit) == (412000, 2200)
    assert (pension.join_month, pension.join_year) == (3, 2012)
    assert pension.coverages[0].amount == 500000
    assert pension.policy in {p.token for p in a1.policies}


def test_tools_respect_agent_and_agency_isolation(world):
    a1, a1b, a2, b1 = world
    assert {r.client for r in run(AGENT_A2, "filter_clients").clients} == {a2.token}
    assert {r.client for r in run(ADMIN_B, "filter_clients").clients} == {b1.token}
    assert run(ADMIN_B, "aggregate_by_company").rows[0].clients == 1
    for outsider in (AGENT_A2, ADMIN_B):
        with pytest.raises(ToolInputError, match="client not found"):
            run(outsider, "get_client_summary", client=a1.token)
    with pytest.raises(ToolInputError, match="client not found"):
        run(AGENT_A1, "get_client_summary", client="client_00000000000a")


@pytest.mark.parametrize(
    "name, args",
    [
        ("filter_clients", {"limit": 500}),
        ("filter_clients", {"limit": 0}),
        ("filter_clients", {"sort_by": "client_token; DROP TABLE analytics.policies"}),
        ("filter_clients", {"sort_order": "sideways"}),
        ("filter_clients", {"product_type": "' OR 1=1 --"}),
        ("filter_clients", {"managing_company": "חברה שלא קיימת"}),
        ("filter_clients", {"has_coverage_type": "x"}),
        ("filter_clients", {"min_age": -3}),
        ("filter_clients", {"min_age": "ארבעים"}),
        ("filter_clients", {"name": "אביגיל"}),
        ("filter_clients", {"id_number": "123456782"}),
        ("aggregate_by_company", {"group_by": "client_token"}),
        ("get_client_summary", {}),
        ("get_client_summary", {"client": "אביגיל סינתטי"}),
        ("get_client_summary", {"client": "client_1' OR '1'='1"}),
        ("run_sql", {"query": "select * from vault.client_identity"}),
    ],
)
def test_invalid_tool_calls_are_refused_without_echoing_the_arguments(world, owner, name, args):
    with pytest.raises(ToolInputError) as exc:
        ToolExecutor(ADMIN_A, load_vocabulary(ADMIN_A))(name, args)
    message = str(exc.value)
    for value in args.values():
        assert str(value) not in message
    assert owner.execute(text("SELECT count(*) FROM analytics.policies")).scalar() == 12


def test_tool_schemas_use_the_agencys_own_vocabulary_as_enums(world):
    tools = {t["name"]: t for t in tool_definitions(load_vocabulary(AGENT_A1))}
    assert set(tools) == {"filter_clients", "aggregate_by_company", "get_client_summary"}
    props = tools["filter_clients"]["input_schema"]["properties"]
    assert props["managing_company"]["enum"] == ["אלטשולר שחם", "הפניקס", "מנורה מבטחים"]
    assert props["has_coverage_type"]["enum"] == ["death"]
    for tool in tools.values():
        assert tool["input_schema"]["additionalProperties"] is False
        assert set(tool) == {"name", "description", "input_schema"}  # no strict / cache_control


def test_numeric_filters_snap_to_output_granularity(world):
    """Two queries that differ by less than one output step return the same
    clients, so an exact balance or age cannot be found by bisection."""
    a1, a1b, a2, _ = world  # ages 43, 58, 31; total balances shown as 761,000 / 761,000 / 761,000

    def clients(**args):
        return {r.client for r in run(ADMIN_A, "filter_clients", **args).clients}

    everyone = {a1.token, a1b.token, a2.token}
    # Balance: every threshold that rounds to the same ₪1,000 gives the same answer.
    assert clients(min_total_balance=760_500) == clients(min_total_balance=761_000) == everyone
    assert clients(min_total_balance=761_499.99) == everyone  # exact totals are 761,114-761,120
    assert clients(min_total_balance=761_500) == clients(min_total_balance=762_000) == set()
    assert clients(max_total_balance=761_100) == clients(max_total_balance=761_400) == everyone
    assert clients(max_total_balance=760_499) == set()
    for low in range(760_500, 761_500, 37):  # a bisection attempt learns nothing below the step
        assert clients(min_total_balance=low) == everyone

    # Age: every threshold inside one 5-year band gives the same answer.
    for age in (40, 41, 42, 43, 44):
        assert clients(min_age=age) == {a1.token, a1b.token}
        assert clients(max_age=age) == {a1.token, a2.token}
    assert clients(min_age=45) == {a1b.token}
    assert clients(max_age=39) == {a2.token}
    assert clients(min_age=41, max_age=42) == {a1.token}  # the whole 40-44 band, not "41 to 42"

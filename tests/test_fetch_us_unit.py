"""fetch_us 순수 로직 단위 테스트 (네트워크 비의존, DB는 메모리)."""

import sqlite3

from fetch_us import build_records, init_db, instant_periods, save_records


def _fact(cik, val, end="2025-12-31", name="Acme"):
    return {"cik": cik, "entityName": name, "end": end, "val": val}


def _build(flows, instants=None):
    return {r["cik"]: r for r in build_records(flows, instants or {})}


def test_instant_periods_cover_every_fiscal_year_end():
    assert instant_periods(2025) == [
        "CY2025Q2I", "CY2025Q3I", "CY2025Q4I", "CY2026Q1I", "CY2026Q2I"]


def test_first_tag_wins_and_later_tag_fills_gap():
    r = _build({
        "Revenues": [_fact(1, 100)],
        "RevenueFromContractWithCustomerExcludingAssessedTax": [_fact(1, 90), _fact(2, 50)],
    })
    assert r[1]["revenue"] == 100
    assert r[2]["revenue"] == 50


def test_balance_uses_fiscal_year_end_not_calendar_year_end():
    r = _build(
        {"NetIncomeLoss": [_fact(1, 10, end="2025-09-27")]},
        {"Assets": [_fact(1, 500, end="2025-12-27"), _fact(1, 400, end="2025-09-27")]},
    )
    assert r[1]["total_assets"] == 400
    assert r[1]["fiscal_end"] == "2025-09-27"


def test_missing_value_is_none_not_zero():
    r = _build({"NetIncomeLoss": [_fact(1, 10)]})
    assert r[1]["revenue"] is None
    assert r[1]["total_debt"] is None


def test_company_with_only_balance_is_excluded():
    assert _build({}, {"Assets": [_fact(1, 500)]}) == {}


def test_liabilities_derived_from_equity_when_not_reported():
    flows = {"NetIncomeLoss": [_fact(1, 10)]}
    r = _build(flows, {"LiabilitiesAndStockholdersEquity": [_fact(1, 500)],
                       "StockholdersEquity": [_fact(1, 200)]})
    assert r[1]["total_debt"] == 300


def test_gross_profit_derived_from_cost():
    r = _build({"Revenues": [_fact(1, 100)], "CostOfRevenue": [_fact(1, 60)]})
    assert r[1]["gross_profit"] == 40


def test_save_is_idempotent_and_keeps_other_years():
    conn = init_db(sqlite3.connect(":memory:"))
    save_records(conn, 2024, build_records({"NetIncomeLoss": [_fact(1, 5)]}, {}))
    for val in (10, 11):
        save_records(conn, 2025, build_records({"NetIncomeLoss": [_fact(1, val)]}, {}))
    assert conn.execute(
        "SELECT bsns_year, net_income FROM financials ORDER BY 1").fetchall() == [("2024", 5), ("2025", 11)]
    assert conn.execute("SELECT cik, corp_name FROM companies").fetchall() == [(1, "Acme")]

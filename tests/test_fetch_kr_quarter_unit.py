"""한국 분기 변환 단위 테스트 (네트워크 비의존)."""

import sqlite3

from fetch_kr_quarter import extract, report_order, save_quarters, split_quarters

OP = "dart_OperatingIncomeLoss"
OCF = "ifrs-full_CashFlowsFromUsedInOperatingActivities"


def _row(sj, account_id, amount, add=None, name=""):
    return {"sj_div": sj, "account_id": account_id, "account_nm": name,
            "thstrm_amount": amount, "thstrm_add_amount": add}


def test_income_reads_three_month_and_cumulative():
    r = extract([_row("IS", OP, "4", "11")])
    assert r["three_month"]["operating_income"] == 4
    assert r["cumulative"]["operating_income"] == 11


def test_annual_amount_is_cumulative_when_add_is_blank():
    r = extract([_row("CIS", OP, "43", "")], annual=True)
    assert r["cumulative"]["operating_income"] == 43
    assert "operating_income" not in r["three_month"]


def test_cash_flow_amount_is_cumulative_and_capex_positive():
    r = extract([_row("CF", OCF, "33"),
                 _row("CF", "ifrs-full_PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities", "-5")])
    assert r["cumulative"] == {"operating_cash_flow": 33, "capex": 5}
    assert r["three_month"] == {}


def test_name_fallback_without_standard_id():
    r = extract([_row("CIS", "-표준계정코드 미사용-", "-7", "-9", "영업손실"),
                 _row("CIS", "-표준계정코드 미사용-", "3", "5", "분기순이익(손실)")])
    assert r["three_month"] == {"operating_income": -7, "net_income": 3}


def test_net_income_from_cash_flow_statement_is_ignored():
    assert "net_income" not in extract([_row("CF", "ifrs-full_ProfitLoss", "9")])["cumulative"]


def test_blank_amount_is_missing_not_zero():
    assert extract([_row("IS", OP, "", "")])["three_month"] == {}


def _report(cum, three=None, kind="CFS", balance=None):
    return {"kind": kind, "cumulative": cum, "three_month": three or {}, "balance": balance or {}}


def test_split_uses_reported_quarter_and_derives_rest():
    q = split_quarters({
        1: _report({"operating_income": 6, "operating_cash_flow": 16}, {"operating_income": 6}),
        2: _report({"operating_income": 11, "operating_cash_flow": 33}, {"operating_income": 5}),
        3: _report({"operating_income": 23, "operating_cash_flow": 56}, {"operating_income": 12}),
        4: _report({"operating_income": 43, "operating_cash_flow": 85}, balance={"total_assets": 500}),
    })
    assert [q[n]["operating_income"] for n in (1, 2, 3, 4)] == [6, 5, 12, 20]
    assert [q[n]["operating_cash_flow"] for n in (1, 2, 3, 4)] == [16, 17, 23, 29]
    assert q[4]["total_assets"] == 500


def test_missing_previous_or_mixed_basis_is_not_derived():
    q = split_quarters({1: _report({"operating_cash_flow": 5}), 3: _report({"operating_cash_flow": 9})})
    assert "operating_cash_flow" not in q[3]
    q = split_quarters({3: _report({"operating_income": 9}, kind="OFS"), 4: _report({"operating_income": 20})})
    assert "operating_income" not in q[4]


def test_newest_reports_are_fetched_first():
    assert report_order([2025, 2026], last=(2026, 3)) == [
        (2026, 3), (2026, 2), (2026, 1), (2025, 4), (2025, 3), (2025, 2), (2025, 1)]


def test_save_is_idempotent():
    conn = sqlite3.connect(":memory:")
    for value in (1, 2):
        save_quarters(conn, "000660", 2025, {1: {"revenue": value}})
    assert conn.execute("SELECT stock_code, period, revenue FROM quarters").fetchall() == [("000660", "2025Q1", 2)]

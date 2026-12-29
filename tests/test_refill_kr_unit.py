"""계정 ID 추출과 빈 값 채우기 단위 테스트 (네트워크 비의존)."""

import pandas as pd

from fetch_kr import fetch_detail_accounts, init_db
from refill_kr import fill_empty


class FakeDart:
    def __init__(self, rows):
        self.rows = rows

    def finstate_all(self, *a, **k):
        return pd.DataFrame(self.rows)


def _row(sj, name, amount, account_id="-표준계정코드 미사용-"):
    return {"sj_nm": sj, "account_nm": name, "account_id": account_id, "thstrm_amount": amount}


def _detail(*rows):
    return fetch_detail_accounts(FakeDart(list(rows)), "000660", 2025)


def test_operating_cash_flow_by_account_id():
    d = _detail(_row("현금흐름표", "영업활동으로부터의 현금흐름", "100",
                     "ifrs-full_CashFlowsFromUsedInOperatingActivities"))
    assert d["operating_cash_flow"] == d["quarterly_ocf"] == 100


def test_operating_cash_flow_by_name_variants_without_id():
    for name in ("영업활동현금흐름", "영업활동 현금흐름", "영업활동으로 인한 현금흐름", "Ⅰ. 영업활동으로인한현금흐름"):
        assert _detail(_row("현금흐름표", name, "100"))["operating_cash_flow"] == 100


def test_working_capital_change_is_not_operating_cash_flow():
    d = _detail(_row("현금흐름표", "영업활동으로 인한 자산부채의 변동", "5"),
                _row("현금흐름표", "영업활동으로 인한 현금흐름의 조정", "7"))
    assert "operating_cash_flow" not in d


def test_revenue_by_account_id():
    assert _detail(_row("손익계산서", "영업수익", "70", "ifrs-full_Revenue"))["quarterly_revenue"] == 70


def test_fill_only_empty_values():
    conn = init_db(":memory:")
    conn.execute("INSERT INTO financials (stock_code, bsns_year, revenue, operating_cash_flow, capex) "
                 "VALUES ('A', '2025', 50, 0, NULL)")
    fill_empty(conn, "A", "2025", {"revenue": 99, "operating_cash_flow": 10, "capex": 3, "unknown": 1})
    assert conn.execute("SELECT revenue, operating_cash_flow, capex FROM financials").fetchone() == (50, 10, 3)

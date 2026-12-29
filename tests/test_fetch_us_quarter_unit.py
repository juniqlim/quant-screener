"""미국 분기 변환 단위 테스트 (네트워크 비의존)."""

import sqlite3

from fetch_us import init_db, save_records
from fetch_us_quarter import annual_net_income, build_quarters, save_company, three_months


def _f(start, end, val, filed="2025-12-01"):
    return {"start": start, "end": end, "val": val, "filed": filed}


YTD = [_f("2025-01-01", "2025-03-31", 10), _f("2025-01-01", "2025-06-30", 30),
       _f("2025-01-01", "2025-09-30", 60), _f("2025-01-01", "2025-12-31", 100)]


def test_cumulative_is_split_into_quarters_including_q4():
    assert three_months(YTD) == {
        "2025-03-31": 10, "2025-06-30": 20, "2025-09-30": 30, "2025-12-31": 40}


def test_reported_quarter_beats_derived():
    assert three_months(YTD + [_f("2025-04-01", "2025-06-30", 21)])["2025-06-30"] == 21


def test_latest_filing_wins():
    facts = [_f("2025-01-01", "2025-03-31", 12, "2026-05-01"), _f("2025-01-01", "2025-03-31", 10, "2025-05-01")]
    assert three_months(facts) == {"2025-03-31": 12}


def test_twelve_and_sixteen_week_quarters():
    facts = [_f("2025-09-01", "2025-11-23", 4), _f("2025-09-01", "2026-02-15", 7),
             _f("2025-09-01", "2026-05-10", 11), _f("2025-09-01", "2026-08-30", 16)]
    assert list(three_months(facts).values()) == [4, 3, 4, 5]


def test_annual_alone_gives_no_quarter():
    assert three_months([YTD[-1]]) == {}


def _facts(**tags):
    return {"facts": {"us-gaap": {t: {"units": {"USD": f}} for t, f in tags.items()}}}


def test_build_quarters_joins_balance_and_filters_old():
    facts = _facts(NetIncomeLoss=YTD, Assets=[{"end": "2025-06-30", "val": 500, "filed": "2025-08-01"}])
    rows = build_quarters(1, facts, since="2025-06-01")
    assert [r["fiscal_end"] for r in rows] == ["2025-06-30", "2025-09-30", "2025-12-31"]
    assert rows[0]["net_income"] == 20 and rows[0]["total_assets"] == 500
    assert rows[1]["total_assets"] is None


def test_foreign_filer_without_us_gaap_is_empty():
    assert build_quarters(1, {"facts": {"ifrs-full": {}}}) == []


def test_annual_resave_keeps_ticker():
    conn = init_db(sqlite3.connect(":memory:"))
    record = dict.fromkeys(build_quarters(1, _facts(NetIncomeLoss=YTD))[0])
    record.update(cik=1, corp_name="Acme", fiscal_end="2025-12-31")
    save_records(conn, 2025, [record])
    save_company(conn, 1, {"tickers": ["ACM"], "exchanges": ["NYSE"], "sicDescription": "Steel"},
                 build_quarters(1, _facts(NetIncomeLoss=YTD)))
    save_records(conn, 2025, [record])
    assert conn.execute("SELECT ticker, exchange, sector FROM companies").fetchone() == ("ACM", "NYSE", "Steel")
    assert conn.execute("SELECT count(*) FROM quarters").fetchone() == (4,)


PROXY = {**_f("2025-01-01", "2025-12-31", 0.0035, "2026-04-20"), "form": "DEF 14A"}


def test_proxy_statement_does_not_override_financial_report():
    rows = build_quarters(1, _facts(NetIncomeLoss=YTD + [PROXY]))
    assert rows[-1]["net_income"] == 40


def test_annual_net_income_ignores_proxy_statement():
    assert annual_net_income(_facts(NetIncomeLoss=YTD + [PROXY])) == {"2025-12-31": 100}


def test_save_company_corrects_annual_net_income():
    conn = init_db(sqlite3.connect(":memory:"))
    conn.execute("INSERT INTO companies (cik) VALUES (1)")
    conn.execute("INSERT INTO financials (cik, bsns_year, fiscal_end, net_income) VALUES (1, '2025', '2025-12-31', 0)")
    save_company(conn, 1, {"tickers": [], "exchanges": []}, [], {"2025-12-31": 100})
    assert conn.execute("SELECT net_income FROM financials").fetchone() == (100,)

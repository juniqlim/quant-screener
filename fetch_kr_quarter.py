"""DART 분기·반기·3분기·사업보고서로 분기별 재무를 만들어 kr.db의 quarters에 저장한다(원).

usage: python fetch_kr_quarter.py 2023 2024 2025 2026 [--build]

- 손익·현금흐름은 3개월 값, 재무상태표는 분기말 값. 공시에 없는 값은 NULL.
- 4분기 = 연간 - 3분기 누적. 현금흐름은 누적 공시라 직전 분기 누적을 뺀다.
- 최신 분기부터 받는다. 일일 한도로 멈추면 다음 날 같은 명령으로 이어 받는다.
- --build: 새로 받지 않고 raw_kr.db에 있는 것만으로 quarters를 만든다.
"""
import json
import re
import sqlite3
import sys
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date

from dart_archive import RAW_DB_PATH, DartArchive, DartLimitExceeded
from fetch_kr import DB_PATH, OCF_ID, OCF_NAME

REPORTS = {1: "11013", 2: "11012", 3: "11014", 4: "11011"}
INCOME = {
    "revenue": ("ifrs-full_Revenue", r"^(매출액|수익\(매출액\)|영업수익|매출)$"),
    "gross_profit": ("ifrs-full_GrossProfit", r"^매출총(이익|손실)"),
    "operating_income": ("dart_OperatingIncomeLoss", r"^영업(이익|손실)"),
    "net_income": ("ifrs-full_ProfitLoss", r"^(당기|분기|반기)순(이익|손실)(\(손실\)|\(이익\))?$"),
}
CASH = {
    "operating_cash_flow": (OCF_ID, OCF_NAME.pattern),
    "capex": ("ifrs-full_PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities", r"^유형자산의(취득|증가)$"),
}
BALANCE = {
    "total_assets": ("ifrs-full_Assets", r"^자산총계$"),
    "current_assets": ("ifrs-full_CurrentAssets", r"^유동자산$"),
    "current_liabilities": ("ifrs-full_CurrentLiabilities", r"^유동부채$"),
    "total_debt": ("ifrs-full_Liabilities", r"^부채총계$"),
    "equity": ("ifrs-full_Equity", r"^자본총계$"),
    "cash": ("ifrs-full_CashAndCashEquivalents", r"^현금및현금성자산$"),
}
COLUMNS = [*INCOME, *CASH, *BALANCE]


def _amount(value):
    text = str(value if value is not None else "").replace(",", "").strip()
    return int(text) if re.fullmatch(r"-?\d+", text) else None


def _find(rows, statements, account_id, name_pattern):
    """표준 계정 ID 우선, 없으면 이름으로 찾은 행."""
    rows = [r for r in rows if r["sj_div"] in statements]
    for match in (lambda r: r["account_id"] == account_id,
                  lambda r: re.search(name_pattern, re.sub(r"\s", "", r["account_nm"]))):
        for r in rows:
            if match(r) and _amount(r["thstrm_amount"]) is not None:
                return r
    return None


def extract(rows, annual=False):
    """보고서 한 건의 전체 계정 → 3개월 값, 누적 값, 기말 잔액."""
    result = {"three_month": {}, "cumulative": {}, "balance": {}}
    for column, spec in INCOME.items():
        r = _find(rows, ("IS", "CIS"), *spec)
        if not r:
            continue
        amount, total = _amount(r["thstrm_amount"]), _amount(r.get("thstrm_add_amount"))
        if annual:
            result["cumulative"][column] = amount
        else:
            result["three_month"][column] = amount
            if total is not None:
                result["cumulative"][column] = total
    for column, spec in CASH.items():
        if r := _find(rows, ("CF",), *spec):
            amount = _amount(r["thstrm_amount"])
            result["cumulative"][column] = abs(amount) if column == "capex" else amount
    for column, spec in BALANCE.items():
        if r := _find(rows, ("BS",), *spec):
            result["balance"][column] = _amount(r["thstrm_amount"])
    return result


def split_quarters(reports):
    """{분기: 보고서 추출값} → {분기: 3개월 손익·현금흐름 + 잔액}. 연결과 별도는 서로 빼지 않는다."""
    result = {}
    for n, report in reports.items():
        values = {**report["balance"], **report["three_month"]}
        before = reports.get(n - 1)
        for column, total in report["cumulative"].items():
            if column in values:
                continue
            if n == 1:
                values[column] = total
            elif before and before["kind"] == report["kind"] and column in before["cumulative"]:
                values[column] = total - before["cumulative"][column]
        result[n] = values
    return result


def report_order(years, last):
    """받을 (연도, 분기) 목록. 최신부터."""
    return sorted(((y, q) for y in years for q in REPORTS if (y, q) <= last), reverse=True)


def last_due_report(today):
    """제출 기한(분기 45일, 사업보고서 90일)이 지난 가장 최근 보고서."""
    y = today.year
    for due, report in ((date(y, 11, 15), (y, 3)), (date(y, 8, 15), (y, 2)),
                        (date(y, 5, 16), (y, 1)), (date(y, 4, 1), (y - 1, 4))):
        if today >= due:
            return report
    return (y - 1, 3)


def save_quarters(conn, stock_code, year, quarters):
    conn.execute(f"""CREATE TABLE IF NOT EXISTS quarters (stock_code TEXT, period TEXT,
        {', '.join(f'{c} INTEGER' for c in COLUMNS)}, PRIMARY KEY (stock_code, period))""")
    conn.executemany(
        f"INSERT OR REPLACE INTO quarters VALUES ({', '.join('?' * (len(COLUMNS) + 2))})",
        [(stock_code, f"{year}Q{n}", *(v.get(c) for c in COLUMNS)) for n, v in quarters.items()])


def fetch_report(archive, stock_code, year, quarter, kinds):
    for kind in kinds:
        if not archive.finstate_all(stock_code, year, reprt_code=REPORTS[quarter], fs_div=kind).empty:
            return True
    return False


def fetch(years):
    import opendartreader
    from fetch_kr import get_api_key
    archive = DartArchive(opendartreader.OpenDartReader(get_api_key()))
    raw = sqlite3.connect(RAW_DB_PATH)
    separate = {r[0] for r in raw.execute("""SELECT stock_code FROM responses WHERE kind IN ('CFS', 'OFS')
        GROUP BY stock_code HAVING max(kind = 'CFS') = 0""")}  # 별도재무제표만 내는 회사
    conn = sqlite3.connect(DB_PATH)
    for year, quarter in report_order(years, last_due_report(date.today())):
        listed = [r[0] for r in conn.execute("""SELECT f.stock_code FROM financials f JOIN companies USING (stock_code)
            WHERE bsns_year IN (?, '2026Q1', '2025') GROUP BY 1 ORDER BY max(market_cap) DESC""", (str(year),))]
        have = {r[0] for r in raw.execute("""SELECT stock_code FROM responses
            WHERE bsns_year = ? AND reprt_code = ? AND kind IN ('CFS', 'OFS')""", (year, REPORTS[quarter]))}
        targets = [sc for sc in listed if sc not in have]
        found = failed = 0
        with ThreadPoolExecutor(max_workers=5) as executor:
            futures = [executor.submit(fetch_report, archive, sc, year, quarter,
                                       ("OFS", "CFS") if sc in separate else ("CFS", "OFS")) for sc in targets]
            for future in as_completed(futures):
                try:
                    found += future.result()
                except DartLimitExceeded:
                    executor.shutdown(cancel_futures=True)
                    print(f"DART 일일 한도 초과: {year}Q{quarter}에서 중단", flush=True)
                    return
                except Exception as e:
                    failed += 1
                    if failed <= 3:
                        print(f"오류 {type(e).__name__}", flush=True)
        print(f"{year}Q{quarter}: 신규 {found} / 대상 {len(targets)} (보관 {len(have)}, 오류 {failed})", flush=True)


def build(years):
    raw = sqlite3.connect(RAW_DB_PATH)
    conn = sqlite3.connect(DB_PATH, timeout=60)
    number = {code: n for n, code in REPORTS.items()}
    for year in years:
        companies = {}
        for sc, code, kind, body in raw.execute("""SELECT stock_code, reprt_code, kind, body FROM responses
                WHERE bsns_year = ? AND kind IN ('CFS', 'OFS') ORDER BY kind DESC""", (year,)):  # CFS가 OFS를 덮는다
            n = number[code]
            companies.setdefault(sc, {})[n] = {
                "kind": kind, **extract(json.loads(zlib.decompress(body)), annual=n == 4)}
        with conn:
            for sc, reports in companies.items():
                save_quarters(conn, sc, year, split_quarters(reports))
        print(f"{year}: {len(companies)}개 회사 분기 저장", flush=True)


def main():
    years = [int(a) for a in sys.argv[1:] if a.isdigit()]
    if not years:
        raise SystemExit(__doc__)
    if "--build" not in sys.argv:
        fetch(years)
    build(years)


if __name__ == "__main__":
    main()

"""SEC EDGAR frames API로 미국 기업의 연간 재무제표를 연도 단위로 일괄 수집해 us.db에 저장.

usage: python3 fetch_us.py 2023 2024 2025

- 금액은 달러. 공시에 없는 값은 NULL(0 아님).
- bsns_year는 SEC의 달력연도 분류(예: 2026-01 결산 NVDA → 2025). 실제 결산일은 fiscal_end.
- total_debt는 kr.db와 같이 부채총계다.
"""
import gzip
import json
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

API = "https://data.sec.gov/api/xbrl/frames/us-gaap/{}/USD/{}.json"
DB_PATH = Path(__file__).parent / "us.db"

# 컬럼 → 태그. 앞 태그 우선, 없는 회사만 뒤 태그로 채운다.
FLOW_TAGS = {
    "revenue": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
                "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet",
                "RevenuesNetOfInterestExpense"],
    "cost_of_revenue": ["CostOfRevenue", "CostOfGoodsAndServicesSold"],
    "gross_profit": ["GrossProfit"],
    "operating_income": ["OperatingIncomeLoss"],
    "net_income": ["NetIncomeLoss", "ProfitLoss"],
    "operating_cash_flow": ["NetCashProvidedByUsedInOperatingActivities",
                            "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"],
    "depreciation": ["DepreciationDepletionAndAmortization",
                     "DepreciationAmortizationAndAccretionNet", "Depreciation"],
    "tax_expense": ["IncomeTaxExpenseBenefit"],
    "interest_expense": ["InterestExpense", "InterestExpenseNonoperating"],
}
INSTANT_TAGS = {
    "total_assets": ["Assets"],
    "current_assets": ["AssetsCurrent"],
    "current_liabilities": ["LiabilitiesCurrent"],
    "cash": ["CashAndCashEquivalentsAtCarryingValue",
             "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"],
    "tangible_assets": ["PropertyPlantAndEquipmentNet"],
    "total_debt": ["Liabilities"],
    "equity": ["StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
               "StockholdersEquity"],
    "liabilities_and_equity": ["LiabilitiesAndStockholdersEquity"],
    "short_term_borrowings": ["DebtCurrent", "LongTermDebtCurrent", "ShortTermBorrowings"],
    "long_term_borrowings": ["LongTermDebtNoncurrent", "LongTermDebt"],
    "retained_earnings": ["RetainedEarningsAccumulatedDeficit"],
}
HELPERS = ("cost_of_revenue", "liabilities_and_equity")  # 계산에만 쓰고 저장하지 않음
COLUMNS = [c for c in (*FLOW_TAGS, *INSTANT_TAGS) if c not in HELPERS]
END_BASIS = ("net_income", "operating_cash_flow", "revenue")  # 결산일을 정하는 항목


def instant_periods(year):
    """SEC의 연도 분류상 결산일이 놓일 수 있는 모든 분기말."""
    return [f"CY{year}Q{q}I" for q in (2, 3, 4)] + [f"CY{year + 1}Q{q}I" for q in (1, 2)]


def index_facts(tag_map, facts):
    """{컬럼: {(cik, 결산일): 값}}"""
    result = {}
    for column, tags in tag_map.items():
        values = result[column] = {}
        for tag in tags:
            for f in facts.get(tag, []):
                values.setdefault((f["cik"], f["end"]), f["val"])
    return result


def make_record(values, cik, end):
    r = {column: v.get((cik, end)) for column, v in values.items()}
    cost, both = (r.pop(h) for h in HELPERS)
    if r["gross_profit"] is None and None not in (r["revenue"], cost):
        r["gross_profit"] = r["revenue"] - cost
    if r["total_debt"] is None and None not in (both, r["equity"]):
        r["total_debt"] = both - r["equity"]
    return {"cik": cik, "fiscal_end": end, **r}


def build_records(flows, instants):
    """{태그: [fact]} 두 묶음 → 회사별 레코드. 재무상태표는 손익의 결산일과 같은 날짜만 쓴다."""
    names = {f["cik"]: f["entityName"] for facts in flows.values() for f in facts}
    values = {**index_facts(FLOW_TAGS, flows), **index_facts(INSTANT_TAGS, instants)}
    ends = {}
    for column in END_BASIS:
        for cik, end in values[column]:
            ends.setdefault(cik, end)

    return [{"corp_name": names[cik], **make_record(values, cik, end)} for cik, end in ends.items()]


def init_db(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS companies (cik INTEGER PRIMARY KEY, corp_name TEXT, updated_at TEXT)")
    existing = {row[1] for row in conn.execute("PRAGMA table_info(companies)")}
    for column in ("ticker", "exchange", "sector", "quarters_fetched_at"):
        if column not in existing:
            conn.execute(f"ALTER TABLE companies ADD COLUMN {column} TEXT")
    conn.execute(f"""CREATE TABLE IF NOT EXISTS quarters (
        cik INTEGER, fiscal_end TEXT, {', '.join(f'{c} INTEGER' for c in COLUMNS)},
        PRIMARY KEY (cik, fiscal_end))""")
    conn.execute(f"""CREATE TABLE IF NOT EXISTS financials (
        cik INTEGER, bsns_year TEXT, fiscal_end TEXT,
        {', '.join(f'{c} INTEGER' for c in COLUMNS)}, updated_at TEXT,
        PRIMARY KEY (cik, bsns_year))""")
    return conn


def save_records(conn, year, records):
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    fields = ["cik", "bsns_year", "fiscal_end", *COLUMNS, "updated_at"]
    rows = [{**r, "bsns_year": str(year), "updated_at": now} for r in records]
    with conn:
        conn.executemany(
            "INSERT INTO companies (cik, corp_name, updated_at) VALUES (:cik, :corp_name, :updated_at) "
            "ON CONFLICT (cik) DO UPDATE SET corp_name = excluded.corp_name, updated_at = excluded.updated_at", rows)
        conn.executemany(
            f"INSERT OR REPLACE INTO financials ({', '.join(fields)}) "
            f"VALUES ({', '.join(':' + f for f in fields)})", rows)


def fetch_frame(tag, period):
    """한 태그·기간의 전 회사 fact. 해당 기간에 쓰이지 않은 태그(404)는 빈 목록."""
    response = get_json(API.format(tag, period))
    return response["data"] if response else []


def get_json(url, retries=3):
    """SEC JSON. 없는 자료(404)는 None."""
    req = urllib.request.Request(url, headers={"User-Agent": "stock-screener/1.0", "Accept-Encoding": "gzip"})
    for attempt in range(retries):
        time.sleep(0.2)  # SEC 한도: 초당 10회
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                body = r.read()
                return json.loads(gzip.decompress(body) if r.headers.get("Content-Encoding") == "gzip" else body)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code < 500 or attempt == retries - 1:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == retries - 1:
                raise
        time.sleep(2 ** attempt)


def fetch_year(year):
    flows = {t: fetch_frame(t, f"CY{year}") for tags in FLOW_TAGS.values() for t in tags}
    instants = {t: [f for p in instant_periods(year) for f in fetch_frame(t, p)]
                for tags in INSTANT_TAGS.values() for t in tags}
    return build_records(flows, instants)


def main():
    years = [int(y) for y in sys.argv[1:]]
    if not years:
        raise SystemExit(__doc__)
    conn = init_db(sqlite3.connect(DB_PATH))
    for year in years:
        records = fetch_year(year)
        save_records(conn, year, records)
        print(f"{year}: {len(records)}개 회사 저장", flush=True)
    conn.close()


if __name__ == "__main__":
    main()

"""us.db의 상장사에 티커와 분기 재무를 채운다. SEC 회사별 전체 이력(companyfacts)을 쓴다.

usage: python3 fetch_us_quarter.py [시작일=2023-01-01]

- quarters 테이블의 손익·현금흐름은 3개월 값, 재무상태표는 분기말 값(달러).
- 누적으로만 공시된 값(현금흐름, 4분기)은 같은 날 시작한 누적끼리 빼서 구한다.
- 중단되면 같은 날 다시 실행할 때 받은 회사는 건너뛴다.
"""
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date

from fetch_us import (COLUMNS, DB_PATH, END_BASIS, FLOW_TAGS, INSTANT_TAGS, get_json, index_facts,
                      init_db, make_record)

FACTS = "https://data.sec.gov/api/xbrl/companyfacts/CIK{:010d}.json"
SUBMISSIONS = "https://data.sec.gov/submissions/CIK{:010d}.json"


def _is_quarter(start, end):
    return 75 <= (date.fromisoformat(end) - date.fromisoformat(start)).days <= 125  # 12~16주 분기 포함


def three_months(facts):
    """{분기말: 3개월 값}. 직접 공시한 3개월 값이 누적 차감보다 우선."""
    latest = {(f["start"], f["end"]): f["val"] for f in sorted(facts, key=lambda f: f["filed"]) if "start" in f}
    by_start = {}
    for (start, end), val in latest.items():
        by_start.setdefault(start, []).append((end, val))
    derived = {}
    for points in by_start.values():
        points.sort()
        for (end0, val0), (end, val) in zip(points, points[1:]):
            if _is_quarter(end0, end):
                derived[end] = val - val0
    direct = {end: val for (start, end), val in latest.items() if _is_quarter(start, end)}
    return dict(sorted({**derived, **direct}.items()))


def usd_facts(companyfacts, tag):
    """달러 fact. 주주총회 안내문(DEF 14A 등)은 단위가 틀린 순이익이 섞여 있어 뺀다."""
    facts = companyfacts["facts"].get("us-gaap", {}).get(tag, {}).get("units", {}).get("USD", [])
    return [f for f in facts if not f.get("form", "").startswith(("DEF", "PRE"))]


def annual_net_income(companyfacts):
    """{결산일: 연간 순이익}. frames API의 연간 값은 안내문 값으로 오염될 수 있어 바로잡는 데 쓴다."""
    result = {}
    for tag in reversed(FLOW_TAGS["net_income"]):
        for f in sorted(usd_facts(companyfacts, tag), key=lambda f: f["filed"]):
            if "start" in f and 350 <= (date.fromisoformat(f["end"]) - date.fromisoformat(f["start"])).days <= 380:
                result[f["end"]] = f["val"]
    return result


def build_quarters(cik, companyfacts, since="2023-01-01"):
    def usd(tag):
        return usd_facts(companyfacts, tag)

    flows = {t: [{"cik": cik, "end": e, "val": v} for e, v in three_months(usd(t)).items()]
             for tags in FLOW_TAGS.values() for t in tags}
    instants = {t: [{**f, "cik": cik} for f in sorted(usd(t), key=lambda f: f["filed"], reverse=True)]
                for tags in INSTANT_TAGS.values() for t in tags}
    values = {**index_facts(FLOW_TAGS, flows), **index_facts(INSTANT_TAGS, instants)}
    ends = {end for column in END_BASIS for _, end in values[column] if end >= since}
    return [make_record(values, cik, end) for end in sorted(ends)]


def save_company(conn, cik, submission, rows, annual=None):
    fields = ["cik", "fiscal_end", *COLUMNS]
    with conn:
        conn.execute("UPDATE companies SET ticker=?, exchange=?, sector=?, quarters_fetched_at=? WHERE cik=?",
                     ((submission["tickers"] or [None])[0], (submission["exchanges"] or [None])[0],
                      submission.get("sicDescription"), date.today().isoformat(), cik))
        conn.executemany("UPDATE financials SET net_income = ? WHERE cik = ? AND fiscal_end = ?",
                         [(val, cik, end) for end, val in (annual or {}).items()])
        conn.executemany(f"INSERT OR REPLACE INTO quarters ({', '.join(fields)}) "
                         f"VALUES ({', '.join(':' + f for f in fields)})", rows)


def fetch_company(cik, since):
    submission = get_json(SUBMISSIONS.format(cik)) or {"tickers": [], "exchanges": []}
    facts = get_json(FACTS.format(cik)) if submission["tickers"] else None  # 비상장사는 분기를 받지 않음
    if not facts:
        return submission, []
    return submission, build_quarters(cik, facts, since), annual_net_income(facts)


def main():
    since = sys.argv[1] if len(sys.argv) > 1 else "2023-01-01"
    conn = init_db(sqlite3.connect(DB_PATH))
    ciks = [r[0] for r in conn.execute(
        "SELECT cik FROM companies WHERE quarters_fetched_at IS NULL OR quarters_fetched_at < ?",
        (date.today().isoformat(),))]
    failed = 0
    with ThreadPoolExecutor(max_workers=3) as executor:
        futures = {executor.submit(fetch_company, cik, since): cik for cik in ciks}
        for i, future in enumerate(as_completed(futures), 1):
            try:
                save_company(conn, futures[future], *future.result())
            except Exception as e:
                failed += 1
                print(f"실패 CIK {futures[future]}: {e!r}", flush=True)
            if i % 500 == 0:
                print(f"{i}/{len(ciks)} (실패 {failed})", flush=True)
    print(f"완료 {len(ciks) - failed}개, 실패 {failed}개", flush=True)


if __name__ == "__main__":
    main()

"""kr.db에서 비어 있는 재무 값을 DART에서 다시 받아 채운다. 이미 있는 값은 바꾸지 않는다.

usage: python refill_kr.py 2023 2024 2025
한도 초과로 멈추면 다음 날 같은 명령으로 이어서 받는다(받은 원본은 raw_kr.db에 남는다).
"""
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

import opendartreader

from dart_archive import DartArchive, DartLimitExceeded
from fetch_kr import (_db_now, fetch_detail_accounts, fetch_finstate, get_api_key, init_db,
                      resolve_period_config)


def fill_empty(conn, stock_code, storage_key, info):
    columns = {row[1] for row in conn.execute("PRAGMA table_info(financials)")}
    values = {c: v for c, v in info.items() if c in columns and v}
    if not values:
        return
    sets = ", ".join(f"{c} = COALESCE(NULLIF({c}, 0), :{c})" for c in values)
    conn.execute(f"UPDATE financials SET {sets}, updated_at = :now WHERE stock_code = :sc AND bsns_year = :key",
                 {**values, "now": _db_now(), "sc": stock_code, "key": storage_key})


def fetch_info(dart, stock_code, config, has_main):
    args = (dart, stock_code, config["bsns_year"], config["reprt_code"])
    info = {} if has_main else (fetch_finstate(*args) or {})
    info.update(fetch_detail_accounts(*args))
    if not info.get("revenue"):
        info["revenue"] = info.get("quarterly_revenue")
    return info


def main():
    periods = sys.argv[1:]
    if not periods:
        raise SystemExit(__doc__)
    conn = init_db()
    dart = DartArchive(opendartreader.OpenDartReader(get_api_key()))
    for period in periods:
        config = resolve_period_config(period)
        targets = conn.execute(
            "SELECT f.stock_code, f.operating_income IS NOT NULL FROM financials f JOIN companies USING (stock_code) "
            "WHERE bsns_year = ? ORDER BY market_cap DESC", (period,)).fetchall()
        done = empty = 0
        with ThreadPoolExecutor(max_workers=5) as executor:
            futures = {executor.submit(fetch_info, dart, sc, config, has): sc for sc, has in targets}
            try:
                for future in as_completed(futures):
                    info = future.result()
                    fill_empty(conn, futures[future], period, info)
                    done += 1
                    empty += not any(info.values())
                    if done % 200 == 0:
                        conn.commit()
                        print(f"{period}: {done}/{len(targets)} (응답 없음 {empty})", flush=True)
            except DartLimitExceeded:
                executor.shutdown(cancel_futures=True)
                conn.commit()
                raise SystemExit(f"DART 일일 한도 초과: {period} {done}/{len(targets)}에서 중단")
        conn.commit()
        print(f"{period}: 완료 {done}개 (응답 없음 {empty})", flush=True)


if __name__ == "__main__":
    main()

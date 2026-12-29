"""DART 재무제표 응답을 원본 그대로 보관하고, 보관본이 있으면 다시 받지 않는다."""
import json
import sqlite3
import threading
import time
import zlib
from datetime import datetime
from pathlib import Path

import pandas as pd
import requests

RAW_DB_PATH = Path(__file__).parent / "raw_kr.db"
API = "https://opendart.fss.or.kr/api/{}.json"


class DartLimitExceeded(Exception):
    """일일 호출 한도 초과. 다음 날 다시 실행하면 보관본 다음부터 이어진다."""


def _http_get(endpoint, params):
    r = requests.get(API.format(endpoint), params=params, timeout=30)
    r.raise_for_status()
    return r.json()


class DartArchive:
    """OpenDartReader의 finstate/finstate_all과 같은 형태로 쓰는 보관 계층."""

    def __init__(self, dart, path=RAW_DB_PATH, get=_http_get, delay=0.7):
        self._api_key, self._get, self._delay = dart.api_key, get, delay
        # find_corp_code는 영문이 섞인 종목코드(0126Z0)를 회사명으로 취급해 못 찾는다
        self._corp_codes = dict(zip(dart.corp_codes["stock_code"], dart.corp_codes["corp_code"]))
        self._lock = threading.Lock()
        self._limited = False
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.execute("""CREATE TABLE IF NOT EXISTS responses (
            stock_code TEXT, bsns_year INTEGER, reprt_code TEXT, kind TEXT,
            body BLOB, fetched_at TEXT,
            PRIMARY KEY (stock_code, bsns_year, reprt_code, kind))""")

    def finstate(self, stock_code, bsns_year, reprt_code="11011"):
        return self._load("fnlttSinglAcnt", "MAIN", stock_code, bsns_year, reprt_code)

    def finstate_all(self, stock_code, bsns_year, reprt_code="11011", fs_div="CFS"):
        return self._load("fnlttSinglAcntAll", fs_div, stock_code, bsns_year, reprt_code, fs_div=fs_div)

    def _load(self, endpoint, kind, stock_code, bsns_year, reprt_code, **extra):
        key = (stock_code, int(bsns_year), reprt_code, kind)
        with self._lock:
            row = self._conn.execute(
                "SELECT body FROM responses WHERE stock_code=? AND bsns_year=? AND reprt_code=? AND kind=?",
                key).fetchone()
        if row:
            return pd.DataFrame(json.loads(zlib.decompress(row[0])))
        rows = self._request(endpoint, {
            "crtfc_key": self._api_key, "corp_code": self._corp_codes[stock_code],
            "bsns_year": bsns_year, "reprt_code": reprt_code, **extra})
        if rows:
            body = zlib.compress(json.dumps(rows, ensure_ascii=False).encode())
            with self._lock, self._conn:
                self._conn.execute("INSERT OR REPLACE INTO responses VALUES (?,?,?,?,?,?)",
                                   (*key, body, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        return pd.DataFrame(rows)

    def _request(self, endpoint, params):
        if self._limited:
            raise DartLimitExceeded()
        response = self._get(endpoint, params)
        time.sleep(self._delay)
        status = response.get("status")
        if status == "020":
            self._limited = True
            raise DartLimitExceeded()
        if status == "013":  # 조회된 데이터 없음
            return []
        if status != "000":
            raise RuntimeError(f"DART 오류 {status}: {response.get('message')}")
        return response["list"]

"""DART 원본 보관 단위 테스트 (네트워크 비의존)."""

import pandas as pd
import pytest

from dart_archive import DartArchive, DartLimitExceeded


class FakeDart:
    api_key = "k"
    corp_codes = pd.DataFrame({"stock_code": ["000660", "0126Z0"], "corp_code": ["00164779", "01965324"]})


def _archive(responses, path=":memory:"):
    calls = []

    def get(endpoint, params):
        calls.append((endpoint, params))
        return responses.pop(0)

    return DartArchive(FakeDart(), path, get=get, delay=0), calls


OK = {"status": "000", "list": [{"account_nm": "매출액", "thstrm_amount": "10"}]}


def test_second_request_is_served_from_archive():
    archive, calls = _archive([OK])
    first = archive.finstate_all("000660", 2025, reprt_code="11011", fs_div="CFS")
    second = archive.finstate_all("000660", 2025, reprt_code="11011", fs_div="CFS")
    assert len(calls) == 1
    assert first.to_dict("records") == second.to_dict("records") == OK["list"]


def test_consolidated_and_separate_are_kept_apart():
    archive, calls = _archive([OK, OK, OK])
    archive.finstate_all("000660", 2025, fs_div="CFS")
    archive.finstate_all("000660", 2025, fs_div="OFS")
    archive.finstate("000660", 2025)
    assert len(calls) == 3


def test_no_data_is_empty_and_asked_again():
    archive, calls = _archive([{"status": "013"}, OK])
    assert archive.finstate("000660", 2025).empty
    assert not archive.finstate("000660", 2025).empty


def test_limit_raises_and_stops_further_calls():
    archive, calls = _archive([{"status": "020"}])
    for _ in range(2):
        with pytest.raises(DartLimitExceeded):
            archive.finstate("000660", 2025)
    assert len(calls) == 1


def test_other_error_is_not_mistaken_for_no_data():
    archive, _ = _archive([{"status": "800", "message": "점검"}])
    with pytest.raises(RuntimeError, match="800"):
        archive.finstate("000660", 2025)


def test_archive_survives_reopen(tmp_path):
    path = tmp_path / "raw.db"
    _archive([OK], path)[0].finstate("000660", 2025)
    archive, calls = _archive([], path)
    assert not archive.finstate("000660", 2025).empty
    assert calls == []


def test_alphanumeric_stock_code_is_resolved():
    archive, calls = _archive([OK])
    archive.finstate("0126Z0", 2025)
    assert calls[0][1]["corp_code"] == "01965324"

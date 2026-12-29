import pytest

from generate_html import is_fcf_distorted
from screener import is_financial_name


@pytest.mark.parametrize("name", [
    "흥국화재", "현대해상", "한화생명", "코리안리", "한국토지신탁", "DB손해보험", "교보증권", "카카오뱅크",
])
def test_financial_company(name):
    assert is_financial_name(name)
    assert is_fcf_distorted(name)


@pytest.mark.parametrize("name", ["JW생명과학", "미래생명자원", "인포뱅크", "삼성전자"])
def test_non_financial_company(name):
    assert not is_financial_name(name)
    assert not is_fcf_distorted(name)

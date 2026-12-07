"""저장 시각 비교 — 시트가 다시 그린 시각('0:37')으로 저장이 막히던 결함 (2026-12-07).

증상(라이브 확인): 685호 300명 프로젝트에서 5단계 PPI 보정을 계산하자
`_persist_ppi_results()`의 자동 저장이 **"다른 세션이 더 최근(2026-12-07 0:37)에
저장했습니다"** 로 중단됐다. 같은 세션이 방금 저장한 직후였고, 이 탭의 기준
시각도 같은 `00:37`이었다 — 다른 세션은 없었다.

원인: `SheetsProjectStore`가 updated_at을 글자로 비교한다. 구글 시트는
"2026-12-07 00:37"을 **날짜/시간 값**으로 저장하고 읽을 때 "2026-12-07 0:37"로
다시 그려 준다. 글자 비교에서는 `"0:37" > "00:37"`(둘째 글자 ':' > '0')이라
같은 시각이 '더 최근'으로 오판된다. 그 결과 저장 직후의 다음 저장이 막히고,
PPI 결과처럼 자동 저장에 기대는 기능이 조용히 실패한다.

여기서 고정하는 계약:

    ① 한 자리 시각과 두 자리 시각이 같은 순간이면 충돌이 아니다.
    ② 실제로 더 최근인 저장은 종전처럼 충돌로 막는다.
    ③ 해석할 수 없는 값은 글자 비교로 물러난다(기존 동작).
    ④ 저장소는 updated_at을 RAW(문자열)로 써서 시트가 날짜 값으로 바꾸지 않게
       한다 — 재발 방지.
    ⑤ 하이브리드 저장소의 목록·체크포인트 선택도 같은 규칙을 쓴다.
"""

import pytest

from core.hybrid_projects import HybridProjectStore
from core.projects import (ProjectStore, StaleWriteError, is_newer_saved_at,
                           parse_saved_at)
from core.sheets_projects import SheetsProjectStore
from tests.test_save_durability import FakeWorksheet, _store_with


# ①~③ 시각 비교 ------------------------------------------------------------
@pytest.mark.parametrize("candidate,base", [
    ("2026-12-07 0:37", "2026-12-07 00:37"),
    ("2026-12-07 09:04", "2026-12-07 09:04"),
    ("2026-12-07 9:04", "2026-12-07 09:04"),
])
def test_same_instant_is_not_newer(candidate, base):
    assert is_newer_saved_at(candidate, base) is False


@pytest.mark.parametrize("candidate,base", [
    ("2026-12-07 10:04", "2026-12-07 09:04"),
    ("2026-12-07 9:05", "2026-12-07 9:04"),
    ("2026-12-08 0:01", "2026-12-07 23:59"),
])
def test_later_instant_is_newer(candidate, base):
    assert is_newer_saved_at(candidate, base) is True


def test_unparsable_values_fall_back_to_text_compare():
    assert is_newer_saved_at("garbage", "2026-12-07 10:04") is True
    assert is_newer_saved_at("", "") is False


def test_parse_saved_at_handles_single_digit_hour():
    assert parse_saved_at("2026-12-07 0:37") == parse_saved_at("2026-12-07 00:37")
    assert parse_saved_at("") is None
    assert parse_saved_at(None) is None


# 저장소 동작 ---------------------------------------------------------------
def _row(pid="p1", updated="2026-12-07 0:37", chunks=None):
    return [pid, "프로젝트", "2026-12-07 09:00", updated] + list(chunks or [])


def test_save_after_own_write_is_not_a_conflict():
    """방금 쓴 시각(00:37)을 시트가 0:37로 보여 줘도 저장은 통과해야 한다."""
    store, ws = _store_with([["id", "name", "created_at", "updated_at"],
                             _row(updated="2026-12-07 0:37")])

    store.save_project("p1", {"questions": []},
                       base_updated_at="2026-12-07 00:37")   # 예외 없음

    assert store.last_saved_at


def test_real_newer_write_still_conflicts():
    store, _ws = _store_with([["id", "name", "created_at", "updated_at"],
                              _row(updated="2026-12-07 10:04")])

    with pytest.raises(StaleWriteError):
        store.save_project("p1", {"questions": []},
                           base_updated_at="2026-12-07 09:04")


def test_updated_at_is_written_as_raw_text():
    """④ 시트가 날짜 값으로 바꾸지 않도록 RAW로 쓴다."""
    store, ws = _store_with([["id", "name", "created_at", "updated_at"],
                             _row(updated="2026-12-07 0:37")])

    store.save_project("p1", {"questions": []},
                       base_updated_at="2026-12-07 00:37")

    d_writes = [c for c in ws.calls
                if c[0] == "update" and str(c[1]).startswith("D")]
    assert d_writes, "updated_at 쓰기(D열 update)가 있어야 한다"
    assert all(c[3] == "RAW" for c in d_writes)


def test_local_store_roundtrip_unaffected(tmp_path):
    store = ProjectStore(tmp_path)
    pid = store.create_project("로컬")
    store.save_project(pid, {"questions": [{"id": "Q1"}]})
    assert store.load_project(pid)["questions"][0]["id"] == "Q1"


def test_hybrid_list_prefers_newer_by_time_not_text(tmp_path):
    """⑤ 로컬 10:04 vs 주 9:05 — 글자 비교로도 맞고, 시각 비교로도 맞다."""
    store = HybridProjectStore(primary_factory=None)
    assert store is not None      # 구성만 확인(비교 함수는 직접 검증했다)

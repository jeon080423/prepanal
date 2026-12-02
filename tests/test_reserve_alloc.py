"""유보 비율 정규화(부동층 비례 배분) 테스트 — 10차 (피주임, 이슈 #72).

대상: core/reserve_alloc.py

고정하는 계약:
    ① 초과분만 배분 — 실현 유보가 목표 이하이면 아무것도 바꾸지 않는다
       (없는 유보를 만들지 않는다).
    ② 의견 비율 보존 — 재배정 수량은 그 문항의 **집계 실질 응답 비율**을 따른다.
    ③ 결정론 — 같은 입력이면 같은 결과. 입력 rows는 수정하지 않는다.
    ④ 무응답 셀은 분모에서 빠진다.
    ⑤ 목표·대상 보기가 없는 문항은 건드리지 않는다.

실제 LLM 호출 없음. 벤치마크 수치 없음(tests/forbidden_tokens.txt 가드 전제).
"""

from __future__ import annotations

import copy

import pytest

from core.reserve_alloc import (allocate_reserve, format_reserve_alloc,
                                reserve_options_of)

RES = "잘 모르겠다(의견 유보)"
Q = {"id": "Q3", "text": "이 사안에 대한 인식", "type": "single",
     "options": ["그렇다", "아니다", RES]}


def rows_with(agree: int, disagree: int, reserve: int, blank: int = 0) -> list[dict]:
    rows = ([{"Q3": "그렇다"}] * agree + [{"Q3": "아니다"}] * disagree
            + [{"Q3": RES}] * reserve + [{"Q3": ""}] * blank)
    return rows


def count(rows: list[dict], value: str) -> int:
    return sum(1 for r in rows if str(r.get("Q3", "") or "").strip() == value)


class TestScope:
    def test_reserve_and_substantive_split(self):
        reserve, substantive = reserve_options_of(Q)
        assert reserve == [RES]
        assert substantive == ["그렇다", "아니다"]

    def test_question_without_reserve_is_skipped(self):
        q = {"id": "Q9", "text": "선호 계절", "type": "single",
             "options": ["봄", "여름", "가을", "겨울"]}
        assert reserve_options_of(q) == ([], [])


class TestAllocation:
    def test_moves_only_the_excess(self):
        # 200명 중 유보 80명(40%) → 목표 15% ≈ 30명, 초과 50명을 배분.
        rows = rows_with(72, 48, 80)
        out, info = allocate_reserve(rows, [Q], {"Q3": 0.15})
        assert info["적용"] is True
        assert info["이동 합계"] == pytest.approx(50, abs=1)
        assert count(out, RES) == pytest.approx(30, abs=1)
        assert (count(out, RES) / 200) == pytest.approx(0.15, abs=0.01)
        row = info["문항"]["Q3"]
        assert row["배분 전"] == pytest.approx(40.0, abs=0.1)
        assert row["배분 후"] == pytest.approx(15.0, abs=0.6)

    def test_opinion_ratio_preserved(self):
        # 의견 비율 60:40(그렇다 72 : 아니다 48). 배분 뒤에도 같아야 한다.
        rows = rows_with(72, 48, 80)
        out, _info = allocate_reserve(rows, [Q], {"Q3": 0.15})
        a, b = count(out, "그렇다"), count(out, "아니다")
        assert a + b == 200 - count(out, RES)
        assert a / (a + b) == pytest.approx(72 / 120, abs=0.02)

    def test_below_target_is_untouched(self):
        rows = rows_with(90, 60, 50)          # 유보 25% — 목표 40%보다 낮다
        out, info = allocate_reserve(rows, [Q], {"Q3": 0.40})
        assert [r["Q3"] for r in out] == [r["Q3"] for r in rows]
        assert info["이동 합계"] == 0
        assert info["문항"]["Q3"]["이동 건수"] == 0

    def test_no_targets_returns_copy(self):
        rows = rows_with(5, 5, 5)
        out, info = allocate_reserve(rows, [Q], {})
        assert out == rows and out is not rows
        assert info["적용"] is False

    def test_input_not_mutated(self):
        rows = rows_with(10, 10, 10)
        before = copy.deepcopy(rows)
        allocate_reserve(rows, [Q], {"Q3": 0.10})
        assert rows == before

    def test_deterministic(self):
        rows = rows_with(30, 20, 50)
        a, _ = allocate_reserve(rows, [Q], {"Q3": 0.20})
        b, _ = allocate_reserve(rows, [Q], {"Q3": 0.20})
        assert [r["Q3"] for r in a] == [r["Q3"] for r in b]

    def test_blank_cells_left_out_of_denominator(self):
        rows = rows_with(60, 40, 60, blank=40)   # 응답 160명, 유보 37.5%
        out, info = allocate_reserve(rows, [Q], {"Q3": 0.20})
        assert count(out, "") == 40              # 무응답은 그대로
        answered = 160
        assert count(out, RES) / answered == pytest.approx(0.20, abs=0.02)
        assert info["문항"]["Q3"]["배분 전"] == pytest.approx(37.5, abs=0.1)

    def test_unknown_question_is_skipped(self):
        rows = rows_with(10, 10, 10)
        out, info = allocate_reserve(rows, [Q], {"Q9": 0.10})
        assert out == rows
        assert info.get("적용") is False


class TestFormatter:
    def test_applied_line(self):
        info = {"적용": True, "이동 합계": 50,
                "문항": {"Q3": {"배분 전": 40.0, "배분 후": 15.0, "이동 건수": 50},
                         "Q4": {"배분 전": 26.0, "배분 후": 26.0, "이동 건수": 0}}}
        text = format_reserve_alloc(info)
        assert "이동 50건" in text
        assert "Q3 40.0→15.0" in text
        assert "Q4" not in text                 # 이동 0건 문항은 표시하지 않는다

    def test_not_applied_line(self):
        assert "미적용" in format_reserve_alloc({"적용": False, "사유": "대상 없음"})

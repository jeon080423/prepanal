"""결과 보고서의 핵심 소견·교차분석 (이슈 #97).

계약:
    ① 교차표는 행 백분율이고 행의 합이 100이다 — 새 수치를 만들지 않는다.
    ② 프로필 축은 연령대 → 성별 → 지역 순으로 있는 것을 쓴다.
    ③ 보기가 상한을 넘으면 상위 보기만 남기고 '기타'로 묶는다.
    ④ 핵심 소견은 데이터에서 계산한 문장만 넣는다(계산 불가 항목은 생략).
    ⑤ 빈 df·프로필 없음·문항 컬럼 없음에도 예외 없이 동작한다.
    ⑥ Word 리포트에 '핵심 소견'·'교차분석' 절이 실제로 들어간다.
"""

import io

import pandas as pd
import pytest

from core.services import (ExportService, crosstab_by_dimension,
                           pick_crosstab_dimension, report_highlights)


def _df() -> pd.DataFrame:
    return pd.DataFrame({
        "프로필_연령대": ["20대", "20대", "30대", "30대", "40대", "40대"],
        "프로필_성별": ["남", "여", "남", "여", "남", "여"],
        "Q1": ["오를 것이다", "내릴 것이다", "오를 것이다", "오를 것이다",
               "내릴 것이다", "오를 것이다"],
        "Q2": ["찬성", "반대", "찬성", "잘 모르겠다", "반대", "반대"],
    })


def test_pick_dimension_prefers_age():
    assert pick_crosstab_dimension(_df()) == "프로필_연령대"
    assert pick_crosstab_dimension(pd.DataFrame({"프로필_지역": ["서울", "부산"]})) \
        == "프로필_지역"
    assert pick_crosstab_dimension(pd.DataFrame({"Q1": ["가"]})) is None
    assert pick_crosstab_dimension(pd.DataFrame()) is None


def test_crosstab_rows_sum_to_100():
    options, rows = crosstab_by_dimension(_df(), "Q1", "프로필_연령대")
    assert options == ["오를 것이다", "내릴 것이다"]
    assert [r["구분"] for r in rows] == ["20대", "30대", "40대"]
    for r in rows:
        assert sum(r["비율"].values()) == pytest.approx(100.0)
        assert r["n"] == 2


def test_crosstab_groups_extra_options_into_etc():
    df = pd.DataFrame({
        "프로필_연령대": ["20대"] * 6,
        "Q1": ["a", "b", "c", "d", "e", "f"],
    })
    options, rows = crosstab_by_dimension(df, "Q1", "프로필_연령대", max_options=3)
    assert options[-1] == "기타"
    assert len(options) == 4
    assert rows[0]["비율"]["기타"] > 0
    assert sum(rows[0]["비율"].values()) == pytest.approx(100.0)


def test_crosstab_blank_answers_are_counted_as_no_answer():
    df = pd.DataFrame({
        "프로필_연령대": ["20대", "20대"],
        "Q1": ["찬성", ""],
    })
    options, rows = crosstab_by_dimension(df, "Q1", "프로필_연령대")
    assert "해당 없음" in options
    assert rows[0]["n"] == 2


def test_highlights_are_deterministic_facts():
    lines = report_highlights(
        _df(), [{"id": "Q1", "text": "집값"}, {"id": "Q2", "text": "찬반"}],
        [{"심각도": "높음"}, {"심각도": "중간"}], "프로필_연령대")
    joined = " ".join(lines)
    assert "합성 응답 6건" in joined
    assert "가장 쏠린 문항은 Q1" in joined
    assert "'모르겠다·유보'" in joined
    assert "높음 1건, 중간 1건" in joined


def test_highlights_without_findings_say_so():
    lines = report_highlights(_df(), [{"id": "Q1", "text": "집값"}], [], None)
    assert any("보고되지 않았습니다" in line for line in lines)


def test_highlights_tolerate_empty_input():
    assert report_highlights(pd.DataFrame(), [], [], None) == []


def test_word_report_contains_new_sections():
    data = ExportService.to_word_bytes(
        _df(), meta={"모델": "test"},
        diagnostics=[{"문항": "Q1", "문제": "쏠림", "근거": "60%",
                      "해결책": "보기 추가", "심각도": "높음"}],
        questions=[{"id": "Q1", "text": "집값 전망", "type": "single"},
                   {"id": "Q2", "text": "찬반", "type": "single"}])
    from docx import Document

    doc = Document(io.BytesIO(data))
    headings = [p.text for p in doc.paragraphs if p.style.name.startswith("Heading")]
    assert "핵심 요약" in headings
    assert any(h.startswith("교차분석") for h in headings)
    assert "방법론 안내" in headings


def test_word_report_without_profiles_skips_crosstab():
    df = _df().drop(columns=["프로필_연령대", "프로필_성별"])
    data = ExportService.to_word_bytes(
        df, questions=[{"id": "Q1", "text": "집값", "type": "single"}])
    from docx import Document

    doc = Document(io.BytesIO(data))
    headings = [p.text for p in doc.paragraphs if p.style.name.startswith("Heading")]
    assert not any(h.startswith("교차분석") for h in headings)

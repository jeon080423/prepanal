"""결과 보고서 외부 고객용 고도화 (2026-12-06, 피투 — 4번).

확인하는 것
    ① 장 순서가 '조사 개요 → 핵심 요약 → 문항별 응답 분포 → 교차분석'이다.
    ② 조사 개요에는 조사 규모·표본 구성만 두고, 모델명·쿼터 같은 생성 엔진
       값은 [부록]으로 보낸다(외부 고객용 톤).
    ③ '한눈에 보는 주요 결과'는 단일응답·척도만 싣고 다중선택·서술형은 뺀다.
    ④ 핵심 시사점은 계산된 사실만 쓰고, 보기 문구를 중간에서 자르지 않는다.
    ⑤ 서술형 문항은 분포 차트·표 대신 예시 응답으로 싣고 교차분석에서 뺀다.
    ⑥ 다중선택 교차분석은 'A;B' 조합이 아니라 보기 단위로 센다(합 100 초과 허용).
    ⑦ 표지는 문항 ID를 나열하지 않고 규모만 적고, 바닥글에 쪽 번호 필드가 있다.
"""
import io
import re

import pandas as pd
import pytest
from docx import Document

from core.services import ExportService, crosstab_by_dimension, key_result_rows
from core.report_generator import (summary_cautions, summary_insights)


def _headings(doc):
    return [p.text for p in doc.paragraphs if p.style.name.startswith("Heading")]


def _all_text(doc):
    return "\n".join(p.text for p in doc.paragraphs)


def _tables_text(doc):
    return "\n".join(c.text for t in doc.tables for r in t.rows for c in r.cells)


QUESTIONS = [
    {"id": "Q1", "text": "집값 전망", "type": "single",
     "options": ["오를 것이다", "변화 없을 것이다", "내릴 것이다",
                 "잘 모르겠다(의견 유보)"]},
    {"id": "Q2", "text": "이용한 이동 수단", "type": "multi",
     "options": ["도보", "버스", "지하철"]},
    {"id": "Q3", "text": "개선 의견", "type": "open", "options": []},
]


def _df():
    return pd.DataFrame({
        "프로필_연령대": ["20대", "20대", "30대", "30대", "40대", "40대"],
        "프로필_성별": ["남", "여", "남", "여", "남", "여"],
        "Q1": ["오를 것이다", "내릴 것이다", "오를 것이다", "오를 것이다",
               "잘 모르겠다(의견 유보)", "변화 없을 것이다"],
        "Q2": ["도보;버스", "도보", "버스;지하철", "도보", "", "도보;지하철"],
        "Q3": ["주차장이 좁아요", "휴게실이 필요해요", "안내판이 부족해요",
               "화장실이 깨끗해요", "매점이 비싸요", "그늘막이 있었으면"],
    })


META = {"생성일시": "2026-12-06 05:44 KST", "AI": "Gemini",
        "모델": "gemini-x (키 1/7)", "응답자 수": 6,
        "유보 목표": "목표 1문항 · Q1 7.0 (%)"}


@pytest.fixture(scope="module")
def report():
    data = ExportService.to_result_report_bytes(
        _df(), meta=META, questions=QUESTIONS,
        diagnostics=[{"문항": "Q1", "문제": "쏠림", "근거": "60%",
                      "해결책": "보기 추가", "심각도": "높음"}])
    return Document(io.BytesIO(data))


# ① 장 순서 -----------------------------------------------------------------
def test_sections_in_client_order(report):
    headings = _headings(report)
    for title in ("조사 개요", "핵심 요약", "핵심 시사점", "문항별 응답 분포",
                  "교차분석 — 연령대별 응답", "해석 시 유의사항", "방법론 안내"):
        assert title in headings, title
    order = [headings.index("조사 개요"), headings.index("핵심 요약"),
             headings.index("문항별 응답 분포")]
    assert order == sorted(order)
    assert headings.index("핵심 요약") < headings.index("문항별 응답 분포")


# ② 조사 개요 vs [부록] -------------------------------------------------------
def test_engine_meta_moves_to_appendix(report):
    headings = _headings(report)
    assert "[부록] 생성 조건 및 기술 정보" in headings
    overview = report.tables[0]
    overview_text = "\n".join(c.text for r in overview.rows for c in r.cells)
    assert "조사 방식" in overview_text
    assert "AI 합성 응답 기반 사전 검토" in overview_text
    assert "모델" not in overview_text            # 엔진 값은 본문 표에 없다
    assert "유보 목표" not in overview_text
    assert "gemini-x" in _tables_text(report)      # 부록에는 남아 있다
    assert "응답자 수" not in _tables_text(report)  # 응답 규모와 중복하지 않는다


# ③ 요약 표 ------------------------------------------------------------------
def test_summary_table_only_single_and_scale():
    key = key_result_rows(_df(), QUESTIONS)
    ids = [row[0].split(" ")[0] for row in key["rows"]]
    assert ids == ["Q1"]
    assert key["skipped_multi"] == 1
    assert key["skipped_open"] == 1
    assert key["has_undecided"] is True            # Q1에 유보 응답이 있다


def test_summary_table_without_undecided_drops_column(report):
    df = pd.DataFrame({"Q1": ["가", "가", "나", "나"]})
    data = ExportService.to_result_report_bytes(
        df, questions=[{"id": "Q1", "text": "문항", "type": "single"}])
    doc = Document(io.BytesIO(data))
    summary_tables = [t for t in doc.tables
                      if t.rows[0].cells[0].text == "문항"]
    assert summary_tables and len(summary_tables[0].columns) == 3


# ④ 시사점 -------------------------------------------------------------------
def test_insights_use_numbers_and_full_labels():
    lines = summary_insights(_df(), QUESTIONS, ["프로필_연령대"])
    joined = " ".join(lines)
    assert "'도보' 응답이 66.7%로 가장 많았습니다" in joined
    assert "…" not in joined                       # 문항 문구를 자르지 않는다
    assert "프로필_연령대" not in joined            # 축 이름은 '연령대'로 쓴다


def test_insights_skip_two_option_skew_and_empty_data():
    df = pd.DataFrame({"Q1": ["있다"] * 9 + ["없다"]})
    lines = summary_insights(df, [{"id": "Q1", "text": "보유", "type": "single"}])
    assert not any("변별력" in line for line in lines)
    assert summary_insights(pd.DataFrame(), [], []) == []


def test_cautions_cover_synthetic_and_small_n():
    lines = summary_cautions(_df(), QUESTIONS, ["프로필_연령대"])
    joined = " ".join(lines)
    assert "합성 응답" in joined
    assert "10명 미만" in joined                   # 6명 표본이라 † 주의가 붙는다
    assert "다중선택" in joined


# ⑤ 서술형 -------------------------------------------------------------------
def test_open_question_shows_examples_not_distribution(report):
    text = _all_text(report)
    assert "Q3. 개선 의견" in text
    assert "서술형 응답 — 예시 3건" in text
    assert "주차장이 좁아요" in text
    distribution_tables = [t for t in report.tables
                           if t.rows[0].cells[0].text == "응답"
                           and len(t.columns) == 3]
    # Q1·Q2 분포표만 있고 서술형 Q3의 분포표는 없다
    assert len(distribution_tables) == 2
    cross = [p for p in _headings(report) if p.startswith("교차분석")]
    assert cross


def test_open_question_excluded_from_crosstab(report):
    headings = _headings(report)
    start = next(i for i, h in enumerate(headings) if h.startswith("교차분석"))
    later = headings[start:]
    assert not any(h.startswith("Q3.") for h in later)
    assert "서술형 문항 1개는 집단별 비교가 어려워 이 장에서 제외했습니다" \
        in _all_text(report)


# ⑥ 다중선택 교차분석 ---------------------------------------------------------
def test_multi_crosstab_counts_options_not_combinations():
    options, rows = crosstab_by_dimension(_df(), "Q2", "프로필_연령대",
                                          question=QUESTIONS[1])
    assert "도보" in options and "버스" in options
    assert not any(";" in option for option in options)
    # 20대 2명 중 2명이 도보(100%), 1명이 버스(50%) — 합이 100을 넘을 수 있다
    row_20 = next(r for r in rows if r["구분"] == "20대")
    assert row_20["비율"]["도보"] == pytest.approx(100.0)
    assert row_20["비율"]["버스"] == pytest.approx(50.0)
    assert sum(row_20["비율"].values()) > 100


def test_crosstab_blank_multi_counts_as_no_answer():
    df = pd.DataFrame({"프로필_연령대": ["20대", "20대"], "Q2": ["", "도보"]})
    options, rows = crosstab_by_dimension(
        df, "Q2", "프로필_연령대",
        question={"id": "Q2", "type": "multi", "options": ["도보", "버스"]})
    assert "해당 없음" in options


# ⑦ 표지·바닥글 ---------------------------------------------------------------
def test_cover_lists_subject_not_question_ids(report):
    text = _all_text(report)
    assert "분석 대상 — 문항 3개 · 응답 6건" in text
    assert "근거 —" not in text
    assert "(Q1, Q2" not in text


def test_footer_has_page_number_fields(report):
    footer = report.sections[0].footer
    xml = footer.paragraphs[0]._p.xml
    assert "PAGE" in xml and "NUMPAGES" in xml
    assert "조사 결과 보고서" in footer.paragraphs[0].text

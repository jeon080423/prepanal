"""보고서 개선 5건 (이슈 #122) — 피투 의견 반영.

계약:
    ① 문항 소제목에 문항 번호(Q1.)를 붙이고, 문항 소제목·표·차트가 페이지에서
       찢어지지 않게 마지막 행 keep_with_next로 묶는다.
    ② 척도형(리커트·극성 쌍) 문항은 보기 원순서, 명목형만 빈도순 — 표와 차트가
       같은 순서를 쓴다.
    ③ 수정 설문지 초안은 '기존 문항·보기 → 제안 수정안'을 한 표로 보여준다.
    ④ 교차분석은 데이터에 있는 프로필 축(연령대·성별·지역)을 모두 다루고
       n<10 행에 †를 붙인다. 1쪽 기본 정보는 프로젝트 개요와 합쳐 한 표다.
    ⑤ 방법론 안내의 마크다운 기호를 지우고, 6번 이후는 [부록]으로 분리한다.
"""

import io

import pandas as pd
import pytest
from docx import Document

from core.services import (ExportService, crosstab_by_dimension,
                           crosstab_dimensions, is_ordinal_question,
                           methodology_sections, option_summary_rows,
                           ordered_options)

QUESTIONS = [
    {"id": "Q1", "text": "집값 전망", "type": "single",
     "options": ["오를 것이다", "변화 없을 것이다", "내릴 것이다",
                 "잘 모르겠다(의견 유보)"]},
    {"id": "Q2", "text": "정책 찬반", "type": "single",
     "options": ["찬성", "반대"]},
    {"id": "Q3", "text": "만족도", "type": "likert",
     "options": ["매우 만족", "만족", "보통", "불만족", "매우 불만족"]},
]
FINDINGS = [
    {"문항": "집값 전망", "문제": "천장/바닥 효과 — 응답 쏠림",
     "근거": "최다 보기 60%", "해결책": "보기 추가", "심각도": "높음"},
]


def _df() -> pd.DataFrame:
    return pd.DataFrame({
        "프로필_연령대": ["20대", "20대", "30대", "30대", "40대", "40대"],
        "프로필_성별": ["남", "여"] * 3,
        "프로필_지역": ["수도권", "수도권", "수도권", "지방", "지방", "지방"],
        "Q1": ["오를 것이다", "오를 것이다", "오를 것이다", "내릴 것이다",
               "변화 없을 것이다", "잘 모르겠다(의견 유보)"],
        "Q2": ["찬성", "찬성", "반대", "반대", "반대", "반대"],
        "Q3": ["만족", "매우 만족", "보통", "불만족", "만족", "보통"],
    })


def _headings(doc) -> list[str]:
    return [p.text for p in doc.paragraphs
            if p.style.name.startswith("Heading")]


# ---------------------------------------------------------------------------
# ② 보기 순서 — 척도형은 원순서, 명목형은 빈도순
# ---------------------------------------------------------------------------
def test_ordinal_detection_by_type_and_polar_pair():
    assert is_ordinal_question({"type": "likert"}) is True
    assert is_ordinal_question({"type": "scale"}) is True
    assert is_ordinal_question({"type": "single", "options": QUESTIONS[0]["options"]}) is True
    assert is_ordinal_question({"type": "single",
                                "options": ["찬성", "반대"]}) is False
    assert is_ordinal_question({"type": "single",
                                "options": ["아파트", "주식", "예금"]}) is False


def test_likert_rows_keep_scale_order_not_frequency():
    rows = option_summary_rows(_df(), "Q3", question=QUESTIONS[2])
    # 데이터에 있는 보기만 나오되, 순서는 척도 원순서 그대로
    assert [r[0] for r in rows] == ["매우 만족", "만족", "보통", "불만족"]


def test_polar_single_keeps_option_order_not_frequency():
    rows = option_summary_rows(_df(), "Q1", question=QUESTIONS[0])
    assert [r[0] for r in rows] == QUESTIONS[0]["options"]


def test_nominal_question_stays_frequency_sorted():
    rows = option_summary_rows(_df(), "Q2", question=QUESTIONS[1])
    assert [r[0] for r in rows] == ["반대", "찬성"]      # 빈도순


def test_crosstab_columns_follow_question_order():
    options, _ = crosstab_by_dimension(_df(), "Q1", "프로필_연령대",
                                       question=QUESTIONS[0])
    assert options == ["오를 것이다", "변화 없을 것이다", "내릴 것이다",
                       "잘 모르겠다(의견 유보)"]


def test_ordered_options_puts_unknown_values_last():
    ordered = ordered_options({"type": "likert", "options": ["낮음", "보통", "높음"]},
                              ["보통", "높음", "기타"])
    assert ordered == ["보통", "높음", "기타"]


# ---------------------------------------------------------------------------
# ① 페이지 찢어짐 — 문항 번호·keep_with_next
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def result_doc():
    return Document(io.BytesIO(ExportService.to_result_report_bytes(
        _df(), meta={"모델": "test"}, diagnostics=FINDINGS,
        questions=QUESTIONS)))


def test_question_headings_carry_numbers(result_doc):
    headings = _headings(result_doc)
    assert "Q1. 집값 전망" in headings
    assert "Q3. 만족도" in headings


def test_distribution_chart_sits_above_table(result_doc):
    """ID 1013 — 문항 묶음은 소제목 → 그래프 → 통계표 순서다.

    상세 검증은 ``tests/test_report_layout_order_1013.py``.
    """
    from docx.oxml.ns import qn
    from docx.text.paragraph import Paragraph

    table = next(t for t in result_doc.tables
                 if t.rows[0].cells[0].text == "응답")
    before: list[str] = []
    for child in result_doc.element.body.iterchildren():
        if child is table._tbl:
            break
        if child.tag != qn("w:p"):
            continue
        paragraph = Paragraph(child, result_doc)
        if child.findall(".//" + qn("w:drawing")):
            before.append("picture")
        elif paragraph.text.strip().startswith("그림 "):
            before.append("caption")
        elif paragraph.style.name.startswith("Heading"):
            before.append("heading")
    assert before[-2:] == ["picture", "caption"]        # 그림·캡션이 표보다 위
    assert "heading" in before


# ---------------------------------------------------------------------------
# ④ 교차분석 축 확장 · 소표본 표시 · 1쪽 표 통합
# ---------------------------------------------------------------------------
def test_crosstab_dimensions_lists_present_axes():
    assert crosstab_dimensions(_df()) == ["프로필_연령대", "프로필_성별",
                                          "프로필_지역"]


def test_result_report_has_every_axis_and_small_n_marker(result_doc):
    headings = _headings(result_doc)
    for axis in ("연령대", "성별", "지역"):
        assert f"교차분석 — {axis}별 응답" in headings
    body = "\n".join(c.text for t in result_doc.tables for r in t.rows
                     for c in r.cells)
    assert "†" in body                       # n<10 행 표시
    text = "\n".join(p.text for p in result_doc.paragraphs)
    assert "n<10" in text                    # 주의 문구


def test_first_page_tables_are_merged(result_doc):
    headings = _headings(result_doc)
    assert "조사 개요" in headings
    assert "프로젝트 개요" not in headings      # 중복 표 제거
    labels = [r.cells[0].text for t in result_doc.tables for r in t.rows[1:]]
    assert labels.count("응답 건수") <= 1
    assert labels.count("응답자 수") <= 1


# ---------------------------------------------------------------------------
# ③ 수정 설문지 초안 — 기존 → 제안 비교
# ---------------------------------------------------------------------------
def test_improved_draft_shows_before_and_after_table():
    doc = Document(io.BytesIO(ExportService().to_improved_questionnaire_docx(
        QUESTIONS, FINDINGS)))
    table = next(t for t in doc.tables
                 if t.rows[0].cells[0].text == "구분"
                 and len(t.columns) == 2)
    labels = [r.cells[0].text for r in table.rows[1:]]
    assert "문항 (기존)" in labels
    assert "보기 (기존)" in labels
    assert "제안 수정안" in labels
    body = "\n".join(c.text for r in table.rows for c in r.cells)
    assert "1) 오를 것이다" in body          # 번호 붙은 기존 보기
    assert "보기 추가" in body               # 제안 수정안


# ---------------------------------------------------------------------------
# ⑤ 방법론 안내 — 마크다운 제거 · 부록 분리
# ---------------------------------------------------------------------------
def test_methodology_sections_split_body_and_appendix():
    body, appendix = methodology_sections()
    assert body and appendix
    assert all(item.split(".")[0].isdigit() and int(item.split(".")[0]) <= 5
               for item in body)
    assert all(int(item.split(".")[0]) >= 6 for item in appendix)


def test_methodology_has_no_markdown_and_has_appendix(result_doc):
    headings = _headings(result_doc)
    assert "[부록] 방법론 상세" in headings
    texts = [p.text for p in result_doc.paragraphs]
    assert not any("**" in text or "`" in text for text in texts), \
        [t for t in texts if "**" in t or "`" in t][:3]

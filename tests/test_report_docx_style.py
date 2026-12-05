"""보고서 표·폰트 스타일 (이슈 #115).

계약:
    ① 결과 보고서·프리테스트 보고서·수정 설문지 초안의 모든 글자가
       Pretendard다(본문 스타일·run·표 셀, eastAsia 포함).
    ② 모든 표가 APA(booktabs) 스타일이다 — 세로선·줄무늬 없음,
       표 위·아래 굵은 실선(1.5pt), 머리글 아래 중간선(0.75pt),
       데이터 행 사이 선 없음.
    ③ 숫자 열(건수·비율·n·인원·%)은 오른쪽, 텍스트 열은 왼쪽 정렬.
    ④ 머리글 반복(tblHeader)·행 분할 방지(cantSplit)는 그대로 유지된다.
"""

import io

import pandas as pd
import pytest
from docx import Document
from docx.oxml.ns import qn

from core.services import ExportService

QUESTIONS = [{"id": "Q1", "text": "집값 전망", "type": "single"},
             {"id": "Q2", "text": "정책 찬반", "type": "single"}]
FINDINGS = [
    {"문항": "집값 전망", "문제": "천장/바닥 효과 — 한 보기에 응답이 과도하게 쏠림",
     "근거": "최다 보기 60%", "해결책": "보기 추가", "심각도": "높음"},
    {"문항": "정책 찬반", "문제": "저분산 — 보기가 충분히 활용되지 않음",
     "근거": "사용 보기 2/3", "해결책": "보기 문구 조정", "심각도": "중간"},
]


def _df() -> pd.DataFrame:
    return pd.DataFrame({
        "프로필_연령대": ["20대", "20대", "30대", "30대", "40대", "40대"],
        "프로필_성별": ["남", "여"] * 3,
        "Q1": ["오를 것이다", "내릴 것이다", "오를 것이다", "오를 것이다",
               "내릴 것이다", "오를 것이다"],
        "Q2": ["찬성", "반대", "찬성", "잘 모르겠다", "반대", "반대"],
    })


@pytest.fixture(scope="module")
def documents():
    data = ExportService.to_result_report_bytes(
        _df(), meta={"모델": "test"}, diagnostics=FINDINGS,
        questions=QUESTIONS)
    pretest = ExportService.to_pretest_report_bytes(
        _df(), meta={"모델": "test"}, diagnostics=FINDINGS,
        questions=QUESTIONS)
    improved = ExportService().to_improved_questionnaire_docx(QUESTIONS,
                                                              FINDINGS)
    return {"result": Document(io.BytesIO(data)),
            "pretest": Document(io.BytesIO(pretest)),
            "improved": Document(io.BytesIO(improved))}


# ---------------------------------------------------------------------------
# ① 폰트 — Pretendard
# ---------------------------------------------------------------------------
def _font_attrs(rfonts) -> dict:
    return {name: rfonts.get(qn(f"w:{name}"))
            for name in ("ascii", "hAnsi", "eastAsia", "cs")}


def _all_paragraphs(doc):
    paragraphs = list(doc.paragraphs)
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                paragraphs.extend(cell.paragraphs)
    return paragraphs


@pytest.mark.parametrize("name", ["result", "pretest", "improved"])
def test_every_run_uses_pretendard(documents, name):
    doc = documents[name]
    runs = [run for par in _all_paragraphs(doc) for run in par.runs]
    assert runs, "문서에 글자가 있어야 한다"
    for run in runs:
        rfonts = run._element.rPr.find(qn("w:rFonts"))
        assert rfonts is not None, run.text
        assert _font_attrs(rfonts) == {"ascii": "Pretendard",
                                       "hAnsi": "Pretendard",
                                       "eastAsia": "Pretendard",
                                       "cs": "Pretendard"}, run.text


@pytest.mark.parametrize("name", ["result", "pretest", "improved"])
def test_normal_style_and_no_theme_fonts_left(documents, name):
    doc = documents[name]
    assert doc.styles["Normal"].font.name == "Pretendard"
    styles_xml = doc.styles.element.xml
    assert "Theme=" not in styles_xml          # 테마 폰트로 되돌아가지 않는다
    assert 'w:eastAsia="Pretendard"' in styles_xml


# ---------------------------------------------------------------------------
# ② APA 표 — 가로 3선, 세로선·음영 없음
# ---------------------------------------------------------------------------
def _border(table, edge: str):
    borders = table._tbl.tblPr.find(qn("w:tblBorders"))
    assert borders is not None
    element = borders.find(qn(f"w:{edge}"))
    assert element is not None, edge
    return element


def _cell_bottom(cell):
    tc_pr = cell._tc.find(qn("w:tcPr"))
    if tc_pr is None:
        return None
    borders = tc_pr.find(qn("w:tcBorders"))
    return None if borders is None else borders.find(qn("w:bottom"))


@pytest.mark.parametrize("name", ["result", "pretest", "improved"])
def test_every_table_is_apa_three_line(documents, name):
    doc = documents[name]
    assert doc.tables, "표가 있어야 한다"
    for table in doc.tables:
        top = _border(table, "top")
        bottom = _border(table, "bottom")
        assert top.get(qn("w:val")) == "single"
        assert bottom.get(qn("w:val")) == "single"
        assert top.get(qn("w:sz")) == "12"        # 1.5pt
        assert bottom.get(qn("w:sz")) == "12"
        assert top.get(qn("w:color")) == "17242C"
        for edge in ("left", "right", "insideV", "insideH"):
            assert _border(table, edge).get(qn("w:val")) == "nil", edge


@pytest.mark.parametrize("name", ["result", "pretest", "improved"])
def test_header_rule_and_last_row_rule(documents, name):
    doc = documents[name]
    for table in doc.tables:
        for cell in table.rows[0].cells:
            bottom = _cell_bottom(cell)
            assert bottom is not None
            assert bottom.get(qn("w:sz")) == "6"   # 0.75pt 머리글 아래
        if len(table.rows) > 1:
            for cell in table.rows[-1].cells:
                bottom = _cell_bottom(cell)
                assert bottom is not None
                assert bottom.get(qn("w:sz")) == "12"   # 표 최하단


@pytest.mark.parametrize("name", ["result", "pretest", "improved"])
def test_no_banding_or_shading(documents, name):
    doc = documents[name]
    body_xml = doc.element.body.xml
    assert "<w:shd" not in body_xml             # 배경 줄무늬·파란 음영 없음
    for table in doc.tables:
        assert table._tbl.tblPr.find(qn("w:tblStyle")) is None
        look = table._tbl.tblPr.find(qn("w:tblLook"))
        if look is not None:
            assert look.get(qn("w:noHBand")) in (None, "true", "1")


@pytest.mark.parametrize("name", ["result", "pretest", "improved"])
def test_header_bold_charcoal_and_roomy_cell_padding(documents, name):
    doc = documents[name]
    for table in doc.tables:
        margins = table._tbl.tblPr.find(qn("w:tblCellMar"))
        assert margins is not None
        for edge in ("top", "bottom"):
            assert int(margins.find(qn(f"w:{edge}")).get(qn("w:w"))) >= 60
        for cell in table.rows[0].cells:
            runs = [r for par in cell.paragraphs for r in par.runs]
            assert runs and all(r.bold for r in runs)
            for run in runs:
                assert str(run.font.color.rgb) == "17242C"


# ---------------------------------------------------------------------------
# ③ 정렬 — 텍스트 왼쪽, 숫자 오른쪽
# ---------------------------------------------------------------------------
def _alignment(cell) -> str | None:
    value = cell.paragraphs[0].paragraph_format.alignment
    return None if value is None else str(value).split(".")[-1].split(" ")[0]


def test_distribution_table_aligns_text_left_numbers_right(documents):
    doc = documents["result"]
    table = next(t for t in doc.tables
                 if t.rows[0].cells[0].text == "응답")
    assert table.rows[0].cells[0].text == "응답"
    for row in table.rows[1:]:
        assert _alignment(row.cells[0]).startswith("LEFT")
        assert _alignment(row.cells[1]).startswith("RIGHT")   # 건수
        assert _alignment(row.cells[2]).startswith("RIGHT")   # 비율


def test_crosstab_table_aligns_percentage_columns_right(documents):
    doc = documents["result"]
    table = next(t for t in doc.tables
                 if t.rows[0].cells[0].text == "연령대")
    assert table.rows[0].cells[1].text == "n"
    for row in table.rows[1:]:
        assert _alignment(row.cells[0]).startswith("LEFT")
        for cell in row.cells[1:]:
            assert _alignment(cell).startswith("RIGHT")


def test_text_only_diagnostic_table_stays_left(documents):
    doc = documents["pretest"]
    table = next(t for t in doc.tables
                 if len(t.columns) == 5
                 and t.rows[0].cells[1].text == "문제")
    cell = table.rows[1].cells[1]          # 문제 설명
    assert _alignment(cell).startswith("LEFT")
    assert _alignment(table.rows[1].cells[4]).startswith("LEFT")   # 심각도


def test_wide_crosstab_columns_fit_body_and_wrap_less():
    """보기가 8개인 교차분석 표도 본문 폭 안에서 열 폭이 배분된다."""
    from core.services import _auto_column_widths, _docx_table

    headers = ["연령대", "n", "아파트/주택", "적금/예금", "주식", "땅/토지",
               "잘 모르겠다(의견 유보)", "기타"]
    rows = [["20대", "42", "23.8%", "19.0%", "28.6%", "2.4%", "9.5%", "16.7%"]]
    widths = _auto_column_widths(headers, rows)
    assert len(widths) == len(headers)
    assert sum(widths) == pytest.approx(15.5, abs=0.15)
    assert widths[-2] > widths[1]          # 긴 머리글 열이 숫자 열보다 넓다
    assert min(widths) >= 1.3

    doc = Document()
    table = _docx_table(doc, headers, rows)
    assert sum(float(c.width.cm) for c in table.rows[0].cells) \
        == pytest.approx(15.5, abs=0.2)


def test_explicit_alignment_override():
    from core.services import _docx_table

    doc = Document()
    table = _docx_table(doc, ["값", "설명"], [["3", "텍스트"]],
                        align=["center", "right"])
    assert _alignment(table.rows[0].cells[0]).startswith("CENTER")
    assert _alignment(table.rows[1].cells[1]).startswith("RIGHT")


# ---------------------------------------------------------------------------
# ④ 쪽 넘김 규칙 유지
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["result", "pretest", "improved"])
def test_header_repeats_and_rows_do_not_split(documents, name):
    doc = documents[name]
    for table in doc.tables:
        header = table.rows[0]._tr.find(qn("w:trPr"))
        assert header is not None and header.find(qn("w:tblHeader")) is not None
        for row in table.rows:
            tr_pr = row._tr.find(qn("w:trPr"))
            assert tr_pr is not None
            assert tr_pr.find(qn("w:cantSplit")) is not None

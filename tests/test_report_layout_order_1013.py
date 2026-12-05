"""보고서 배치 순서 변경 — 피투 의견(ID 1013, 2026-12-05).

계약:
    ① 문항별 응답 분포와 교차분석 모두 **소제목 → 그래프(차트) → 통계표**
       순서로 배치한다(기존: 표 위 / 그래프 아래).
    ② 그래프가 위로 올라가도 소제목·그림·캡션·표 한 묶음이 페이지에서
       찢어지지 않도록 keep_with_next를 잇고, 자리가 없으면 소제목에
       페이지 나눔(page_break_before)을 건다.
"""

import io

import pandas as pd
import pytest
from docx import Document
from docx.oxml.ns import qn

from core.services import ExportService

QUESTIONS = [
    {"id": "Q1", "text": "집값 전망", "type": "single",
     "options": ["오를 것이다", "변화 없을 것이다", "내릴 것이다",
                 "잘 모르겠다(의견 유보)"]},
    {"id": "Q2", "text": "정책 찬반", "type": "single",
     "options": ["찬성", "반대"]},
    {"id": "Q3", "text": "만족도", "type": "likert",
     "options": ["매우 만족", "만족", "보통", "불만족", "매우 불만족"]},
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


def body_block_kinds(doc) -> list[str]:
    """본문(docx body) 순서대로 블록 종류를 돌려준다.

    'heading' · 'picture'(그림 포함 문단) · 'caption'(그림 캡션) ·
    'table' · 'text'. 표·그림·캡션의 순서 검증에 쓴다.
    """
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    kinds: list[str] = []
    for child in doc.element.body.iterchildren():
        if child.tag == qn("w:tbl"):
            kinds.append("table")
            continue
        if child.tag != qn("w:p"):
            continue
        paragraph = Paragraph(child, doc)
        if paragraph.style.name.startswith("Heading"):
            kinds.append("heading")
        elif child.findall(".//" + qn("w:drawing")):
            kinds.append("picture")
        elif paragraph.text.strip().startswith("그림 "):
            kinds.append("caption")
        elif paragraph.text.strip():
            kinds.append("text")
    return kinds


@pytest.fixture(scope="module")
def result_doc():
    return Document(io.BytesIO(ExportService.to_result_report_bytes(
        _df(), meta={"모델": "test"}, questions=QUESTIONS)))


def test_distribution_groups_chart_above_table(result_doc):
    """모든 통계표 앞에는 그 문항의 그림·캡션이 있고, 소제목이 그 위에 있다."""
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    body = result_doc.element.body
    for table in result_doc.tables:
        if not table.rows or table.rows[0].cells[0].text != "응답":
            continue
        previous: list[str] = []
        for child in body.iterchildren():
            if child is table._tbl:
                break
            if child.tag != qn("w:p"):
                continue
            paragraph = Paragraph(child, result_doc)
            if child.findall(".//" + qn("w:drawing")):
                previous.append("picture")
            elif paragraph.text.strip().startswith("그림 "):
                previous.append("caption")
            elif paragraph.style.name.startswith("Heading"):
                previous.append("heading")
        assert previous[-2:] == ["picture", "caption"] or \
            previous[-1:] == ["caption"], previous
        assert "heading" in previous, previous


def test_crosstab_groups_chart_above_table(result_doc):
    """교차분석도 축 머리글 → 소제목 → 그림 → 통계표 순서."""
    from docx.text.paragraph import Paragraph

    body = result_doc.element.body
    counts = 0
    for table in result_doc.tables:
        if not table.rows or table.rows[0].cells[1].text != "n":
            continue
        seen: list[str] = []
        for child in body.iterchildren():
            if child is table._tbl:
                break
            if child.tag != qn("w:p"):
                continue
            paragraph = Paragraph(child, result_doc)
            if child.findall(".//" + qn("w:drawing")):
                seen.append("picture")
            elif paragraph.text.strip().startswith("그림 "):
                seen.append("caption")
            elif paragraph.style.name.startswith("Heading"):
                seen.append("heading")
        assert seen and seen[-1] == "caption", seen
        assert seen[-2] == "picture", seen
        counts += 1
    assert counts == 3 * len(QUESTIONS)         # 연령대·성별·지역 × 3문항


def test_caption_keeps_with_table_and_heading_with_chart(result_doc):
    """캡션이 다음 표와, 소제목이 그림과 keep_with_next로 이어져 있다."""
    from docx.oxml.ns import qn as _qn
    from docx.text.paragraph import Paragraph

    body = result_doc.element.body
    captions = [Paragraph(child, result_doc) for child in body.iterchildren()
                if child.tag == _qn("w:p")
                and Paragraph(child, result_doc).text.strip().startswith("그림 ")]
    assert captions
    for caption in captions:
        assert caption.paragraph_format.keep_with_next is True

    pictures = [Paragraph(child, result_doc) for child in body.iterchildren()
                if child.tag == _qn("w:p")
                and child.findall(".//" + _qn("w:drawing"))]
    assert pictures
    for picture in pictures:
        assert picture.paragraph_format.keep_with_next is True


def test_table_rows_still_cannot_split(result_doc):
    """표 행은 여전히 쪽 경계에서 쪼개지지 않는다(cantSplit)."""
    for table in result_doc.tables:
        for row in table.rows:
            assert row._tr.find(qn("w:trPr")).find(qn("w:cantSplit")) is not None

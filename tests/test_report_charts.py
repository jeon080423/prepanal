"""결과 보고서·프리테스트 보고서와 차트 (이슈 #113).

계약:
    ① 결과 보고서(`to_result_report_bytes`)에 문항별 분포 가로 막대와
       연령대별 교차분석 누적 막대 차트가 PNG(DPI 200)로 실제 삽입된다.
    ② 차트 값은 표 값과 같다 — 표의 건수·비율이 그대로 그려진다.
    ③ 차트는 브랜드 색(딥틸 #176F68·민트 #39BCA7)을 쓰고, 한글 폰트로
       그린다(□□□ 없음).
    ④ 프리테스트 보고서(`to_pretest_report_bytes`)는 진단 전용 보고서이며
       이슈가 0건이어도 '전 문항 양호' 리포트를 만든다.
    ⑤ 기존 이름 `to_word_bytes`는 결과 보고서로 계속 동작한다(호환).
"""

import io
import re

import pandas as pd
import pytest
from docx import Document
from PIL import Image

from core.report_charts import (BRAND_MINT, BRAND_TEAL, DPI,
                                crosstab_stacked_png, distribution_bar_png,
                                font_family, wrap_label)
from core.services import (ExportService, crosstab_by_dimension,
                           finding_type_label, methodology_items,
                           option_summary_rows, pretest_summary,
                           profile_composition_rows, severity_counts,
                           type_counts)

QUESTIONS = [{"id": "Q1", "text": "집값 전망", "type": "single"},
             {"id": "Q2", "text": "정책 찬반", "type": "single"}]
FINDINGS = [
    {"문항": "집값 전망", "문제": "천장/바닥 효과 — 한 보기에 응답이 과도하게 쏠림",
     "근거": "최다 보기 60%", "해결책": "보기 추가", "심각도": "높음"},
    {"문항": "정책 찬반", "문제": "저분산 — 보기가 충분히 활용되지 않음",
     "근거": "사용 보기 2/3", "해결책": "보기 문구 조정", "심각도": "중간"},
    {"문항": "(패널 구성)",
     "문제": "패널-모집단 분포 차이 — 연령대 구성이 모집단과 다름",
     "근거": "20대 30.0%", "해결책": "쿼터 재설정", "심각도": "참고"},
]


def _df() -> pd.DataFrame:
    return pd.DataFrame({
        "프로필_연령대": ["20대", "20대", "30대", "30대", "40대", "40대"],
        "프로필_성별": ["남", "여"] * 3,
        "Q1": ["오를 것이다", "내릴 것이다", "오를 것이다", "오를 것이다",
               "내릴 것이다", "오를 것이다"],
        "Q2": ["찬성", "반대", "찬성", "잘 모르겠다", "반대", "반대"],
    })


def _images(doc) -> list[bytes]:
    return [part.blob for part in doc.part.related_parts.values()
            if getattr(part, "content_type", "") == "image/png"]


def _has_color(png: bytes, hex_color: str, tolerance: int = 12) -> bool:
    target = tuple(int(hex_color.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
    with Image.open(io.BytesIO(png)) as image:
        image = image.convert("RGB")
        for count, color in image.getcolors(maxcolors=1 << 20) or []:
            if count > 50 and all(abs(a - b) <= tolerance
                                  for a, b in zip(color, target)):
                return True
    return False


# ---------------------------------------------------------------------------
# ③ 차트 자체
# ---------------------------------------------------------------------------
def test_font_is_bundled_pretendard_with_regular_and_bold():
    """차트 폰트 — 번들 Pretendard(Regular·Bold)가 실제로 잡힌다."""
    from pathlib import Path

    from matplotlib import font_manager

    assert font_family() == "Pretendard"
    regular = font_manager.findfont(
        font_manager.FontProperties(family="Pretendard", weight="regular"))
    bold = font_manager.findfont(
        font_manager.FontProperties(family="Pretendard", weight="bold"))
    assert Path(regular).name.startswith("Pretendard")
    assert Path(bold).name.startswith("Pretendard")
    assert Path(regular) != Path(bold)          # 굵은 글씨는 Bold 파일로


def test_bundled_pretendard_files_exist():
    from core.report_charts import _FONT_DIR

    for name in ("Pretendard-Regular.ttf", "Pretendard-Bold.ttf",
                 "OFL-Pretendard.txt"):
        assert (_FONT_DIR / name).exists(), name


def test_chart_rc_sets_pretendard_family():
    import matplotlib

    from core.report_charts import _rc

    with _rc():
        assert matplotlib.rcParams["font.sans-serif"][0] == "Pretendard"
        assert matplotlib.rcParams["font.family"] == ["sans-serif"]


def test_font_family_drops_entries_for_deleted_font_files():
    """번들 교체로 사라진 폰트가 캐시에 남아도 렌더링이 깨지지 않는다."""
    from pathlib import Path

    from matplotlib import font_manager

    fake = font_manager.FontEntry(
        fname="/nonexistent/assets/fonts/NanumGothic-Regular.ttf",
        name="NanumGothic", style="normal", variant="normal",
        weight=400, stretch="normal", size="scalable")
    font_manager.fontManager.ttflist.append(fake)
    font_family.cache_clear()
    try:
        assert font_family() == "Pretendard"
        assert all(Path(entry.fname).exists()
                   for entry in font_manager.fontManager.ttflist)
    finally:
        font_family.cache_clear()


def test_chart_returns_none_when_rendering_fails(monkeypatch):
    """렌더링 예외가 보고서 화면을 죽이지 않는다 — 그림만 생략."""
    import core.report_charts as charts

    def boom(fig):
        raise FileNotFoundError("/gone/font.ttf")

    monkeypatch.setattr(charts, "_save", boom)
    assert charts.distribution_bar_png([("가", 2, 66.7), ("나", 1, 33.3)]) is None
    rows = crosstab_by_dimension(_df(), "Q1", "프로필_연령대")[1]
    assert charts.crosstab_stacked_png(["오를 것이다", "내릴 것이다"], rows) is None


def test_chart_renders_korean_without_missing_glyphs(recwarn):
    png = distribution_bar_png([("오를 것이다", 2, 66.7),
                                ("내릴 것이다", 1, 33.3)])
    assert png
    messages = [str(w.message) for w in recwarn]
    assert not any("missing from font" in m or "Glyph" in m
                   for m in messages), messages


def test_distribution_chart_is_png_with_brand_colors_and_dpi():
    png = distribution_bar_png([("오를 것이다", 18, 60.0),
                                ("내릴 것이다", 9, 30.0),
                                ("해당 없음", 3, 10.0)])
    assert png and png[:8] == b"\x89PNG\r\n\x1a\n"
    with Image.open(io.BytesIO(png)) as image:
        assert round(image.info.get("dpi", (0, 0))[0]) == DPI
        assert image.width > 800           # 15.5cm 폭 고해상도
    assert _has_color(png, BRAND_TEAL)
    assert _has_color(png, BRAND_MINT)


def test_distribution_chart_needs_two_options_and_data():
    assert distribution_bar_png([]) is None
    assert distribution_bar_png([("하나뿐", 5, 100.0)]) is None
    assert distribution_bar_png([("a", 0, 0.0), ("b", 0, 0.0)]) is None


def test_crosstab_chart_renders_rows_and_needs_two_rows():
    rows = crosstab_by_dimension(_df(), "Q1", "프로필_연령대")[1]
    png = crosstab_stacked_png(["오를 것이다", "내릴 것이다"], rows)
    assert png and png[:8] == b"\x89PNG\r\n\x1a\n"
    assert _has_color(png, BRAND_TEAL)
    assert crosstab_stacked_png(["가", "나"], rows[:1]) is None
    assert crosstab_stacked_png(["가"], rows) is None
    assert crosstab_stacked_png(["가", "나"], []) is None


def test_wrap_label_keeps_full_text_for_long_option():
    label = "정부의 부동산 정책 방향에 대해 전반적으로 어떻게 생각하십니까"
    wrapped = wrap_label(label, width=10, max_lines=4)
    assert "\n" in wrapped
    assert len(wrapped.split("\n")) <= 4
    assert wrapped.replace("\n", "").replace(" ", "")[:30] in \
        label.replace(" ", "")[:30]


# ---------------------------------------------------------------------------
# ① 결과 보고서 — 표 + 차트
# ---------------------------------------------------------------------------
def test_result_report_embeds_chart_per_question_and_crosstab():
    data = ExportService.to_result_report_bytes(
        _df(), meta={"모델": "test"}, diagnostics=FINDINGS,
        questions=QUESTIONS)
    doc = Document(io.BytesIO(data))
    headings = [p.text for p in doc.paragraphs
                if p.style.name.startswith("Heading")]
    assert "문항별 응답 분포" in headings
    assert any(h.startswith("교차분석") for h in headings)
    assert "핵심 요약" in headings and "방법론 안내" in headings
    # 문항 2개 × (분포 1 + 교차 축 2 — 연령대·성별) = 6장
    assert len(_images(doc)) == 6
    for png in _images(doc):
        with Image.open(io.BytesIO(png)) as image:
            assert round(image.info.get("dpi", (0, 0))[0]) == DPI


def test_result_report_crosstab_covers_all_profile_axes():
    """교차분석은 데이터에 있는 프로필 축(연령대·성별)을 모두 다룬다."""
    doc = Document(io.BytesIO(ExportService.to_result_report_bytes(
        _df(), questions=QUESTIONS)))
    headings = [p.text for p in doc.paragraphs
                if p.style.name.startswith("Heading")]
    assert "교차분석 — 연령대별 응답" in headings
    assert "교차분석 — 성별별 응답" in headings


def test_result_report_crosstab_dims_can_be_limited():
    """crosstab_dims로 축을 골라 넣을 수 있다(연령대만 — 기존 동작)."""
    doc = Document(io.BytesIO(ExportService.to_result_report_bytes(
        _df(), questions=QUESTIONS,
        crosstab_dims=["프로필_연령대"])))
    headings = [p.text for p in doc.paragraphs
                if p.style.name.startswith("Heading")]
    assert "교차분석 — 연령대별 응답" in headings
    assert "교차분석 — 성별별 응답" not in headings
    assert len(_images(doc)) == 4


def test_result_report_has_no_pretest_sections():
    data = ExportService.to_word_bytes(_df(), diagnostics=FINDINGS,
                                       questions=QUESTIONS)
    doc = Document(io.BytesIO(data))
    headings = [p.text for p in doc.paragraphs
                if p.style.name.startswith("Heading")]
    assert "진단 결과" not in headings
    assert "문항별 상세 진단" not in headings


def test_result_report_table_numbers_match_chart_rows():
    rows = option_summary_rows(_df(), "Q1")
    assert [r[0] for r in rows] == ["오를 것이다", "내릴 것이다"]
    assert sum(r[1] for r in rows) == len(_df())
    assert sum(r[2] for r in rows) == pytest.approx(100.0)

    doc = Document(io.BytesIO(ExportService.to_result_report_bytes(
        _df(), questions=QUESTIONS)))
    dist_table = next(t for t in doc.tables
                      if t.rows[0].cells[0].text == "응답"
                      and t.rows[0].cells[2].text == "비율")
    table_rows = [(r.cells[0].text, int(r.cells[1].text), r.cells[2].text)
                  for r in dist_table.rows[1:]]
    assert table_rows == [(label, cnt, f"{pct:.1f}%")
                          for label, cnt, pct in rows]


def test_word_bytes_stays_compatible_with_result_report():
    a = Document(io.BytesIO(ExportService.to_word_bytes(
        _df(), questions=QUESTIONS)))
    b = Document(io.BytesIO(ExportService.to_result_report_bytes(
        _df(), questions=QUESTIONS)))
    assert [p.text for p in a.paragraphs if p.style.name.startswith("Heading")] \
        == [p.text for p in b.paragraphs if p.style.name.startswith("Heading")]


def test_result_report_without_questions_has_no_charts():
    doc = Document(io.BytesIO(ExportService.to_result_report_bytes(_df())))
    assert _images(doc) == []


def test_result_report_tolerates_empty_data():
    data = ExportService.to_result_report_bytes(pd.DataFrame(),
                                                questions=QUESTIONS)
    assert data[:2] == b"PK"


# ---------------------------------------------------------------------------
# ④ 프리테스트 보고서
# ---------------------------------------------------------------------------
def test_pretest_report_structure_and_findings():
    doc = Document(io.BytesIO(ExportService.to_pretest_report_bytes(
        _df(), meta={"모델": "test"}, diagnostics=FINDINGS,
        questions=QUESTIONS)))
    headings = [p.text for p in doc.paragraphs
                if p.style.name.startswith("Heading")]
    for expected in ("1. 프리테스트 개요", "2. 진단 결과 요약",
                     "3. 문항별 상세 진단", "4. 문제 없는 문항",
                     "재테스트 안내", "방법론 안내"):
        assert expected in headings
    body = "\n".join(p.text for p in doc.paragraphs)
    body += "\n".join(c.text for t in doc.tables for r in t.rows
                      for c in r.cells)
    assert "천장/바닥 효과" in body          # 유형 라벨
    assert "보기 추가" in body               # 해결책
    assert "최다 보기 60%" in body           # 근거(원인)
    assert "높음" in body
    assert _images(doc) == []               # 프리테스트 보고서에는 차트 없음


def test_pretest_report_lists_clean_questions():
    doc = Document(io.BytesIO(ExportService.to_pretest_report_bytes(
        _df(), diagnostics=FINDINGS[:1], questions=QUESTIONS)))
    body = "\n".join(p.text for p in doc.paragraphs)
    assert "Q2 · 정책 찬반" in body          # 이슈 없는 문항
    assert "Q1" not in body.split("문제 없는 문항")[-1].split("재테스트")[0]


def test_pretest_report_with_zero_findings_says_all_good():
    doc = Document(io.BytesIO(ExportService.to_pretest_report_bytes(
        _df(), meta={}, diagnostics=[], questions=QUESTIONS)))
    body = "\n".join(p.text for p in doc.paragraphs)
    assert "전 문항 양호" in body
    assert "이슈 0건" in body
    assert "없음 — 모든 문항에서" not in body


def test_pretest_report_tolerates_empty_inputs():
    data = ExportService.to_pretest_report_bytes(None, diagnostics=None,
                                                 questions=None)
    assert data[:2] == b"PK"
    doc = Document(io.BytesIO(data))
    body = "\n".join(p.text for p in doc.paragraphs)
    assert "전 문항 양호" in body


# ---------------------------------------------------------------------------
# 요약·분류 헬퍼
# ---------------------------------------------------------------------------
def test_finding_type_label_maps_known_problems():
    assert finding_type_label({"문제": "저분산 — 보기가 충분히 활용되지 않음"}) \
        == "저분산 (보기 미활용)"
    assert finding_type_label({"문제": "교차쿼터 셀 구조적 0 (관측 0건)"}) \
        == "보기 미출현 (구조적 0)"
    assert finding_type_label({"문제": "듣도 보도 못한 문제"}) == "듣도 보도 못한 문제"


def test_severity_and_type_counts():
    assert severity_counts(FINDINGS) == [("높음", 1), ("중간", 1), ("참고", 1)]
    assert dict(type_counts(FINDINGS)) == {
        "천장/바닥 효과 (응답 쏠림)": 1, "저분산 (보기 미활용)": 1,
        "패널-모집단 분포 차이": 1}
    assert severity_counts([]) == [] and type_counts([]) == []


def test_pretest_summary_counts_affected_questions():
    summary = pretest_summary(_df(), FINDINGS, QUESTIONS)
    assert summary["이슈 문항 수"] == 2
    assert "이슈 3건" in summary["총평"]
    assert "전 문항 양호" in pretest_summary(_df(), [], QUESTIONS)["총평"]


def test_profile_composition_rows_sum_to_100():
    rows = profile_composition_rows(_df())
    by_axis: dict[str, float] = {}
    for row in rows:
        by_axis[row["축"]] = by_axis.get(row["축"], 0.0) + row["비율"]
    assert by_axis == {"연령대": pytest.approx(100.0),
                       "성별": pytest.approx(100.0)}


def test_methodology_items_group_wrapped_lines():
    items = methodology_items("[방법론 안내]\n\n1. 첫 항목입니다.\n\n   이어지는 줄입니다.\n\n2. 둘째 항목.")
    assert items[0] == "[방법론 안내]"
    assert items[1] == "1. 첫 항목입니다. 이어지는 줄입니다."
    assert items[2] == "2. 둘째 항목."
    assert all("\n" not in item for item in items)

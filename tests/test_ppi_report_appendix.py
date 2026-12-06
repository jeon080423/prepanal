"""PPI 하이브리드 보정 결과 → 결과 보고서 부록 연결 (3단계 — 피주임, 2026-12-06).

여기서 고정하는 계약:

    ① 5단계에서 계산한 보정 묶음을 `to_result_report_bytes(ppi_results=...)`로
       넘기면 [부록]에 문항별 보정표와 적용선 판정이 실린다.
    ② 표는 문항명·합성/파일럿 표본 수·보기별 합성·파일럿·보정항(%p)·보정 후·
       95% CI·유효 표본을 담는다.
    ③ 적용선은 전체 분포와 교차 분석을 나누고, '전체 마진 보정값은 교차표
       셀에 물려주지 않음'을 명시한다.
    ④ '해석 시 유의사항'에도 PPI 한계를 한 줄 더한다(외부 고객용 톤).
    ⑤ `ppi_results`가 없거나 비면(``None``·``{}``·``[]``) 종전 보고서와
       출력이 같다(하위 호환).
    ⑥ 앱은 현재 프로젝트·현재 합성 분포의 보정 결과만 보고서에 넘긴다 —
       다른 프로젝트의 옛 수치가 섞이지 않는다.
    ⑦ 다운로드 캡션은 옛 용어('핵심 소견')가 아니라 실제 보고서 구조를 적는다.
"""
import io
import re
from pathlib import Path

import pandas as pd
import pytest
from docx import Document

import app
from core.report_generator import _normalize_ppi_results
from core.services import ExportService


QUESTIONS = [
    {"id": "Q1", "type": "single", "text": "이용 플랫폼",
     "options": ["쿠팡", "네이버쇼핑", "G마켓"]},
    {"id": "Q2", "type": "likert", "text": "만족도",
     "options": ["매우 만족", "만족", "보통"]},
]
PILOT_CSV = "보기,건수\n쿠팡,18\n네이버쇼핑,12\nG마켓,10"
PPI_HEADING = "[부록] 인간 파일럿 대조 보정(PPI) 결과"


def make_df(n: int = 60) -> pd.DataFrame:
    rows = []
    for i in range(n):
        rows.append({
            "프로필_연령대": ["20대", "30대", "40대"][i % 3],
            "프로필_성별": ["남성", "여성"][i % 2],
            "Q1": ["쿠팡", "네이버쇼핑", "쿠팡", "G마켓"][i % 4],
            "Q2": ["매우 만족", "만족", "보통"][i % 3],
        })
    return pd.DataFrame(rows)


def make_payload(project_id: str | None = None) -> dict:
    df = make_df()
    payload = app._ppi_estimate_for_question(
        QUESTIONS[0], app._ppi_synthetic_distribution(df, "Q1"), PILOT_CSV,
        cell_sizes=app._ppi_cell_sizes(df, QUESTIONS[0]))
    payload["question"] = QUESTIONS[0]
    payload["synthetic_n"] = sum(app._ppi_synthetic_distribution(df, "Q1").values())
    payload["source_name"] = "붙여넣은 표"
    payload["label"] = "Q1. 이용 플랫폼"
    return payload


def render(ppi_results=None, meta=None):
    data = ExportService.to_result_report_bytes(
        make_df(), meta=meta, questions=QUESTIONS, ppi_results=ppi_results)
    return Document(io.BytesIO(data))


def headings(doc):
    return [p.text for p in doc.paragraphs if p.style.name.startswith("Heading")]


def paragraph_texts(doc):
    return [p.text for p in doc.paragraphs]


def table_texts(doc):
    return [[[c.text for c in row.cells] for row in table.rows]
            for table in doc.tables]


@pytest.fixture(scope="module")
def ppi_doc():
    return render([make_payload()])


@pytest.fixture(scope="module")
def plain_doc():
    return render(None)


# ① 부록 렌더 ---------------------------------------------------------------
def test_ppi_appendix_heading_and_question_heading(ppi_doc):
    titles = headings(ppi_doc)
    assert PPI_HEADING in titles
    idx = titles.index(PPI_HEADING)
    assert titles[idx + 1] == "Q1. 이용 플랫폼"


def test_ppi_appendix_comes_after_body_sections(ppi_doc):
    titles = headings(ppi_doc)
    assert titles.index(PPI_HEADING) > titles.index("해석 시 유의사항")
    assert titles.index(PPI_HEADING) > titles.index("방법론 안내")
    # 본문 장 순서는 그대로다.
    order = [titles.index("조사 개요"), titles.index("핵심 요약"),
             titles.index("문항별 응답 분포")]
    assert order == sorted(order)


def test_ppi_appendix_omitted_without_results(plain_doc):
    assert PPI_HEADING not in headings(plain_doc)
    assert not any("PPI" in text for text in paragraph_texts(plain_doc))


# ② 표 내용 ---------------------------------------------------------------
def test_table_has_sample_counts_and_columns(ppi_doc):
    notes = " ".join(paragraph_texts(ppi_doc))
    assert "합성 60명" in notes
    assert "파일럿 40명" in notes
    table = next(t for t in ppi_doc.tables
                 if t.rows[0].cells[0].text == "보기")
    headers = [c.text for c in table.rows[0].cells]
    assert headers == ["보기", "합성", "파일럿", "보정항(%p)", "보정 후",
                       "95% CI", "유효 n"]
    assert len(table.rows) == 4          # 머리글 + 보기 3개


def test_table_values_match_estimate(ppi_doc):
    payload = make_payload()
    estimate = payload["estimate"]
    table = next(t for t in ppi_doc.tables
                 if t.rows[0].cells[0].text == "보기")
    body = {row.cells[0].text: [c.text for c in row.cells]
            for row in table.rows[1:]}
    for row in estimate["rows"]:
        cells = body[row["option"]]
        assert cells[1] == f"{row['synthetic'] * 100:.1f}%"
        assert cells[2] == f"{row['human'] * 100:.1f}%"
        assert cells[3] == f"{row['bias_pp']:+.1f}"
        assert cells[4] == (f"{estimate['corrected'][row['option']] * 100:.1f}%")
        assert cells[5] == f"{row['ci_low'] * 100:.1f}~{row['ci_high'] * 100:.1f}"
        assert cells[6] == f"{row['n_eff']:.0f}"


# ③ 적용선 판정 ------------------------------------------------------------
def test_scope_line_and_crosstab_exclusion(ppi_doc):
    text = " ".join(paragraph_texts(ppi_doc))
    assert "적용선 판정" in text
    assert "전체 분포:" in text and "교차 분석:" in text
    assert "전체 마진 보정값은 교차표 셀에 물려주지 않습니다" in text
    assert ppi_doc.tables  # 적용선 판정에도 표가 있다


def test_scope_levels_come_from_the_bundle():
    payload = make_payload()
    scope = payload["scope"]
    data = ExportService.to_result_report_bytes(
        make_df(), questions=QUESTIONS, ppi_results=[payload])
    text = " ".join(p.text for p in Document(io.BytesIO(data)).paragraphs)
    labels = {"ok": "적용 가능", "caution": "주의", "blocked": "적용 불가",
              "unknown": "판정 안 함"}
    assert labels[scope["margin"]["level"]] in text
    assert labels[scope["crosstab"]["level"]] in text


# ④ 해석 시 유의사항 -------------------------------------------------------
def test_caution_adds_ppi_limit_line(ppi_doc):
    bullets = [p.text for p in ppi_doc.paragraphs
               if p.style.name == "List Bullet"]
    assert any("PPI" in b and "교차표 셀" in b for b in bullets)
    plain = [p.text for p in render(None).paragraphs
             if p.style.name == "List Bullet"]
    assert not any("PPI" in b for b in plain)


# ⑤ 하위 호환 -------------------------------------------------------------
@pytest.mark.parametrize("empty", [None, {}, []])
def test_empty_results_are_identical_to_default(empty):
    default = render(None)
    other = render(empty)
    assert headings(default) == headings(other)
    assert paragraph_texts(default) == paragraph_texts(other)
    assert table_texts(default) == table_texts(other)


def test_signature_stays_positional_compatible():
    # 기존 호출부(위치 인자 4개)가 그대로 동작한다.
    data = ExportService.to_result_report_bytes(
        make_df(), None, [], QUESTIONS)
    assert data[:2] == b"PK"


# ⑥ 정규화 ---------------------------------------------------------------
def test_normalize_accepts_bundle_list_dict_and_raw_estimate():
    payload = make_payload()
    assert len(_normalize_ppi_results([payload])) == 1
    assert len(_normalize_ppi_results({"Q1|x": payload})) == 1
    assert len(_normalize_ppi_results([payload["estimate"]])) == 1
    assert _normalize_ppi_results(None) == []
    assert _normalize_ppi_results([{}, {"estimate": {}}]) == []


# ⑦ 앱 배선 --------------------------------------------------------------
def test_report_payloads_none_when_nothing_calculated():
    df = make_df()
    assert app._ppi_report_payloads(QUESTIONS, df, "proj", stored={}) is None
    assert app._ppi_report_payloads(None, df, "proj", stored={}) is None
    assert app._ppi_report_payloads(QUESTIONS, None, "proj", stored={}) is None


def test_report_payloads_only_current_project_and_distribution():
    df = make_df()
    synthetic = app._ppi_synthetic_distribution(df, "Q1")
    key = app._ppi_result_key("proj-a", "Q1", synthetic)
    stale_key = app._ppi_result_key("proj-b", "Q1", synthetic)
    old_dist_key = app._ppi_result_key("proj-a", "Q1", {"쿠팡": 1})
    payload = make_payload()
    stored = {key: payload, stale_key: payload, old_dist_key: payload}
    out = app._ppi_report_payloads(QUESTIONS, df, "proj-a", stored=stored)
    assert out and len(out) == 1
    assert out[0]["question_id"] == "Q1"
    assert out[0]["question"]["text"] == "이용 플랫폼"
    assert out[0]["synthetic_n"] == sum(synthetic.values())
    # 다른 프로젝트로 옮기면 그 프로젝트의 보정이 없으므로 비어야 한다.
    assert app._ppi_report_payloads(QUESTIONS, df, "proj-c", stored=stored) is None


# ⑧ 소스 가드 — 다운로드 배선·캡션 ------------------------------------------
def test_step5_passes_ppi_results_to_result_report():
    src = (Path(__file__).resolve().parents[1] / "app.py").read_text(
        encoding="utf-8")
    assert "ppi_results=_ppi_report_payloads(" in src
    assert "export_service.to_result_report_bytes(" in src


def test_download_caption_names_new_report_structure():
    src = (Path(__file__).resolve().parents[1] / "app.py").read_text(
        encoding="utf-8")
    caption_area = src.split('"결과 보고서 (.docx)"', 1)[1].split("st.divider()", 1)[0]
    assert "핵심 소견" not in caption_area
    for phrase in ("조사 개요", "핵심 요약", "문항별 응답 분포",
                   "교차분석", "해석 시 유의사항"):
        assert phrase in caption_area
    assert "PPI" in caption_area

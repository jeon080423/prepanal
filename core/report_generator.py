"""보고서·내보내기 생성 (core/report_generator.py)

결과 보고서·프리테스트 보고서·수정 설문지 초안의 DOCX 렌더링과, 표·차트를
한 묶음으로 놓는 페이지 배치를 모은다. 2026-12-06 이전에는 이 코드가
``core/services.py`` 안에 있었고, 보고서를 고칠 때마다 생성·보정 코드와
같은 파일을 건드려야 했다(4번 외부용 보고서 고도화, 피투).

계약 — 이 모듈이 지키는 세 가지
    - 표·차트·요약 문장은 **넘겨받은 값만** 쓴다. 새 수치를 만들지 않는다.
    - 차트는 표와 같은 값(건수·비율)으로만 그린다. 그래서 숫자가 어긋나지 않는다.
    - 문서를 만들 수 없는 입력(빈 데이터·보기 1개)은 빈 보고서로 끝내고,
      차트 하나가 실패해도 표만으로 보고서를 낸다.

``core.services.ExportService``가 이 모듈의 ``build_*`` 함수에 위임하고,
기존 이름은 호환을 위해 ``core.services``에서 그대로 다시 내보낸다.
"""

from __future__ import annotations

import io
import math
import re
import unicodedata
from datetime import datetime, timedelta, timezone

import pandas as pd
from config import METHODOLOGY_NOTE, MULTI_SEP

from .diagnostics import findings_to_dataframe
from .question_types import get_question_type


def _is_blank_answer(value) -> bool:
    """공란·결측 판정 — 생성 로직(core.services)과 같은 기준을 쓴다.

    이 모듈은 ``core.services``가 불러 쓰는 쪽이라, 반대 방향(services →
    report_generator) import는 순환 import가 된다. 그래서 판정 함수만
    호출 시점에 가져와 의존 방향을 한쪽으로 유지한다.
    """
    from .services import _is_blank_answer as _impl
    return _impl(value)


# ----------------------------------------------------------------------------
# 합성 표기 표준화 (Phase 2)
# ----------------------------------------------------------------------------
# 다운로드 산출물(xlsx/docx)과 수정 설문지 초안은 합성 응답 기반 사전 테스트
# 결과임을 표지에 명시한다. 표기는 추가만 하고 기존 시트·컬럼·표 구조는
# 그대로 둔다.
_SYNTHETIC_LABEL = "[합성 응답 · Pre-test]"

_SYNTHETIC_NOTE = (
    "본 산출물은 합성 응답(가상 응답) 기반 사전 테스트(Pre-test) 결과입니다. "
    "실제 조사 전 실측으로 확정해야 합니다."
)


def _normalize_finding_text(value) -> str:
    """finding/문항 텍스트 비교용 정규화: NFKC + 공백 정리."""
    return re.sub(r"\s+", " ",
                  unicodedata.normalize("NFKC", str(value or ""))).strip()


def _finding_matches_question(finding: dict, question: dict) -> bool:
    """진단 finding이 해당 문항에 대한 것인지 느슨하게 매칭한다.

    diagnose()는 '문항' 값으로 문항 텍스트(qtext)를 넣지만, 다른 호출부는
    문항 ID(Q12 등)를 넣을 수 있다. 그래서 ID가 일치하면 ID로, 아니면
    텍스트 포함 여부로 매칭한다. "(전체)"·"(패널 구성)" 같은 문항 무관
    finding은 어떤 문항과도 매칭하지 않는다 (요약에만 들어간다).
    """
    if not isinstance(finding, dict) or not isinstance(question, dict):
        return False
    f_q = _normalize_finding_text(finding.get("문항", ""))
    if not f_q:
        return False
    qid = _normalize_finding_text(question.get("id", ""))
    qtext = _normalize_finding_text(question.get("text", ""))
    if qid:
        # ID 정확 일치 또는 "Q12. ..."처럼 ID로 시작하는 표기
        if f_q == qid:
            return True
        if re.match(rf"{re.escape(qid)}(?![0-9])", f_q):
            return True
    if qtext and f_q:
        # 텍스트 정확 일치 또는 한쪽이 다른 쪽을 포함 (짧은 문자열의
        # 우연한 부분일치는 제외 — 8자 이상일 때만 포함 매칭).
        if f_q == qtext:
            return True
        if len(f_q) >= 8 and (f_q in qtext or qtext in f_q):
            return True
    return False


def _findings_for_question(question: dict,
                           findings: list[dict]) -> list[dict]:
    """한 문항에 매칭되는 findings만 골라낸다 (원본 순서 유지)."""
    return [f for f in (findings or [])
            if _finding_matches_question(f, question)]


def _improvement_rows(findings: list[dict]) -> list[dict]:
    """'개선 제안' 섹션용으로 findings를 정규화한다 (.get() 안전 접근)."""
    rows = []
    for f in (findings or []):
        if not isinstance(f, dict):
            continue
        rows.append({
            "문항": str(f.get("문항", "") or ""),
            "문제": str(f.get("문제", "") or ""),
            "근거": str(f.get("근거", "") or ""),
            "해결책": str(f.get("해결책", "") or ""),
            "심각도": str(f.get("심각도", "") or ""),
        })
    return rows


# 교차분석에 쓸 프로필 축 — 앞에 있는 것부터 쓴다 (있을 때만).
CROSSTAB_DIMENSIONS = ("프로필_연령대", "프로필_성별", "프로필_지역")
# 교차표에 넣을 보기 수 상한. 넘는 보기는 '기타'로 묶는다.
CROSSTAB_MAX_OPTIONS = 5
# '모르겠다'류 보기를 찾는 조각 — 유보 비중 소견에만 쓴다.
_UNDECIDED_FRAGMENTS = ("모르겠", "유보", "해당 없음")


def pick_crosstab_dimension(df: pd.DataFrame) -> str | None:
    """교차분석에 쓸 프로필 축 하나를 고른다. 없으면 None."""
    if df is None or df.empty:
        return None
    for col in CROSSTAB_DIMENSIONS:
        if col in df.columns and df[col].notna().any():
            return col
    return None


def crosstab_dimensions(df: pd.DataFrame,
                        configured=None) -> list[str]:
    """보고서에 넣을 교차분석 축 목록 — 데이터에 있고 값이 2개 이상인 축.

    기본은 연령대·성별·지역(권역) 전부다(이슈 #122). ``configured``로 순서나
    부분집합을 지정할 수 있고, 없으면 예전처럼 연령대만 쓰려면
    ``[pick_crosstab_dimension(df)]``를 넘기면 된다.
    """
    if df is None or getattr(df, "empty", True):
        return []
    dims: list[str] = []
    for dim in (configured or CROSSTAB_DIMENSIONS):
        if dim not in df.columns:
            continue
        values = df[dim].dropna().astype(str)
        if values.nunique() >= 2:
            dims.append(dim)
    return dims


def _question_heading(question: dict) -> str:
    """문항 소제목 — 'Q1. 문항 문구'처럼 문항 번호를 함께 적는다."""
    question = question or {}
    qid = str(question.get("id") or "").strip()
    text = str(question.get("text") or "").strip()
    if qid and text:
        return f"{qid}. {text}"
    return text or qid


def crosstab_by_dimension(df: pd.DataFrame, qid: str, dimension: str,
                          max_options: int = CROSSTAB_MAX_OPTIONS,
                          question: dict | None = None
                          ) -> tuple[list[str], list[dict]]:
    """문항 × 프로필 축 교차표 (행 백분율) — (보기 목록, 행 목록).

    각 행은 ``{"구분": 값, "n": 건수, "비율": {보기: %}}`` 이고, 행 안의
    비율 합은 100이다(공란·결측은 분모에서 빼지 않고 '해당 없음'으로 센다).
    결측(NaN) 비율은 화면·보고서에서 '해당 없음' 하나로 합친다.
    보기가 max_options를 넘으면 남는 보기를 '기타'로 묶는다.
    ``question``을 주면 척도형 문항의 보기 원순서를 지킨다.
    """
    if df is None or df.empty or qid not in df.columns or dimension not in df.columns:
        return [], []
    frame = df[[dimension, qid]].copy()
    frame[dimension] = frame[dimension].fillna("(미상)").astype(str)
    answers = frame[qid].astype(object)
    answers = answers.where(~answers.isna(), "")
    answers = answers.astype(str).map(
        lambda v: "해당 없음" if _is_blank_answer(v) else v)
    frame["_answer"] = answers

    counts = frame.groupby([dimension, "_answer"]).size().unstack(fill_value=0)
    if counts.empty:
        return [], []
    totals = counts.sum(axis=1)
    stacked = counts.div(totals, axis=0) * 100.0

    order = counts.sum(axis=0).sort_values(ascending=False).index.tolist()
    order = ordered_options(question, order)     # 척도형이면 원순서 유지
    options = order[:max_options]
    rest = order[max_options:]
    rows = []
    for label in totals.index:
        share = {opt: float(stacked.loc[label, opt]) for opt in options}
        if rest:
            share["기타"] = float(stacked.loc[label, rest].sum())
        rows.append({"구분": str(label), "n": int(totals.loc[label]),
                     "비율": share})
    return list(options) + (["기타"] if rest else []), rows


def report_highlights(df: pd.DataFrame, questions: list[dict] | None,
                      findings: list[dict] | None,
                      dimension: str | None) -> list[str]:
    """리포트 '핵심 소견' 문장 목록 — 데이터에서 계산한 값만 쓴다.

    LLM을 부르지 않고, 임계값을 넘지 않은 문제를 만들어 내지 않는다.
    계산할 수 없는 항목은 그 문장을 아예 넣지 않는다.
    """
    if df is None or df.empty:
        return []
    questions = [q for q in (questions or []) if isinstance(q, dict)]
    out = [f"합성 응답 {len(df):,}건 · 문항 {len(questions)}개"
           + (f" · 교차분석 축 {dimension.replace('프로필_', '')}"
              if dimension else "")]

    # 1) 가장 쏠린 문항 — 최다 보기 비중이 가장 큰 문항
    top = None
    for q in questions:
        qid = q.get("id")
        if not qid or qid not in df.columns:
            continue
        series = df[qid].astype(object).where(~df[qid].isna(), "").astype(str)
        series = series[~series.map(_is_blank_answer)]
        if series.empty:
            continue
        share = series.value_counts(normalize=True)
        label = str(share.index[0])
        value = float(share.iloc[0]) * 100.0
        if top is None or value > top[2]:
            top = (qid, label, value)
    if top:
        out.append(f"가장 쏠린 문항은 {top[0]} — '{top[1]}' {top[2]:.1f}%입니다.")

    # 2) 프로필 축에 따라 가장 갈리는 문항 — 최다 보기 비중의 최대−최소
    spread = None
    if dimension:
        for q in questions:
            qid = q.get("id")
            options, rows = crosstab_by_dimension(df, qid, dimension)
            if not rows or not options:
                continue
            main = options[0]
            values = [r["비율"].get(main, 0.0) for r in rows if r["n"] >= 5]
            if len(values) < 2:
                continue
            gap = max(values) - min(values)
            if spread is None or gap > spread[3]:
                spread = (qid, main, (min(values), max(values)), gap)
    if spread:
        low, high = spread[2]
        out.append(
            f"{spread[0]}의 '{spread[1]}' 응답은 "
            f"{dimension.replace('프로필_', '')}별 {low:.1f}~{high:.1f}% "
            f"(격차 {spread[3]:.1f}%p)로 가장 크게 갈립니다.")

    # 3) '모르겠다'류 응답이 가장 많은 문항
    undecided = None
    for q in questions:
        qid = q.get("id")
        if not qid or qid not in df.columns:
            continue
        series = df[qid].astype(object).where(~df[qid].isna(), "").astype(str)
        hit = series.map(
            lambda v: any(frag in v for frag in _UNDECIDED_FRAGMENTS))
        if not hit.any():
            continue
        value = float(hit.mean()) * 100.0
        if undecided is None or value > undecided[1]:
            undecided = (qid, value)
    if undecided:
        out.append(f"'모르겠다·유보' 응답은 {undecided[0]}에서 "
                   f"{undecided[1]:.1f}%로 가장 많습니다.")

    # 4) 진단 findings 요약 (없으면 '없음'을 사실대로)
    high = sum(1 for f in (findings or [])
               if isinstance(f, dict) and f.get("심각도") == "높음")
    mid = sum(1 for f in (findings or [])
              if isinstance(f, dict) and f.get("심각도") not in ("높음",))
    if findings:
        out.append(f"진단에서 {len(findings)}건(높음 {high}건, 중간 {mid}건)이 "
                   "보고되었습니다. 항목별 근거와 해결책은 프리테스트 보고서에 "
                   "정리했습니다.")
    else:
        out.append("진단에서 임계값을 넘은 문제는 보고되지 않았습니다.")
    return out


def _question_type_label(qtype: str) -> str:
    """문항 유형 코드를 표시용 라벨로 바꾼다 (미등록 유형은 코드 그대로)."""
    try:
        return get_question_type(qtype).label
    except Exception:
        return str(qtype or "")


_REPORT_FONT = "Pretendard"     # 보고서·차트 공통 폰트 (assets/fonts 번들)


def _set_rfonts(rpr, font_name: str = _REPORT_FONT) -> None:
    """``w:rPr`` 하나의 폰트를 Pretendard로 바꾼다.

    Word의 제목·표 스타일은 ``w:asciiTheme`` 같은 *테마* 폰트를 쓰기 때문에
    ``w:ascii``만 바꿔서는 화면에 적용되지 않는다. 테마 속성을 지우고
    ascii·hAnsi·eastAsia·cs 네 자리를 모두 같은 이름으로 채운다(한글 포함).
    """
    from docx.oxml.ns import qn

    try:
        rfonts = rpr.get_or_add_rFonts()
    except AttributeError:               # 일반 lxml 요소로 읽힌 경우
        rfonts = rpr.find(qn("w:rFonts"))
        if rfonts is None:
            from docx.oxml import OxmlElement
            rfonts = OxmlElement("w:rFonts")
            rpr.insert(0, rfonts)
    for attr in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
        if rfonts.get(qn(attr)) is not None:
            del rfonts.attrib[qn(attr)]
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        rfonts.set(qn(attr), font_name)


def _apply_docx_fonts(doc, font_name: str = _REPORT_FONT) -> None:
    """문서 전체(스타일·본문·표·머리글/바닥글)의 폰트를 Pretendard로 통일한다.

    스타일 정의(docDefaults 포함)와 실제 run에 모두 적용해야 Word가 테마
    폰트로 되돌리지 않는다. 문서를 저장하기 직전에 한 번 호출한다.
    """
    from docx.oxml.ns import qn

    for rpr in doc.styles.element.iter(qn("w:rPr")):
        _set_rfonts(rpr, font_name)
    for style in doc.styles:
        try:
            if style.font is not None:
                style.font.name = font_name
        except Exception:            # 폰트가 없는 스타일은 건너뛴다
            continue

    paragraphs = list(doc.paragraphs)
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                paragraphs.extend(cell.paragraphs)
    for section in doc.sections:
        for part in (section.header, section.footer,
                     section.first_page_header, section.first_page_footer,
                     section.even_page_header, section.even_page_footer):
            try:
                paragraphs.extend(part.paragraphs)
            except Exception:
                continue
    for par in paragraphs:
        for run in par.runs:
            _set_rfonts(run._element.get_or_add_rPr(), font_name)


# ---------------------------------------------------------------------------
# 페이지 나눔 — 문항 소제목·표·차트를 한 묶음으로 (이슈 #122)
# ---------------------------------------------------------------------------
# Word의 keep_with_next만으로는 렌더러(Word·Google Docs)에 따라 표와 그림이
# 갈라진다. 묶음 높이를 미리 어림해 들어갈 자리가 없으면 **명시적 페이지
# 나눔**을 먼저 넣는다. 어림값은 조금 넉넉하게(여백 포함) 잡는다.
_PAGE_USABLE_CM = 23.0          # A4 29.7cm - 여백 2.5cm씩 - 여유분 1.7cm
_TABLE_HEADER_CM = 0.9
_TABLE_ROW_CM = 0.58
_HEADING_L2_CM = 1.4
_CAPTION_CM = 0.9               # 그림 캐션 + 그림 아래 여백
_GROUP_PAD_CM = 0.3             # 묶음 사이 여유(어림 오차 흡수)
_BULLET_CM = 0.55
_FIGURE_WIDTH_IN = 6.6          # report_charts.FIGURE_WIDTH_IN와 같아야 한다
_CHART_PRINT_CM = 15.5          # 보고서에 넣는 그림 폭(_CHART_WIDTH_CM와 같다)


def _chart_height_cm(row_count: int, option_count: int = 0,
                     stacked: bool = False) -> float:
    """차트 인쇄 높이(cm) 근사 — report_charts의 높이 공식과 같게 유지한다."""
    scale = _CHART_PRINT_CM / (_FIGURE_WIDTH_IN * 2.54)
    if stacked:
        ncol = 2 if option_count > 4 else min(option_count, 3) or 1
        legend_rows = math.ceil(option_count / ncol)
        inches = max(1.8, 0.42 * row_count + 0.65 + 0.26 * legend_rows)
    else:
        inches = max(1.4, 0.36 * row_count + 0.45)
    return inches * 2.54 * scale


class _PageTracker:
    """지금까지 쓴 페이지 높이를 어림해, 묶음이 안 들어가면 페이지를 나눈다.

    나눔은 별도 빈 문단이 아니라 다음 제목의 ``page_break_before``로 걷는다 —
    빈 문단이 페이지를 하나 더 먹어 빈 페이지가 생기는 것을 막는다.
    """

    def __init__(self, used_cm: float = 0.0):
        self.used = used_cm

    def add(self, height_cm: float) -> None:
        self.used += height_cm

    def must_break(self, height_cm: float) -> bool:
        """다음 묶음이 지금 페이지에 안 들어가면 True."""
        return bool(self.used) and self.used + height_cm > _PAGE_USABLE_CM

    def advance(self, height_cm: float, broke: bool) -> None:
        self.used = height_cm if broke else self.used + height_cm

    def table_cm(self, row_count: int) -> float:
        return _TABLE_HEADER_CM + _TABLE_ROW_CM * max(1, row_count)


def _table_height_cm(headers, rows, widths_cm=None) -> float:
    """표 인쇄 높이(cm) — 긴 보기 라벨이 여러 줄로 접히는 것을 반영한다.

    행 수만으로 어림하면(예: 30자 보기가 세 줄로 접히는 서울대공원 다중선택
    문항) 실제 표가 더 높아져, 그림+표 묶음이 페이지에서 갈라진다.
    """
    headers = [str(h) for h in headers]
    widths = list(widths_cm) if widths_cm else _auto_column_widths(headers, rows)
    chars_per_cm = 3.6                      # 10pt Pretendard 기준(한글 1자≈2단위)
    # 머리글
    head_lines = max([math.ceil(_display_width(h) / max(1.0, w * chars_per_cm))
                      for h, w in zip(headers, widths)] or [1])
    total = _TABLE_HEADER_CM + max(0, head_lines - 1) * 0.42
    for values in rows:
        lines = 1
        for value, w in zip(values, widths):
            lines = max(lines, math.ceil(_display_width(str(value))
                                         / max(1.0, w * chars_per_cm)))
        total += max(_TABLE_ROW_CM, 0.42 * lines + 0.16)
    return total


def _setup_docx_document():
    """보고서용 DOCX 문서 뼈대 (Pretendard 기본 폰트 · 10pt)."""
    from docx import Document
    from docx.shared import Pt

    doc = Document()
    doc.styles["Normal"].font.size = Pt(10)
    _apply_docx_fonts(doc)
    _apply_report_heading_style(doc)
    return doc


def _apply_report_heading_style(doc) -> None:
    """표지·제목을 논문식으로 단순하게 — 기본 템플릿의 파란 밑줄과 네이비를 지운다."""
    from docx.oxml.ns import qn
    from docx.shared import RGBColor

    title = doc.styles["Title"]
    p_pr = title.element.pPr
    if p_pr is not None:                 # 표지 제목 아래 파란 가로선 제거
        for borders in p_pr.findall(qn("w:pBdr")):
            p_pr.remove(borders)
    for name in ("Title", "Heading 1", "Heading 2", "Heading 3"):
        try:
            doc.styles[name].font.color.rgb = RGBColor.from_string(
                _APA_CHARCOAL)
        except (KeyError, AttributeError):
            continue


# ---------------------------------------------------------------------------
# Word 보고서 (결과 보고서 · 프리테스트 보고서) — 이슈 #113
# ---------------------------------------------------------------------------
# 보고서는 두 가지로 나뉜다.
#   · 결과 보고서  : 조사 결과(문항별 분포·연령대별 교차분석 + 차트) 중심
#   · 프리테스트 보고서: 설문지 사전 진단(이슈 목록·해결책·재테스트 안내) 전용
# 두 보고서는 같은 표·같은 수치를 쓰고, 차트는 표 값을 그대로 그린다.
_RESULT_REPORT_TITLE = "조사 결과 보고서"
_PRETEST_REPORT_TITLE = "설문지 프리테스트 진단 보고서"
_CHART_WIDTH_CM = 15.5          # A4 본문 폭에 맞춘 그림 폭
_SEVERITY_ORDER = ("높음", "중간", "참고", "낮음")

# 진단 문제 문구 → 보고서용 진단 유형 (앞에서부터 먼저 맞는 것)
_FINDING_TYPES = (
    ("천장/바닥", "천장/바닥 효과 (응답 쏠림)"),
    ("저분산", "저분산 (보기 미활용)"),
    ("부실 주관식", "부실 주관식 응답"),
    ("구조적 0", "보기 미출현 (구조적 0)"),
    ("동일 응답 패턴", "동일 응답 패턴"),
    ("앵커 불일치", "앵커 불일치"),
    ("패널-모집단", "패널-모집단 분포 차이"),
    ("교차쿼터", "교차쿼터 셀 편차"),
    ("무응답", "무응답 과다"),
)


def finding_type_label(finding: dict) -> str:
    """진단 결과 하나의 '진단 유형' 라벨 — 문제 문구에서 규칙으로 분류한다."""
    problem = str((finding or {}).get("문제", "") or "")
    for key, label in _FINDING_TYPES:
        if key in problem:
            return label
    return problem.split("—")[0].strip() or "기타"


def severity_counts(findings: list[dict]) -> list[tuple[str, int]]:
    """심각도별 건수 — 알려진 순서(높음·중간·참고·낮음) 뒤에 나머지."""
    counts: dict[str, int] = {}
    for f in findings or []:
        if not isinstance(f, dict):
            continue
        sev = str(f.get("심각도", "") or "미지정")
        counts[sev] = counts.get(sev, 0) + 1
    ordered = [(s, counts.pop(s)) for s in _SEVERITY_ORDER if s in counts]
    ordered += sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return ordered


def type_counts(findings: list[dict]) -> list[tuple[str, int]]:
    """진단 유형별 건수 — 많은 유형부터."""
    counts: dict[str, int] = {}
    for f in findings or []:
        if not isinstance(f, dict):
            continue
        label = finding_type_label(f)
        counts[label] = counts.get(label, 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))


def option_summary_rows(df: pd.DataFrame, qid: str,
                        question: dict | None = None
                        ) -> list[tuple[str, int, float]]:
    """문항 분포의 ``(보기, 건수, 비율%)`` — 표와 차트가 같은 값을 쓰게 한다.

    공란·결측은 '해당 없음' 하나로 합치고, 비율의 분모는 전체 응답자 수다.
    순서: 척도형(리커트·순서형) 문항은 **보기 원순서(척도순)**를 지키고,
    명목형 문항만 빈도 내림차순이다(이슈 #122, 피투 의견).
    """
    if df is None or getattr(df, "empty", True) or qid not in df.columns:
        return []
    total = len(df)
    if not total:
        return []
    if str((question or {}).get("type")) == "multi":
        # 다중선택: 응답 문자열("보기A;보기B")을 보기 단위로 풀어 센다.
        # (조합 문자열을 그대로 세면 'A;B' 같은 조합이 하나의 보기가 돼
        #  분포가 읽히지 않는다 — 2026-12-05 서울대공원 보고서에서 확인)
        counter: dict[str, int] = {}
        blank = 0
        for raw in df[qid].astype(str):
            parts = [p.strip() for p in str(raw).split(MULTI_SEP) if p.strip()]
            if not parts:
                blank += 1
                continue
            for part in parts:
                counter[part] = counter.get(part, 0) + 1
        rows = [(opt, counter[opt], counter[opt] / total * 100.0)
                for opt in ordered_options(question, list(counter))]
        if blank:
            rows.append(("해당 없음", blank, blank / total * 100.0))
        return rows
    counts = df[qid].astype(str).value_counts()
    present = [str(v) for v in counts.index if not _is_blank_answer(v)]
    lookup = {str(v): int(c) for v, c in counts.items()}
    rows = [(value, lookup.get(value, 0),
             lookup.get(value, 0) / total * 100.0)
            for value in ordered_options(question, present)]
    blank = int(sum(c for v, c in counts.items() if _is_blank_answer(v)))
    if blank:
        rows.append(("해당 없음", blank, blank / total * 100.0))
    return rows


# 척도형 문항 유형 코드 — 보기 원순서(척도순)를 지킨다.
_ORDINAL_TYPES = ("likert", "scale", "ordinal", "rank", "ordering")
# 극성 쌍 — 유형이 '단일선택'이어도 이 쌍이 보기에 있으면 척도로 본다.
_POLAR_PAIRS = (("오를", "내릴"), ("상승", "하락"), ("증가", "감소"),
                ("늘", "줄"), ("찬성", "반대"), ("좋아", "나빠"),
                ("만족", "불만족"), ("매우", "전혀"), ("긍정", "부정"),
                ("높", "낮"))


def is_ordinal_question(question: dict | None) -> bool:
    """척도형 문항인지 — 유형이 리커트·순서형이거나, 보기가 극성 쌍을 이룰 때.

    앱이 척도 문항을 '단일선택'으로 저장해도 보기(오를/변화 없을/내릴 등)가
    극성 쌍을 이루면 척도로 보고 원순서를 지킨다. 명목형(보기 나열)은
    빈도순 그대로다.
    """
    question = question or {}
    if str(question.get("type", "")).strip().lower() in _ORDINAL_TYPES:
        return True
    options = [str(o) for o in (question.get("options") or []) if str(o).strip()]
    if len(options) < 3:
        return False
    core = [o for o in options
            if not any(fragment in o for fragment in _UNDECIDED_FRAGMENTS)]
    text = " ".join(core)
    return any(first in text and second in text
               for first, second in _POLAR_PAIRS)


def ordered_options(question: dict | None, present_values) -> list[str]:
    """표·차트에 쓸 보기 순서 — 척도형이면 보기 원순서, 명목형이면 빈도순.

    ``present_values``는 데이터에 있는 보기를 빈도 내림차순으로 넘긴다.
    원순서에 있는 보기를 먼저 세우고, 원순서에 없는 값은 뒤에 붙인다.
    """
    present = [str(v) for v in (present_values or [])]
    if not is_ordinal_question(question):
        return present
    declared = [str(o) for o in ((question or {}).get("options") or [])]
    ordered = [value for value in declared if value in present]
    ordered += [value for value in present if value not in ordered]
    return ordered


def profile_composition_rows(df: pd.DataFrame,
                             max_values: int = 8) -> list[dict]:
    """응답자 구성 — 프로필 축별 값·인원·비율(%). 축마다 상위 max_values개."""
    if df is None or getattr(df, "empty", True):
        return []
    total = len(df)
    rows: list[dict] = []
    for dim in CROSSTAB_DIMENSIONS:
        if dim not in df.columns or not df[dim].notna().any():
            continue
        vc = df[dim].fillna("(미상)").astype(str).value_counts()
        name = dim.replace("프로필_", "")
        for value, cnt in list(vc.items())[:max_values]:
            rows.append({"축": name, "값": str(value), "건수": int(cnt),
                         "비율": int(cnt) / total * 100.0})
        rest = int(vc.iloc[max_values:].sum())
        if rest:
            rows.append({"축": name, "값": "기타", "건수": rest,
                         "비율": rest / total * 100.0})
    return rows


def pretest_summary(df: pd.DataFrame, findings: list[dict],
                    questions: list[dict]) -> dict:
    """프리테스트 보고서 개요 — 총평 문장과 심각도·유형별 표."""
    findings = [f for f in (findings or []) if isinstance(f, dict)]
    questions = [q for q in (questions or []) if isinstance(q, dict)]
    severity = severity_counts(findings)
    types = type_counts(findings)
    affected = [q for q in questions
                if _findings_for_question(q, findings)]
    if not findings:
        verdict = ("전 문항 양호 — 진단 임계값을 넘는 문제가 발견되지 않았습니다. "
                   "이 설문지는 본조사로 진행할 수 있습니다.")
    else:
        sev_text = "·".join(f"{s} {c}건" for s, c in severity)
        verdict = (f"이슈 {len(findings)}건({sev_text})이 문항 {len(questions)}개 중 "
                   f"{len(affected)}개에서 보고되었습니다. 아래 해결책을 반영한 뒤 "
                   "2회차 프리테스트로 개선 여부를 확인하십시오.")
    return {"총평": verdict, "심각도": severity, "유형": types,
            "이슈 문항 수": len(affected)}


def _now_kst():
    """현재 시각(KST) — 서버(UTC)와 무관하게 앱과 같은 기준을 쓴다 (B-2)."""
    from datetime import datetime, timedelta, timezone
    return datetime.now(timezone(timedelta(hours=9)))


def _docx_cover(doc, title_text: str, df: pd.DataFrame, meta: dict | None,
                subtitle: str | None = None) -> None:
    """표지 — 제목·생성일시·합성 표기·근거(문항/응답).

    생성일시는 앱과 같은 KST 기준이다. 서버(UTC) 시각을 그대로 적으면
    '기본 정보'의 생성일시와 9시간 어긋난다.
    """
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt, RGBColor


    title = doc.add_heading(title_text, level=0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    if subtitle:
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(subtitle)
        run.font.size = Pt(10)
        run.font.color.rgb = RGBColor(0x5A, 0x6E, 0x6B)

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run(f"생성일시: {_now_kst().strftime('%Y-%m-%d %H:%M')} KST")
    run.font.size = Pt(9)
    run.font.color.rgb = RGBColor(0x66, 0x66, 0x66)

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run(_SYNTHETIC_LABEL)
    run.bold = True
    run.font.size = Pt(11)

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run(_SYNTHETIC_NOTE)
    run.font.size = Pt(9)
    run.font.color.rgb = RGBColor(0x66, 0x66, 0x66)

    if df is not None and not getattr(df, "empty", True):
        qids = [str(c) for c in df.columns if not str(c).startswith("프로필_")]
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(f"근거 — 문항 {len(qids)}개"
                        + (f" ({', '.join(qids)})" if qids else "")
                        + f", 응답 {len(df):,}건")
        run.font.size = Pt(9)
        run.font.color.rgb = RGBColor(0x66, 0x66, 0x66)
    doc.add_paragraph()


# ---------------------------------------------------------------------------
# APA(booktabs) 표 스타일 — 미국 학술 논문 표 모양 (이슈 #115)
# ---------------------------------------------------------------------------
# 세로선·줄무늬 없이 가로 3선만 쓴다.
#   표 위·아래 = 굵은 실선(1.5pt) · 머리글 아래 = 중간선(0.75pt)
#   데이터 행 사이 = 선 없음(셀 상하 여백으로 구분)
_APA_CHARCOAL = "17242C"      # 머리글·본문 글자색 (다크 차콜)
_APA_RULE_SZ = 12             # 1.5pt — 표 위·아래 굵은 선 (w:sz 단위 1/8pt)
_APA_HEADER_RULE_SZ = 6       # 0.75pt — 머리글 아래 중간선
_APA_CELL_MARGIN_TB = 80      # 셀 위·아래 여백 (dxa = 1/20pt, 약 0.14cm)
_APA_CELL_MARGIN_LR = 110     # 셀 좌·우 여백
_APA_TABLE_FONT_PT = 9.0      # 표 본문 글자 크기
_APA_TABLE_WIDTH_CM = 15.5    # A4 본문 폭 — 표가 넘치지 않게
_NUMERIC_HINTS = ("건수", "비율", "인원", "n", "N", "%", "명", "%p")


def _looks_numeric(value) -> bool:
    """표 값이 숫자(건수·비율·인원)인지 — 쉼표·단위(%, 건, 명)·†(소표본) 허용."""
    text = str("" if value is None else value).strip().replace(",", "")
    text = text.replace("†", "").strip()
    if not text:
        return False
    return bool(re.fullmatch(r"-?\d+(?:\.\d+)?\s*(?:%|%p|건|명|개|점)?", text))


def _is_numeric_header(header) -> bool:
    text = str(header or "").strip()
    return any(text == hint or hint in text for hint in _NUMERIC_HINTS)


def _table_alignments(headers, rows, align=None) -> list[str]:
    """열별 정렬 — 숫자 열은 오른쪽, 나머지는 왼쪽.

    ``align``을 주면 그 값을 쓴다("left"/"right"/"center", 또는 l/r/c).
    없으면 값의 과반이 숫자 모양인 열을 오른쪽 정렬로 본다.
    """
    if align:
        mapping = {"l": "left", "r": "right", "c": "center"}
        return [mapping.get(str(a).lower(), str(a).lower()) for a in align]
    result: list[str] = []
    for index, header in enumerate(headers):
        values = [row[index] for row in rows
                  if index < len(row) and str(row[index]).strip()]
        numeric = bool(values) and \
            sum(1 for v in values if _looks_numeric(v)) * 2 >= len(values)
        if not values:
            numeric = _is_numeric_header(header)
        result.append("right" if numeric else "left")
    return result


def _set_border_attrs(element, size: int | None) -> None:
    """테두리 요소 하나에 실선/없음 속성을 넣는다."""
    from docx.oxml.ns import qn

    if not size:
        element.set(qn("w:val"), "nil")
        element.set(qn("w:sz"), "0")
        element.set(qn("w:space"), "0")
        element.set(qn("w:color"), "auto")
        return
    element.set(qn("w:val"), "single")
    element.set(qn("w:sz"), str(size))
    element.set(qn("w:space"), "0")
    element.set(qn("w:color"), _APA_CHARCOAL)


def _set_table_rules(table) -> None:
    """표 테두리 — 위·아래 굵은 선만 남기고 세로선·행 사이 선은 없앤다."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tbl_pr = table._tbl.tblPr
    borders = tbl_pr.find(qn("w:tblBorders"))
    if borders is None:
        borders = OxmlElement("w:tblBorders")
        tbl_pr.insert_element_before(
            borders, "w:shd", "w:tblLayout", "w:tblCellMar", "w:tblLook",
            "w:tblCaption", "w:tblDescription")
    for edge, size in (("top", _APA_RULE_SZ), ("left", None),
                       ("bottom", _APA_RULE_SZ), ("right", None),
                       ("insideH", None), ("insideV", None)):
        element = borders.find(qn(f"w:{edge}"))
        if element is None:
            element = OxmlElement(f"w:{edge}")
            borders.append(element)
        _set_border_attrs(element, size)

    # 줄무늬(밴딩) 음영이 생길 자리를 맊는다 — 표 스타일이 없어도 방지.
    look = tbl_pr.find(qn("w:tblLook"))
    if look is None:
        look = OxmlElement("w:tblLook")
        tbl_pr.append(look)
    for attr, value in (("w:firstRow", "1"), ("w:lastRow", "1"),
                        ("w:firstColumn", "0"), ("w:lastColumn", "0"),
                        ("w:noHBand", "1"), ("w:noVBand", "1")):
        look.set(qn(attr), value)


def _set_table_cell_margins(table) -> None:
    """셀 상하 패딩 — 행 사이 선이 없어도 답답하지 않게."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tbl_pr = table._tbl.tblPr
    margins = tbl_pr.find(qn("w:tblCellMar"))
    if margins is None:
        margins = OxmlElement("w:tblCellMar")
        tbl_pr.insert_element_before(
            margins, "w:tblLook", "w:tblCaption", "w:tblDescription")
    for edge, dxa in (("top", _APA_CELL_MARGIN_TB),
                      ("left", _APA_CELL_MARGIN_LR),
                      ("bottom", _APA_CELL_MARGIN_TB),
                      ("right", _APA_CELL_MARGIN_LR)):
        element = margins.find(qn(f"w:{edge}"))
        if element is None:
            element = OxmlElement(f"w:{edge}")
            margins.append(element)
        element.set(qn("w:w"), str(dxa))
        element.set(qn("w:type"), "dxa")


def _set_cell_bottom_rule(cell, size: int) -> None:
    """셀 아래 테두리 — 머리글 아래 중간선, 표 마지막 행 굵은 선."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tc_pr = cell._tc.get_or_add_tcPr()
    borders = tc_pr.find(qn("w:tcBorders"))
    if borders is None:
        borders = OxmlElement("w:tcBorders")
        tc_pr.insert_element_before(
            borders, "w:shd", "w:noWrap", "w:tcMar", "w:textDirection",
            "w:tcFitText", "w:vAlign", "w:hideMark")
    bottom = borders.find(qn("w:bottom"))
    if bottom is None:
        bottom = OxmlElement("w:bottom")
        borders.append(bottom)
    _set_border_attrs(bottom, size)


def _clear_cell_shading(cell) -> None:
    """셀 배경 음영 제거 — APA 표는 흰 배경."""
    from docx.oxml.ns import qn

    tc_pr = cell._tc.get_or_add_tcPr()
    for shading in tc_pr.findall(qn("w:shd")):
        tc_pr.remove(shading)


def _write_table_cell(cell, value, *, bold: bool = False,
                      align: str = "left") -> None:
    """표 셀 하나에 글자를 넣는다 — 정렬·여백·글자색은 APA 규칙."""
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt, RGBColor

    cell.text = ""
    par = cell.paragraphs[0]
    for stale in list(par.runs):        # 빈 run이 머리글을 굵기 없이 남기지 않게
        stale._element.getparent().remove(stale._element)
    par.alignment = {"right": WD_ALIGN_PARAGRAPH.RIGHT,
                     "center": WD_ALIGN_PARAGRAPH.CENTER
                     }.get(align, WD_ALIGN_PARAGRAPH.LEFT)
    fmt = par.paragraph_format
    fmt.space_before = Pt(0)
    fmt.space_after = Pt(0)
    fmt.line_spacing = 1.15
    run = par.add_run("" if value is None else str(value))
    run.bold = bold
    run.font.size = Pt(_APA_TABLE_FONT_PT)
    run.font.color.rgb = RGBColor.from_string(_APA_CHARCOAL)


def _display_width(text: str) -> int:
    """표시 폭 추정 — 한글·전각 문자는 두 칸으로 센다(열 폭 배분용)."""
    return sum(2 if ord(char) > 0x2E80 else 1 for char in str(text))


def _auto_column_widths(headers, rows,
                        total_cm: float = _APA_TABLE_WIDTH_CM) -> list[float]:
    """열 폭 자동 배분 — 긴 글자 열은 넓게, 짧은 숫자 열은 좌게.

    보기를 8개까지 늘어놓는 교차분석 표에서 머리글이 '아파트/주\n택'처럼
    좁게 꺾이는 것을 막는다(본문 폭을 넘지 않게, 최소 1.3cm).
    """
    ncols = len(headers)
    if ncols <= 1:
        return [total_cm] * ncols
    weights: list[float] = []
    for index, header in enumerate(headers):
        texts = [str(header)] + [str(row[index]) for row in rows
                                 if index < len(row) and row[index] is not None]
        longest = max((_display_width(text.strip()) for text in texts), default=1)
        weights.append(min(max(longest, 3), 26))
    scale = total_cm / sum(weights)
    widths = [weight * scale for weight in weights]
    for _ in range(3):                     # 최소폭을 보장하고 남은 폭을 다시 나눔
        short = [i for i, width in enumerate(widths) if width < 1.3]
        if not short:
            break
        deficit = sum(1.3 - widths[i] for i in short)
        for index in short:
            widths[index] = 1.3
        others = [i for i in range(ncols) if i not in short]
        pool = sum(widths[i] for i in others)
        if not others or pool <= deficit:
            break
        for index in others:
            widths[index] -= deficit * widths[index] / pool
    if ncols > 2 and widths[0] < 2.0:        # 첫 열(축 이름)은 한 줄에 들어가게
        need = 2.0 - widths[0]
        widths[0] = 2.0
        widest = max(range(1, ncols), key=lambda i: widths[i])
        widths[widest] = max(1.3, widths[widest] - need)
    return [round(width, 2) for width in widths]


def _docx_table(doc, headers, rows, widths_cm=None, align=None,
                keep_with_next: bool = False):
    """APA(booktabs) 스타일 표 — 세로선·줄무늬 없이 가로 3선만.

    · 표 위·아래는 굵은 실선(1.5pt), 머리글 아래는 중간선(0.75pt),
      데이터 행 사이에는 선을 긋지 않는다(셀 상하 여백으로 구분).
    · 머리글은 굵게·다크 차콜(#17242C), 텍스트 열은 왼쪽, 숫자 열
      (건수·비율·n·인원·%)은 오른쪽 정렬.
    · 머리글 행은 쪽이 넘어가도 반복되고(tblHeader), 각 행은 쪽 경계에서
      쪼개지지 않는다(cantSplit).
    · ``keep_with_next``면 마지막 행을 다음 문단(차트·캐션)과 같은 쪽에
      묶는다 — 문항 소제목·표·차트가 페이지에서 찢어지지 않는다.
    """
    from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm

    headers = [str(h) for h in headers]
    rows = [list(r) for r in rows]
    aligns = _table_alignments(headers, rows, align)

    table = doc.add_table(rows=1, cols=len(headers))
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    _set_table_rules(table)
    _set_table_cell_margins(table)

    for i, heading in enumerate(headers):
        cell = table.rows[0].cells[i]
        _clear_cell_shading(cell)
        _write_table_cell(cell, heading, bold=True, align=aligns[i])
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        _set_cell_bottom_rule(cell, _APA_HEADER_RULE_SZ)
    header = table.rows[0]._tr.get_or_add_trPr()
    if header.find(qn("w:tblHeader")) is None:
        header.append(OxmlElement("w:tblHeader"))

    for values in rows:
        cells = table.add_row().cells
        for i, value in enumerate(values):
            if i < len(cells):
                _clear_cell_shading(cells[i])
                _write_table_cell(cells[i], value,
                                  align=aligns[i] if i < len(aligns) else "left")
                cells[i].vertical_alignment = WD_ALIGN_VERTICAL.TOP
    if rows:                                     # 표 최하단 굵은 선
        for cell in table.rows[-1].cells:
            _set_cell_bottom_rule(cell, _APA_RULE_SZ)

    for row in table.rows:                       # 행이 쪽 경계에서 쪼개지지 않게
        tr_pr = row._tr.get_or_add_trPr()
        if tr_pr.find(qn("w:cantSplit")) is None:
            tr_pr.append(OxmlElement("w:cantSplit"))
    if keep_with_next and table.rows:            # 마지막 행을 다음 문단과 묶는다
        for cell in table.rows[-1].cells:
            for paragraph in cell.paragraphs:
                paragraph.paragraph_format.keep_with_next = True
    widths_cm = widths_cm or _auto_column_widths(headers, rows)
    if widths_cm:
        for index, width in enumerate(widths_cm):     # 표 그리드(tblGrid)까지 맞춘다
            if index < len(table.columns):
                table.columns[index].width = Cm(width)
        for row in table.rows:
            for i, width in enumerate(widths_cm):
                if i < len(row.cells):
                    row.cells[i].width = Cm(width)
    return table


def _docx_add_picture(doc, png: bytes | None, caption: str,
                      follow_table: bool = False) -> bool:
    """차트 PNG를 가운데 정렬로 넣고 작은 캡션을 붙인다. 실패하면 False.

    ``follow_table``이면 캡션 뒤 빈 문단을 넣지 않고 캡션을 다음 표와
    묶는다(keep_with_next) — 배치가 '소제목 → 그래프 → 통계표'일 때
    그림·캡션·표가 한 묶음으로 붙어 나오게 한다(피투 의견 ID 1013).
    """
    if not png:
        return False
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Cm, Pt, RGBColor

    try:
        par = doc.add_paragraph()
        par.alignment = WD_ALIGN_PARAGRAPH.CENTER
        par.paragraph_format.keep_with_next = True   # 그림과 캡션은 같은 쪽에
        par.add_run().add_picture(io.BytesIO(png), width=Cm(_CHART_WIDTH_CM))
        cap = doc.add_paragraph()
        cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = cap.add_run(caption)
        run.font.size = Pt(8)
        run.font.color.rgb = RGBColor(0x5A, 0x6E, 0x6B)
        if follow_table:
            cap.paragraph_format.keep_with_next = True   # 캡션 → 통계표
            cap.paragraph_format.space_after = Pt(4)
        else:
            doc.add_paragraph()
        return True
    except Exception:           # 그림 삽입 실패가 보고서 생성을 막지 않는다
        return False


def clean_methodology_text(text: str) -> str:
    """Word에 그대로 내보낼 때 지워야 하는 마크다운 기호를 없앤다.

    ``**굵게**``·`` `코드` `` 같은 표기가 Word 본문에 그대로 보이던 문제를
    없앤다(이슈 #122, 피투 의견). 마크다운 렌더러 없이 문단으로 넣기 때문에
    기호만 지우고 내용은 그대로 남긴다.
    """
    cleaned = re.sub(r"\*\*|__|`", "", str(text or ""))
    return " ".join(cleaned.split())


def methodology_items(note: str | None = None) -> list[str]:
    """방법론 안내 문구를 항목 단위 문단으로 묶는다.

    config.METHODOLOGY_NOTE는 한 항목 안에서도 줄바꿈이 들어 있어 그대로
    나누면 문장 중간이 불릿으로 끊긴다. 번호(1.·2. …)와 대괄호 제목에서
    새 항목을 시작하고, 이어지는 줄은 앞 항목에 붙인다. 마크다운 기호는
    지운다.
    """
    lines = [ln.strip() for ln in str(note if note is not None
                                      else METHODOLOGY_NOTE).split("\n")]
    items: list[str] = []
    for line in lines:
        if not line:
            continue
        starts_new = bool(re.match(r"^\[?\d+\.", line)) or line.startswith("[")
        if starts_new or not items:
            items.append(line)
        else:
            items[-1] = f"{items[-1]} {line}"
    return [clean_methodology_text(item) for item in items]


def methodology_sections(note: str | None = None
                         ) -> tuple[list[str], list[str]]:
    """방법론 안내를 (본문 1~5번, 부록 6번 이후)으로 나눈다.

    본문에는 핵심 요약만 남기고, 6번 이후의 상세 기술 스펙은 문서 말미
    부록으로 보낸다(이슈 #122).
    """
    body: list[str] = []
    appendix: list[str] = []
    for item in methodology_items(note):
        if item.startswith("[방법론 안내]"):
            continue
        match = re.match(r"^(\d+)\.", item)
        if match and int(match.group(1)) >= 6:
            appendix.append(item)
        else:
            body.append(item)
    return body, appendix


def _docx_methodology(doc) -> None:
    """방법론 안내 — 본문 1~5번, 상세 스펙은 문서 말미 '[부록]'으로."""
    body, appendix = methodology_sections()
    doc.add_heading("방법론 안내", level=1)
    for item in body:
        doc.add_paragraph(item, style="List Bullet")
    if appendix:
        heading = doc.add_heading("[부록] 방법론 상세", level=1)
        heading.paragraph_format.page_break_before = True
        for item in appendix:
            doc.add_paragraph(item, style="List Bullet")


def _docx_severity_table(doc, findings) -> None:
    """심각도별 건수 표 (결과 보고서 요약용)."""
    counts = severity_counts(findings)
    _docx_table(doc, ["심각도", "건수"],
                [[sev, f"{cnt}건"] for sev, cnt in counts],
                widths_cm=[6, 6])


# ---------------------------------------------------------------------------
# 엑셀 출력
# ---------------------------------------------------------------------------
class ExportService:
    @staticmethod
    def to_excel_bytes(df: pd.DataFrame, sheet_name: str = "가상응답",
                       meta: dict | None = None,
                       diagnostics: list[dict] | None = None) -> bytes:
        from core.diagnostics import findings_to_dataframe
        buf = io.BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as writer:
            # 표지 (첫 시트) — 합성 표기 + 근거(문항/응답 ID 연결).
            # 기존 데이터 시트·컬럼은 건드리지 않고 표지 시트만 앞에 추가한다.
            qids = [str(c) for c in df.columns
                    if not str(c).startswith("프로필_")]
            cover_rows = [
                [_SYNTHETIC_LABEL],
                [_SYNTHETIC_NOTE],
                [""],
                ["근거 — 문항 ID", ", ".join(qids) if qids else "-"],
                ["근거 — 응답 건수", str(len(df))],
            ]
            pd.DataFrame(cover_rows).to_excel(
                writer, index=False, header=False, sheet_name="표지"
            )
            df.to_excel(writer, index=False, sheet_name=sheet_name)
            info_rows = [["항목", "내용"]]
            for line in METHODOLOGY_NOTE.strip().split("\n"):
                info_rows.append([line])
            if meta:
                info_rows.append([""])
                for k, v in meta.items():
                    info_rows.append([k, str(v)])
            pd.DataFrame(info_rows).to_excel(
                writer, index=False, header=False, sheet_name="방법론_안내"
            )
            # 파일럿 진단 리포트 시트 (규칙 기반, 환각 없음)
            findings_to_dataframe(diagnostics or []).to_excel(
                writer, index=False, sheet_name="진단_리포트"
            )
            # 개선 제안 섹션 — findings가 있을 때만 별도 시트로 추가한다.
            if diagnostics:
                findings_to_dataframe(diagnostics).to_excel(
                    writer, index=False, sheet_name="개선_제안"
                )
        return buf.getvalue()

    @staticmethod
    def to_result_report_bytes(df: pd.DataFrame,
                               meta: dict | None = None,
                               diagnostics: list[dict] | None = None,
                               questions: list[dict] | None = None,
                               crosstab_dims: list[str] | None = None) -> bytes:
        """조사 결과 보고서를 Word(.docx)로 생성한다 (이슈 #113 · #122).

        구성: 표지 → 기본 정보(프로젝트 개요 통합) → **핵심 소견** →
        **문항별 응답 분포**(문항 소제목 → 가로 막대 차트 → 통계표) →
        **교차분석 — 연령대·성별·지역별 응답**(소제목 → 누적 막대 차트 → 통계표)
        → 방법론 안내 → [부록] 방법론 상세.

        문항 묶음의 배치 순서는 '소제목 → 그래프 → 통계표'다(피투 의견
        ID 1013, 2026-12-05). 그림이 위로 올라가도 묶음이 페이지에서
        찢어지지 않도록 소제목·그림·캡션·표를 keep_with_next로 잇고,
        자리가 없으면 소제목에 페이지 나눔을 건다.

        차트는 표와 같은 값(건수·비율)만 그린다. 진단 이슈는 이 보고서에
        넣지 않고 '프리테스트 보고서'(`to_pretest_report_bytes`)로 분리했다.
        ``crosstab_dims``로 교차분석 축을 골라 넣을 수 있고(기본: 데이터에
        있는 축 전부), 연령대만 쓰려면 ``["프로필_연령대"]``를 넘긴다.
        """
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.shared import Cm, Pt, RGBColor

        # 차트 라이브러리(matplotlib)는 보고서를 만들 때만 불러온다.
        try:
            from .report_charts import (crosstab_stacked_png,
                                        distribution_bar_png)
        except Exception:       # 라이브러리가 없어도 표만으로 보고서를 낸다
            distribution_bar_png = None
            crosstab_stacked_png = None

        doc = _setup_docx_document()          # Pretendard 10pt

        _docx_cover(doc, _RESULT_REPORT_TITLE, df, meta,
                    subtitle="합성 응답 기반 사전 테스트 결과 정리")
        layout = _PageTracker(used_cm=12.0)    # 표지가 차지하는 높이

        # 기본 정보 (생성 조건) — 위에서 프로젝트 개요와 합쳐 한 번만 넣는다.

        questions = [q for q in (questions or []) if isinstance(q, dict)]
        _dims = crosstab_dimensions(df, crosstab_dims) if df is not None else []
        _crosstab_dim = _dims[0] if _dims else None
        _answered = ([q for q in questions if q.get("id") in df.columns]
                     if df is not None and not getattr(df, "empty", True)
                     else [])

        # 기본 정보 — 생성 조건(meta)과 프로젝트 개요를 한 표로 합친다.
        # (같은 값이 두 표에 반복되던 1쪽 중복을 없앤다 — 이슈 #122)
        type_labels: dict[str, int] = {}
        for q in questions:
            label = _question_type_label(q.get("type"))
            type_labels[label] = type_labels.get(label, 0) + 1
        info_rows = [[str(k), str(v)] for k, v in (meta or {}).items()]
        seen_labels = {row[0] for row in info_rows}
        has_respondent_row = any("응답자 수" in label or "응답 건수" in label
                                for label in seen_labels)
        if not has_respondent_row:
            info_rows.insert(0, ["응답 건수", f"{0 if df is None else len(df):,}건"])
        extra_rows = [["설문 문항 수", f"{len(questions)}개"
                       + (f" (응답 데이터에 포함 {len(_answered)}개)"
                          if questions else "")]]
        if type_labels:
            extra_rows.append(["문항 유형",
                               ", ".join(f"{k} {v}개"
                                         for k, v in type_labels.items())])
        extra_rows.append(["교차분석 축",
                           " · ".join(dim.replace("프로필_", "") for dim in _dims)
                           if _dims else "없음 (프로필 항목 미포함)"])
        extra_rows.append(["차트", "문항별 분포 가로 막대 · 교차분석 누적 막대"
                           if distribution_bar_png else "표만 제공"])
        if diagnostics:
            extra_rows.append(["진단 이슈",
                               f"{len(diagnostics)}건 — 프리테스트 보고서 참조"])
        info_rows += [row for row in extra_rows if row[0] not in seen_labels]
        if info_rows:
            layout.add(_HEADING_L2_CM + layout.table_cm(len(info_rows)))
            doc.add_heading("기본 정보", level=1)
            _docx_table(doc, ["항목", "내용"], info_rows, widths_cm=[4, 12])
            doc.add_paragraph()

        # 핵심 소견 (규칙 기반 — 데이터에서 계산한 값만) — 이슈 #97
        _highlights = report_highlights(df, questions, diagnostics, _crosstab_dim)
        if _highlights:
            layout.add(_HEADING_L2_CM + _BULLET_CM * len(_highlights))
            doc.add_heading("핵심 소견", level=1)
            for line in _highlights:
                doc.add_paragraph(line, style="List Bullet")
            doc.add_paragraph()

        figure_no = 0

        # 문항별 응답 분포 — 표 + 가로 막대 차트
        dist_groups: list[tuple[dict, list, float]] = []
        for q in _answered:
            rows = option_summary_rows(df, q.get("id"), question=q)
            if not rows:
                continue
            group_cm = (_HEADING_L2_CM
                        + _table_height_cm(["응답", "건수", "비율"],
                                           [[l, f"{c:,}", f"{p}%"]
                                            for l, c, p in rows],
                                           widths_cm=[9, 3, 3])
                        + (_chart_height_cm(len(rows)) + _CAPTION_CM
                           if distribution_bar_png else 0) + _GROUP_PAD_CM)
            dist_groups.append((q, rows, group_cm))
        if dist_groups:
            head_cm = _HEADING_L2_CM + 2 * _BULLET_CM
            broke = layout.must_break(head_cm + dist_groups[0][2])
            section_heading = doc.add_heading("문항별 응답 분포", level=1)
            if broke:
                section_heading.paragraph_format.page_break_before = True
            layout.advance(head_cm + dist_groups[0][2], broke)
            p = doc.add_paragraph()
            run = p.add_run("표의 건수·비율과 각 차트의 값은 같은 집계입니다. "
                            "비율의 분모는 전체 응답자 수이며, 답하지 않은 "
                            "응답은 '해당 없음'으로 묶었습니다.")
            run.font.size = Pt(9)
            run.font.color.rgb = RGBColor(0x5A, 0x6E, 0x6B)
            for index, (q, rows, group_cm) in enumerate(dist_groups):
                qid = q.get("id")
                broke = index > 0 and layout.must_break(group_cm)
                if index:
                    layout.advance(group_cm, broke)
                _heading = doc.add_heading(_question_heading(q), level=2)
                _heading.paragraph_format.keep_with_next = True
                if broke:
                    _heading.paragraph_format.page_break_before = True
                if distribution_bar_png is not None:      # 소제목 → 그래프 → 표
                    png = distribution_bar_png(rows)
                    if _docx_add_picture(
                            doc, png,
                            f"그림 {figure_no + 1}. {qid} 응답 분포 "
                            f"(n={len(df):,}, 단위 %)",
                            follow_table=True):
                        figure_no += 1
                else:
                    doc.add_paragraph()
                _docx_table(doc, ["응답", "건수", "비율"],
                            [[label, f"{cnt:,}", f"{pct:.1f}%"]
                             for label, cnt, pct in rows],
                            widths_cm=[9, 3, 3])

        # 교차분석 — 데이터에 있는 프로필 축(연령대·성별·지역) 전부
        # (행 백분율) + 누적 막대 차트. 소표본(n<10) 행에는 † 표시.
        for dim in _dims:
            dim_label = dim.replace("프로필_", "")
            cross_groups: list[tuple[dict, list, list, float]] = []
            for q in _answered:
                options, rows = crosstab_by_dimension(df, q.get("id"), dim,
                                                      question=q)
                if not rows:
                    continue
                group_cm = (_HEADING_L2_CM
                            + _table_height_cm([dim_label, "n"] + list(options),
                                               [[r["구분"], int(r["n"])]
                                                + [r["비율"].get(o, 0.0) for o in options]
                                                for r in rows])
                            + (_chart_height_cm(len(rows), len(options),
                                                stacked=True) + _CAPTION_CM
                               if crosstab_stacked_png else 0) + _GROUP_PAD_CM)
                cross_groups.append((q, options, rows, group_cm))
            if not cross_groups:
                continue
            head_cm = _HEADING_L2_CM + 2 * _BULLET_CM
            broke = layout.must_break(head_cm + cross_groups[0][3])
            section_heading = doc.add_heading(f"교차분석 — {dim_label}별 응답",
                                              level=1)
            if broke:
                section_heading.paragraph_format.page_break_before = True
            layout.advance(head_cm + cross_groups[0][3], broke)
            p = doc.add_paragraph()
            run = p.add_run(
                "각 칸은 그 집단 안에서의 비율(%)입니다. 행의 합은 100이며, "
                "n<10인 집단(†)은 해석에 주의해야 합니다. 차트는 같은 "
                "비율을 100% 누적 막대로 그린 것입니다.")
            run.font.size = Pt(9)
            run.font.color.rgb = RGBColor(0x5A, 0x6E, 0x6B)
            for index, (q, options, rows, group_cm) in enumerate(cross_groups):
                qid = q.get("id")
                broke = index > 0 and layout.must_break(group_cm)
                if index:
                    layout.advance(group_cm, broke)
                _heading = doc.add_heading(_question_heading(q), level=2)
                _heading.paragraph_format.keep_with_next = True
                if broke:
                    _heading.paragraph_format.page_break_before = True
                if crosstab_stacked_png is not None:      # 소제목 → 그래프 → 표
                    png = crosstab_stacked_png(options, rows,
                                               dimension_label=dim_label)
                    if _docx_add_picture(
                            doc, png,
                            f"그림 {figure_no + 1}. {qid} — {dim_label}별 응답 "
                            "비율 (집단 내 100%)",
                            follow_table=True):
                        figure_no += 1
                else:
                    doc.add_paragraph()
                _docx_table(
                    doc, [dim_label, "n"] + list(options),
                    [[r["구분"],
                      f"{int(r['n'])}{'†' if int(r['n']) < 10 else ''}"]
                     + [f"{r['비율'].get(opt, 0.0):.1f}%" for opt in options]
                     for r in rows])

        # 방법론 안내
        _docx_methodology(doc)
        _apply_docx_fonts(doc)               # 모든 run을 Pretendard로 (테마 폰트 덮어쓰기)
        buf = io.BytesIO()
        doc.save(buf)
        return buf.getvalue()

    @staticmethod
    def to_word_bytes(df: pd.DataFrame,
                      meta: dict | None = None,
                      diagnostics: list[dict] | None = None,
                      questions: list[dict] | None = None) -> bytes:
        """(호환용) ``to_result_report_bytes``와 같은 조사 결과 보고서.

        이전 이름이며 호출부·테스트 호환을 위해 남긴다. 새 코드는
        ``to_result_report_bytes`` 또는 ``to_pretest_report_bytes``를 쓴다.
        """
        return ExportService.to_result_report_bytes(
            df, meta=meta, diagnostics=diagnostics, questions=questions)

    @staticmethod
    def to_pretest_report_bytes(df: pd.DataFrame,
                                meta: dict | None = None,
                                diagnostics: list[dict] | None = None,
                                questions: list[dict] | None = None) -> bytes:
        """설문지 프리테스트(사전 진단) 보고서를 Word(.docx)로 생성한다.

        구성: 표지 → 1. 프리테스트 개요(문항 수·응답 규모·응답자 구성·총평)
        → 2. 진단 결과 요약(심각도별·유형별 건수) → 3. 문항별 상세 진단
        (문제·유형·근거(원인)·해결책) → 4. 문제 없는 문항·재테스트 안내
        → 방법론 안내.

        진단 이슈가 0건이어도 '전 문항 양호' 리포트를 정상 생성한다.
        """
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.shared import Cm, Pt, RGBColor

        doc = _setup_docx_document()          # Pretendard 10pt

        _docx_cover(doc, _PRETEST_REPORT_TITLE, df, meta,
                    subtitle="설문지 사전 진단(프리테스트) 결과 · 규칙 기반 진단")
        questions = [q for q in (questions or []) if isinstance(q, dict)]
        findings = [f for f in (diagnostics or []) if isinstance(f, dict)]
        summary = pretest_summary(df, findings, questions)

        # 1. 프리테스트 개요
        doc.add_heading("1. 프리테스트 개요", level=1)
        type_labels: dict[str, int] = {}
        for q in questions:
            label = _question_type_label(q.get("type"))
            type_labels[label] = type_labels.get(label, 0) + 1
        intro = [["설문 문항 수", f"{len(questions)}개"]]
        if type_labels:
            intro.append(["문항 유형",
                          ", ".join(f"{k} {v}개" for k, v in type_labels.items())])
        intro.append(["응답 건수",
                      f"{0 if df is None else len(df):,}건 (합성 응답 기반 사전 테스트)"])
        profile_rows = profile_composition_rows(df)
        if profile_rows:
            axes = list(dict.fromkeys(row["축"] for row in profile_rows))
            intro.append(["응답자 구성", " · ".join(axes) + " (아래 표)"])
        intro.append(["진단 방식",
                      "규칙 기반 임계값 진단 — 데이터 통계만 사용(LLM 미사용, "
                      "임계값을 넘지 않은 문제는 보고하지 않음)"])
        intro.append(["진단 이슈", f"{len(findings)}건"
                      + (f" (이슈 문항 {summary['이슈 문항 수']}개)"
                         if findings else "")])
        _docx_table(doc, ["항목", "내용"], intro, widths_cm=[4, 12])
        doc.add_paragraph()

        if profile_rows:
            doc.add_heading("응답자 구성", level=2)
            _docx_table(doc, ["구분", "값", "인원", "비율"],
                        [[r["축"], r["값"], f"{r['건수']:,}", f"{r['비율']:.1f}%"]
                         for r in profile_rows],
                        widths_cm=[3, 7, 3, 3])
            doc.add_paragraph()

        doc.add_heading("진단 총평", level=2)
        p = doc.add_paragraph()
        run = p.add_run(summary["총평"])
        run.bold = not findings
        if not findings:
            run.font.color.rgb = RGBColor(0x1B, 0x7A, 0x34)
        doc.add_paragraph()

        # 2. 진단 결과 요약
        doc.add_heading("2. 진단 결과 요약", level=1)
        if not findings:
            p = doc.add_paragraph()
            run = p.add_run("이슈 0건 — 모든 문항이 진단 임계값 안에 있습니다.")
            run.font.color.rgb = RGBColor(0x1B, 0x7A, 0x34)
            doc.add_paragraph()
        else:
            doc.add_heading("심각도별", level=2)
            _docx_table(doc, ["심각도", "건수"],
                        [[sev, f"{cnt}건"] for sev, cnt in summary["심각도"]]
                        + [["합계", f"{len(findings)}건"]],
                        widths_cm=[6, 6])
            doc.add_paragraph()
            doc.add_heading("유형별", level=2)
            _docx_table(doc, ["진단 유형", "건수"],
                        [[label, f"{cnt}건"] for label, cnt in summary["유형"]],
                        widths_cm=[9, 3])
            doc.add_paragraph()

        # 3. 문항별 상세 진단
        doc.add_heading("3. 문항별 상세 진단", level=1)
        if not findings:
            doc.add_paragraph("발견된 문제가 없어 상세 진단 항목이 없습니다.")
            doc.add_paragraph()
        else:
            matched: list[dict] = []
            for q in questions:
                related = _findings_for_question(q, findings)
                if not related:
                    continue
                matched += related
                heading = q.get("text", q.get("id", ""))
                _heading = doc.add_heading(
                    f"{q.get('id', '')} · {heading}".strip(" ·"), level=2)
                _heading.paragraph_format.keep_with_next = True
                _docx_table(
                    doc, ["진단 유형", "문제", "근거(원인)", "해결책", "심각도"],
                    [[finding_type_label(f), str(f.get("문제", "")),
                      str(f.get("근거", "")), str(f.get("해결책", "")),
                      str(f.get("심각도", ""))] for f in related],
                    widths_cm=[3, 3.6, 4.2, 4.2, 1.8])
                for row, f in zip(doc.tables[-1].rows[1:], related):
                    color = (RGBColor(0xCC, 0x00, 0x00)
                             if str(f.get("심각도")) == "높음"
                             else RGBColor(0xCC, 0x7A, 0x00))
                    for par in row.cells[-1].paragraphs:
                        for r in par.runs:
                            r.bold = True
                            r.font.color.rgb = color
                doc.add_paragraph()

            # 어떤 문항에도 매칭되지 않는 진단(전체·패널 구성 등)
            rest = [f for f in findings if f not in matched]
            if rest:
                doc.add_heading("문항 공통 진단", level=2)
                _docx_table(
                    doc, ["진단 유형", "문제", "근거(원인)", "해결책", "심각도"],
                    [[finding_type_label(f), str(f.get("문제", "")),
                      str(f.get("근거", "")), str(f.get("해결책", "")),
                      str(f.get("심각도", ""))] for f in rest],
                    widths_cm=[3, 3.6, 4.2, 4.2, 1.8])
                doc.add_paragraph()

        # 4. 문제 없는 문항 + 재테스트 안내
        doc.add_heading("4. 문제 없는 문항", level=1)
        clean = [q for q in questions if not _findings_for_question(q, findings)]
        if not questions:
            doc.add_paragraph("문항 목록이 없어 판정할 수 없습니다.")
        elif not clean:
            doc.add_paragraph("없음 — 모든 문항에서 최소 1건의 이슈가 보고되었습니다.")
        else:
            for q in clean:
                doc.add_paragraph(
                    f"{q.get('id', '')} · {q.get('text', '')}".strip(" ·"),
                    style="List Bullet")
        doc.add_paragraph()

        doc.add_heading("재테스트 안내", level=2)
        for line in (
            "1회차 결과는 문제 탐지용입니다. 아래 순서로 고친 뒤 2회차를 돌려 "
            "개선 여부를 비교하십시오.",
            "1) 1단계에서 문제가 보고된 문항의 보기 구조(보기 수·균형·'모르겠다' "
            "류 포함 여부)와 문항 문구를 수정합니다.",
            "2) 같은 응답자 구성·같은 문항 수 조건으로 다시 생성해 2회차 진단을 "
            "받습니다 (조건이 달라지면 1·2회차 비교가 성립하지 않습니다).",
            "3) 같은 문제가 반복되면 보기 구조를 근본적으로 바꾸거나 문항을 "
            "분리하는 것을 검토하십시오.",
            "4) 이슈가 0건이면 본조사로 진행하고, 결과 보고서로 분포·교차분석을 "
            "확인하십시오.",
        ):
            doc.add_paragraph(line, style="List Bullet")
        doc.add_paragraph()

        _docx_methodology(doc)
        _apply_docx_fonts(doc)               # 모든 run을 Pretendard로 (테마 폰트 덮어쓰기)
        buf = io.BytesIO()
        doc.save(buf)
        return buf.getvalue()

    def to_improved_questionnaire_docx(self, questions: list[dict],
                                       findings: list[dict]) -> bytes:
        """진단 findings를 반영한 수정 설문지 초안 DOCX를 바이트로 반환.

        questions: 문항 dict 목록 (id, text, type, options, branching).
        findings: diagnose() 결과 dict 목록 (키: 문항, 문제, 근거, 해결책, 심각도).

        구성: ① 제목 + 합성 표기 ② 개선 제안 요약 ③ 수정 설문지 초안
        (원본 문항 그대로 + 해당 finding의 해결책을 '개선 제안:' 주석으로
        부착) ④ '실측으로 확정' 안내. LLM을 호출하지 않고 findings의
        해결책 텍스트를 그대로 활용하는 결정적 생성이다. findings가
        비어 있으면 문항 목록만 담은 DOCX를 반환한다.
        """
        from docx.shared import Pt, RGBColor
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from datetime import datetime

        questions = list(questions or [])
        rows = _improvement_rows(findings)

        doc = _setup_docx_document()

        # ① 제목 + 합성 표기
        title = doc.add_heading("수정 설문지 초안", level=0)
        title.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(_SYNTHETIC_LABEL)
        run.bold = True
        run.font.size = Pt(11)
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(f"생성일시: {_now_kst().strftime('%Y-%m-%d %H:%M')} KST")
        run.font.size = Pt(9)
        run.font.color.rgb = RGBColor(0x66, 0x66, 0x66)
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(_SYNTHETIC_NOTE)
        run.font.size = Pt(9)
        run.font.color.rgb = RGBColor(0x66, 0x66, 0x66)
        doc.add_paragraph()  # 여백

        # ② 개선 제안 요약 — findings가 있을 때만.
        if rows:
            doc.add_heading("개선 제안 요약", level=1)
            high = sum(1 for f in rows if f.get("심각도") == "높음")
            p = doc.add_paragraph()
            p.add_run(f"총 {len(rows)}건 (높음 {high}건, "
                      f"기타 {len(rows) - high}건)")
            _docx_table(doc, ["문항", "문제", "해결책", "심각도"],
                        [[f.get("문항", ""), f.get("문제", ""),
                          f.get("해결책", ""), f.get("심각도", "")]
                         for f in rows],
                        widths_cm=[3.6, 4.6, 5.2, 1.9])
            for row, f in zip(doc.tables[-1].rows[1:], rows):
                sev = f.get("심각도", "")
                for par in row.cells[-1].paragraphs:
                    for r in par.runs:
                        r.bold = True
                        r.font.color.rgb = (RGBColor(0xCC, 0x00, 0x00)
                                            if sev == "높음"
                                            else RGBColor(0xCC, 0x7A, 0x00))
            doc.add_paragraph()

        # ③ 수정 설문지 초안 — 원본 문항을 그대로 싣고, 해당 finding이
        # 있는 문항 아래에 해결책을 '개선 제안:' 주석으로 붙인다.
        # 매칭이 안 된 finding은 요약(②)에만 있고 주석은 생략한다.
        doc.add_heading("수정 설문지 초안", level=1)
        if not questions:
            doc.add_paragraph("문항이 없습니다.")
        for q in questions:
            if not isinstance(q, dict):
                continue
            qid = str(q.get("id", "") or "")
            qtext = str(q.get("text", "") or "")
            doc.add_heading(_question_heading(q) or "(문항 없음)", level=2)
            qtype = str(q.get("type", "") or "")
            label = _question_type_label(qtype)
            p = doc.add_paragraph()
            run = p.add_run(f"유형: {label}" if label else f"유형: {qtype}")
            run.font.size = Pt(9)
            run.font.color.rgb = RGBColor(0x66, 0x66, 0x66)

            # '기존 문항·보기 → 제안 수정안' 한 표로 — 그대로 비교·복붙한다.
            options = q.get("options")
            compare_rows: list[list[str]] = [["문항 (기존)", qtext]]
            if isinstance(options, list) and options:
                numbered = "   ".join(f"{i + 1}) {opt}"
                                     for i, opt in enumerate(options))
                compare_rows.append(["보기 (기존)", numbered])
            branching = str(q.get("branching", "") or "").strip()
            if branching:
                compare_rows.append(["분기", branching])
            for finding in _findings_for_question(q, rows):
                problem = str(finding.get("문제", "") or "").strip()
                solution = str(finding.get("해결책", "") or "").strip()
                evidence = str(finding.get("근거", "") or "").strip()
                if problem:
                    compare_rows.append(["문제", problem])
                if solution:
                    compare_rows.append(["제안 수정안", solution])
                if evidence:
                    compare_rows.append(["근거", evidence])
            _docx_table(doc, ["구분", "내용"], compare_rows,
                        widths_cm=[3.2, 12.3])
            doc.add_paragraph()

        # ④ 실측으로 확정 안내
        doc.add_heading("실측으로 확정", level=1)
        doc.add_paragraph(
            "이 초안은 합성 응답(가상 응답) 기반 사전 테스트(Pre-test) 결과를 "
            "바탕으로 만든 것입니다. 합성 응답은 실제 응답자를 대신할 수 "
            "없으므로, 실제 조사 전에 반드시 실측 파일럿으로 문항을 확정하세요.",
            style="List Bullet")
        doc.add_paragraph(
            "개선 제안은 진단 규칙이 실제 합성 응답 데이터에서 계산한 통계에만 "
            "근거합니다. 제안대로 고친 문항도 실측에서 다시 검증해야 합니다.",
            style="List Bullet")
        doc.add_paragraph(
            "이 문서를 실제 조사용 설문지로 쓰기 전에는 문항 순서·분기 조건·"
            "보기 문구를 실측 응답으로 최종 확인하세요.",
            style="List Bullet")

        _apply_docx_fonts(doc)               # 모든 run을 Pretendard로 (테마 폰트 덮어쓰기)
        buf = io.BytesIO()
        doc.save(buf)
        return buf.getvalue()

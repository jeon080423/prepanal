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

``ExportService``(결과·프리테스트·수정 설문지 초안)가 이 모듈의 공개
API이고, 기존 이름은 호환을 위해 ``core.services``에서 그대로 다시
내보낸다. 보고서를 고칠 때는 이 파일만 보면 된다.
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
    groups = df[dimension].fillna("(미상)").astype(str)
    answers = df[qid].astype(object).where(~df[qid].isna(), "").astype(str)

    if str((question or {}).get("type") or "") == "multi":
        # 다중선택은 고른 보기마다 한 줄로 펼쳐 센다. 조합 문자열
        # ("A;B")을 그대로 세면 교차표 열이 조합이 돼 읽을 수 없다
        # (2026-12-06 서울대공원 Q7 교차분석에서 확인). 분모는 그 집단의
        # 응답자 수이므로 행의 합이 100을 넘을 수 있다.
        records: list[tuple[str, str]] = []
        for group, raw in zip(groups, answers):
            parts = [part.strip() for part in str(raw).split(MULTI_SEP)
                     if part.strip()]
            if not parts:
                parts = ["해당 없음"]
            records.extend((group, part) for part in parts)
        frame = pd.DataFrame(records, columns=["_group", "_answer"])
        totals = groups.value_counts()
    else:
        frame = pd.DataFrame({"_group": groups, "_answer": answers.map(
            lambda v: "해당 없음" if _is_blank_answer(v) else v)})
        totals = frame.groupby("_group").size()

    counts = frame.groupby(["_group", "_answer"]).size().unstack(fill_value=0)
    if counts.empty:
        return [], []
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


def _chart_label_lines(labels) -> int:
    """가로 막대 y축 레이블이 차지하는 줄 수 — report_charts와 같은 계산.

    긴 문항 보기(예: 서울대공원 Q8 관람 순서 문장)는 두 줄로 접힌다.
    접힌 줄 수를 높이에 반영하지 않으면 차트가 납작해져 레이블이 겹친다.
    """
    from .report_charts import label_lines

    return label_lines(labels)


def _chart_height_cm(row_count: int, option_count: int = 0,
                     stacked: bool = False,
                     label_lines: int | None = None) -> float:
    """차트 인쇄 높이(cm) 근사 — report_charts의 높이 공식과 같게 유지한다."""
    scale = _CHART_PRINT_CM / (_FIGURE_WIDTH_IN * 2.54)
    if stacked:
        ncol = 2 if option_count > 4 else min(option_count, 3) or 1
        legend_rows = math.ceil(option_count / ncol)
        inches = max(1.8, 0.42 * row_count + 0.65 + 0.26 * legend_rows)
    else:
        lines = label_lines if label_lines else row_count
        inches = max(1.35, 0.28 * lines + 0.5)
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
        # 명목형 다중선택은 많은 보기부터 — 응답 순서대로 두면 차트가
        # 읽히지 않는다(2026-12-06 서울대공원 Q7: 6.7%가 맨 위).
        present = sorted(counter, key=lambda key: -counter[key])
        rows = [(opt, counter[opt], counter[opt] / total * 100.0)
                for opt in ordered_options(question, present)]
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


# ---------------------------------------------------------------------------
# 외부 고객용 구성 — 조사 개요 · 핵심 요약 (2026-12-06, 4번 고도화)
# ---------------------------------------------------------------------------
# 결과 보고서를 의뢰인이 바로 읽는 문서로 다듬는다. 원칙은 그대로다 —
# 모든 문장은 데이터에서 계산한 값만 쓰고, 계산할 수 없는 항목은 넣지 않는다.
_OVERVIEW_HEADING = "조사 개요"
_SUMMARY_HEADING = "핵심 요약"
_DIST_HEADING = "문항별 응답 분포"
_CAUTION_HEADING = "해석 시 유의사항"
_APPENDIX_META_HEADING = "[부록] 생성 조건 및 기술 정보"
_PPI_APPENDIX_HEADING = "[부록] 인간 파일럿 대조 보정(PPI) 결과"
_SUMMARY_MAX_ROWS = 18          # 핵심 요약 표에 실을 문항 수 상한
_SHORT_TEXT_CHARS = 20          # 요약 표의 문항 문구 길이
_SHORT_LABEL_CHARS = 18         # 요약 표의 보기 문구 길이
_UNDECIDED_MIN_SHARE = 5.0      # 유보 문장을 넣는 최소 비중(%)
_GAP_MIN_PP = 10.0              # 집단 격차를 '차이'로 부르는 최소 격차(%p)
_SKEW_SHARE = 80.0              # 응답 쏠림(변별력) 판단 기준(%)

# 조사 개요 표에 그대로 옮기는 메타 키 — 나머지는 기술 정보로 부록에 보낸다.
_CLIENT_META_KEYS = ("프로젝트", "프로젝트명", "조사명", "설문명", "의뢰처",
                     "조사 기간", "조사기간", "조사 대상", "조사대상")


def _question_short_text(question: dict | None,
                         limit: int = _SHORT_TEXT_CHARS) -> str:
    """요약 표에 넣을 짧은 문항 문구 — 길면 말줄임표로 자른다."""
    text = " ".join(str((question or {}).get("text") or "").split())
    if len(text) > limit:
        text = text[:limit].rstrip() + "…"
    return text


def _short_label(label, limit: int = _SHORT_LABEL_CHARS) -> str:
    """요약 표의 보기 문구 — 긴 척도 서술형 보기는 자르고 말줄임표를 붙인다."""
    text = " ".join(str(label or "").split())
    if len(text) > limit:
        text = text[:limit].rstrip() + "…"
    return text


def _is_undecided_label(label) -> bool:
    """'모르겠다·유보' 류 보기인지 — 공란 판정과 같은 조각을 쓴다."""
    text = str(label or "")
    return _is_blank_answer(text) or any(fragment in text
                                         for fragment in _UNDECIDED_FRAGMENTS)


def _is_open_question(question: dict | None) -> bool:
    """서술형(자유응답) 문항인지 — 분포·교차분석 표로 만들지 않는다.

    서술형 응답은 응답자마다 문장이 달라 빈도표·막대 차트가 의미를 갖지
    않는다(2026-12-06 서울대공원 Q8·Q12·Q17 등). 대표 예시만 본문에 싣고
    전체 응답은 엑셀 데이터로 넘긴다.
    """
    return str((question or {}).get("type") or "").strip().lower() in (
        "open", "text", "free", "essay")


def key_result_rows(df: pd.DataFrame, questions: list[dict] | None,
                    limit: int = _SUMMARY_MAX_ROWS) -> dict:
    """'한눈에 보는 주요 결과' 표 — 단일응답·척도 문항의 최다 응답.

    다중선택·서술형은 '1순위 응답'이라는 값이 없어 표에서 빼고, 개수를
    돌려준다(요약 표 안내 문구에 쓴다). 유보·무응답은 따로 한 열로 보여 준다.
    반환: {"rows", "skipped_multi", "skipped_open", "omitted"}
    """
    rows: list[list[str]] = []
    skipped_multi = skipped_open = 0
    has_undecided = False
    if df is None or getattr(df, "empty", True):
        return {"rows": [], "skipped_multi": 0, "skipped_open": 0,
                "omitted": 0, "has_undecided": False}
    for q in [q for q in (questions or []) if isinstance(q, dict)]:
        qid = q.get("id")
        if not qid or qid not in df.columns:
            continue
        if _is_open_question(q):
            skipped_open += 1
            continue
        if str(q.get("type") or "") == "multi":
            skipped_multi += 1
            continue
        summary = option_summary_rows(df, qid, question=q)
        substantive = [(label, pct) for label, _cnt, pct in summary
                       if not _is_undecided_label(label)]
        if not substantive:
            skipped_open += 1
            continue
        label, pct = max(substantive, key=lambda pair: pair[1])
        undecided = sum(p for lab, _c, p in summary if _is_undecided_label(lab))
        if undecided > 0:
            has_undecided = True
        shown = (f"{label}점" if str(label).strip().isdigit()
                 else _short_label(label))
        rows.append([f"{qid} · {_question_short_text(q)}", shown,
                     f"{pct:.1f}%", f"{undecided:.1f}%"])
    return {"rows": rows[:limit], "skipped_multi": skipped_multi,
            "skipped_open": skipped_open, "omitted": max(0, len(rows) - limit),
            "has_undecided": has_undecided}


def summary_insights(df: pd.DataFrame, questions: list[dict] | None,
                     dimensions: list[str] | None = None,
                     crosstab_dimension: str | None = None,
                     max_items: int = 4) -> list[str]:
    """핵심 시사점 — 데이터에서 계산한 사실만 문장으로 만든다.

    네 가지 관점만 본다: ① 응답이 가장 집중된 문항 ② 집단별로 가장 갈리는
    문항 ③ 판단을 유보한 응답이 가장 많은 문항 ④ 한 보기에 80% 이상 몰린
    문항 수. 임계값을 넘지 않으면 그 문장은 넣지 않는다(문제를 만들어 내지
    않는다 — 이슈 #97의 원칙).
    """
    if df is None or getattr(df, "empty", True):
        return []
    questions = [q for q in (questions or []) if isinstance(q, dict)]
    insights: list[str] = []

    # ① 응답이 가장 집중된 문항 — 유보·무응답을 뺀 최다 보기 비중
    top = None
    for q in questions:
        qid = q.get("id")
        if not qid or qid not in df.columns:
            continue
        summary = option_summary_rows(df, qid, question=q)
        substantive = [(label, pct) for label, _c, pct in summary
                       if not _is_undecided_label(label)]
        if not substantive:
            continue
        label, pct = max(substantive, key=lambda pair: pair[1])
        if top is None or pct > top[3]:
            top = (qid, _question_short_text(q), label, pct)
    if top:
        insights.append(f"{top[0]}에서 '{top[2]}' 응답이 "
                        f"{top[3]:.1f}%로 가장 많았습니다.")

    # ② 집단별로 가장 갈리는 문항 — 최다 보기 비중의 최대−최소(5명 이상 집단)
    dimension = crosstab_dimension or (dimensions[0] if dimensions else None)
    if dimension:
        spread = None
        for q in questions:
            qid = q.get("id")
            if not qid or qid not in df.columns or _is_open_question(q):
                continue
            options, rows = crosstab_by_dimension(df, qid, dimension,
                                                   question=q)
            if not options or not rows:
                continue
            main = options[0]
            groups = [(str(r["구분"]), float(r["비율"].get(main, 0.0)))
                      for r in rows if int(r.get("n") or 0) >= 5]
            if len(groups) < 2:
                continue
            low = min(groups, key=lambda g: g[1])
            high = max(groups, key=lambda g: g[1])
            gap = high[1] - low[1]
            if spread is None or gap > spread[5]:
                spread = (qid, _question_short_text(q), main, low, high, gap)
        if spread and spread[5] >= _GAP_MIN_PP:
            qid, short, main, low, high, gap = spread
            axis = dimension.replace("프로필_", "")
            insights.append(
                f"{qid}의 '{main}' 응답은 {axis}별로 "
                f"{low[0]} {low[1]:.1f}%에서 {high[0]} {high[1]:.1f}%까지 "
                f"벌어졌습니다(격차 {gap:.1f}%p).")

    # ③ 판단을 유보한 응답이 가장 많은 문항
    undecided = None
    for q in questions:
        qid = q.get("id")
        if not qid or qid not in df.columns:
            continue
        summary = option_summary_rows(df, qid, question=q)
        share = sum(pct for label, _c, pct in summary
                    if _is_undecided_label(label))
        if undecided is None or share > undecided[2]:
            undecided = (qid, _question_short_text(q), share)
    if undecided and undecided[2] >= _UNDECIDED_MIN_SHARE:
        insights.append(
            f"{undecided[0]}은 '모르겠다·유보' 응답이 "
            f"{undecided[2]:.1f}%로 가장 높았습니다. 실제 조사에서는 보기 "
            "문구와 안내를 보완해 유보 응답을 줄일 수 있습니다.")

    # ④ 한 보기에 80% 이상 몰린 문항 — 응답 변별력 점검
    skewed: list[str] = []
    for q in questions:
        qid = q.get("id")
        if (not qid or qid not in df.columns or _is_open_question(q)
                or str(q.get("type") or "") == "multi"):
            continue
        summary = option_summary_rows(df, qid, question=q)
        shares = [pct for label, _c, pct in summary
                  if not _is_undecided_label(label)]
        if len(shares) < 3:            # 예/아니오 문항의 쏠림은 당연하다
            continue
        if max(shares) >= _SKEW_SHARE:
            skewed.append(qid)
    if skewed:
        listed = ", ".join(skewed[:4]) + (" 등" if len(skewed) > 4 else "")
        insights.append(
            f"{len(skewed)}개 문항({listed})은 한 보기에 {_SKEW_SHARE:.0f}% "
            "이상이 몰려 응답 변별력이 낮습니다. 실제 조사 전에 보기 구조를 "
            "점검할 필요가 있습니다.")
    return insights[:max_items]


def summary_cautions(df: pd.DataFrame, questions: list[dict] | None,
                     dimensions: list[str] | None = None) -> list[str]:
    """해석 시 유의사항 — 합성 응답 고지와 집계상 주의를 한곳에 모은다."""
    cautions = [
        "본 결과는 AI 합성 응답으로 수행한 사전 검토 결과로, 실제 응답자 "
        "조사 결과가 아닙니다. 의사결정에는 실측 조사 결과를 사용하십시오.",
        "합성 응답은 응답자 구성(성별·연령대·지역)에 맞춰 생성했지만, 실제 "
        "집단의 의견 분포와 차이가 있을 수 있습니다.",
    ]
    questions = [q for q in (questions or []) if isinstance(q, dict)]
    if any(str(q.get("type") or "") == "multi" for q in questions):
        cautions.append("다중선택 문항은 한 응답자가 여러 보기를 고를 수 있어 "
                        "비율의 합이 100%를 넘을 수 있습니다.")
    small = False
    for dim in (dimensions or []):
        if df is None or dim not in df.columns:
            continue
        counts = df[dim].fillna("(미상)").astype(str).value_counts()
        if len(counts) and int(counts.min()) < 10:
            small = True
    if small:
        cautions.append("교차분석에서 표본이 10명 미만인 집단(†)은 해석에 "
                        "주의하십시오.")
    cautions.append("비율은 소수점 첫째 자리에서 반올림해 합이 100%와 다를 수 "
                    "있습니다.")
    return cautions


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
    """표지 — 제목·작성일시·합성 표기·분석 대상(문항/응답).

    작성일시는 앱과 같은 KST 기준이다. 서버(UTC) 시각을 그대로 적으면
    본문의 시각과 9시간 어긋난다. 문항 ID를 전부 늘어놓던 줄은 뺐다 —
    표지에 33개 ID가 나열되면 읽기 어렵고, 규모는 '문항 33개'로 충분하다.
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
    run = p.add_run(f"작성일시: {_now_kst().strftime('%Y-%m-%d %H:%M')} KST")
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
        run = p.add_run(f"분석 대상 — 문항 {len(qids)}개 · 응답 {len(df):,}건")
        run.font.size = Pt(9)
        run.font.color.rgb = RGBColor(0x66, 0x66, 0x66)
    doc.add_paragraph()


def _docx_note(doc, text: str) -> None:
    """표·그림 아래 작은 회색 설명문 — 본문과 구분되는 보조 정보."""
    from docx.shared import Pt, RGBColor

    p = doc.add_paragraph()
    run = p.add_run(text)
    run.font.size = Pt(9)
    run.font.color.rgb = RGBColor(0x5A, 0x6E, 0x6B)


_TWO_UP_MIN_ROWS = 11           # 이보다 많은 보기는 통계표를 두 칸으로 나눈다


def _distribution_table_cm(rows) -> float:
    """문항 분포표 높이(cm) — 두 칸 배치 여부까지 반영한 추정."""
    rows = list(rows or [])
    if len(rows) >= _TWO_UP_MIN_ROWS:
        half = math.ceil(len(rows) / 2)
        return _TABLE_HEADER_CM + _TABLE_ROW_CM * half * 1.15
    return _table_height_cm(["응답", "건수", "비율"],
                            [[label, f"{cnt:,}", f"{pct}%"]
                             for label, cnt, pct in rows],
                            widths_cm=[9, 3, 3])


def _docx_distribution_table(doc, rows) -> None:
    """문항 분포표 — 보기가 11개를 넘으면 두 칸(좌/우)으로 나눠 싣는다.

    보기가 많은 문항(서울대공원 Q7 12개, Q32 17개)은 한 칸 표가 한 쪽을
    거의 다 먹어, 마지막 한두 행만 다음 쪽으로 넘어가는 빈 쪽이 생겼다.
    두 칸으로 나누면 같은 값을 모두 싣고 높이는 절반이 된다.
    """
    rows = list(rows or [])
    if len(rows) < _TWO_UP_MIN_ROWS:
        _docx_table(doc, ["응답", "건수", "비율"],
                    [[label, f"{cnt:,}", f"{pct:.1f}%"]
                     for label, cnt, pct in rows],
                    widths_cm=[9, 3, 3])
        return
    half = math.ceil(len(rows) / 2)

    def cells(item) -> list[str]:
        if item is None:
            return ["", "", ""]
        label, cnt, pct = item
        return [str(label), f"{cnt:,}", f"{pct:.1f}%"]

    table_rows = []
    for index in range(half):
        left = rows[index] if index < len(rows) else None
        right = rows[half + index] if half + index < len(rows) else None
        table_rows.append(cells(left) + [""] + cells(right))
    _docx_table(doc, ["응답", "건수", "비율", "", "응답", "건수", "비율"],
                table_rows, widths_cm=[4.7, 1.3, 1.5, 0.5, 4.7, 1.3, 1.5])
    _docx_note(doc, "보기가 많은 문항은 표를 두 칸으로 나누어 실었습니다"
                    "(왼쪽 위에서 아래로, 이어서 오른쪽).")


def _open_answer_examples(df: pd.DataFrame, question: dict,
                          limit: int = 3) -> list[str]:
    """서술형 문항의 예시 응답 — 서로 다른 응답을 앞에서부터 몇 건."""
    qid = (question or {}).get("id")
    if df is None or not qid or qid not in df.columns:
        return []
    answers: list[str] = []
    for value in df[qid].astype(object).where(~df[qid].isna(), "").astype(str):
        text = " ".join(str(value).split())
        if not text or _is_blank_answer(text) or text in answers:
            continue
        answers.append(text)
        if len(answers) >= limit:
            break
    return answers


def _docx_open_answers(doc, df: pd.DataFrame, question: dict,
                       limit: int = 3) -> bool:
    """서술형 문항 — 대표 응답 몇 건만 원문 그대로 보여 준다.

    서술형은 응답자마다 문장이 달라 빈도표·분포 차트가 의미를 갖지 않는다.
    예시임을 분명히 적고, 전체 응답은 엑셀 데이터로 넘긴다.
    """
    answers = _open_answer_examples(df, question, limit)
    if not answers:
        return False
    _docx_note(doc, f"서술형 응답 — 예시 {len(answers)}건 (전체 응답은 함께 받은 "
                    "엑셀 데이터에 있습니다)")
    for text in answers:
        shown = text if len(text) <= 180 else text[:180].rstrip() + "…"
        doc.add_paragraph(f"“{shown}”", style="List Bullet")
    return True


def _add_page_footer(doc, label: str) -> None:
    """바닥글 — 왼쪽에 보고서 이름, 오른쪽에 '쪽 / 전체 쪽'을 넣는다.

    페이지 번호는 Word 필드(PAGE·NUMPAGES)로 넣는다. 긴 보고서(서울대공원
    134쪽)에서 의뢰인이 막힘없이 찾아볼 수 있게 하려는 장치다.
    """
    from docx.enum.text import WD_TAB_ALIGNMENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor

    grey = RGBColor(0x7A, 0x8C, 0x89)
    section = doc.sections[0]
    section.footer.is_linked_to_previous = False
    paragraph = section.footer.paragraphs[0]
    paragraph.text = ""
    width = (section.page_width - section.left_margin
             - section.right_margin) if section.page_width else None
    if width:
        paragraph.paragraph_format.tab_stops.add_tab_stop(
            width, WD_TAB_ALIGNMENT.RIGHT)
    heading = paragraph.add_run(label)
    heading.font.size = Pt(8)
    heading.font.color.rgb = grey
    paragraph.add_run("\t")

    def _page_field(code: str) -> None:
        run = paragraph.add_run()
        run.font.size = Pt(8)
        run.font.color.rgb = grey
        begin = OxmlElement("w:fldChar")
        begin.set(qn("w:fldCharType"), "begin")
        instr = OxmlElement("w:instrText")
        instr.set(qn("xml:space"), "preserve")
        instr.text = code
        separate = OxmlElement("w:fldChar")
        separate.set(qn("w:fldCharType"), "separate")
        placeholder = OxmlElement("w:t")
        placeholder.text = "1"
        end = OxmlElement("w:fldChar")
        end.set(qn("w:fldCharType"), "end")
        for node in (begin, instr, separate, placeholder, end):
            run._r.append(node)

    _page_field(" PAGE ")
    separator = paragraph.add_run(" / ")
    separator.font.size = Pt(8)
    separator.font.color.rgb = grey
    _page_field(" NUMPAGES ")


def _docx_overview(doc, df: pd.DataFrame, meta: dict | None,
                   questions: list[dict], answered: list[dict],
                   dimensions: list[str],
                   diagnostics: list[dict] | None
                   ) -> tuple[list[str], float]:
    """조사 개요 — 의뢰인이 먼저 읽는 표와 응답자 구성.

    이전의 '기본 정보'는 생성 엔진의 내부 값(AI 모델명·쿼터·페르소나
    출처…)을 앞쪽에 그대로 실었다. 외부 고객용 보고서에서는 조사 규모와
    표본 구성만 앞에 두고, 기술 정보는 [부록]으로 보낸다.
    반환값은 (부록에서 빼야 할 메타 키, 이 장의 추정 높이cm)이다.
    """
    n = 0 if df is None else len(df)
    heading = doc.add_heading(_OVERVIEW_HEADING, level=1)
    heading.paragraph_format.page_break_before = True   # 표지는 단독 한 장
    if questions and n:
        lead = (f"이 보고서는 문항 {len(questions)}개 설문을 AI 합성 응답 "
                f"{n:,}명으로 미리 수행한 사전 검토(Pre-test) 결과입니다. "
                "문항별 응답 분포와 응답자 집단별 차이를 정리했으며, 실제 "
                "조사 전에 설문 구조와 예상 결과를 점검하는 데 목적이 있습니다.")
    elif n:
        lead = f"AI 합성 응답 {n:,}건을 정리한 사전 검토 결과입니다."
    else:
        lead = ("응답 데이터가 없어 정리할 결과가 없습니다. 문항과 응답을 "
                "만든 뒤 다시 내려받으십시오.")
    _docx_note(doc, lead)

    used: list[str] = []
    rows: list[list[str]] = []
    for key in _CLIENT_META_KEYS:
        value = str((meta or {}).get(key) or "").strip()
        if value:
            rows.append([key, value])
            used.append(key)
    rows.append(["조사 방식", "AI 합성 응답 기반 사전 검토(Pre-test)"])
    rows.append(["응답 규모", f"{n:,}명 (합성 응답)"])
    if questions:
        covered = ""
        if len(answered) != len(questions):
            covered = f" (분석 대상 {len(answered)}개)"
        rows.append(["설문 문항", f"{len(questions)}개{covered}"])
        labels: dict[str, int] = {}
        for q in questions:
            label = _question_type_label(q.get("type"))
            labels[label] = labels.get(label, 0) + 1
        if labels:
            rows.append(["문항 유형",
                         " · ".join(f"{k} {v}개" for k, v in labels.items())])
    profile = profile_composition_rows(df)
    axes = list(dict.fromkeys(row["축"] for row in profile))
    if axes:
        rows.append(["응답자 구성", " · ".join(axes) + " (아래 표)"])
    rows.append(["교차분석",
                 " · ".join(dim.replace("프로필_", "") for dim in dimensions)
                 if dimensions else "없음 (프로필 항목 미포함)"])
    if str((meta or {}).get("생성일시") or "").strip():
        rows.append(["응답 생성", str(meta["생성일시"])])
        used.append("생성일시")
    rows.append(["보고서 작성",
                 _now_kst().strftime("%Y-%m-%d %H:%M") + " KST"])
    if diagnostics:
        rows.append(["설문 진단", f"{len(diagnostics)}건 — 별도의 프리테스트 "
                                 "진단 보고서 참조"])
    _docx_table(doc, ["항목", "내용"], rows, widths_cm=[4, 12])
    doc.add_paragraph()
    height = 1.4 + 0.6 + 0.9 + 0.58 * len(rows) + 0.5

    if profile:
        doc.add_heading("응답자 구성", level=2)
        table_rows: list[list[str]] = []
        last_axis = None
        for row in profile:
            table_rows.append([row["축"] if row["축"] != last_axis else "",
                               row["값"], f"{row['건수']:,}",
                               f"{row['비율']:.1f}%"])
            last_axis = row["축"]
        _docx_table(doc, ["구분", "값", "인원", "비율"], table_rows,
                    widths_cm=[2.6, 7.4, 2.5, 3.0])
        _docx_note(doc, "인원과 비율은 해당 항목의 전체 응답자 기준입니다.")
        doc.add_paragraph()
        height += 1.4 + 0.9 + 0.58 * len(table_rows) + 0.8
    return used, height


def _docx_summary(doc, df: pd.DataFrame, questions: list[dict],
                  dimensions: list[str],
                  crosstab_dimension: str | None) -> float:
    """핵심 요약 — 의사결정에 바로 쓰는 숫자·시사점·유의사항.

    구성: 요약 문단 → '한눈에 보는 주요 결과'(문항별 최다 응답 표) →
    핵심 시사점(계산된 사실만) → 해석 시 유의사항.
    반환값은 이 장의 추정 높이cm(페이지 나눔 판단용)이다.
    """
    heading = doc.add_heading(_SUMMARY_HEADING, level=1)
    heading.paragraph_format.page_break_before = True   # 요약은 한 장에 모은다
    heading.paragraph_format.keep_with_next = True
    n = 0 if df is None else len(df)
    if n and questions:
        lead = (f"합성 응답 {n:,}명의 응답을 문항별로 정리했습니다. 아래 표는 "
                "문항별 최다 응답을 한눈에 보여 주고, 이어지는 시사점은 응답 "
                "분포에서 계산한 사실만 담았습니다. 세부 분포와 집단별 차이는 "
                "뒤의 '문항별 응답 분포'·'교차분석'에 있으며, 합성 응답의 한계와 "
                "집계상 주의는 '해석 시 유의사항'에 정리했습니다.")
    else:
        lead = "요약할 응답이 없습니다."
    _docx_note(doc, lead)

    doc.add_heading("한눈에 보는 주요 결과", level=2).paragraph_format.keep_with_next = True
    key = key_result_rows(df, questions)
    if key["rows"]:
        if key.get("has_undecided"):
            _docx_table(doc, ["문항", "주요 응답", "비중", "유보율"],
                        key["rows"], widths_cm=[7.1, 4.2, 2.1, 2.1])
            notes = ["「주요 응답」은 유보·무응답을 뺀 최다 응답이고, "
                     "「유보율」은 '모르겠다·무응답' 비율입니다."]
        else:
            _docx_table(doc, ["문항", "주요 응답", "비중"],
                        [row[:3] for row in key["rows"]],
                        widths_cm=[7.6, 5.9, 2.0])
            notes = ["「주요 응답」은 유보·무응답을 뺀 최다 응답입니다."]
        skipped: list[str] = []
        if key["skipped_multi"]:
            skipped.append(f"다중선택 {key['skipped_multi']}개")
        if key["skipped_open"]:
            skipped.append(f"서술형 {key['skipped_open']}개")
        if skipped:
            notes.append(f"{' · '.join(skipped)} 문항은 '문항별 응답 분포'에 "
                         "정리했습니다.")
        if key["omitted"]:
            notes.append(f"표에는 {len(key['rows'])}개 문항만 실었고, 나머지 "
                         f"{key['omitted']}개 문항은 '문항별 응답 분포'에 "
                         "있습니다.")
        _docx_note(doc, " ".join(notes))
        doc.add_paragraph()
    else:
        doc.add_paragraph("단일선택·척도 문항이 없어 주요 결과 표를 "
                          "만들지 않았습니다.")

    insights = summary_insights(df, questions, dimensions,
                                crosstab_dimension)
    if insights:
        doc.add_heading("핵심 시사점", level=2)
        for line in insights:
            doc.add_paragraph(line, style="List Bullet")
        doc.add_paragraph()

    height = 1.4 + 0.6 + 1.4 + 0.9 + 0.58 * len(key["rows"]) + 0.8
    height += 0.55 * len(insights) + (1.4 if insights else 0.0) + 1.2
    return height


def _docx_generation_appendix(doc, meta: dict | None,
                              used_keys: list[str]) -> None:
    """[부록] 생성 조건 및 기술 정보 — 본문에서 뺀 생성 엔진 값.

    모델명·쿼터·페르소나 출처·추정 계측 같은 값은 결과를 재현·검증하는
    기술 정보다. 의뢰인 본문에서는 빼고 여기에 모아 둔다.
    """
    skip = set(used_keys) | {"응답자 수", "응답 건수"}
    rows = [[str(key), str(value)] for key, value in (meta or {}).items()
            if key not in skip]
    if not rows:
        return
    heading = doc.add_heading(_APPENDIX_META_HEADING, level=1)
    heading.paragraph_format.page_break_before = True
    _docx_note(doc, "이 부록은 결과의 재현과 검증을 위한 기술 정보입니다. "
                    "결과 해석에는 본문(조사 개요~교차분석)을 참고하십시오.")
    _docx_table(doc, ["항목", "내용"], rows, widths_cm=[4, 12])


def _normalize_ppi_results(ppi_results) -> list[dict]:
    """PPI 보정 묶음을 보고서용 목록으로 정리한다 — 알맹이 없는 항목은 버린다.

    ``ppi_results``는 5단계가 넘기는 보정 묶음 목록(또는 문항 id로 묶은
    dict)이고, ``ppi_estimate`` 결과 dict를 그대로 넘겨도 받는다. 보정
    계산이 하나도 없으면 빈 목록을 돌려준다 — 부르는 쪽은 이 빈 목록으로
    'PPI 부록 없음'을 판단해 종전 보고서와 같은 출력을 낸다.
    """
    if not ppi_results:
        return []
    items = (list(ppi_results.values()) if isinstance(ppi_results, dict)
             else list(ppi_results))
    out: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        estimate = item.get("estimate")
        if not isinstance(estimate, dict):      # ppi_estimate 결과를 바로 준 경우
            estimate = item if item.get("rows") else {}
        if not estimate.get("rows"):
            continue
        question = item.get("question")
        out.append({
            "question_id": str(item.get("question_id")
                               or estimate.get("question_id") or ""),
            "question": question if isinstance(question, dict) else {},
            "estimate": estimate,
            "scope": (item.get("scope")
                      if isinstance(item.get("scope"), dict) else {}),
        })
    return out


def _docx_ppi_appendix(doc, ppi_results) -> None:
    """[부록] 인간 파일럿 대조 보정(PPI) 결과 — 문항별 보정표와 적용선 판정.

    보기별로 합성·파일럿·보정항·보정 후 비율과 신뢰구간·유효 표본을 싣고,
    전체 분포와 교차 분석의 적용선을 나눠 적는다. 계산된 보정이 하나도
    없으면 아무것도 쓰지 않는다(``ppi_results=None``이면 종전과 동일).
    """
    items = _normalize_ppi_results(ppi_results)
    if not items:
        return
    from .ppi_calibration import LEVEL_NAMES_KO, estimate_table

    heading = doc.add_heading(_PPI_APPENDIX_HEADING, level=1)
    heading.paragraph_format.page_break_before = True
    _docx_note(doc, "이 부록은 합성 응답 분포를 소표본 인간 파일럿 분포와 "
                    "대조해 보기별 보정항(파일럿 − 합성)을 계산한 결과입니다. "
                    "'보정 후'는 합성 분포에 보정항을 더한 값이고, 신뢰구간은 "
                    "보기별 좌표 구간이라 보기 구간을 더해도 100%가 되지 "
                    "않습니다.")
    for item in items:
        estimate = item["estimate"]
        summary = estimate.get("summary") or {}
        question = item.get("question") or {}
        qid = item["question_id"] or "문항"
        title = f"{qid}. {question.get('text') or ''}".strip()
        subheading = doc.add_heading(title or qid, level=2)
        subheading.paragraph_format.keep_with_next = True

        facts = []
        if estimate.get("n_synthetic"):
            facts.append(f"합성 {float(estimate['n_synthetic']):,.0f}명")
        if estimate.get("n_human"):
            facts.append(f"파일럿 {float(estimate['n_human']):,.0f}명")
        if summary.get("lambda") is not None:
            facts.append(f"보정 강도 λ={float(summary['lambda']):.2f}")
        detail = [
            f"평균 오차 {summary.get('mae_pp', 0.0):.1f}%p",
            f"TVD {summary.get('tvd_pp', 0.0):.1f}%p",
            f"최대 보정항 {summary.get('max_abs_bias_pp', 0.0):+.1f}%p"
            f"('{summary.get('max_abs_bias_option') or '—'}')",
            f"95% CI 반폭 평균 {summary.get('mean_ci_half_pp', 0.0):.1f}%p",
        ]
        sample_line = ("표본 — " + " · ".join(facts) + ". ") if facts else ""
        _docx_note(doc, sample_line + " · ".join(detail))

        table = estimate_table(estimate)
        ci_label = next((key for key in (table[0] if table else {})
                         if "CI" in str(key)), "95% CI")
        headers = ["보기", "합성", "파일럿", "보정항(%p)", "보정 후",
                   ci_label, "유효 n"]
        rows = [[row.get("보기", ""), row.get("합성", ""),
                 row.get("파일럿", ""), row.get("보정항(%p)", ""),
                 row.get("보정 후", ""), row.get(ci_label, ""),
                 row.get("유효 n", "")] for row in table]
        _docx_table(doc, headers, rows,
                    widths_cm=[4.3, 1.8, 1.8, 2.0, 1.9, 2.4, 1.3])
        _docx_note(doc, "보정항은 '파일럿 − 합성'이고, '보정 후'는 합성 분포에 "
                        "보정항을 반영한 비율입니다. '유효 n'은 그 보기 비율이 "
                        "가지는 정밀도에 해당하는 표본 수입니다.")
        if summary.get("advice"):
            _docx_note(doc, str(summary["advice"]))

        scope = item.get("scope") or {}
        margin = scope.get("margin") or {}
        crosstab = scope.get("crosstab") or {}
        margin_label = LEVEL_NAMES_KO.get(margin.get("level"),
                                          margin.get("level") or "판정 없음")
        crosstab_label = LEVEL_NAMES_KO.get(crosstab.get("level"),
                                            crosstab.get("level") or "판정 없음")
        line = doc.add_paragraph()
        line.paragraph_format.keep_with_next = True
        run = line.add_run("적용선 판정 — ")
        run.bold = True
        line.add_run(f"전체 분포: {margin_label} · 교차 분석: {crosstab_label}")
        for label, block in (("전체 분포", margin), ("교차 분석", crosstab)):
            reasons = [str(reason) for reason in (block.get("reasons") or [])]
            if reasons:
                _docx_note(doc, f"{label}: " + " / ".join(reasons))
        if scope.get("recommendation"):
            _docx_note(doc, str(scope["recommendation"]))
        _docx_note(doc, "전체 마진 보정값은 교차표 셀에 물려주지 않습니다 — "
                        "교차표는 보정하지 않은 원자료 기준으로 보십시오.")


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
    heading = doc.add_heading("방법론 안내", level=1)
    heading.paragraph_format.keep_with_next = True
    from docx.shared import Pt, RGBColor

    note = doc.add_paragraph()
    note.paragraph_format.keep_with_next = True
    run = note.add_run("이 보고서의 결과는 아래 방법으로 생성되었습니다. 수치를 "
                       "해석할 때 함께 참고하십시오.")
    run.font.size = Pt(9)
    run.font.color.rgb = RGBColor(0x5A, 0x6E, 0x6B)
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
                               crosstab_dims: list[str] | None = None,
                               ppi_results: list[dict] | dict | None = None
                               ) -> bytes:
        """조사 결과 보고서를 Word(.docx)로 생성한다 (이슈 #113 · #122 · 4번).

        구성: 표지 → 조사 개요(규모·표본 구성) → 핵심 요약(한눈에 보는
        주요 결과 → 핵심 시사점 → 해석 시 유의사항) → 문항별 응답 분포
        (소제목 → 가로 막대 차트 → 통계표) → 교차분석 — 연령대·성별·지역별
        응답(소제목 → 누적 막대 차트 → 통계표) → 방법론 안내 →
        [부록] 방법론 상세 · 생성 조건.

        외부 고객용 원칙(2026-12-06): 앞쪽 두 장만 읽어도 조사 규모·주요
        결과·유의점을 알 수 있게 하고, 모델명·쿼터·페르소나 출처 같은 생성
        엔진 값은 본문에서 빼고 [부록]으로 보낸다. 모든 문장은 데이터에서
        계산한 값만 쓴다.

        문항 묶음의 배치 순서는 '소제목 → 그래프 → 통계표'다(피투 의견
        ID 1013, 2026-12-05). 그림이 위로 올라가도 묶음이 페이지에서
        찢어지지 않도록 소제목·그림·캡션·표를 keep_with_next로 잇고,
        자리가 없으면 소제목에 페이지 나눔을 건다.

        서술형 문항은 빈도표·차트가 의미를 갖지 않아 대표 예시만 싣고
        교차분석에서도 뺀다(2026-12-06 서울대공원 Q8·Q12 등).
        차트는 표와 같은 값(건수·비율)만 그린다. 진단 이슈는 이 보고서에
        넣지 않고 '프리테스트 보고서'(`to_pretest_report_bytes`)로 분리했다.
        ``crosstab_dims``로 교차분석 축을 골라 넣을 수 있고(기본: 데이터에
        있는 축 전부), 연령대만 쓰려면 ``["프로필_연령대"]``를 넘긴다.

        ``ppi_results``는 5단계에서 인간 파일럿 대조 보정(PPI)을 계산한
        문항들의 묶음이다. 넘기면 [부록]에 문항별 보정표(합성·파일럿·보정항·
        보정 후·신뢰구간·유효 표본)와 적용선 판정을 싣고 '해석 시 유의사항'에
        PPI 한계를 한 줄 더한다. 넘기지 않거나 빈 값이면 부록도 유의사항도
        쓰지 않아 종전 보고서와 출력이 같다(하위 호환).
        """
        from docx.shared import Pt, RGBColor

        # 차트 라이브러리(matplotlib)는 보고서를 만들 때만 불러온다.
        try:
            from .report_charts import (crosstab_stacked_png,
                                        distribution_bar_png)
        except Exception:       # 라이브러리가 없어도 표만으로 보고서를 낸다
            distribution_bar_png = None
            crosstab_stacked_png = None

        doc = _setup_docx_document()          # Pretendard 10pt

        _docx_cover(doc, _RESULT_REPORT_TITLE, df, meta,
                    subtitle="AI 합성 응답 기반 사전 검토(Pre-test) 결과")
        _add_page_footer(doc, _RESULT_REPORT_TITLE)
        layout = _PageTracker(used_cm=12.0)    # 표지가 차지하는 높이

        questions = [q for q in (questions or []) if isinstance(q, dict)]
        ppi_items = _normalize_ppi_results(ppi_results)
        _dims = crosstab_dimensions(df, crosstab_dims) if df is not None else []
        _crosstab_dim = _dims[0] if _dims else None
        _answered = ([q for q in questions if q.get("id") in df.columns]
                     if df is not None and not getattr(df, "empty", True)
                     else [])

        # 1) 조사 개요 — 의뢰인이 처음 보는 표(규모·문항·표본 구성)
        _used_meta, overview_cm = _docx_overview(
            doc, df, meta, questions, _answered, _dims, diagnostics)
        layout.add(overview_cm)

        # 2) 핵심 요약 — 한눈에 보는 주요 결과 · 시사점 (응답이 있을 때만)
        if _answered:
            layout.add(_docx_summary(doc, df, questions, _dims, _crosstab_dim))

        figure_no = 0

        # 3) 문항별 응답 분포 — 설문 순서대로, 서술형은 예시로
        open_questions = [q for q in _answered if _is_open_question(q)]
        dist_groups: list[tuple[dict, list, float]] = []
        for q in _answered:
            if _is_open_question(q):
                examples = _open_answer_examples(df, q)
                if examples:
                    dist_groups.append(
                        (q, [], 1.4 + 0.8 + 0.55 * len(examples) + _GROUP_PAD_CM))
                continue
            rows = option_summary_rows(df, q.get("id"), question=q)
            if not rows:
                continue
            labels = [label for label, _cnt, _pct in rows]
            group_cm = (_HEADING_L2_CM
                        + _distribution_table_cm(rows)
                        + ((_chart_height_cm(len(rows),
                                             label_lines=_chart_label_lines(labels))
                            + _CAPTION_CM) if distribution_bar_png else 0)
                        + _GROUP_PAD_CM)
            dist_groups.append((q, rows, group_cm))
        if dist_groups or open_questions:
            head_cm = _HEADING_L2_CM + 3 * _BULLET_CM
            first_cm = dist_groups[0][2] if dist_groups else 3.0
            broke = layout.must_break(head_cm + first_cm)
            section_heading = doc.add_heading(_DIST_HEADING, level=1)
            if broke:
                section_heading.paragraph_format.page_break_before = True
            layout.advance(head_cm + first_cm, broke)
            intro = ("각 문항의 응답 분포를 그래프와 표로 함께 제시합니다. 표의 "
                     "건수·비율과 그래프의 값은 같은 집계입니다. 비율의 분모는 "
                     "해당 문항의 전체 응답자 수이며, 답하지 않은 응답은 "
                     "'해당 없음'으로 묶었습니다.")
            if any(str(q.get("type") or "") == "multi"
                   for q, _rows, _cm in dist_groups):
                intro += (" 다중선택 문항은 한 응답자가 여러 보기를 고를 수 "
                          "있어 비율의 합이 100%를 넘을 수 있습니다.")
            if open_questions:
                intro += (f" 서술형 문항 {len(open_questions)}개는 분포 대신 "
                          "응답 예시를 실었습니다(전체 응답은 엑셀 데이터).")
            _docx_note(doc, intro)
            for index, (q, rows, group_cm) in enumerate(dist_groups):
                qid = q.get("id")
                broke = index > 0 and layout.must_break(group_cm)
                if index:
                    layout.advance(group_cm, broke)
                _heading = doc.add_heading(_question_heading(q), level=2)
                _heading.paragraph_format.keep_with_next = True
                if broke:
                    _heading.paragraph_format.page_break_before = True
                if not rows:                  # 서술형 — 예시 응답만
                    _docx_open_answers(doc, df, q)
                    continue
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
                _docx_distribution_table(doc, rows)
        # 교차분석 — 데이터에 있는 프로필 축(연령대·성별·지역) 전부
        # (행 백분율) + 누적 막대 차트. 소표본(n<10) 행에는 † 표시.
        for dim in _dims:
            dim_label = dim.replace("프로필_", "")
            cross_groups: list[tuple[dict, list, list, float]] = []
            for q in _answered:
                if _is_open_question(q):      # 서술형은 교차분석에서 뺀다
                    continue
                options, rows = crosstab_by_dimension(df, q.get("id"), dim,
                                                      question=q)
                if not rows:
                    continue
                is_multi = str(q.get("type") or "") == "multi"
                group_cm = (_HEADING_L2_CM
                            + _table_height_cm([dim_label, "n"] + list(options),
                                               [[r["구분"], int(r["n"])]
                                                + [r["비율"].get(o, 0.0) for o in options]
                                                for r in rows])
                            + ((_chart_height_cm(len(rows), len(options),
                                                 stacked=True) + _CAPTION_CM)
                               if crosstab_stacked_png and not is_multi else 0)
                            + _GROUP_PAD_CM)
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
            note = ("각 칸은 그 집단 안에서의 비율(%)입니다. 행의 합은 100이며, "
                    "n<10인 집단(†)은 해석에 주의하십시오. 차트는 같은 비율을 "
                    "100% 누적 막대로 그린 것입니다.")
            if any(str(q.get("type") or "") == "multi"
                   for q, _o, _r, _cm in cross_groups):
                note += (" 다중선택 문항은 보기별 선택 비율을 표로만 제시하며, "
                         "한 응답자가 여러 보기를 골라 행의 합이 100%를 넘을 수 "
                         "있습니다.")
            if open_questions:
                note += (f" 서술형 문항 {len(open_questions)}개는 집단별 비교가 "
                         "어려워 이 장에서 제외했습니다.")
            run = p.add_run(note)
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
                if (crosstab_stacked_png is not None
                        and str(q.get("type") or "") != "multi"):
                    # 소제목 → 그래프 → 표 (다중선택은 표만)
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

        # 5) 해석 시 유의사항 — 합성 응답 고지와 집계상 주의를 한곳에
        caution_heading = doc.add_heading(_CAUTION_HEADING, level=1)
        caution_heading.paragraph_format.keep_with_next = True
        for line in summary_cautions(df, questions, _dims):
            doc.add_paragraph(line, style="List Bullet")
        if ppi_items:
            doc.add_paragraph(
                "인간 파일럿 대조 보정(PPI) 결과는 파일럿 표본 수가 주는 "
                "정밀도를 넘지 않습니다. 보정값은 전체 분포에만 적용했고, "
                "교차표 셀에는 적용하지 않았습니다(부록 참조).",
                style="List Bullet")
        doc.add_paragraph()

        # 6) 방법론 안내 → [부록] 방법론 상세 → [부록] 생성 조건
        _docx_methodology(doc)
        _docx_generation_appendix(doc, meta, _used_meta)
        _docx_ppi_appendix(doc, ppi_items)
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
        _add_page_footer(doc, _PRETEST_REPORT_TITLE)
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

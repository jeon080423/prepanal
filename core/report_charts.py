"""Word 보고서용 차트 렌더링 (PNG) — 결과 보고서 시각화 (이슈 #113).

보고서에 들어가는 차트 두 가지를 그린다.

    ① ``distribution_bar_png`` — 문항별 응답 분포 가로 막대(건수·비율 레이블)
    ② ``crosstab_stacked_png`` — 프로필 축(연령대)별 교차분석 100% 누적 막대

계약:
    - 차트는 호출부가 넘긴 표 값(건수·비율)만 그린다 — 새 수치를 만들지 않는다.
      그래서 같은 표와 차트의 숫자가 항상 일치한다.
    - 브랜드 톤(딥틸 #176F68 · 민트 #39BCA7 · 다크 #17242C · 뉴트럴)만 쓴다.
    - 한글 폰트는 저장소에 번들한 Pretendard(``assets/fonts`` — Regular·Bold)를
      먼저 쓰고, 없으면 시스템 폰트(Nanum·Noto Sans CJK KR·맑은 고딕)를 찾는다.
      그래서 Streamlit Cloud(리눅스)에서도 ``□□□``로 깨지지 않는다.
    - 그릴 수 없는 입력(보기 1개 이하, 행 0개, 합계 0)은 ``None``을 돌려주고
      호출부는 그림을 넣지 않는다. 예외를 던지지 않는다.
"""

from __future__ import annotations

import functools
import io
import math
import textwrap
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

# 브랜드 팔레트 (app.py 테마와 같은 값: 딥틸·민트·다크)
BRAND_TEAL = "#176F68"
BRAND_MINT = "#39BCA7"
BRAND_DARK = "#17242C"
BRAND_NEUTRAL = "#93A3A1"      # '해당 없음' 등 답하지 않은 범주
GRID_COLOR = "#DCE6E4"
AXIS_TEXT = "#5A6E6B"

# 누적 막대 범주 색 — 앞에서부터 딥틸 → 민트 → 다크 → 옅은 틸 → 그레이
CATEGORY_COLORS = (
    "#176F68", "#39BCA7", "#17242C", "#8FD3C8",
    "#6C7B80", "#C6DAD6", "#0E4A46", "#B3D9D2",
)

DPI = 200                     # 고해상도(보고서 인쇄 기준 150~200)
FIGURE_WIDTH_IN = 6.6         # A4 본문 폭(약 15.5cm)에 맞춘 그림 폭
MAX_BAR_LABEL_CHARS = 18      # 가로 막대 y축 레이블 한 줄 길이
MAX_BAR_LABEL_LINES = 2       # 가로 막대 레이블 최대 줄 수(넘으면 …)
MAX_LEGEND_LABEL_CHARS = 13   # 범례 레이블 한 줄 길이

_FONT_DIR = Path(__file__).resolve().parents[1] / "assets" / "fonts"
_BUNDLED_FONTS = ("Pretendard-Regular.ttf", "Pretendard-Bold.ttf")
_SYSTEM_FONT_KEYWORDS = ("pretendard", "nanumgothic", "nanumbarungothic",
                         "notosanscjk", "notosanskr", "malgun")
_FALLBACK_FAMILIES = ("Pretendard", "NanumGothic", "NanumBarunGothic",
                      "Noto Sans CJK KR", "Noto Sans KR", "Malgun Gothic")


# ---------------------------------------------------------------------------
# 한글 폰트
# ---------------------------------------------------------------------------
@lru_cache(maxsize=1)
def font_family() -> str:
    """차트에 쓸 한글 폰트 패밀리 이름. 찾지 못하면 기본 sans-serif.

    번들 Pretendard Regular·Bold를 모두 등록해야 굵은 글씨도 같은 패밀리로
    그려진다(정적 TTF는 굵기별로 파일이 따로다).
    """
    from matplotlib import font_manager

    manager = font_manager.fontManager
    # 번들 폰트를 바꾸면 matplotlib 폰트 캐시에 없어진 파일 경로가 남는다.
    # 그대로 두면 렌더링 때 FT2Font가 FileNotFoundError를 내므로 먼저 걷어낸다.
    manager.ttflist = [entry for entry in manager.ttflist
                       if Path(entry.fname).exists()]

    bundled = [_FONT_DIR / name for name in _BUNDLED_FONTS]
    for path in bundled:
        try:
            if path.exists():
                font_manager.fontManager.addfont(str(path))
        except Exception:        # 번들 폰트 등록 실패는 다음 후보로
            continue

    candidates: list[Path] = list(bundled)
    try:
        for path in font_manager.findSystemFonts(fontext="ttf") + \
                font_manager.findSystemFonts(fontext="otf"):
            low = Path(path).name.lower()
            if any(key in low for key in _SYSTEM_FONT_KEYWORDS):
                candidates.append(Path(path))
    except Exception:            # 폰트 탐색 실패는 치명적이지 않다
        pass

    for path in candidates:
        try:
            if not path.exists():
                continue
            font_manager.fontManager.addfont(str(path))
            name = font_manager.FontProperties(fname=str(path)).get_name()
            if name:
                return name
        except Exception:
            continue

    installed = {f.name for f in font_manager.fontManager.ttflist}
    for name in _FALLBACK_FAMILIES:
        if name in installed:
            return name
    return "sans-serif"


@contextmanager
def _rc():
    """이 차트만의 rc 설정(폰트·마이너스) — 전역 rcParams를 바꾸지 않는다."""
    import matplotlib

    family = font_family()
    with matplotlib.rc_context({"font.family": "sans-serif",
                                "font.sans-serif": [family],
                                "axes.unicode_minus": False}):
        yield


# ---------------------------------------------------------------------------
# 공통 그리기 도구
# ---------------------------------------------------------------------------
def wrap_label(text: str, width: int = MAX_BAR_LABEL_CHARS,
               max_lines: int = 3) -> str:
    """긴 보기 레이블을 줄바꿈한다 (잘리지 않게, 최대 max_lines줄)."""
    text = " ".join(str(text or "").split())
    if not text:
        return ""
    lines = textwrap.wrap(text, width=width, break_long_words=True,
                          break_on_hyphens=False) or [text]
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1][:max(1, width - 1)] + "…"
    return "\n".join(lines)


def label_lines(labels, width: int = MAX_BAR_LABEL_CHARS,
                max_lines: int = MAX_BAR_LABEL_LINES) -> int:
    """가로 막대 y축 레이블이 차지하는 총 줄 수 — 차트 높이 계산용.

    ``distribution_bar_png``와 보고서의 페이지 나눔 추정
    (``core/report_generator._chart_height_cm``)이 **같은 값**을 쓰도록
    한곳에 둔다. 두 곳의 공식이 어긋나면 차트가 납작해져 레이블이 겹치거나,
    반대로 빈 페이지가 생긴다.
    """
    total = 0
    for label in labels or []:
        text = wrap_label(label, width, max_lines)
        total += max(1, text.count("\n") + 1)
    return max(1, total)


def _hex_to_rgb(color: str) -> tuple[int, int, int]:
    color = str(color).lstrip("#")
    return tuple(int(color[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore


def _luminance(color: str) -> float:
    r, g, b = (c / 255.0 for c in _hex_to_rgb(color))
    return 0.299 * r + 0.587 * g + 0.114 * b


def _text_on(color: str) -> str:
    """막대·조각 안 글자색 — 배경이 어두우면 흰색, 밝으면 다크."""
    return "white" if _luminance(color) < 0.52 else BRAND_DARK


def _new_figure(height_in: float):
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    fig = Figure(figsize=(FIGURE_WIDTH_IN, height_in), dpi=DPI,
                 facecolor="white")
    FigureCanvasAgg(fig)
    ax = fig.add_subplot(111)
    ax.set_facecolor("white")
    return fig, ax


def _clean_axes(ax, *, x_max: float = 100.0, ticks=(0, 25, 50, 75, 100),
                tick_suffix: str = "%") -> None:
    """막대 차트 공통 축 정리 — 위·오른·왼 테두리 없이 가로 눈금만."""
    from matplotlib.ticker import FixedLocator

    ax.set_xlim(0, x_max)
    ax.xaxis.set_major_locator(FixedLocator(list(ticks)))
    ax.set_xticklabels([f"{t:{'' if tick_suffix == '' else '.0f'}}{tick_suffix}"
                        for t in ticks], fontsize=8, color=AXIS_TEXT)
    ax.grid(axis="x", color=GRID_COLOR, linewidth=0.8, linestyle=(0, (3, 3)))
    ax.set_axisbelow(True)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(GRID_COLOR)
    ax.tick_params(axis="x", length=0, pad=2)
    ax.tick_params(axis="y", length=0, pad=4)


def _save(fig) -> bytes:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=DPI, bbox_inches="tight",
                facecolor="white")
    return buf.getvalue()


def _never_raises(func):
    """차트 렌더링 예외가 보고서 생성을 막지 않게 — 실패하면 None.

    폰트·렌더러 같은 실행 환경 문제로 차트 하나가 실패해도 표만으로
    보고서를 내야 한다(모듈 계약: 예외를 던지지 않는다).
    """
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except Exception:
            return None
    return wrapper


# ---------------------------------------------------------------------------
# ① 문항별 응답 분포 — 가로 막대
# ---------------------------------------------------------------------------
@_never_raises
def distribution_bar_png(rows, *, max_pct: float | None = None) -> bytes | None:
    """문항별 응답 분포 가로 막대 차트를 PNG로 그린다.

    Args:
        rows: ``[(보기, 건수, 비율%), ...]`` — 보고서 표와 같은 순서의 같은 값.
        max_pct: x축 상한(기본 100). 비율이 100을 넘는 입력은 자동으로 늘린다.

    Returns:
        PNG bytes, 또는 그릴 수 없으면 None(보기 2개 미만·합계 0).
    """
    data = [(str(label), int(cnt), float(pct)) for label, cnt, pct in (rows or [])
            if str(label).strip()]
    if len(data) < 2:
        return None
    total = sum(cnt for _, cnt, _ in data)
    if total <= 0:
        return None
    values = [pct for _, _, pct in data]
    peak = max(values)
    x_max = 100.0
    if max_pct:
        x_max = max(x_max, float(max_pct))
    if peak > x_max:
        x_max = peak * 1.05
    ticks = tuple(t for t in (0, 25, 50, 75, 100) if t <= x_max)

    lines = label_lines([label for label, _cnt, _pct in data])
    height = max(1.4, 0.30 * lines + 0.55)
    with _rc():
        fig, ax = _new_figure(height)
        ypos = list(range(len(data)))
        colors = []
        for index, (label, _, pct) in enumerate(data):
            if label.strip() in ("해당 없음", "무응답", "(미상)"):
                colors.append(BRAND_NEUTRAL)
            elif pct == peak and values.count(peak) == 1:
                colors.append(BRAND_MINT)      # 가장 큰 보기만 민트로 강조
            else:
                colors.append(BRAND_TEAL)
        bars = ax.barh(ypos, values, color=colors, height=0.62,
                       edgecolor="white", linewidth=0.6)
        ax.set_yticks(ypos)
        ax.set_yticklabels(
            [wrap_label(label, MAX_BAR_LABEL_CHARS, MAX_BAR_LABEL_LINES)
             for label, _, _ in data],
            fontsize=8.6, color=BRAND_DARK, linespacing=1.3)
        ax.invert_yaxis()
        _clean_axes(ax, x_max=x_max, ticks=ticks)
        for bar, (_, cnt, pct) in zip(bars, data):
            text = f"{pct:.1f}% ({cnt:,}명)"
            y = bar.get_y() + bar.get_height() / 2
            if pct > x_max * 0.78:
                ax.text(pct - x_max * 0.015, y, text, va="center", ha="right",
                        fontsize=8.5, color="white")
            else:
                ax.text(pct + x_max * 0.015, y, text, va="center", ha="left",
                        fontsize=8.5, color=BRAND_DARK)
        fig.tight_layout(pad=0.35)
        return _save(fig)


# ---------------------------------------------------------------------------
# ② 교차분석 — 프로필 축별 100% 누적 가로 막대
# ---------------------------------------------------------------------------
@_never_raises
def crosstab_stacked_png(options, rows, *, dimension_label: str = "연령대"
                         ) -> bytes | None:
    """프로필 축별 교차분석을 100% 누적 가로 막대로 그린다.

    Args:
        options: 보기 목록(표의 열 순서 그대로).
        rows: ``[{"구분": 값, "n": 건수, "비율": {보기: %}}, ...]`` — 표의 행 순서.
        dimension_label: 축 이름(범례 제목에 쓴다).

    Returns:
        PNG bytes, 또는 그릴 수 없으면 None(보기 2개 미만·행 2개 미만·
        행 합계가 0).
    """
    options = [str(o) for o in (options or []) if str(o).strip()]
    data = [r for r in (rows or []) if isinstance(r, dict) and r.get("비율")]
    if len(options) < 2 or len(data) < 2:
        return None
    if sum(float(r.get("n") or 0) for r in data) <= 0:
        return None

    colors = [CATEGORY_COLORS[i % len(CATEGORY_COLORS)]
              for i in range(len(options))]
    ncol = 2 if len(options) > 4 else min(len(options), 3)
    legend_rows = math.ceil(len(options) / ncol)
    height = max(1.8, 0.42 * len(data) + 0.65 + 0.26 * legend_rows)

    with _rc():
        fig, ax = _new_figure(height)
        ypos = list(range(len(data)))
        left = [0.0] * len(data)
        for opt_index, (option, color) in enumerate(zip(options, colors)):
            shares = [float(r["비율"].get(option, 0.0)) for r in data]
            bars = ax.barh(ypos, shares, left=left, color=color, height=0.62,
                           edgecolor="white", linewidth=0.8,
                           label=wrap_label(option, MAX_LEGEND_LABEL_CHARS, 2))
            for bar, share in zip(bars, shares):
                if share >= 7.0:          # 좁은 조각은 숫자를 넣지 않는다
                    ax.text(bar.get_x() + bar.get_width() / 2,
                            bar.get_y() + bar.get_height() / 2,
                            f"{share:.1f}", va="center", ha="center",
                            fontsize=7.2, color=_text_on(color))
            left = [a + b for a, b in zip(left, shares)]

        ax.set_yticks(ypos)
        ax.set_yticklabels(
            [wrap_label(f"{r['구분']} (n={int(r.get('n') or 0):,})", 16, 2)
             for r in data],
            fontsize=8.6, color=BRAND_DARK, linespacing=1.35)
        ax.invert_yaxis()
        ax.set_ylim(len(data) - 0.5, -0.5)
        _clean_axes(ax)
        ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.13),
                  ncol=ncol, frameon=False, fontsize=8, handlelength=1.0,
                  handletextpad=0.5, columnspacing=1.4,
                  title=f"{dimension_label} 응답 비율(%)", title_fontsize=8)
        fig.tight_layout(pad=0.35)
        return _save(fig)


__all__ = [
    "BRAND_TEAL", "BRAND_MINT", "BRAND_DARK", "DPI",
    "distribution_bar_png", "crosstab_stacked_png", "font_family",
    "label_lines", "wrap_label",
]

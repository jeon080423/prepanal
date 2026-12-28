"""PPI 하이브리드 보정 코어 (2단계 — 피주임, 이슈 #138).

## 왜 이 모듈인가

프리패널(PrePanel)은 지금까지 합성 응답 분포를 벤치마크 실제 분포에 맞춰
프롬프트·가정을 깎아 왔다(11~14차). 이 방식은 맞춘 문항에서는 오차가
줄지만, 새 문항·다른 도메인으로 넓히면 과적합 위험이 크다 — 17편 칼럼에서
정리한 ACL 2026(Krsteski et al.)의 지적이 그것이다.

그래서 다음 단계는 **소표본 인간 파일럿(50~200명)으로 평균 오차(보정항)를
추정해 차감하고, 합성 분포의 규모는 그대로 쓰는** 하이브리드 구조다
(Science 2023, Angelopoulos et al., "Prediction-powered inference";
PPI++ 2023). 이 모듈은 그 계산 코어로, UI·보고서 배선과 분리해 둔다.

## 무엇을 계산하는가

1. `ppi_estimate` — 인간 파일럿 분포 + 합성 분포 → 보기별 보정항(bias),
   보정 전후 값, 표준오차, 신뢰구간, 유효 표본 크기.
2. `score_question_vulnerability` — 문항별 LLM 취약도 사전 진단 점수
   (범주 다양성·극단치·유보율·상호 배타성·평가 프레임·척도 단도·보기 수).
3. `pilot_allocation` — 취약도에 따라 인간 파일럿 표본을 문항별로 배분.
4. `assess_application_scope` — IPF 전체 마진 보정과 세부 집단 교차 분석의
   **적용선 분리** 판정(교차표에는 마진 보정을 그대로 물려주지 않는다).
   차단·주의 사유와 실제 최소 셀 크기(`min_cell_size`)를 함께 돌려준다.
5. `merge_cells` — 교차표 대안 ① 셀 병합. 인접한 소셀을 최소 기준
   (`DEFAULT_MIN_CELL_N`)까지 합쳐 묶음 표본을 확보한다.
6. `shrink_cell_estimate` / `shrink_cell_table` — 교차표 대안 ② 축소 추정
   (경험적 베이즈). 셀 비율을 `n/(n+k)` 가중치로 전체 평균 쪽에 당기고
   원시 값·축소 값·불확실성 범위를 함께 돌려준다. **이것은 셀 자체 표본을
   평활한 것이지, 전체 마진 PPI 보정을 셀로 이월한 것이 아니다.**

## 통계적 정직성 — 읽고 쓰는 사람이 반드시 알아야 할 두 가지

**(1) 짝지어진 예측이 없으면 증폭 이득을 주장할 수 없다.**
PPI의 신뢰구간은 `Var(f)/N + Var(y−f)/n`이다. 분산이 줄어드는 것은 같은
응답자에 대해 모델 예측 f와 실제 y를 **짝지어** 잔차 분산을 추정할 때다
(Science 2023의 조건). 프리패널의 합성 응답자는 파일럿 응답자와 다른
사람이므로 짝이 없다. 이때 보정식은

    θ̂ = p_합성 + λ·(p_파일럿 − p_합성)

이라는 플러그인 형태가 되고, λ=1이면 θ̂ = p_파일럿, 분산도 파일럿의
이항분산뿐이다. 즉 **정확도(편향 제거)는 얻지만 정밀도(유효 표본)는
파일럿 n을 넘지 못한다.** 이 모듈은 그 사실을 `summary.mode`와
`summary.advice`에 그대로 적는다. 짝지어진 자료(파일럿 응답자에게 모델도
돌린 경우)를 주면 `paired_residual_variance` 경로로 진짜 PPI 분산을 쓴다.

**(2) 비율의 신뢰구간은 보기별 좌표별 구간이다.**
다항 분포의 동시 구간을 정확히 구하는 대신, 보기별 이항 근사 구간을 준다
(표준 관행). 여러 보기를 동시에 보는 해석에는 `multiple="bonferroni"`로
보정한 z를 쓸 수 있다. 보기별 구간은 합이 1이 되지 않으며, 그 사실을
`summary.ci_note`에 적는다.

## 설계 원칙

- 순수 함수. LLM 호출·파일 I/O·전역 상태·난수 없음. 입력 dict를 수정하지
  않는다. 같은 입력이면 같은 결과.
- 값을 0~1 비율로 다루고, 표시용 %·%p 변환은 `estimate_table`과
  `format_*` 함수에서만 한다(단위 혼동 방지). 요약 지표 이름에 `_pp`가
  붙으면 퍼센트포인트다.
- 판정 임계값은 **벤치마크 수치가 아니라 구조적 가정에서 정한 시작값**이다
  (예: 파일럿 권장 규모 50~200명, 셀 최소 30명). 측정이 쌓이면 조정한다.
  `tests/forbidden_tokens.txt` 가드가 지켜야 할 실제 조사 수치는 이 파일에
  넣지 않는다.
- 민감 문항 신호(`SENSITIVITY_KEYWORDS`·`EXPERIENCE_MARKERS`)도 특정 조사나
  기관의 고유명사가 아니라, 설문 문항에 흔히 쓰는 **일반 낱말**만 둔다
  (청탁·금품·향응 같은 사회적 바람직성 편향 유발어). 그래야 도메인을 넓혀도
  같은 신호가 쓰인다.
- 실패는 조용히 넘기지 않는다. 계산할 수 없는 입력은 `ValueError`로
  알리고, 계산은 되지만 해석에 주의가 필요한 경우는 `warnings`에 남긴다.

## 쓰는 법 (3단계 보고서·UI 배선 담당자용)

    from core.ppi_calibration import (parse_distribution, ppi_estimate,
                                      score_question_vulnerability,
                                      pilot_allocation, assess_application_scope,
                                      estimate_table, format_estimate_summary)

    human = parse_distribution("pilot.csv")          # 또는 dict·JSON·표
    synth = parse_distribution({"보기A": 0.42, "보기B": 0.58}, n=300)
    est = ppi_estimate(human, synth, n_synthetic=300, question_id="Q1")
    rows = estimate_table(est)                        # 보고서 표 행
    text = format_estimate_summary(est)               # 화면 요약 문단
    scope = assess_application_scope(est, cell_sizes={"연령대": {...}})

파일럿이 아직 없으면 `score_question_vulnerability`로 취약도만 매기고,
`pilot_allocation`으로 어느 문항에 몇 명을 배분할지 정한다.

## 참고

- Angelopoulos, Bates, Fannjiang, Jordan, Zrnic (2023), Science 382:669–674.
- Angelopoulos et al. (2023), PPI++ (λ 최적화 — `adaptive_lambda` 참고).
- Wei, Zhu (2026): 전체 평균의 증폭 이득은 안정적이나 집단 간 격차(교차표)는
  불안정 → `assess_application_scope`의 분리 규칙 근거.
- Ye, Yoganarasimhan (2026), Huang et al. (ICML 2025): LLM이 약한 문항을
  사전에 골라 인간 표본을 우선 배분 → `score_question_vulnerability`.
"""

from __future__ import annotations

import csv
import io
import json
import math
from dataclasses import dataclass, field
from statistics import NormalDist
from typing import Any, Iterable, Mapping, Sequence

from .question_types import get_question_type
from .reserve_cap import (is_composite_label, is_nonopinion_substantive_option,
                          is_reserve_option)

# ---------------------------------------------------------------------------
# 상수 — 모두 "시작값"이다. 측정이 쌓이면 조정한다.
# ---------------------------------------------------------------------------
DEFAULT_CI_LEVEL = 0.95

# 파일럿 배분 시작값: 문항당 최소 10명(분포를 말할 수 있는 하한), 최대 60명.
DEFAULT_PILOT_TOTAL = 100
DEFAULT_PILOT_MIN_PER_QUESTION = 10
DEFAULT_PILOT_MAX_PER_QUESTION = 60
DEFAULT_PILOT_FLOOR_WEIGHT = 0.15

# 취약도 등급 경계 (0~100)
LEVEL_THRESHOLDS = ((70.0, "매우 높음"), (50.0, "높음"), (30.0, "보통"))
LEVEL_NAMES_KO = {"ok": "적용 가능", "caution": "주의",
                  "blocked": "적용 불가", "unknown": "미판정"}

# 교차 분석 적용선 시작값
DEFAULT_MIN_CELL_N = 30        # 이보다 작은 셀은 비율을 말하지 않는다
DEFAULT_WARN_CELL_N = 15       # 이보다 작으면 셀 값을 감춘다
DEFAULT_MAX_MARGIN_HALF_CI_PP = 5.0   # 전체 마진 CI 반폭 허용치(%p)
DEFAULT_MIN_EFFECTIVE_N = 50.0        # 보정 추정의 최소 유효 표본
BLOCK_EFFECTIVE_N = 30.0              # 이 아래면 보정 자체를 쓰지 않는다
BLOCK_HALF_CI_PP = 15.0

# 유보·극단 판정에 쓰는 문구 (구조 신호 전용, 수치 아님)
_POSITIVE_MARKERS = ("잘하고", "잘한다", "잘함", "찬성", "긍정")
_NEGATIVE_MARKERS = ("잘못하고", "잘못한다", "잘못함", "반대", "부정")
_EXTREME_MARKERS = ("매우", "전혀", "아주", "극히", "완전히")
# 척도 단계에서만 붙는 앞·뒤 글자 (상호 배타성 판정에서 무시)
_SCALE_AFFIXES = ("불", "비", "미", "다소", "약간", "그저", "별로")

# 민감 문항 신호 — 사회적 바람직성 편향(SDB)을 부르는 **일반 낱말**.
# 특정 조사·기관의 고유명사가 아니라, 청렴·감사·민원 같은 설문에 흔히 쓰는
# 어휘만 둔다. 문항 텍스트에서 이 낱말이 걸리면 '민감 문항' 신호가 켜진다.
SENSITIVITY_KEYWORDS = (
    "청탁", "금품", "향응", "부패", "부당", "갑질", "특혜", "소극",
    "비리", "뇌물", "징계", "신고",
)
# 경험형 문항을 알아보는 표현 — "경험이 있다", "받은 적이 있다" 같은 서술.
EXPERIENCE_MARKERS = (
    "경험", "적이 있", "적은 있", "요구받", "받은 적",
)

# ---------------------------------------------------------------------------
# 외부 사실·인물 의존 / 규범 우선순위 / 과거 회차 변동성 신호 (2026-12-29)
#
# 686호 보강실험 ①에서 기존 신호(범주 다양성·유보율·평가 프레임 등)가 실패 문항
# 세 개(Q3 후보 적합·Q4 후보 적합·Q6 정책 우선점)를 모두 9.9점(낮음)으로 놓쳤다.
# 셋 다 "3지 선택·균형 분포"라 기존 구조 신호가 0에 가까웠고, 정작 오차를 만든
# 요인은 (a) 조사 시점의 외부 사실·인물(후보 지명·적합도), (b) 평가쌍이 없는
# 규범적 우선순위 선택, (c) 과거 회차 대비 분포 이동이었다.
#
# 신호는 모두 **고정 표지가 하나도 걸리지 않으면 만들지 않는다(None)** — 그래서
# 일반 정치 축(대통령 직무·정당 지지·정책 찬반)과 기존 문항 점수는 한 점도 바뀌지
# 않는다(기존 '민감 문항' 신호와 같은 불변 원칙).
#
# 가중치 설계 근거(시작값):
#   - 사실·인물 의존 0.18 — 686호 실패 문항의 가장 큰 원인(후보자 평가). 세 문항 중
#     두 문항에 켜지고, 켜진 문항은 '매우 높음' 구간으로 올라가 파일럿 우선 배분된다.
#   - 규범 우선순위 0.18 — 정책 우선점처럼 사실을 줘도 움직이지 않는 선택형.
#   - 과거 회차 변동성 0.14 — 옵션 입력(historical_volatility/trend_delta). 직전 회차
#     값 고정(anchoring)으로 오차가 커진 문항(도메인 RAG ② Q1 +5.1%p)을 잡는다.
#   세 가중치 모두 기존 신호의 합(약 1.20)과 비슷한 비중으로 두되, 신호가 켜진
#   문항에서만 가중치 합에 들어가 정규화된다(noisy-OR).
# ---------------------------------------------------------------------------

# 외부 사실·인물 의존 — 인물·후보·임명·적합도 평가를 묻는 문항의 **고정 표지**.
# 고유명사·특정 조사 수치가 아니라 일반 명사만 둔다.
FACT_ACTOR_STRONG_MARKERS = (
    "후보", "지명", "임명", "인선", "인사청문", "청문회", "적합",
)
# 직책 표지 — 강한 표지가 하나 이상 있을 때만 점수를 보강한다(단독으로는 켜지지 않는다:
# '대법원장'·'국무총리' 같은 일반 정치·사건 평가 문항에 새어 들어가지 않게).
FACT_ACTOR_ROLE_MARKERS = (
    "장관", "차관", "국무총리", "원장", "위원장", "대사", "의원",
)
# 규범적 우선순위·트레이드오프 — "무엇을 우선시" "어느 쪽에 더 중점" 같은 선택형.
# 평가쌍(긍정↔부정)이 이미 있는 문항은 '평가 프레임' 신호가 맡으므로 건드리지 않는다.
NORMATIVE_PRIORITY_MARKERS = (
    "우선시", "우선순위", "우선점", "무엇을 우선", "우선해야", "더 우선",
    "정책 우선", "중점을 두", "더 중점", "무엇이 더 중요", "더 중요하",
    "먼저 해야", "먼저 해결", "무엇을 먼저", "어느 쪽을 더", "어느 쪽에 더",
)
# 과거 회차 변동성 — 비율 스케일 포화점(0.10 = 10%p 이동).
VOLATILITY_SATURATION = 0.10
TREND_DELTA_FREE_PP = 0.02          # |추세 변화| 2%p 이하는 0점
TREND_DELTA_SATURATION = 0.10       # 10%p에서 포화


# 축소 추정(경험적 베이즈) 시작값 — k가 클수록 작은 셀이 전체 평균 쪽으로
# 더 당겨진다. 셀 표본이 k명일 때 원시 값과 전체 평균의 중간이 된다.
DEFAULT_SHRINK_K = 30.0

# 보기 라벨 매칭에서 무시하는 접미사·공백 변형
_LABEL_SPACES = (" ", "\u00a0", "\t")

# 분포 표에서 보기·빈도 열 이름 후보
_OPTION_KEY_HINTS = ("보기", "option", "answer", "label", "응답", "범주", "항목")
_COUNT_KEY_HINTS = ("count", "건수", "빈도", "응답자수", "n", "value")
_SHARE_KEY_HINTS = ("share", "비율", "proportion", "pct", "percent", "%")


# ---------------------------------------------------------------------------
# 0. 작은 유틸리티
# ---------------------------------------------------------------------------
def _norm_label(label: Any) -> str:
    """보기 라벨 정규화: 문자열화 + 공백 정리. 매칭 실패로 0이 되는 일을 줄인다."""
    text = str(label if label is not None else "")
    for ch in _LABEL_SPACES:
        text = text.replace(ch, " ")
    return " ".join(text.split())


def _clip(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _normal_quantile(p: float) -> float:
    """표준정규 분위수. p in (0, 1)."""
    return NormalDist().inv_cdf(p)


def _z_for(ci_level: float, n_options: int, multiple: str = "none") -> float:
    """신뢰수준 → z. multiple="bonferroni"이면 보기 수만큼 나눈다."""
    if not 0.0 < ci_level < 1.0:
        raise ValueError(f"ci_level은 0과 1 사이여야 합니다: {ci_level}")
    if multiple not in ("none", "bonferroni"):
        raise ValueError(f"알 수 없는 multiple 옵션: {multiple}")
    alpha = 1.0 - ci_level
    if multiple == "bonferroni" and n_options > 1:
        alpha = alpha / n_options
    return _normal_quantile(1.0 - alpha / 2.0)


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _resolve_lambda(lam: float | Mapping[str, float] | None,
                    options: Sequence[str]) -> dict[str, float]:
    """λ(보정 강도) 인자를 보기별 dict로 푼다."""
    if lam is None:
        return {opt: 1.0 for opt in options}
    if isinstance(lam, Mapping):
        out = {}
        for opt in options:
            try:
                value = float(lam.get(opt, 0.0))
            except (TypeError, ValueError):
                raise ValueError(f"λ 값이 숫자가 아닙니다: {opt}={lam.get(opt)!r}")
            if not 0.0 <= value <= 1.0:
                raise ValueError(f"λ는 0~1 사이여야 합니다: {opt}={value}")
            out[opt] = value
        return out
    value = float(lam)
    if not 0.0 <= value <= 1.0:
        raise ValueError(f"λ는 0~1 사이여야 합니다: {value}")
    return {opt: value for opt in options}


# ---------------------------------------------------------------------------
# 1. 분포 입력 해석 — dict / JSON / CSV / 표(행 목록)
# ---------------------------------------------------------------------------
@dataclass
class Distribution:
    """한 문항의 응답 분포.

    Attributes:
        shares: 정규화된 비율(합 1). 보기 순서를 보존한다.
        n: 표본 수. 비율만 주어져 표본 수를 모르면 None.
        kind: 입력이 건수였는지("counts") 비율이었는지("shares").
        source: 입력 형식 설명(오류 추적용).
        warnings: 해석 과정에서 남긴 주의(중복 라벨 병합, 재정규화 등).
    """

    shares: dict[str, float]
    n: float | None = None
    kind: str = "shares"
    source: str = "mapping"
    warnings: list[str] = field(default_factory=list)

    @property
    def options(self) -> list[str]:
        return list(self.shares)

    def counts(self) -> dict[str, float]:
        """표본 수를 알 때 건수로 되돌린다(모르면 ValueError)."""
        if self.n is None:
            raise ValueError("표본 수(n)를 모르는 분포는 건수로 바꿀 수 없습니다.")
        return {opt: share * self.n for opt, share in self.shares.items()}


def _parse_scalar(value: Any) -> tuple[float, bool]:
    """셀 값 → (숫자, 퍼센트 표기였는지)."""
    if isinstance(value, bool):
        raise ValueError(f"숫자가 아닙니다: {value!r}")
    if isinstance(value, (int, float)):
        return float(value), False
    text = str(value).strip().replace(",", "").replace(" ", "")
    if not text:
        raise ValueError("빈 값은 숫자로 읽을 수 없습니다.")
    is_percent = text.endswith("%")
    if is_percent:
        text = text[:-1]
    try:
        return float(text), is_percent
    except ValueError:
        raise ValueError(f"숫자가 아닙니다: {value!r}")


def _pick_key(keys: Iterable[str], hints: Sequence[str]) -> str | None:
    """열 이름 후보에 가장 먼저 걸리는 키. 대소문자 무시·부분 일치."""
    lowered = {str(k).strip().lower(): k for k in keys}
    for hint in hints:
        h = hint.lower()
        for low, original in lowered.items():
            if low == h:
                return original
        for low, original in lowered.items():
            if h in low:
                return original
    return None


def _mapping_from_rows(rows: Sequence[Sequence[Any]]) -> tuple[dict[str, Any], str | None]:
    """CSV·표(행 목록) → ({보기: 값}, 열 힌트). 헤더 유무·열 위치를 스스로 판단한다.

    반환하는 힌트는 값 열이 비율 열이었는지("shares") 건수 열이었는지
    ("counts")를 알린다. 헤더가 없으면 None.
    """
    cleaned = [list(r) for r in rows if any(str(cell).strip() for cell in r)]
    if not cleaned:
        raise ValueError("분포 표가 비었습니다.")
    header = cleaned[0]
    body = cleaned[1:]

    # 헤더 판정: 첫 행의 값 칸이 숫자로 읽히지 않으면 헤더로 본다.
    header_ok = False
    if len(header) >= 2:
        try:
            _parse_scalar(header[-1])
        except ValueError:
            header_ok = True

    if header_ok and body:
        option_key = _pick_key(header, _OPTION_KEY_HINTS) or header[0]
        count_key = _pick_key(header, _COUNT_KEY_HINTS)
        share_key = _pick_key(header, _SHARE_KEY_HINTS)
        # 비율 열이 명시되면 그 열을, 아니면 빈도 열을, 둘 다 없으면 마지막 열.
        value_key = share_key or count_key or header[-1]
        hint = "shares" if share_key and value_key == share_key else (
            "counts" if count_key else None)
        index_of = {key: i for i, key in enumerate(header)}
        oi = index_of.get(option_key, 0)
        vi = index_of.get(value_key, len(header) - 1)
        out: dict[str, Any] = {}
        for row in body:
            if len(row) <= max(oi, vi):
                continue
            label = _norm_label(row[oi])
            if not label:
                continue
            out[label] = row[vi]
        return out, hint

    # 헤더 없음: 첫 열 = 보기, 마지막 열 = 값
    out = {}
    for row in cleaned:
        if len(row) < 2:
            raise ValueError("표의 각 행은 '보기, 값' 두 칸 이상이어야 합니다.")
        label = _norm_label(row[0])
        if label:
            out[label] = row[-1]
    return out, None


def _mapping_from_source(source: Any) -> tuple[dict[str, Any], str, str | None]:
    """입력 → ({보기: 원시 값}, source 설명, 열 힌트)."""
    if isinstance(source, Distribution):
        return dict(source.shares), "distribution", None
    if isinstance(source, bytes):
        for enc in ("utf-8-sig", "cp949", "utf-8"):
            try:
                source = source.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ValueError("분포 입력의 인코딩을 알 수 없습니다(utf-8/cp949 시도).")
    if isinstance(source, str):
        text = source.strip()
        if not text:
            raise ValueError("분포 입력이 비었습니다.")
        if text[0] in "{[":
            try:
                source = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ValueError(f"JSON을 읽지 못했습니다: {exc}") from exc
            return _mapping_from_source(source)
        # CSV/TSV
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=",\t;|")
        except csv.Error:
            dialect = csv.excel
        rows = list(csv.reader(io.StringIO(text), dialect))
        mapping, hint = _mapping_from_rows(rows)
        return mapping, "csv", hint
    if isinstance(source, Mapping):
        # {"options": [...], "counts": [...]} 형태를 함께 받는다.
        if "options" in source or "보기" in source:
            keys = source.get("options", source.get("보기"))
            values = None
            hint: str | None = None
            for candidate in ("counts", "shares", "values", "건수", "비율"):
                if candidate in source:
                    values = source[candidate]
                    hint = "shares" if candidate in ("shares", "비율") else "counts"
                    break
            if values is not None and keys is not None:
                if isinstance(keys, Mapping):  # {보기: 값} 형태였으면 그대로
                    return dict(keys), "mapping", hint
                keys = list(keys)
                values = list(values)
                if len(keys) != len(values):
                    raise ValueError("options와 counts의 길이가 다릅니다.")
                return {str(k): v for k, v in zip(keys, values)}, "mapping", hint
        return dict(source), "mapping", None
    if isinstance(source, (list, tuple)):
        if not source:
            raise ValueError("분포 입력이 비었습니다.")
        first = source[0]
        if isinstance(first, Mapping):
            rows = []
            keys = list(first.keys())
            option_key = _pick_key(keys, _OPTION_KEY_HINTS) or keys[0]
            count_key = _pick_key(keys, _COUNT_KEY_HINTS)
            share_key = _pick_key(keys, _SHARE_KEY_HINTS)
            value_key = share_key or count_key or keys[-1]
            hint = "shares" if share_key and value_key == share_key else (
                "counts" if count_key else None)
            out = {}
            for row in source:
                label = _norm_label(row.get(option_key))
                if label:
                    out[label] = row.get(value_key)
            return out, "rows", hint
        if isinstance(first, (list, tuple)):
            mapping, hint = _mapping_from_rows([list(r) for r in source])
            return mapping, "rows", hint
    raise ValueError(f"분포 입력 형식을 알 수 없습니다: {type(source).__name__}")


def parse_distribution(source: Any, *, n: float | None = None,
                       drop_labels: Sequence[str] = (),
                       label: str = "") -> Distribution:
    """인간 파일럿/합성 분포 입력을 `Distribution`으로 해석한다.

    받는 형식:
        - dict: ``{"잘하고 있다": 12, "잘못하고 있다": 30, ...}``
        - dict(묶음): ``{"options": [...], "counts": [...]}``
        - JSON 문자열: 위 dict 형태
        - CSV/TSV 문자열: ``보기,건수`` 또는 ``보기,비율(%)`` (헤더 유무 모두)
        - 표(행 목록): ``[{"보기": "A", "건수": 12}, ...]`` 또는 ``[("A", 12), ...]``
        - 이미 만든 `Distribution`

    Args:
        source: 위 형식 중 하나.
        n: 비율 입력일 때 표본 수. 건수 입력이면 무시하고 합계를 쓴다.
        drop_labels: 분포에서 빼고 남은 보기로 재정규화할 라벨(예: '무응답').
        label: 경고 문구에 붙일 이름(문항 id 등).

    Returns:
        `Distribution`. 비율 입력에 n이 없으면 `n=None`.

    Raises:
        ValueError: 숫자로 읽을 수 없는 값, 빈 입력, 합이 0인 입력.
    """
    if isinstance(source, Distribution):
        raw = dict(source.shares)
        kind = source.kind
        inferred_n = source.n if n is None else float(n)
        source_kind = source.source
        warnings = list(source.warnings)
    else:
        raw_map, source_kind, hint = _mapping_from_source(source)
        warnings: list[str] = []
        percent_seen = False
        numeric: dict[str, float] = {}
        for key, value in raw_map.items():
            if value is None or (isinstance(value, str) and not value.strip()):
                warnings.append(f"빈 값 보기 제외: {key!r}")
                continue
            number, is_percent = _parse_scalar(value)
            percent_seen = percent_seen or is_percent
            numeric[_norm_label(key)] = numeric.get(_norm_label(key), 0.0) + number
        if len(numeric) < len(raw_map):
            warnings.append("라벨이 정규화 후 겹쳐 합산한 보기가 있습니다.")
        raw = numeric
        total = math.fsum(raw.values())
        if total <= 0:
            raise ValueError(f"{label or '분포'}의 값 합이 0입니다.")
        # 비율 열로 명시된 표(예: 헤더 '비율(%)')는 0~100 표기를 0~1로 내린다.
        if hint == "shares" and not percent_seen and total > 1.5:
            raw = {opt: value / 100.0 for opt, value in raw.items()}
            total = math.fsum(raw.values())
            percent_seen = True
        shares_like = (percent_seen or hint == "shares" or
                       (all(v <= 1.0 + 1e-9 for v in raw.values())
                        and abs(total - 1.0) <= 0.02))
        if shares_like:
            kind = "shares"
            inferred_n = float(n) if n is not None else None
        else:
            kind = "counts"
            inferred_n = float(n) if n is not None else total

    # drop_labels 처리 (비율 기준으로 빼고 재정규화)
    total = math.fsum(raw.values())
    if total <= 0:
        raise ValueError(f"{label or '분포'}의 값 합이 0입니다.")
    shares = {opt: value / total for opt, value in raw.items()}
    if drop_labels:
        dropped = [opt for opt in shares
                   if any(_norm_label(opt) == _norm_label(d) for d in drop_labels)]
        if dropped:
            shares = {opt: v for opt, v in shares.items() if opt not in dropped}
            if not shares:
                raise ValueError("drop_labels를 빼면 남는 보기가 없습니다.")
            keep = math.fsum(shares.values())
            shares = {opt: v / keep for opt, v in shares.items()}
            warnings.append(f"제외한 보기: {', '.join(dropped)} (남은 보기로 재정규화)")

    if kind == "shares":
        total = math.fsum(shares.values())
        if abs(total - 1.0) > 1e-6:
            warnings.append(f"비율 합이 {total:.4f}라 정규화했습니다.")
        shares = {opt: v / total for opt, v in shares.items()}
        if inferred_n is None:
            warnings.append("표본 수(n)가 없어 신뢰구간을 계산할 수 없습니다.")
    elif inferred_n and abs(inferred_n - total) > 1e-9:
        # 건수 합과 n이 다르면 알린다 — 비율은 건수 합 기준이다.
        warnings.append(
            f"건수 합({total:g})과 n({inferred_n:g})이 다릅니다 — 건수 합 기준 비율을 씁니다.")

    return Distribution(shares=shares, n=inferred_n, kind=kind,
                        source=source_kind, warnings=warnings)


def _align(dist_a: Distribution | None, dist_b: Distribution | None,
           options: Sequence[str] | None) -> list[str]:
    """두 분포를 같은 보기 축에 맞춘다. options가 없으면 합집합(순서 보존)."""
    if options is not None:
        seen = []
        for opt in options:
            norm = _norm_label(opt)
            if norm and norm not in seen:
                seen.append(norm)
        return seen
    ordered: list[str] = []
    for dist in (dist_a, dist_b):
        if dist is None:
            continue
        for opt in dist.options:
            if opt not in ordered:
                ordered.append(opt)
    return ordered


# ---------------------------------------------------------------------------
# 2. PPI 보정 추정
# ---------------------------------------------------------------------------
def adaptive_lambda(bias: float, se: float) -> float:
    """보정항이 유의하지 않으면 보정을 줄이는 적응 강도 (0~1).

    `λ = max(0, 1 − (se/|bias|)²)`. |bias| = 2·se이면 0.75, |bias| = se이면 0.
    양의 제임스–스타인 축소와 같은 형태의 휴리스틱이다 — 표본이 작아
    보정항이 잡음일 때 합성 분포를 그대로 두게 한다. 유의성 판정이 아니라
    "보정을 얼마나 믿을지"의 연속 가중치다.

    Args:
        bias: 보정항(비율). 0이면 0을 돌려준다.
        se: 보정항 차이의 표준오차(비율).
    """
    if se <= 0:
        return 1.0
    if bias == 0:
        return 0.0
    return _clip(1.0 - (se / abs(bias)) ** 2)


def residual_variance_from_pairs(pairs: Sequence[Sequence[Any]],
                                 options: Sequence[str]) -> dict[str, float]:
    """짝지어진 (인간 응답, 모델 응답) → 보기별 잔차 분산.

    PPI의 정밀도 이득은 이 잔차 분산에서 나온다. 파일럿 응답자에게 같은
    문항을 모델(합성)에게도 물어 짝을 만들 수 있을 때만 쓸 수 있다.

    Args:
        pairs: ``[(인간_보기, 합성_보기), ...]``. 라벨은 `options`로 정규화된다.
        options: 보기 목록.

    Returns:
        ``{보기: Var(1[y=보기] − 1[f=보기])}``. 보기별 이항 잔차의 분산이다.

    Raises:
        ValueError: 짝이 비었거나 보기에 없는 라벨이 있을 때.
    """
    opts = [_norm_label(o) for o in options]
    if not opts:
        raise ValueError("보기 목록이 비었습니다.")
    rows = []
    for pair in pairs:
        if len(pair) != 2:
            raise ValueError("pairs의 각 항목은 (인간 응답, 합성 응답) 두 값이어야 합니다.")
        y, f = _norm_label(pair[0]), _norm_label(pair[1])
        if y not in opts:
            raise ValueError(f"인간 응답이 보기에 없습니다: {y!r}")
        if f not in opts:
            raise ValueError(f"합성 응답이 보기에 없습니다: {f!r}")
        rows.append((y, f))
    if not rows:
        raise ValueError("짝지어진 자료가 비었습니다.")
    n = len(rows)
    out: dict[str, float] = {}
    for opt in opts:
        diffs = [float((1 if y == opt else 0) - (1 if f == opt else 0))
                 for y, f in rows]
        mu = sum(diffs) / n
        out[opt] = sum((d - mu) ** 2 for d in diffs) / max(n - 1, 1)
    return out


def ppi_estimate(human: Any, synthetic: Any, *,
                 options: Sequence[str] | None = None,
                 n_human: float | None = None,
                 n_synthetic: float | None = None,
                 lam: float | Mapping[str, float] | None = 1.0,
                 paired_residual_variance: Mapping[str, float] | None = None,
                 ci_level: float = DEFAULT_CI_LEVEL,
                 multiple: str = "none",
                 question_id: str | None = None,
                 drop_labels: Sequence[str] = (),
                 ) -> dict:
    """인간 파일럿 + 합성 분포 → 보정항·보정 후 분포·신뢰구간·유효 표본.

    보기별 계산:

        bias      = p_파일럿 − p_합성                      (보정항)
        θ̂         = p_합성 + λ·bias                        (보정 후)
        se²       = λ²·Var(p_파일럿)/n_h + (1−λ)²·Var(p_합성)/n_s   (짝 없음)
                    Var(p_합성)/n_s + λ²·Var(잔차)/n_h              (짝 있음)

    짝이 없을 때 λ=1이면 θ̂ = p_파일럿이고 se는 파일럿 이항분산뿐이다 —
    정확도는 얻지만 정밀도 이득은 없다(모듈 첫머리 참고). 짝이 있으면
    잔차 분산으로 진짜 PPI 구간을 쓴다.

    Args:
        human: 인간 파일럿 분포(`parse_distribution` 입력 형식).
        synthetic: 합성 응답 분포(같은 형식).
        options: 보기 순서·전체 목록. 없으면 두 분포의 합집합.
        n_human: 인간 표본 수. 비율 입력일 때 필요하다.
        n_synthetic: 합성 표본 수. 없으면 합성 쪽 표집분산을 0으로 본다.
        lam: 보정 강도 0~1(스칼라 또는 보기별 dict). 기본 1.0(완전 보정).
        paired_residual_variance: 보기별 잔차 분산. 주면 짝 있는 PPI 경로.
        ci_level: 신뢰수준. 기본 0.95.
        multiple: "none" 또는 "bonferroni"(보기 수만큼 나눈 z).
        question_id: 결과에 남길 문항 id.
        drop_labels: 분포에서 제외할 보기(예: '무응답').

    Returns:
        dict. 주요 키:
            - `options`: 보기 순서
            - `rows`: 보기별 계산 결과(비율 단위, 아래 항목 포함)
              `synthetic`·`human`·`bias`·`corrected`·`se`·`ci_low`·`ci_high`·
              `ci_half`·`lambda`·`significant`·`n_eff`
            - `corrected`/`synthetic_only`/`human_only`/`bias`: {보기: 비율}
            - `summary`: `mae_pp`·`tvd`·`max_abs_bias_pp`·`max_abs_bias_option`·
              `max_ci_half_pp`·`mean_ci_half_pp`·`n_eff`·`mode`·`ci_note`·`advice`
              (`n_eff`는 보기별 p(1−p)/se² 의 평균비로 낸 근사 유효 표본이다)
            - `warnings`: 해석 주의 목록

    Raises:
        ValueError: 표본 수를 알 수 없거나, 보기가 비었거나, 값이 잘못된 경우.
    """
    human_dist = human if isinstance(human, Distribution) else \
        parse_distribution(human, n=n_human, drop_labels=drop_labels,
                           label=f"{question_id or ''} 인간 파일럿".strip())
    synth_dist = synthetic if isinstance(synthetic, Distribution) else \
        parse_distribution(synthetic, n=n_synthetic, drop_labels=drop_labels,
                           label=f"{question_id or ''} 합성".strip())
    if n_human is not None and human_dist.n is None:
        human_dist.n = float(n_human)
    if n_synthetic is not None and synth_dist.n is None:
        synth_dist.n = float(n_synthetic)

    n_h = human_dist.n
    if n_h is None or n_h <= 0:
        raise ValueError(
            "인간 파일럿 표본 수를 알 수 없습니다. 비율 입력이면 n_human을 주세요 "
            "(건수 입력은 합계를 씁니다).")

    opts = _align(human_dist, synth_dist, options)
    if not opts:
        raise ValueError("보기 목록이 비었습니다.")
    missing_h = [o for o in opts if o not in human_dist.shares]
    missing_s = [o for o in opts if o not in synth_dist.shares]
    if missing_h and len(missing_h) == len(opts):
        raise ValueError("인간 파일럿 분포에 보기가 하나도 겹치지 않습니다.")
    if missing_s and len(missing_s) == len(opts):
        raise ValueError("합성 분포에 보기가 하나도 겹치지 않습니다.")

    weights = _resolve_lambda(lam, opts)
    n_s = synth_dist.n
    warnings: list[str] = []
    if missing_h:
        warnings.append(f"인간 분포에 없는 보기를 0으로 두었습니다: {', '.join(missing_h)}")
    if missing_s:
        warnings.append(f"합성 분포에 없는 보기를 0으로 두었습니다: {', '.join(missing_s)}")
    if n_s is None or n_s <= 0:
        warnings.append("합성 표본 수를 몰라 합성 쪽 표집분산을 제외했습니다.")
    paired = paired_residual_variance is not None
    if paired:
        miss = [o for o in opts if _norm_label(o) not in
                {_norm_label(k) for k in paired_residual_variance}]
        if miss:
            raise ValueError(f"짝 잔차 분산에 없는 보기: {', '.join(miss)}")
        rv = {_norm_label(k): float(v) for k, v in paired_residual_variance.items()}
    else:
        rv = {}

    z = _z_for(ci_level, len(opts), multiple)

    rows = []
    drift = 0.0
    for opt in opts:
        p_h = float(human_dist.shares.get(opt, 0.0))
        p_s = float(synth_dist.shares.get(opt, 0.0))
        bias = p_h - p_s
        lam_k = weights[opt]
        corrected = p_s + lam_k * bias
        drift += corrected - p_s

        var_h = p_h * (1.0 - p_h)
        var_s = p_s * (1.0 - p_s)
        # 보정항 자체의 표준오차 (두 분포의 차)
        se_diff_sq = var_h / n_h
        if n_s:
            se_diff_sq += var_s / n_s
        se_diff = math.sqrt(max(se_diff_sq, 0.0))

        if paired:
            var_sq = (var_s / n_s if n_s else 0.0) + (lam_k ** 2) * rv[opt] / n_h
        else:
            var_sq = (lam_k ** 2) * var_h / n_h
            if n_s:
                var_sq += ((1.0 - lam_k) ** 2) * var_s / n_s
        se = math.sqrt(max(var_sq, 0.0))
        lo = _clip(corrected - z * se)
        hi = _clip(corrected + z * se)
        p_est = _clip(corrected)
        n_eff_k = (p_est * (1.0 - p_est) / var_sq) if var_sq > 0 else float("inf")
        rows.append({
            "option": opt,
            "synthetic": p_s,
            "human": p_h,
            "bias": bias,
            "bias_pp": bias * 100.0,
            "corrected": corrected,
            "lambda": lam_k,
            "se": se,
            "ci_low": lo,
            "ci_high": hi,
            "ci_half": (hi - lo) / 2.0,
            "ci_half_pp": (hi - lo) / 2.0 * 100.0,
            "significant": abs(bias) > z * se_diff,
            "bias_se": se_diff,
            "suggested_lambda": adaptive_lambda(bias, se_diff),
            "n_eff": n_eff_k,
        })

    # 보기별 λ가 다르면 보정 후 합이 1에서 벗어난다 → 비율로 정규화한다.
    total_est = math.fsum(r["corrected"] for r in rows)
    corrected_shares = {}
    if total_est <= 0:
        raise ValueError("보정 후 분포의 합이 0입니다.")
    normalized = abs(total_est - 1.0) > 1e-9
    for row in rows:
        corrected_shares[row["option"]] = row["corrected"] / total_est
    if normalized:
        warnings.append(
            f"보기별 보정 강도가 달라 합이 1에서 {abs(drift)*100:.2f}%p 벗어나 "
            "정규화했습니다(신뢰구간은 정규화 전 값 기준).")

    mae_pp = _mean([abs(r["bias"]) for r in rows]) * 100.0
    tvd = 0.5 * math.fsum(abs(r["bias"]) for r in rows)
    worst = max(rows, key=lambda r: abs(r["bias"])) if rows else None
    halfs = [r["ci_half_pp"] for r in rows]
    var_est = [r["corrected"] * (1.0 - r["corrected"]) for r in rows]
    mean_var = _mean([r["se"] ** 2 for r in rows])
    n_eff = (_mean(var_est) / mean_var) if mean_var > 0 else float("inf")
    n_eff_by_option = {r["option"]: r["n_eff"] for r in rows}

    mode = "paired" if paired else "bias_only"
    if paired:
        advice = ("짝지어진 예측으로 잔차 분산을 썼습니다 — 유효 표본이 파일럿보다 "
                  "커질 수 있는 구간입니다.")
    else:
        advice = ("짝지어진 예측이 없어 증폭 이득(유효 표본 증가)을 주장할 수 없습니다. "
                  "구간은 파일럿 표본의 정밀도이며, 정확도(편향 제거)만 얻습니다.")

    if n_h < BLOCK_EFFECTIVE_N:
        warnings.append(
            f"인간 파일럿이 {n_h:g}명으로 작습니다 — 보정항 추정이 불안정합니다"
            f"(권장 50~200명).")
    zero_both = [r["option"] for r in rows if r["synthetic"] == 0 and r["human"] == 0]
    if zero_both:
        warnings.append(f"두 분포 모두 0인 보기: {', '.join(zero_both)}")

    result = {
        "question_id": question_id,
        "options": opts,
        "rows": rows,
        "corrected": corrected_shares,
        "synthetic_only": {r["option"]: r["synthetic"] for r in rows},
        "human_only": {r["option"]: r["human"] for r in rows},
        "bias": {r["option"]: r["bias"] for r in rows},
        "ci_low": {r["option"]: r["ci_low"] for r in rows},
        "ci_high": {r["option"]: r["ci_high"] for r in rows},
        "n_human": n_h,
        "n_synthetic": n_s,
        "summary": {
            "mae_pp": mae_pp,
            "tvd": tvd,
            "tvd_pp": tvd * 100.0,
            "max_abs_bias_pp": abs(worst["bias"]) * 100.0 if worst else 0.0,
            "max_abs_bias_option": worst["option"] if worst else None,
            "mean_ci_half_pp": _mean(halfs),
            "max_ci_half_pp": max(halfs) if halfs else 0.0,
            "n_eff": n_eff,
            "n_eff_by_option": n_eff_by_option,
            "mode": mode,
            "ci_level": ci_level,
            "multiple": multiple,
            "lambda": (weights[opts[0]] if len(set(weights.values())) == 1 else None),
            "ci_note": ("보기별 좌표 구간이라 합이 1이 되지 않습니다. "
                        "여러 보기를 동시에 해석하려면 multiple='bonferroni'를 쓰세요."),
            "advice": advice,
        },
        "warnings": warnings,
    }
    return result


# ---------------------------------------------------------------------------
# 3. 문항별 LLM 취약도 사전 진단 · 파일럿 배분
# ---------------------------------------------------------------------------
# 신호 이름 → 가중치. 합은 1이 아니어도 되며, 사용 가능한 신호로 다시 나눈다.
VULNERABILITY_WEIGHTS = {
    "범주 다양성": 0.18,
    "유보율": 0.16,
    "극단치": 0.12,
    "상호 배타성": 0.10,
    "복합 유보 라벨": 0.10,
    "평가 프레임": 0.12,
    "척도 단계": 0.12,
    "보기 수": 0.05,
    "민감 문항": 0.15,
    "사실·인물 의존": 0.18,
    "규범 우선순위": 0.18,
    "과거 회차 변동성": 0.14,
    "실측 오차": 0.10,
}


def _choice_options(question: Mapping[str, Any]) -> list[str] | None:
    """선택형 문항의 보기 목록. 선택형이 아니면 None."""
    try:
        qtype = get_question_type(str(question.get("type") or "single"))
    except Exception:
        return None
    if not getattr(qtype, "is_choice", False):
        return None
    try:
        return [_norm_label(o) for o in qtype.options_for(question)]
    except Exception:
        raw = question.get("options")
        if isinstance(raw, (list, tuple)) and raw:
            return [_norm_label(o) for o in raw]
        return None


def _level_for(score: float) -> str:
    for threshold, name in LEVEL_THRESHOLDS:
        if score >= threshold:
            return name
    return "낮음"


def _signal(name: str, score: float, evidence: str) -> dict:
    return {"name": name, "score": _clip(score), "evidence": evidence}


def _entropy(shares: Sequence[float]) -> float:
    total = sum(shares)
    if total <= 0:
        return 0.0
    out = 0.0
    for p in shares:
        q = p / total
        if q > 0:
            out -= q * math.log(q)
    return out


def _signal_diversity(shares: Sequence[float] | None) -> dict | None:
    """범주 다양성 붕괴 — 특정 보기로 쏠리거나, 반대로 균등에 붙는 정도."""
    if not shares:
        return None
    k = len(shares)
    if k < 2:
        return _signal("범주 다양성", 1.0, "보기가 하나뿐이라 분포를 말할 수 없음")
    ent = _entropy(shares)
    h_norm = ent / math.log(k)
    max_share = max(shares)
    score = _clip((0.65 - h_norm) / 0.45)
    if k == 2 and max_share > 0.7:
        score = max(score, 0.5)
    if k >= 4 and h_norm > 0.995:
        # 균등에 정확히 붙는 분포는 모델이 보기를 구분하지 못한 신호다.
        score = max(score, 0.4)
    return _signal(
        "범주 다양성", score,
        f"정규화 엔트로피 {h_norm:.2f} (K={k}), 최대 보기 점유율 {max_share*100:.1f}%")


def _signal_extremity(options: Sequence[str],
                      shares: Sequence[float] | None,
                      qtype: str) -> dict | None:
    """극단치 — 서수 척도의 양 끝단 사용 정도가 통상 범위를 벗어나는지."""
    if len(options) < 3:
        return None
    ordinal = (qtype in ("likert", "scale") or
               any(any(m in o for m in _EXTREME_MARKERS) for o in options))
    if not ordinal:
        return None
    if not shares:
        return _signal("극단치", 0.35,
                       "서수 척도 — 분포 없이 구조만으로 중간 위험(양 끝단 사용 확인 필요)")
    ends = shares[0] + shares[-1]
    if ends < 0.10:
        score = (0.10 - ends) / 0.10
    elif ends > 0.55:
        score = (ends - 0.55) / 0.35
    else:
        score = 0.0
    return _signal("극단치", score,
                   f"양 끝단('{options[0]}'·'{options[-1]}') 합계 {ends*100:.1f}%")


def _reserve_options(options: Sequence[str]) -> list[str]:
    """유보율 계산 대상 — 순수 유보·실질 비의견·복합 유보 라벨."""
    out = []
    for opt in options:
        if is_reserve_option(opt) or is_nonopinion_substantive_option(opt):
            out.append(opt)
        elif is_composite_label(opt) and ("유보" in opt or "모르겠다" in opt):
            out.append(opt)
    return out


def _signal_undecided(options: Sequence[str],
                      shares: Sequence[float] | None) -> dict | None:
    """유보율 — 유보 보기가 있는데 합성 응답이 거의 쓰지 않거나 과하게 쓰는지."""
    reserves = _reserve_options(options)
    if not reserves:
        return None
    idx = [options.index(o) for o in reserves]
    if not shares:
        return _signal("유보율", 0.4,
                       f"유보 보기 {len(reserves)}개 — 분포 없이 구조만으로 중간 위험")
    share = sum(shares[i] for i in idx)
    if share < 0.03:
        score = (0.03 - share) / 0.03
    elif share > 0.30:
        score = min(1.0, (share - 0.30) / 0.30)
    else:
        score = 0.0
    return _signal("유보율", score,
                   f"유보 보기 합계 {share*100:.1f}% (정상 범위 3~30% 가정)")


def _strip_intensity(label: str) -> str:
    """척도 강도·방향 수식어('매우', '불', '비' 등)를 떼어 낸다.

    '매우 만족'과 '만족', '만족'과 '불만족'은 겹치는 보기가 아니라 같은
    척도의 단계다.
    """
    out = label
    for marker in _EXTREME_MARKERS + _SCALE_AFFIXES:
        out = out.replace(marker, " ")
    return " ".join(out.split())


def _is_label_conflict(short: str, long_: str) -> bool:
    """짧은 라벨이 긴 라벨 안에 '다른 선택지처럼' 박혀 있는지 판정한다.

    - 접두 관계('잘하고 있다' ⊂ '잘하고 있다(긍정)')는 겹침 위험.
    - 구분자 뒤에 붙은 성분('A / 잘 모르겠다' 안의 '잘 모르겠다')도 위험.
    - '불만족' 안의 '만족'처럼 앞 글자가 붙은 경우는 척도 단계이므로 아니다.
    """
    start = 0
    while True:
        idx = long_.find(short, start)
        if idx < 0:
            return False
        if idx == 0:
            rest = long_[len(short):]
            if _strip_intensity(rest).strip(" /·,()[]") != "":
                return True
        elif idx > 0 and long_[idx - 1] in " /·,([":
            head = _strip_intensity(long_[:idx]).strip(" /·,()[]")
            if head != "":
                return True
        start = idx + 1


def _signal_exclusivity(options: Sequence[str]) -> dict | None:
    """상호 배타성 — 중복·포함 관계·'기타' 처리."""
    if len(options) < 2:
        return None
    best, evidence = 0.0, "겹치는 보기 없음"
    norms = [_norm_label(o) for o in options]
    for i in range(len(norms)):
        for j in range(i + 1, len(norms)):
            a, b = norms[i], norms[j]
            if a == b:
                if best < 1.0:
                    best, evidence = 1.0, f"같은 라벨 중복: '{a}'"
                continue
            short, long_ = (a, b) if len(a) <= len(b) else (b, a)
            if len(short) < 2:
                continue
            if _is_label_conflict(short, long_) and best < 0.75:
                best, evidence = 0.75, f"라벨 포함 관계: '{short}' ⊂ '{long_}'"
    if any(o.startswith("기타") for o in options) and best < 0.2:
        best, evidence = 0.2, "'기타' 보기 — 주관식 결합 여부 확인 필요"
    return _signal("상호 배타성", best, evidence)


def _signal_composite(options: Sequence[str]) -> dict | None:
    """복합 유보 라벨 — 한 보기 안에 실질 선택지와 유보가 섞인 경우."""
    composites = [o for o in options if is_composite_label(o)]
    if not composites:
        return None
    with_reserve = [o for o in composites
                    if is_reserve_option(o) or "유보" in o or "모르겠다" in o]
    if with_reserve:
        return _signal("복합 유보 라벨", 0.7,
                       f"실질+유보 복합 라벨 {len(with_reserve)}개: '{with_reserve[0]}'")
    return _signal("복합 유보 라벨", 0.4,
                   f"복합 라벨 {len(composites)}개 — 유보 질량 분리 불가")


def _signal_evaluation(options: Sequence[str]) -> dict | None:
    """긍정/부정 평가 프레임 — 2점 평가형은 모델이 중도로 도피하기 쉽다."""
    pos = [o for o in options if any(m in o for m in _POSITIVE_MARKERS)]
    neg = [o for o in options if any(m in o for m in _NEGATIVE_MARKERS)]
    if not (pos and neg):
        return None
    return _signal("평가 프레임", 0.6,
                   f"긍정·부정 평가 보기쌍 ('{pos[0]}' ↔ '{neg[0]}')")


def _signal_scale(options: Sequence[str], qtype: str) -> dict | None:
    """척도 단계 수 — 단계가 많을수록 중앙값 압착 위험이 크다."""
    k = len(options)
    if qtype not in ("likert", "scale") and not any(
            any(m in o for m in _EXTREME_MARKERS) for o in options):
        return None
    if k >= 7:
        return _signal("척도 단계", 0.8, f"{k}점 척도 — 중앙값 압착 위험 높음")
    if k >= 5:
        return _signal("척도 단계", 0.55, f"{k}점 척도 — 중앙값 압착 위험")
    return _signal("척도 단계", 0.2, f"{k}점 척도")


def _signal_option_count(options: Sequence[str]) -> dict | None:
    k = len(options)
    if k >= 8:
        return _signal("보기 수", 0.9, f"보기 {k}개 — 저빈도 보기 오차가 커짐")
    if k >= 6:
        return _signal("보기 수", 0.6, f"보기 {k}개")
    if k == 2:
        return _signal("보기 수", 0.25, "이분형 — 중도 처리에 민감")
    return _signal("보기 수", 0.15, f"보기 {k}개")


def _signal_sensitivity(text: str, options: Sequence[str]) -> dict | None:
    """민감 문항 — 사회적 바람직성 편향(SDB)이 큰 문항인지.

    보기 구조만 보면 '있다/없다' 이분형 경험 문항이 가장 단순해 보여서
    취약도를 낮게 준다(범주 편차 없음 · 척도 단계 없음). 실제로는 정반대다 —
    부패·청탁 같은 민감 행위를 묻는 경험형 이분형 문항은 응답자가 바람직한
    쪽('없다')으로 몰리는 과소 보고가 가장 큰 형태다.

    두 가지 구조 신호를 본다.
        - 민감 낱말: 문항 텍스트의 `SENSITIVITY_KEYWORDS` 히트 수.
        - 경험형 표현: `EXPERIENCE_MARKERS` 히트 + 이분형 보기 구조.
    둘 다 없으면 `None`을 돌려 가중치에서 뺀다(일반 문항의 점수를 바꾸지 않는다).

    Args:
        text: 문항 텍스트.
        options: 보기 목록(이분형 여부 판정에 쓴다).

    Returns:
        `_signal` dict 또는 None. 증거 문구에 걸린 낱말을 적는다.
    """
    body = str(text or "")
    hits = [kw for kw in SENSITIVITY_KEYWORDS if kw in body]
    experience = [marker for marker in EXPERIENCE_MARKERS if marker in body]
    if not hits and not experience:
        return None
    binary = len(options) <= 2
    score = 0.0
    if hits:
        # 1개 0.30 · 2개 0.40 · 3개 0.50 · 4개 이상 0.60
        score = 0.30 + 0.10 * min(len(hits) - 1, 3)
    if experience:
        # 경험을 직접 물으면 SDB가 한 단계 더 커진다.
        score = (max(score, 0.45) + 0.10) if hits else max(score, 0.35)
        if binary:
            # '있다/없다' 경험형은 과소 보고가 가장 큰 형태.
            score += 0.20
    elif binary and hits:
        score += 0.08
    score = _clip(score, 0.0, 0.95)
    evidence = []
    if hits:
        evidence.append(f"민감 낱말 {len(hits)}개({', '.join(hits[:4])})")
    if experience:
        evidence.append(f"경험형 표현('{experience[0]}')")
    if binary:
        evidence.append("이분형 구조")
    return _signal("민감 문항", score, " · ".join(evidence))


def _signal_fact_actor(text: str, options: Sequence[str]) -> dict | None:
    """외부 사실·인물 의존 — 후보·지명·임명·적합도 평가처럼 조사 시점의 외부
    사실(인물·사건)이 분포를 좌우하는 문항인지.

    고정 표지(`FACT_ACTOR_STRONG_MARKERS`)가 하나도 없으면 None — 대통령 직무·
    정당 지지·정책 찬반 같은 일반 정치 축 문항의 점수는 바뀌지 않는다.
    직책 표지(`FACT_ACTOR_ROLE_MARKERS`)는 강한 표지가 있을 때만 가중한다.

    점수(시작값): 강한 표지 + 직책 표지 합계 1개 → 0.55 · 2개 → 0.75 · 3개 이상 → 0.90.
    """
    blob = " ".join([str(text or ""), *(str(o) for o in options or [])])
    strong = [m for m in FACT_ACTOR_STRONG_MARKERS if m in blob]
    if not strong:
        return None
    roles = [m for m in FACT_ACTOR_ROLE_MARKERS if m in blob]
    hits = len(strong) + len(roles)
    if hits >= 3:
        score = 0.90
    elif hits == 2:
        score = 0.75
    else:
        score = 0.55
    evidence = (f"인물·후보·임명 평가 표지 {len(strong)}개"
                f"({', '.join(strong[:4])})")
    if roles:
        evidence += f" + 직책 {len(roles)}개({', '.join(roles[:4])})"
    return _signal("사실·인물 의존", score, evidence)


def _signal_normative_priority(text: str, options: Sequence[str]) -> dict | None:
    """규범적 우선순위·트레이드오프 — 무엇을 우선시할지/어느 쪽에 더 중점을 둘지
    묻는 **평가쌍 없는** 선택형인지.

    보기에 긍정↔부정 평가쌍(`_POSITIVE_MARKERS`/`_NEGATIVE_MARKERS`)이 이미 있으면
    None(그 문항은 '평가 프레임' 신호가 맡는다). 우선순위 표현이 없으면 None.

    점수(시작값): 표현 1개 → 0.60 · 2개 → 0.80 · 3개 이상 → 0.85.
    """
    opts = [str(o) for o in options or []]
    pos = [o for o in opts if any(m in o for m in _POSITIVE_MARKERS)]
    neg = [o for o in opts if any(m in o for m in _NEGATIVE_MARKERS)]
    if pos and neg:
        return None
    blob = str(text or "")
    hits = [m for m in NORMATIVE_PRIORITY_MARKERS if m in blob]
    if not hits:
        return None
    if len(hits) >= 3:
        score = 0.85
    elif len(hits) == 2:
        score = 0.80
    else:
        score = 0.60
    return _signal("규범 우선순위", score,
                   f"우선순위·트레이드오프 표현 {len(hits)}개({', '.join(hits[:4])})")


def _signal_historical_volatility(historical_volatility: float | None = None,
                                  trend_delta: float | None = None) -> dict | None:
    """과거 회차/시계열 변동성 — 직전 회차 대비 분포가 얼마나 움직였는지.

    옵션 입력이다. 둘 다 없으면 None을 돌려 기존 점수와 호환된다.
        historical_volatility: 회차 간 분포 이동 크기(0~1 비율, 0.05 = 5%p).
            `VOLATILITY_SATURATION`(0.10)에서 포화.
        trend_delta: 직전 회차 대비 추세 변화(부호 포함 비율). |Δ| 2%p 이하는 0,
            10%p에서 포화.
    """
    vals: list[float] = []
    parts: list[str] = []
    if historical_volatility is not None:
        try:
            hv = float(historical_volatility)
        except (TypeError, ValueError):
            raise ValueError(f"historical_volatility가 숫자가 아닙니다: {historical_volatility!r}")
        if not math.isfinite(hv) or hv < 0:
            raise ValueError(f"historical_volatility는 0 이상이어야 합니다: {historical_volatility!r}")
        vals.append(_clip(hv / VOLATILITY_SATURATION))
        parts.append(f"회차 간 분포 이동 {hv * 100:.1f}%p")
    if trend_delta is not None:
        try:
            td = float(trend_delta)
        except (TypeError, ValueError):
            raise ValueError(f"trend_delta가 숫자가 아닙니다: {trend_delta!r}")
        if not math.isfinite(td):
            raise ValueError(f"trend_delta가 유한한 숫자가 아닙니다: {trend_delta!r}")
        vals.append(_clip((abs(td) - TREND_DELTA_FREE_PP)
                          / (TREND_DELTA_SATURATION - TREND_DELTA_FREE_PP)))
        parts.append(f"최근 추세 Δ {td * 100:+.1f}%p")
    if not vals:
        return None
    return _signal("과거 회차 변동성", max(vals), " · ".join(parts))


def score_question_vulnerability(question: Mapping[str, Any], synthetic: Any = None,
                                 *, human: Any = None,
                                 drop_labels: Sequence[str] = (),
                                 historical_volatility: float | None = None,
                                 trend_delta: float | None = None) -> dict:
    """문항 1건의 LLM 취약도를 사전 진단한다.

    파일럿을 붙이기 **전에** 어떤 문항이 위험한지 점수로 매겨, 인간 표본을
    어디에 먼저 배분할지 정하는 근거를 만든다(Ye·Yoganarasimhan 2026,
    Huang et al. ICML 2025).

    신호(0~1)는 문항 구조만으로 계산되는 것과 합성 분포가 있어야 하는 것으로
    나뉜다. 사용할 수 없는 신호는 0점이 아니라 **가중치에서 제외**한다 —
    자료가 없다고 위험이 낮아지면 안 되기 때문이다.

    Args:
        question: 문항 dict(`id`, `text`, `type`, `options`).
        synthetic: 합성 응답 분포(선택). 없으면 구조 신호만 쓴다.
        human: 인간 파일럿 분포(선택). 주면 실측 오차 신호가 더해진다.
        drop_labels: 분포에서 제외할 보기.
        historical_volatility: 과거 회차 간 분포 이동 크기(선택, 0~1 비율).
            주어질 때만 '과거 회차 변동성' 신호가 켜진다.
        trend_delta: 직전 회차 대비 추세 변화(선택, 부호 포함 비율).
            주어질 때만 '과거 회차 변동성' 신호가 켜진다.

    Returns:
        dict: `question_id`·`text`·`score`(0~100)·`level`·`signals`(목록)·
        `used_weights`·`notes`.
    """
    qid = str(question.get("id") or "")
    text = str(question.get("text") or "")
    qtype = str(question.get("type") or "single")
    options = _choice_options(question)
    notes: list[str] = []
    if not options:
        notes.append("선택형 문항이 아니어서 분포 취약도 신호를 쓸 수 없습니다.")
        return {"question_id": qid, "text": text, "score": 0.0, "level": "낮음",
                "signals": [], "used_weights": {}, "notes": notes}

    synth_dist = None
    if synthetic is not None:
        synth_dist = synthetic if isinstance(synthetic, Distribution) else \
            parse_distribution(synthetic, drop_labels=drop_labels,
                               label=f"{qid} 합성")
    human_dist = None
    if human is not None:
        human_dist = human if isinstance(human, Distribution) else \
            parse_distribution(human, drop_labels=drop_labels, label=f"{qid} 파일럿")

    def shares_of(dist: Distribution | None) -> list[float] | None:
        if dist is None:
            return None
        return [float(dist.shares.get(opt, 0.0)) for opt in options]

    synth_shares = shares_of(synth_dist)

    signals: list[dict] = []
    for sig in (
        _signal_diversity(synth_shares),
        _signal_undecided(options, synth_shares),
        _signal_extremity(options, synth_shares, qtype),
        _signal_exclusivity(options),
        _signal_composite(options),
        _signal_evaluation(options),
        _signal_scale(options, qtype),
        _signal_option_count(options),
        _signal_sensitivity(text, options),
        _signal_fact_actor(text, options),
        _signal_normative_priority(text, options),
        _signal_historical_volatility(historical_volatility, trend_delta),
    ):
        if sig is not None:
            signals.append(sig)

    if human_dist is not None:
        human_shares = shares_of(human_dist)
        if synth_shares is None:
            notes.append("합성 분포가 없어 실측 오차 신호를 계산하지 못했습니다.")
        else:
            mae_pp = _mean([abs((h or 0.0) - (s or 0.0))
                            for h, s in zip(human_shares, synth_shares)]) * 100.0
            signals.append(_signal("실측 오차", mae_pp / 8.0,
                                   f"파일럿 대비 평균 오차 {mae_pp:.1f}%p"))
    elif synthetic is not None:
        notes.append("인간 파일럿 분포가 없어 실측 오차 신호는 빠졌습니다.")
    else:
        notes.append("합성 분포가 없어 구조 신호만으로 채점했습니다.")

    used = {s["name"]: VULNERABILITY_WEIGHTS.get(s["name"], 0.0) for s in signals}
    total_w = sum(used.values())
    if total_w <= 0:
        return {"question_id": qid, "text": text, "score": 0.0, "level": "낮음",
                "signals": signals, "used_weights": {}, "notes": notes}
    # 위험 신호는 독립 요인으로 본다(noisy-OR). 하나라도 크면 위험이 커지고,
    # 여러 신호가 함께 걸리면 더 커진다. 가중치는 신호 수만큼 지수로 환산하되,
    # 신호가 많을 때 약한 신호까지 선형으로 쌓여 과대 추정되는 것을 막으려고
    # √로 감쇠한다(경험적 시작값 — 실측이 쌓이면 조정한다).
    k = len(signals)
    risk = 1.0
    for sig in signals:
        w = used[sig["name"]] / total_w
        risk *= (1.0 - _clip(sig["score"], 0.0, 1.0)) ** math.sqrt(k * w)
    score = 100.0 * (1.0 - risk)
    for sig in signals:
        sig["weight"] = used[sig["name"]] / total_w
    return {
        "question_id": qid,
        "text": text,
        "score": score,
        "level": _level_for(score),
        "signals": signals,
        "used_weights": {k: v / total_w for k, v in used.items()},
        "notes": notes,
    }


def _largest_remainder(weights: Mapping[str, float], total: int) -> dict[str, int]:
    """가중치 비례 배분 + 최대잔여법으로 정수 합계를 정확히 맞춘다."""
    items = {k: max(0.0, float(w)) for k, w in weights.items()}
    s = sum(items.values())
    if s <= 0:
        base = {k: total // max(len(items), 1) for k in items}
    else:
        base = {k: int(math.floor(total * w / s)) for k, w in items.items()}
    gap = total - sum(base.values())
    if gap > 0 and items:
        s = s or 0.0
        if s > 0:
            order = sorted(items, key=lambda k: (total * items[k] / s) - base[k],
                           reverse=True)
        else:
            order = list(items)
        for i in range(gap):
            base[order[i % len(order)]] += 1
    return base


def pilot_allocation(questions: Sequence[Mapping[str, Any]],
                     distributions: Mapping[str, Any] | None = None,
                     human_distributions: Mapping[str, Any] | None = None,
                     *, total_n: int = DEFAULT_PILOT_TOTAL,
                     min_n: int = DEFAULT_PILOT_MIN_PER_QUESTION,
                     max_n: int = DEFAULT_PILOT_MAX_PER_QUESTION,
                     floor_weight: float = DEFAULT_PILOT_FLOOR_WEIGHT,
                     drop_labels: Sequence[str] = (),
                     historical_volatility: Mapping[str, float] | None = None,
                     trend_delta: Mapping[str, float] | None = None) -> dict:
    """문항별 취약도에 따라 인간 파일럿 표본을 배분한다.

    배분 가중치는 ``floor + (1−floor)·score/100``이다 — 취약도가 낮아도
    최소한의 표본은 받아 전체 분포를 확인할 수 있게 하고, 취약한 문항에
    더 많이 준다. 문항당 `min_n`~`max_n` 범위를 지키고, 총합은 `total_n`과
    정확히 같게 맞춘다.

    Args:
        questions: 문항 목록.
        distributions: {문항 id: 합성 분포}. 없으면 구조 신호만 쓴다.
        human_distributions: {문항 id: 인간 파일럿 분포}. 주면 실측 오차 포함.
        total_n: 배분할 전체 표본 수.
        min_n: 문항당 최소.
        max_n: 문항당 최대.
        floor_weight: 취약도와 무관한 기본 가중치(0~1).
        drop_labels: 분포에서 제외할 보기.
        historical_volatility: {문항 id: 과거 회차 간 분포 이동(0~1 비율)}(선택).
            주어지면 문항별 취약도 채점에 '과거 회차 변동성' 신호로 들어간다.
        trend_delta: {문항 id: 직전 회차 대비 추세 변화}(선택).

    Returns:
        dict: `allocation`({문항 id: 인원})·`scores`·`levels`·`weights`·
        `total_n`·`notes`.
    """
    if total_n <= 0:
        raise ValueError(f"total_n은 1 이상이어야 합니다: {total_n}")
    if min_n < 0 or max_n < min_n:
        raise ValueError(f"min_n/max_n이 잘못됐습니다: min_n={min_n}, max_n={max_n}")
    if not 0.0 <= floor_weight <= 1.0:
        raise ValueError(f"floor_weight는 0~1 사이여야 합니다: {floor_weight}")
    distributions = distributions or {}
    human_distributions = human_distributions or {}
    historical_volatility = historical_volatility or {}
    trend_delta = trend_delta or {}
    prepared = [q for q in questions or [] if isinstance(q, Mapping)]
    if not prepared:
        raise ValueError("문항 목록이 비었습니다.")

    notes: list[str] = []
    scores: dict[str, float] = {}
    levels: dict[str, str] = {}
    raw_weights: dict[str, float] = {}
    for idx, q in enumerate(prepared):
        qid = str(q.get("id") or f"_q{idx}")
        diag = score_question_vulnerability(
            q, distributions.get(qid),
            human=human_distributions.get(qid), drop_labels=drop_labels,
            historical_volatility=historical_volatility.get(qid),
            trend_delta=trend_delta.get(qid))
        scores[qid] = diag["score"]
        levels[qid] = diag["level"]
        raw_weights[qid] = floor_weight + (1.0 - floor_weight) * diag["score"] / 100.0

    k = len(raw_weights)
    eff_min = min_n
    eff_max = max_n
    if k * min_n > total_n:
        eff_min = max(1, total_n // k)
        notes.append(f"문항 {k}개에 최소 {min_n}명씩 주면 총량을 넘어 "
                     f"최소를 {eff_min}명으로 낮췄습니다.")
    if k * eff_max < total_n:
        eff_max = int(math.ceil(total_n / k))
        notes.append(f"문항 {k}개에 최대 {max_n}명으로는 총량을 다 못 써 "
                     f"최대를 {eff_max}명으로 올렸습니다.")

    # 1) 하한·상한으로 자른다
    alloc = {qid: min(eff_max, eff_min) for qid in raw_weights}
    remaining = total_n - sum(alloc.values())
    if remaining < 0:
        alloc = _largest_remainder(raw_weights, total_n)
        remaining = 0

    # 2) 남은 인원을 상한 여유가 있는 문항에 가중치 비례로 채운다
    guard = 0
    while remaining > 0 and guard < 100:
        guard += 1
        room = {qid: eff_max - alloc[qid] for qid in alloc if alloc[qid] < eff_max}
        if not room:
            break
        # 비례 배분 몫을 계산하되 상한을 넘지 않게 나눈다
        share_weights = {qid: raw_weights[qid] for qid in room}
        add = _largest_remainder(share_weights, remaining)
        moved = 0
        for qid, amount in add.items():
            take = min(amount, room[qid], remaining - moved)
            if take > 0:
                alloc[qid] += take
                moved += take
            if moved >= remaining:
                break
        if moved == 0:
            break
        remaining -= moved

    if remaining != 0:
        notes.append(f"상한 때문에 {remaining}명을 배분하지 못했습니다 "
                     f"(총 {sum(alloc.values())}명).")

    return {
        "allocation": alloc,
        "scores": scores,
        "levels": levels,
        "weights": raw_weights,
        "total_n": total_n,
        "allocated_n": sum(alloc.values()),
        "notes": notes,
    }


# ---------------------------------------------------------------------------
# 4. 적용선 분리 — 전체 마진 보정 vs 교차 분석
# ---------------------------------------------------------------------------
def _flatten_cell_sizes(cell_sizes: Any) -> list[int] | None:
    """셀 크기 입력을 평평한 정수 목록으로. 모양을 모르면 None."""
    if cell_sizes is None:
        return None
    out: list[int] = []

    def walk(value: Any) -> None:
        if isinstance(value, Mapping):
            for inner in value.values():
                walk(inner)
        elif isinstance(value, (list, tuple, set)):
            for inner in value:
                walk(inner)
        else:
            try:
                out.append(int(value))
            except (TypeError, ValueError):
                raise ValueError(f"셀 크기가 숫자가 아닙니다: {value!r}")

    walk(cell_sizes)
    return out or None


def assess_application_scope(estimate: Mapping[str, Any] | None = None, *,
                             cell_sizes: Any = None,
                             min_cell_n: int = DEFAULT_MIN_CELL_N,
                             warn_cell_n: int = DEFAULT_WARN_CELL_N,
                             max_margin_half_ci_pp: float =
                             DEFAULT_MAX_MARGIN_HALF_CI_PP,
                             min_effective_n: float = DEFAULT_MIN_EFFECTIVE_N,
                             ) -> dict:
    """전체 마진 보정과 교차 분석의 적용선을 분리 판정한다.

    근거(Wei·Zhu 2026): 전체 평균의 증폭 이득은 안정적이지만 집단 간
    격차는 들쭉날쭉하다. 그래서 **IPF 전체 마진 보정은 전체 분포에만**
    적용하고, 교차표 셀에는 (a) 셀 표본이 충분해도 같은 보정을 물려주지
    않고, (b) 셀이 작으면 값을 아예 감춘다.

    Args:
        estimate: `ppi_estimate` 결과. 없으면 보정을 쓸 수 없다고 판정한다.
        cell_sizes: 교차표 셀 크기. dict/목록 어느 모양이든 숫자만 모은다.
        min_cell_n: 이보다 작은 셀은 비율을 말하지 않는다.
        warn_cell_n: 이보다 작으면 셀 값을 감춘다.
        max_margin_half_ci_pp: 전체 마진 CI 반폭 허용치(%p).
        min_effective_n: 보정 추정의 최소 유효 표본.

    Returns:
        dict: `margin`·`crosstab` 각각 `level`("ok"/"caution"/"blocked"/
        "unknown")과 `reasons`, 그리고 `flags`(기계 판독용)와
        `recommendation`(보고서 문구). `crosstab`에는 관측된 가장 작은 셀
        (`min_cell_size`)과 두 기준(`min_cell_threshold`·`warn_cell_threshold`)이
        함께 실려 차단 사유를 숫자로 적을 수 있다. 적용 가능한 대안은
        `alternatives`(`merge`·`shrinkage`)에 이름으로 남긴다.
    """
    warnings: list[str] = []
    margin_reasons: list[str] = []
    summary = (estimate or {}).get("summary") or {}
    n_eff = summary.get("n_eff")
    max_half = summary.get("max_ci_half_pp")
    mode = summary.get("mode")

    if not estimate:
        margin_level = "blocked"
        margin_reasons.append("보정 추정치가 없습니다.")
    else:
        margin_level = "ok"
        if n_eff is not None and n_eff < BLOCK_EFFECTIVE_N:
            margin_level = "blocked"
            margin_reasons.append(
                f"유효 표본이 {n_eff:.0f}명으로 너무 작습니다(하한 {BLOCK_EFFECTIVE_N:.0f}).")
        elif n_eff is not None and n_eff < min_effective_n:
            margin_level = "caution"
            margin_reasons.append(
                f"유효 표본 {n_eff:.0f}명 — 권장 {min_effective_n:.0f}명 미만.")
        if max_half is not None:
            if max_half > BLOCK_HALF_CI_PP:
                margin_level = "blocked"
                margin_reasons.append(
                    f"보기 최대 CI 반폭이 {max_half:.1f}%p로 너무 넓습니다"
                    f"(상한 {BLOCK_HALF_CI_PP:.0f}%p).")
            elif max_half > max_margin_half_ci_pp:
                if margin_level == "ok":
                    margin_level = "caution"
                margin_reasons.append(
                    f"보기 최대 CI 반폭 {max_half:.1f}%p — 허용 {max_margin_half_ci_pp:.1f}%p 초과.")
        if mode == "bias_only":
            if margin_level == "ok":
                margin_level = "caution"
            margin_reasons.append(
                "짝지어진 예측이 없어 증폭 이득이 확인되지 않았습니다 — 정확도만 보정됩니다.")
        if margin_level == "ok" and not margin_reasons:
            margin_reasons.append("전체 마진 보정을 적용할 수 있습니다.")

    cells = _flatten_cell_sizes(cell_sizes)
    crosstab_reasons: list[str] = []
    crosstab_info: dict[str, Any] = {
        "cells": 0, "min_cell_size": None, "min_cell_n": None,
        "min_cell_threshold": min_cell_n, "warn_cell_threshold": warn_cell_n,
        "below_min": 0, "below_warn": 0,
    }
    if cells is None:
        crosstab_level = "unknown"
        crosstab_reasons.append("교차표 셀 크기가 없어 판정하지 않았습니다.")
    else:
        smallest = min(cells)
        crosstab_info = {
            "cells": len(cells),
            # 관측된 가장 작은 셀 — 차단 사유를 보고서에 숫자로 적기 위한 값.
            "min_cell_size": smallest,
            # 호환 키(기존 이름). 새 코드는 min_cell_size를 쓴다.
            "min_cell_n": smallest,
            "min_cell_threshold": min_cell_n,
            "warn_cell_threshold": warn_cell_n,
            "below_min": sum(1 for c in cells if c < min_cell_n),
            "below_warn": sum(1 for c in cells if c < warn_cell_n),
        }
        if crosstab_info["below_warn"] > 0:
            crosstab_level = "blocked"
            crosstab_reasons.append(
                f"셀 {crosstab_info['below_warn']}개가 {warn_cell_n}명 미만"
                f"(최소 셀 {smallest}명 · 최소 기준 {min_cell_n}명)"
                " — 셀 값을 보고하지 마세요.")
        elif crosstab_info["below_min"] > 0:
            crosstab_level = "caution"
            crosstab_reasons.append(
                f"셀 {crosstab_info['below_min']}개가 최소 기준 {min_cell_n}명 미만"
                f"(최소 셀 {smallest}명) — 구간을 함께 표시하세요.")
        else:
            crosstab_level = "ok"
            crosstab_reasons.append(
                f"모든 셀이 {min_cell_n}명 이상입니다(최소 셀 {smallest}명). "
                "그래도 마진 보정은 셀에 물려주지 않습니다.")
        if n_eff is not None and n_eff < min_effective_n:
            if crosstab_level == "ok":
                crosstab_level = "caution"
            crosstab_reasons.append(
                f"보정 추정의 유효 표본이 {n_eff:.0f}명 — 셀 비교에는 부족합니다.")
        if crosstab_level in ("blocked", "caution"):
            crosstab_reasons.append(
                "대안: ① 인접·유사 셀을 병합해(merge_cells) 묶음당 최소 기준을 "
                "확보하거나 ② 셀 자체 표본으로 축소 추정(shrink_cell_estimate)하세요. "
                "전체 마진 보정은 셀로 이월하지 않습니다.")
        if mode == "bias_only":
            crosstab_reasons.append(
                "집단별 편향 차이는 확인되지 않았습니다 — 셀 간 격차 해석은 원자료 기준으로만.")

    apply_margin = margin_level in ("ok", "caution")
    if crosstab_level == "ok":
        report_mode = "raw_with_note"
    elif crosstab_level == "caution":
        report_mode = "raw_with_ci"
    elif crosstab_level == "blocked":
        report_mode = "suppress_cells"
    else:
        report_mode = "unknown"

    if margin_level == "ok":
        recommendation = ("전체 분포는 보정값을 쓰고, 교차표는 셀 크기를 확인해 "
                          "원자료로 표시하세요.")
    elif margin_level == "caution":
        recommendation = ("전체 분포는 보정값과 신뢰구간을 함께 표시하고, "
                          "교차표는 보정하지 않은 원자료로 두세요.")
    else:
        recommendation = ("보정값을 쓰지 말고 합성 원분포를 그대로 쓰세요 — "
                          "파일럿 표본을 늘린 뒤 다시 판정하세요.")
    if crosstab_level == "blocked":
        recommendation += " 셀 표본이 너무 작아 교차표 값은 감추거나 빈도만 보여주세요."

    return {
        "margin": {"level": margin_level, "reasons": margin_reasons},
        "crosstab": {"level": crosstab_level, "reasons": crosstab_reasons,
                     **crosstab_info},
        "alternatives": {
            "min_cell_n": min_cell_n,
            "warn_cell_n": warn_cell_n,
            "merge": "merge_cells(cells, min_cell_n=...) — 인접·유사 셀 병합",
            "shrinkage": ("shrink_cell_estimate(...) / shrink_cell_table(...) "
                          "— 셀 자체 표본 기반 축소 추정"),
            "inherits_margin_correction": False,
        },
        "flags": {
            "apply_ipf_margin": apply_margin,
            "apply_ipf_crosstab": False,
            "ipf_scope": "margin_only",
            "crosstab_report": report_mode,
        },
        "recommendation": recommendation,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# 4-1. 소셀 교차표 대안 — ① 셀 병합 · ② 축소 추정(경험적 베이즈)
#
# 적용선 판정이 "교차표는 보정하지 않는다"고 말한 뒤에 남는 일은, 그래도
# 교차표를 읽어야 할 때 쓸 수 있는 **정직한** 두 가지 길뿐이다.
#   - 셀을 합쳐 표본을 키우는 것(정보를 줄이고 안정을 얻는다).
#   - 셀 표본을 전체 평균 쪽으로 당기는 것(편향을 조금 받고 분산을 줄인다).
# 둘 다 **전체 마진 PPI 보정을 셀로 이월하는 것이 아니다** — 셀 자체 표본만
# 쓴다. 그 사실을 결과 dict의 `inherits_margin_correction: False`로 남긴다.
# ---------------------------------------------------------------------------
def merge_cells(cells: Any, *, min_cell_n: int = DEFAULT_MIN_CELL_N,
                order: Sequence[str] | None = None,
                groups: Mapping[str, str] | None = None) -> dict:
    """소셀을 최소 셀 크기까지 병합한다(교차표 대안 ①).

    두 가지 방식:
        - `groups`를 주면 선언한 묶음(예: 부서 6개 → 2~3그룹)을 그대로 쓴다.
          보고서에 실을 묶음이 이미 정해져 있을 때 쓴다.
        - 주지 않으면 `order`(보기 순서)에서 **인접한** 셀끼리, 가장 작은
          셀부터 이웃과 합쳐 모든 묶음이 `min_cell_n` 이상이 되게 한다.

    Args:
        cells: `{셀 라벨: 인원}`. 값은 0 이상의 숫자.
        min_cell_n: 묶음이 넘어야 하는 최소 인원(시작값 30명).
        order: 셀 순서(인접 판정 기준). 없으면 입력 순서.
        groups: `{셀 라벨: 묶음 이름}`. 주면 자동 병합 대신 이 묶음을 쓴다.

    Returns:
        dict: `groups`(묶음 목록: `label`·`cells`·`n`·`merged`·`meets_min`)·
        `ok`·`min_cell_n`·`min_cell_size`(병합 후 가장 작은 묶음)·`total_n`·
        `merged_count`·`method`("declared"/"adjacent")·`notes`.
        `inherits_margin_correction`은 항상 False다.

    Raises:
        ValueError: 셀이 비었거나, 크기가 숫자가 아니거나, 선언 묶음이
            셀을 빠뜨렸을 때.
    """
    if not cells:
        raise ValueError("병합할 셀이 비었습니다.")
    sizes: dict[str, int] = {}
    for label, n in dict(cells).items():
        try:
            value = int(n)
        except (TypeError, ValueError):
            raise ValueError(f"셀 크기가 숫자가 아닙니다: {label}={n!r}")
        if value < 0:
            raise ValueError(f"셀 크기는 0 이상이어야 합니다: {label}={value}")
        sizes[str(label)] = value
    if min_cell_n <= 0:
        raise ValueError(f"min_cell_n은 1 이상이어야 합니다: {min_cell_n}")

    seq = [str(x) for x in (order or []) if str(x) in sizes]
    seq += [label for label in sizes if label not in seq]
    notes: list[str] = []

    if groups is not None:
        declared: list[dict] = []
        index: dict[str, int] = {}
        for label in seq:
            if label not in groups:
                raise ValueError(f"묶음 지정에 빠진 셀: {label}")
            name = str(groups[label])
            if name not in index:
                index[name] = len(declared)
                declared.append({"label": name, "cells": [], "n": 0})
            slot = declared[index[name]]
            slot["cells"].append(label)
            slot["n"] += sizes[label]
        out_groups = [{"label": g["label"], "cells": g["cells"], "n": g["n"],
                       "merged": len(g["cells"]) > 1,
                       "meets_min": g["n"] >= min_cell_n} for g in declared]
        method = "declared"
    else:
        # 인접 병합: 가장 작은 묶음부터 이웃과 합친다(이웃이 둘이면 작은 쪽).
        items = [{"labels": [label], "n": sizes[label]} for label in seq]
        guard = 0
        while len(items) > 1 and guard < 1000:
            guard += 1
            i = min(range(len(items)), key=lambda k: (items[k]["n"], -k))
            if items[i]["n"] >= min_cell_n:
                break
            if i == 0:
                j = 1
            elif i == len(items) - 1:
                j = i - 1
            else:
                j = i + 1 if items[i + 1]["n"] <= items[i - 1]["n"] else i - 1
            a, b = sorted((i, j))
            items[a] = {"labels": items[a]["labels"] + items[b]["labels"],
                        "n": items[a]["n"] + items[b]["n"]}
            del items[b]
        out_groups = [{"label": " + ".join(g["labels"]), "cells": g["labels"],
                       "n": g["n"], "merged": len(g["labels"]) > 1,
                       "meets_min": g["n"] >= min_cell_n} for g in items]
        method = "adjacent"

    smallest = min(g["n"] for g in out_groups)
    ok = all(g["meets_min"] for g in out_groups)
    short = [g for g in out_groups if not g["meets_min"]]
    if short:
        notes.append(
            f"묶음 {len(short)}개가 아직 최소 {min_cell_n}명에 못 미칩니다"
            f"(가장 작은 묶음 {smallest}명) — 전체 표본이 작아 병합만으로는 "
            "해결되지 않습니다.")
    merged_count = sum(1 for g in out_groups if g["merged"])
    notes.append(
        f"셀 {len(sizes)}개 → 묶음 {len(out_groups)}개(병합된 묶음 {merged_count}개). "
        "병합은 셀 표본을 키우는 대안이며, 전체 마진 보정을 셀로 이월한 것이 아닙니다.")
    return {
        "groups": out_groups,
        "ok": ok,
        "method": method,
        "min_cell_n": min_cell_n,
        "min_cell_size": smallest,
        "total_n": sum(sizes.values()),
        "merged_count": merged_count,
        "notes": notes,
        "inherits_margin_correction": False,
    }


def shrink_cell_estimate(value: float, n_cell: float, *, global_value: float,
                         k: float = DEFAULT_SHRINK_K,
                         ci_level: float = DEFAULT_CI_LEVEL,
                         n_global: float | None = None,
                         scale: float = 1.0) -> dict:
    """셀 비율을 전체 평균 방향으로 축소 추정한다(교차표 대안 ②).

    경험적 베이즈(잔스타인 축소)의 단순형:

        w   = n_cell / (n_cell + k)
        θ̂   = w·p_cell + (1−w)·p_전체

    k는 "전체 평균을 얼마나 믿을지"의 강도다. 셀 표본이 0이면 전체 평균이
    되고, 셀이 커지면 원시 셀 값에 가까워진다. 작은 셀의 들쭉날쭉한 값을
    원시값 그대로 보이는 대신, 얼마나 당겼는지(`weight`)와 불확실성 범위를
    함께 보이게 하는 것이 목적이다.

    **이것은 셀 자체 표본을 평활한 것이지, 전체 마진 PPI 보정을 셀로 이월한
    것이 아니다.** 반환값의 `inherits_margin_correction`은 항상 False다.

    Args:
        value: 셀의 원시 값(기본 단위는 비율 0~1. `scale`로 단위를 바꾼다).
        n_cell: 셀 표본 수.
        global_value: 축소 목표(전체 또는 상위 그룹 평균). 같은 단위.
        k: 축소 강도. 클수록 전체 평균 쪽으로 더 당긴다(시작값 30명).
        ci_level: 신뢰수준.
        n_global: 전체 표본 수. 주면 전체 평균의 표집오차도 구간에 넣는다.
        scale: 값의 단위 배수(1=비율, 100=퍼센트).

    Returns:
        dict: `value`(원시)·`shrunk`(축소)·`weight`·`k`·`n_cell`·`global_value`·
        `se`(축소 추정의 표준오차)·`ci_low`·`ci_high`·`ci_half`·
        `ci_low_raw`·`ci_high_raw`·`shift`(축소−원시)·`note`.

    Raises:
        ValueError: 표본 수·강도가 잘못됐거나 값이 숫자가 아닐 때.
    """
    try:
        p_cell = float(value) / float(scale)
        p_global = float(global_value) / float(scale)
        n = float(n_cell)
    except (TypeError, ValueError):
        raise ValueError("셀 값·전체 값·표본 수는 숫자여야 합니다.")
    if n < 0:
        raise ValueError(f"셀 표본 수는 0 이상이어야 합니다: {n_cell}")
    if k <= 0:
        raise ValueError(f"축소 강도 k는 0보다 커야 합니다: {k}")
    if not 0.0 < ci_level < 1.0:
        raise ValueError(f"ci_level은 0과 1 사이여야 합니다: {ci_level}")
    p_cell = _clip(p_cell)
    p_global = _clip(p_global)
    weight = (n / (n + k)) if n > 0 else 0.0
    shrunk = weight * p_cell + (1.0 - weight) * p_global

    se_raw = math.sqrt(p_cell * (1.0 - p_cell) / n) if n > 0 else float("nan")
    se_global = 0.0
    if n_global:
        g = p_global
        se_global = math.sqrt(g * (1.0 - g) / float(n_global))
    var = (weight ** 2) * (0.0 if n <= 0 else se_raw ** 2)
    var += ((1.0 - weight) ** 2) * (se_global ** 2)
    se = math.sqrt(max(var, 0.0))
    z = _normal_quantile(1.0 - (1.0 - ci_level) / 2.0)
    return {
        "value": p_cell * scale,
        "shrunk": shrunk * scale,
        "weight": weight,
        "k": k,
        "n_cell": n,
        "global_value": p_global * scale,
        "se": se * scale,
        "ci_low": _clip(shrunk - z * se) * scale,
        "ci_high": _clip(shrunk + z * se) * scale,
        "ci_half": z * se * scale,
        "ci_low_raw": (_clip(p_cell - z * se_raw) * scale
                       if n > 0 else None),
        "ci_high_raw": (_clip(p_cell + z * se_raw) * scale
                        if n > 0 else None),
        "shift": (shrunk - p_cell) * scale,
        "note": ("셀 자체 표본을 전체 평균 쪽으로 평활한 값입니다 — 전체 마진 "
                 "보정을 셀로 이월한 것이 아닙니다."),
        "inherits_margin_correction": False,
    }


def shrink_cell_table(cell_values: Mapping[str, float],
                      cell_sizes: Mapping[str, float], *,
                      k: float = DEFAULT_SHRINK_K,
                      ci_level: float = DEFAULT_CI_LEVEL,
                      global_value: float | None = None,
                      min_cell_n: int = DEFAULT_MIN_CELL_N,
                      n_global: float | None = None,
                      scale: float = 1.0) -> dict:
    """여러 셀에 축소 추정을 한 번에 적용한다(보고용 표).

    Args:
        cell_values: `{셀 라벨: 값}`. 단위는 `scale`(1=비율, 100=퍼센트).
        cell_sizes: `{셀 라벨: 인원}`. `cell_values`의 모든 셀에 있어야 한다.
        k: 축소 강도.
        ci_level: 신뢰수준.
        global_value: 축소 목표. 없으면 셀 값의 표본 가중 평균을 쓴다.
        min_cell_n: 이보다 작은 셀에 `below_min=True`를 달아 표시한다.
        n_global: 전체 표본 수(전체 평균의 표집오차를 구간에 넣는다).
        scale: 값의 단위 배수.

    Returns:
        dict: `global_value`·`k`·`n_global`·`rows`(셀별 축소 결과)·`notes`·
        `min_cell_n`·`below_min`(기준 미만 셀 수)·`inherits_margin_correction`.

    Raises:
        ValueError: 두 매핑의 셀이 맞지 않거나 비었을 때.
    """
    values = {str(label): float(v) for label, v in dict(cell_values).items()}
    sizes = {str(label): float(n) for label, n in dict(cell_sizes).items()}
    if not values:
        raise ValueError("축소 추정할 셀 값이 비었습니다.")
    missing = [label for label in values if label not in sizes]
    if missing:
        raise ValueError(f"셀 크기가 없는 셀: {', '.join(missing)}")
    total_n = n_global if n_global else sum(sizes[label] for label in values)
    if global_value is None:
        weight_sum = sum(sizes[label] for label in values)
        if weight_sum <= 0:
            raise ValueError("셀 크기 합이 0이라 전체 평균을 낼 수 없습니다.")
        pooled = sum(values[label] * sizes[label] for label in values) / weight_sum
    else:
        pooled = float(global_value)
    rows = []
    for label, raw in values.items():
        est = shrink_cell_estimate(raw, sizes[label], global_value=pooled,
                                   k=k, ci_level=ci_level,
                                   n_global=total_n, scale=scale)
        rows.append({"cell": label, "n": int(sizes[label]),
                     "below_min": sizes[label] < min_cell_n, **est})
    below = sum(1 for row in rows if row["below_min"])
    shown = pooled * (100.0 if scale == 1.0 else 1.0)
    unit = "%" if scale == 1.0 else "점"
    notes = [
        f"축소 목표(전체 평균) {shown:.1f}{unit} · 강도 k={k:g}명 — "
        "셀 표본이 k명일 때 원시값과 전체 평균의 중간.",
        "작은 셀 값을 원시값 그대로 보이지 않고, 얼마나 당겼는지(weight)와 "
        "불확실성 범위를 함께 보이는 것이 목적입니다.",
    ]
    if below:
        notes.append(
            f"셀 {below}개가 최소 {min_cell_n}명 미만입니다 — 축소 추정을 쓰더라도 "
            "값을 단정하지 말고 구간을 함께 표시하세요.")
    return {
        "global_value": pooled,
        "k": k,
        "n_global": total_n,
        "rows": rows,
        "below_min": below,
        "min_cell_n": min_cell_n,
        "notes": notes,
        "inherits_margin_correction": False,
    }


def format_cell_alternatives(merge: Mapping[str, Any] | None = None,
                             shrink: Mapping[str, Any] | None = None,
                             *, label: str = "", scale: float = 1.0) -> str:
    """병합·축소 추정 결과 → 보고서用 한글 문단.

    Args:
        merge: `merge_cells` 결과(없으면 병합 문단을 생략).
        shrink: `shrink_cell_table` 결과(없으면 축소 문단을 생략).
        label: 앞에 붙일 이름(예: "내부 · 소속 부서").
        scale: 값의 단위 배수(1=비율, 100=퍼센트).

    Returns:
        여러 줄 문자열. 둘 다 없으면 빈 문자열.
    """
    if not merge and not shrink:
        return ""
    unit = "%" if scale == 1.0 else "점"
    lines: list[str] = []
    head = f"[{label}] " if label else ""
    if merge:
        verdict = "적용 가능" if merge.get("ok") else "부분 적용"
        lines.append(
            f"{head}셀 병합({merge.get('method')}): 셀 {merge.get('total_n')}명 → "
            f"묶음 {len(merge.get('groups') or [])}개 · 가장 작은 묶음 "
            f"{merge.get('min_cell_size')}명(기준 {merge.get('min_cell_n')}명) — {verdict}")
        for group in (merge.get("groups") or []):
            if group.get("merged"):
                lines.append(
                    f"  · {' + '.join(group['cells'])} → {group['n']}명")
    if shrink:
        rows = shrink.get("rows") or []
        if rows:
            step = 100.0 if scale == 1.0 else 1.0
            smallest = min(rows, key=lambda r: r["n"])
            lines.append(
                f"{head}축소 추정(k={shrink.get('k'):g}명): 가장 작은 셀 "
                f"'{smallest['cell']}' {smallest['n']}명 · 가중치 "
                f"{smallest['weight']:.2f} · "
                f"원시 {smallest['value'] * step:.1f}{unit} → "
                f"축소 {smallest['shrunk'] * step:.1f}{unit} "
                f"(구간 {smallest['ci_low'] * step:.1f}~"
                f"{smallest['ci_high'] * step:.1f}{unit})")
        for note in shrink.get("notes") or []:
            # 목표·강도 안내는 한 번만 쓰면 되므로 여기서는 빼고,
            # 조치가 필요한 주의(최소 기준 미달 등)만 남긴다.
            if "목적입니다" in note:
                continue
            lines.append(f"  · {note}")
    lines.append("  · 두 대안 모두 전체 마진 보정을 셀로 이월하지 않습니다.")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 5. 표시용 변환 — 비율(0~1) → %·%p 문자열/표
# ---------------------------------------------------------------------------
def _pct(value: float | None, digits: int = 1) -> str:
    return "—" if value is None else f"{value * 100:.{digits}f}%"


def estimate_table(estimate: Mapping[str, Any]) -> list[dict]:
    """`ppi_estimate` 결과 → 보고서 표 행(한국어 열 이름, % 단위).

    열: 보기 / 합성 / 파일럿 / 보정항(%p) / 보정 후 / 95% CI / 유효 n.
    표시 순서는 `estimate["options"]`를 따른다.
    """
    level = (estimate.get("summary") or {}).get("ci_level", DEFAULT_CI_LEVEL)
    label = f"{level * 100:.0f}% CI"
    rows = []
    for row in estimate.get("rows") or []:
        rows.append({
            "보기": row["option"],
            "합성": _pct(row["synthetic"]),
            "파일럿": _pct(row["human"]),
            "보정항(%p)": f"{row['bias_pp']:+.1f}",
            "보정 후": _pct(estimate.get("corrected", {}).get(row["option"],
                                                             row["corrected"])),
            label: f"{row['ci_low']*100:.1f}~{row['ci_high']*100:.1f}",
            "유효 n": ("—" if row["n_eff"] == float("inf")
                       else f"{row['n_eff']:.0f}"),
        })
    return rows


def format_estimate_summary(estimate: Mapping[str, Any]) -> str:
    """`ppi_estimate` 결과 → 화면·보고서용 요약 문단(한국어)."""
    if not estimate:
        return "보정 결과가 없습니다."
    s = estimate.get("summary") or {}
    qid = estimate.get("question_id") or "문항"
    lines = [
        f"[{qid}] 평균 오차 {s.get('mae_pp', 0.0):.1f}%p · "
        f"TVD {s.get('tvd_pp', 0.0):.1f}%p · 유효 표본 {s.get('n_eff', 0):.0f}명",
        f"최대 보정항 {s.get('max_abs_bias_pp', 0.0):+.1f}%p"
        f"('{s.get('max_abs_bias_option') or '—'}') · "
        f"95% CI 반폭 평균 {s.get('mean_ci_half_pp', 0.0):.1f}%p",
    ]
    if s.get("advice"):
        lines.append(str(s["advice"]))
    for warning in estimate.get("warnings") or []:
        lines.append(f"· {warning}")
    return "\n".join(lines)


def format_vulnerability_summary(diagnosis: Mapping[str, Any]) -> str:
    """취약도 진단 1건 → 한 줄 요약(문항 id · 점수 · 등급 · 주된 신호)."""
    if not diagnosis:
        return ""
    signals = sorted(diagnosis.get("signals") or [],
                     key=lambda s: s["score"] * s.get("weight", 0.0), reverse=True)
    top = signals[0] if signals else None
    head = (f"{diagnosis.get('question_id') or '문항'} "
            f"{diagnosis.get('score', 0.0):.0f}점({diagnosis.get('level', '낮음')})")
    if top:
        return f"{head} — {top['name']}: {top['evidence']}"
    return head


def format_scope_advice(scope: Mapping[str, Any]) -> str:
    """적용선 판정 → 화면·보고서용 문단(한국어)."""
    if not scope:
        return "적용선 판정 결과가 없습니다."
    margin = scope.get("margin") or {}
    crosstab = scope.get("crosstab") or {}
    lines = [f"전체 분포({LEVEL_NAMES_KO.get(margin.get('level'), margin.get('level'))}): "
             + " / ".join(margin.get("reasons") or [])]
    lines.append(f"교차 분석({LEVEL_NAMES_KO.get(crosstab.get('level'), crosstab.get('level'))}): "
                 + " / ".join(crosstab.get("reasons") or []))
    if crosstab.get("min_cell_size") is not None:
        lines.append(
            f"· 최소 셀 {crosstab['min_cell_size']}명 (최소 기준 "
            f"{crosstab.get('min_cell_threshold')}명 · 감춤 기준 "
            f"{crosstab.get('warn_cell_threshold')}명) — 셀 {crosstab.get('cells')}개 중 "
            f"기준 미만 {crosstab.get('below_min')}개")
    alternatives = scope.get("alternatives") or {}
    if alternatives and crosstab.get("level") in ("blocked", "caution"):
        lines.append(
            "· 대안: ① 인접·유사 셀 병합(merge_cells)으로 묶음당 최소 기준 확보 "
            "② 셀 자체 표본 기반 축소 추정(shrink_cell_estimate). "
            "두 대안 모두 전체 마진 보정을 셀로 이월하지 않습니다.")
    if scope.get("recommendation"):
        lines.append(str(scope["recommendation"]))
    return "\n".join(lines)


__all__ = [
    "Distribution",
    "parse_distribution",
    "ppi_estimate",
    "adaptive_lambda",
    "residual_variance_from_pairs",
    "score_question_vulnerability",
    "pilot_allocation",
    "assess_application_scope",
    "merge_cells",
    "shrink_cell_estimate",
    "shrink_cell_table",
    "format_cell_alternatives",
    "estimate_table",
    "format_estimate_summary",
    "format_vulnerability_summary",
    "format_scope_advice",
    "VULNERABILITY_WEIGHTS",
    "LEVEL_THRESHOLDS",
    "SENSITIVITY_KEYWORDS",
    "EXPERIENCE_MARKERS",
    "FACT_ACTOR_STRONG_MARKERS",
    "FACT_ACTOR_ROLE_MARKERS",
    "NORMATIVE_PRIORITY_MARKERS",
    "DEFAULT_SHRINK_K",
]

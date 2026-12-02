"""정치 블록 공동 추출 (4차 릴리스 ①-B — 피주임).

683·684에서 반복 확인된 두 문제를 **생성 구조**로 줄인다.
    · 이분형 문항 50:50 수렴 — 정당 지지가 이념 축에 조건화되지 않는다
      (683: 진보-보수 간 민주 지지 차 1.4%p).
    · 앵커 불일치 — 정당 지지와 직무·견제 답이 따로 샘플링되어 개인 수준
      결합이 생기지 않는다(683 실측에서 무당·군소 쪽 질량까지 함께 어긋남).

방식(설계 문서 §1.3)
    Q2를 응답자별로 따로 뽑지 않고, **정치 관심도 × 정치 성향 9셀 ×
    (정당 → 직무·견제·전망) 조건부 표를 실행당 1회** 추출해 셀마다 같은 표를
    공유한다. 응답자는 자기 셀 행에서 정당을 먼저 뽑고, 나머지 정치 문항은
    그 정당이 속한 **블록 행**에서 뽑는다.

    · 정당 선택이 이념 셀에 구조적으로 조건화된다.
    · 정당 → 직무·견제가 같은 표 안에서 나오므로 개인 수준 앵커 불일치가
      구조적으로 줄어든다(남는 것은 표 안의 잔여 확률뿐).
    · 응답자별 잡음(hedging)이 사라져 무당·군소 분산도 줄어든다.

표 크기를 줄이기 위한 실행상 선택
    조건부 행의 키를 정당 **보기**가 아니라 정당 **블록**(주요정당 = 보기
    그대로, 그 밖의 정당 = "군소정당", 무당·유보 = "무당·유보")으로 둔다.
    보기 8개 × 문항 3개 × 9셀을 그대로 요구하면 출력이 3~4배가 되어
    MAX_TOKENS·파싱 실패 위험이 커진다. 블록 단위로도 "정당 → 조건부"라는
    구조 보장은 그대로다(같은 블록을 고른 응답자는 같은 조건부 행을 쓴다).

안전장치
    - 정치 역할이 2개 이상 + **정당 지지 역할 포함**일 때만 동작한다.
      조건부 표의 키가 정당이므로 정당 문항이 없으면 표가 성립하지 않는다.
    - 응답 300명 미만, 관심도·성향 셀 정보가 없는 프로젝트, 학습된 분포가
      있는 정당 문항이면 전략이 선택되지 않는다 → 기존 경로 그대로.
    - 표 추출·검증 실패는 `ConditionalElicitationStrategy`로 폴백한다
      (예외를 밖으로 던져 실행을 죽이지 않는다).
    - 확률 표기는 소수(0~1)를 기본으로 하되, 퍼센트(0~100)로 온 행은 100으로
      나눠 정규화한다. 합이 0.9~1.1을 벗어나면 표 오류로 보고 재시도한다.
    - 값이 없으면 항목을 비우고 사유를 남긴다 — 확률을 창작·보간하지 않는다.

계측
    `summarize_political_block()` → `gen_estimation["정치 블록 표"]` 요약
    (사용/폴백 여부, 시도 횟수, 셀별 정당 분포, 블록별 응답자, 블록×견제
    방향, 표 원본). 앵커 불일치율 자체는 5단계에서 기존
    `diagnostics.compute_anchor_mismatch`가 다시 계산한다 — 이 모듈의
    "블록×견제방향"은 그 값이 줄어야 하는 **구조적 근거**를 보여주는
    보조 지표다.

정당 방향 결함과 마진 정합(이슈 #64)
    표를 쓴 실행에서 Q2 1순위가 실제 조사와 반대로 나오는 결함이 두 호에서
    반복됐다. 확인된 원인은 파싱·열/행 매핑이 아니라 **표의 구조**다.
    - 셀 안쪽 방향은 옳다(진보 셀은 민주 계열, 보수 셀은 국힘 계열이 앞섬).
    - 그러나 표는 무조건부 전체 분포(마진)를 한 번도 참조하지 않았고, 9셀
      정당 행을 응답자 셀 비중으로 가중한 값이 곧 Q2가 됐다. 셀별 무당 과대와
      셀 비중 차이가 겹치면 가중합이 조용히 뒤집힌다.
    그래서 표에 **"전체" 마진 행을 필수로** 받고(없으면 표를 쓰지 않고 기존
    경로로 폴백), `reconcile_party_margin()`이 셀 행을 셀 비중으로 가중해
    마진에 맞추는 비율 보정(IPF)을 건다. 각 셀 행 합 1과 셀 내부 상대 구조는
    보존한 채 열 질량만 마진으로 맞춘다.

알려진 한계
    - 표는 실행당 1회 추출이므로 LLM이 셀 방향을 잘못 잡으면 전 응답자가
      같은 방향으로 틀린다(분산은 줄고 편향은 남을 수 있다 — 설계 문서가
      ①-B를 A/B로 측정하라고 한 이유). 마진 정합은 **총합**만 보정하며, 마진
      자체가 틀리면 그것까지 고치지 못한다(마진은 모델의 무조건부 추정이다).
    - 체크포인트 재개 시 완료 배치도 난수 재현을 위해 다시 도는 경로가
      있으므로, 재개 실행의 `응답자` 계측은 실제 행 수보다 클 수 있다.
"""

from __future__ import annotations

import json
import random
import re
import unicodedata

from .party_balance import (is_major_party_option, is_none_option,
                            is_party_question)
from .question_types import UNMATCHED_MASS_THRESHOLD, get_question_type

# ---------------------------------------------------------------------------
# 상수
# ---------------------------------------------------------------------------
INTEREST_LEVELS = ("높음", "보통", "낮음")
IDEOLOGY_LEVELS = ("진보", "중도", "보수")

# 셀 라벨 (프롬프트·표·계측에서 같은 문자열을 쓴다).
CELL_LABELS = tuple(f"{i}×{d}" for i in INTEREST_LEVELS for d in IDEOLOGY_LEVELS)

# 정치 역할 키
ROLE_PARTY = "party"
ROLE_JOB = "job"
ROLE_CONTEST = "contest"
ROLE_OUTLOOK = "outlook"
POLITICAL_ROLES = (ROLE_PARTY, ROLE_JOB, ROLE_CONTEST, ROLE_OUTLOOK)

ROLE_LABELS = {
    ROLE_PARTY: "정당 지지",
    ROLE_JOB: "직무평가",
    ROLE_CONTEST: "정부 지원·견제",
    ROLE_OUTLOOK: "경제·정치 전망",
}

# 정당 블록 라벨 (주요정당은 보기 문자열 자체를 라벨로 쓴다).
BLOCK_MINOR = "군소정당"
BLOCK_NONE = "무당·유보"

# 이 전략을 켜는 최소 응답자 수. 9셀에 5명 미만씩 들어가는 표본에서는
# 셀 단위 조건화가 잡음을 키우므로 기존 경로를 쓴다.
BLOCK_MIN_RESPONDENTS = 300

# 행 합 허용 범위 — 이 안이면 재정규화, 밖이면 표 오류(재시도).
PROB_SUM_TOL = 0.10

# 퍼센트 표기 판정 범위 (0~100으로 온 행).
PERCENT_SUM_RANGE = (90.0, 110.0)

# 표 안의 무조건부 전체 분포(마진) 행 키 — 모델이 조금 다르게 써도 받는다.
MARGIN_LABELS = ("전체", "전체 분포", "전체 마진", "overall", "total")

# 별도 마진 추출(이슈 #66) — 표와 분리해 전체 응답자 정당 분포만 2회 받는다.
# 표 안의 "전체" 행은 셀 분포와의 일관성을 맞추느라 눌리므로(6차 검증),
# 마진만은 자기 호출로 독립 추정하고 2회 중앙값을 쓴다.
MARGIN_CALL_SAMPLES = 2

# 마진 프롬프트 식별 표지 — 테스트·계측에서 표 프롬프트와 구분한다.
MARGIN_PROMPT_MARKER = "[전체 분포(마진) 추정]"

# 마진 정합(IPF) — 목표 편차(확률 1 기준)와 반복 상한.
MARGIN_TOL = 1e-3
MARGIN_MAX_ITER = 200

# ---------------------------------------------------------------------------
# 정치 역할 판정 — 보기 문자열이 아니라 문항 역할을 본다 (4차 ②와 같은 원칙)
# ---------------------------------------------------------------------------
# 직무평가: 대통령의 직무·국정 수행을 묻는 문항.
JOB_TEXT_MARKERS = ("직무", "국정 운영", "국정운영", "국정 수행", "국정수행")
JOB_PERSON_MARKERS = ("대통령", "국정")

# 정부 지원·견제: 후보 당선·견제를 묻는 문항.
CONTEST_TEXT_MARKERS = ("당선", "견제")
CONTEST_COMPANION_MARKERS = ("후보", "여당", "야당", "정부")

# 경제·정치 전망: "전망"만으로 잡으면 집값·임대료 전망(680)까지 걸리므로
# 정치·경제 영역 표지를 함께 요구한다.
OUTLOOK_TEXT_MARKERS = ("전망", "좋아질", "나빠질", "좋아지", "나빠지")
OUTLOOK_DOMAIN_MARKERS = (
    "경제", "정치", "국정", "민생", "살림살이", "대통령", "정부", "국회",
    "정당", "여당", "야당",
)

# 보기 라벨에서 견제 방향을 읽는 표지 (블록×견제방향 계측용).
DIRECTION_RULING = ("여당",)
DIRECTION_OPPOSITION = ("야당",)
DIRECTION_OTHER = "그 외"


# ---------------------------------------------------------------------------
# 문항 역할
# ---------------------------------------------------------------------------
def _is_single_choice(q: dict) -> bool:
    """단일선택 문항인가 (표 기반 조건화는 단일선택만 지원한다)."""
    if not isinstance(q, dict):
        return False
    if str(q.get("type") or "single") != "single":
        return False
    try:
        return get_question_type("single").is_choice
    except Exception:  # 문항 유형 레지스트리가 비어 있어도 죽지 않게
        return False


def _role_of(q: dict) -> str | None:
    """한 문항의 정치 역할. 우선순위: 정당 → 직무 → 견제 → 전망."""
    if is_party_question(q):
        return ROLE_PARTY
    text = str(q.get("text") or "")
    if not text:
        return None
    if any(m in text for m in JOB_TEXT_MARKERS) and any(
            m in text for m in JOB_PERSON_MARKERS):
        return ROLE_JOB
    if any(m in text for m in CONTEST_TEXT_MARKERS) and any(
            m in text for m in CONTEST_COMPANION_MARKERS):
        return ROLE_CONTEST
    if any(m in text for m in OUTLOOK_TEXT_MARKERS) and any(
            m in text for m in OUTLOOK_DOMAIN_MARKERS):
        return ROLE_OUTLOOK
    return None


def detect_political_roles(questions: list[dict] | None) -> dict[str, str]:
    """문항 목록 → {qid: 역할}. 역할마다 **첫 문항 하나**만 잡는다.

    같은 역할의 두 번째 문항은 표에 들어가지 않고 기존 경로로 간다
    (표 키가 문항 id라 중복 역할을 넣으면 출력이 배로 늘고 해석이 모호해진다).
    단일선택이 아닌 문항은 대상이 아니다.
    """
    roles: dict[str, str] = {}
    taken: set[str] = set()
    for q in questions or []:
        if not _is_single_choice(q):
            continue
        qid = str(q.get("id") or "")
        if not qid:
            continue
        role = _role_of(q)
        if role is None or role in taken:
            continue
        roles[qid] = role
        taken.add(role)
    return roles


def roles_are_usable(roles: dict[str, str] | None) -> bool:
    """표를 만들 수 있는 역할 구성인가 — 정치 역할 2개 이상 + 정당 포함."""
    roles = roles or {}
    values = set(roles.values())
    return len(values) >= 2 and ROLE_PARTY in values


def has_political_cells(persona_dims: dict | None,
                        persona_source: str = "manual") -> bool:
    """관심도×성향 셀 정보가 응답자에게 부여되는 프로젝트인가.

    Nemotron 모드는 패널 추출 직후 `attach_political_axes`가 두 축을
    부여하므로 항상 셀이 있다. 직접 분포 모드는 두 차원이 모두 설정된
    경우에만 셀이 있다.
    """
    if str(persona_source or "") == "nemotron":
        return True
    dims = persona_dims or {}
    return "정치 관심도" in dims and "정치 성향" in dims


def _level(persona: dict | None, keys: tuple[str, ...],
           levels: tuple[str, ...]) -> str | None:
    if not isinstance(persona, dict):
        return None
    for key in keys:
        val = persona.get(key)
        if val and str(val) in levels:
            return str(val)
    return None


def persona_cell(persona: dict | None) -> str | None:
    """응답자 레코드 → 셀 라벨("높음×진보"). 정보가 없으면 None.

    키 우선순위는 strategies._interest_level/_ideology_level과 같다
    (Nemotron 부여 키 → 직접 분포 차원명).
    """
    interest = _level(persona, ("political_interest", "정치 관심도"),
                      INTEREST_LEVELS)
    ideology = _level(persona, ("political_ideology", "정치 성향"),
                      IDEOLOGY_LEVELS)
    if interest and ideology:
        return f"{interest}×{ideology}"
    return None


# ---------------------------------------------------------------------------
# 정당 블록
# ---------------------------------------------------------------------------
def party_blocks(options: list[str] | None) -> dict[str, list[str]]:
    """정당 지지 보기 → 블록 사전. 주요정당 → 그 보기, 그 밖 → 군소, 무당 → 무당.

    반환 순서는 주요정당(보기 순) → 군소정당 → 무당·유보로 고정한다
    (프롬프트·표·표시가 같은 순서를 쓴다).
    """
    majors: dict[str, list[str]] = {}
    minor: list[str] = []
    none: list[str] = []
    for o in (options or []):
        o = str(o)
        if is_none_option(o):
            none.append(o)
        elif is_major_party_option(o):
            majors.setdefault(o, []).append(o)
        else:
            minor.append(o)
    blocks: dict[str, list[str]] = dict(majors)
    if minor:
        blocks[BLOCK_MINOR] = minor
    if none:
        blocks[BLOCK_NONE] = none
    return blocks


def block_of_option(blocks: dict[str, list[str]] | None) -> dict[str, str]:
    """{정당 보기: 블록 라벨}."""
    out: dict[str, str] = {}
    for label, opts in (blocks or {}).items():
        for o in opts:
            out[str(o)] = label
    return out


# ---------------------------------------------------------------------------
# 프롬프트
# ---------------------------------------------------------------------------
def build_block_prompt(roles: dict[str, str], cells=CELL_LABELS,
                       questions: list[dict] | None = None) -> str:
    """실행당 1회 추출할 조건부 표의 프롬프트.

    문항·보기는 `dist_prompt_fragment`를 그대로 써서 기존 분포추출
    프롬프트와 같은 보기 표기를 유지한다(보기 문자열 복사 지시 포함).
    벤치마크 목표 수치·특정 보기 지시는 넣지 않는다.
    """
    roles = roles or {}
    by_id = {str(q.get("id")): q for q in (questions or [])
             if isinstance(q, dict)}
    party_qid = next((qid for qid, r in roles.items() if r == ROLE_PARTY), None)
    cond_qids = [qid for qid, r in roles.items()
                 if r != ROLE_PARTY and qid in by_id]
    party_q = by_id.get(party_qid) if party_qid else None
    party_options = (get_question_type("single").options_for(party_q)
                     if party_q else [])
    blocks = party_blocks(party_options)
    cells = tuple(cells or CELL_LABELS)

    q_lines = []
    for qid in [party_qid] + cond_qids:
        q = by_id.get(qid)
        if not q:
            continue
        q_lines.append(f"[{ROLE_LABELS.get(roles.get(qid), roles.get(qid))}]")
        q_lines.append(get_question_type(q.get("type", "single"))
                       .dist_prompt_fragment(q))
    qblock = "\n".join(q_lines)

    block_lines = []
    for label, opts in blocks.items():
        block_lines.append(f"- {label}: {', '.join(opts)}")
    blockblock = "\n".join(block_lines)

    example_block = next(iter(blocks), "정당A")
    example_q = cond_qids[0] if cond_qids else "Q1"
    return f"""당신은 한국 정치 여론조사의 응답 분포 추정 전문가입니다.
아래 정치 문항들에 대해, 응답자를 정치 관심도(높음·보통·낮음) × 정치 성향(진보·중도·보수)의
9개 셀로 나눴을 때의 **결합 분포 표**를 하나만 추정하세요.
이 표는 이 실행의 모든 응답자가 공유합니다.

[정치 문항]
{qblock}

[정당 블록] — 정당 지지 문항의 보기를 아래 블록으로 묶었습니다.
{blockblock}

[요구]
0) "전체" 행: 셀을 나누지 않은 **전체 응답자**의 정당 지지 분포. (합 1)
1) 각 셀의 "party": 정당 지지 문항의 보기별 선택 확률. (합 1)
2) 각 셀의 "blocks": 블록마다, 그 정당을 지지하는 사람들이 나머지 정치 문항에서
   각 보기를 고를 조건부 확률. (블록 × 문항마다 합 1)
   - 정치 성향·관심도에 따라 정당 선택 자체가 달라지게 하세요.
   - 9셀의 "party" 행을 그 셀의 응답자 비중으로 가중해 더하면 "전체" 행과
     같아야 합니다. 셀을 옳게 나눠도 총합이 어긋나면 표가 틀린 것입니다.
   - 같은 블록 안에서는 정당 지지와 모순되지 않게 하세요
     (그 정당을 지지하는 사람들이 실제로 답할 법한 분포).
   - 무당·유보 블록은 정당을 고르지 않은 사람들의 분포입니다.

[출력 형식]
JSON 객체로만 출력하세요. 설명이나 코드펜스 없이 아래 형식 그대로:
{{"전체": {{"party": {{"<보기>": 0.2, "...": 0.1}}}},
 "높음×진보": {{"party": {{"<보기>": 0.3, "...": 0.1}},
               "blocks": {{"{example_block}": {{"{example_q}": {{"<보기>": 0.6}}, ...}},
                          "...": {{...}}}}}},
 "높음×중도": {{...}}, ... , "낮음×보수": {{...}}}}

- 셀 키는 정확히 다음 {len(cells)}개만 사용하세요: {', '.join(cells)}
- 보기 문자열은 위 보기 목록의 문자열을 그대로 복사하세요(예시의 "<보기>" 자리에).
- 확률은 0~1 사이 실수로 쓰고, 각 행의 합은 1로 맞추세요.
- 없는 셀·없는 블록·없는 문항을 빼지 마세요. 모두 채우세요."""


# ---------------------------------------------------------------------------
# 프롬프트 — 전체(마진) 별도 추출 (이슈 #66)
# ---------------------------------------------------------------------------
def build_margin_prompt(roles: dict[str, str], questions: list[dict] | None = None,
                        variant: int = 0) -> str:
    """전체 응답자의 정당 지지 분포만 따로 추정하는 프롬프트.

    표 프롬프트(`build_block_prompt`)와 분리해 호출한다. 표 안에서 "전체"
    행을 부산물로 받으면 셀 분포와의 일관성을 맞추느라 총합이 눌리고, 그
    눌린 값이 IPF 목표가 되어 Q2 총합이 조용히 기울었다(6차 검증). 마진은
    모집단 모수이므로 앱의 학습분포 경로와 같은 선에서 따로 추정한다.

    Args:
        roles: {qid: 역할} — 정당 지지 역할 문항을 찾는 데만 쓴다.
        questions: 문항 목록.
        variant: 회차(0부터). 0이 아니면 독립 추정을 알리는 한 줄과 함께
                 프롬프트가 달라져 캐시 키도 달라진다(2회 표본 확보).

    Returns:
        프롬프트 문자열. 정당 문항이 없으면 ValueError.
    """
    by_id = {str(q.get("id")): q for q in (questions or [])
             if isinstance(q, dict)}
    party_qid = next((qid for qid, r in (roles or {}).items()
                      if r == ROLE_PARTY), None)
    party_q = by_id.get(party_qid) if party_qid else None
    if not isinstance(party_q, dict):
        raise ValueError("마진 추출: 정당 지지 문항을 찾을 수 없습니다.")
    fragment = get_question_type(party_q.get("type", "single")) \
        .dist_prompt_fragment(party_q)
    repeat = ""
    if variant:
        repeat = (
            f"\n(같은 추정의 {variant + 1}회차입니다. 다른 회차 결과는 보지 못한 "
            "상태로 독립적으로 추정하세요.)")
    return f"""당신은 한국 여론조사 방법론 전문가입니다.
아래 한 문항에 대해, 응답자를 셀이나 집단으로 나누지 않은 **전체 응답자**
(전국 성인)의 정당 지지 분포 하나를 추정하세요.{repeat}

{MARGIN_PROMPT_MARKER}

[문항]
{fragment}

[요구]
1) 이 조사 시점과 가장 가까운 공개 정당 지지도 조사의
   분포를 알고 있으면 그 수치를 근거로 쓰세요. 모르면 최근 추세로 추정하세요.
2) 무당·유보("지지하는 정당 없다 / 잘 모르겠다")는 실제 응답 범주입니다.
   주요 정당 지지율의 **잔여로 계산하지 마세요**. 이 조사 시점에 관측되는
   무당·유보 비율을 먼저 정하고, 정당 지지율을 그에 맞춰 제시하세요.
   실제 조사에서 관측되는 크기로 두고, 0이나 아주 작은 값으로 만들지
   마세요. 기존 정당 지지율을 그대로 나열하면 합이 1을 넘을 수 있습니다 —
   무당·유보를 깎아 합을 맞추지 말고, 두 덩어리(정당 / 무당·유보)를 각각
   제시한 뒤 함께 1이 되게 조정하세요.
3) 보기별 비중은 합이 1이 되게 맞추세요.

[출력 형식]
JSON 객체로만 출력하세요. 설명이나 코드펜스 없이 아래 형식 그대로:
{{"전체": {{"party": {{"<보기>": 0.3, "<보기>": 0.2}}}}}}

- 보기 문자열은 위 보기 목록의 문자열을 그대로 복사하세요.
- 확률은 0~1 사이 실수로 쓰고, 합은 1로 맞추세요.
- 셀(관심도·성향) 키는 넣지 마세요. 전체 응답자 분포 하나만 출력합니다."""


# ---------------------------------------------------------------------------
# JSON 파싱 도우미
# ---------------------------------------------------------------------------
def _strip_fences(text: str) -> str:
    t = str(text or "").strip()
    for fence in ("```json", "```JSON", "```"):
        if t.startswith(fence):
            t = t[len(fence):].strip()
            if t.endswith("```"):
                t = t[:-3].strip()
            break
    return t


def _loads_object(raw) -> dict:
    """LLM 출력 → dict. 배열·코드펜스·앞뒤 설명을 방어적으로 처리한다."""
    if isinstance(raw, dict):
        return raw
    text = _strip_fences(raw)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("정치 블록 표: JSON 객체를 찾을 수 없습니다.")
    try:
        obj = json.loads(text[start:end + 1])
    except json.JSONDecodeError as e:
        raise ValueError(f"정치 블록 표: JSON 파싱 실패({e.msg}).") from None
    if not isinstance(obj, dict):
        raise ValueError("정치 블록 표: 최상위가 객체가 아닙니다.")
    return obj


def _norm_key(value) -> str:
    """셀·블록 키 비교용 정규화 — NFKC + 공백·곱셈기호 제거.

    "높음×진보"·"높음x진보"·"높음 진보"가 모두 같은 키로 모이게 한다.
    """
    t = unicodedata.normalize("NFKC", str(value or ""))
    for v in (" ", "×", "x", "X", "*", "✕", "✖", "⋅"):
        t = t.replace(v, "")
    return t.lower()


def _qid_digits(value) -> str:
    """'Q1'·'q1'·'1'·'Q1(직무)' → '1'."""
    m = re.search(r"(\d+)", str(value or ""))
    return m.group(1) if m else ""


def _find_cell_row(obj: dict, cell: str) -> dict | None:
    """표에서 셀 행을 찾는다. 정확 일치 → 셀 구성어(관심도·성향) 동시 포함."""
    target = _norm_key(cell)
    for key, val in obj.items():
        if _norm_key(key) == target and isinstance(val, dict):
            return val
    parts = [_norm_key(p) for p in str(cell).split("×") if _norm_key(p)]
    if len(parts) < 2:
        return None
    hits = [val for key, val in obj.items()
            if isinstance(val, dict)
            and all(p in _norm_key(key) for p in parts)]
    return hits[0] if len(hits) == 1 else None


def _find_nested_cells(obj: dict, cells) -> dict:
    """최상위 키가 셀이 아니면(래퍼가 있으면) 한 단계 안쪽에서 셀 묶음을 찾는다."""
    if any(_find_cell_row(obj, c) is not None for c in cells):
        return obj
    for val in obj.values():
        if isinstance(val, dict) and isinstance(val.get("cells"), dict):
            return val["cells"]
        if isinstance(val, dict) and any(
                _find_cell_row(val, c) is not None for c in cells):
            return val
    return obj


def _pick_row(raw_row: dict, names: tuple[str, ...]) -> dict | None:
    """행 dict에서 지정한 이름(정규화 비교)의 하위 dict를 찾는다."""
    if not isinstance(raw_row, dict):
        return None
    norm_names = {_norm_key(n) for n in names}
    for key, val in raw_row.items():
        if _norm_key(key) in norm_names and isinstance(val, dict):
            return val
    return None


def _find_margin_row(obj: dict | None) -> dict | None:
    """표에서 무조건부 전체 분포(마진) 행을 찾는다.

    키 이름은 `MARGIN_LABELS`를 정확히 쓰거나 앞부분이 "전체"이면 받는다
    ("전체(성인)"처럼 덧붙인 경우).
    """
    if not isinstance(obj, dict):
        return None
    wanted = {_norm_key(v) for v in MARGIN_LABELS}
    for key, val in obj.items():
        if not isinstance(val, dict):
            continue
        nk = _norm_key(key)
        if nk in wanted:
            return val
        if nk.startswith(_norm_key("전체")) or nk.startswith("overall"):
            return val
    return None


def _scaled_raw(raw: dict | None) -> dict:
    """퍼센트(0~100) 표기 행을 소수(0~1)로 되돌린 사본.

    `probs_from_elicited`가 보기별 값을 1.0에서 자르므로, 스케일 조정은
    그 전에 원값 단위로 해야 한다(62 → 0.62).
    """
    raw = dict(raw) if isinstance(raw, dict) else {}
    numeric = 0.0
    for v in raw.values():
        try:
            numeric += float(v)
        except (TypeError, ValueError):
            continue
    if PERCENT_SUM_RANGE[0] <= numeric <= PERCENT_SUM_RANGE[1]:
        out = {}
        for k, v in raw.items():
            try:
                out[k] = float(v) / 100.0
            except (TypeError, ValueError):
                out[k] = v
        return out
    return raw


def _row_probs(q: dict, raw: dict | None, label: str) -> dict[str, float]:
    """한 행(보기별 확률)을 검증·정규화한다.

    매칭되지 않은 질량이 임계값을 넘거나, 합이 0이거나, 0.9~1.1 밖이면
    표 오류로 ValueError를 던진다(호출부가 재시도). 0.9~1.1은 재정규화한다.
    퍼센트 표기(합 90~110)는 `_scaled_raw`가 미리 100으로 나눈다.
    """
    qtype = get_question_type(q.get("type", "single"))
    probs, unmatched = qtype.probs_from_elicited(q, _scaled_raw(raw))
    unmatched_mass = float(sum(unmatched.values()))
    total = float(sum(probs.values()))
    if unmatched_mass > UNMATCHED_MASS_THRESHOLD:
        raise ValueError(
            f"정치 블록 표: {label}의 미매칭 질량 합이 "
            f"{unmatched_mass:.3f}로 임계값 {UNMATCHED_MASS_THRESHOLD}을 "
            f"넘습니다(보기 키: {sorted(unmatched)[:4]}).")
    if total <= 0:
        raise ValueError(f"정치 블록 표: {label}의 확률 합이 0입니다.")
    if not (1.0 - PROB_SUM_TOL <= total <= 1.0 + PROB_SUM_TOL):
        raise ValueError(
            f"정치 블록 표: {label}의 확률 합이 {total:.3f}입니다(1 기준).")
    return {o: float(v) / total for o, v in probs.items()}


def _resolve_block_key(key, blocks: dict[str, list[str]],
                       option_block: dict[str, str]) -> str | None:
    """표의 블록 키를 블록 라벨로 정규화한다(보기 이름·부분일치 허용)."""
    nk = _norm_key(key)
    if not nk:
        return None
    by_norm = {_norm_key(label): label for label in blocks}
    if nk in by_norm:
        return by_norm[nk]
    by_opt = {_norm_key(o): b for o, b in option_block.items()}
    if nk in by_opt:
        return by_opt[nk]
    # 부분일치(모델이 "국민의힘 지지층"처럼 덧붙인 경우)
    hits = [label for nk2, label in by_norm.items()
            if nk2 and (nk2 in nk or nk in nk2)]
    if len(hits) == 1:
        return hits[0]
    opt_hits = {b for o, b in by_opt.items() if o and (o in nk or nk in o)}
    if len(opt_hits) == 1:
        return opt_hits.pop()
    if "무당" in nk or "없음" in nk or "유보" in nk:
        return BLOCK_NONE if BLOCK_NONE in blocks else None
    if "군소" in nk or "기타" in nk:
        return BLOCK_MINOR if BLOCK_MINOR in blocks else None
    return None


def _average_rows(rows: list[dict[str, float]], options: list[str]) -> dict[str, float]:
    """여러 행의 평균(셀 정보가 없는 응답자용 폴백)."""
    if not rows:
        return {o: 0.0 for o in options}
    acc = {o: 0.0 for o in options}
    for row in rows:
        for o in options:
            acc[o] += float(row.get(o, 0.0))
    n = float(len(rows))
    return {o: v / n for o, v in acc.items()}


def _direction_summary(table: dict) -> dict:
    """블록×견제방향 — 표 기준 앵커 일관성 보조 지표.

    견제 문항(있다면)의 조건부 행에서 "여당"·"야당" 보기 질량을 블록별로
    평균한다. 정당 지지 블록과 견제 방향이 표 안에서 어느 정도로 갈리는지
    보여준다(개인 수준 계측은 5단계의 앵커 불일치율이 담당).
    """
    contest_qid = None
    for qid in table["questions"]["conditional"]:
        if table["roles"].get(qid) == ROLE_CONTEST:
            contest_qid = qid
            break
    if not contest_qid:
        return {}
    out: dict[str, dict[str, float]] = {}
    for block in table["blocks"]:
        sums = {DIRECTION_RULING[0]: 0.0, DIRECTION_OPPOSITION[0]: 0.0,
                DIRECTION_OTHER: 0.0}
        n = 0
        for row in table["cells"].values():
            probs = (row.get("blocks", {}).get(block, {}) or {}).get(contest_qid)
            if not probs:
                continue
            n += 1
            for opt, p in probs.items():
                if any(m in str(opt) for m in DIRECTION_RULING):
                    sums[DIRECTION_RULING[0]] += float(p)
                elif any(m in str(opt) for m in DIRECTION_OPPOSITION):
                    sums[DIRECTION_OPPOSITION[0]] += float(p)
                else:
                    sums[DIRECTION_OTHER] += float(p)
        if n:
            out[block] = {k: round(v / n, 4) for k, v in sums.items()}
    return out


# ---------------------------------------------------------------------------
# 표 파싱·검증
# ---------------------------------------------------------------------------
def parse_block_table(raw, cells=CELL_LABELS,
                      questions: list[dict] | None = None) -> dict:
    """LLM 원출력 → 검증된 표 dict.

    구조::

        {"cells": {셀: {"party": {보기: p},
                        "blocks": {블록: {qid: {보기: p}}}}},
         "cell_labels": [...], "overall_party": {보기: p},
         "fallback": {"party": {...}, "blocks": {...}},
         "blocks": {블록: [보기...]}, "block_of_option": {보기: 블록},
         "party_options": [...], "questions": {"party": qid,
                                               "conditional": [qid...]},
         "roles": {qid: 역할}, "direction": {블록: {"여당": p, ...}},
         "attempts": 0}

    셀 누락·행 누락·확률 합 불일치·보기 미매칭은 ValueError다
    (호출부가 최대 3회 재시도, 모두 실패하면 기존 경로 폴백).
    """
    obj = _loads_object(raw)
    cells = tuple(cells or CELL_LABELS)
    roles = detect_political_roles(questions)
    if not roles_are_usable(roles):
        raise ValueError("정치 블록 표: 정치 역할 2개 이상(정당 포함)이 필요합니다.")
    by_id = {str(q.get("id")): q for q in (questions or []) if isinstance(q, dict)}
    party_qid = next(qid for qid, r in roles.items() if r == ROLE_PARTY)
    party_q = by_id.get(party_qid)
    if party_q is None:
        raise ValueError("정치 블록 표: 정당 지지 문항을 찾을 수 없습니다.")
    cond_qids = [qid for qid, r in roles.items()
                 if r != ROLE_PARTY and qid in by_id]
    if not cond_qids:
        raise ValueError("정치 블록 표: 조건부 문항이 없습니다.")

    party_options = get_question_type("single").options_for(party_q)
    blocks = party_blocks(party_options)
    opt_block = block_of_option(blocks)

    outer = obj
    obj = _find_nested_cells(obj, cells)
    parsed_cells: dict[str, dict] = {}
    missing: list[str] = []
    for cell in cells:
        raw_cell = _find_cell_row(obj, cell)
        if raw_cell is None:
            missing.append(cell)
            continue
        raw_party = _pick_row(raw_cell, ("party", "정당", "정당지지", "정당_지지"))
        if raw_party is None:
            raise ValueError(f"정치 블록 표: {cell}의 party 행이 없습니다.")
        party_probs = _row_probs(party_q, raw_party, f"{cell} party")

        raw_blocks = _pick_row(raw_cell, ("blocks", "블록", "조건부",
                                          "conditional", "blocks_by_party"))
        if raw_blocks is None:
            raise ValueError(f"정치 블록 표: {cell}의 blocks 행이 없습니다.")
        block_rows: dict[str, dict[str, dict[str, float]]] = {}
        unresolved = []
        for key, val in raw_blocks.items():
            label = _resolve_block_key(key, blocks, opt_block)
            if label is None or not isinstance(val, dict):
                unresolved.append(str(key))
                continue
            block_rows.setdefault(label, {})
            for qid in cond_qids:
                raw_q = None
                digits = _qid_digits(qid)
                q_text = _norm_key(by_id[qid].get("text"))
                for qkey, qval in val.items():
                    if str(qkey).strip() == qid or _qid_digits(qkey) == digits:
                        raw_q = qval
                        break
                if raw_q is None and q_text:
                    # 모델이 문항 id 대신 문항 문장을 키로 쓴 경우.
                    for qkey, qval in val.items():
                        nk = _norm_key(qkey)
                        if nk and (nk in q_text or q_text in nk):
                            raw_q = qval
                            break
                if not isinstance(raw_q, dict):
                    continue
                block_rows[label][qid] = _row_probs(
                    by_id[qid], raw_q, f"{cell} {label} {qid}")
        for label in blocks:
            if label not in block_rows:
                raise ValueError(
                    f"정치 블록 표: {cell}에 블록 '{label}' 행이 없습니다"
                    f"(읽지 못한 키: {unresolved[:3]}).")
            for qid in cond_qids:
                if qid not in block_rows[label]:
                    raise ValueError(
                        f"정치 블록 표: {cell} '{label}'에 {qid} 행이 없습니다.")
        parsed_cells[cell] = {"party": party_probs, "blocks": block_rows}

    if missing:
        raise ValueError(
            "정치 블록 표: 셀 누락 — " + ", ".join(missing[:4])
            + (" 등" if len(missing) > 4 else ""))

    # 전체(마진) 행 — 셀 가중합을 검증할 기준이다. 없으면 표를 쓰지 않는다
    # (방향이 검증되지 않은 표가 조용히 Q2를 결정하던 결함 — 이슈 #64).
    raw_margin = _find_margin_row(obj) or _find_margin_row(outer)
    raw_margin_party = (_pick_row(raw_margin,
                                  ("party", "정당", "정당지지", "정당_지지"))
                         if raw_margin is not None else None)
    if raw_margin_party is None and raw_margin:
        # 모델이 "party" 래포 없이 보기→확률로 바로 준 경우.
        if any(_norm_key(k) in {_norm_key(o) for o in party_options}
               for k in raw_margin):
            raw_margin_party = raw_margin
    if not isinstance(raw_margin_party, dict):
        raise ValueError(
            "정치 블록 표: 전체(마진) 행이 없습니다 — 셀 가중합을 검증할 수 "
            "없어 표를 쓰지 않습니다.")
    overall_party = _row_probs(party_q, raw_margin_party, "전체")

    # 셀 정보가 없는 응답자용 폴백 = 셀 평균
    fallback_party = _average_rows([c["party"] for c in parsed_cells.values()],
                                   party_options)
    fallback_blocks: dict[str, dict[str, dict[str, float]]] = {}
    for label in blocks:
        fallback_blocks[label] = {}
        for qid in cond_qids:
            options = get_question_type("single").options_for(by_id[qid])
            rows = [c["blocks"].get(label, {}).get(qid, {})
                    for c in parsed_cells.values()]
            fallback_blocks[label][qid] = _average_rows(rows, options)

    table = {
        "cells": parsed_cells,
        "cell_labels": list(cells),
        "overall_party": overall_party,
        "fallback": {"party": fallback_party, "blocks": fallback_blocks},
        "blocks": {k: list(v) for k, v in blocks.items()},
        "block_of_option": dict(opt_block),
        "party_options": list(party_options),
        "questions": {"party": party_qid, "conditional": list(cond_qids)},
        "roles": dict(roles),
        "attempts": 0,
    }
    table["direction"] = _direction_summary(table)
    return table


def parse_margin_row(raw, questions: list[dict] | None = None
                     ) -> dict[str, float]:
    """별도 마진 추출 원출력 → 검증된 {보기: 확률}.

    `{"전체": {"party": {...}}}` 형태를 기본으로 받되, 래퍼가 한 단계
    더 있거나 최상위가 보기→확률인 경우도 읽는다. 합·미매칭 검증은 표
    파싱과 같은 규칙(`_row_probs`)이다 — 실패하면 ValueError(재시도·폴백).
    """
    roles = detect_political_roles(questions)
    by_id = {str(q.get("id")): q for q in (questions or []) if isinstance(q, dict)}
    party_qid = next((qid for qid, r in roles.items() if r == ROLE_PARTY), None)
    party_q = by_id.get(party_qid) if party_qid else None
    if not isinstance(party_q, dict):
        raise ValueError("마진 추출: 정당 지지 문항을 찾을 수 없습니다.")
    obj = _loads_object(raw)
    row = _find_margin_row(obj)
    if row is None:
        inner = _find_nested_cells(obj, CELL_LABELS)
        if inner is not obj:
            row = _find_margin_row(inner)
    raw_party = None
    if isinstance(row, dict):
        raw_party = _pick_row(row, ("party", "정당", "정당지지", "정당_지지"))
    options = get_question_type("single").options_for(party_q)
    norm_options = {_norm_key(o) for o in options}
    if raw_party is None and isinstance(row, dict) and any(
            _norm_key(k) in norm_options for k in row):
        raw_party = row          # "전체" 아래에 party 래퍼 없이 보기→확률
    if raw_party is None and any(_norm_key(k) in norm_options for k in obj):
        raw_party = obj          # 최상위가 바로 보기→확률
    if not isinstance(raw_party, dict):
        raise ValueError("마진 추출: 전체(마진) 행에서 정당 분포를 찾지 "
                         "못했습니다.")
    return _row_probs(party_q, raw_party, "마진")


# ---------------------------------------------------------------------------
# 마진 정합 — 셀 행을 전체 분포에 맞춰 비율 보정 (이슈 #64)
# ---------------------------------------------------------------------------
def combine_margin_rows(rows: list[dict] | None,
                        options: list[str] | None = None
                        ) -> tuple[dict, dict]:
    """여러 회차 마진 추정 → 보기별 중앙값(2표본이면 평균) 목표 + 계측.

    중앙값을 쓰는 이유: 회차 간 산포가 큰 보기(모델이 조사 수치를 확신하지
    못하는 보기)에서 평균이 한 회차의 튐에 끌리지 않게 하기 위함이다.

    Returns:
        (target, info). target은 합 1로 정규화된 {보기: 확률}. info는
        {"표본 수", "회차", "중앙값", "산포", "사용"}.
    """
    rows = [r for r in (rows or []) if isinstance(r, dict) and r]
    if not rows:
        return {}, {"표본 수": 0, "사용": "없음"}
    opts = list(options or sorted({str(o) for r in rows for o in r}))
    med: dict[str, float] = {}
    spread: dict[str, float] = {}
    for o in opts:
        vals = sorted(float(r.get(o, 0.0) or 0.0) for r in rows)
        n = len(vals)
        med[o] = (vals[n // 2] if n % 2
                  else (vals[n // 2 - 1] + vals[n // 2]) / 2.0)
        spread[o] = round(vals[-1] - vals[0], 4)
    target = _normalize(med)
    info = {
        "표본 수": len(rows),
        "회차": [{str(o): round(float(v), 4) for o, v in r.items()}
                 for r in rows],
        "중앙값": {o: round(float(v), 4) for o, v in target.items()},
        "산포": spread,
        "사용": "중앙값",
    }
    return target, info


# ---------------------------------------------------------------------------
# 무당·유보 목표 보정 (이슈 #68)
#
# 7차 검증에서 Q2 무당·유보가 실측보다 10%p 넘게 낮게 잡히자, 그 부족분이
# 민주·국힘을 비례 팽창시켜 Q2 TVD를 키웠다. 원인은
# 유보 상한이 아니라 **IPF 목표값**이었다(유보 상한은 정당 문항의 무당을
# 건드리지 않는다 — `apply_reserve_cap`의 `only_nonopinion_substantive`).
# 표의 셀 정당 행을 셀 비중으로 가중한 무당은 31.4%였는데, 별도 마진 추출이
# 11%를 내면서 그 열을 20%p 끌어내렸다.
#
# 두 추정은 편향 방향이 반대다:
#   · 별도 추출(무조건부 회상)은 정당 지지율 합을 100에 맞추느라 무당을
#     **잔여로 계산해 과소** 쪽으로 기운다(7차 8·14 → 중앙값 11, 표 행 12).
#   · 표 셀가중(조건부 구조)은 셀마다 행 합이 1이라 무당을 **과대** 쪽으로
#     기운다(7차 31.4).
# 어느 쪽도 실측을 알 수 없으므로 두 추정을 평균해 편향을 상쇄한다. 무당·유보
# **외** 보기는 7차에서 얻은 방향 교정을 보존하도록 (1−u)에 비례해
# 스케일한다(IPF가 다시 목표에 맞춘다).
#
# 11차: 가중을 추출 0.25 · 표 0.75로 옮겼다. 8~10차 네 번의 실행에서 **최종
# 무당·유보는 적용 목표를 한 번도 빗나가지 않고 매번 웃돌았고**(표 셀가중
# 무당이 목표보다 많게 나오는 셈), 목표를 추출 쪽으로 끌어내릴수록 실현도
# 같이 내려가 실측에서 멀어졌다. 두 추정의 편향 크기를 같은 것으로 보는
# 0.5는 그 증거와 맞지 않으므로, 조건부 구조 쪽에 무게를 둔다(추출 쪽을
# 완전히 버리지는 않는다 — 표 셀가중은 회차 변동이 크다).
#
# 벤치마크 수치를 넣지 않는다(tests/forbidden_tokens.txt 가드 유지).
# ---------------------------------------------------------------------------
UNDECIDED_BLEND_WEIGHT = 0.25

# 비율 하한/상한 여유 (확률 1 기준).
UNDECIDED_EPS = 1e-9


def cell_weighted_party(table: dict | None,
                        weights: dict | None = None) -> dict[str, float]:
    """표의 셀 정당 행을 셀 비중으로 가중한 분포 (IPF `보정 전`과 같은 정의).

    `reconcile_party_margin`의 집계와 같은 규칙을 쓴다: 셀 행을 합 1로
    정규화한 뒤, 실제 응답자 셀 비중(없으면 균등)으로 가중해 더한다.
    두 경로가 어긋나면 계측이 거짓말을 하므로 테스트가 이 일치를 고정한다.

    Args:
        table:   `parse_block_table` 반환값.
        weights: {셀: 인원}. 없거나 모두 0이면 셀을 균등 가중한다.

    Returns:
        {보기: 비중}. 표·보기가 없으면 빈 dict.
    """
    if not isinstance(table, dict):
        return {}
    cells = table.get("cells") or {}
    options = [str(o) for o in (table.get("party_options") or [])]
    if not cells or not options:
        return {}
    given = {str(k): float(v or 0.0) for k, v in (weights or {}).items()}
    w = {c: max(0.0, given.get(c, 0.0)) for c in cells}
    total_w = sum(w.values())
    if total_w <= 0:
        w = {c: 1.0 for c in cells}
        total_w = float(len(w))
    w = {c: v / total_w for c, v in w.items()}
    out = {o: 0.0 for o in options}
    for cell, row in cells.items():
        probs = _normalize({o: float(((row.get("party") or {}).get(o, 0.0)) or 0.0)
                            for o in options})
        for o in options:
            out[o] += w[cell] * probs.get(o, 0.0)
    return out


def blend_undecided_margin(target: dict | None,
                           table_dist: dict | None,
                           options: list[str] | None = None,
                           weight: float = UNDECIDED_BLEND_WEIGHT
                           ) -> tuple[dict, dict]:
    """무당·유보 목표를 `별도 추출`과 `표 셀가중`의 산술평균으로 보정한다.

    무당·유보 보기만 평균값으로 옮기고, 나머지 보기는 그 나머지(1−u)에
    비례해 스케일한다 — 상대 구조(민주:국힘:군소)는 그대로다.

    Args:
        target:     별도 추출 중앙값 {보기: 확률} (합 1 권장 — 내부에서 정규화).
        table_dist: `cell_weighted_party` 결과.
        options:    유효 보기 목록. 없으면 target의 키를 쓴다.
        weight:     별도 추출 쪽 가중치(0~1). 기본 `UNDECIDED_BLEND_WEIGHT`
                    (11차: 0.25 — 표 셀가중 쪽에 무게).

    Returns:
        (new_target, info). info:
        {"적용됨", "사유", "가중", "별도 추출", "표 셀가중", "적용",
         "변화(%p)", "무당 보기"}
        표에 무당 질량이 없거나 별도 추출 무당이 0이면 **아무것도 바꾸지
        않는다**(조용한 창작 금지) — target을 정규화한 사본을 그대로 돌려준다.
    """
    dist = {str(o): float(v or 0.0) for o, v in (target or {}).items()}
    info: dict = {"적용됨": False, "사유": "", "가중": round(float(weight), 4),
                  "별도 추출": 0.0, "표 셀가중": 0.0, "적용": 0.0,
                  "변화(%p)": 0.0, "무당 보기": []}
    if not dist:
        info["사유"] = "목표 없음"
        return dist, info
    dist = _normalize(dist)
    opts = [str(o) for o in (options or dist.keys())]
    und = [o for o in opts if o in dist and is_none_option(o)]
    info["무당 보기"] = list(und)
    if not und:
        info["사유"] = "무당·유보 보기 없음"
        return dist, info
    u_sep = sum(dist[o] for o in und)
    u_table = sum(max(0.0, float((table_dist or {}).get(o, 0.0) or 0.0))
                  for o in und)
    info["별도 추출"] = round(u_sep, 6)
    info["표 셀가중"] = round(u_table, 6)
    info["적용"] = round(u_sep, 6)
    if u_sep <= UNDECIDED_EPS:
        info["사유"] = "별도 추출 무당 없음"
        return dist, info
    if u_table <= UNDECIDED_EPS:
        info["사유"] = "표에 무당 질량 없음"
        return dist, info
    if u_sep >= 1.0 - UNDECIDED_EPS:
        info["사유"] = "무당이 전체 분포"
        return dist, info
    w = min(max(float(weight), 0.0), 1.0)
    applied = w * u_sep + (1.0 - w) * u_table
    applied = min(max(applied, UNDECIDED_EPS), 1.0 - UNDECIDED_EPS)
    if abs(applied - u_sep) <= UNDECIDED_EPS:
        info["사유"] = "변화 없음"
        return dist, info
    scale = (1.0 - applied) / (1.0 - u_sep)
    out: dict[str, float] = {}
    for o, v in dist.items():
        out[o] = applied * (v / u_sep) if o in und else v * scale
    out = _normalize(out)
    info["적용됨"] = True
    info["적용"] = round(sum(out[o] for o in und), 6)
    info["변화(%p)"] = round((info["적용"] - info["별도 추출"]) * 100.0, 2)
    info["사유"] = "혼합 적용"
    return out, info


def reconcile_party_margin(table: dict | None, weights: dict | None = None,
                           tol: float = MARGIN_TOL,
                           max_iter: int = MARGIN_MAX_ITER,
                           target: dict | None = None
                           ) -> tuple[dict, dict]:
    """표의 셀별 정당 행을 응답자 셀 비중으로 가중해 **전체(마진)** 에 맞춘다.

    IPF(반복 비율 맞춤) — 각 셀 행의 합은 1로 유지하고, 보기별 열 질량만
    마진에 맞춘다. 진보 셀 민주 우세 같은 **셀 내부 상대 구조는 보존**된다.

    Args:
        table:   `parse_block_table` 반환값.
        weights: {셀: 인원} — 실제 응답자(personas)의 셀 분포를 넘긴다.
                 없거나 모두 0이면 셀을 균등 가중한다.
        tol:     허용 편차(확률 1 기준).
        max_iter: 반복 상한.
        target:  목표 마진(확률). 주어지면 표의 "전체" 행 대신 이 값을 쓴다
                 (별도 마진 추출 — 이슈 #66). 표에 "전체" 행이 없으면 여전히
                 보정하지 않는다(마진 없는 표는 쓰지 않는다는 불변식).

    Returns:
        (new_table, info). info는 계측용:
        {"적용": bool, "셀 가중": {...}, "보정 전": {...}, "목표": {...},
         "보정 후": {...}, "반복": n, "최대편차": d, "수렴": bool}

    마진 행이 없는 표(구버전)면 보정 없이 입력을 그대로 돌린다.
    질량이 없는 보기는 창작하지 않는다(그 열은 0으로 남는다).
    """
    if not isinstance(table, dict) or not table.get("cells"):
        return table, {"적용": False, "사유": "표 없음"}
    table_target = table.get("overall_party") or {}
    options = [str(o) for o in (table.get("party_options") or [])]
    if not options or not table_target:
        return table, {"적용": False, "사유": "전체(마진) 행 없음"}
    source = "표 행"
    target_raw = table_target
    if isinstance(target, dict) and target and any(
            float(v or 0.0) > 0.0 for v in target.values()):
        target_raw = target
        source = "별도 추출"

    cells = table["cells"]
    given = {str(k): float(v or 0.0) for k, v in (weights or {}).items()}
    w = {c: max(0.0, given.get(c, 0.0)) for c in cells}
    total_w = sum(w.values())
    if total_w <= 0:
        w = {c: 1.0 for c in cells}
        total_w = float(len(w))
    w = {c: v / total_w for c, v in w.items()}

    target = _normalize({o: float(target_raw.get(o, 0.0) or 0.0)
                         for o in options})
    rows = {c: _normalize({o: float(((cells[c].get("party") or {}).get(o, 0.0))
                           or 0.0) for o in options})
            for c in cells}

    def aggregate():
        return {o: sum(w[c] * rows[c].get(o, 0.0) for c in rows)
                for o in options}

    before = aggregate()
    deviation = max(abs(before[o] - target[o]) for o in options)
    iterations = 0
    for iterations in range(1, max_iter + 1):
        for o in options:
            current = sum(w[c] * rows[c].get(o, 0.0) for c in rows)
            if target[o] <= 0.0:
                factor = 0.0
            elif current <= 0.0:
                continue          # 질량이 없으면 만들지 않는다
            else:
                factor = target[o] / current
            if abs(factor - 1.0) > 1e-12:
                for c in rows:
                    rows[c][o] = rows[c].get(o, 0.0) * factor
        for c in rows:
            rows[c] = _normalize(rows[c])
        after = aggregate()
        deviation = max(abs(after[o] - target[o]) for o in options)
        if deviation <= tol:
            break
    after = aggregate()

    new_cells = {}
    for c, row in cells.items():
        new_row = dict(row)
        new_row["party"] = {o: rows[c].get(o, 0.0) for o in options}
        new_cells[c] = new_row
    new_table = dict(table)
    new_table["cells"] = new_cells
    fallback = dict(table.get("fallback") or {})
    fallback["party"] = _normalize({o: after[o] for o in options})
    new_table["fallback"] = fallback
    info = {
        "적용": True,
        "목표 출처": source,
        "셀 가중": {c: round(w[c], 4) for c in w},
        "보정 전": {o: round(before[o], 4) for o in options},
        "목표": {o: round(target[o], 4) for o in options},
        "보정 후": {o: round(after[o], 4) for o in options},
        "반복": int(iterations),
        "최대편차": round(deviation, 4),
        "수렴": bool(deviation <= tol),
        # 마진에는 있는데 어느 셀에도 질량이 없어 만들 수 없는 보기(창작 금지).
        "질량없는 보기": [o for o in options
                        if target[o] > 0
                        and sum(w[c] * rows[c].get(o, 0.0) for c in rows) <= 0],
    }
    if source != "표 행":
        # 별도 추출 목표와 표 자체 "전체" 행이 얼마나 어긋났는지 — 표 행이
        # 셀과의 일관성에 눌린 정도를 보여주는 계측이다.
        row_probs = _normalize({o: float(table_target.get(o, 0.0) or 0.0)
                                for o in options})
        info["표 행"] = {o: round(row_probs[o], 4) for o in options}
        info["표 행 최대편차"] = round(
            max(abs(row_probs[o] - target[o]) for o in options), 4)
    new_table["margin_reconcile"] = info
    return new_table, info


# ---------------------------------------------------------------------------
# 샘플링
# ---------------------------------------------------------------------------
def _normalize(probs: dict[str, float] | None) -> dict[str, float]:
    probs = probs or {}
    total = sum(float(v) for v in probs.values())
    if total <= 0:
        return {o: 1.0 / len(probs) for o in probs} if probs else {}
    return {o: float(v) / total for o, v in probs.items()}


def _pick(probs: dict[str, float] | None, rng: random.Random) -> str:
    dist = _normalize(probs)
    if not dist:
        return ""
    r = rng.uniform(0.0, 1.0)
    upto = 0.0
    for k, v in dist.items():
        upto += v
        if r <= upto:
            return k
    return next(reversed(dist))


def sample_from_block(table: dict, cell: str | None, rng: random.Random,
                      adjust=None) -> dict:
    """한 응답자를 표에서 샘플링한다 — 정당 먼저, 나머지는 그 블록 행에서.

    Args:
        table:  parse_block_table 반환값.
        cell:   응답자 셀 라벨("높음×진보") 또는 None(셀 평균 폴백).
        rng:    난수 생성기(호출 순서가 곧 난수 소비 순서 — 결정적).
        adjust: 선택 훅 `f(qid, probs) -> probs`. 상한(유보·군소) 배선에 쓴다.
                정당 문항에도, 조건부 문항에도 같은 규칙으로 불린다.

    Returns:
        {"answers": {qid: 답}, "probs": {qid: 분포}, "block": 블록 라벨,
         "cell": 셀 라벨 또는 None, "cell_fallback": bool}
    """
    cell_fallback = False
    row = table["cells"].get(cell) if cell else None
    if row is None:
        row = table["fallback"]
        cell_fallback = True
    adjust = adjust or (lambda _qid, probs: probs)

    party_qid = table["questions"]["party"]
    party_probs = dict(row["party"])
    party_probs = adjust(party_qid, party_probs) or party_probs
    party_ans = _pick(party_probs, rng)
    block = table["block_of_option"].get(party_ans)
    if block is None:
        block = BLOCK_NONE if BLOCK_NONE in table["blocks"] else next(
            iter(table["blocks"]), BLOCK_NONE)

    answers: dict[str, str] = {party_qid: party_ans}
    probs_out: dict[str, dict[str, float]] = {party_qid: party_probs}
    for qid in table["questions"]["conditional"]:
        cond = (row.get("blocks", {}).get(block, {}) or {}).get(qid)
        if not cond:
            # 방어 폴백: 이 블록·문항 행이 없으면 셀 평균 행을 쓴다.
            cond = (table["fallback"]["blocks"].get(block, {}) or {}).get(qid, {})
        cond = dict(cond or {})
        cond = adjust(qid, cond) or cond
        answers[qid] = _pick(cond, rng)
        probs_out[qid] = cond

    return {"answers": answers, "probs": probs_out, "block": block,
            "cell": cell, "cell_fallback": cell_fallback}


# ---------------------------------------------------------------------------
# 계측·표시용 요약
# ---------------------------------------------------------------------------
def _compact_table(table: dict | None) -> dict | None:
    """표 원본의 소수 4자리 요약 (재현용 — 계측 저장 크기를 줄인다).

    0인 보기는 빼둔다(복원 시 0으로 본다). 전체 행을 그대로 쓰면 셀 9개 ×
    블록 4개 × 문항 3개에서 10KB를 넘어 프로젝트 상태·엑셀 메타에 부담이 된다.
    """
    if not isinstance(table, dict) or not table.get("cells"):
        return None
    cells = {}
    for cell, row in table["cells"].items():
        cells[cell] = {
            "party": {o: round(float(p), 4) for o, p in row["party"].items()
                      if float(p) > 0},
            "blocks": {
                b: {qid: {o: round(float(p), 4) for o, p in probs.items()
                          if float(p) > 0}
                    for qid, probs in rows.items()}
                for b, rows in row["blocks"].items()
            },
        }
    return {"cells": cells, "blocks": table.get("blocks"),
            "overall": {o: round(float(p), 4)
                        for o, p in (table.get("overall_party") or {}).items()
                        if float(p) > 0},
            "questions": table.get("questions")}


# 표 원본을 계측에 넣는 최대 크기(문자). 넘으면 정당 행만 남긴다.
# 실제(조밀한) 표는 9셀 × 블록 4 × 문항 3에서 12~15KB 정도다 — 프로젝트 상태·
# 엑셀 메타(셀 한도 5만 자)에 들어가지만, 보기·문항이 훨씬 많은 정치 설문에서
# 무한정 커지지 않도록 상한을 둔다(넘으면 "표 생략 사유"만 남긴다).
TABLE_JSON_MAX_CHARS = 20000


def summarize_political_block(log: dict | None) -> dict:
    """전략 로그 → `gen_estimation["정치 블록 표"]` 요약 dict."""
    log = log or {}
    used = bool(log.get("used"))
    blocks = log.get("block_counts") or {}
    party_dist: dict[str, dict[str, float]] = {}
    for cell, dist in (log.get("party_dist") or {}).items():
        if not isinstance(dist, dict) or not dist:
            continue
        party_dist[cell] = {str(o): round(float(p), 4)
                            for o, p in dist.items() if float(p or 0) > 0}
    summary = {
        "사용": used,
        "상태": str(log.get("status") or ("사용" if used else "미적용")),
        "시도": int(log.get("attempts") or 0),
        "셀 수": int(log.get("cells") or 0),
        "응답자": int(log.get("respondents") or 0),
        "셀 없음 폴백": int(log.get("cell_fallback") or 0),
        "블록별 응답자": {str(k): int(v) for k, v in blocks.items()},
        "셀별 정당 분포": party_dist,
        "블록×견제방향": log.get("direction") or {},
        "마진 보정": log.get("margin") or {},
        "마진 추정": log.get("margin_estimation") or {},
        "표": None,
    }
    if used:
        compact = _compact_table(log.get("table"))
        if compact is not None:
            size = len(json.dumps(compact, ensure_ascii=False))
            if size <= TABLE_JSON_MAX_CHARS:
                summary["표"] = compact
            else:
                summary["표 생략 사유"] = f"표 크기 {size}자 > {TABLE_JSON_MAX_CHARS}자"
    if not used and log.get("error"):
        summary["오류"] = str(log.get("error"))[:200]
    return summary

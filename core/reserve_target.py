"""문항별 유보 목표 추정 (9차 캘리브레이션 — 피주임).

## 문제

유보 확률 상한(`core/reserve_cap.py`)은 지금까지 **관심도 티어 고정값**으로만
걸렸다. 순수 유보는 '낮음'에만 0.20, 복합 라벨은 0.20/0.14/0.10. 티어 값은
문항과 무관한 하나의 구조 가정이라, 모델이 어떤 문항의 유보를 크게 추정하면
상한을 걸어도 실측보다 높게 남는다(684호 8차 재실행: 상한 전 모델 원 유보
평균 0.32 → 상한 후 0.17, 그런데 두 문항의 최종 유보는 실측보다 +6~8%p).

같은 상한 아래에서도 유보가 적정하게 나온 문항이 있었다. 차이는 개인
속성이 아니라 **문항 내용**(쟁점의 확정성·기술성·쟁점화 정도)이다. 관심도
축만으로는 이 차이를 표현할 수 없다.

## 접근

문항마다 "전국 응답자의 보기별 분포"를 **응답자 없이** 한 번 추정시켜, 유보
보기가 차지하는 비중 목표를 얻는다. 앱의 정치 블록 '마진 별도 추출'(이슈
#66)과 같은 설계다 — 표·페르소나와 분리해 모집단 모수를 먼저 정하고, 그
목표를 셀·개인 보정의 기준값으로 쓴다.

이 모듈이 정하는 것은 두 가지다.

1. **수준(level)**: 문항별 목표 비중. 상한이 모든 응답자에게 걸릴 때 모집단
   유보 비중의 기대값이 이 값이 된다.
2. **모양(shape)**: 관심도 티어별 상대 배율(저관여일수록 유보↑). 배율은
   관심도 주변분포(`config.POLITICAL_INTEREST_DIST`)로 정규화해서 가중평균이
   1이 되게 만든다. 그래서 수준은 목표가, 모양은 기존 구조 가정이 담당한다.

## 원칙

- 순수 함수. LLM 호출·파일·전역 상태·난수 없음. 프롬프트 문자열과 파싱만
  담당하고, 호출은 `core/strategies.py`의 `estimate_reserve_targets`가 한다.
- 벤치마크 수치를 코드에 넣지 않는다. 목표는 실행 시 모델이 추정한다
  (tests/forbidden_tokens.txt 가드 참고).
- 추출 실패를 조용히 다른 값으로 대체하지 않는다. 빈 목표를 돌려주면
  호출부는 기존(티어 고정) 동작을 그대로 쓴다.
"""

from __future__ import annotations

import json

from .party_balance import is_party_question
from .question_types import get_question_type
from .reserve_cap import (composite_labels, is_composite_label,
                          is_reserve_option)

# 프롬프트 식별 표지 — 테스트·계측에서 다른 프롬프트와 구분한다.
RESERVE_TARGET_MARKER = "[문항별 유보 목표 추정]"

# 독립 추정 횟수. 2회로 두고 **큰 값**을 쓴다(아래 combine 참고).
RESERVE_TARGET_SAMPLES = 2

# 목표 허용 범위(비중). 0이나 1에 가까운 추정은 상한을 사실상 끄거나
# 전부 눌러 버리므로 구조적 하한·상한 안으로 자른다.
RESERVE_TARGET_MIN = 0.02
RESERVE_TARGET_MAX = 0.45

# 관심도 티어 모양값(정규화 전 상대 배율). 구조 가정: 저관여일수록
# 의견을 유보할 확률이 높다. 값 자체는 벤치마크가 아니라 단조 관계만 담는다.
LEVEL_SHAPE = {"낮음": 1.45, "보통": 0.90, "높음": 0.55}
DEFAULT_LEVEL_SHAPE = 1.0


# ---------------------------------------------------------------------------
# 대상 문항·보기
# ---------------------------------------------------------------------------
def target_options(q: dict) -> list[str]:
    """이 문항에서 '유보 목표'가 가리키는 보기 목록(원래 순서).

    - 순수 유보('잘 모르겠다(의견 유보)' 등): 상한 대상.
    - 복합 라벨('어느 쪽도 아니다 / 잘 모르겠다(의견 유보)'): 상한 대상.
    실질 비의견('지지하는 정당 없다 / 잘 모르겠다', '해당 없음') 단독 보기는
    실제 응답 범주이므로 목표 대상이 아니다.
    """
    if not isinstance(q, dict):
        return []
    qtype = get_question_type(str(q.get("type") or "single"))
    try:
        opts = qtype.options_for(q)
    except Exception:
        return []
    return [o for o in opts
            if is_reserve_option(o) or is_composite_label(o)]


def target_questions(questions: list[dict] | None,
                     skip_party: bool = True) -> list[dict]:
    """유보 목표를 추정할 문항만 고른다.

    선택형이면서 유보 보기(순수·복합)가 있고, 정당 지지 문항은 제외한다
    (무당은 실제 응답 범주이고 표·마진 목표가 다룬다 — 이슈 #68).
    """
    out: list[dict] = []
    seen: set[str] = set()
    for q in questions or []:
        if not isinstance(q, dict):
            continue
        qid = str(q.get("id") or "")
        if not qid or qid in seen:
            continue
        try:
            qtype = get_question_type(str(q.get("type") or "single"))
        except Exception:
            continue
        if not qtype.is_choice:
            continue
        if skip_party and is_party_question(q):
            continue
        if not target_options(q):
            continue
        out.append(q)
        seen.add(qid)
    return out


# ---------------------------------------------------------------------------
# 프롬프트
# ---------------------------------------------------------------------------
def _options_block(q: dict) -> str:
    qtype = get_question_type(str(q.get("type") or "single"))
    try:
        opts = qtype.options_for(q)
    except Exception:
        opts = [str(o) for o in (q.get("options") or [])]
    return "\n".join(f"   {i + 1}) {o}" for i, o in enumerate(opts))


def build_reserve_target_prompt(questions: list[dict],
                                variant: int = 0) -> str:
    """문항별 '전국 응답자 분포'를 따로 추정하는 프롬프트.

    Args:
        questions: 대상 문항 목록(`target_questions`로 거른 것).
        variant: 회차(0부터). 0이 아니면 독립 추정을 알리는 한 줄이 붙어
                 프롬프트·캐시 키가 달라진다(2회 표본 확보).

    Returns:
        프롬프트 문자열. 대상 문항이 없으면 ValueError.
    """
    qs = [q for q in (questions or []) if isinstance(q, dict)]
    if not qs:
        raise ValueError("유보 목표 추출: 대상 문항이 없습니다.")
    blocks = []
    for q in qs:
        text = str(q.get("text") or "").strip()
        blocks.append(f"[{q.get('id')}] {text}\n  보기:\n{_options_block(q)}")
    qblock = "\n\n".join(blocks)
    repeat = ""
    if variant:
        repeat = (
            f"\n(같은 추정의 {variant + 1}회차입니다. 다른 회차 결과는 보지 못한 "
            "상태로 독립적으로 추정하세요.)")
    return f"""당신은 한국 여론조사 방법론 전문가입니다.
아래 문항들에 대해, 응답자를 성별·연령·지역·성향 등으로 나누지 않은
**전국 성인 전체**의 보기별 응답 분포를 문항마다 하나씩 추정하세요.{repeat}

{RESERVE_TARGET_MARKER}

[문항]
{qblock}

[요구]
1) 이 조사 시점과 가장 가까운 공개 조사에서 **같은 문항·같은 보기**의 분포를
   알고 있으면 그 수치를 근거로 쓰세요. 모르면 이 문항의 쟁점 성격(얼마나
   확정된 사안인지, 법·기술적으로 어려운지, 얼마나 쟁점화됐는지)과 최근
   추세로 추정하세요.
2) "잘 모르겠다 / 의견 유보" 같은 유보 보기는 실제 응답 범주입니다.
   어느 한쪽의 **잔여로 계산하지 마세요.** 이 문항에서 실제로 관측되는
   크기를 먼저 정하고 나머지를 나누세요. 0으로 만들지도, 불확실성을 이유로
   부풀리지도 마세요. 같은 유보 보기라도 문항에 따라 실제 크기가 다릅니다.
3) 보기별 비중은 문항마다 합이 1이 되게 맞추세요.

[출력 형식]
JSON 객체로만 출력하세요. 설명이나 코드펜스 없이 아래 형식 그대로:
{{"<문항 id>": {{"<보기>": 0.46, "<보기>": 0.42, "<보기>": 0.12}}, ...}}

- 키는 위에 적힌 문항 id를 그대로 쓰세요.
- 보기 문자열은 위 보기 목록의 문자열을 그대로 복사하세요.
- 확률은 0~1 사이 실수로 쓰고, 문항마다 합을 1로 맞추세요."""


# ---------------------------------------------------------------------------
# 파싱·결합
# ---------------------------------------------------------------------------
def _loads_object(text: str) -> dict:
    """LLM 출력에서 JSON 객체 하나를 꺼낸다(코드펜스 허용).

    배열(`[...]`)은 받지 않는다. 페르소나별 분포추출 응답(JSON 배열)이
    이 프롬프트의 답으로 오면, 배열 안의 객체 하나를 모집단 분포로 읽어
    버릴 수 있기 때문이다 — 실패가 조용한 오염보다 낫다.
    """
    t = str(text or "").strip()
    for fence in ("```json", "```"):
        if t.startswith(fence):
            t = t[len(fence):].strip()
            if t.endswith("```"):
                t = t[: -3].strip()
    start, end = t.find("{"), t.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("JSON 객체를 찾을 수 없습니다.")
    head = t[:start]
    if head.rstrip().endswith("[") or head.count("[") > head.count("{"):
        raise ValueError("JSON 배열이 반환되었습니다(객체가 아닙니다).")
    data = json.loads(t[start: end + 1])
    if not isinstance(data, dict):
        raise ValueError("JSON 객체가 아닙니다.")
    return data


def _row_for(data: dict, qid: str, single: bool) -> dict | None:
    """문항 id에 해당하는 행을 찾는다(정확 일치 → 부분 일치 → 단일 폴백)."""
    for key, val in data.items():
        if str(key).strip() == qid and isinstance(val, dict):
            return val
    for key, val in data.items():
        if qid in str(key) and isinstance(val, dict):
            return val
    if single:
        dicts = [v for v in data.values() if isinstance(v, dict)]
        if len(dicts) == 1:
            return dicts[0]
    return None


def _scaled_row(row: dict) -> dict:
    """추정 행의 값 척도를 맞춘다.

    모델은 확률(0~1)로도, 백분율(0~100)로도 답한다.
    `probs_from_elicited`는 1을 넘는 값을 1로 잘라 버리므로(백분율 응답이
    전부 같은 질량이 된다) 여기서 먼저 합이 1이 되게 정규화한다. 유보 비중은
    비율이라 척도와 무관하지만, 잘리면 비율 자체가 망가진다.
    """
    nums: dict[str, float] = {}
    for key, val in (row or {}).items():
        try:
            nums[str(key)] = max(0.0, float(val or 0))
        except (TypeError, ValueError):
            continue
    total = sum(nums.values())
    if total <= 0:
        return {}
    if total > 1.0 + 1e-9:
        return {k: v / total for k, v in nums.items()}
    return nums


def parse_reserve_targets(raw: str, questions: list[dict]) -> dict[str, float]:
    """추정 출력 1건 → {문항 id: 유보 보기 비중(0~1)}.

    보기 문자열 매칭은 `probs_from_elicited`를 그대로 쓴다 — 보기 라벨이
    조금 달라도(공백·괄호·'/' 분할) 같은 규칙으로 붙고, 못 붙은 질량은
    분모에서 빠지지 않고 그대로 남는다. 유보 보기 질량 합을 전체 질량 합으로
    나눈 값이 목표다.
    """
    data = _loads_object(raw)
    out: dict[str, float] = {}
    single = len(questions) == 1
    for q in questions or []:
        qid = str(q.get("id") or "")
        row = _row_for(data, qid, single)
        if not row:
            continue
        row = _scaled_row(row)
        if not row:
            continue
        qtype = get_question_type(str(q.get("type") or "single"))
        try:
            probs, _unmatched = qtype.probs_from_elicited(q, row)
        except Exception:
            continue
        total = sum(max(0.0, float(v or 0)) for v in probs.values())
        if total <= 0:
            continue
        reserve_mass = sum(max(0.0, float(probs.get(o, 0) or 0))
                           for o in target_options(q))
        out[qid] = reserve_mass / total
    return out


def combine_reserve_targets(rows: list[dict], questions: list[dict],
                            low: float = RESERVE_TARGET_MIN,
                            high: float = RESERVE_TARGET_MAX,
                            ) -> tuple[dict[str, float], dict]:
    """회차별 목표 → 문항별 목표(큰 값)와 계측.

    두 회차 중 **큰 값**을 쓴다. 유보는 과소보다 과대가 안전하기 때문이다 —
    목표를 낮게 잡으면 그 문항의 유보를 필요 이상으로 눌러 실측보다 아래로
    내려갈 수 있지만, 높게 잡으면 기존(상한이 걸리지 않는) 동작에 가까울
    뿐이다.

    Returns:
        (targets, info)
        targets: {qid: 목표 비중}
        info: {"목표": {qid: %}, "불일치": {qid: %p}, "회차": [행 수...],
               "최대 불일치": %p}
    """
    values: dict[str, list[float]] = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        for qid, share in row.items():
            try:
                val = float(share)
            except (TypeError, ValueError):
                continue
            values.setdefault(str(qid), []).append(val)
    targets: dict[str, float] = {}
    pct: dict[str, float] = {}
    spread: dict[str, float] = {}
    for q in questions or []:
        qid = str(q.get("id") or "")
        vals = values.get(qid) or []
        if not vals:
            continue
        val = max(vals)
        val = min(float(high), max(float(low), val))
        targets[qid] = val
        pct[qid] = round(val * 100, 1)
        if len(vals) > 1:
            spread[qid] = round((max(vals) - min(vals)) * 100, 1)
    info = {
        "목표": pct,
        "불일치": spread,
        "회차": [len(r) for r in (rows or [])],
        "최대 불일치": (max(spread.values()) if spread else 0.0),
    }
    return targets, info


# ---------------------------------------------------------------------------
# 티어 모양 → 상한
# ---------------------------------------------------------------------------
def interest_weights(interest_dist: dict | None = None) -> dict[str, float]:
    """관심도 주변분포(정규화). 없으면 config의 3수준 분포를 쓴다."""
    if interest_dist is None:
        from config import POLITICAL_INTEREST_DIST as interest_dist
    dist = {str(k): float(v) for k, v in (interest_dist or {}).items()}
    total = sum(max(0.0, v) for v in dist.values())
    if total <= 0:
        return {}
    return {k: max(0.0, v) / total for k, v in dist.items()}


def shape_caps(target: float, interest_dist: dict | None = None,
               shape: dict[str, float] | None = None) -> dict[str, float]:
    """문항 목표(비중) → 관심도 수준별 상한.

    배율을 관심도 주변분포로 정규화해 **가중평균이 정확히 target**이 되게
    한다. 즉 상한이 모든 응답자에게 걸리는 경우 모집단 유보 비중의 기대값이
    목표와 같아진다.

    모양은 저관여일수록 큰 값(LEVEL_SHAPE)이다. 상한이 이미 유보 질량을
    누르고 있으므로 배율이 1보다 크면 그 수준은 상한이 덜 걸리는 쪽으로,
    작으면 더 걸리는 쪽으로 움직인다.
    """
    shape = dict(shape or LEVEL_SHAPE)
    weights = interest_weights(interest_dist)
    norm = sum(weights.get(level, 0.0) * float(shape.get(level,
                                                          DEFAULT_LEVEL_SHAPE))
               for level in shape)
    if norm <= 0:
        norm = 1.0
    caps: dict[str, float] = {}
    for level, mult in shape.items():
        cap = float(target) * float(mult) / norm
        caps[level] = min(1.0, max(0.0, cap))
    return caps


def cap_at_level(level: str | None, caps: dict[str, float],
                 fallback: float | None = None) -> float:
    """수준별 상한 조회. 모르는 수준이면 가중평균(없으면 fallback)."""
    if level is not None and str(level) in caps:
        return float(caps[str(level)])
    if fallback is not None:
        return float(fallback)
    weights = interest_weights()
    num = sum(weights.get(k, 0.0) * v for k, v in caps.items())
    den = sum(weights.get(k, 0.0) for k in caps)
    if den > 0:
        return num / den
    return sum(caps.values()) / len(caps) if caps else 0.0


# ---------------------------------------------------------------------------
# 계측
# ---------------------------------------------------------------------------
def realized_reserve_shares(rows: list[dict],
                            questions: list[dict] | None) -> dict[str, float]:
    """생성된 응답 행에서 문항별 유보 보기 비중(%)을 센다 — 계측 전용.

    목표와 실현을 나란히 두고 보기 위한 값이다. 응답을 고치거나 버리지
    않는다(순수 집계).
    """
    out: dict[str, float] = {}
    for q in target_questions(questions, skip_party=False):
        qid = str(q.get("id") or "")
        wanted = set(target_options(q))
        vals = [str((r or {}).get(qid, "") or "").strip()
                for r in (rows or []) if isinstance(r, dict)]
        vals = [v for v in vals if v]
        if not vals:
            continue
        hit = sum(1 for v in vals if v in wanted)
        out[qid] = round(hit / len(vals) * 100, 1)
    return out


def composite_target_options(q: dict) -> list[str]:
    """복합 라벨 보기만(계측·표시용)."""
    return composite_labels(
        get_question_type(str(q.get("type") or "single")).options_for(q))

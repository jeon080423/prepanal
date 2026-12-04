"""문항별 유보 목표 추정 (9차 캘리브레이션 — 피주임).

11차(2026-12-02): 목표를 그대로 쓰지 않고 **생성 결과의 실현 유보 비중과
평균**한다(`blend_reserve_targets`). 추출 목표는 유보를 잔여로 계산해
과소, 생성 결과(응답자별 추정)는 확신 없는 응답을 유보로 적어 과대 쪽으로
기울기 때문에, 편향 방향이 반대인 두 값을 중립적으로 평균한다 — 정치 블록의
무당·유보 목표 보정(`core/political_block.blend_undecided_margin`)과 같은
설계다. 자세한 배경은 `blend_reserve_targets` 참고.

12차(2026-12-02): 그 평균은 두 편향이 반대 방향일 때만 성립하므로,
**하향 보정 금지 안전장치**를 붙였다 — 평균이 추출 목표보다 낮아지면(예: 둘 다
과소) 평균을 버리고 추출 목표를 유지한다. 680호 비정치 Q5에서 이 경우가
확인됐다. 11차가 개선한 쪽(실현 > 추출)은 그대로 평균하므로 성과는 유지된다.

14차(2026-12-05): 정책 평가 문항(2점 척도·재질문 않음)은 추출이 중도·모름을
작게 보지만 생성 실현은 실측 수준에 가깝다(13차 685호 확인). 이 유형은
`hold_realized_qids`로 적용 목표를 실현 아래로 내리지 않는다 — 과소 추출된
목표로 좋은 실현 유보를 깎던 손해를 막는다. 판별은
`core/question_profile.py`, 배선은 `core/services.py`.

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
이 목표를 **어떻게 적용하는가**는 이 모듈의 일이 아니다. 9차는 응답자별 확률
상한의 수준으로 썼고(부작용 확인 — `docs`/run-log), 10차는 생성 후 집계 단계의
유보 비율 정규화(`core/reserve_alloc.py`)에 쓴다.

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
from .question_profile import (RESERVE_PROFILE_POLICY_EVALUATION,
                               classify_reserve_profile)
from .question_types import get_question_type
from .reserve_cap import (composite_labels, is_composite_label,
                          is_reserve_option)

# 프롬프트 식별 표지 — 테스트·계측에서 다른 프롬프트와 구분한다.
RESERVE_TARGET_MARKER = "[문항별 유보 목표 추정]"

# 14차 — 정책 평가 문항에만 붙는 유형 안내. 모델이 2점 평가 문항의
# '어느 쪽도 아니다 / 잘 모르겠다'를 잔여로 처리해 작게 추정하던 것을 겨냥한다.
# 수치는 넣지 않는다(구조·성격만 알린다).
POLICY_EVAL_HINT = (
    "  유형: 정부 정책 수행에 대한 2점 평가(찬반 강제 없음). 두 방향 중 어느 "
    "쪽도 고르지 않은 중도·모름 응답은 재질문 없이 그대로 남으므로, 잔여가 "
    "아니라 따로 크기를 정해야 하는 실제 응답 범주입니다.")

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
        block = f"[{q.get('id')}] {text}\n  보기:\n{_options_block(q)}"
        # 14차 — 정책 평가 문항만 유형을 알려 준다(다른 문항 프롬프트는 불변).
        if classify_reserve_profile(q) == RESERVE_PROFILE_POLICY_EVALUATION:
            block += "\n" + POLICY_EVAL_HINT
        blocks.append(block)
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


# ---------------------------------------------------------------------------
# 11차 — 목표 보정 (추출 목표 ↔ 생성 실현)
#
# 10차 1,000명 검증에서 문항별 유보 목표가 실측을 크게 밑돌았다(Q4·Q5·Q3).
# 목표에 맞춰 유보를 깎은 질량이 실질 보기로 배분되므로, 목표가 낮으면 그
# 문항의 의견 비중이 통째로 부풀어 MAE가 커진다. 반대로 생성 결과(응답자별
# 추정의 실현 유보)는 확신 없는 응답을 유보로 적어 과대 쪽으로 기운다 —
# 8~10차에서 문항별 실현 유보는 대체로 목표보다 높았고, 유보가 큰 문항에서는
# 실현이 실측 수준에 가까웠다.
#
# 두 값은 같은 모수를 재는 서로 다른 추정이고 편향 방향이 반대다. 그래서
# 한쪽을 정답으로 삼지 않고 산술평균을 쓴다(중립 가중 0.5). 벤치마크 수치를
# 코드에 넣지 않는다는 원칙은 그대로다 — 보정은 실행 중에 얻은 두 값만 쓴다.
# ---------------------------------------------------------------------------
#
# 12차 — 하향 보정 금지(방향 안전장치). 이 평균은 두 편향이 **반대 방향**일
# 때만 성립한다. 11차 비정치 일반 설문(680호)에서 8보기 자산 문항은 추출
# 7.0·실현 5.7로 **둘 다 과소**였고, 평균 6.3이 목표를 오히려 실측에서 더
# 멀어지게 끌어내렸다(실현 5.7 → 실측과 -9.3%p, 11차 이전보다 악화). 실제
# 값을 모르는 상태에서 두 추정의 방향을 판정할 방법은 없지만, 이 보정이
# 막으려는 손해는 한쪽뿐이다 — 목표를 **낮추면** 유보가 실질 보기로 배분되어
# 의견 비중이 부풀고(10차가 고친 손해), 높이면 상한이 덜 걸릴 뿐이다.
# 그래서 적용 목표는 추출 목표 아래로 내려가지 않는다(`blend_reserve_targets`
# 의 `allow_downgrade=False`). 실현이 추출보다 높은 문항(11차가 개선한
# Q4·Q5류)은 평균값이 그대로 쓰이므로 11차 성과는 유지된다.
# ---------------------------------------------------------------------------
RESERVE_TARGET_BLEND_WEIGHT = 0.5

# 12차 안전장치 기본값 — 적용 목표를 추출 목표 아래로 내리지 않는다.
RESERVE_TARGET_ALLOW_DOWNGRADE = False
# 부동소수 비교 여유. 이보다 작은 하락은 '유지'로 본다.
_BLEND_EPS = 1e-12


def blend_reserve_targets(targets: dict | None,
                          realized_pct: dict | None,
                          weight: float = RESERVE_TARGET_BLEND_WEIGHT,
                          low: float = RESERVE_TARGET_MIN,
                          high: float = RESERVE_TARGET_MAX,
                          allow_downgrade: bool = RESERVE_TARGET_ALLOW_DOWNGRADE,
                          hold_realized_qids: list[str] | set[str] | None = None,
                          ) -> tuple[dict[str, float], dict]:
    """추출 목표와 생성 실현 유보 비중을 평균해 적용 목표를 정한다.

    Args:
        targets: {문항 id: 추출 목표(0~1)}.
        realized_pct: {문항 id: 생성 결과의 실현 유보 비중(**%)} —
                      `realized_reserve_shares`가 돌려주는 단위 그대로.
        weight: 추출 목표 쪽 가중치(0~1). 기본 0.5(중립).
        low, high: 적용 목표 허용 범위(0~1).
        allow_downgrade: True면 두 값의 평균을 그대로 쓴다(11차 동작).
                         기본 False — 12차 안전장치로, 평균이 추출 목표보다
                         낮아지면 평균을 버리고 추출 목표를 유지한다.
        hold_realized_qids: 14차 — 적용 목표를 생성 실현 유보 아래로 내리지
                         않을 문항 id(정책 평가 문항, `core/question_profile`).
                         이 문항은 실현이 평균보다 높으면 실현을 목표로 쓴다.

    Returns:
        (적용 목표, info)
        info = {"적용": bool, "가중": w, "추출": {qid: %}, "실현": {qid: %},
                "보정": {qid: %}, "변화": {qid: %p},
                "유지": {qid: %}, "차단": {qid: %p},
                "실현하한": {qid: %}, "사유": str}

    두 값 중 하나라도 없거나 0~100 범위를 벗어나면 그 문항은 추출 목표를
    그대로 쓴다(실현이 없는데 0으로 읽어 목표를 끌어내리지 않는다).

    "보정"에는 평균이 실제로 적용된(추출 목표 위로 올라간) 문항만,
    "유지"에는 안전장치가 하향 평균을 막아 추출 목표를 지킨 문항만 담는다.
    "차단"은 막은 하락 폭(%p, 음수)이다 — 계측용이며 적용 목표에는 쓰지 않는다.
    "실현하한"은 14차에서 실현 유보를 목표로 지킨 문항(정책 평가)이다.

    ## 14차 — 정책 평가 문항의 실현 하한

    정책 평가 문항(2점 척도, 재질문 없음)은 추출이 중도·모름을 작게 보고
    실현은 실측 수준에 가깝다(13차 685호: 추출 8~10%, 실현 13~22.7%,
    실측 17~20%). 그런데 11·12차 평균은 실현을 과소 추출 쪽으로 끌어내리고,
    유보 정규화가 그 목표까지 유보를 깎아 실측보다 낮췄다. 이 유형은
    실현을 목표로 지켜 하향 정규화의 손해를 막는다. 판별은
    `core/question_profile.classify_reserve_profile`이 하고, 호출부가 그 id를
    `hold_realized_qids`로 넘긴다. 그 밖의 문항은 11·12차 동작 그대로다.
    """
    src: dict[str, float] = {}
    for k, v in (targets or {}).items():
        try:
            src[str(k)] = float(v)
        except (TypeError, ValueError):
            continue
    real = {}
    for k, v in (realized_pct or {}).items():
        try:
            val = float(v)
        except (TypeError, ValueError):
            continue
        if 0.0 < val <= 100.0:
            real[str(k)] = val
    hold = {str(q) for q in (hold_realized_qids or [])}
    info: dict = {"적용": False, "가중": round(float(weight), 4),
                  "추출": {}, "실현": {}, "보정": {}, "변화": {},
                  "유지": {}, "차단": {}, "실현하한": {}, "사유": ""}
    if not src:
        info["사유"] = "추출 목표 없음"
        return {}, info
    w = min(max(float(weight), 0.0), 1.0)
    downgrade_ok = bool(allow_downgrade)
    out: dict[str, float] = {}
    changed = 0
    held = 0
    floored = 0
    for qid, val in src.items():
        base = min(float(high), max(float(low), val))
        out[qid] = base
        info["추출"][qid] = round(base * 100, 1)
        got = real.get(qid)
        if got is None:
            continue
        info["실현"][qid] = round(got, 1)
        blended = (w * base + (1.0 - w) * (got / 100.0))
        blended = min(float(high), max(float(low), blended))
        if qid in hold and (got / 100.0) > blended + _BLEND_EPS:
            # 14차 — 정책 평가: 실현 유보를 목표로 지킨다(하향 정규화 방지).
            kept = min(float(high), max(float(low), got / 100.0))
            out[qid] = kept
            info["실현하한"][qid] = round(kept * 100, 1)
            info["변화"][qid] = round((kept - base) * 100.0, 1)
            floored += 1
            continue
        if not downgrade_ok and blended < base - _BLEND_EPS:
            # 12차 안전장치 — 평균이 목표를 끌어내리면 추출 목표를 지킨다.
            out[qid] = base
            info["유지"][qid] = round(base * 100, 1)
            info["차단"][qid] = round((blended - base) * 100.0, 1)
            held += 1
            continue
        out[qid] = blended
        info["보정"][qid] = round(blended * 100, 1)
        info["변화"][qid] = round((blended - base) * 100.0, 1)
        changed += 1
    info["적용"] = (changed + held + floored) > 0
    if changed + held + floored == 0:
        info["사유"] = "실현 값 없음 — 추출 목표 유지"
    elif held and not changed and not floored:
        # 12차 문구 그대로(기존 표시·테스트 계약 유지).
        info["사유"] = "하향 보정 차단 — 추출 목표 유지"
    else:
        parts = []
        if changed:
            parts.append("추출·실현 혼합")
        if held:
            parts.append(f"하향 보정 차단 {held}건")
        if floored:
            parts.append(f"정책평가 실현 하한 {floored}건")
        info["사유"] = " · ".join(parts)
    return out, info


def composite_target_options(q: dict) -> list[str]:
    """복합 라벨 보기만(계측·표시용)."""
    return composite_labels(
        get_question_type(str(q.get("type") or "single")).options_for(q))

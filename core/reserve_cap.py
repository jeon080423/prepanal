"""유보 확률 상한 후처리 (2차 캘리브레이션 C3 — 피주임).

C2에서 정치 관심도 축을 넣은 뒤 유보·무당 비율이 전 문항에서 올랐다
(Q1 12.0→15.7%, Q3 12.0→20.3%, Q4 16.7→25.0%). 원인 후보는 페르소나
서술이 답을 지시한 것(config.POLITICAL_INTEREST_NARRATIVES)이지만,
서술을 고쳐도 저관여 집단의 유보 성향은 모델 사전확률에 남는다.

이 모듈은 그 잔여분을 **확률 수준에서** 누른다:
    관심도 수준별 유보 확률 상한을 넘는 질량을, 실질 보기의 확률에
    비례해 재배분한다. 질량은 버리지 않고 합계는 보존된다.

C3 1차 구현의 결함과 수정 (2026-11-27 조사 홀드아웃 확인, 이슈 #4):
    첫 구현은 '지지하는 정당 없다 / 잘 모르겠다'(정당 지지도의 무당·유보),
    '어느 쪽도 아니다 / 잘 모르겠다(의견 유보)'(직무 평가의 중도·유보)처럼
    **한 보기 안에 실질 선택지와 유보가 함께 있는 복합 라벨**까지 '유보'로
    판정해 눌렀다. 무당층은 여론조사에서 실제 응답 범주이므로, 이를 눌러
    지지정당으로 재분배하면 정당 지지도가 부풀려진다.

    그래서 보기를 두 계층으로 나눈다:
      1) 순수 유보(PURE): '잘 모르겠다', '모름', '무응답', '의견 유보'
         → 상한 대상. 확률이 상한을 넘으면 누르고 초과분을 재배분.
      2) 실질 비의견(NONOPINION_SUBSTANTIVE): '지지하는 정당 없다', '무당층',
         '없음(해당 없음)', '어느 쪽도 아니다'
         → 실제 선택지. **누르지 않는다.** 비유보(재분배 대상)로만 취급한다.
      3) 그 외 → 일반 실질 보기.
    두 계층의 문구가 한 보기에 같이 있는 복합 라벨은 2)로 판정한다 —
    안의 유보 질량을 분리할 수 없고, 누르면 실질 선택지를 깎기 때문이다.
    그 결과 무당·중도 보기만 있는 문항(684 Q1·Q2)은 상한이 걸리지 않는다
    (info["reason"] == "only_nonopinion_substantive").
    순수 유보가 함께 있는 문항은 순수 유보만 상한 대상이 된다.

설계 원칙:
- 순수 함수. 부작용·전역 상태·난수 없음. 입력 dict는 수정하지 않는다.
- 상한값은 벤치마크 목표치가 아니라 구조적 가정에서 정한 시작값이다
  (저관여일수록 유보↑, 다만 상한). 측정 후 조정한다.
- 상한은 **분포 내 비중(share)**으로 판정한다. LLM이 준 확률은 합이 1이
  아닐 수 있는데(probs_from_elicited는 정규화하지 않는다), 질량 절대값으로
  판정하면 같은 상한값이 응답자마다 다른 비중을 누르게 되어(합 0.8이면 25%,
  합 1.2이면 17%) 상한 강도가 응답자별로 달라진다. 비중 기준이면 모든
  응답자에게 같은 기준이 적용되고, 질량 합은 보존된다(입력 합 == 출력 합).
- 재분배는 비유보 보기의 **원래 확률 비율 그대로** 비례한다. 보기 순서·위치와
  무관하다(같은 보기 집합의 순열은 같은 결과를 준다). info["redistribution_spread"]
  는 보기별 증가율의 최대 편차로, 비례가 지켜지면 0에 가까운 자기 검증값이다.
- 상한을 걸 수 없는 경우(순수 유보 없음, 실질 보기 없음, 이미 상한 이하)는
  **아무것도 바꾸지 않는다**. 조용히 다른 값을 만들지 않는다.

적용 위치(문대리 몫): `core/strategies.py`의 각 전략에서
`probs, unmatched = qtype.probs_from_elicited(...)` 직후,
`qtype.sample_from_elicited(q, probs, rng)` 직전.

    info = {}
    probs, info = apply_reserve_cap(probs, qtype.options_for(q),
                                    cap_for_level(level))
    if info.get("capped"):
        est_cap_log.append({...})

호출 시그니처는 C3 1차와 같다 — 문대리 배선은 바꾸지 않아도 된다.

계측: `gen_estimation`에 상한 적용 건수·회수·이동 질량 합계를 남긴다.
"""

from __future__ import annotations

import math

# ---------------------------------------------------------------------------
# 보기 분류 마커
# ---------------------------------------------------------------------------
# 1) 순수 유보: '의견이 없다'만 뜻하는 보기. 상한 대상.
#    "잘 모르겠다"만으로는 '모르겠다'를 포함하므로 둘 다 둘 필요는 없지만,
#    문구 변형("잘 모름", "모름/무응답")을 함께 잡기 위해 남겨 둔다.
PURE_RESERVE_MARKERS = (
    "잘 모르겠다",
    "모르겠다",
    "모름",
    "무응답",
    "의견 유보",
    "답변 유보",
    "판단 유보",
)

# 2) 실질 비의견: 비의견처럼 보이지만 조사에서 **실제 응답 범주**인 보기.
#    (무당층, 중도, 해당 없음) 절대 누르지 않는다.
NONOPINION_SUBSTANTIVE_MARKERS = (
    "지지하는 정당 없다",
    "지지하는 정당이 없다",
    "지지 정당 없음",
    "지지정당 없음",
    "무당층",
    "어느 쪽도 아니다",
    "어느쪽도 아니다",
    "없음(해당 없음)",
    "해당 없음",
    "해당없음",
)

# 구 이름(하위 호환): 두 계층을 합친 '유보처럼 보이는 보기' 전체.
# 판정에는 쓰지 않는다 — 계층 구분은 classify_option을 쓴다.
RESERVE_MARKERS = PURE_RESERVE_MARKERS + NONOPINION_SUBSTANTIVE_MARKERS

# 관심도 수준별 유보 확률 상한 (시작값). 비중(share) 기준이다.
# 근거: 구조적 가정. 벤치마크 수치가 아니며, 2026-11-27 조사 목표치를 그대로 넣지
# 않는다(tests/forbidden_tokens.txt 가드 참고).
RESERVE_CAP_BY_LEVEL = {
    "낮음": 0.20,
    "보통": 0.14,
    "높음": 0.10,
}

# 관심도 정보가 없는 응답자(기존 프로젝트·수동 페르소나)에게 쓸 기본 상한.
DEFAULT_RESERVE_CAP = 0.14

# ---------------------------------------------------------------------------
# 복합 라벨 전용 상한 티어 (4차 릴리스 ②)
#
# '어느 쪽도 아니다 / 잘 모르겠다(의견 유보)'처럼 **한 보기에 중도(실질)와
# 유보가 함께 있는** 복합 라벨은 위 NONOPINION_SUBSTANTIVE로 먼저 분류되어
# pure 목록이 비고, 상한이 걸릴 수 있는 경로 자체가 없었다(Q1 유보 18.3% vs
# 실제 10%). 683 Q1 절대편차의 53%가 이 한 보기다.
#
# 그래서 복합 라벨에만 별도 티어를 둔다:
#   - 적용 범위: 전 관심도 수준 (순수 유보는 현행 — 낮음만)
#   - 정당 지지 문항은 제외 (무당은 실제 응답 범주이고 683에선 오히려 부족)
#   - 값은 구조 가정값(반복 직무평가에서 '중도+모름' 합계가 통상 10~20%대).
#     683 실측 10%를 넣지 않는다 — 벤치마크 과적합이다.
# ---------------------------------------------------------------------------
COMPOSITE_CAP_BY_LEVEL = {
    "높음": 0.10,
    "보통": 0.14,
    "낮음": 0.20,
}

# 관심도 정보가 없는 응답자에게 쓸 복합 라벨 기본 상한.
DEFAULT_COMPOSITE_CAP = 0.14

# 복합 라벨 판정: '중도성' 마커와 순수 유보 마커가 **한 보기에 함께** 있어야 한다.
# 중도성 마커만 있으면('어느 쪽도 아니다' 단독) 실질 선택지이므로 상한 대상이
# 아니고, 유보 마커만 있으면('잘 모르겠다') 순수 유보 경로가 처리한다.
COMPOSITE_POSITION_MARKERS = (
    "어느 쪽도 아니다",
    "어느쪽도 아니다",
    "어느 쪽도 아님",
    "중도적",
)

# 상한을 끄는 값. 이 값 이상이면 사실상 무제한.
NO_CAP = 1.0

# 부동소수점 비교 허용 오차 (확률 1 기준).
EPS = 1e-12

# 보기 분류 결과
CLASS_PURE_RESERVE = "pure_reserve"
CLASS_NONOPINION_SUBSTANTIVE = "nonopinion_substantive"
CLASS_SUBSTANTIVE = "substantive"


def classify_option(
    option: str,
    markers: tuple[str, ...] = PURE_RESERVE_MARKERS,
    nonopinion_markers: tuple[str, ...] = NONOPINION_SUBSTANTIVE_MARKERS,
) -> str:
    """보기 라벨을 세 계층 중 하나로 분류한다.

    복합 라벨(순수 유보 문구 + 실질 비의견 문구)은 실질 비의견으로 본다.
    안의 유보 질량을 분리할 수 없고, 누르면 실질 선택지를 깎기 때문이다.
    """
    text = str(option)
    if any(m in text for m in nonopinion_markers):
        return CLASS_NONOPINION_SUBSTANTIVE
    if any(m in text for m in markers):
        return CLASS_PURE_RESERVE
    return CLASS_SUBSTANTIVE


def is_reserve_option(option: str,
                      markers: tuple[str, ...] = PURE_RESERVE_MARKERS,
                      nonopinion_markers: tuple[str, ...] = NONOPINION_SUBSTANTIVE_MARKERS,
                      ) -> bool:
    """보기 라벨이 **순수 유보**(상한 대상)인지 판정한다.

    '지지하는 정당 없다', '어느 쪽도 아니다' 같은 실질 비의견 보기는 False다.
    """
    return classify_option(option, markers, nonopinion_markers) == CLASS_PURE_RESERVE


def is_nonopinion_substantive_option(
    option: str,
    markers: tuple[str, ...] = PURE_RESERVE_MARKERS,
    nonopinion_markers: tuple[str, ...] = NONOPINION_SUBSTANTIVE_MARKERS,
) -> bool:
    """보기 라벨이 실질 비의견(무당·중도·해당 없음) 보기인지 판정한다."""
    return (classify_option(option, markers, nonopinion_markers)
            == CLASS_NONOPINION_SUBSTANTIVE)


def reserve_options(options: list[str],
                    markers: tuple[str, ...] = PURE_RESERVE_MARKERS,
                    nonopinion_markers: tuple[str, ...] = NONOPINION_SUBSTANTIVE_MARKERS,
                    ) -> list[str]:
    """보기 목록에서 **순수 유보**(상한 대상) 보기만 골라 원래 순서대로 반환한다."""
    return [o for o in options
            if is_reserve_option(o, markers, nonopinion_markers)]


def substantive_nonopinion_options(
    options: list[str],
    markers: tuple[str, ...] = PURE_RESERVE_MARKERS,
    nonopinion_markers: tuple[str, ...] = NONOPINION_SUBSTANTIVE_MARKERS,
) -> list[str]:
    """보기 목록에서 실질 비의견(무당·중도·해당 없음) 보기만 골라 순서대로 반환한다."""
    return [o for o in options
            if is_nonopinion_substantive_option(o, markers, nonopinion_markers)]


def cap_for_level(level: str | None,
                  caps: dict[str, float] | None = None,
                  default: float = DEFAULT_RESERVE_CAP) -> float:
    """정치 관심도 수준 → 유보 확률 상한(비중). 모르는 수준이면 기본값."""
    table = caps if caps is not None else RESERVE_CAP_BY_LEVEL
    return float(table.get(str(level), default))


def is_composite_label(
    option: str,
    markers: tuple[str, ...] = PURE_RESERVE_MARKERS,
    nonopinion_markers: tuple[str, ...] = NONOPINION_SUBSTANTIVE_MARKERS,
) -> bool:
    """보기 라벨이 **복합 라벨**(중도 성분 + 유보 성분)인지 판정한다.

    True인 예: '어느 쪽도 아니다 / 잘 모르겠다(의견 유보)' (683/684 Q1)
    False인 예: '잘 모르겠다(의견 유보)'(순수 유보), '어느 쪽도 아니다'(중도만),
                '지지하는 정당 없다 / 잘 모르겠다'(무당 — 실제 응답 범주)
    """
    text = str(option or "")
    if not any(m in text for m in COMPOSITE_POSITION_MARKERS):
        return False
    return any(m in text for m in markers)


def composite_labels(
    options: list[str],
    markers: tuple[str, ...] = PURE_RESERVE_MARKERS,
    nonopinion_markers: tuple[str, ...] = NONOPINION_SUBSTANTIVE_MARKERS,
) -> list[str]:
    """보기 목록에서 복합 라벨만 골라 원래 순서대로 반환한다."""
    return [o for o in options if is_composite_label(o, markers, nonopinion_markers)]


def composite_cap_for_level(level: str | None,
                            caps: dict[str, float] | None = None,
                            default: float = DEFAULT_COMPOSITE_CAP) -> float:
    """정치 관심도 수준 → 복합 라벨 확률 상한(비중). 모르는 수준이면 기본값."""
    table = caps if caps is not None else COMPOSITE_CAP_BY_LEVEL
    return float(table.get(str(level), default))


def cap_with_target_floor(cap: float,
                          target: float | None,
                          high: float = NO_CAP) -> float:
    """유보 확률 상한을 그 문항의 유보 목표 아래로는 내리지 않는다 (15차).

    ## 왜 필요한가

    티어 상한(COMPOSITE_CAP_BY_LEVEL)은 문항과 무관한 하나의 구조 가정이다.
    그런데 같은 실행 안에서 앱은 이미 **문항별 유보 목표**를 따로 추정해 두고
    있다(`core/reserve_target` — 무페르소나 별도 추출 2회의 큰 값). 목표가
    티어 상한보다 크면 두 개의 자체 추정이 서로 모순된다 — 모집단 유보를
    17%로 추정해 놓고 “한 사람은 14% 이상 유보할 수 없다”고 상한을 걸면,
    달성 가능한 실현 유보의 천장이 14%로 잠긴다.

    13차 길럽 685호 정책 평가 3문항(경제·부동산·복지)이 이 경우였다. 세 문항
    모두 목표가 티어 상한 위에 있었고, 실현 유보는 상한이 정한 천장 근처에서
    멈춰 실측보다 낮았다(14차 1,000명 검증의 부동산 정책 문항). 목표가 상한보다
    작은 문항(Q3·Q5)은 상한이 그대로 걸려야 하므로, 목표를 상한으로 올리는
    것이 아니라 **상한의 하한**으로 쓴다.

    Args:
        cap: 원래 적용할 티어 상한(비중).
        target: 그 문항의 유보 목표(비중 0~1). 없거나 0 이하면 그대로 둔다.
        high: 상한의 구조적 천장(기본 NO_CAP = 사실상 무제한).

    Returns:
        max(cap, target)을 high로 자른 값. 목표가 없으면 cap.

    ## 범위

    호출부(생성 배선)가 **문항 유형을 판정해 정책 평가 문항에만** 이 함수를
    쓴다(`core/question_profile`). 재질문이 있는 직무 평가·정당 지지 등은
    기존 티어 상한 그대로다 — 이 함수 자체는 숫자만 다룬다.
    """
    base = float(cap)
    try:
        floor = float(target)      # type: ignore[arg-type]
    except (TypeError, ValueError):
        return base
    if math.isnan(floor) or floor <= 0.0:
        return base
    return min(float(high), max(base, floor))


def substantive_gain_ratios(
    before: dict[str, float],
    after: dict[str, float],
    options: list[str],
    markers: tuple[str, ...] = PURE_RESERVE_MARKERS,
    nonopinion_markers: tuple[str, ...] = NONOPINION_SUBSTANTIVE_MARKERS,
) -> dict[str, float]:
    """비유보 보기별 증가율 (after-before)/before.

    비례 재배분이면 모든 값이 같아야 한다(비편향 자기 검증용).
    원래 확률이 0인 보기는 증가율을 정의할 수 없으므로 넣지 않는다.
    """
    out: dict[str, float] = {}
    for o in options:
        if is_reserve_option(o, markers, nonopinion_markers):
            continue
        base = float(before.get(o, 0) or 0)
        if base <= 0:
            continue
        out[o] = (float(after.get(o, 0) or 0) - base) / base
    return out


def apply_reserve_cap(
    probs: dict[str, float],
    options: list[str],
    cap: float,
    markers: tuple[str, ...] = PURE_RESERVE_MARKERS,
    nonopinion_markers: tuple[str, ...] = NONOPINION_SUBSTANTIVE_MARKERS,
    composite_cap: float | None = None,
) -> tuple[dict[str, float], dict]:
    """순수 유보 확률 비중이 상한을 넘으면 초과분을 비유보 보기에 비례 재배분한다.

    실질 비의견 보기('지지하는 정당 없다', '어느 쪽도 아니다' 등)는 상한 대상이
    아니며, 재분배 대상(비유보)으로 포함된다.

    4차 릴리스 ②(복합 라벨): 순수 유보가 **없고** composite_cap이 주어지면,
    복합 라벨('어느 쪽도 아니다 / 잘 모르겠다(의견 유보)')을 상한 대상으로
    삼는다. 이때도 초과분은 비대상 보기에 원래 확률 비율대로 재배분한다
    (방향성 재배분은 측정상 더 나쁘다 — 설계 문서 §2.2). 순수 유보가 하나라도
    있으면 기존 동작(순수 유보만 상한)을 그대로 유지한다.

    Args:
        probs:   {보기: 확률}. 0~1 범위가 아니어도 된다(정규화 전 분포 허용).
        options: 유효 보기 목록(순서 보존). probs에 없는 보기는 0으로 본다.
        cap:     유보(순수) 확률 **비중**의 상한 (0~1).
        markers: 순수 유보 보기 판정 마커.
        nonopinion_markers: 실질 비의견 보기 판정 마커.
        composite_cap: 복합 라벨 확률 **비중**의 상한. None(기본)이면 복합
                       라벨 상한 미적용 — 기존 호출부 동작 불변.

    Returns:
        (new_probs, info)
        new_probs: 모든 options를 키로 갖는 새 dict. 입력은 수정하지 않는다.
                   실질 보기가 없거나 순수 유보가 없거나 이미 상한 이하이면
                   입력값을 그대로 복사한다.
        info: {
            "capped": bool,          상한이 실제로 걸렸는지
            "reserve_before": float,  순수 유보 합(적용 전, 질량)
            "reserve_after": float,   순수 유보 합(적용 후, 질량)
            "moved": float,           비유보 보기로 옮긴 질량
            "cap": float,             적용한 상한(비중)
            "reason": str,            capped=False인 이유
            "total": float,           입력 질량 합
            "reserve_share_before": float, 순수 유보 비중(적용 전)
            "reserve_share_after": float,  순수 유보 비중(적용 후)
            "moved_share": float,     옮긴 질량의 비중
            "nonopinion_excluded": list[str], 상한에서 빠진 실질 비의견 보기
            "redistribution_spread": float,  비유보 보기별 증가율의 최대 편차
                                             (비례면 0)
            "capped_kind": str,      "pure" | "composite" | "" (미적용)
            "composite_before": float, 복합 라벨 합(적용 전, 질량)
            "composite_after": float,  복합 라벨 합(적용 후, 질량)
        }
    """
    result = {o: max(0.0, float(probs.get(o, 0) or 0)) for o in options}
    info = {
        "capped": False,
        "reserve_before": 0.0,
        "reserve_after": 0.0,
        "moved": 0.0,
        "cap": float(cap),
        "reason": "",
        "total": 0.0,
        "reserve_share_before": 0.0,
        "reserve_share_after": 0.0,
        "moved_share": 0.0,
        "nonopinion_excluded": [],
        "redistribution_spread": 0.0,
        "capped_kind": "",
        "composite_before": 0.0,
        "composite_after": 0.0,
    }

    pure = reserve_options(options, markers, nonopinion_markers)
    nonopinion = substantive_nonopinion_options(options, markers, nonopinion_markers)
    # 복합 라벨은 순수 유보가 없을 때만 상한 대상이다(순수 유보 우선).
    composite = (composite_labels(options, markers, nonopinion_markers)
                 if (composite_cap is not None and not pure) else [])
    target = pure or composite
    capped_kind = "composite" if composite else ("pure" if pure else "")
    active_cap = float(composite_cap) if composite else float(cap)
    substantive = [o for o in options if o not in target]
    total = sum(result.values())
    reserve_before = sum(result[o] for o in target)
    composite_before = sum(result[o] for o in composite)
    share_before = (reserve_before / total) if total > 0 else 0.0
    info["nonopinion_excluded"] = [o for o in nonopinion if o not in target]
    info["total"] = total
    info["reserve_before"] = reserve_before
    info["reserve_after"] = reserve_before
    info["reserve_share_before"] = share_before
    info["reserve_share_after"] = share_before
    info["capped_kind"] = capped_kind
    info["composite_before"] = composite_before
    info["composite_after"] = composite_before
    info["cap"] = active_cap

    if not target:
        # 실질 비의견 보기만 있는 문항(무당·중도가 실제 선택지)은 상한 제외.
        info["reason"] = ("only_nonopinion_substantive" if nonopinion
                          else "no_reserve_option")
        return result, info
    if not substantive:
        info["reason"] = "no_substantive_option"
        return result, info
    if active_cap >= NO_CAP:
        info["reason"] = "cap_disabled"
        return result, info
    if total <= 0:
        info["reason"] = "empty_distribution"
        return result, info

    target_share = max(0.0, active_cap)
    if share_before <= target_share + EPS:
        info["reason"] = "under_cap"
        return result, info

    base = total - reserve_before
    if base <= 0:
        # 비유보 보기에 질량이 없으면 비례 재배분의 기준이 없다.
        info["reason"] = "no_substantive_mass"
        return result, info

    # 질량 보존: 대상을 target_share * total까지 줄이고, 같은 질량을 옮긴다.
    target_mass = target_share * total
    excess = reserve_before - target_mass
    snapshot = dict(result)

    # 순수 유보(또는 복합 라벨): 여러 개면 원래 비율을 유지하며 목표 질량까지 축소.
    scale = target_mass / reserve_before
    for o in target:
        result[o] = snapshot[o] * scale

    # 초과분: 비유보 보기의 **원래 확률 비율 그대로** 비례 재배분.
    # snapshot을 기준으로 계산해 반복 중 값 변동이 비율을 흔들지 않게 한다.
    for o in substantive:
        result[o] = snapshot[o] + excess * (snapshot[o] / base)

    ratios = [(result[o] - snapshot[o]) / snapshot[o]
              for o in substantive if snapshot[o] > 0]
    info["redistribution_spread"] = (max(ratios) - min(ratios)
                                     if len(ratios) > 1 else 0.0)

    reserve_after = sum(result[o] for o in target)
    info["capped"] = True
    info["reserve_after"] = reserve_after
    info["reserve_share_after"] = (reserve_after / total) if total > 0 else 0.0
    info["composite_after"] = sum(result[o] for o in composite)
    info["moved"] = excess
    info["moved_share"] = (excess / total) if total > 0 else 0.0
    info["reason"] = "capped"
    return result, info


def summarize_cap_log(infos: list[dict]) -> dict:
    """상한 적용 로그 목록 → 계측 요약 (gen_estimation에 넣을 형태).

    Args:
        infos: apply_reserve_cap의 info 목록(상한이 안 걸린 것 포함 가능).

    Returns:
        {"상한 적용 건수": int, "상한 적용 비율": float,
         "이동 질량 합계": float, "평균 유보(적용 전)": float,
         "평균 유보(적용 후)": float,
         "실질 비의견 제외 건수": int,
         "재분배 편차(최대)": float,
         "복합 상한 적용 건수": int, "복합 이동 질량": float,
         "순수 상한 적용 건수": int}
    """
    total = len(infos)
    capped = [i for i in infos if i.get("capped")]
    applied = len(capped)
    nonopinion = [i for i in infos if i.get("nonopinion_excluded")]
    # 4차 ②: 복합 라벨 전용 상한 집계 (기존 키는 그대로 — 상한 적용 건수에는 포함).
    composite = [i for i in capped if i.get("capped_kind") == "composite"]
    # 15차: 정책 평가 문항에서 상한을 그 문항의 유보 목표 아래로 내리지 않은
    # 평가 건수와 가장 큰 목표값. 상한이 실제로 어느 수준까지 열렸는지 보인다.
    floored = [i for i in infos if i.get("목표 하한")]
    floor_max = 0.0
    for info in floored:
        try:
            floor_max = max(floor_max, float(info.get("목표 하한") or 0.0))
        except (TypeError, ValueError):
            continue
    return {
        "상한 적용 건수": applied,
        "상한 적용 비율": round(applied / total, 4) if total else 0.0,
        "이동 질량 합계": round(sum(float(i.get("moved", 0.0)) for i in capped), 6),
        "복합 상한 적용 건수": len(composite),
        "복합 이동 질량": round(
            sum(float(i.get("moved", 0.0)) for i in composite), 6),
        "순수 상한 적용 건수": len(
            [i for i in capped if i.get("capped_kind") != "composite"]),
        "평균 유보(적용 전)": (
            round(sum(float(i.get("reserve_before", 0.0)) for i in infos) / total, 6)
            if total else 0.0),
        "평균 유보(적용 후)": (
            round(sum(float(i.get("reserve_after", 0.0)) for i in infos) / total, 6)
            if total else 0.0),
        # 상한에서 빠진 실질 비의견(무당·중도) 보기가 있던 문항 수 — 범위 분리 계측.
        "실질 비의견 제외 건수": len(nonopinion),
        "목표 하한 건수": len(floored),
        "목표 하한 최대": round(floor_max, 6),
        # 비례 재배분 자기 검증: 보기별 증가율 편차(0에 가까워야 정상).
        "재분배 편차(최대)": round(
            max((float(i.get("redistribution_spread", 0.0)) for i in capped),
                default=0.0), 12),
    }

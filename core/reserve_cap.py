"""유보·무당 확률 상한 후처리 (2차 캘리브레이션 C3 — 피주임).

C2에서 정치 관심도 축을 넣은 뒤 유보·무당 비율이 전 문항에서 올랐다
(Q1 12.0→15.7%, Q3 12.0→20.3%, Q4 16.7→25.0%). 원인 후보는 페르소나
서술이 답을 지시한 것(config.POLITICAL_INTEREST_NARRATIVES)이지만,
서술을 고쳐도 저관여 집단의 유보 성향은 모델 사전확률에 남는다.

이 모듈은 그 잔여분을 **확률 수준에서** 누른다:
    관심도 수준별 유보 확률 상한을 넘는 질량을, 실질 보기의 확률에
    비례해 재배분한다. 질량은 버리지 않고 합계는 보존된다.

설계 원칙:
- 순수 함수. 부작용·전역 상태·난수 없음. 입력 dict는 수정하지 않는다.
- 상한값은 벤치마크 목표치가 아니라 구조적 가정에서 정한 시작값이다
  (저관여일수록 유보↑, 다만 상한). 측정 후 조정한다.
- 어떤 보기가 '유보/무당'인지는 라벨로 판정한다(`RESERVE_MARKERS`).
  문항마다 라벨이 다르므로("어느 쪽도 아니다 / 잘 모르겠다(의견 유보)",
  "지지하는 정당 없다 / 잘 모르겠다") 목록을 인자로 바꿀 수 있게 둔다.
- 상한을 걸 수 없는 경우(유보 보기가 없음, 실질 보기가 없음, 이미 상한
  이하)는 **아무것도 바꾸지 않는다**. 조용히 다른 값을 만들지 않는다.

적용 위치(문대리 몫): `core/strategies.py`의 각 전략에서
`probs, unmatched = qtype.probs_from_elicited(...)` 직후,
`qtype.sample_from_elicited(q, probs, rng)` 직전.

    info = {}
    probs, info = apply_reserve_cap(probs, qtype.options_for(q),
                                    cap_for_level(level))
    if info.get("capped"):
        est_cap_log.append({...})

계측: `gen_estimation`에 상한 적용 건수·회수·이동 질량 합계를 남긴다.
"""

from __future__ import annotations

# 유보·무당 보기 판정 마커. 보기 라벨에 이 조각이 있으면 유보로 본다.
# "잘 모르겠다"만으로는 '모르겠다'를 포함하므로 둘 다 둘 필요는 없지만,
# 문구 변형("잘 모름", "모름/무응답")을 함께 잡기 위해 남겨 둔다.
RESERVE_MARKERS = (
    "잘 모르겠다",
    "모르겠다",
    "어느 쪽도 아니다",
    "지지하는 정당 없다",
    "무응답",
    "모름",
    "의견 유보",
)

# 관심도 수준별 유보 확률 상한 (시작값).
# 근거: 구조적 가정. 벤치마크 수치가 아니며, 684호 목표치를 그대로 넣지
# 않는다(tests/forbidden_tokens.txt 가드 참고).
RESERVE_CAP_BY_LEVEL = {
    "낮음": 0.20,
    "보통": 0.14,
    "높음": 0.10,
}

# 관심도 정보가 없는 응답자(기존 프로젝트·수동 페르소나)에게 쓸 기본 상한.
DEFAULT_RESERVE_CAP = 0.14

# 상한을 끄는 값. 이 값 이상이면 사실상 무제한.
NO_CAP = 1.0


def is_reserve_option(option: str, markers: tuple[str, ...] = RESERVE_MARKERS) -> bool:
    """보기 라벨이 유보·무당 보기인지 판정한다."""
    text = str(option)
    return any(m in text for m in markers)


def reserve_options(options: list[str],
                    markers: tuple[str, ...] = RESERVE_MARKERS) -> list[str]:
    """보기 목록에서 유보·무당 보기만 골라 원래 순서대로 반환한다."""
    return [o for o in options if is_reserve_option(o, markers)]


def cap_for_level(level: str | None,
                  caps: dict[str, float] | None = None,
                  default: float = DEFAULT_RESERVE_CAP) -> float:
    """정치 관심도 수준 → 유보 확률 상한. 모르는 수준이면 기본값."""
    table = caps if caps is not None else RESERVE_CAP_BY_LEVEL
    return float(table.get(str(level), default))


def apply_reserve_cap(
    probs: dict[str, float],
    options: list[str],
    cap: float,
    markers: tuple[str, ...] = RESERVE_MARKERS,
) -> tuple[dict[str, float], dict]:
    """유보 확률 합이 상한을 넘으면 초과분을 실질 보기에 비례 재배분한다.

    Args:
        probs:   {보기: 확률}. 0~1 범위가 아니어도 된다(정규화 전 분포 허용).
        options: 유효 보기 목록(순서 보존). probs에 없는 보기는 0으로 본다.
        cap:     유보 확률 합의 상한 (0~1). 합계 기준으로 판정한다.
        markers: 유보 보기 판정 마커.

    Returns:
        (new_probs, info)
        new_probs: 모든 options를 키로 갖는 새 dict. 입력은 수정하지 않는다.
                   실질 보기가 없거나 유보가 없으면 입력값을 그대로 복사한다.
        info: {
            "capped": bool,        상한이 실제로 걸렸는지
            "reserve_before": float, 유보 합(적용 전)
            "reserve_after": float,  유보 합(적용 후)
            "moved": float,          실질 보기로 옮긴 질량
            "cap": float,            적용한 상한
            "reason": str,           capped=False인 이유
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
    }

    reserves = reserve_options(options, markers)
    substantive = [o for o in options if o not in reserves]
    reserve_before = sum(result[o] for o in reserves)
    info["reserve_before"] = reserve_before
    info["reserve_after"] = reserve_before

    if not reserves:
        info["reason"] = "no_reserve_option"
        return result, info
    if not substantive:
        info["reason"] = "no_substantive_option"
        return result, info
    if cap >= NO_CAP:
        info["reason"] = "cap_disabled"
        return result, info
    if cap < 0:
        # 음수 상한은 0으로 본다.
        pass
    target = max(0.0, float(cap))
    if reserve_before <= target + 1e-12:
        info["reason"] = "under_cap"
        return result, info

    base = sum(result[o] for o in substantive)
    if base <= 0:
        # 실질 보기에 질량이 없으면 비례 재배분의 기준이 없다.
        info["reason"] = "no_substantive_mass"
        return result, info

    excess = reserve_before - target
    # 유보 질량을 상한까지 줄인다. 여러 유보 보기가 있으면 원래 비율 유지.
    for o in reserves:
        result[o] = result[o] * (target / reserve_before)
    # 초과분을 실질 보기에 비례 재배분.
    for o in substantive:
        result[o] = result[o] + excess * (result[o] / base)

    info["capped"] = True
    info["reserve_after"] = sum(result[o] for o in reserves)
    info["moved"] = excess
    info["reason"] = "capped"
    return result, info


def summarize_cap_log(infos: list[dict]) -> dict:
    """상한 적용 로그 목록 → 계측 요약 (gen_estimation에 넣을 형태).

    Args:
        infos: apply_reserve_cap의 info 목록(상한이 안 걸린 것 포함 가능).

    Returns:
        {"상한 적용 건수": int, "상한 적용 비율": float,
         "이동 질량 합계": float, "평균 유보(적용 전)": float,
         "평균 유보(적용 후)": float}
    """
    total = len(infos)
    capped = [i for i in infos if i.get("capped")]
    applied = len(capped)
    return {
        "상한 적용 건수": applied,
        "상한 적용 비율": round(applied / total, 4) if total else 0.0,
        "이동 질량 합계": round(sum(float(i.get("moved", 0.0)) for i in capped), 6),
        "평균 유보(적용 전)": (
            round(sum(float(i.get("reserve_before", 0.0)) for i in infos) / total, 6)
            if total else 0.0),
        "평균 유보(적용 후)": (
            round(sum(float(i.get("reserve_after", 0.0)) for i in infos) / total, 6)
            if total else 0.0),
    }

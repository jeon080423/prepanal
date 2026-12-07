"""정책 평가 문항 유보 상한의 목표 하한 (15차 — 피주임, 이슈 신규).

배경(14차 685호 1,000명 본검증 계측):

- 정책 평가 3문항(Q3 경제·Q4 부동산·Q5 복지)의 **별도 추출 목표**는 생성
  실현보다 높았고, 그중 Q4는 실현이 목표에 미달했다(유보 정규화는 실현을
  목표까지 깎기만 하고 올리지 않는다).
- 14차의 실현 유지 규칙은 목표가 실현보다 **작은** 문항에서만 걸려, 목표가
  실현보다 큰 Q4에는 걸리지 않았다. 그런데 생성 단계의 관심도 티어 상한이
  달성 가능한 천장을 목표 아래로 잠그고 있었다 — 앱이 스스로 "모집단 유보"를
  목표로 추정해 놓고, 응답자별로는 그보다 낮은 비중까지만 허용하는 모순이다.
- 그래서 이 유형(2점 평가·정책 대상·재질문 없음, `core/question_profile`)의
  복합 라벨 상한은 **목표 아래로 내리지 않는다**(상한의 하한 = 목표).

여기서 고정하는 계약:

    ① `cap_with_target_floor`는 max(상한, 목표)를 돌려주고, 목표가 없거나
       0 이하면 상한을 그대로 돌려준다(기존 동작 불변).
    ② 정책 평가 문항만 하한이 걸린다 — 직무 평가(684 Q1)·정책이지만 평가쌍이
       없는 문항(680 Q3)·정당 지지 문항은 티어 상한 그대로다.
    ③ 목표가 없으면(추출 실패) 티어 상한 그대로다 — 실패가 동작을 바꾸지 않는다.
    ④ 하한이 걸리면 같은 확률 입력에서 유보 비중이 목표까지 남는다(상한 0.14 →
       목표 0.17이면 0.17).
    ⑤ 순수 유보 문항·청소년 모드는 이 경로를 타지 않는다.
    ⑥ 제5단계 계측(`summarize_cap_log`·`format_cap_summary`)에 목표 하한
       건수와 최대 목표값이 남는다.
"""

import pytest

from core.diagnostics import format_cap_summary
from core.question_profile import (RESERVE_PROFILE_GENERAL,
                                   RESERVE_PROFILE_POLICY_EVALUATION,
                                   classify_reserve_profile)
from core.reserve_cap import NO_CAP, cap_for_level, cap_with_target_floor
from core.reserve_cap import summarize_cap_log
from core.strategies import GenerationContext, _apply_cap_for_respondent

# 685호와 같은 보기 구조 — 복합 라벨(중도 + 유보)이 세 번째 보기다.
RESERVE_LABEL = "어느 쪽도 아니다 / 잘 모르겠다(의견 유보)"
POLICY_Q = {"id": "Q4", "type": "single",
            "text": "귀하는 현 정부가 부동산 정책을 잘하고 있다고 보십니까, "
                    "아니면 잘못하고 있다고 보십니까?",
            "options": ["잘하고 있다", "잘못하고 있다", RESERVE_LABEL]}
JOB_Q = {"id": "Q1", "type": "single",
         "text": "현재 이재명 대통령이 대통령으로서의 직무를 잘 수행하고 있다고 "
                 "보십니까, 아니면 잘못 수행하고 있다고 보십니까?",
         "options": ["잘하고 있다", "잘못하고 있다", RESERVE_LABEL]}
DIRECTION_Q = {"id": "Q3", "type": "single",
               "text": "정부의 주택 시장 정책은 다음 두 가지 방향 중 어느 쪽에 더 "
                       "중점을 두어야 한다고 보십니까?",
               "options": ["집값 안정", "임대료 안정", RESERVE_LABEL]}
PARTY_Q = {"id": "Q2", "type": "single",
           "text": "귀하는 다음 중 어느 정당을 지지하십니까?",
           "options": ["더불어민주당", "국민의힘", "지지하는 정당 없다 / 잘 모르겠다"]}


def _ctx(**targets):
    ctx = GenerationContext(provider_id="gemini", model="test")
    ctx.reserve_targets = dict(targets)
    return ctx


def _probs(reserve: float = 0.30):
    """복합 라벨 비중이 큰 확률 — 상한이 걸리는 입력(합 1 정규화 전)."""
    rest = 1.0 - reserve
    return {"잘하고 있다": rest / 2, "잘못하고 있다": rest / 2,
            RESERVE_LABEL: reserve}


def _share(probs: dict, label: str = RESERVE_LABEL) -> float:
    total = sum(probs.values())
    return probs[label] / total


# ① 순수 함수 ---------------------------------------------------------------
def test_cap_floor_uses_target_when_higher():
    assert cap_with_target_floor(0.14, 0.17) == pytest.approx(0.17)
    # 목표가 상한보다 낮으면 상한을 유지한다(하한일 뿐 목표로 내리는 게 아니다).
    assert cap_with_target_floor(0.20, 0.13) == pytest.approx(0.20)


@pytest.mark.parametrize("target", [None, 0.0, -0.1, "n/a", float("nan")])
def test_cap_floor_keeps_cap_without_usable_target(target):
    assert cap_with_target_floor(0.14, target) == pytest.approx(0.14)


def test_cap_floor_never_exceeds_no_cap():
    assert cap_with_target_floor(0.14, 5.0) == pytest.approx(NO_CAP)


# ② 판별 -------------------------------------------------------------------
def test_classifier_separates_policy_from_job_and_direction_questions():
    assert classify_reserve_profile(POLICY_Q) == RESERVE_PROFILE_POLICY_EVALUATION
    assert classify_reserve_profile(JOB_Q) == RESERVE_PROFILE_GENERAL
    assert classify_reserve_profile(DIRECTION_Q) == RESERVE_PROFILE_GENERAL
    assert classify_reserve_profile(PARTY_Q) == RESERVE_PROFILE_GENERAL


# ③④ 배선 — 정책 평가 문항은 목표까지 유보가 남는다 ---------------------
def test_policy_question_reserve_reaches_target():
    ctx = _ctx(Q4=0.17)

    capped, info = _apply_cap_for_respondent(ctx, POLICY_Q, _probs(), "보통")

    # 보통 티어 상한은 0.14였는데, 목표(0.17)가 하한으로 걸려 0.17까지 남는다.
    assert info["cap"] == pytest.approx(0.17)
    assert _share(capped) == pytest.approx(0.17, abs=1e-9)
    assert info["목표 하한"] == pytest.approx(0.17)
    assert info["capped"] is True


def test_policy_question_without_floor_before_this_change():
    """하한이 없으면(같은 입력·일반 문항) 0.14로 눌린다 — 변경 전 동작."""
    ctx = _ctx(Q4=0.17)

    capped, info = _apply_cap_for_respondent(ctx, JOB_Q, _probs(), "보통")

    assert info["cap"] == pytest.approx(0.14)
    assert _share(capped) == pytest.approx(0.14, abs=1e-9)
    assert "목표 하한" not in info


# ③ 목표가 없으면 기존 동작 -------------------------------------------------
def test_policy_question_without_target_keeps_tier_cap():
    ctx = _ctx()

    capped, info = _apply_cap_for_respondent(ctx, POLICY_Q, _probs(), "보통")

    assert info["cap"] == pytest.approx(0.14)
    assert _share(capped) == pytest.approx(0.14, abs=1e-9)


def test_target_below_tier_cap_keeps_tier_cap():
    ctx = _ctx(Q4=0.10)

    _capped, info = _apply_cap_for_respondent(ctx, POLICY_Q, _probs(), "보통")

    assert info["cap"] == pytest.approx(0.14)
    # 목표가 상한을 올리지 않았으면 계상도 남기지 않는다(오해 방지).
    assert "목표 하한" not in info


# ⑤ 이 경로를 타지 않는 경우 ----------------------------------------------
def test_pure_reserve_question_is_untouched():
    """순수 유보('잘 모르겠다(의견 유보)') 문항은 복합 라벨 하한 대상이 아니다."""
    pure_q = {"id": "Q5", "type": "single",
              "text": "현 정부의 복지 정책을 잘하고 있다고 보십니까?",
              "options": ["잘하고 있다", "잘못하고 있다", "잘 모르겠다(의견 유보)"]}
    ctx = _ctx(Q5=0.30)

    probs = {"잘하고 있다": 0.35, "잘못하고 있다": 0.35, "잘 모르겠다(의견 유보)": 0.30}
    capped, info = _apply_cap_for_respondent(ctx, pure_q, probs, "보통")

    # 복합 라벨이 없어 복합 상한 자체가 없다 → 손대지 않는다(기존 동작).
    assert info is None
    assert capped == pytest.approx(probs)


def test_youth_mode_skips_cap_entirely():
    ctx = _ctx(Q4=0.17)
    ctx.respondent_mode = "youth"

    capped, info = _apply_cap_for_respondent(ctx, POLICY_Q, _probs(), None)

    assert info is None
    assert capped == pytest.approx(_probs())


def test_party_question_is_excluded():
    ctx = _ctx(Q2=0.30)

    _capped, info = _apply_cap_for_respondent(
        ctx, PARTY_Q, {"더불어민주당": 0.4, "국민의힘": 0.4,
                       "지지하는 정당 없다 / 잘 모르겠다": 0.2}, "보통")

    assert info is None


# 낮음 티어는 이미 목표보다 높은 상한(0.20)이라 하한이 걸려도 상한 값 그대로다.
def test_low_interest_tier_keeps_higher_cap():
    ctx = _ctx(Q4=0.17)

    _capped, info = _apply_cap_for_respondent(ctx, POLICY_Q, _probs(0.4), "낮음")

    assert info["cap"] == pytest.approx(cap_for_level("낮음"))


# ⑥ 계측 -------------------------------------------------------------------
def test_cap_summary_reports_target_floor():
    infos = [
        {"capped": True, "moved": 0.1, "reserve_before": 0.3,
         "reserve_after": 0.17, "redistribution_spread": 0.0,
         "capped_kind": "composite", "목표 하한": 0.17},
        {"capped": True, "moved": 0.2, "reserve_before": 0.4,
         "reserve_after": 0.20, "redistribution_spread": 0.0,
         "capped_kind": "composite"},
    ]

    summary = summarize_cap_log(infos)

    assert summary["목표 하한 건수"] == 1
    assert summary["목표 하한 최대"] == pytest.approx(0.17)
    text = format_cap_summary(summary)
    assert "목표 하한 1건" in text and "17.0%" in text


def test_cap_summary_without_floor_keeps_old_text():
    infos = [{"capped": True, "moved": 0.1, "reserve_before": 0.3,
              "reserve_after": 0.2, "redistribution_spread": 0.0,
              "capped_kind": "composite"}]

    text = format_cap_summary(summarize_cap_log(infos))

    assert "목표 하한" not in text

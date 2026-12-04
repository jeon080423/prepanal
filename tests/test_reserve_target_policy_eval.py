"""정책 평가 문항 유보 목표 정책 테스트 — 14차 (피주임, 이슈 #109).

대상:
    - core/question_profile.classify_reserve_profile / policy_evaluation_qids
    - core/reserve_target.build_reserve_target_prompt (유형 안내)
    - core/reserve_target.blend_reserve_targets(hold_realized_qids=…)

고정하는 계약:
    ① 판별 — 정책 수행 평가(2점 척도·재질문 없음)만 `policy_evaluation`.
       대통령 직무 평가, 정책 '방향' 선택, 판결 평가, 재질문 문항, 정당 지지
       문항은 `general`이다(모르면 일반 — 기존 동작 불변).
    ② 프롬프트 — 유형 안내는 정책 평가 문항 블록에만 붙고, 다른 문항
       프롬프트는 그대로다.
    ③ 실현 하한 — `hold_realized_qids`에 든 문항은 적용 목표가 생성 실현
       유보 아래로 내려가지 않는다(13차 685호 Q4·Q5형 손해 방지).
    ④ 회귀 — 같은 인자를 주지 않으면 11·12차 동작(평균 + 하향 보정 금지)과
       완전히 같다. 실현이 추출보다 낮은 문항은 12차 안전장치가 그대로 지킨다.
    ⑤ 순수 — 입력 dict를 수정하지 않고, 같은 입력이면 같은 결과.

실제 LLM 호출 없음. 벤치마크 수치 없음(tests/forbidden_tokens.txt 가드 전제).
보기 라벨은 685·684·680 설문지의 문구를 픽스처로 쓴다.
"""

from __future__ import annotations

import pytest

from core.question_profile import (RESERVE_PROFILE_GENERAL,
                                   RESERVE_PROFILE_POLICY_EVALUATION,
                                   classify_reserve_profile,
                                   policy_evaluation_qids, reserve_profiles)
from core.reserve_target import (POLICY_EVAL_HINT, blend_reserve_targets,
                                 build_reserve_target_prompt)

RESERVE_OPTION = "어느 쪽도 아니다 / 잘 모르겠다(의견 유보)"

# 685호 Q3 — 정책 수행 평가(2점 척도). 판별 대상의 기준형.
POLICY_Q = {
    "id": "Q3",
    "text": "귀하는 현 정부가 경제 정책을 잘하고 있다고 보십니까, "
            "아니면 잘못하고 있다고 보십니까?",
    "type": "single",
    "options": ["잘하고 있다", "잘못하고 있다", RESERVE_OPTION],
}

# 685호 Q1 — 대통령 직무 평가. 보기 구조는 같지만 정책 문항이 아니다.
JOB_Q = {
    "id": "Q1",
    "text": "귀하는 요즘 이재명 대통령이 대통령으로서의 직무를 잘 수행하고 "
            "있다고 보십니까, 혹은 잘못 수행하고 있다고 보십니까?",
    "type": "single",
    "options": ["잘하고 있다", "잘못하고 있다", RESERVE_OPTION],
}

# 685호 Q1의 실제 조사 방식 — 재질문 1회가 명시된 경우.
REASK_Q = {
    "id": "Q1",
    "text": "귀하는 요즘 대통령이 직무를 잘 수행하고 있다고 보십니까? "
            "(긍정/부정을 답하지 않은 경우 재질문) 정부 정책 전반은?",
    "type": "single",
    "options": ["잘하고 있다", "잘못하고 있다", RESERVE_OPTION],
}

# 680호 Q3 — 정책 '방향' 선택. 평가 보기쌍이 없다.
DIRECTION_Q = {
    "id": "Q5",
    "text": "정부의 주택 시장 정책은 다음 두 가지 방향 중 어느 쪽에 더 "
            "중점을 두어야 한다고 보십니까?",
    "type": "single",
    "options": ["집값, 주택 매매 가격 안정", "전월세, 주택 임대료 안정",
                "잘 모르겠다(의견 유보)"],
}

# 684호 Q4 — 평가형이지만 정책 대상이 아니다(법원 판결).
RULING_Q = {
    "id": "Q4",
    "text": "최근 대법원의 파기환송 판결에 대해 어떻게 생각하십니까?",
    "type": "single",
    "options": ["잘된 판결이다", "잘못된 판결이다", "잘 모르겠다(의견 유보)"],
}

# 정당 지지 문항 — 텍스트에 '정책'이 있어도 판별 대상이 아니다.
PARTY_Q = {
    "id": "Q2",
    "text": "어느 정당이 정책을 잘하고 있다고 보십니까?",
    "type": "single",
    "options": ["더불어민주당", "국민의힘", "지지하는 정당 없다 / 잘 모르겠다"],
}


class TestClassify:
    def test_policy_evaluation_type(self):
        assert (classify_reserve_profile(POLICY_Q)
                == RESERVE_PROFILE_POLICY_EVALUATION)

    def test_job_approval_is_general(self):
        # 보기 구조가 같아도 정책 대상이 아니면 일반 — 684호 Q1 회귀 방지.
        assert classify_reserve_profile(JOB_Q) == RESERVE_PROFILE_GENERAL

    def test_reask_question_is_general(self):
        # 재질문은 중도·모름을 긍정·부정으로 밀어 넣으므로 유보 구성이 다르다.
        assert classify_reserve_profile(REASK_Q) == RESERVE_PROFILE_GENERAL

    def test_policy_direction_without_eval_pair_is_general(self):
        # 680호 Q3 — 정책 문항이지만 2점 평가쌍이 없다.
        assert classify_reserve_profile(DIRECTION_Q) == RESERVE_PROFILE_GENERAL

    def test_ruling_evaluation_is_general(self):
        # 684호 Q4 — 평가형이지만 정책 수행 평가가 아니다.
        assert classify_reserve_profile(RULING_Q) == RESERVE_PROFILE_GENERAL

    def test_party_question_excluded(self):
        assert classify_reserve_profile(PARTY_Q) == RESERVE_PROFILE_GENERAL

    def test_non_choice_and_missing_fields_are_general(self):
        assert classify_reserve_profile({"id": "Q9", "text": "정책을 잘하고 "
                                         "있다고 보십니까?", "type": "text"}) \
            == RESERVE_PROFILE_GENERAL
        assert classify_reserve_profile({}) == RESERVE_PROFILE_GENERAL
        assert classify_reserve_profile(None) == RESERVE_PROFILE_GENERAL

    def test_question_without_reserve_option_is_general(self):
        q = {"id": "Q7", "text": "정부 정책을 잘하고 있다고 봅니까?",
             "type": "single", "options": ["잘하고 있다", "잘못하고 있다"]}
        assert classify_reserve_profile(q) == RESERVE_PROFILE_GENERAL

    def test_profiles_and_qid_list(self):
        qs = [POLICY_Q, JOB_Q, DIRECTION_Q, RULING_Q, PARTY_Q]
        profiles = reserve_profiles(qs)
        assert profiles == {"Q3": RESERVE_PROFILE_POLICY_EVALUATION,
                            "Q1": RESERVE_PROFILE_GENERAL,
                            "Q5": RESERVE_PROFILE_GENERAL,
                            "Q4": RESERVE_PROFILE_GENERAL,
                            "Q2": RESERVE_PROFILE_GENERAL}
        assert policy_evaluation_qids(qs) == ["Q3"]

    def test_no_questions(self):
        assert policy_evaluation_qids(None) == []
        assert policy_evaluation_qids([]) == []
        assert reserve_profiles(None) == {}


class TestPromptHint:
    def test_hint_only_on_policy_question(self):
        prompt = build_reserve_target_prompt([POLICY_Q, JOB_Q])
        assert prompt.count(POLICY_EVAL_HINT) == 1
        # 유형 안내는 해당 문항 블록 바로 뒤에 붙는다.
        block = prompt.split("[Q1]")[0]
        assert POLICY_EVAL_HINT in block

    def test_general_only_prompt_is_unchanged(self):
        prompt = build_reserve_target_prompt([JOB_Q, RULING_Q])
        assert POLICY_EVAL_HINT not in prompt

    def test_hint_has_no_numbers(self):
        # 벤치마크 수치를 프롬프트로 흘리지 않는다(수치 표기 없음).
        assert "%" not in POLICY_EVAL_HINT
        assert "0." not in POLICY_EVAL_HINT


class TestHoldRealized:
    def test_policy_question_keeps_realized(self):
        # 추출 8.0 / 실현 22.7 → 평균 15.35가 아니라 실현을 목표로 지킨다.
        out, info = blend_reserve_targets({"Q3": 0.08}, {"Q3": 22.7},
                                          hold_realized_qids=["Q3"])
        assert out["Q3"] == pytest.approx(0.227, abs=1e-9)
        assert info["실현하한"]["Q3"] == pytest.approx(22.7, abs=0.05)
        assert info["보정"] == {}
        assert "실현 하한" in info["사유"]

    def test_without_argument_behaviour_is_unchanged(self):
        # ④ 회귀 — 11·12차 동작 그대로(평균).
        out, info = blend_reserve_targets({"Q3": 0.08}, {"Q3": 22.7})
        assert out["Q3"] == pytest.approx((0.08 + 0.227) / 2, abs=1e-9)
        assert info["실현하한"] == {}

    def test_other_questions_in_same_call_are_unaffected(self):
        out, info = blend_reserve_targets(
            {"Q1": 0.07, "Q3": 0.08},
            {"Q1": 10.3, "Q3": 22.7},
            hold_realized_qids=["Q3"])
        assert out["Q1"] == pytest.approx((0.07 + 0.103) / 2, abs=1e-9)
        assert out["Q3"] == pytest.approx(0.227, abs=1e-9)
        assert set(info["보정"]) == {"Q1"}
        assert set(info["실현하한"]) == {"Q3"}

    def test_realized_below_extraction_keeps_12cha_guard(self):
        # 실현이 추출보다 낮으면 하향 평균을 버리고 추출 목표를 지킨다(12차).
        out, info = blend_reserve_targets({"Q3": 0.17}, {"Q3": 12.0},
                                          hold_realized_qids=["Q3"])
        assert out["Q3"] == pytest.approx(0.17, abs=1e-9)
        assert info["실현하한"] == {}
        assert info["유지"]["Q3"] == pytest.approx(17.0, abs=0.05)

    def test_missing_realized_keeps_extraction_target(self):
        out, info = blend_reserve_targets({"Q3": 0.08}, {"Q1": 10.0},
                                          hold_realized_qids=["Q3"])
        assert out["Q3"] == pytest.approx(0.08, abs=1e-9)
        assert info["실현하한"] == {}

    def test_hold_is_clamped_to_allowed_range(self):
        out, info = blend_reserve_targets({"Q3": 0.08}, {"Q3": 99.0},
                                          hold_realized_qids=["Q3"])
        from core.reserve_target import RESERVE_TARGET_MAX
        assert out["Q3"] == pytest.approx(RESERVE_TARGET_MAX, abs=1e-9)

    def test_inputs_not_mutated_and_deterministic(self):
        targets = {"Q3": 0.08, "Q1": 0.07}
        realized = {"Q3": 22.7, "Q1": 10.3}
        hold = ["Q3"]
        first, _ = blend_reserve_targets(targets, realized, hold_realized_qids=hold)
        second, _ = blend_reserve_targets(targets, realized,
                                         hold_realized_qids=hold)
        assert first == second
        assert targets == {"Q3": 0.08, "Q1": 0.07}
        assert realized == {"Q3": 22.7, "Q1": 10.3}
        assert hold == ["Q3"]

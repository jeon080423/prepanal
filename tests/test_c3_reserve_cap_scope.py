"""C3 유보 상한 **범위 분리**·**재분배 비편향** 테스트 (피주임, 이슈 #4).

대상: core/reserve_cap.py (+ core/strategies.py의 배선을 통한 앱 동작)

배경 (2026-11-27 조사 홀드아웃에서 확인된 부작용):
    C3 1차 구현은 '지지하는 정당 없다 / 잘 모르겠다'(정당 지지도의 무당·유보),
    '어느 쪽도 아니다 / 잘 모르겠다(의견 유보)'(직무 평가의 중도·유보) 같은
    복합 라벨을 '유보'로 판정해 0.20 상한으로 눌렀다. 무당층은 실제 응답
    범주이므로 정당 지지도가 부풀려졌다(Q2 무당·유보가 10%p 깎임).

여기서 고정하는 계약:
    ① 범위 분리 — 실질 비의견(무당·중도·해당 없음) 보기는 어떤 확률에서도
       깎이지 않는다. 순수 유보만 상한 대상이다.
    ② 재분배 — 초과분은 비유보 보기의 원래 확률 비율 그대로 정확히
       비례한다(보기 순서·좌우 위치 무관, 질량 보존, 멱등).

문항 픽스처는 684·683·680 설문지의 실제 보기 라벨을 그대로 쓴다.
실제 LLM 호출 없음 — 확률 dict 픽스처와 generate_fn 스텁만 쓴다.
비밀값·벤치마크 목표 수치 없음(tests/forbidden_tokens.txt 가드 통과 전제).
"""

from __future__ import annotations

import itertools

import pytest

from core.reserve_cap import (
    CLASS_NONOPINION_SUBSTANTIVE,
    CLASS_PURE_RESERVE,
    CLASS_SUBSTANTIVE,
    apply_reserve_cap,
    cap_for_level,
    classify_option,
    is_nonopinion_substantive_option,
    is_reserve_option,
    reserve_options,
    substantive_gain_ratios,
    substantive_nonopinion_options,
    summarize_cap_log,
)

# ---------------------------------------------------------------------------
# 실제 문항 보기 패턴 (684·683·680 설문지)
# ---------------------------------------------------------------------------
JOB_APPROVE = "잘하고 있다"
JOB_DISAPPROVE = "잘못하고 있다"
JOB_NEITHER_RESERVE = "어느 쪽도 아니다 / 잘 모르겠다(의견 유보)"

PARTY_OPTIONS = [
    "더불어민주당",
    "국민의힘",
    "조국혁신당",
    "개혁신당",
    "진보당",
    "이외 정당/단체",
]
NO_PARTY_RESERVE = "지지하는 정당 없다 / 잘 모르겠다"

Q684 = {
    "Q1": [JOB_APPROVE, JOB_DISAPPROVE, JOB_NEITHER_RESERVE],
    "Q2": PARTY_OPTIONS + [NO_PARTY_RESERVE],
    "Q3": ["내란이다", "내란이 아니다", "잘 모르겠다(의견 유보)"],
    "Q4": ["잘된 판결이다", "잘못된 판결이다", "잘 모르겠다(의견 유보)"],
    "Q5": ["찬성한다", "반대한다", "잘 모르겠다(의견 유보)"],
}

Q683 = {
    "Q1": [JOB_APPROVE, JOB_DISAPPROVE, JOB_NEITHER_RESERVE],
    "Q2": PARTY_OPTIONS + [NO_PARTY_RESERVE],
    "Q3": ["현 정부를 지원하기 위해 여당 후보가 많이 당선돼야 한다",
           "현 정부를 견제하기 위해 야당 후보가 많이 당선돼야 한다",
           "잘 모르겠다(의견 유보)"],
    "Q4": ["좋아질 것", "나빠질 것", "비슷할 것", "잘 모르겠다(의견 유보)"],
}

Q680 = {
    # 680 비정치·주택 5문항
    "H1": ["오를 것이다", "내릴 것이다", "변화 없을 것이다", "잘 모르겠다(의견 유보)"],
    "H2": ["오를 것이다", "내릴 것이다", "변화 없을 것이다", "잘 모르겠다(의견 유보)"],
    "H3": ["집값, 주택 매매 가격 안정", "전월세, 주택 임대료 안정",
           "잘 모르겠다(의견 유보)"],
    "H4": ["있다", "없다"],
    "H5": ["아파트/주택", "땅/토지", "주식", "적금/예금",
           "비트코인 등 가상자산", "펀드", "채권", "잘 모르겠다(의견 유보)"],
    # 680 비정치·경제생활 5문항
    "E1": ["좋아질 것이다", "나빠질 것이다", "비슷할 것이다", "잘 모르겠다"],
    "E2": ["좋아질 것이다", "나빠질 것이다", "비슷할 것이다", "잘 모르겠다"],
    "E3": ["증가할 것이다", "감소할 것이다", "비슷할 것이다", "잘 모르겠다"],
    "E4": ["현재보다 오를 것이다", "현재보다 내릴 것이다", "변화 없을 것이다",
           "잘 모르겠다"],
    "E5": ["거래하거나 보유한 적 있다", "없다"],
}


def _probs(options: list[str], weights: list[float]) -> dict[str, float]:
    assert len(options) == len(weights)
    return dict(zip(options, weights))


# ---------------------------------------------------------------------------
# ① 보기 계층 분류
# ---------------------------------------------------------------------------
class TestOptionClassification:
    def test_q1_neither_reserve_is_nonopinion(self):
        # '어느 쪽도 아니다'는 중도 실질 선택지 — 유보로 눌러 양극으로 밀지 않는다.
        assert classify_option(JOB_NEITHER_RESERVE) == CLASS_NONOPINION_SUBSTANTIVE
        assert not is_reserve_option(JOB_NEITHER_RESERVE)

    def test_q2_no_party_reserve_is_nonopinion(self):
        # 무당층은 정당 지지도의 실제 응답 범주다.
        assert classify_option(NO_PARTY_RESERVE) == CLASS_NONOPINION_SUBSTANTIVE
        assert not is_reserve_option(NO_PARTY_RESERVE)

    def test_pure_reserve_labels(self):
        for label in ("잘 모르겠다(의견 유보)", "잘 모르겠다", "모름", "무응답",
                      "모름/무응답", "의견 유보", "판단 유보"):
            assert classify_option(label) == CLASS_PURE_RESERVE, label

    def test_substantive_nonopinion_variants(self):
        for label in ("무당층", "지지하는 정당 없다", "지지하는 정당이 없다",
                      "지지 정당 없음", "어느 쪽도 아니다", "어느쪽도 아니다",
                      "없음(해당 없음)", "해당 없음"):
            assert classify_option(label) == CLASS_NONOPINION_SUBSTANTIVE, label

    def test_party_and_scale_labels_are_substantive(self):
        for label in PARTY_OPTIONS + ["잘하고 있다", "잘못하고 있다",
                                      "내란이다", "내란이 아니다",
                                      "좋아질 것이다", "비슷할 것이다",
                                      "있다", "없다", "변화 없을 것이다",
                                      "집값, 주택 매매 가격 안정"]:
            assert classify_option(label) == CLASS_SUBSTANTIVE, label

    def test_q684_scopes(self):
        assert reserve_options(Q684["Q1"]) == []
        assert reserve_options(Q684["Q2"]) == []
        assert reserve_options(Q684["Q3"]) == ["잘 모르겠다(의견 유보)"]
        assert reserve_options(Q684["Q4"]) == ["잘 모르겠다(의견 유보)"]
        assert substantive_nonopinion_options(Q684["Q1"]) == [JOB_NEITHER_RESERVE]
        assert substantive_nonopinion_options(Q684["Q2"]) == [NO_PARTY_RESERVE]

    def test_q683_scopes(self):
        assert reserve_options(Q683["Q1"]) == []
        assert reserve_options(Q683["Q2"]) == []
        assert reserve_options(Q683["Q3"]) == ["잘 모르겠다(의견 유보)"]
        assert reserve_options(Q683["Q4"]) == ["잘 모르겠다(의견 유보)"]

    def test_q680_scopes(self):
        for qid in ("H1", "H2", "H3", "H5"):
            assert reserve_options(Q680[qid]) == ["잘 모르겠다(의견 유보)"], qid
        for qid in ("E1", "E2", "E3", "E4"):
            assert reserve_options(Q680[qid]) == ["잘 모르겠다"], qid
        # 있다/없다는 유보 없음
        assert reserve_options(Q680["H4"]) == []
        assert reserve_options(Q680["E5"]) == []

    def test_composite_label_precedence_is_nonopinion(self):
        # 두 계층 문구가 함께 있으면 실질 비의견으로 판정(누르지 않는다).
        assert classify_option("무당층 / 잘 모르겠다") == CLASS_NONOPINION_SUBSTANTIVE
        assert classify_option(
            "어느 쪽도 아니다 / 무응답") == CLASS_NONOPINION_SUBSTANTIVE

    def test_custom_markers_are_respected(self):
        assert is_reserve_option("기권", markers=("기권",)) is True
        assert is_reserve_option("기권") is False
        assert classify_option(
            "무당층 / 기권", markers=("기권",),
            nonopinion_markers=("무당층",)) == CLASS_NONOPINION_SUBSTANTIVE


# ---------------------------------------------------------------------------
# ① 범위 분리 동작 — 실질 비의견 보기는 깎이지 않는다
# ---------------------------------------------------------------------------
class TestScopeSeparation:
    def test_q2_no_party_share_is_never_squeezed(self):
        # C3 회귀: 이 픽스처가 예전에는 상한에 눌려 무당·유보가 깎이고
        # 지지정당으로 재분배됐다. 이제는 아무것도 바뀌지 않아야 한다.
        probs = _probs(Q684["Q2"], [0.27, 0.31, 0.07, 0.04, 0.02, 0.02, 0.27])
        out, info = apply_reserve_cap(probs, Q684["Q2"], 0.20)

        assert info["capped"] is False
        assert info["reason"] == "only_nonopinion_substantive"
        assert info["moved"] == 0.0
        assert out == pytest.approx(probs)
        assert out[NO_PARTY_RESERVE] == pytest.approx(0.27)
        # 상한에서 빠진 보기가 계측에 남는다.
        assert info["nonopinion_excluded"] == [NO_PARTY_RESERVE]

    def test_q2_low_interest_respondent_extreme_share_is_not_squeezed(self):
        # 저관여 응답자는 무당 확률이 크다 — 그래도 누르지 않는다.
        probs = _probs(Q684["Q2"], [0.10, 0.10, 0.02, 0.01, 0.01, 0.01, 0.75])
        out, info = apply_reserve_cap(probs, Q684["Q2"], cap_for_level("낮음"))
        assert info["capped"] is False
        assert out[NO_PARTY_RESERVE] == pytest.approx(0.75)

    def test_q1_neither_reserve_is_never_squeezed(self):
        probs = _probs(Q684["Q1"], [0.35, 0.30, 0.35])
        out, info = apply_reserve_cap(probs, Q684["Q1"], 0.20)
        assert info["capped"] is False
        assert info["reason"] == "only_nonopinion_substantive"
        assert out[JOB_NEITHER_RESERVE] == pytest.approx(0.35)
        # 중도가 눌려 양극으로 밀리지 않는다.
        assert out[JOB_APPROVE] == pytest.approx(0.35)
        assert out[JOB_DISAPPROVE] == pytest.approx(0.30)

    def test_q3_pure_reserve_is_still_capped(self):
        probs = _probs(Q684["Q3"], [0.50, 0.25, 0.25])
        out, info = apply_reserve_cap(probs, Q684["Q3"], 0.20)
        assert info["capped"] is True
        assert info["reason"] == "capped"
        assert out["잘 모르겠다(의견 유보)"] == pytest.approx(0.20)
        # 양쪽 실질 보기가 비율대로 함께 늘어난다(한쪽으로 쏠리지 않는다).
        assert out["내란이다"] > 0.50
        assert out["내란이 아니다"] > 0.25
        assert out["내란이다"] / out["내란이 아니다"] == pytest.approx(0.50 / 0.25)

    def test_mixed_question_caps_only_pure_reserve(self):
        opts = ["찬성", "반대", "어느 쪽도 아니다", "잘 모르겠다"]
        probs = {"찬성": 0.35, "반대": 0.30, "어느 쪽도 아니다": 0.10,
                 "잘 모르겠다": 0.25}
        out, info = apply_reserve_cap(probs, opts, 0.20)
        assert info["capped"] is True
        assert out["잘 모르겠다"] == pytest.approx(0.20)
        # 중도 보기는 눌리지 않고, 재분배로 조금 늘어난다(비유보로 취급).
        assert out["어느 쪽도 아니다"] > 0.10
        assert info["nonopinion_excluded"] == ["어느 쪽도 아니다"]

    def test_no_reserve_question_is_noop(self):
        probs = _probs(Q680["H4"], [0.49, 0.51])
        out, info = apply_reserve_cap(probs, Q680["H4"], 0.20)
        assert info["capped"] is False
        assert info["reason"] == "no_reserve_option"
        assert out == pytest.approx(probs)

    def test_under_cap_is_noop_for_economy_question(self):
        probs = _probs(Q680["E1"], [0.27, 0.37, 0.24, 0.12])
        out, info = apply_reserve_cap(probs, Q680["E1"], 0.20)
        assert info["capped"] is False
        assert info["reason"] == "under_cap"
        assert out == pytest.approx(probs)

    def test_capped_economy_question_keeps_middle_option(self):
        probs = _probs(Q680["E1"], [0.30, 0.25, 0.20, 0.25])
        out, info = apply_reserve_cap(probs, Q680["E1"], 0.20)
        assert info["capped"] is True
        assert out["잘 모르겠다"] == pytest.approx(0.20)
        # '비슷할 것이다'는 실질 보기 — 줄지 않고, 다른 실질 보기와 같은 비율로 는다.
        assert out["비슷할 것이다"] > 0.20
        assert out["비슷할 것이다"] / out["좋아질 것이다"] == pytest.approx(
            0.20 / 0.30, rel=1e-12)


# ---------------------------------------------------------------------------
# ② 재분배 비례·비편향
# ---------------------------------------------------------------------------
CAPPED_CASES = [
    (Q684["Q3"], [0.45, 0.35, 0.20 + 0.10], 0.20),
    (Q683["Q3"], [0.35, 0.40, 0.25], 0.20),
    (Q683["Q4"], [0.24, 0.38, 0.14, 0.24], 0.20),
    (Q680["H1"], [0.30, 0.25, 0.15, 0.30], 0.20),
    (Q680["H5"], [0.20, 0.10, 0.15, 0.10, 0.05, 0.05, 0.05, 0.30], 0.20),
    (Q680["E4"], [0.30, 0.25, 0.15, 0.30], 0.20),
]


class TestProportionalRedistribution:
    @pytest.mark.parametrize("options,weights,cap", CAPPED_CASES)
    def test_gain_ratios_are_identical(self, options, weights, cap):
        probs = _probs(options, weights)
        out, info = apply_reserve_cap(probs, options, cap)
        assert info["capped"] is True
        ratios = substantive_gain_ratios(probs, out, options)
        assert ratios, "비유보 보기 증가율이 비어 있으면 검증이 아니다"
        values = list(ratios.values())
        assert max(values) - min(values) == pytest.approx(0.0, abs=1e-12)
        assert info["redistribution_spread"] == pytest.approx(0.0, abs=1e-12)

    @pytest.mark.parametrize("options,weights,cap", CAPPED_CASES)
    def test_mass_is_conserved(self, options, weights, cap):
        probs = _probs(options, weights)
        out, info = apply_reserve_cap(probs, options, cap)
        assert sum(out.values()) == pytest.approx(sum(probs.values()), abs=1e-12)
        assert info["reserve_after"] == pytest.approx(info["cap"] * info["total"],
                                                     abs=1e-12)

    @pytest.mark.parametrize("options,weights,cap", CAPPED_CASES)
    def test_substantive_never_decreases_and_reserve_never_grows(
            self, options, weights, cap):
        probs = _probs(options, weights)
        out, info = apply_reserve_cap(probs, options, cap)
        for o in options:
            if is_reserve_option(o):
                assert out[o] <= probs[o] + 1e-12
            else:
                assert out[o] >= probs[o] - 1e-12

    @pytest.mark.parametrize("options,weights,cap", CAPPED_CASES)
    def test_option_order_does_not_change_result(self, options, weights, cap):
        # 보기 순서(위치) 편향이 있으면 결과가 달라진다 — 순열 전수 비교.
        probs = _probs(options, weights)
        base_out, _ = apply_reserve_cap(probs, options, cap)
        if len(options) > 4:
            orders = list(itertools.islice(itertools.permutations(options), 1, 13))
        else:
            orders = list(itertools.permutations(options))
        for order in orders:
            out, _ = apply_reserve_cap(probs, list(order), cap)
            for o in options:
                assert out[o] == pytest.approx(base_out[o], abs=1e-12), (order, o)

    def test_symmetric_poles_get_identical_mass(self):
        # 좌우 대칭 픽스처: 어느 한쪽도 더 받지 않는다(성향 편향 0).
        opts = ["진보 성향 정당", "보수 성향 정당", "잘 모르겠다(의견 유보)"]
        probs = {"진보 성향 정당": 0.40, "보수 성향 정당": 0.40,
                 "잘 모르겠다(의견 유보)": 0.20}
        out, info = apply_reserve_cap(probs, opts, 0.10)
        assert info["capped"] is True
        assert out["진보 성향 정당"] == pytest.approx(out["보수 성향 정당"],
                                                abs=1e-15)
        assert out["진보 성향 정당"] == pytest.approx(0.45, abs=1e-12)

    def test_symmetric_683_q3_poles(self):
        probs = _probs(Q683["Q3"], [0.40, 0.40, 0.20])
        out, _ = apply_reserve_cap(probs, Q683["Q3"], 0.10)
        assert out[Q683["Q3"][0]] == pytest.approx(out[Q683["Q3"][1]],
                                                   abs=1e-15)

    def test_multiple_pure_reserves_keep_internal_ratio(self):
        opts = ["찬성", "반대", "모름", "무응답"]
        probs = {"찬성": 0.40, "반대": 0.30, "모름": 0.20, "무응답": 0.10}
        out, info = apply_reserve_cap(probs, opts, 0.15)
        assert info["capped"] is True
        assert out["모름"] / out["무응답"] == pytest.approx(2.0, rel=1e-12)
        assert out["모름"] + out["무응답"] == pytest.approx(0.15, abs=1e-12)

    def test_idempotent(self):
        probs = _probs(Q684["Q3"], [0.45, 0.30, 0.25])
        once, info1 = apply_reserve_cap(probs, Q684["Q3"], 0.20)
        twice, info2 = apply_reserve_cap(once, Q684["Q3"], 0.20)
        assert info1["capped"] is True
        assert info2["capped"] is False
        assert info2["reason"] == "under_cap"
        assert twice == pytest.approx(once, abs=1e-12)

    def test_zero_mass_option_stays_zero(self):
        probs = _probs(Q683["Q4"], [0.50, 0.30, 0.0, 0.20])
        out, info = apply_reserve_cap(probs, Q683["Q4"], 0.10)
        assert info["capped"] is True
        assert out["비슷할 것"] == 0.0

    def test_unnormalized_input_uses_share_semantics(self):
        # 합이 1이 아닌 분포에서도 상한은 '비중' 기준으로 동일하게 적용된다.
        opts = ["가", "나", "잘 모르겠다"]
        small = {"가": 0.40, "나": 0.30, "잘 모르겠다": 0.30}
        big = {k: v * 4 for k, v in small.items()}
        out_s, info_s = apply_reserve_cap(small, opts, 0.20)
        out_b, info_b = apply_reserve_cap(big, opts, 0.20)
        assert info_s["reserve_share_after"] == pytest.approx(0.20, abs=1e-12)
        assert info_b["reserve_share_after"] == pytest.approx(0.20, abs=1e-12)
        # 같은 비중 → 같은 비율 결과 (질량 크기와 무관)
        assert (out_s["가"] / out_s["나"]) == pytest.approx(
            out_b["가"] / out_b["나"], rel=1e-12)
        assert info_b["moved"] == pytest.approx(info_s["moved"] * 4, rel=1e-12)

    def test_input_not_mutated(self):
        probs = _probs(Q684["Q3"], [0.45, 0.30, 0.25])
        snapshot = dict(probs)
        apply_reserve_cap(probs, Q684["Q3"], 0.20)
        assert probs == snapshot


class TestInstrumentation:
    def test_info_exposes_shares_and_scope(self):
        probs = _probs(Q684["Q3"], [0.45, 0.30, 0.25])
        _, info = apply_reserve_cap(probs, Q684["Q3"], 0.20)
        assert info["total"] == pytest.approx(1.0)
        assert info["reserve_share_before"] == pytest.approx(0.25)
        assert info["reserve_share_after"] == pytest.approx(0.20)
        assert info["moved_share"] == pytest.approx(0.05)
        assert info["nonopinion_excluded"] == []

    def test_summary_keeps_existing_keys_and_adds_scope_counts(self):
        q2 = _probs(Q684["Q2"], [0.27, 0.31, 0.07, 0.04, 0.02, 0.02, 0.27])
        q3 = _probs(Q684["Q3"], [0.45, 0.30, 0.25])
        _, info_q2 = apply_reserve_cap(q2, Q684["Q2"], 0.20)
        _, info_q3 = apply_reserve_cap(q3, Q684["Q3"], 0.20)
        s = summarize_cap_log([info_q2, info_q3])

        for key in ("상한 적용 건수", "상한 적용 비율", "이동 질량 합계",
                    "평균 유보(적용 전)", "평균 유보(적용 후)"):
            assert key in s
        assert s["상한 적용 건수"] == 1
        assert s["실질 비의견 제외 건수"] == 1
        assert s["재분배 편차(최대)"] == pytest.approx(0.0, abs=1e-12)


# ---------------------------------------------------------------------------
# 배선을 통한 앱 동작 (core/strategies.py 수정 없이 확인)
# ---------------------------------------------------------------------------
class TestWiringOnRealQuestionnaires:
    def _info(self, q, weights, level):
        from core.strategies import _apply_cap_for_respondent

        class _Ctx:
            pass

        ctx = _Ctx()
        probs = _probs(q["options"], weights)
        out, info = _apply_cap_for_respondent(ctx, q, probs, level)
        return probs, out, info, getattr(ctx, "cap_log", None)

    def _q(self, qid, options):
        return {"id": qid, "text": "문항", "type": "single", "options": options}

    def test_684_q2_low_interest_is_untouched(self):
        """이슈 #68 계약: 정당 지지 문항은 유보 상한 경로에서 빠진다.

        예전에는 호출만 하고 `only_nonopinion_substantive`로 거절되어
        로그를 남겼는데(7차 133건), 그 로그가 "상한이 무당을 눌렀다"로
        오독됐다. 이제는 (probs, None)·로그 없음이다.
        """
        probs, out, info, log = self._info(
            {"id": "Q2", "text": "현재 어느 정당을 지지하십니까?",
             "type": "single", "options": Q684["Q2"]},
            [0.10, 0.10, 0.02, 0.01, 0.01, 0.01, 0.75], "낮음")
        assert info is None
        assert log is None
        assert out is probs
        assert out[NO_PARTY_RESERVE] == pytest.approx(0.75)

    def test_684_q1_low_interest_is_capped_by_composite_tier(self):
        """4차 ② 이후 계약: Q1의 복합 라벨('어느 쪽도 아니다 / 잘 모르겠다')은
        전 관심도 복합 상한 대상이다 — 낮음은 0.20(C3 순수 유보와 같은 값).
        (C3 당시에는 실질 비의견으로 분류돼 상한이 걸리지 않았다.)"""
        _, out, info, log = self._info(
            self._q("Q1", Q684["Q1"]), [0.20, 0.25, 0.55], "낮음")
        assert info["capped"] is True
        assert info["capped_kind"] == "composite"
        assert out[JOB_NEITHER_RESERVE] == pytest.approx(0.20)
        assert out[JOB_APPROVE] / out[JOB_DISAPPROVE] == pytest.approx(0.20 / 0.25)
        assert log and log[-1]["capped_kind"] == "composite"

    def test_684_q3_low_interest_is_capped_at_level_cap(self):
        _, out, info, _ = self._info(
            self._q("Q3", Q684["Q3"]), [0.40, 0.25, 0.35], "낮음")
        assert info["capped"] is True
        assert out["잘 모르겠다(의견 유보)"] == pytest.approx(
            cap_for_level("낮음"))
        assert out["내란이다"] / out["내란이 아니다"] == pytest.approx(0.40 / 0.25)

    def test_683_q4_low_interest_is_capped(self):
        _, out, info, _ = self._info(
            self._q("Q4", Q683["Q4"]), [0.25, 0.35, 0.10, 0.30], "낮음")
        assert info["capped"] is True
        assert out["잘 모르겠다(의견 유보)"] == pytest.approx(0.20)

    def test_medium_interest_is_never_capped(self):
        _, out, info, log = self._info(
            self._q("Q3", Q684["Q3"]), [0.40, 0.25, 0.35], "보통")
        assert info is None
        assert out["잘 모르겠다(의견 유보)"] == pytest.approx(0.35)
        assert log is None

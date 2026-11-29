"""C3 유보 상한 후처리 계약 테스트 (피주임).

대상: core/reserve_cap.py
C2 부작용 보정의 한 축 — 순수 유보 확률 비중이 관심도 수준별 상한을 넘으면
초과분을 비유보 보기에 비례 재배분한다. 질량 보존·순수 함수·no-op 조건을
여기서 고정한다.

계약 변경(이슈 #4): '지지하는 정당 없다', '어느 쪽도 아니다' 같은 실질
비의견 보기는 더 이상 유보가 아니다(상한 대상 제외). 그 동작과 재분배
비편향 검증은 tests/test_c3_reserve_cap_scope.py에 있다.
"""

from __future__ import annotations

import copy

import pytest

from core.reserve_cap import (
    DEFAULT_RESERVE_CAP,
    NO_CAP,
    RESERVE_CAP_BY_LEVEL,
    apply_reserve_cap,
    cap_for_level,
    is_nonopinion_substantive_option,
    is_reserve_option,
    reserve_options,
    substantive_nonopinion_options,
    summarize_cap_log,
)

# 순수 유보 라벨(상한 대상).
PURE_RESERVE = "잘 모르겠다(의견 유보)"
# 684/683 Q1·Q2의 복합 라벨 — 실질 비의견 + 유보가 한 보기에 묶여 있다.
Q1_COMPOSITE = "어느 쪽도 아니다 / 잘 모르겠다(의견 유보)"
Q2_COMPOSITE = "지지하는 정당 없다 / 잘 모르겠다"

Q1_OPTIONS = ["잘하고 있다", "잘못하고 있다", PURE_RESERVE]
Q2_OPTIONS = [
    "더불어민주당",
    "국민의힘",
    "조국혁신당",
    Q2_COMPOSITE,
]


class TestReserveDetection:
    def test_pure_reserve_option_detected(self):
        assert is_reserve_option(PURE_RESERVE)
        assert is_reserve_option("모름")
        assert is_reserve_option("무응답")
        assert not is_reserve_option(Q1_OPTIONS[0])
        assert not is_reserve_option(Q1_OPTIONS[1])

    def test_q1_composite_is_substantive_nonopinion_not_reserve(self):
        # '어느 쪽도 아니다'는 중도 실질 선택지 — 눌러서 양극으로 밀지 않는다.
        assert not is_reserve_option(Q1_COMPOSITE)
        assert is_nonopinion_substantive_option(Q1_COMPOSITE)

    def test_q2_composite_is_substantive_nonopinion_not_reserve(self):
        # '지지하는 정당 없다'(무당층)는 정당 지지도의 실제 응답 범주다.
        assert not is_reserve_option(Q2_COMPOSITE)
        assert is_nonopinion_substantive_option(Q2_COMPOSITE)

    def test_q2_reserve_options_exclude_nonopinion(self):
        assert reserve_options(Q2_OPTIONS) == []
        assert substantive_nonopinion_options(Q2_OPTIONS) == [Q2_COMPOSITE]

    def test_order_preserved(self):
        opts = ["모름", "가", "나", "잘 모르겠다"]
        assert reserve_options(opts) == ["모름", "잘 모르겠다"]

    def test_custom_markers_override(self):
        # 마커를 주면 기본 마커 대신 그것만 쓴다.
        assert reserve_options(["기권"], markers=("기권",)) == ["기권"]
        assert reserve_options(["기권"]) == []


class TestCapForLevel:
    def test_levels_have_expected_starting_values(self):
        assert cap_for_level("낮음") == pytest.approx(0.20)
        assert cap_for_level("보통") == pytest.approx(0.14)
        assert cap_for_level("높음") == pytest.approx(0.10)

    def test_unknown_or_missing_level_uses_default(self):
        assert cap_for_level(None) == pytest.approx(DEFAULT_RESERVE_CAP)
        assert cap_for_level("매우 높음") == pytest.approx(DEFAULT_RESERVE_CAP)

    def test_caps_are_not_benchmark_targets(self):
        # 가드: 유보 목표치를 상한으로 그대로 쓰지 않았는지 확인하는 성질
        # (0에 가까운 값은 '목표 맞추기'가 되므로 금지).
        assert all(v >= 0.08 for v in RESERVE_CAP_BY_LEVEL.values())

    def test_monotonic_in_interest(self):
        assert (cap_for_level("낮음") > cap_for_level("보통")
                > cap_for_level("높음"))


class TestApplyCap:
    def test_caps_and_redistributes_proportionally(self):
        probs = {
            "잘하고 있다": 0.30,
            "잘못하고 있다": 0.45,
            PURE_RESERVE: 0.25,
        }
        before_total = sum(probs.values())
        out, info = apply_reserve_cap(probs, Q1_OPTIONS, 0.20)

        assert info["capped"] is True
        assert info["reserve_before"] == pytest.approx(0.25)
        assert info["reserve_after"] == pytest.approx(0.20)
        assert info["moved"] == pytest.approx(0.05)
        # 질량 보존
        assert sum(out.values()) == pytest.approx(before_total)
        # 실질 보기는 30:45 비율을 유지한 채 늘어난다
        assert out["잘하고 있다"] / out["잘못하고 있다"] == pytest.approx(30 / 45)
        assert out["잘하고 있다"] == pytest.approx(0.30 + 0.05 * (0.30 / 0.75))

    def test_noop_when_under_cap(self):
        probs = {"가": 0.5, "나": 0.4, "모름": 0.1}
        out, info = apply_reserve_cap(probs, ["가", "나", "모름"], 0.20)
        assert info["capped"] is False
        assert info["reason"] == "under_cap"
        assert out == pytest.approx(probs)

    def test_noop_when_no_reserve_option(self):
        probs = {"가": 0.6, "나": 0.4}
        out, info = apply_reserve_cap(probs, ["가", "나"], 0.10)
        assert info["capped"] is False
        assert info["reason"] == "no_reserve_option"
        assert out == pytest.approx(probs)

    def test_noop_when_only_reserve_option(self):
        probs = {"모름": 1.0}
        out, info = apply_reserve_cap(probs, ["모름"], 0.10)
        assert info["capped"] is False
        assert info["reason"] == "no_substantive_option"
        assert out == pytest.approx(probs)

    def test_noop_when_substantive_mass_is_zero(self):
        probs = {"가": 0.0, "나": 0.0, "모름": 1.0}
        out, info = apply_reserve_cap(probs, ["가", "나", "모름"], 0.10)
        assert info["capped"] is False
        assert info["reason"] == "no_substantive_mass"
        assert out == pytest.approx(probs)

    def test_cap_disabled(self):
        probs = {"가": 0.5, "모름": 0.5}
        out, info = apply_reserve_cap(probs, ["가", "모름"], NO_CAP)
        assert info["capped"] is False
        assert info["reason"] == "cap_disabled"

    def test_does_not_mutate_input(self):
        probs = {"가": 0.5, "나": 0.2, "모름": 0.3}
        snapshot = copy.deepcopy(probs)
        apply_reserve_cap(probs, ["가", "나", "모름"], 0.10)
        assert probs == snapshot

    def test_output_has_every_option_even_if_missing_in_input(self):
        probs = {"가": 0.5, "모름": 0.5}
        out, _ = apply_reserve_cap(probs, ["가", "나", "모름"], 0.20)
        assert set(out) == {"가", "나", "모름"}
        assert out["나"] == 0.0

    def test_multiple_reserve_options_keep_their_ratio(self):
        opts = ["가", "나", "모름", "무응답"]
        probs = {"가": 0.4, "나": 0.3, "모름": 0.2, "무응답": 0.1}
        out, info = apply_reserve_cap(probs, opts, 0.15)
        assert info["capped"] is True
        assert out["모름"] / out["무응답"] == pytest.approx(2.0)
        assert out["모름"] + out["무응답"] == pytest.approx(0.15)
        assert sum(out.values()) == pytest.approx(1.0)

    def test_unnormalized_input_capped_by_share(self):
        # 정규화 전 분포(합 != 1)도 **비중**으로 판정·재배분한다.
        # (합이 1이 아닐 때 질량 절대값 상한은 응답자마다 강도가 달라진다.)
        probs = {"가": 3.0, "나": 1.0, "모름": 2.0}  # 유보 비중 1/3
        out, info = apply_reserve_cap(probs, ["가", "나", "모름"], 0.20)
        assert info["capped"] is True
        assert sum(out.values()) == pytest.approx(6.0)
        assert info["total"] == pytest.approx(6.0)
        assert out["모름"] == pytest.approx(1.2)          # 0.20 * 6.0
        assert out["모름"] / sum(out.values()) == pytest.approx(0.20)

    def test_all_zero_input(self):
        probs = {"가": 0.0, "모름": 0.0}
        out, info = apply_reserve_cap(probs, ["가", "모름"], 0.10)
        assert info["capped"] is False
        assert out == {"가": 0.0, "모름": 0.0}


class TestSummary:
    def test_summary_counts_only_capped(self):
        infos = [
            {"capped": True, "moved": 0.05, "reserve_before": 0.25, "reserve_after": 0.20},
            {"capped": False, "moved": 0.0, "reserve_before": 0.10, "reserve_after": 0.10},
            {"capped": True, "moved": 0.03, "reserve_before": 0.23, "reserve_after": 0.20},
            {"capped": False, "moved": 0.0, "reserve_before": 0.05, "reserve_after": 0.05},
        ]
        s = summarize_cap_log(infos)
        assert s["상한 적용 건수"] == 2
        assert s["상한 적용 비율"] == pytest.approx(0.5)
        assert s["이동 질량 합계"] == pytest.approx(0.08)
        assert s["평균 유보(적용 전)"] == pytest.approx((0.25 + 0.10 + 0.23 + 0.05) / 4)
        assert s["평균 유보(적용 후)"] == pytest.approx((0.20 + 0.10 + 0.20 + 0.05) / 4)

    def test_summary_empty(self):
        s = summarize_cap_log([])
        assert s["상한 적용 건수"] == 0
        assert s["상한 적용 비율"] == 0.0

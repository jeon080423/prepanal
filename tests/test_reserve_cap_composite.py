"""Q1 복합 라벨 유보 전용 상한 티어 테스트 (4차 릴리스 ②, 이슈 #10).

핵심 명제:
  1. 복합 라벨('어느 쪽도 아니다 / 잘 모르겠다(의견 유보)')은 **전 관심도**에서
     전용 티어로 상한이 걸린다 — C3에서는 실질 비의견으로 분류돼 상한 경로
     자체가 없었다.
  2. **정당 지지 문항의 복합 라벨(무당)은 제외** — 무당은 실제 응답 범주.
  3. 순수 유보 규칙은 **그대로** — Q3·Q4·680은 코드 경로가 바뀌지 않는다.
  4. 초과분은 비유보 보기에 원래 확률 비율대로 재배분(방향성 재배분 금지).

실제 LLM 호출 없음 — 확률 dict 픽스처와 generate_fn 스텁만 쓴다.
밴치마크 목표 수치는 쓰지 않는다(누설 가드).
"""

from __future__ import annotations

import json
import random

import pytest

from core.diagnostics import format_cap_summary
from core.reserve_cap import (
    COMPOSITE_CAP_BY_LEVEL,
    DEFAULT_COMPOSITE_CAP,
    apply_reserve_cap,
    cap_for_level,
    classify_option,
    composite_cap_for_level,
    composite_labels,
    is_composite_label,
    summarize_cap_log,
)
from core.strategies import (
    ConditionalElicitationStrategy,
    DistributionElicitationStrategy,
    GenerationContext,
    _apply_cap_for_respondent,
)

# 실제 설문 라벨 (683/684 Q1·Q3, 680 Q1)
COMPOSITE = "어느 쪽도 아니다 / 잘 모르겠다(의견 유보)"
PURE = "잘 모르겠다(의견 유보)"
NO_PARTY_COMPOSITE = "지지하는 정당 없다 / 잘 모르겠다"

Q1 = {"id": "Q1", "text": "대통령으로서의 직무를 잘 수행하고 있다고 보십니까?",
      "type": "single",
      "options": ["잘하고 있다", "잘못하고 있다", COMPOSITE]}
Q3 = {"id": "Q3", "text": "2024년 12.3 비상계엄 사태에 대해 어떻게 보십니까?",
      "type": "single",
      "options": ["내란이다", "내란이 아니다", PURE]}
Q4 = {"id": "Q4", "text": "대법원 판결에 대해 어떻게 생각하십니까?",
      "type": "single",
      "options": ["잘된 판결이다", "잘못된 판결이다", PURE]}
H680 = {"id": "Q1", "text": "1년 뒤 우리 집값은?",
        "type": "single",
        "options": ["오를 것이다", "내릴 것이다", "변화 없을 것이다", PURE]}
PARTY = {"id": "Q2", "text": "현재 어느 정당을 지지하십니까?", "type": "single",
         "options": ["더불어민주당", "국민의힘", "조국혁신당", "진보당",
                     NO_PARTY_COMPOSITE]}
PARTY_WITH_COMPOSITE_LABEL = {
    "id": "Q2", "text": "현재 어느 정당을 지지하십니까?", "type": "single",
    "options": ["더불어민주당", "국민의힘", "조국혁신당", COMPOSITE],
}

Q1_PROBS = {"잘하고 있다": 0.40, "잘못하고 있다": 0.417, COMPOSITE: 0.183}


class _Ctx:
    pass


def _apply(q, probs, level):
    ctx = _Ctx()
    out, info = _apply_cap_for_respondent(ctx, q, probs, level)
    return out, info, getattr(ctx, "cap_log", None)


# ---------------------------------------------------------------------------
# ① 복합 라벨 판정
# ---------------------------------------------------------------------------
class TestCompositeLabel:
    def test_q1_composite_label_is_detected(self):
        assert is_composite_label(COMPOSITE) is True

    @pytest.mark.parametrize("label", [
        PURE,                       # 순수 유보
        "잘 모르겠다",
        "어느 쪽도 아니다",          # 중도만 (실질 선택지)
        NO_PARTY_COMPOSITE,         # 무당 — 실제 응답 범주
        "무당층",
        "잘하고 있다",
        "더불어민주당",
        "",
    ])
    def test_non_composite_labels(self, label):
        assert is_composite_label(label) is False, label

    def test_composite_labels_filters_options(self):
        assert composite_labels(Q1["options"]) == [COMPOSITE]
        assert composite_labels(Q3["options"]) == []
        assert composite_labels(PARTY["options"]) == []

    def test_composite_label_keeps_old_classification(self):
        """기존 분류(실질 비의견)는 그대로다 — 범위 판정과 별개 축이다."""
        assert classify_option(COMPOSITE) == "nonopinion_substantive"

    def test_cap_tiers(self):
        assert COMPOSITE_CAP_BY_LEVEL == {"높음": 0.10, "보통": 0.14, "낮음": 0.20}
        assert composite_cap_for_level("높음") == 0.10
        assert composite_cap_for_level("보통") == 0.14
        assert composite_cap_for_level("낮음") == 0.20
        assert composite_cap_for_level(None) == DEFAULT_COMPOSITE_CAP
        assert composite_cap_for_level("미상") == DEFAULT_COMPOSITE_CAP

    def test_reserve_tier_is_separate(self):
        """순수 유보 티어는 그대로다 (전 관심도로 확대하지 않았다)."""
        assert cap_for_level("낮음") == 0.20
        assert cap_for_level("보통") == 0.14
        assert cap_for_level("높음") == 0.10
        assert cap_for_level("미상") == 0.14


# ---------------------------------------------------------------------------
# ② apply_reserve_cap — 복합 경로 (순수 함수)
# ---------------------------------------------------------------------------
class TestApplyCompositeCap:
    def test_composite_capped_when_no_pure_reserve(self):
        out, info = apply_reserve_cap(Q1_PROBS, Q1["options"], 1.0,
                                      composite_cap=0.14)
        assert info["capped"] is True
        assert info["capped_kind"] == "composite"
        assert out[COMPOSITE] == pytest.approx(0.14)
        assert sum(out.values()) == pytest.approx(sum(Q1_PROBS.values()))
        assert info["composite_before"] == pytest.approx(0.183)
        assert info["composite_after"] == pytest.approx(0.14)

    def test_redistribution_is_proportional(self):
        probs = {"찬성": 0.30, "반대": 0.20, COMPOSITE: 0.50}
        out, _ = apply_reserve_cap(probs, ["찬성", "반대", COMPOSITE], 1.0,
                                   composite_cap=0.10)
        assert out["찬성"] / out["반대"] == pytest.approx(0.30 / 0.20)
        assert out[COMPOSITE] == pytest.approx(0.10)
        assert sum(out.values()) == pytest.approx(1.0)

    def test_under_composite_cap_is_noop(self):
        probs = {"잘하고 있다": 0.45, "잘못하고 있다": 0.45, COMPOSITE: 0.10}
        out, info = apply_reserve_cap(probs, Q1["options"], 1.0,
                                      composite_cap=0.14)
        assert info["capped"] is False
        assert info["reason"] == "under_cap"
        for k, v in probs.items():
            assert out[k] == pytest.approx(v)

    def test_pure_reserve_takes_precedence(self):
        """순수 유보가 있으면 기존 경로 — 복합 라벨은 건드리지 않는다."""
        options = ["찬성", "반대", PURE, COMPOSITE]
        probs = {"찬성": 0.30, "반대": 0.30, PURE: 0.30, COMPOSITE: 0.10}
        out, info = apply_reserve_cap(probs, options, 0.20,
                                      composite_cap=0.05)
        assert info["capped_kind"] == "pure"
        assert out[PURE] == pytest.approx(0.20)
        # 순수 경로에서 복합 라벨은 '비유보'로 분류돼 초과분을 나눠 받는다
        # (기존 동작 유지 — 복합 상한은 순수 유보가 없을 때만 건다).
        assert out[COMPOSITE] > probs[COMPOSITE]
        assert sum(out.values()) == pytest.approx(1.0)

    def test_composite_cap_none_keeps_old_behavior(self):
        out, info = apply_reserve_cap(Q1_PROBS, Q1["options"], 1.0)
        assert info["capped"] is False
        assert info["reason"] == "only_nonopinion_substantive"
        assert info["capped_kind"] == ""
        assert out[COMPOSITE] == pytest.approx(0.183)

    def test_mass_and_input_preserved(self):
        probs = dict(Q1_PROBS)
        snapshot = dict(probs)
        out, _ = apply_reserve_cap(probs, Q1["options"], 1.0,
                                   composite_cap=0.10)
        assert probs == snapshot
        assert sum(out.values()) == pytest.approx(sum(snapshot.values()))

    def test_option_order_invariance(self):
        a, _ = apply_reserve_cap(Q1_PROBS, Q1["options"], 1.0,
                                 composite_cap=0.10)
        b, _ = apply_reserve_cap(Q1_PROBS, list(reversed(Q1["options"])), 1.0,
                                 composite_cap=0.10)
        for o in Q1["options"]:
            assert a[o] == pytest.approx(b[o])


# ---------------------------------------------------------------------------
# ③ 배선 — 관심도 수준별 적용 범위
# ---------------------------------------------------------------------------
class TestWiringScope:
    @pytest.mark.parametrize("level,expected", [
        ("높음", 0.10), ("보통", 0.14), ("낮음", 0.20), (None, 0.14),
    ])
    def test_q1_composite_capped_at_every_level(self, level, expected):
        # 0.183은 낮음(0.20)에서는 상한 아래이므로 그대로 둔다.
        probs = dict(Q1_PROBS)
        before = probs[COMPOSITE]
        out, info, log = _apply(Q1, probs, level)
        assert info["capped_kind"] == "composite"
        assert out[COMPOSITE] == pytest.approx(min(before, expected))
        assert info["capped"] is (before > expected)
        assert log and len(log) == 1

    @pytest.mark.parametrize("level,expected", [
        ("높음", 0.10), ("보통", 0.14), ("낮음", 0.20), (None, 0.14),
    ])
    def test_high_composite_share_is_capped_at_every_level(self, level, expected):
        probs = {"잘하고 있다": 0.35, "잘못하고 있다": 0.35, COMPOSITE: 0.30}
        out, info, _ = _apply(Q1, probs, level)
        assert info["capped"] is True
        assert out[COMPOSITE] == pytest.approx(expected)
        assert sum(out.values()) == pytest.approx(1.0)

    def test_q1_ratio_between_poles_preserved(self):
        out, _, _ = _apply(Q1, dict(Q1_PROBS), "높음")
        assert out["잘하고 있다"] / out["잘못하고 있다"] == pytest.approx(
            0.40 / 0.417)

    @pytest.mark.parametrize("q,probs", [
        (Q3, {"내란이다": 0.45, "내란이 아니다": 0.30, PURE: 0.25}),
        (Q4, {"잘된 판결이다": 0.50, "잘못된 판결이다": 0.35, PURE: 0.15}),
        (H680, {"오를 것이다": 0.30, "내릴 것이다": 0.55,
                "변화 없을 것이다": 0.15}),
    ])
    @pytest.mark.parametrize("level", ["보통", "높음", None])
    def test_pure_only_questions_are_untouched(self, q, probs, level):
        """Q3·Q4·680(순수 유보만)은 보통·높음·미상에서 코드 경로가 그대로다."""
        out, info, log = _apply(q, dict(probs), level)
        assert info is None
        assert out == probs
        assert log is None

    def test_pure_only_question_is_still_capped_for_low(self):
        probs = {"내란이다": 0.45, "내란이 아니다": 0.30, PURE: 0.25}
        out, info, log = _apply(Q3, probs, "낮음")
        assert info["capped"] is True
        assert info["capped_kind"] == "pure"
        assert out[PURE] == pytest.approx(0.20)
        assert log and len(log) == 1

    def test_party_question_composite_label_is_excluded(self):
        """정당 지지 문항의 복합형 라벨은 실제 응답 범주 — 상한 제외."""
        probs = {"더불어민주당": 0.30, "국민의힘": 0.30, "조국혁신당": 0.10,
                 COMPOSITE: 0.30}
        for level in ("높음", "보통", "낮음", None):
            out, info, log = _apply(PARTY_WITH_COMPOSITE_LABEL,
                                    dict(probs), level)
            if level == "낮음":
                # 정당 문항에는 순수 유보도 없으므로 여전히 미적용
                assert info is None or info.get("reason") in (
                    "only_nonopinion_substantive", "no_reserve_option")
            assert out[COMPOSITE] == pytest.approx(0.30), level

    def test_party_none_label_is_never_capped(self):
        probs = {"더불어민주당": 0.30, "국민의힘": 0.30, "조국혁신당": 0.10,
                 NO_PARTY_COMPOSITE: 0.30}
        out, info, _ = _apply(PARTY, probs, "보통")
        assert info is None
        assert out == probs

    def test_no_cap_target_returns_none_without_log(self):
        q = {"id": "Q9", "text": "선호 계절", "type": "single",
             "options": ["봄", "여름", "가을", "겨울"]}
        probs = {"봄": 0.4, "여름": 0.3, "가을": 0.2, "겨울": 0.1}
        for level in ("보통", "높음", None):
            out, info, log = _apply(q, dict(probs), level)
            assert out == probs and info is None and log is None
        # 낮음은 C3 계약대로 '상한 대상 없음'도 로그에 남긴다(비율 분모용).
        out, info, log = _apply(q, dict(probs), "낮음")
        assert info is not None and info["reason"] == "no_reserve_option"
        assert log and len(log) == 1


# ---------------------------------------------------------------------------
# ④ 계측·표시
# ---------------------------------------------------------------------------
class TestSummaryAndDisplay:
    def test_summary_counts_composite_separately(self):
        _, info_c, _ = _apply(Q1, dict(Q1_PROBS), "보통")
        _, info_p, _ = _apply(Q3, {"내란이다": 0.4, "내란이 아니다": 0.3,
                                   PURE: 0.3}, "낮음")
        s = summarize_cap_log([info_c, info_p])
        assert s["상한 적용 건수"] == 2
        assert s["복합 상한 적용 건수"] == 1
        assert s["순수 상한 적용 건수"] == 1
        assert s["복합 이동 질량"] == pytest.approx(info_c["moved"])
        assert s["이동 질량 합계"] == pytest.approx(
            info_c["moved"] + info_p["moved"])

    def test_format_cap_summary_mentions_composite(self):
        _, info_c, _ = _apply(Q1, dict(Q1_PROBS), "높음")
        text = format_cap_summary(summarize_cap_log([info_c]))
        assert "복합 상한 1건" in text
        assert "상한 적용 1건" in text

    def test_format_cap_summary_without_composite_is_unchanged(self):
        _, info_p, _ = _apply(Q3, {"내란이다": 0.4, "내란이 아니다": 0.4,
                                   PURE: 0.2}, "낮음")
        text = format_cap_summary(summarize_cap_log([info_p]))
        assert "복합 상한" not in text

    def test_summary_keeps_legacy_keys(self):
        _, info_c, _ = _apply(Q1, dict(Q1_PROBS), "보통")
        s = summarize_cap_log([info_c])
        for key in ("상한 적용 건수", "상한 적용 비율", "이동 질량 합계",
                    "평균 유보(적용 전)", "평균 유보(적용 후)",
                    "실질 비의견 제외 건수", "재분배 편차(최대)"):
            assert key in s


# ---------------------------------------------------------------------------
# ⑤ 전략 통합 — 683 Q1·Q2 5명 배치
# ---------------------------------------------------------------------------
def _dist_stub(row, n):
    def stub(pid, prompt, model):
        return json.dumps([row for _ in range(n)], ensure_ascii=False)
    return stub


class TestStrategyIntegration:
    def test_q1_composite_capped_for_all_levels_in_one_batch(self):
        personas = [
            {"political_interest": "높음", "political_ideology": "진보"},
            {"political_interest": "보통", "political_ideology": "중도"},
            {"political_interest": "낮음", "political_ideology": "보수"},
            {"성별": "남성"},  # 관심도 미상
        ]
        row = {"Q1": {"잘하고 있다": 0.35, "잘못하고 있다": 0.35,
                      COMPOSITE: 0.30}}
        ctx = GenerationContext(provider_id="gemini", model="dummy",
                                generate_fn=_dist_stub(row, len(personas)))
        DistributionElicitationStrategy().generate(
            ctx, [Q1], personas, random.Random(1))
        values = [est["Q1"][COMPOSITE] for est in ctx.batch_estimates]
        assert values[0] == pytest.approx(0.10)
        assert values[1] == pytest.approx(0.14)
        assert values[2] == pytest.approx(0.20)
        assert values[3] == pytest.approx(0.14)
        for est in ctx.batch_estimates:
            assert sum(est["Q1"].values()) == pytest.approx(1.0)

    def test_party_question_not_capped_by_composite_tier(self):
        personas = [{"political_interest": "높음", "political_ideology": "진보"}]
        row = {"Q2": {"더불어민주당": 0.30, "국민의힘": 0.30, "조국혁신당": 0.10,
                      NO_PARTY_COMPOSITE: 0.30}}
        ctx = GenerationContext(provider_id="gemini", model="dummy",
                                generate_fn=_dist_stub(row, 1))
        DistributionElicitationStrategy().generate(
            ctx, [PARTY], personas, random.Random(1))
        est = ctx.batch_estimates[0]["Q2"]
        # 유보(복합) 상한은 걸리지 않는다 — 군소 상한(①-A)만 대상.
        assert est[NO_PARTY_COMPOSITE] == pytest.approx(0.30)

    def test_conditional_path_caps_composite_label(self):
        q1 = {"id": "Q1", "text": "대통령 직무", "type": "single",
              "options": ["잘하고 있다", "잘못하고 있다", COMPOSITE]}
        anchor = {"id": "Q2", "text": "지지하는 정당", "type": "single",
                  "options": ["더불어민주당", "국민의힘", NO_PARTY_COMPOSITE]}
        personas = [{"political_interest": "높음", "political_ideology": "진보"}]

        def stub(pid, prompt, model):
            row = ({"Q1": dict(Q1_PROBS)} if "Q1." in prompt
                   else {"Q2": {"더불어민주당": 0.5, "국민의힘": 0.3,
                                NO_PARTY_COMPOSITE: 0.2}})
            return json.dumps([row], ensure_ascii=False)

        ctx = GenerationContext(provider_id="gemini", model="dummy",
                                generate_fn=stub)
        out = ConditionalElicitationStrategy().generate(
            ctx, [anchor, q1], personas, random.Random(1))
        assert len(out) == 1
        q1_est = [e for e in ctx.batch_estimates if "Q1" in e][0]
        assert q1_est["Q1"][COMPOSITE] == pytest.approx(0.10)

    def test_low_interest_composite_also_respects_pure_cap_on_mixed_labels(self):
        """순수 유보+복합 라벨이 같은 문항에 있어도 로그 1건·질량 보존."""
        q = {"id": "Q7", "text": "혼합 문항", "type": "single",
             "options": ["찬성", "반대", PURE, COMPOSITE]}
        probs = {"찬성": 0.25, "반대": 0.25, PURE: 0.30, COMPOSITE: 0.20}
        out, info, log = _apply(q, dict(probs), "낮음")
        assert len(log) == 1
        assert out[PURE] == pytest.approx(0.20)
        # 순수 경로에서 복합 라벨은 비유보라 초과분을 나눠 받는다(기존 동작).
        assert out[COMPOSITE] > 0.20
        assert sum(out.values()) == pytest.approx(1.0)

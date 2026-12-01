"""C3 유보 상한 배선 테스트 (워커 C).

대상: core/strategies.py — _apply_cap_for_respondent 배선
(두 generate() + _sample_anchors, 세 지점).

reserve_cap.py 자체(순수 함수·상한값·재배분 비율)는
tests/test_c3_reserve_cap.py에서 이미 검증한다. 여기는 배선만 검증한다:
응답자별 관심도 수준을 읽어 "낮음"에게만 상한을 걸고,
보통/높음/미상은 그대로 두며, 로그가 ctx.cap_log에 쌓이는지.

실제 LLM 호출 없음 — generate_fn 스텁 주입만 쓴다. 비밀값 없음.
보기 라벨 문자열만 픽스처로 쓰고, 수치는 상한값만 단언한다.
"""

from __future__ import annotations

import copy
import inspect
import json
import random
import re

import pytest

import core.strategies as strategies_mod
from core.reserve_cap import cap_for_level, summarize_cap_log
from core.strategies import (
    ConditionalElicitationStrategy,
    DistributionElicitationStrategy,
    GenerationContext,
    _apply_cap_for_respondent,
    _interest_level,
)

# 상한 대상은 **순수 유보** 보기다. 684/683 Q1·Q2의 복합 라벨
# ('어느 쪽도 아니다 / 잘 모르겠다(의견 유보)', '지지하는 정당 없다 / 잘 모르겠다')은
# 실질 비의견 선택지라 상한 대상이 아니다 — 범위 분리 검증은
# tests/test_c3_reserve_cap_scope.py 참고. 이슈 #68부터는 정당 지지 문항
# 자체가 상한 경로에서 빠진다(Q2_ANCHOR의 '잘 모르겠다'도 상한 대상 아님).
HOLDOUT_Q1 = "잘 모르겠다(의견 유보)"
HOLDOUT_Q2 = "잘 모르겠다"

Q1 = {"id": "Q1", "text": "이 정책에 찬성하십니까?", "type": "single",
      "options": ["찬성", "반대", HOLDOUT_Q1]}
Q2_ANCHOR = {"id": "Q2", "text": "지지정당은 어디입니까?", "type": "single",
             "options": ["더불어민주당", "국민의힘", HOLDOUT_Q2]}
Q_NO_RESERVE = {"id": "Q9", "text": "선호하는 계절은?", "type": "single",
                "options": ["봄", "여름", "가을", "겨울"]}

# 유보 질량 0.30인 분포 (상한 아래가 아니라 위 — "낮음"이면 눌려야 한다).
PROBS_HIGH_RESERVE = {"찬성": 0.40, "반대": 0.30, HOLDOUT_Q1: 0.30}


def _ctx():
    return GenerationContext(provider_id="gemini", model="dummy",
                             generate_fn=lambda pid, prompt, model: "[]")


class TestInterestLevel:
    def test_political_interest_key_first(self):
        assert _interest_level({"political_interest": "낮음"}) == "낮음"
        assert _interest_level({"political_interest": "보통"}) == "보통"
        assert _interest_level({"political_interest": "높음"}) == "높음"

    def test_korean_key_fallback(self):
        assert _interest_level({"정치 관심도": "낮음"}) == "낮음"

    def test_english_key_wins_over_korean(self):
        rec = {"political_interest": "높음", "정치 관심도": "낮음"}
        assert _interest_level(rec) == "높음"

    def test_missing_keys_means_no_cap(self):
        assert _interest_level({}) is None
        assert _interest_level({"성별": "여성"}) is None
        assert _interest_level(None) is None
        assert _interest_level("낮음") is None


class TestApplyCapForRespondent:
    def test_low_capped_to_cap_for_level_and_total_preserved(self):
        ctx = _ctx()
        probs = dict(PROBS_HIGH_RESERVE)
        snapshot = copy.deepcopy(probs)
        out, info = _apply_cap_for_respondent(ctx, Q1, probs, "낮음")

        assert info is not None and info["capped"] is True
        assert out[HOLDOUT_Q1] == pytest.approx(cap_for_level("낮음"))
        assert out[HOLDOUT_Q1] == pytest.approx(0.20)
        assert sum(out.values()) == pytest.approx(sum(probs.values()))
        # 원본은 수정하지 않는다 (새 dict 반환).
        assert probs == snapshot
        assert out is not probs

    def test_medium_high_unknown_levels_pass_through_untouched(self):
        for level in ("보통", "높음", None, "매우 높음"):
            ctx = _ctx()
            probs = dict(PROBS_HIGH_RESERVE)
            out, info = _apply_cap_for_respondent(ctx, Q1, probs, level)
            assert info is None
            assert out is probs
            assert out == PROBS_HIGH_RESERVE
            assert getattr(ctx, "cap_log", None) is None

    def test_low_under_cap_is_logged_but_not_capped(self):
        ctx = _ctx()
        probs = {"찬성": 0.50, "반대": 0.40, HOLDOUT_Q1: 0.10}
        out, info = _apply_cap_for_respondent(ctx, Q1, probs, "낮음")
        assert info is not None and info["capped"] is False
        assert info["reason"] == "under_cap"
        assert out[HOLDOUT_Q1] == pytest.approx(0.10)
        # 상한 미발동 info도 로그에 남긴다 (요약의 "상한 적용 비율" 분모용).
        assert len(ctx.cap_log) == 1

    def test_cap_log_created_lazily_and_accumulates(self):
        ctx = _ctx()
        assert getattr(ctx, "cap_log", None) is None
        _apply_cap_for_respondent(ctx, Q1, dict(PROBS_HIGH_RESERVE), "낮음")
        _apply_cap_for_respondent(ctx, Q1, dict(PROBS_HIGH_RESERVE), "낮음")
        assert len(ctx.cap_log) == 2
        summary = summarize_cap_log(ctx.cap_log)
        assert summary["상한 적용 건수"] == 2
        assert summary["상한 적용 비율"] == pytest.approx(1.0)
        assert summary["이동 질량 합계"] == pytest.approx(0.20)

    def test_summary_ratio_counts_only_capped(self):
        ctx = _ctx()
        _apply_cap_for_respondent(ctx, Q1, dict(PROBS_HIGH_RESERVE), "낮음")
        _apply_cap_for_respondent(
            ctx, Q1, {"찬성": 0.5, "반대": 0.4, HOLDOUT_Q1: 0.1}, "낮음")
        summary = summarize_cap_log(ctx.cap_log)
        assert summary["상한 적용 건수"] == 1
        assert summary["상한 적용 비율"] == pytest.approx(0.5)

    def test_no_reserve_option_passes_through(self):
        ctx = _ctx()
        probs = {"봄": 0.4, "여름": 0.3, "가을": 0.2, "겨울": 0.1}
        out, info = _apply_cap_for_respondent(
            ctx, Q_NO_RESERVE, probs, "낮음")
        assert info is not None and info["capped"] is False
        assert info["reason"] == "no_reserve_option"
        assert out == probs
        assert len(ctx.cap_log) == 1


class TestWiringLocations:
    def test_cap_helper_called_at_four_sites(self):
        """배선 위치 검증: probs→sample 호출 지점 네 곳에서만 헬퍼를 쓴다.

        4차 ①-B(정치 블록 공동 추출)의 `BlockJointStrategy.generate`가
        표에서 꺼낸 분포(정당·조건부)에 같은 상한을 걸기 위해 네 번째
        호출 지점이 생겼다 — 상한 티어·질량 보존 규칙은 그대로 재사용한다.
        """
        src = inspect.getsource(strategies_mod)
        calls = re.findall(
            r"_apply_cap_for_respondent\(\s*ctx,\s*q,\s*probs", src)
        assert len(calls) == 4

    def test_no_hardcoded_cap_literal_in_strategies(self):
        """상한값 리터럴이 strategies.py에 직접 들어가면 안 된다."""
        src = inspect.getsource(strategies_mod)
        assert "cap_for_level(\"낮음\")" in src
        # 0.20/0.14/0.10 같은 상한 리터럴이 코드에 없어야 한다.
        for literal in ("0.20", "0.14", "0.10"):
            assert literal not in src


def _dist_stub(row, n):
    def stub(pid, prompt, model):
        return json.dumps([row for _ in range(n)], ensure_ascii=False)
    return stub


class TestDistributionGenerateCapping:
    def test_only_low_respondent_is_capped(self):
        personas = [
            {"성별": "남성", "political_interest": "낮음"},
            {"성별": "여성", "political_interest": "보통"},
            {"성별": "여성", "political_interest": "높음"},
            {"성별": "남성"},  # 미상 — 상한 없음
            {"성별": "여성", "정치 관심도": "낮음"},  # 한글 키도 낮음
        ]
        row = {"Q1": dict(PROBS_HIGH_RESERVE)}
        ctx = GenerationContext(provider_id="gemini", model="dummy",
                                generate_fn=_dist_stub(row, len(personas)))
        out = DistributionElicitationStrategy().generate(
            ctx, [Q1], personas, random.Random(1))

        assert len(out) == 5
        assert all(o["Q1"] in Q1["options"] for o in out)
        # batch_estimates에는 상한 적용 후의 유효 분포가 남는다.
        estimates = [row_est["Q1"][HOLDOUT_Q1]
                     for row_est in ctx.batch_estimates]
        assert estimates[0] == pytest.approx(0.20)  # 낮음 — 눌림
        assert estimates[1] == pytest.approx(0.30)  # 보통 — 그대로
        assert estimates[2] == pytest.approx(0.30)  # 높음 — 그대로
        assert estimates[3] == pytest.approx(0.30)  # 미상 — 그대로
        assert estimates[4] == pytest.approx(0.20)  # 낮음(한글 키) — 눌림
        for row_est in ctx.batch_estimates:
            assert sum(row_est["Q1"].values()) == pytest.approx(1.0)
        # cap_log에는 낮음 2건만 쌓인다.
        assert len(ctx.cap_log) == 2
        assert all(i["capped"] for i in ctx.cap_log)
        summary = summarize_cap_log(ctx.cap_log)
        assert summary["상한 적용 건수"] == 2
        assert summary["이동 질량 합계"] == pytest.approx(0.20)


class TestConditionalGenerateCapping:
    def test_anchor_and_rest_both_capped_only_for_low(self):
        personas = [
            {"성별": "남성", "political_interest": "낮음"},
            {"성별": "여성", "political_interest": "보통"},
            {"성별": "남성"},  # 미상 — 상한 없음
        ]
        anchor_row = {"Q2": {"더불어민주당": 0.40, "국민의힘": 0.30,
                             HOLDOUT_Q2: 0.30}}
        rest_row = {"Q1": dict(PROBS_HIGH_RESERVE)}

        def stub(pid, prompt, model):
            # 앵커 1차 호출의 문항 블록에는 "Q1."이 없고, 나머지 문항
            # 2차 호출의 문항 블록에는 "Q1."이 있다 (앵커 답변 부착줄의
            # "Q2("와 구분된다).
            row = rest_row if "Q1." in prompt else anchor_row
            return json.dumps([row for _ in range(len(personas))],
                              ensure_ascii=False)

        ctx = GenerationContext(provider_id="gemini", model="dummy",
                                generate_fn=stub)
        out = ConditionalElicitationStrategy().generate(
            ctx, [Q2_ANCHOR, Q1], personas, random.Random(1))

        assert len(out) == 3
        assert all(o["Q2"] in Q2_ANCHOR["options"] for o in out)
        assert all(o["Q1"] in Q1["options"] for o in out)
        # batch_estimates: 앞 3건이 앵커(_sample_anchors), 뒤 3건이 나머지.
        assert len(ctx.batch_estimates) == 6
        anchor_est = [r["Q2"][HOLDOUT_Q2] for r in ctx.batch_estimates[:3]]
        rest_est = [r["Q1"][HOLDOUT_Q1] for r in ctx.batch_estimates[3:]]
        # 이슈 #68: 정당 지지 문항은 상한 경로에서 빠졌다 — 낮음 앵커도 그대로.
        assert anchor_est[0] == pytest.approx(0.30)  # 낮음 앵커 — 상한 없음
        assert anchor_est[1] == pytest.approx(0.30)  # 보통 — 그대로
        assert anchor_est[2] == pytest.approx(0.30)  # 미상 — 그대로
        assert rest_est[0] == pytest.approx(0.20)    # 낮음 나머지 — 눌림
        assert rest_est[1] == pytest.approx(0.30)
        assert rest_est[2] == pytest.approx(0.30)
        # cap_log: 낮음 응답자의 나머지(Q1) 1건만. 정당 문항은 로그도 없다.
        assert len(ctx.cap_log) == 1
        assert all(i["capped"] for i in ctx.cap_log)
        assert summarize_cap_log(ctx.cap_log)["상한 적용 건수"] == 1

    def test_no_anchor_falls_back_to_distribution_path(self):
        """앵커가 없으면 Conditional은 Distribution generate로 위임하는데,
        그 경로에도 상한이 걸리는지 확인한다."""
        personas = [{"political_interest": "낮음"},
                    {"political_interest": "보통"}]
        row = {"Q1": dict(PROBS_HIGH_RESERVE)}
        ctx = GenerationContext(provider_id="gemini", model="dummy",
                                generate_fn=_dist_stub(row, len(personas)))
        out = ConditionalElicitationStrategy().generate(
            ctx, [Q1], personas, random.Random(1))
        assert len(out) == 2
        assert ctx.batch_estimates[0]["Q1"][HOLDOUT_Q1] == pytest.approx(0.20)
        assert ctx.batch_estimates[1]["Q1"][HOLDOUT_Q1] == pytest.approx(0.30)
        assert len(ctx.cap_log) == 1

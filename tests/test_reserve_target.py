"""문항별 유보 목표(9차) — 순수 함수·배선 테스트 (피주임, 이슈 #70).

대상: core/reserve_target.py (+ core/strategies._apply_cap_for_respondent 배선,
core/diagnostics.format_reserve_target).

고정하는 계약:
    ① 대상 문항/보기 — 순수 유보·복합 라벨만 목표 대상. 실질 비의견(무당·
       '해당 없음') 단독 보기와 정당 지지 문항은 빠진다(이슈 #68 유지).
    ② 프롬프트 — 문항 id·보기 목록·출력 형식이 들어가고, 회차가 다르면
       문자열(따라서 캐시 키)이 달라진다.
    ③ 파싱·결합 — 보기 라벨이 조금 달라도 붙고, 두 회차 중 **큰 값**을 쓰며,
       구조적 허용 범위로 자른다.
    ④ 모양값 — 관심도 주변분포로 정규화해 가중평균이 목표와 같아진다.
    ⑤ 배선 — 목표가 있으면 순수 유보 상한이 **전 관심도**에 걸리고, 없으면
       기존(낮음만) 동작 그대로다.

실제 LLM 호출 없음 — 문자열 픽스처와 generate_fn 스텁만 쓴다. 비밀값 없음.
벤치마크 수치 없음(tests/forbidden_tokens.txt 가드 통과 전제).
"""

from __future__ import annotations

import json

import pytest

from core import reserve_target as rt
from core.diagnostics import format_reserve_target
from core.reserve_target import (
    RESERVE_TARGET_MAX,
    RESERVE_TARGET_MIN,
    build_reserve_target_prompt,
    cap_at_level,
    combine_reserve_targets,
    parse_reserve_targets,
    realized_reserve_shares,
    shape_caps,
    target_options,
    target_questions,
)
from core.strategies import (GenerationContext, _apply_cap_for_respondent,
                             estimate_reserve_targets)

JOB_APPROVE = "잘하고 있다"
JOB_DISAPPROVE = "잘못하고 있다"
JOB_COMPOSITE = "어느 쪽도 아니다 / 잘 모르겠다(의견 유보)"

Q_JOB = {"id": "Q1", "text": "대통령 직무수행 평가", "type": "single",
         "options": [JOB_APPROVE, JOB_DISAPPROVE, JOB_COMPOSITE]}
Q_PARTY = {"id": "Q2", "text": "지지하는 정당", "type": "single",
           "options": ["더불어민주당", "국민의힘",
                       "지지하는 정당 없다 / 잘 모르겠다"]}
Q_MIXED = {"id": "Q3", "text": "이 사안에 대한 인식", "type": "single",
           "options": ["그렇다", "아니다", "잘 모르겠다(의견 유보)"]}
Q_MIXED_OPTIONS = list(Q_MIXED["options"])
Q_NO_RESERVE = {"id": "Q4", "text": "선호하는 계절", "type": "single",
                "options": ["봄", "여름", "가을", "겨울"]}
Q_LIKERT = {"id": "Q5", "text": "만족도", "type": "scale",
            "options": ["매우 만족", "만족", "불만족", "매우 불만족"]}

ALL_Q = [Q_JOB, Q_PARTY, Q_MIXED, Q_NO_RESERVE, Q_LIKERT]


# ---------------------------------------------------------------------------
# ① 대상 문항·보기
# ---------------------------------------------------------------------------
class TestTargetOptions:
    def test_composite_label_is_target(self):
        assert target_options(Q_JOB) == [JOB_COMPOSITE]

    def test_pure_reserve_is_target(self):
        assert target_options(Q_MIXED) == ["잘 모르겠다(의견 유보)"]

    def test_party_reserve_label_is_not_target(self):
        # '지지하는 정당 없다 / 잘 모르겠다'는 실제 응답 범주(실질 비의견).
        assert target_options(Q_PARTY) == []

    def test_question_without_reserve_has_no_target(self):
        assert target_options(Q_NO_RESERVE) == []


class TestTargetQuestions:
    def test_filters_party_no_reserve_and_open(self):
        got = [q["id"] for q in target_questions(ALL_Q)]
        assert got == ["Q1", "Q3"]

    def test_party_can_be_included_when_asked(self):
        got = [q["id"] for q in target_questions(ALL_Q, skip_party=False)]
        assert "Q2" not in got          # 무당 보기는 여전히 목표 대상이 아니다
        assert got == ["Q1", "Q3"]

    def test_empty_input(self):
        assert target_questions(None) == []


# ---------------------------------------------------------------------------
# ② 프롬프트
# ---------------------------------------------------------------------------
class TestPrompt:
    def test_contains_marker_ids_and_options(self):
        p = build_reserve_target_prompt([Q_JOB, Q_MIXED])
        assert rt.RESERVE_TARGET_MARKER in p
        assert "[Q1]" in p and "[Q3]" in p
        assert JOB_COMPOSITE in p
        assert "잘 모르겠다(의견 유보)" in p
        assert "JSON" in p

    def test_variant_changes_prompt(self):
        assert (build_reserve_target_prompt([Q_MIXED], variant=0)
                != build_reserve_target_prompt([Q_MIXED], variant=1))

    def test_no_questions_raises(self):
        with pytest.raises(ValueError):
            build_reserve_target_prompt([])


# ---------------------------------------------------------------------------
# ③ 파싱·결합
# ---------------------------------------------------------------------------
def _raw(rows: dict) -> str:
    return "```json\n" + json.dumps(rows, ensure_ascii=False) + "\n```"


class TestParse:
    def test_share_is_reserve_mass_over_total(self):
        raw = _raw({"Q3": {"그렇다": 0.50, "아니다": 0.30,
                           "잘 모르겠다(의견 유보)": 0.20}})
        got = parse_reserve_targets(raw, [Q_MIXED])
        assert got["Q3"] == pytest.approx(0.20)

    def test_unnormalized_mass_is_share_not_raw_value(self):
        raw = _raw({"Q3": {"그렇다": 50, "아니다": 30,
                           "잘 모르겠다(의견 유보)": 20}})
        got = parse_reserve_targets(raw, [Q_MIXED])
        assert got["Q3"] == pytest.approx(0.20)

    def test_composite_label_matches_by_partial_text(self):
        raw = _raw({"Q1": {"잘하고 있다": 0.42, "잘못하고 있다": 0.46,
                           "어느 쪽도 아니다": 0.12}})
        got = parse_reserve_targets(raw, [Q_JOB])
        assert got["Q1"] == pytest.approx(0.12)

    def test_single_question_falls_back_to_only_row(self):
        raw = _raw({"문항1": {"그렇다": 0.60, "아니다": 0.25,
                             "잘 모르겠다(의견 유보)": 0.15}})
        got = parse_reserve_targets(raw, [Q_MIXED])
        assert got["Q3"] == pytest.approx(0.15)


class TestCombine:
    def test_uses_larger_of_two_rounds(self):
        rows = [{"Q3": 0.12}, {"Q3": 0.20}]
        targets, info = combine_reserve_targets(rows, [Q_MIXED])
        assert targets["Q3"] == pytest.approx(0.20)
        assert info["불일치"]["Q3"] == pytest.approx(8.0)
        assert info["최대 불일치"] == pytest.approx(8.0)

    def test_clamps_to_structural_range(self):
        rows = [{"Q3": 0.001}, {"Q1": 0.90}]
        targets, _ = combine_reserve_targets(rows, [Q_MIXED, Q_JOB])
        assert targets["Q3"] == pytest.approx(RESERVE_TARGET_MIN)
        assert targets["Q1"] == pytest.approx(RESERVE_TARGET_MAX)

    def test_missing_question_is_omitted(self):
        targets, _ = combine_reserve_targets([{"Q3": 0.2}], [Q_JOB, Q_MIXED])
        assert "Q1" not in targets and "Q3" in targets


# ---------------------------------------------------------------------------
# ④ 모양값
# ---------------------------------------------------------------------------
class TestShapeCaps:
    def test_weighted_mean_equals_target(self):
        target = 0.18
        caps = shape_caps(target)
        weights = rt.interest_weights()
        mean = sum(weights.get(level, 0.0) * cap for level, cap in caps.items())
        assert mean == pytest.approx(target, abs=1e-9)

    def test_low_interest_gets_highest_cap(self):
        caps = shape_caps(0.18)
        assert caps["낮음"] > caps["보통"] > caps["높음"]

    def test_custom_interest_distribution(self):
        caps = shape_caps(0.18, interest_dist={"낮음": 100.0, "보통": 0.0,
                                               "높음": 0.0})
        assert caps["낮음"] == pytest.approx(0.18)

    def test_cap_at_level_known_and_unknown(self):
        caps = shape_caps(0.20)
        assert cap_at_level("낮음", caps) == pytest.approx(caps["낮음"])
        assert cap_at_level("모름", caps) == pytest.approx(0.20, abs=0.02)


# ---------------------------------------------------------------------------
# ⑤ 배선
# ---------------------------------------------------------------------------
def _ctx(targets: dict | None = None) -> GenerationContext:
    ctx = GenerationContext(provider_id="gemini", model="dummy",
                            generate_fn=lambda pid, prompt, model: "[]")
    ctx.reserve_targets = targets or {}
    return ctx


def _probs(options: list[str], reserve: float) -> dict[str, float]:
    """보기 목록 + 한 보기에 몰린 유보 질량 → 확률 dict."""
    from core.reserve_cap import is_composite_label, is_reserve_option
    targets = {o for o in options
               if is_reserve_option(o) or is_composite_label(o)}
    rest = (1.0 - reserve) / max(1, len(options) - len(targets))
    return {o: (reserve if o in targets else rest) for o in options}


class TestWiring:
    def test_target_caps_every_interest_level(self):
        ctx = _ctx({"Q3": 0.24})
        probs = _probs(Q_MIXED_OPTIONS, 0.8)   # 상한 전 원 유보가 매우 높다
        for level in ("낮음", "보통", "높음"):
            capped, info = _apply_cap_for_respondent(
                ctx, Q_MIXED, dict(probs), level)
            assert info["capped"] is True
            assert info["reserve_share_after"] <= info["cap"] + 1e-9
            assert sum(capped.values()) == pytest.approx(sum(probs.values()))

    def test_without_target_only_low_is_capped(self):
        ctx = _ctx({})
        probs = _probs(Q_MIXED_OPTIONS, 0.8)
        _capped_high, info_high = _apply_cap_for_respondent(
            ctx, Q_MIXED, dict(probs), "높음")
        assert info_high is None            # 기존 계약: 보통·높음은 상한 없음
        _capped_low, info_low = _apply_cap_for_respondent(
            ctx, Q_MIXED, dict(probs), "낮음")
        assert info_low["capped"] is True

    def test_party_question_never_capped_even_with_target(self):
        ctx = _ctx({"Q2": 0.30})
        probs = {"더불어민주당": 0.3, "국민의힘": 0.3,
                 "지지하는 정당 없다 / 잘 모르겠다": 0.4}
        _capped, info = _apply_cap_for_respondent(ctx, Q_PARTY, probs, "낮음")
        assert info is None

    def test_target_raises_level_beyond_old_tier(self):
        # 목표가 크면 옛 티어(낮음 0.20)보다 높은 상한이 걸린다 — Q4류
        # (유보가 실제로 큰 문항)를 눌러 망치지 않기 위한 성질.
        ctx = _ctx({"Q3": 0.40})
        probs = _probs(Q_MIXED_OPTIONS, 0.6)
        _capped, info = _apply_cap_for_respondent(ctx, Q_MIXED, probs, "낮음")
        assert info["cap"] > 0.20


Q3_OPTIONS = Q_MIXED_OPTIONS


class TestEstimateGlue:
    """실행 단위 추출 — `estimate_reserve_targets` (호출·캐시·폴백)."""

    def test_two_independent_calls_and_merged(self):
        calls = []

        def fake(pid, prompt, model):
            calls.append(prompt)
            share = 12 if len(calls) == 1 else 22
            return json.dumps({"Q3": {"그렇다": 100 - share,
                                      "아니다": 0,
                                      "잘 모르겠다(의견 유보)": share}},
                              ensure_ascii=False)

        ctx = GenerationContext(provider_id="gemini", model="dummy",
                                generate_fn=fake)
        targets, info = estimate_reserve_targets(ctx, [Q_MIXED])
        assert len(calls) == 2                 # 회차 프롬프트가 달라 캐시 미스 2회
        assert targets["Q3"] == pytest.approx(0.22)   # 큰 값
        assert info["적용"] is True and info["호출"] == 2

    def test_cache_prevents_duplicate_calls(self):
        calls = []

        def fake(pid, prompt, model):
            calls.append(prompt)
            return json.dumps({"Q3": {"잘 모르겠다(의견 유보)": 0.2,
                                      "그렇다": 0.8}}, ensure_ascii=False)

        ctx = GenerationContext(provider_id="gemini", model="dummy",
                                generate_fn=fake)
        estimate_reserve_targets(ctx, [Q_MIXED])
        first = len(calls)
        estimate_reserve_targets(ctx, [Q_MIXED])
        assert len(calls) == first            # 같은 프롬프트 — 캐시 적중

    def test_failure_returns_empty_without_raising(self):
        def fake(pid, prompt, model):
            raise RuntimeError("provider down")

        ctx = GenerationContext(provider_id="gemini", model="dummy",
                                generate_fn=fake)
        targets, info = estimate_reserve_targets(ctx, [Q_MIXED])
        assert targets == {}
        assert info["적용"] is False
        assert "provider down" in info["오류"]

    def test_no_target_questions_is_noop(self):
        ctx = GenerationContext(provider_id="gemini", model="dummy",
                                generate_fn=lambda *a: "{}")
        targets, info = estimate_reserve_targets(ctx, [Q_NO_RESERVE])
        assert targets == {} and info["적용"] is False


class TestRealized:
    def test_counts_reserve_share_of_answered_rows(self):
        rows = [{"Q3": "그렇다"}, {"Q3": "잘 모르겠다(의견 유보)"},
                {"Q3": ""}, {"Q3": "잘 모르겠다(의견 유보)"}]
        got = realized_reserve_shares(rows, [Q_MIXED])
        assert got["Q3"] == pytest.approx(66.7, abs=0.1)


class TestFormatter:
    def test_applied_line_has_targets_and_realized(self):
        text = format_reserve_target({
            "적용": True, "목표": {"Q1": 8.4, "Q3": 12.0},
            "실현": {"Q1": 8.7}, "호출": 2, "최대 불일치": 2.0})
        assert "Q1 8.4" in text
        assert "실현 Q1 8.7" in text
        assert "2회" in text

    def test_not_applied_line(self):
        assert "미적용" in format_reserve_target({"적용": False, "사유": "x"})

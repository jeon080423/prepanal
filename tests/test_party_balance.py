"""Q2 군소정당 셀 상한 → 무당 재배분 테스트 (4차 릴리스 ①-A, 이슈 #9).

핵심 명제:
  1. 정당 지지 문항에서만 동작한다(다른 문항·문항 역할 오판 방지).
  2. 상한은 **셀(관심도×이념) 집계**에 걸리고, 개인 분포는 **비율 보존**으로
     줄어든다(개인 단위 상한 금지 — 확신하는 응답자의 군소 지지가 소멸하지 않게).
  3. 초과분은 **무당·유보 보기로만** 간다(주요 정당으로 보내면 TVD가 커진다).
  4. 질량 보존·입력 불변·결정적.

실제 LLM 호출 없음 — generate_fn 스텁만 쓴다. 보기 라벨은 683/684 실제
설문 라벨을 쓰고, 밴치마크 목표 수치는 어디에도 쓰지 않는다(누설 가드).
"""

from __future__ import annotations

import inspect
import json
import random

import pytest

import core.strategies as strategies_mod
from core.party_balance import (
    DEFAULT_MINOR_PARTY_CAP,
    MINOR_PARTY_CAP,
    PartyBalanceTracker,
    compress_minor_share,
    format_party_balance,
    is_major_party_option,
    is_none_option,
    is_party_question,
    party_question_parts,
    summarize_party_balance,
)
from core.strategies import (
    ConditionalElicitationStrategy,
    DistributionElicitationStrategy,
    GenerationContext,
    _apply_party_balance,
    _party_cell,
)

# ---------------------------------------------------------------------------
# 실제 설문 라벨 (683 Q1·Q2, 684 Q1·Q2)
# ---------------------------------------------------------------------------
PARTY_OPTIONS = [
    "더불어민주당", "국민의힘", "조국혁신당", "개혁신당", "진보당",
    "이외 정당/단체", "지지하는 정당 없다 / 잘 모르겠다",
]
NO_PARTY = "지지하는 정당 없다 / 잘 모르겠다"
MINOR = ("조국혁신당", "개혁신당", "진보당", "이외 정당/단체")
MAJOR = ("더불어민주당", "국민의힘")

PARTY_Q = {"id": "Q2", "text": "현재 어느 정당을 지지하십니까?", "type": "single",
           "options": PARTY_OPTIONS}
JOB_Q = {"id": "Q1", "text": "대통령으로서의 직무를 잘 수행하고 있다고 보십니까?",
         "type": "single",
         "options": ["잘하고 있다", "잘못하고 있다",
                     "어느 쪽도 아니다 / 잘 모르겠다(의견 유보)"]}
CONTEST_Q = {"id": "Q3", "text": "현 정부를 견제하기 위해 야당 후보가 많이 당선돼야 한다",
             "type": "single",
             "options": ["현 정부를 지원하기 위해 여당 후보가 많이 당선돼야 한다",
                         "현 정부를 견제하기 위해 야당 후보가 많이 당선돼야 한다",
                         "잘 모르겠다(의견 유보)"]}
HOUSING_Q = {"id": "Q5", "text": "가장 선호하는 재테크 수단은?",
             "type": "single",
             "options": ["아파트/주택", "주식", "잘 모르겠다(의견 유보)"]}


def high_minor_probs():
    """군소정당 합계 25% — 683에서 관측된 과대 방향의 분포."""
    return {"더불어민주당": 0.28, "국민의힘": 0.30, "조국혁신당": 0.12,
            "개혁신당": 0.05, "진보당": 0.04, "이외 정당/단체": 0.04,
            NO_PARTY: 0.17}


# ---------------------------------------------------------------------------
# ① 문항 역할 판정
# ---------------------------------------------------------------------------
class TestPartyQuestionDetection:
    def test_683_q2_is_party_question(self):
        assert is_party_question(PARTY_Q) is True

    def test_684_q2_text_variant(self):
        q = dict(PARTY_Q, text="Q2. 현재 어느 정당을 지지하십니까?")
        assert is_party_question(q) is True

    def test_id_party_is_party_question(self):
        assert is_party_question({"id": "PARTY_ID", "text": ""}) is True

    @pytest.mark.parametrize("q", [JOB_Q, CONTEST_Q, HOUSING_Q])
    def test_other_questions_are_not_party_questions(self, q):
        assert is_party_question(q) is False

    def test_missing_input_is_safe(self):
        assert is_party_question(None) is False
        assert is_party_question({}) is False


# ---------------------------------------------------------------------------
# ② 보기 분류 (주요 / 군소 / 무당)
# ---------------------------------------------------------------------------
class TestOptionParts:
    def test_major_options(self):
        for o in ("더불어민주당", "국민의힘", "민주당", "국민의 힘"):
            assert is_major_party_option(o) is True, o

    def test_minor_options_are_not_major(self):
        for o in MINOR + ("열린민주당", "정의당", "무소속"):
            assert is_major_party_option(o) is False, o

    def test_none_options(self):
        for o in (NO_PARTY, "지지하는 정당 없다", "무당층", "잘 모르겠다"):
            assert is_none_option(o) is True, o
        for o in PARTY_OPTIONS[:6]:
            assert is_none_option(o) is False, o

    def test_parts_split(self):
        parts = party_question_parts(PARTY_OPTIONS)
        assert parts["none"] == [NO_PARTY]
        assert parts["major"] == list(MAJOR)
        assert parts["minor"] == list(MINOR)
        assert parts["other"] == []

    @pytest.mark.parametrize("q", [JOB_Q, CONTEST_Q, HOUSING_Q])
    def test_non_party_question_is_gated_out(self, q):
        """보기 분류는 기계적이라 임의 문항에 쓰면 위험하다 — 그래서 배선이
        문항 역할(is_party_question)로 먼저 막는다. 그 게이트를 여기서 고정한다."""
        ctx = GenerationContext(provider_id="gemini", model="dummy",
                                generate_fn=lambda *a: "[]")
        probs = {o: 1.0 / len(q["options"]) for o in q["options"]}
        out, info = _apply_party_balance(ctx, q, probs, None)
        assert out is probs and info is None
        assert getattr(ctx, "party_balancers", None) is None


# ---------------------------------------------------------------------------
# ③ 순수 함수 — compress_minor_share
# ---------------------------------------------------------------------------
class TestCompressMinorShare:
    def test_caps_to_cap_and_preserves_mass(self):
        probs = high_minor_probs()
        out, info = compress_minor_share(probs, PARTY_OPTIONS)

        assert info["capped"] is True
        assert info["reason"] == "capped"
        minor_after = sum(out[o] for o in MINOR)
        assert minor_after == pytest.approx(MINOR_PARTY_CAP * sum(out.values()))
        assert sum(out.values()) == pytest.approx(sum(probs.values()))
        # 초과분은 무당으로만 간다 (주요 정당 불변)
        for o in MAJOR:
            assert out[o] == pytest.approx(probs[o])
        assert out[NO_PARTY] > probs[NO_PARTY]

    def test_minor_ratio_preserved(self):
        probs = high_minor_probs()
        out, _ = compress_minor_share(probs, PARTY_OPTIONS)
        before = {o: probs[o] for o in MINOR}
        after = {o: out[o] for o in MINOR}
        ratio = [after[o] / before[o] for o in MINOR]
        assert max(ratio) - min(ratio) == pytest.approx(0.0, abs=1e-12)

    def test_individual_extreme_share_is_scaled_not_zeroed(self):
        """군소 확률이 큰 개인도 0이 되지 않는다 — 셀 집계 상한이므로."""
        probs = {"더불어민주당": 0.2, "국민의힘": 0.1, "조국혁신당": 0.6,
                 NO_PARTY: 0.1}
        out, info = compress_minor_share(probs, PARTY_OPTIONS)
        assert info["capped"] is True
        assert out["조국혁신당"] > 0
        assert out["조국혁신당"] == pytest.approx(MINOR_PARTY_CAP)

    def test_no_none_option_is_noop(self):
        options = ["더불어민주당", "국민의힘", "조국혁신당"]
        probs = {"더불어민주당": 0.4, "국민의힘": 0.3, "조국혁신당": 0.3}
        out, info = compress_minor_share(probs, options)
        assert info["capped"] is False
        assert info["reason"] == "no_none_option"
        assert out == probs

    def test_no_minor_option_is_noop(self):
        options = ["더불어민주당", "국민의힘", NO_PARTY]
        probs = {"더불어민주당": 0.5, "국민의힘": 0.4, NO_PARTY: 0.1}
        out, info = compress_minor_share(probs, options)
        assert info["reason"] == "no_minor_option"
        assert out == probs

    def test_under_cap_is_noop(self):
        probs = {"더불어민주당": 0.45, "국민의힘": 0.40, "조국혁신당": 0.05,
                 NO_PARTY: 0.10}
        out, info = compress_minor_share(probs, PARTY_OPTIONS)
        assert info["capped"] is False
        assert info["reason"] == "under_cap"
        for o in PARTY_OPTIONS:
            assert out[o] == pytest.approx(probs.get(o, 0.0))

    def test_input_not_mutated(self):
        probs = high_minor_probs()
        snapshot = dict(probs)
        compress_minor_share(probs, PARTY_OPTIONS)
        assert probs == snapshot

    def test_unnormalized_input_uses_share_semantics(self):
        probs = {o: v * 3 for o, v in high_minor_probs().items()}
        out, info = compress_minor_share(probs, PARTY_OPTIONS)
        total = sum(out.values())
        assert sum(out[o] for o in MINOR) / total == pytest.approx(MINOR_PARTY_CAP)
        assert total == pytest.approx(sum(probs.values()))

    def test_option_order_does_not_change_result(self):
        probs = high_minor_probs()
        a, _ = compress_minor_share(probs, PARTY_OPTIONS)
        b, _ = compress_minor_share(probs, list(reversed(PARTY_OPTIONS)))
        for o in PARTY_OPTIONS:
            assert a[o] == pytest.approx(b[o])

    def test_idempotent(self):
        probs = high_minor_probs()
        once, _ = compress_minor_share(probs, PARTY_OPTIONS)
        twice, info = compress_minor_share(once, PARTY_OPTIONS)
        assert info["capped"] is False
        assert twice == pytest.approx(once)


# ---------------------------------------------------------------------------
# ④ 셀 단위 트래커 (온라인 누적)
# ---------------------------------------------------------------------------
class TestPartyBalanceTracker:
    def test_cell_aggregate_never_exceeds_cap(self):
        t = PartyBalanceTracker(PARTY_OPTIONS)
        cell = ("높음", "진보")
        moved = 0.0
        for _ in range(20):
            out, info = t.apply(high_minor_probs(), cell)
            moved += info["moved"]
            assert sum(out.values()) == pytest.approx(1.0)
        assert t.capped > 0
        share = t.summary()["셀별 군소 비중(전/후)"]["높음×진보"]["after"]
        assert share <= MINOR_PARTY_CAP + 1e-9
        assert moved == pytest.approx(t.moved)

    def test_cells_are_independent(self):
        t = PartyBalanceTracker(PARTY_OPTIONS)
        # 셀 A: 군소 과대 10명 → 상한 / 셀 B: 군소 5% 1명 → 미발동
        for _ in range(10):
            t.apply(high_minor_probs(), ("낮음", "중도"))
        low = {"더불어민주당": 0.45, "국민의힘": 0.40, "조국혁신당": 0.05,
               NO_PARTY: 0.10}
        _, info_b = t.apply(low, ("높음", "보수"))
        assert info_b["capped"] is False
        cells = t.summary()["셀별 군소 비중(전/후)"]
        assert set(cells) == {"낮음×중도", "높음×보수"}

    def test_cell_none_groups_everyone(self):
        t = PartyBalanceTracker(PARTY_OPTIONS)
        for _ in range(5):
            t.apply(high_minor_probs(), None)
        assert list(t.summary()["셀별 군소 비중(전/후)"]) == ["전체(셀 없음)"]

    def test_no_none_option_returns_unchanged(self):
        options = ["더불어민주당", "국민의힘", "조국혁신당"]
        t = PartyBalanceTracker(options)
        probs = {"더불어민주당": 0.4, "국민의힘": 0.3, "조국혁신당": 0.3}
        out, info = t.apply(probs, None)
        assert out == probs
        assert info["reason"] == "no_none_option"
        assert t.capped == 0

    def test_under_cap_does_not_touch_values(self):
        t = PartyBalanceTracker(PARTY_OPTIONS)
        probs = {"더불어민주당": 0.45, "국민의힘": 0.40, "조국혁신당": 0.02,
                 NO_PARTY: 0.13}
        out, info = t.apply(probs, ("보통", "중도"))
        assert info["capped"] is False
        for o in PARTY_OPTIONS:
            assert out[o] == pytest.approx(probs.get(o, 0.0))

    def test_summary_keys_and_format(self):
        t = PartyBalanceTracker(PARTY_OPTIONS)
        for _ in range(3):
            t.apply(high_minor_probs(), ("보통", "진보"))
        summary = summarize_party_balance({"Q2": t})
        for key in ("군소 상한 적용 건수", "검토 건수", "압축 질량",
                    "무당 이동 질량", "셀별 군소 비중(전/후)"):
            assert key in summary
        assert summary["검토 건수"] == 3
        line = format_party_balance(summary)
        assert "군소 상한" in line and "무당 이동" in line
        assert "셀 1개" in line

    def test_format_when_not_applied(self):
        t = PartyBalanceTracker(PARTY_OPTIONS)
        t.apply({"더불어민주당": 0.5, "국민의힘": 0.4, NO_PARTY: 0.1}, None)
        assert format_party_balance(summarize_party_balance({"Q2": t})) == \
            "군소 상한 미발동"

    def test_cap_constant_is_structural(self):
        assert MINOR_PARTY_CAP == 0.10
        assert DEFAULT_MINOR_PARTY_CAP == MINOR_PARTY_CAP


# ---------------------------------------------------------------------------
# ⑤ 배선 — 응답자 레코드의 셀 키
# ---------------------------------------------------------------------------
class TestCellKey:
    def test_uses_english_keys_first(self):
        assert _party_cell({"political_interest": "높음",
                            "political_ideology": "진보"}) == ("높음", "진보")

    def test_korean_keys_fallback(self):
        assert _party_cell({"정치 관심도": "보통", "정치 성향": "중도"}) == \
            ("보통", "중도")

    def test_missing_axis_means_single_cell(self):
        assert _party_cell({"political_interest": "높음"}) is None
        assert _party_cell({}) is None
        assert _party_cell(None) is None


def _dist_stub(row, n):
    def stub(pid, prompt, model):
        return json.dumps([row for _ in range(n)], ensure_ascii=False)
    return stub


class TestPartyBalanceWiring:
    def test_party_question_is_capped_in_distribution_path(self):
        personas = [
            {"성별": "남성", "political_interest": "높음", "political_ideology": "진보"},
            {"성별": "여성", "political_interest": "높음", "political_ideology": "진보"},
            {"성별": "여성", "political_interest": "보통", "political_ideology": "중도"},
            {"성별": "남성", "political_interest": "보통", "political_ideology": "중도"},
            {"성별": "여성", "political_interest": "낮음", "political_ideology": "보수"},
        ]
        row = {"Q2": high_minor_probs()}
        ctx = GenerationContext(provider_id="gemini", model="dummy",
                                generate_fn=_dist_stub(row, len(personas)))
        out = DistributionElicitationStrategy().generate(
            ctx, [PARTY_Q], personas, random.Random(7))

        assert len(out) == 5
        assert all(o["Q2"] in PARTY_OPTIONS for o in out)
        # est_row는 상한 적용 후의 유효 분포다.
        for est in ctx.batch_estimates:
            assert est["Q2"][NO_PARTY] > high_minor_probs()[NO_PARTY]
        # 문항별 트래커가 ctx에 남고, 5명 전원이 셀 누적에 들어간다.
        assert set(ctx.party_balancers) == {"Q2"}
        assert ctx.party_balancers["Q2"].total == 5
        assert ctx.party_balancers["Q2"].capped > 0
        assert len(ctx.party_balance_log) == 5

    def test_non_party_question_is_untouched(self):
        """비정당 문항(여기서는 순수 유보만 있는 견제 문항)은 군소 상한 대상이 아니다.

        주의: 683/684 Q1의 복합 라벨은 4차 ②에서 *유보 상한* 대상이 된다
        (군소 상한과는 다른 축 — tests/test_reserve_cap_composite.py 참고).
        """
        personas = [{"political_interest": "높음", "political_ideology": "진보"}]
        holdout = "잘 모르겠다(의견 유보)"
        row = {"Q3": {"현 정부를 지원하기 위해 여당 후보가 많이 당선돼야 한다": 0.4,
                      "현 정부를 견제하기 위해 야당 후보가 많이 당선돼야 한다": 0.6}}
        ctx = GenerationContext(provider_id="gemini", model="dummy",
                                generate_fn=_dist_stub(row, 1))
        DistributionElicitationStrategy().generate(
            ctx, [CONTEST_Q], personas, random.Random(1))
        assert getattr(ctx, "party_balancers", None) is None
        est = ctx.batch_estimates[0]["Q3"]
        assert est[holdout] == pytest.approx(0.0)
        assert est["현 정부를 견제하기 위해 야당 후보가 많이 당선돼야 한다"] == \
            pytest.approx(0.6)

    def test_accumulation_across_calls(self):
        """배치마다 5명씩 — 호출 사이에 셀 누적이 유지된다."""
        personas = [{"political_interest": "보통", "political_ideology": "중도"}
                    for _ in range(5)]
        row = {"Q2": high_minor_probs()}
        ctx = GenerationContext(provider_id="gemini", model="dummy",
                                generate_fn=_dist_stub(row, 5))
        for _ in range(2):
            DistributionElicitationStrategy().generate(
                ctx, [PARTY_Q], personas, random.Random(3))
        tracker = ctx.party_balancers["Q2"]
        assert tracker.total == 10
        assert tracker.summary()["셀별 군소 비중(전/후)"]["보통×중도"]["after"] \
            == pytest.approx(MINOR_PARTY_CAP, abs=1e-9)

    def test_conditional_anchor_path_is_balanced(self):
        personas = [{"political_interest": "높음", "political_ideology": "진보"},
                    {"political_interest": "높음", "political_ideology": "보수"}]
        anchor_row = {"Q2": high_minor_probs()}
        rest_row = {"Q1": {"찬성": 0.9, "반대": 0.1}}
        ctx = GenerationContext(provider_id="gemini", model="dummy",
                                generate_fn=_dist_stub(anchor_row, 2))
        out = ConditionalElicitationStrategy().generate(
            ctx, [PARTY_Q, {"id": "Q1", "text": "찬반", "type": "single",
                            "options": ["찬성", "반대"]}],
            personas, random.Random(5))
        assert len(out) == 2
        assert ctx.party_balancers["Q2"].total == 2
        assert ctx.party_balancers["Q2"].capped > 0

    def test_helper_noop_for_non_party_question(self):
        ctx = GenerationContext(provider_id="gemini", model="dummy",
                                generate_fn=lambda *a: "[]")
        probs = {"잘하고 있다": 0.6, "잘못하고 있다": 0.4}
        out, info = _apply_party_balance(ctx, JOB_Q, probs, None)
        assert out is probs and info is None
        assert getattr(ctx, "party_balancers", None) is None

    def test_learned_distribution_question_is_not_balanced(self):
        """학습 분포로 샘플링하면 LLM 추정이 없어 보정 대상이 아니다."""
        from core.strategies import LearnedDistributionStrategy
        ctx = GenerationContext(provider_id="gemini", model="dummy",
                                generate_fn=lambda *a: "[]")
        ctx.learned = {"Q2": {"dist": {NO_PARTY: 0.5, "국민의힘": 0.5}}}
        strategy = LearnedDistributionStrategy()
        assert strategy.name == "learned"
        out = strategy.generate(ctx, [PARTY_Q], [{"political_interest": "높음"}],
                                random.Random(1))
        assert out[0]["Q2"] in PARTY_OPTIONS
        assert getattr(ctx, "party_balancers", None) is None


# ---------------------------------------------------------------------------
# ⑥ 계측 — 서비스 요약·표시
# ---------------------------------------------------------------------------
class TestServiceMetric:
    def test_gen_estimation_has_party_summary(self, monkeypatch):
        import core.services as services_mod

        def fake_generate(provider_id, prompt, model):
            return json.dumps([{"Q2": high_minor_probs()} for _ in range(2)],
                              ensure_ascii=False)

        svc = services_mod.GenerationService()
        dims = {"정치 관심도": {"높음": 100.0}, "정치 성향": {"진보": 100.0}}
        svc.generate_responses(
            [PARTY_Q], dims, 2, provider_id="gemini", model="dummy",
            batch_size=2, seed=5, generate_fn=fake_generate)
        summary = (svc.last_estimation or {}).get("군소 상한")
        assert isinstance(summary, dict)
        assert summary["검토 건수"] == 2
        assert "군소 상한" in (svc.last_gen_meta or {})

    def test_non_party_project_has_no_metric(self):
        import core.services as services_mod

        def fake_generate(provider_id, prompt, model):
            return json.dumps([{"Q1": {"찬성": 0.6, "반대": 0.4}}
                               for _ in range(2)], ensure_ascii=False)

        svc = services_mod.GenerationService()
        q = {"id": "Q1", "text": "찬반", "type": "single",
             "options": ["찬성", "반대"]}
        svc.generate_responses(q and [q], {"성별": {"남성": 100.0}}, 2,
                               provider_id="gemini", model="dummy",
                               batch_size=2, seed=5, generate_fn=fake_generate)
        assert "군소 상한" not in (svc.last_estimation or {})
        assert "군소 상한" not in (svc.last_gen_meta or {})


# ---------------------------------------------------------------------------
# ⑦ 코드 계약 — 상한 리터럴 금지 / 정당 문항에서만
# ---------------------------------------------------------------------------
def test_no_cap_literal_in_strategies():
    src = inspect.getsource(strategies_mod)
    assert "MINOR_PARTY_CAP" in src
    for literal in ("0.20", "0.14", "0.10"):
        assert literal not in src


def test_module_is_pure_no_random_no_global_state():
    import core.party_balance as pb
    src = inspect.getsource(pb)
    assert "random" not in src.split('"""')[2]  # 모듈 본문에 난수 없음
    assert "MINOR_PARTY_CAP = 0.10" in src

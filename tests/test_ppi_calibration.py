"""PPI 하이브리드 보정 코어 테스트 (2단계 — 피주임, 이슈 #138).

대상: core/ppi_calibration.py

고정하는 계약:
    ① 입력 해석 — 건수/비율(0~1·0~100)·JSON·CSV/TSV·표(행 목록)를 같은
       `Distribution`으로 읽고, 표본 수와 제외 보기를 정확히 처리한다.
    ② PPI 추정 — 보정항은 (파일럿 − 합성)이고, λ=1·짝 없음이면 보정 후
       분포가 파일럿 분포와 같으며 유효 표본은 파일럿 n을 넘지 않는다.
       λ=0이면 합성 원분포 그대로다.
    ③ 신뢰구간 — ±z·se로 계산되고, 파일럿 n이 4배면 반폭이 절반이 된다.
       구간은 보정 후 값을 포함하고 [0, 1]을 벗어나지 않는다.
    ④ 짝 있는 PPI — 잔차 분산을 주면 유효 표본이 파일럿보다 커질 수 있다
       (증폭 이득은 짝지어진 예측에서만 나온다).
    ⑤ 취약도 진단 — 평가 프레임·복합 유보 라벨·서수 척도 문항이 단순 명목
       문항보다 높고, 척도 단어('매우 만족'/'만족')는 겹침으로 오진하지 않는다.
    ⑥ 파일럿 배분 — 합계가 정확히 total_n이고 상·하한을 지킨다.
    ⑦ 적용선 분리 — 교차표에는 IPF 마진 보정을 절대 물려주지 않고, 작은
       셀은 값을 감추도록 판정한다.

실제 LLM 호출 없음. 벤치마크 실측 수치 없음(tests/forbidden_tokens.txt 가드
전제). 보기 라벨은 설문지 문구를 픽스처로 쓴다.
"""

from __future__ import annotations

import copy
import json
import math

import pytest

from core.ppi_calibration import (LEVEL_THRESHOLDS, Distribution,
                                  adaptive_lambda, assess_application_scope,
                                  estimate_table, format_estimate_summary,
                                  format_scope_advice,
                                  format_vulnerability_summary,
                                  parse_distribution, pilot_allocation,
                                  ppi_estimate, residual_variance_from_pairs,
                                  score_question_vulnerability)

RESERVE = "잘 모르겠다"
JOB_OPTIONS = ["잘하고 있다", "잘못하고 있다", RESERVE]

# 인간 파일럿 60명 (A 18 · B 30 · C 12)
HUMAN = {"A": 18, "B": 30, "C": 12}
# 합성 300명 분포
SYNTH = {"A": 0.40, "B": 0.52, "C": 0.08}

POLICY_Q = {"id": "Q3", "text": "정부가 경제 정책을 잘하고 있다고 보십니까?",
            "type": "single", "options": JOB_OPTIONS}
JOB_Q = {"id": "Q1", "text": "대통령이 직무를 잘 수행하고 있다고 보십니까?",
         "type": "single", "options": JOB_OPTIONS}
COMPOSITE_Q = {"id": "Q1c", "text": "대통령 직무 평가",
               "type": "single",
               "options": ["잘하고 있다", "잘못하고 있다",
                           "어느 쪽도 아니다 / 잘 모르겠다(의견 유보)"]}
LIKERT_Q = {"id": "Q4", "text": "현재 생활에 얼마나 만족하십니까?",
            "type": "likert",
            "options": ["매우 만족", "만족", "보통", "불만족", "매우 불만족"]}
REGION_Q = {"id": "Q6", "text": "거주 지역", "type": "single",
            "options": ["서울", "경기", "부산", "기타"]}


# ---------------------------------------------------------------------------
# ① 입력 해석
# ---------------------------------------------------------------------------
class TestParseDistribution:
    def test_counts_dict_infers_n(self):
        dist = parse_distribution(HUMAN)
        assert dist.kind == "counts"
        assert dist.n == 60
        assert dist.shares["A"] == pytest.approx(0.3)
        assert math.fsum(dist.shares.values()) == pytest.approx(1.0)

    def test_share_dict_uses_given_n(self):
        dist = parse_distribution({"A": 0.4, "B": 0.6}, n=200)
        assert dist.kind == "shares"
        assert dist.n == 200
        assert dist.shares["B"] == pytest.approx(0.6)

    def test_share_dict_without_n_warns(self):
        dist = parse_distribution({"A": 0.4, "B": 0.6})
        assert dist.n is None
        assert any("표본 수" in w for w in dist.warnings)

    def test_json_bundle_with_counts(self):
        text = json.dumps({"options": ["A", "B"], "counts": [3, 7]})
        dist = parse_distribution(text)
        assert dist.n == 10
        assert dist.shares["A"] == pytest.approx(0.3)

    def test_csv_counts_with_header(self):
        csv_text = "보기,건수\nA,18\nB,30\nC,12\n"
        dist = parse_distribution(csv_text)
        assert dist.kind == "counts"
        assert dist.n == 60
        assert dist.shares["B"] == pytest.approx(0.5)

    def test_csv_percent_column_scales_to_one(self):
        csv_text = "보기,비율(%)\nA,42.5\nB,57.5\n"
        dist = parse_distribution(csv_text, n=200)
        assert dist.kind == "shares"
        assert dist.n == 200
        assert dist.shares["A"] == pytest.approx(0.425)

    def test_csv_percent_values_with_sign(self):
        dist = parse_distribution("보기\t비율\nA\t30%\nB\t70%\n", n=50)
        assert dist.shares["A"] == pytest.approx(0.3)
        assert dist.n == 50

    def test_tsv_counts(self):
        dist = parse_distribution("보기\t건수\nA\t120\nB\t180\n")
        assert dist.n == 300
        assert dist.shares["B"] == pytest.approx(0.6)

    def test_rows_of_dicts(self):
        dist = parse_distribution([{"보기": "A", "건수": 12},
                                   {"보기": "B", "건수": 28}])
        assert dist.n == 40
        assert dist.shares["A"] == pytest.approx(0.3)

    def test_rows_of_pairs(self):
        dist = parse_distribution([("A", 10), ("B", 30)])
        assert dist.n == 40
        assert dist.shares["B"] == pytest.approx(0.75)

    def test_drop_labels_renormalizes(self):
        dist = parse_distribution({"A": 10, "B": 20, "무응답": 10},
                                  drop_labels=["무응답"])
        assert "무응답" not in dist.shares
        assert dist.shares["A"] == pytest.approx(10 / 30)
        assert math.fsum(dist.shares.values()) == pytest.approx(1.0)

    def test_duplicate_labels_after_normalization_are_merged(self):
        dist = parse_distribution({"잘하고  있다": 10, "잘하고 있다": 10,
                                   "잘못하고 있다": 20})
        assert dist.shares["잘하고 있다"] == pytest.approx(0.5)
        assert any("겹쳐" in w for w in dist.warnings)

    def test_accepts_distribution_passthrough(self):
        first = parse_distribution(HUMAN)
        second = parse_distribution(first)
        assert second.shares == first.shares
        assert second.n == first.n

    def test_invalid_inputs(self):
        with pytest.raises(ValueError):
            parse_distribution({})
        with pytest.raises(ValueError):
            parse_distribution({"A": 0, "B": 0})
        with pytest.raises(ValueError):
            parse_distribution({"A": "많음", "B": 1})
        with pytest.raises(ValueError):
            parse_distribution("")


# ---------------------------------------------------------------------------
# ②③ PPI 추정 · 신뢰구간
# ---------------------------------------------------------------------------
class TestPpiEstimate:
    def test_bias_and_corrected_at_full_strength(self):
        result = ppi_estimate(HUMAN, SYNTH, n_synthetic=300, question_id="QX")
        assert result["question_id"] == "QX"
        assert result["bias"]["A"] == pytest.approx(0.30 - 0.40)
        assert result["bias"]["C"] == pytest.approx(0.20 - 0.08)
        # λ=1 · 짝 없음 → 보정 후 분포는 파일럿 분포와 같다.
        for opt, share in result["corrected"].items():
            assert share == pytest.approx(result["human_only"][opt], abs=1e-12)
        assert math.fsum(result["corrected"].values()) == pytest.approx(1.0)

    def test_summary_metrics(self):
        result = ppi_estimate(HUMAN, SYNTH, n_synthetic=300)
        summary = result["summary"]
        # |bias| = 0.10, 0.02, 0.12 → 평균 8%p, TVD 12%p
        assert summary["mae_pp"] == pytest.approx(8.0)
        assert summary["tvd_pp"] == pytest.approx(12.0)
        assert summary["max_abs_bias_pp"] == pytest.approx(12.0)
        assert summary["max_abs_bias_option"] == "C"
        assert summary["mode"] == "bias_only"

    def test_no_free_precision_without_pairs(self):
        # 짝이 없으면 유효 표본은 파일럿 n을 넘지 못한다(모듈 첫머리 원칙).
        result = ppi_estimate(HUMAN, SYNTH, n_synthetic=5000)
        assert result["summary"]["n_eff"] == pytest.approx(60.0, abs=1e-6)
        assert "증폭 이득" in result["summary"]["advice"]

    def test_lambda_zero_leaves_synthetic(self):
        result = ppi_estimate(HUMAN, SYNTH, n_synthetic=300, lam=0.0)
        for opt, share in result["corrected"].items():
            assert share == pytest.approx(SYNTH[opt], abs=1e-12)
        assert result["summary"]["n_eff"] == pytest.approx(300.0, abs=1e-6)

    def test_lambda_half_is_midpoint(self):
        result = ppi_estimate(HUMAN, SYNTH, n_synthetic=300, lam=0.5)
        assert result["corrected"]["A"] == pytest.approx((0.40 + 0.30) / 2)
        assert result["corrected"]["C"] == pytest.approx((0.08 + 0.20) / 2)

    def test_ci_contains_estimate_and_is_bounded(self):
        result = ppi_estimate(HUMAN, SYNTH, n_synthetic=300)
        for row in result["rows"]:
            assert row["ci_low"] <= row["corrected"] <= row["ci_high"]
            assert 0.0 <= row["ci_low"] <= 1.0
            assert 0.0 <= row["ci_high"] <= 1.0
            assert row["ci_half"] == pytest.approx(
                (row["ci_high"] - row["ci_low"]) / 2, abs=1e-12)

    def test_ci_half_width_scales_with_sqrt_n(self):
        small = ppi_estimate({"A": 18, "B": 30, "C": 12}, SYNTH,
                             n_synthetic=300)
        large = ppi_estimate({"A": 72, "B": 120, "C": 48}, SYNTH,
                             n_synthetic=300)
        small_half = small["rows"][1]["ci_half"]
        large_half = large["rows"][1]["ci_half"]
        # n이 4배면 반폭은 절반
        assert large_half == pytest.approx(small_half / 2, rel=1e-9)

    def test_bonferroni_widens_ci(self):
        plain = ppi_estimate(HUMAN, SYNTH, n_synthetic=300)
        corrected = ppi_estimate(HUMAN, SYNTH, n_synthetic=300,
                                 multiple="bonferroni")
        assert (corrected["rows"][0]["ci_half"]
                > plain["rows"][0]["ci_half"])

    def test_options_argument_sets_order_and_zeros(self):
        result = ppi_estimate({"A": 20, "B": 40}, SYNTH, n_synthetic=300,
                              options=["A", "B", "C"],
                              question_id="Q9")
        assert result["options"] == ["A", "B", "C"]
        assert result["synthetic_only"]["C"] == pytest.approx(0.08)
        assert any("인간 분포에 없는 보기" in w for w in result["warnings"])

    def test_missing_sample_size_raises(self):
        with pytest.raises(ValueError, match="표본 수"):
            ppi_estimate({"A": 0.4, "B": 0.6}, SYNTH, n_synthetic=300)

    def test_invalid_lambda_raises(self):
        with pytest.raises(ValueError):
            ppi_estimate(HUMAN, SYNTH, n_synthetic=300, lam=1.5)
        with pytest.raises(ValueError):
            ppi_estimate(HUMAN, SYNTH, n_synthetic=300, ci_level=0.0)
        with pytest.raises(ValueError):
            ppi_estimate(HUMAN, SYNTH, n_synthetic=300, multiple="holm")

    def test_per_option_lambda_renormalizes(self):
        result = ppi_estimate(HUMAN, SYNTH, n_synthetic=300,
                              lam={"A": 1.0, "B": 0.0, "C": 0.5})
        assert math.fsum(result["corrected"].values()) == pytest.approx(1.0)
        assert any("정규화" in w for w in result["warnings"])

    def test_inputs_not_mutated_and_deterministic(self):
        human = copy.deepcopy(HUMAN)
        synth = copy.deepcopy(SYNTH)
        first = ppi_estimate(human, synth, n_synthetic=300)
        second = ppi_estimate(human, synth, n_synthetic=300)
        assert human == HUMAN
        assert synth == SYNTH
        assert first["corrected"] == second["corrected"]
        assert first["summary"]["mae_pp"] == second["summary"]["mae_pp"]

    def test_small_pilot_warns(self):
        result = ppi_estimate({"A": 4, "B": 6, RESERVE: 0}, SYNTH,
                              n_synthetic=300)
        assert any("작습니다" in w for w in result["warnings"])

    def test_adaptive_lambda_shrinks_noise(self):
        assert adaptive_lambda(0.0, 0.05) == 0.0
        assert adaptive_lambda(0.20, 0.01) > 0.9
        assert adaptive_lambda(0.10, 0.10) == pytest.approx(0.0, abs=1e-9)
        # |bias| = 2·se → 0.75
        assert adaptive_lambda(0.10, 0.05) == pytest.approx(0.75)


# ---------------------------------------------------------------------------
# ④ 짝 있는 PPI
# ---------------------------------------------------------------------------
class TestPairedPpi:
    def test_residual_variance_for_perfect_pairs_is_zero(self):
        pairs = [("A", "A")] * 10 + [("B", "B")] * 10
        rv = residual_variance_from_pairs(pairs, ["A", "B"])
        assert rv["A"] == pytest.approx(0.0)
        assert rv["B"] == pytest.approx(0.0)

    def test_residual_variance_nonzero_when_wrong(self):
        pairs = [("A", "B")] * 5 + [("A", "A")] * 5
        rv = residual_variance_from_pairs(pairs, ["A", "B"])
        # 잔차 5×(＋1) · 5×0 → 평균 0.5, 표본분산 (10×0.25)/9
        assert rv["A"] == pytest.approx(10 * 0.25 / 9)

    def test_residual_variance_rejects_unknown_label(self):
        with pytest.raises(ValueError):
            residual_variance_from_pairs([("Z", "A")], ["A", "B"])

    def test_paired_mode_can_beat_pilot_n(self):
        pairs = [("A", "A")] * 60
        rv = residual_variance_from_pairs(pairs, ["A", "B", "C"])
        result = ppi_estimate(HUMAN, SYNTH, n_synthetic=300,
                              paired_residual_variance=rv)
        assert result["summary"]["mode"] == "paired"
        assert result["summary"]["n_eff"] > 60
        assert "잔차" in result["summary"]["advice"]

    def test_paired_mode_requires_all_options(self):
        with pytest.raises(ValueError, match="짝 잔차 분산"):
            ppi_estimate(HUMAN, SYNTH, n_synthetic=300,
                         paired_residual_variance={"A": 0.0})


# ---------------------------------------------------------------------------
# ⑤ 취약도 사전 진단
# ---------------------------------------------------------------------------
class TestVulnerability:
    def _score(self, question, synthetic=None, human=None):
        return score_question_vulnerability(question, synthetic, human=human)

    def test_evaluation_frame_scores_above_plain_nominal(self):
        eval_q = self._score(POLICY_Q)
        region = self._score(REGION_Q)
        assert eval_q["score"] > region["score"]
        names = {s["name"] for s in eval_q["signals"]}
        assert "평가 프레임" in names

    def test_composite_reserve_label_flagged(self):
        diag = self._score(COMPOSITE_Q)
        names = {s["name"]: s["score"] for s in diag["signals"]}
        assert names.get("복합 유보 라벨", 0.0) > 0.5

    def test_ordinal_scale_flags_scale_stage(self):
        diag = self._score(LIKERT_Q)
        names = {s["name"]: s["score"] for s in diag["signals"]}
        assert names.get("척도 단계", 0.0) > 0.0

    def test_scale_variants_are_not_overlap(self):
        diag = self._score(LIKERT_Q)
        names = {s["name"]: s["score"] for s in diag["signals"]}
        assert names.get("상호 배타성", 0.0) == pytest.approx(0.0)

    def test_real_overlap_is_flagged(self):
        q = {"id": "QX", "text": "t", "type": "single",
             "options": ["잘하고 있다", "잘하고 있다(경제)", RESERVE]}
        diag = self._score(q)
        names = {s["name"]: s["score"] for s in diag["signals"]}
        assert names.get("상호 배타성", 0.0) > 0.5

    def test_undecided_overuse_is_flagged(self):
        synth = {"잘하고 있다": 0.30, "잘못하고 있다": 0.30, RESERVE: 0.40}
        diag = self._score(POLICY_Q, synth)
        names = {s["name"]: s["score"] for s in diag["signals"]}
        assert names.get("유보율", 0.0) > 0.0

    def test_structural_only_without_distribution(self):
        diag = self._score(POLICY_Q)
        names = {s["name"]: s for s in diag["signals"]}
        # 분포가 있어야 계산되는 신호는 빠진다.
        assert "범주 다양성" not in names
        # 유보 보기가 있으면 구조만으로도 중간 위험을 준다(증거 문구에 표시).
        assert "구조만" in names["유보율"]["evidence"]
        assert any("구조 신호만" in n for n in diag["notes"])

    def test_observed_bias_signal_needs_pilot(self):
        synth = {"잘하고 있다": 0.40, "잘못하고 있다": 0.50, RESERVE: 0.10}
        human = {"잘하고 있다": 0.30, "잘못하고 있다": 0.55, RESERVE: 0.15}
        diag = self._score(POLICY_Q, synth, human)
        names = {s["name"]: s["score"] for s in diag["signals"]}
        assert names.get("실측 오차", 0.0) > 0.0

    def test_score_bounds_and_level(self):
        for q in (POLICY_Q, LIKERT_Q, REGION_Q, COMPOSITE_Q):
            diag = self._score(q)
            assert 0.0 <= diag["score"] <= 100.0
            expected = "낮음"
            for threshold, name in LEVEL_THRESHOLDS:
                if diag["score"] >= threshold:
                    expected = name
                    break
            assert diag["level"] == expected

    def test_non_choice_question_is_low_with_note(self):
        diag = self._score({"id": "Q8", "text": "이유를 적어 주세요",
                            "type": "text", "options": []})
        assert diag["score"] == 0.0
        assert any("선택형" in n for n in diag["notes"])

    def test_inputs_not_mutated(self):
        question = copy.deepcopy(POLICY_Q)
        synth = copy.deepcopy(SYNTH)
        score_question_vulnerability(question, synth)
        assert question == POLICY_Q
        assert synth == SYNTH


# ---------------------------------------------------------------------------
# ⑥ 파일럿 배분
# ---------------------------------------------------------------------------
class TestPilotAllocation:
    def test_total_is_exact_and_bounds_respected(self):
        questions = [POLICY_Q, JOB_Q, LIKERT_Q, REGION_Q]
        result = pilot_allocation(questions, total_n=120)
        allocation = result["allocation"]
        assert sum(allocation.values()) == 120
        assert all(10 <= n <= 60 for n in allocation.values())

    def test_higher_vulnerability_gets_more(self):
        result = pilot_allocation([POLICY_Q, REGION_Q], total_n=100)
        assert result["allocation"]["Q3"] > result["allocation"]["Q6"]
        assert result["scores"]["Q3"] > result["scores"]["Q6"]

    def test_floor_keeps_every_question(self):
        result = pilot_allocation([POLICY_Q, REGION_Q], total_n=40)
        assert all(n >= 10 for n in result["allocation"].values())

    def test_small_total_relaxes_minimum_with_note(self):
        questions = [POLICY_Q, JOB_Q, LIKERT_Q, REGION_Q]
        result = pilot_allocation(questions, total_n=20)
        assert sum(result["allocation"].values()) == 20
        assert result["notes"]

    def test_large_total_raises_maximum_with_note(self):
        result = pilot_allocation([POLICY_Q], total_n=200)
        assert sum(result["allocation"].values()) == 200
        assert result["notes"]

    def test_invalid_arguments(self):
        with pytest.raises(ValueError):
            pilot_allocation([POLICY_Q], total_n=0)
        with pytest.raises(ValueError):
            pilot_allocation([POLICY_Q], total_n=100, min_n=50, max_n=10)
        with pytest.raises(ValueError):
            pilot_allocation([], total_n=100)

    def test_questions_not_mutated(self):
        questions = [copy.deepcopy(POLICY_Q), copy.deepcopy(REGION_Q)]
        snapshot = copy.deepcopy(questions)
        pilot_allocation(questions, total_n=100)
        assert questions == snapshot


# ---------------------------------------------------------------------------
# ⑦ 적용선 분리
# ---------------------------------------------------------------------------
class TestApplicationScope:
    def _estimate(self, n_human=60, pairs=False):
        human = {"A": 18, "B": 30, "C": 12}
        if n_human != 60:
            scale = n_human / 60
            human = {k: int(round(v * scale)) for k, v in human.items()}
        kwargs = {}
        if pairs:
            rv = residual_variance_from_pairs([("A", "A")] * 60,
                                              ["A", "B", "C"])
            kwargs["paired_residual_variance"] = rv
        return ppi_estimate(human, SYNTH, n_synthetic=3000, **kwargs)

    def test_without_estimate_blocks_margin(self):
        scope = assess_application_scope(None)
        assert scope["margin"]["level"] == "blocked"
        assert scope["flags"]["apply_ipf_margin"] is False
        assert scope["flags"]["apply_ipf_crosstab"] is False
        assert scope["flags"]["ipf_scope"] == "margin_only"

    def test_crosstab_never_inherits_margin_correction(self):
        scope = assess_application_scope(self._estimate(),
                                         cell_sizes=[200, 150, 120, 80])
        assert scope["flags"]["apply_ipf_crosstab"] is False
        assert scope["flags"]["ipf_scope"] == "margin_only"
        assert scope["crosstab"]["level"] == "ok"
        assert scope["flags"]["crosstab_report"] == "raw_with_note"

    def test_small_cells_suppress_values(self):
        scope = assess_application_scope(self._estimate(),
                                         cell_sizes=[200, 12, 4])
        assert scope["crosstab"]["level"] == "blocked"
        assert scope["flags"]["crosstab_report"] == "suppress_cells"
        assert scope["crosstab"]["below_warn"] == 2

    def test_borderline_cells_ask_for_ci(self):
        scope = assess_application_scope(self._estimate(),
                                         cell_sizes=[200, 25])
        assert scope["crosstab"]["level"] == "caution"
        assert scope["flags"]["crosstab_report"] == "raw_with_ci"

    def test_unknown_cells_are_not_judged(self):
        scope = assess_application_scope(self._estimate())
        assert scope["crosstab"]["level"] == "unknown"

    def test_tiny_pilot_blocks_margin(self):
        scope = assess_application_scope(self._estimate(n_human=12))
        assert scope["margin"]["level"] == "blocked"
        assert scope["flags"]["apply_ipf_margin"] is False

    def test_paired_strong_sample_is_ok(self):
        scope = assess_application_scope(self._estimate(pairs=True),
                                         cell_sizes=[200, 150])
        assert scope["margin"]["level"] == "ok"
        assert scope["flags"]["apply_ipf_margin"] is True

    def test_unpaired_is_caution_even_with_big_synthetic(self):
        scope = assess_application_scope(self._estimate(),
                                         cell_sizes=[300, 300])
        assert scope["margin"]["level"] == "caution"
        assert any("증폭" in r for r in scope["margin"]["reasons"])

    def test_mapping_of_cell_sizes_is_flattened(self):
        scope = assess_application_scope(
            self._estimate(),
            cell_sizes={"연령대": {"20대": 200, "30대": 150},
                        "성별": {"남": 5, "여": 5}})
        assert scope["crosstab"]["cells"] == 4
        assert scope["crosstab"]["below_warn"] == 2

    def test_recommendation_is_korean_text(self):
        scope = assess_application_scope(self._estimate(),
                                         cell_sizes=[200, 150])
        assert "보정" in scope["recommendation"]
        assert "보정" in format_scope_advice(scope)


# ---------------------------------------------------------------------------
# 표시용 변환
# ---------------------------------------------------------------------------
class TestDisplay:
    def test_estimate_table_columns(self):
        result = ppi_estimate(HUMAN, SYNTH, n_synthetic=300, question_id="Q1")
        rows = estimate_table(result)
        assert len(rows) == 3
        assert list(rows[0].keys()) == ["보기", "합성", "파일럿", "보정항(%p)",
                                        "보정 후", "95% CI", "유효 n"]
        assert rows[0]["합성"] == "40.0%"
        assert rows[0]["보정항(%p)"] == "-10.0"

    def test_estimate_table_follows_option_order(self):
        result = ppi_estimate(HUMAN, SYNTH, n_synthetic=300,
                              options=["C", "A", "B"])
        assert [row["보기"] for row in estimate_table(result)] == ["C", "A", "B"]

    def test_summary_texts_are_non_empty(self):
        result = ppi_estimate(HUMAN, SYNTH, n_synthetic=300, question_id="Q1")
        text = format_estimate_summary(result)
        assert "Q1" in text and "%p" in text
        diag = score_question_vulnerability(POLICY_Q)
        assert "Q3" in format_vulnerability_summary(diag)

    def test_format_handles_empty(self):
        assert format_estimate_summary({}) == "보정 결과가 없습니다."
        assert format_scope_advice({}) == "적용선 판정 결과가 없습니다."
        assert format_vulnerability_summary({}) == ""

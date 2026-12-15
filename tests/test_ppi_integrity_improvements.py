"""청렴게이지 가상 프리테스트에서 도출한 PPI 개선 3건 테스트.

대상: core/ppi_calibration.py

고정하는 계약:
    ① 민감 문항 신호 — 민감 낱말(청탁·금품·향응…)과 경험형 이분형 구조를
       보는 신호가 취약도 점수를 올리고, 그런 신호가 없는 **일반 문항의 점수는
       한 점도 바뀌지 않는다**(기존 판정 회귀 방지).
    ② 파일럿 배분 — 민감 문항이 일반 문항보다 더 많이 받고, 합계는 정확히
       total_n이다.
    ③ 적용선 판정 — 교차표 차단·주의 사유에 **실제 최소 셀 크기**가 숫자로
       실리고, 대안(병합·축소 추정)이 결과에 이름으로 남는다.
    ④ 셀 병합 — 선언 묶음·인접 자동 병합 모두 합계를 보존하고, 최소 기준을
       넘기면 ok, 전체 표본이 모자라면 ok=False와 사유를 남긴다.
    ⑤ 축소 추정 — 가중치 n/(n+k), n=0이면 전체 평균, 원시값과 전체 평균 사이,
       작은 셀일수록 구간이 넓다. 전체 마진 보정을 이월하지 않는다(항상 False).
    ⑥ 표시 문단 — 최소 셀 크기·대안 안내가 한글 문단에 들어간다.

실제 LLM 호출 없음. 벤치마크 실측 수치 없음(tests/forbidden_tokens.txt 가드
전제). 데이터 픽스처는 공공 청렴도 설문에서 흔한 문구만 쓴다.
"""

from __future__ import annotations

import copy
import math

import pytest

from core.ppi_calibration import (DEFAULT_MIN_CELL_N, EXPERIENCE_MARKERS,
                                  LEVEL_THRESHOLDS, SENSITIVITY_KEYWORDS,
                                  VULNERABILITY_WEIGHTS,
                                  assess_application_scope,
                                  format_cell_alternatives,
                                  format_scope_advice, merge_cells,
                                  pilot_allocation, ppi_estimate,
                                  score_question_vulnerability,
                                  shrink_cell_estimate, shrink_cell_table)

LIKERT5 = ["전혀 그렇지 않다", "그렇지 않다", "보통이다", "그렇다", "매우 그렇다"]
YESNO = ["있다", "없다"]

# 민감 문항: 부패 경험(이분형) — 사회적 바람직성 편향이 가장 큰 형태.
EXPERIENCE_SENSITIVE_Q = {
    "id": "Q12",
    "text": "지난 1년간 업무를 하면서 금품·향응을 받거나 요구받은 경험이 있다 (있다/없다)",
    "type": "single",
    "options": YESNO,
}
# 민감 문항: 제도 인식(5점) — 낱말은 민감하지만 경험형은 아니다.
SENSITIVE_LIKERT_Q = {
    "id": "Q5",
    "text": "업무와 관련해 청탁을 받거나 청탁을 하는 일이 우리 기관에는 없다",
    "type": "likert",
    "options": LIKERT5,
}
# 일반 문항: 민감 낱말도 경험형 표현도 없다.
PLAIN_LIKERT_Q = {
    "id": "Q4",
    "text": "현재 생활에 얼마나 만족하십니까?",
    "type": "likert",
    "options": ["매우 만족", "만족", "보통", "불만족", "매우 불만족"],
}
PLAIN_NOMINAL_Q = {"id": "Q6", "text": "거주 지역", "type": "single",
                   "options": ["서울", "경기", "부산", "기타"]}
# 경험형이지만 민감 낱말이 없는 문항.
PLAIN_EXPERIENCE_Q = {
    "id": "Q23",
    "text": "담당자가 업무를 미루거나 처리를 한 적이 있다 (있다/없다)",
    "type": "single",
    "options": YESNO,
}


def _signals(diag: dict) -> dict[str, float]:
    return {s["name"]: s["score"] for s in diag.get("signals") or []}


def _estimate(n_human: int = 60):
    human = {"잘하고 있다": 18, "잘못하고 있다": 30, "잘 모르겠다": 12}
    synth = {"잘하고 있다": 0.40, "잘못하고 있다": 0.52, "잘 모르겠다": 0.08}
    return ppi_estimate(human, synth, n_synthetic=300, question_id="Q1")


# ---------------------------------------------------------------------------
# ① 민감 문항 신호
# ---------------------------------------------------------------------------
class TestSensitivitySignal:
    def test_keyword_and_marker_lists_are_generic_vocabulary(self):
        for word in ("청탁", "금품", "향응", "부패", "갑질", "특혜"):
            assert word in SENSITIVITY_KEYWORDS
        assert "경험" in EXPERIENCE_MARKERS

    def test_experience_binary_item_is_flagged(self):
        diag = score_question_vulnerability(EXPERIENCE_SENSITIVE_Q)
        signals = _signals(diag)
        assert signals.get("민감 문항", 0.0) > 0.6
        signal = next(s for s in diag["signals"] if s["name"] == "민감 문항")
        assert "이분형" in signal["evidence"]
        assert "금품" in signal["evidence"]

    def test_sensitive_experience_beats_plain_likert(self):
        # 보기 구조만 보면 이분형이 가장 단순하지만, 민감 경험형은 더 위험하다.
        sensitive = score_question_vulnerability(EXPERIENCE_SENSITIVE_Q)
        plain = score_question_vulnerability(PLAIN_LIKERT_Q)
        assert sensitive["score"] > plain["score"]
        assert sensitive["level"] == "매우 높음"
        # 낮음(과소평가)으로 떨어지지 않는다 — 이번 개선의 핵심.
        assert sensitive["score"] > 50.0

    def test_sensitive_institutional_item_also_rises(self):
        sensitive = score_question_vulnerability(SENSITIVE_LIKERT_Q)
        plain = score_question_vulnerability(PLAIN_LIKERT_Q)
        assert _signals(sensitive).get("민감 문항", 0.0) > 0.0
        assert sensitive["score"] > plain["score"]

    def test_experience_only_item_is_moderate(self):
        diag = score_question_vulnerability(PLAIN_EXPERIENCE_Q)
        signals = _signals(diag)
        assert signals.get("민감 문항", 0.0) > 0.0
        # 민감 낱말이 붙은 경험형보다는 낮다.
        assert (diag["score"]
                < score_question_vulnerability(EXPERIENCE_SENSITIVE_Q)["score"])

    def test_generic_questions_keep_exact_previous_scores(self):
        """민감 신호가 없는 문항의 점수는 개선 전과 같아야 한다(회귀 방지).

        기대값은 개선 전 구현(민감 신호 없음)으로 계산한 값이다. 이 값이
        움직이면 기존 프로젝트의 취약도·배분 판정이 조용히 바뀐 것이다.
        """
        expected = {
            "Q3": 81.7706,   # 2점 평가형(정책 평가)
            "Q6": 32.3187,   # 명목형(지역)
            "Q4": 77.2398,   # 5점 리커트
        }
        fixtures = {
            "Q3": {"id": "Q3", "text": "정부가 경제 정책을 잘하고 있다고 보십니까?",
                   "type": "single",
                   "options": ["잘하고 있다", "잘못하고 있다", "잘 모르겠다"]},
            "Q4": PLAIN_LIKERT_Q,
            "Q6": PLAIN_NOMINAL_Q,
        }
        for qid, question in fixtures.items():
            diag = score_question_vulnerability(question)
            assert diag["score"] == pytest.approx(expected[qid], abs=1e-3)
            assert "민감 문항" not in _signals(diag)
            assert "민감 문항" not in diag["used_weights"]

    def test_sensitivity_weight_registered(self):
        assert VULNERABILITY_WEIGHTS.get("민감 문항", 0.0) > 0.0
        diag = score_question_vulnerability(EXPERIENCE_SENSITIVE_Q)
        assert "민감 문항" in diag["used_weights"]

    def test_open_question_still_low(self):
        diag = score_question_vulnerability(
            {"id": "Q14", "text": "청렴 수준을 높이려면 무엇을 바꿔야 하나요?",
             "type": "open", "options": []})
        assert diag["score"] == 0.0

    def test_question_not_mutated(self):
        question = copy.deepcopy(EXPERIENCE_SENSITIVE_Q)
        score_question_vulnerability(question)
        assert question == EXPERIENCE_SENSITIVE_Q


# ---------------------------------------------------------------------------
# ② 파일럿 배분
# ---------------------------------------------------------------------------
class TestAllocationForSensitiveItems:
    def test_sensitive_item_gets_more(self):
        plan = pilot_allocation([EXPERIENCE_SENSITIVE_Q, PLAIN_LIKERT_Q],
                                total_n=100)
        assert plan["allocation"]["Q12"] > plan["allocation"]["Q4"]
        assert sum(plan["allocation"].values()) == 100

    def test_total_exact_with_many_questions(self):
        questions = [PLAIN_NOMINAL_Q, PLAIN_LIKERT_Q, SENSITIVE_LIKERT_Q,
                     EXPERIENCE_SENSITIVE_Q]
        plan = pilot_allocation(questions, total_n=100)
        assert sum(plan["allocation"].values()) == 100
        # 민감 문항은 일반 명목형·5점 문항보다 더 받는다.
        assert plan["allocation"]["Q12"] > plan["allocation"]["Q4"]
        assert plan["allocation"]["Q12"] > plan["allocation"]["Q6"]

    def test_scores_match_individual_diagnosis(self):
        plan = pilot_allocation([EXPERIENCE_SENSITIVE_Q, PLAIN_LIKERT_Q],
                                total_n=100)
        assert plan["scores"]["Q12"] == pytest.approx(
            score_question_vulnerability(EXPERIENCE_SENSITIVE_Q)["score"])
        assert plan["levels"]["Q12"] == "매우 높음"


# ---------------------------------------------------------------------------
# ③④ 적용선 판정 — 최소 셀 크기 표시
# ---------------------------------------------------------------------------
class TestScopeMinimumCellSize:
    def test_min_cell_size_is_reported(self):
        scope = assess_application_scope(_estimate(), cell_sizes=[20, 16, 12, 18])
        crosstab = scope["crosstab"]
        assert crosstab["min_cell_size"] == 12
        assert crosstab["min_cell_threshold"] == DEFAULT_MIN_CELL_N
        assert crosstab["warn_cell_threshold"] == 15
        assert crosstab["cells"] == 4
        # 최소 기준(30명) 미만 4개 · 감춤 기준(15명) 미만 1개
        assert crosstab["below_min"] == 4
        assert crosstab["below_warn"] == 1

    def test_blocked_reason_carries_numbers(self):
        scope = assess_application_scope(_estimate(), cell_sizes=[20, 12, 10])
        assert scope["crosstab"]["level"] == "blocked"
        text = " ".join(scope["crosstab"]["reasons"])
        assert "10" in text and "30" in text and "2개" in text

    def test_alternatives_are_named_and_do_not_inherit_margin(self):
        scope = assess_application_scope(_estimate(), cell_sizes=[20, 12, 10])
        alternatives = scope["alternatives"]
        assert "merge_cells" in alternatives["merge"]
        assert "shrink_cell_estimate" in alternatives["shrinkage"]
        assert alternatives["inherits_margin_correction"] is False
        assert scope["flags"]["apply_ipf_crosstab"] is False

    def test_advice_text_mentions_min_cell_and_alternatives(self):
        scope = assess_application_scope(_estimate(), cell_sizes=[20, 12, 10])
        text = format_scope_advice(scope)
        assert "최소 셀" in text
        assert "대안" in text
        assert "보정" in text

    def test_unknown_cells_do_not_invent_size(self):
        scope = assess_application_scope(_estimate())
        assert scope["crosstab"]["min_cell_size"] is None


# ---------------------------------------------------------------------------
# ④ 셀 병합
# ---------------------------------------------------------------------------
class TestMergeCells:
    DEPTS = {"기획예산과": 18, "행정지원과": 16, "감사담당관": 12,
             "민원여권과": 20, "도시안전과": 16, "복지정책과": 18}

    def test_adjacent_merge_reaches_minimum_and_keeps_total(self):
        result = merge_cells(self.DEPTS, min_cell_n=30)
        assert result["method"] == "adjacent"
        assert result["ok"] is True
        assert result["total_n"] == 100
        assert result["min_cell_size"] >= 30
        assert sum(g["n"] for g in result["groups"]) == 100
        assert result["merged_count"] >= 1
        assert result["inherits_margin_correction"] is False

    def test_declared_groups_are_used_as_given(self):
        groups = {
            "기획예산과": "기획·지원·감사",
            "행정지원과": "기획·지원·감사",
            "감사담당관": "기획·지원·감사",
            "민원여권과": "민원·도시·복지",
            "도시안전과": "민원·도시·복지",
            "복지정책과": "민원·도시·복지",
        }
        result = merge_cells(self.DEPTS, min_cell_n=30, groups=groups)
        assert result["method"] == "declared"
        assert len(result["groups"]) == 2
        assert [g["n"] for g in result["groups"]] == [46, 54]
        assert result["ok"] is True

    def test_declared_group_below_minimum_is_not_ok(self):
        groups = {"기획예산과": "A", "행정지원과": "A", "감사담당관": "B",
                  "민원여권과": "B", "도시안전과": "C", "복지정책과": "C"}
        # A=34 · B=32 · C=34 → 30명 기준은 넘지만 40명 기준은 못 넘는다.
        assert merge_cells(self.DEPTS, min_cell_n=30, groups=groups)["ok"] is True
        result_big = merge_cells(self.DEPTS, min_cell_n=40, groups=groups)
        assert result_big["ok"] is False
        assert any("못 미칩니다" in note for note in result_big["notes"])

    def test_single_small_total_cannot_be_merged_away(self):
        result = merge_cells({"A": 8, "B": 9}, min_cell_n=30)
        assert result["ok"] is False
        assert result["min_cell_size"] == 17

    def test_order_controls_adjacency(self):
        # 가장 작은 셀부터 이웃과 합치므로 결과 묶음은 순서상 인접한 셀만 담는다.
        result = merge_cells({"a": 12, "b": 10, "c": 20, "d": 40},
                             min_cell_n=30, order=["a", "b", "c", "d"])
        assert result["ok"] is True
        assert result["groups"][0]["cells"] == ["a", "b", "c"]
        assert [g["n"] for g in result["groups"]] == [42, 40]

    def test_invalid_inputs(self):
        with pytest.raises(ValueError):
            merge_cells({})
        with pytest.raises(ValueError):
            merge_cells({"A": "많음"})
        with pytest.raises(ValueError):
            merge_cells({"A": 10}, min_cell_n=0)
        with pytest.raises(ValueError):
            merge_cells({"A": 10, "B": 10}, groups={"A": "X"})

    def test_inputs_not_mutated(self):
        cells = copy.deepcopy(self.DEPTS)
        merge_cells(cells, min_cell_n=30)
        assert cells == self.DEPTS


# ---------------------------------------------------------------------------
# ⑤ 축소 추정
# ---------------------------------------------------------------------------
class TestShrinkage:
    def test_weight_is_n_over_n_plus_k(self):
        est = shrink_cell_estimate(0.60, 12, global_value=0.50, k=30)
        assert est["weight"] == pytest.approx(12 / 42)
        assert est["shrunk"] == pytest.approx(
            (12 / 42) * 0.60 + (30 / 42) * 0.50)

    def test_zero_cell_falls_back_to_global(self):
        est = shrink_cell_estimate(0.0, 0, global_value=0.50)
        assert est["weight"] == 0.0
        assert est["shrunk"] == pytest.approx(0.50)
        assert est["ci_low_raw"] is None

    def test_shrunk_lies_between_raw_and_global(self):
        for raw in (0.1, 0.35, 0.9):
            est = shrink_cell_estimate(raw, 20, global_value=0.5, k=30)
            low, high = sorted((raw, 0.5))
            assert low <= est["shrunk"] <= high

    def test_smaller_cell_has_wider_interval(self):
        small = shrink_cell_estimate(0.5, 10, global_value=0.5, k=30)
        large = shrink_cell_estimate(0.5, 200, global_value=0.5, k=30)
        assert small["ci_half"] > large["ci_half"]

    def test_inherits_margin_correction_is_false(self):
        est = shrink_cell_estimate(0.5, 20, global_value=0.5)
        assert est["inherits_margin_correction"] is False
        assert "이월" in est["note"]

    def test_invalid_inputs(self):
        with pytest.raises(ValueError):
            shrink_cell_estimate(0.5, -1, global_value=0.5)
        with pytest.raises(ValueError):
            shrink_cell_estimate(0.5, 10, global_value=0.5, k=0)
        with pytest.raises(ValueError):
            shrink_cell_estimate(0.5, 10, global_value=0.5, ci_level=1.0)
        with pytest.raises(ValueError):
            shrink_cell_estimate("많음", 10, global_value=0.5)

    def test_table_pools_global_value_and_flags_small_cells(self):
        values = {"기획예산과": 0.60, "행정지원과": 0.30, "감사담당관": 0.80}
        sizes = {"기획예산과": 18, "행정지원과": 16, "감사담당관": 12}
        table = shrink_cell_table(values, sizes, k=30, min_cell_n=30)
        pooled = (0.6 * 18 + 0.3 * 16 + 0.8 * 12) / 46
        assert table["global_value"] == pytest.approx(pooled)
        assert table["below_min"] == 3
        assert len(table["rows"]) == 3
        assert table["inherits_margin_correction"] is False
        assert all(row["below_min"] for row in table["rows"])
        for row in table["rows"]:
            assert math.fsum([row["weight"]]) == pytest.approx(row["weight"])

    def test_table_explicit_global_value(self):
        values = {"A": 0.2, "B": 0.4}
        sizes = {"A": 10, "B": 20}
        table = shrink_cell_table(values, sizes, global_value=0.3)
        assert table["global_value"] == pytest.approx(0.3)
        assert table["rows"][0]["shrunk"] == pytest.approx(
            (10 / 40) * 0.2 + (30 / 40) * 0.3)

    def test_table_rejects_missing_sizes(self):
        with pytest.raises(ValueError, match="셀 크기가 없는"):
            shrink_cell_table({"A": 0.2, "B": 0.4}, {"A": 10})
        with pytest.raises(ValueError):
            shrink_cell_table({}, {})

    def test_cell_weights_sum_in_table_are_bounded(self):
        values = {"A": 0.1, "B": 0.9}
        sizes = {"A": 100, "B": 5}
        table = shrink_cell_table(values, sizes, k=30, n_global=105)
        weights = [row["weight"] for row in table["rows"]]
        assert all(0.0 <= w <= 1.0 for w in weights)
        assert weights[0] > weights[1]


# ---------------------------------------------------------------------------
# ⑥ 표시 문단
# ---------------------------------------------------------------------------
class TestCellAlternativeDisplay:
    def test_format_covers_both_alternatives(self):
        merge = merge_cells({"A": 12, "B": 20, "C": 18, "D": 16}, min_cell_n=30)
        shrink = shrink_cell_table({"A": 0.3, "B": 0.6, "C": 0.5, "D": 0.4},
                                   {"A": 12, "B": 20, "C": 18, "D": 16})
        text = format_cell_alternatives(merge, shrink, label="내부 · 부서")
        assert "셀 병합" in text
        assert "축소 추정" in text
        assert "이월하지 않습니다" in text

    def test_format_handles_empty(self):
        assert format_cell_alternatives() == ""

    def test_levels_are_documented(self):
        for threshold, name in LEVEL_THRESHOLDS:
            assert isinstance(threshold, float) and name

"""C3 앵커 일관성 진단 계약 테스트 (피주임).

대상: core/anchor_consistency.py
- 앵커 규칙 판정, 응답자별 걸림, 규칙별·전체 불일치율
- 계측 전용(응답을 고치거나 버리지 않는다) — 입력 행 불변
"""

from __future__ import annotations

import copy

import pytest

from core.anchor_consistency import (
    ConsistencyRule,
    build_rules,
    find_violations,
    violation_summary,
)

SPECS = [
    {"anchor_qid": "Q2", "anchor_values": ["국민의힘"],
     "target_qid": "Q1", "incoherent_values": ["잘하고 있다"],
     "label": "국힘 지지 + 대통령 직무 긍정"},
    {"anchor_qid": "Q2", "anchor_values": ["국민의힘"],
     "target_qid": "Q3", "incoherent_values": ["여당 다수"],
     "label": "국힘 지지 + 여당 다수 기대"},
    {"anchor_qid": "Q2", "anchor_values": ["더불어민주당"],
     "target_qid": "Q1", "incoherent_values": ["잘못하고 있다"],
     "label": "민주 지지 + 직무 부정"},
]
RULES = build_rules(SPECS)


class TestRules:
    def test_build_rules(self):
        assert len(RULES) == 3
        assert RULES[0].anchor_qid == "Q2"
        assert RULES[0].anchor_values == ("국민의힘",)
        assert RULES[0].incoherent_values == ("잘하고 있다",)
        assert RULES[0].severity == "warn"

    def test_missing_key_raises(self):
        with pytest.raises(ValueError):
            build_rules([{"anchor_qid": "Q2", "target_qid": "Q1"}])

    def test_matches_only_when_both_hold(self):
        r = RULES[0]
        assert r.matches({"Q2": "국민의힘", "Q1": "잘하고 있다"})
        assert not r.matches({"Q2": "국민의힘", "Q1": "잘못하고 있다"})
        assert not r.matches({"Q2": "더불어민주당", "Q1": "잘하고 있다"})
        assert not r.matches({"Q2": "국민의힘"})   # 대상 문항 없음

    def test_frozen(self):
        with pytest.raises(Exception):
            RULES[0].label = "x"  # type: ignore[misc]


class TestViolations:
    def test_one_row_multiple_hits(self):
        row = {"Q1": "잘하고 있다", "Q2": "국민의힘", "Q3": "여당 다수"}
        hits = find_violations(row, RULES)
        assert [h.label for h in hits] == [
            "국힘 지지 + 대통령 직무 긍정", "국힘 지지 + 여당 다수 기대"]

    def test_coherent_row_has_no_hits(self):
        row = {"Q1": "잘못하고 있다", "Q2": "국민의힘", "Q3": "야당 다수"}
        assert find_violations(row, RULES) == []

    def test_summary_counts(self):
        rows = [
            {"Q1": "잘하고 있다", "Q2": "국민의힘", "Q3": "야당 다수"},   # 1건
            {"Q1": "잘하고 있다", "Q2": "국민의힘", "Q3": "여당 다수"},   # 2건
            {"Q1": "잘못하고 있다", "Q2": "국민의힘", "Q3": "야당 다수"},  # 0건
            {"Q1": "잘못하고 있다", "Q2": "더불어민주당", "Q3": "여당 다수"},  # 1건
        ]
        s = violation_summary(rows, RULES)
        assert s["n"] == 4
        assert s["불일치 응답자"] == 3
        assert s["불일치율"] == pytest.approx(75.0)
        assert s["규칙당 평균 걸림"] == pytest.approx(4 / 4)
        by_label = {r["규칙"]: r["건수"] for r in s["규칙별"]}
        assert by_label["국힘 지지 + 대통령 직무 긍정"] == 2
        assert by_label["국힘 지지 + 여당 다수 기대"] == 1
        assert by_label["민주 지지 + 직무 부정"] == 1

    def test_empty_rows(self):
        s = violation_summary([], RULES)
        assert s["n"] == 0
        assert s["불일치율"] == 0.0
        assert s["규칙별"] == []

    def test_does_not_mutate_rows(self):
        rows = [{"Q1": "잘하고 있다", "Q2": "국민의힘", "Q3": "여당 다수"}]
        snapshot = copy.deepcopy(rows)
        violation_summary(rows, RULES)
        assert rows == snapshot

    def test_no_rules_means_no_violations(self):
        rows = [{"Q1": "잘하고 있다", "Q2": "국민의힘"}]
        s = violation_summary(rows, [])
        assert s["불일치 응답자"] == 0
        assert s["불일치율"] == 0.0

    def test_rule_is_diagnostic_only(self):
        # 계측 모듈은 응답을 바꾸지 않는다 — 걸린 행도 그대로 남는다.
        row = {"Q1": "잘하고 있다", "Q2": "국민의힘", "Q3": "여당 다수"}
        before = dict(row)
        find_violations(row, RULES)
        assert row == before

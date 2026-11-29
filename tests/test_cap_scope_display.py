"""cap-scope-fix 표시 3건 테스트 (워커 B).

대상: core/diagnostics.py (앵커 3번째 규칙·"규칙 수"·format_cap_summary)
- 보기 라벨 텍스트만 쓴 가짜 문항을 쓰며, 외부 벤치마크 수치는
  어디에도 넣지 않는다 (누설 가드).
- 표시 전용 변경이라 생성 로직(응답 생성·샘플링·상한 적용)은 건드리지
  않는다. 이 파일은 규칙 수·표시용 요약 문자열만 검증한다.
"""

from __future__ import annotations

import pandas as pd
import pytest

from core.diagnostics import (
    build_anchor_rules,
    compute_anchor_mismatch,
    format_cap_summary,
)
from core.reserve_cap import apply_reserve_cap, summarize_cap_log


@pytest.fixture
def gallup_style_questions():
    """보기 라벨만으로 구성한 가짜 문항 (수치 없음)."""
    return [
        {"id": "Q1", "text": "대통령의 직무 수행 평가",
         "type": "single",
         "options": ["잘하고 있다", "잘못하고 있다",
                     "어느 쪽도 아니다 / 잘 모르겠다"]},
        {"id": "Q2", "text": "지지하는 정당",
         "type": "single",
         "options": ["더불어민주당", "국민의힘", "조국혁신당",
                     "지지하는 정당 없다 / 잘 모르겠다"]},
        {"id": "Q3", "text": "다음 총선에서 어느 쪽 후보가 많이 당선될 것인가",
         "type": "single",
         "options": ["여당 후보가 많이 당선될 것이다",
                     "야당 후보가 많이 당선될 것이다",
                     "잘 모르겠다"]},
    ]


class TestThirdAnchorRule:
    def test_build_anchor_rules_has_three_rules(self, gallup_style_questions):
        rules = build_anchor_rules(gallup_style_questions)
        assert len(rules) == 3
        labels = {r.label for r in rules}
        assert labels == {
            "국민의힘 지지 + 대통령 직무 긍정",
            "국민의힘 지지 + 여당 다수 기대",
            "더불어민주당 지지 + 야당 다수 기대",
        }

    def test_democratic_rule_definition(self, gallup_style_questions):
        rules = build_anchor_rules(gallup_style_questions)
        rule = next(r for r in rules
                    if r.label == "더불어민주당 지지 + 야당 다수 기대")
        assert rule.anchor_qid == "Q2"
        assert rule.anchor_values == ("더불어민주당",)
        assert rule.target_qid == "Q3"
        assert rule.incoherent_values == ("야당 후보가 많이 당선될 것이다",)
        assert rule.severity == "warn"

    def test_compute_anchor_mismatch_rule_count(self, gallup_style_questions):
        rows = (
            [{"Q1": "잘못하고 있다", "Q2": "더불어민주당",
              "Q3": "야당 후보가 많이 당선될 것이다"} for _ in range(2)]
            + [{"Q1": "잘하고 있다", "Q2": "국민의힘",
                "Q3": "야당 후보가 많이 당선될 것이다"}]
            + [{"Q1": "잘못하고 있다", "Q2": "국민의힘",
                "Q3": "여당 후보가 많이 당선될 것이다"}]
            + [{"Q1": "잘못하고 있다", "Q2": "더불어민주당",
                "Q3": "여당 후보가 많이 당선될 것이다"} for _ in range(6)]
        )
        summary = compute_anchor_mismatch(pd.DataFrame(rows),
                                          gallup_style_questions)
        assert summary is not None
        assert summary["n"] == 10
        assert summary["규칙 수"] == 3
        assert summary["불일치 응답자"] == 4
        assert summary["불일치율"] == pytest.approx(40.0)
        by_rule = {r["규칙"]: r for r in summary["규칙별"]}
        assert by_rule["더불어민주당 지지 + 야당 다수 기대"]["건수"] == 2
        assert by_rule["국민의힘 지지 + 대통령 직무 긍정"]["건수"] == 1
        assert by_rule["국민의힘 지지 + 여당 다수 기대"]["건수"] == 1


class TestFormatCapSummary:
    def _cap_log(self):
        # 순수 유보 라벨을 쓴다 ("잘 모르겠다(의견 유보)" — PR #5 의미론에서도
        # 순수 유보라 상한 대상. 복합 라벨("어느 쪽도 아니다 / 잘 모르겠다")은
        # PR #5에서 실질 비의견이라 상한이 안 걸려 이 픽스처가 깨진다 — R1 지적).
        options = ["잘하고 있다", "잘못하고 있다",
                   "잘 모르겠다(의견 유보)"]
        probs_capped = {"잘하고 있다": 0.35, "잘못하고 있다": 0.35,
                        "잘 모르겠다(의견 유보)": 0.30}
        _, info_capped = apply_reserve_cap(probs_capped, options, 0.20)
        probs_under = {"잘하고 있다": 0.45, "잘못하고 있다": 0.45,
                       "잘 모르겠다(의견 유보)": 0.10}
        _, info_under = apply_reserve_cap(probs_under, options, 0.20)
        return [info_capped, info_under]

    def test_format_contains_counts(self):
        summary = summarize_cap_log(self._cap_log())
        assert summary["상한 적용 건수"] == 1
        assert summary["상한 적용 비율"] == pytest.approx(0.5)
        text = format_cap_summary(summary)
        assert "1건" in text
        assert "50.0%" in text
        assert "0.100" in text  # 이동 질량 합계
        assert "0.200" in text  # 평균 유보(적용 전)
        assert "0.150" in text  # 평균 유보(적용 후)

    def test_format_empty_or_partial_summary(self):
        assert "0건" in format_cap_summary({})
        assert "0.0%" in format_cap_summary(None)
        assert "1건" in format_cap_summary({"상한 적용 건수": 1})

    def test_format_shows_nonopinion_excluded_when_present(self):
        # PR #5의 summarize_cap_log 키 "실질 비의견 제외 건수"가 있으면
        # suffix로 보인다. (C안의 "상한 제외 건수" 키는 PR #5로 대체되어
        # 폐기 — 이 함수는 PR #5 키만 읽는다.)
        summary = {"상한 적용 건수": 1, "상한 적용 비율": 0.5,
                   "이동 질량 합계": 0.1,
                   "평균 유보(적용 전)": 0.2, "평균 유보(적용 후)": 0.15,
                   "실질 비의견 제외 건수": 3}
        assert "실질 비의견 제외 3건" in format_cap_summary(summary)

    def test_format_hides_excluded_suffix_when_zero_or_absent(self):
        base = {"상한 적용 건수": 1, "상한 적용 비율": 0.5,
                "이동 질량 합계": 0.1,
                "평균 유보(적용 전)": 0.2, "평균 유보(적용 후)": 0.15}
        assert "제외" not in format_cap_summary(base)
        zero = dict(base, **{"실질 비의견 제외 건수": 0})
        assert "제외" not in format_cap_summary(zero)


class TestNoAnchorQuestions:
    def test_no_rules_and_none_without_anchor(self):
        questions = [
            {"id": "Q1", "text": "대통령의 직무 수행 평가", "type": "single",
             "options": ["잘하고 있다", "잘못하고 있다"]},
            {"id": "Q3", "text": "다음 총선에서 어느 쪽 후보가 많이 당선될 것인가",
             "type": "single",
             "options": ["여당 후보가 많이 당선될 것이다",
                         "야당 후보가 많이 당선될 것이다",
                         "잘 모르겠다"]},
        ]
        assert build_anchor_rules(questions) == []
        df = pd.DataFrame([{"Q1": "잘하고 있다",
                            "Q3": "야당 후보가 많이 당선될 것이다"}])
        assert compute_anchor_mismatch(df, questions) is None
        assert compute_anchor_mismatch(df, []) is None

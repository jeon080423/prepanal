"""청소년 방향 진단 테스트 (이슈 #16 — core/youth_anchor.py).

검증 대상:
  1. 방향 규칙 D1~D10 — 기대 방향과 같은 데이터는 '일치', 뒤집힌 데이터는 '불일치'.
  2. Q5(D9)는 단조가 아니라 '초>중, 고>중' 두 쌍으로만 판정한다.
  3. 개인 수준 규칙 P1·P2는 방향만 계측하고 판정선에서 제외된다(상태 표시).
  4. 청소년 5문항이 아니면(규칙 0건) None을 반환한다.
  5. 응답을 고치지 않는다 — 입력 DataFrame이 그대로다.
  6. 보기 문구는 문항 원문에서 해석한다(보기 표기가 바뀌어도 표식으로 찾는다).

실제 응답 분포 수치는 쓰지 않는다 — 방향(부등호)만 검증한다.
"""
from __future__ import annotations

import pandas as pd
import pytest

from core.youth_anchor import (YOUTH_DIRECTION_RULES, format_youth_direction,
                               resolve_option, youth_direction_report)

Q1_VERY = "매우 존중 받는다"
Q4_NEVER = "한 번도 없음"
Q5_VERY = "매우 그렇다"
Q1_OTHER = "존중받는 편이다"
Q4_SOMETIMES = "일 년에 1-2회 정도"
Q4_OFTEN = "한 달에 1-2회 정도"

QUESTIONS = [
    {"id": "Q1", "text": "가정에서 나의 인권이 얼마나 존중받고 있다고 생각합니까?",
     "type": "single",
     "options": ["전혀 존중받지 못한다", "존중받지 못하는 편이다",
                 Q1_OTHER, Q1_VERY]},
    {"id": "Q2", "text": "학교에서 나의 인권이 얼마나 존중받고 있다고 생각합니까?",
     "type": "single",
     "options": ["전혀 존중받지 못한다", "존중받지 못하는 편이다",
                 Q1_OTHER, Q1_VERY]},
    {"id": "Q3", "text": "온라인 공간에서 나의 인권이 얼마나 존중받고 있다고 생각합니까?",
     "type": "single",
     "options": ["전혀 존중받지 못한다", "존중받지 못하는 편이다",
                 Q1_OTHER, Q1_VERY]},
    {"id": "Q4", "text": "최근 1년 동안 부모님(또는 보호자)으로부터 정서적인 공격을 "
                       "얼마나 자주 경험했습니까?",
     "type": "single",
     "options": [Q4_NEVER, Q4_SOMETIMES, "2-3개월에 1-2회 정도", Q4_OFTEN,
                 "1주일에 1-2회 이상"]},
    {"id": "Q5", "text": "청소년도 사회문제나 정치문제에 관심을 갖고 의견을 제시하는 등 "
                       "사회에 참여할 필요가 있다",
     "type": "single",
     "options": ["전혀 그렇지 않다", "그렇지 않은 편이다", "그런 편이다", Q5_VERY]},
]

ADULT_QUESTIONS = [
    {"id": "Q1", "text": "정책 방향에 대한 생각은?", "type": "single",
     "options": ["찬성", "반대", "모르겠다"]},
]


def _shares_df(dim: str, qid: str, option: str, other: str,
               shares: dict[str, float], per_group: int = 10) -> pd.DataFrame:
    """축 구분별로 option 비율이 shares와 같도록 응답 행을 만든다."""
    rows = []
    for group, share in shares.items():
        n_yes = int(round(share * per_group))
        rows.extend([{f"프로필_{dim}": group, qid: option}] * n_yes)
        rows.extend([{f"프로필_{dim}": group, qid: other}] * (per_group - n_yes))
    return pd.DataFrame(rows)


# (규칙, 문항, 보기, 축, 구분별 비율, 기대 판정)
RULE_CASES = [
    ("D1", "Q1", Q1_VERY, "학업성적", {"상": 0.8, "중": 0.6, "하": 0.4}, True),
    ("D2", "Q1", Q1_VERY, "경제수준", {"상": 0.9, "중": 0.5, "하": 0.3}, True),
    ("D3", "Q1", Q1_VERY, "가족유형", {"양부모": 0.7, "한부모": 0.5}, True),
    ("D4", "Q1", Q1_VERY, "학교급", {"초등학교": 0.7, "중학교": 0.6, "고등학교": 0.5}, True),
    ("D5", "Q2", Q1_VERY, "학교급", {"초등학교": 0.5, "중학교": 0.4, "고등학교": 0.3}, True),
    ("D6", "Q3", Q1_VERY, "학교급", {"초등학교": 0.4, "중학교": 0.3, "고등학교": 0.2}, True),
    ("D7", "Q4", Q4_NEVER, "학교급", {"고등학교": 0.8, "초등학교": 0.65,
                                     "중학교": 0.5}, True),
    ("D8", "Q4", Q4_NEVER, "경제수준", {"상": 0.7, "중": 0.6, "하": 0.4}, True),
    # Q5: 초·고가 높고 중이 낮은 비단조 — 두 쌍으로 판정한다.
    ("D9", "Q5", Q5_VERY, "학교급", {"초등학교": 0.3, "중학교": 0.2, "고등학교": 0.28}, True),
    ("D10", "Q4", Q4_NEVER, "고교유형", {"특성화계고": 0.8, "일반계고": 0.65}, True),
]


def _rule_row(report: dict, rule_id: str) -> dict:
    return next(r for r in report["규칙"] if r["id"] == rule_id)


@pytest.mark.parametrize("rule_id,qid,option,dim,shares,expected", RULE_CASES)
def test_direction_rule_matches_expected_order(rule_id, qid, option, dim,
                                               shares, expected):
    df = _shares_df(dim, qid, option, Q1_OTHER if qid != "Q4" else Q4_SOMETIMES,
                    shares)
    report = youth_direction_report(df, QUESTIONS)
    row = _rule_row(report, rule_id)
    assert row["상태"] == "판정"
    assert row["일치"] is expected


@pytest.mark.parametrize("rule_id,qid,option,dim,shares", [
    ("D1", "Q1", Q1_VERY, "학업성적", {"상": 0.4, "중": 0.6, "하": 0.8}),
    ("D4", "Q1", Q1_VERY, "학교급", {"초등학교": 0.5, "중학교": 0.6, "고등학교": 0.7}),
    ("D9", "Q5", Q5_VERY, "학교급", {"초등학교": 0.2, "중학교": 0.3, "고등학교": 0.1}),
    ("D10", "Q4", Q4_NEVER, "고교유형", {"특성화계고": 0.5, "일반계고": 0.8}),
])
def test_direction_rule_flags_reversed_order(rule_id, qid, option, dim, shares):
    df = _shares_df(dim, qid, option, Q1_OTHER if qid != "Q4" else Q4_SOMETIMES,
                    shares)
    report = youth_direction_report(df, QUESTIONS)
    assert _rule_row(report, rule_id)["일치"] is False


def test_q5_is_not_judged_as_monotonic():
    """D9는 '초>중>고' 단조가 아니라 '초>중, 고>중' 두 쌍만 본다."""
    rule = next(r for r in YOUTH_DIRECTION_RULES if r["id"] == "D9")
    assert rule["pairs"] == (("초등학교", "중학교"), ("고등학교", "중학교"))
    # 중이 가장 낮고 초>고인 데이터도 D9는 일치다(단조였다면 불일치).
    df = _shares_df("학교급", "Q5", Q5_VERY, "그런 편이다",
                    {"초등학교": 0.35, "중학교": 0.2, "고등학교": 0.3})
    report = youth_direction_report(df, QUESTIONS)
    assert _rule_row(report, "D9")["일치"] is True


def test_rules_are_ten_and_ids_unique():
    assert len(YOUTH_DIRECTION_RULES) == 10
    ids = [r["id"] for r in YOUTH_DIRECTION_RULES]
    assert ids == [f"D{i}" for i in range(1, 11)]


def test_low_sample_group_is_not_judged_but_reported():
    """비교 구분이 표본에 없으면 판정하지 않는다 (상태 '확인 불가')."""
    df = _shares_df("가족유형", "Q1", Q1_VERY, Q1_OTHER, {"양부모": 0.7})
    report = youth_direction_report(df, QUESTIONS)
    row = _rule_row(report, "D3")
    assert row["일치"] is None
    assert row["상태"] == "확인 불가"
    assert "한부모" in row["관측"] and row["관측"]["한부모"]["표본"] == 0


def test_personal_rules_are_measure_only():
    rows = (
        [{f"프로필_학교급": "중학교", "Q1": Q1_VERY, "Q2": Q1_VERY,
          "Q4": Q4_OFTEN}] * 3
        + [{"프로필_학교급": "중학교", "Q1": Q1_VERY, "Q2": Q1_OTHER,
            "Q4": Q4_NEVER}] * 7
        + [{"프로필_학교급": "중학교", "Q1": Q1_OTHER, "Q2": Q1_OTHER,
            "Q4": Q4_NEVER}] * 3
    )
    report = youth_direction_report(pd.DataFrame(rows), QUESTIONS)
    p1, p2 = report["P1"], report["P2"]
    # Q4 빈도 높은 집단의 Q1 '매우' 비율(100%)이 '한 번도 없음'(70%)보다 높다
    # → 규칙이 기대한 방향(낮다)과 반대다.
    assert p1["일치"] is False
    assert "계측" in p1["상태"] and "판정선 제외" in p1["상태"]
    # Q1·Q2 '매우'가 한 사람에서 함께 나타나 독립 기대보다 높다.
    assert p2["일치"] is True
    assert "판정선 제외" in p2["상태"]
    assert "판정 수" in report and report["판정 수"] >= 0


def test_adult_questions_return_none():
    df = pd.DataFrame([{"프로필_성별": "남성", "Q1": "찬성"}])
    assert youth_direction_report(df, ADULT_QUESTIONS) is None


def test_empty_dataframe_reports_no_verdict():
    df = pd.DataFrame(columns=["프로필_학교급", "Q1"])
    report = youth_direction_report(df, QUESTIONS)
    assert report["n"] == 0
    assert report["판정 수"] == 0
    assert format_youth_direction(report).startswith("청소년 방향 진단")


def test_report_does_not_modify_answers():
    df = _shares_df("학업성적", "Q1", Q1_VERY, Q1_OTHER,
                    {"상": 0.8, "중": 0.6, "하": 0.4})
    before = df.copy(deep=True)
    youth_direction_report(df, QUESTIONS)
    assert df.equals(before)


def test_option_resolution_uses_question_text():
    """보기 문구가 조금 달라도 표식('매우')으로 해석한다."""
    assert resolve_option(QUESTIONS[0], "매우") == Q1_VERY
    assert resolve_option(QUESTIONS[3], "한 번도 없음") == Q4_NEVER
    assert resolve_option({"options": ["찬성", "반대"]}, "매우") is None


def test_format_handles_none():
    assert "없어" in format_youth_direction(None) or "계산" in format_youth_direction(None)

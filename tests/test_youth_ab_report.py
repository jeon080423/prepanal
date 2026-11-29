"""청소년 A/B 리포트 도구 계약 테스트 (이슈 #32).

대상: benchmarks/youth_ab_report.py
- §5.5 선택 규칙의 기준값이 설계와 같은가 (사후 조정 방지)
- §5.4 지표(T·M·SD_top·부정 합·퇴화)가 정의대로 계산되는가
- 안전선·효과선·분화선·질서선 판정과 선택(동률·전부 실패)이 규칙대로인가
- 산출물 시트 4개와 md가 만들어지는가
- 입력 검증(off 필수·모르는 조·메타 라벨 불일치)

테스트 수치는 전부 **가짜**다 — 실제 조사 수치는 저장소에 넣지 않는다.
"""

from __future__ import annotations

import csv
import importlib.util
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "benchmarks" / "youth_ab_report.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("youth_ab_report", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ab = _load_module()

# 4점 문항 3개 + 5점 문항 1개 (실제 5문항 대신 축약한 테스트 픽스처).
# 보기 순서는 실제 청소년 설문지와 같다 — 부정 2보기가 앞, 긍정으로 올라간다.
Q4_OPTS = ["전혀 그렇지 않다", "그렇지 않은 편이다", "그런 편이다", "매우 그렇다"]
Q5_OPTS = ["한 번도 없음", "가끔", "자주", "늘", "매일"]
QUESTIONS = [
    {"id": "Q1", "type": "single", "options": Q4_OPTS},
    {"id": "Q2", "type": "single", "options": Q4_OPTS},
    {"id": "Q3", "type": "single", "options": Q4_OPTS},
    {"id": "Q4", "type": "single", "options": Q5_OPTS},
]

PROFILE = {"성별": "남학생", "학교급": "중학교", "가족유형": "양부모",
           "학업성적": "중", "경제수준": "중"}


def _row(q1, q2, q3, q4=None, **profile):
    row = {f"프로필_{k}": v for k, v in {**PROFILE, **profile}.items()}
    row.update({"Q1": q1, "Q2": q2, "Q3": q3,
                "Q4": q4 if q4 is not None else Q5_OPTS[0]})
    return row


def _write_csv(path: Path, rows: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return path


# ---------------------------------------------------------------------------
# 사전 등록 기준값 (§5.5) — 설계와 같아야 한다
# ---------------------------------------------------------------------------
def test_preregistered_thresholds_match_design():
    assert ab.SAFE_MAE_DELTA_MAX == 10.0
    assert ab.NEG_SUM_DELTA_MAX == 8.0
    assert ab.MIN_OPTION_USE_PCT == 2.0
    assert ab.MAX_OPTION_CONCENTRATION_PCT == 80.0
    assert ab.EFFECT_TOP_DELTA_MIN == 8.0
    assert ab.AMBIGUOUS_TIE_PCT == 5.0
    assert ab.ORDER_RULE_IDS == ("D4", "D5", "D6")
    assert ab.ORDER_MIN_HITS == 2


def test_arm_order_and_defaults():
    assert ab.ARMS_ORDER == ("off", "A", "B", "C")
    assert ab.INTERVENTION_ORDER == ("A", "B", "C")
    assert ab.DEFAULT_SAFE_QUESTIONS == "Q4,Q5"
    assert ab.DEFAULT_NEG_QUESTIONS == "Q1,Q2"


# ---------------------------------------------------------------------------
# 입력 검증
# ---------------------------------------------------------------------------
def test_parse_arm_args_requires_off():
    with pytest.raises(ValueError):
        ab.parse_arm_args(["A=a.csv", "B=b.csv"])


def test_parse_arm_args_rejects_unknown_and_duplicate():
    with pytest.raises(ValueError):
        ab.parse_arm_args(["off=a.csv", "X=b.csv"])
    with pytest.raises(ValueError):
        ab.parse_arm_args(["off=a.csv", "off=b.csv"])
    with pytest.raises(ValueError):
        ab.parse_arm_args(["offa.csv"])


def test_parse_arm_args_ok():
    arms = ab.parse_arm_args(["off=a.csv", "A=b.csv", "C=c.csv"])
    assert set(arms) == {"off", "A", "C"}


# ---------------------------------------------------------------------------
# §5.4 지표
# ---------------------------------------------------------------------------
def test_four_point_detection():
    assert ab.four_point_qids(QUESTIONS) == ["Q1", "Q2", "Q3"]


def test_arm_metrics_top_mid_and_spread():
    rows = [
        _row(Q4_OPTS[3], Q4_OPTS[3], Q4_OPTS[2]),
        _row(Q4_OPTS[3], Q4_OPTS[3], Q4_OPTS[2]),
        _row(Q4_OPTS[3], Q4_OPTS[1], Q4_OPTS[2]),
        _row(Q4_OPTS[3], Q4_OPTS[1], Q4_OPTS[2]),
    ]
    m = ab.arm_metrics("off", rows, QUESTIONS, None, ["Q4"], ["Q1", "Q2"])
    # 최상위(4번째 보기): Q1 100, Q2 50, Q3 0 → 평균 50
    assert m["T"] == pytest.approx(50.0)
    # 중간(3번째 보기): Q1 0, Q2 0, Q3 100 → 평균 33.3
    assert m["M"] == pytest.approx(100 / 3)
    assert m["SD_top"] == pytest.approx(
        ((50 ** 2 + 0 ** 2 + 50 ** 2) / 3) ** 0.5)
    assert m["부정합"]["Q1"] == pytest.approx(0.0)
    assert m["부정합"]["Q2"] == pytest.approx(50.0)


def test_arm_metrics_negative_tail_and_degeneracy():
    rows = [_row(Q4_OPTS[0], Q4_OPTS[0], Q4_OPTS[3]),
            _row(Q4_OPTS[0], Q4_OPTS[0], Q4_OPTS[3])]
    m = ab.arm_metrics("A", rows, QUESTIONS, None, ["Q4"], ["Q1"])
    # 부정 2보기(1·2번째) 합 — Q1 전원 '전혀'이므로 100%
    assert m["부정합"]["Q1"] == pytest.approx(100.0)
    assert m["최소 사용률"] == pytest.approx(0.0)     # 쓰지 않은 보기가 있다
    assert m["최대 집중"] == pytest.approx(100.0)


def test_arm_metrics_mae_against_targets():
    targets = {"questions": {"Q4": {"overall": {
        "한 번도 없음": 50.0, "가끔": 50.0, "자주": 0.0, "늘": 0.0, "매일": 0.0}}}}
    rows = [_row(Q4_OPTS[0], Q4_OPTS[0], Q4_OPTS[0], Q5_OPTS[0]),
            _row(Q4_OPTS[0], Q4_OPTS[0], Q4_OPTS[0], Q5_OPTS[0])]
    m = ab.arm_metrics("off", rows, QUESTIONS, targets, ["Q4"], ["Q1"])
    # 생성 Q4: '한 번도 없음' 100% → |100-50| + |0-50| ... / 보기 5개
    assert m["MAE_safe"]["Q4"] == pytest.approx((50 + 50) / 5)


# ---------------------------------------------------------------------------
# §5.5 판정·선택
# ---------------------------------------------------------------------------
def _metrics(name, *, T, M, SD, neg1=10.0, neg2=10.0, min_use=10.0,
             max_share=40.0, mae_q4=5.0, mae_q5=5.0, direction=None):
    return {
        "조": name, "행 수": 60, "T": T, "M": M, "SD_top": SD,
        "부정합": {"Q1": neg1, "Q2": neg2},
        "최소 사용률": min_use, "최대 집중": max_share,
        "MAE_safe": {"Q4": mae_q4, "Q5": mae_q5},
        "방향 by id": direction or {},
    }


def _direction(true_ids):
    """지정한 규칙만 일치/불일치를 정하고 나머지는 '판정 불가'(None)로 둔다."""
    return {rule_id: {"일치": (True if rule_id in true_ids else None)}
            for rule_id in ab.ORDER_RULE_IDS}


def test_judge_passes_all_lines():
    off = _metrics("off", T=20.0, M=50.0, SD=2.0)
    arm = _metrics("A", T=40.0, M=40.0, SD=4.0, direction=_direction(
        {"D4", "D5"}))
    j = ab.judge_arm(arm, off, ["Q4", "Q5"], ["Q1", "Q2"])
    assert j["안전선"] is True and j["자격"] is True
    assert j["효과선"] is True
    assert j["분화선"] is True
    assert j["질서선"] is True


def test_judge_fails_safety_when_mae_worsens():
    off = _metrics("off", T=20.0, M=50.0, SD=2.0, mae_q4=5.0)
    arm = _metrics("A", T=40.0, M=40.0, SD=4.0, mae_q4=16.0,
                   direction=_direction({"D4", "D5"}))
    j = ab.judge_arm(arm, off, ["Q4", "Q5"], ["Q1", "Q2"])
    assert j["안전선 a"] is False
    assert j["안전선"] is False
    assert j["자격"] is False


def test_judge_fails_safety_when_negative_tail_grows():
    off = _metrics("off", T=20.0, M=50.0, SD=2.0, neg1=5.0)
    arm = _metrics("A", T=40.0, M=40.0, SD=4.0, neg1=14.0,
                   direction=_direction({"D4", "D5"}))
    j = ab.judge_arm(arm, off, ["Q4", "Q5"], ["Q1", "Q2"])
    assert j["안전선 b"] is False


def test_judge_fails_degeneracy():
    off = _metrics("off", T=20.0, M=50.0, SD=2.0)
    arm = _metrics("A", T=40.0, M=40.0, SD=4.0, min_use=1.0,
                   direction=_direction({"D4", "D5"}))
    j = ab.judge_arm(arm, off, ["Q4", "Q5"], ["Q1", "Q2"])
    assert j["안전선 c"] is False


def test_judge_order_line_needs_two_and_no_reversal():
    off = _metrics("off", T=20.0, M=50.0, SD=2.0)
    one = _metrics("A", T=40.0, M=40.0, SD=4.0, direction=_direction({"D4"}))
    assert ab.judge_arm(one, off, ["Q4", "Q5"], ["Q1", "Q2"])["질서선"] is False
    reversed_ = _metrics("B", T=40.0, M=40.0, SD=4.0,
                         direction={"D4": {"일치": True}, "D5": {"일치": True},
                                    "D6": {"일치": False}})
    assert ab.judge_arm(reversed_, off, ["Q4", "Q5"],
                        ["Q1", "Q2"])["질서선"] is False


def test_select_picks_largest_effect_among_eligible():
    off = _metrics("off", T=20.0, M=50.0, SD=2.0)
    arms = [
        _metrics("A", T=30.0, M=45.0, SD=3.0, direction=_direction({"D4", "D5"})),
        _metrics("B", T=45.0, M=40.0, SD=5.0, direction=_direction({"D4", "D5"})),
    ]
    judgements = [ab.judge_arm(a, off, ["Q4", "Q5"], ["Q1", "Q2"])
                  for a in arms]
    decision = ab.select(judgements)
    assert decision["선택"] == "B"
    assert decision["애매"] is False


def test_select_marks_ambiguous_tie():
    off = _metrics("off", T=20.0, M=50.0, SD=2.0)
    arms = [
        _metrics("A", T=40.0, M=40.0, SD=4.0, direction=_direction({"D4", "D5"})),
        _metrics("C", T=42.0, M=40.0, SD=4.0, direction=_direction({"D4", "D5"})),
    ]
    judgements = [ab.judge_arm(a, off, ["Q4", "Q5"], ["Q1", "Q2"])
                  for a in arms]
    decision = ab.select(judgements)
    assert decision["애매"] is True
    assert set(decision["재실행"]) == {"A", "C"}
    # 반복 전 잠정값은 개입이 작은 A
    assert decision["선택"] == "A"


def test_select_returns_none_when_all_fail():
    off = _metrics("off", T=20.0, M=50.0, SD=2.0)
    arms = [_metrics("A", T=40.0, M=40.0, SD=4.0, min_use=0.5,
                     direction=_direction({"D4", "D5"}))]
    judgements = [ab.judge_arm(a, off, ["Q4", "Q5"], ["Q1", "Q2"])
                  for a in arms]
    decision = ab.select(judgements)
    assert decision["선택"] is None
    assert "300명 실행을 하지 않고" in decision["사유"]


def test_safety_unjudged_does_not_fail_arm():
    """기준값이 없으면 안전선 (a)는 '판정 불가'지만 탈락 사유는 아니다."""
    off = _metrics("off", T=20.0, M=50.0, SD=2.0, mae_q4=None, mae_q5=None)
    arm = _metrics("A", T=40.0, M=40.0, SD=4.0, mae_q4=None, mae_q5=None,
                   direction=_direction({"D4", "D5"}))
    j = ab.judge_arm(arm, off, ["Q4", "Q5"], ["Q1", "Q2"])
    assert j["안전선 a"] is None
    assert j["안전선"] is True


# ---------------------------------------------------------------------------
# 리포트 산출
# ---------------------------------------------------------------------------
def _build_small_case(tmp_path: Path):
    files = {}
    rows_off = [_row(Q4_OPTS[0], Q4_OPTS[0], Q4_OPTS[0]) for _ in range(4)]
    rows_a = [_row(Q4_OPTS[0], Q4_OPTS[0], Q4_OPTS[0]) for _ in range(2)] + \
             [_row(Q4_OPTS[3], Q4_OPTS[3], Q4_OPTS[2]) for _ in range(2)]
    files["off"] = _write_csv(tmp_path / "off.csv", rows_off)
    files["A"] = _write_csv(tmp_path / "A.csv", rows_a)
    return files


def test_build_report_and_outputs(tmp_path):
    files = _build_small_case(tmp_path)
    questions_path = tmp_path / "questions.json"
    questions_path.write_text(json.dumps(QUESTIONS, ensure_ascii=False),
                              encoding="utf-8")
    questions = ab.load_questions(questions_path)
    report = ab.build_report(files, questions, None, ["Q4"], ["Q1", "Q2"], {},
                             label="t")
    assert set(report["지표"]) == {"off", "A"}
    assert report["결정"]["선택"] in (None, "A")
    md = ab.write_markdown(report, tmp_path / "out" / "r.md")
    xlsx = ab.write_xlsx(report, tmp_path / "out" / "r.xlsx")
    assert md.exists() and "선택 결론" in md.read_text(encoding="utf-8")
    import openpyxl
    wb = openpyxl.load_workbook(xlsx)
    assert wb.sheetnames == ["조 요약", "문항별", "분화", "원자료 검사"]


def test_meta_label_mismatch_is_warned(tmp_path):
    files = _build_small_case(tmp_path)
    meta_path = tmp_path / "A-meta.md"
    meta_path.write_text("- 청소년 프롬프트 변형: B · 척도 앵커·톤 보정\n",
                         encoding="utf-8")
    metas = ab.parse_meta_args([f"A={meta_path}"])
    assert metas["A"].startswith("B")
    report = ab.build_report(files, QUESTIONS, None, ["Q4"], ["Q1", "Q2"],
                             metas, label="t")
    assert any("라벨링" in w for w in report["경고"])

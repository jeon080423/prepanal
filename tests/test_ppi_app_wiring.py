"""PPI 하이브리드 보정 UI 배선 테스트 (2단계 — 피주임).

대상: `core/__init__.py`의 공개 API 등록, `app.py`의 5단계 PPI 섹션.

여기서 고정하는 계약:

    ① core 패키지에서 PPI 함수를 바로 import할 수 있다(app.py가 그렇게 쓴다).
    ② 보정 대상은 '1인 1보기' 분포가 되는 단일선택·척도 문항뿐이다 —
       다중선택·주관식·응답이 전부 무응답인 문항은 빠진다.
    ③ 합성 분포는 무응답을 빼고 건수로 만든다(파일럿과 같은 축).
    ④ 보정 묶음은 화면이 그대로 그릴 수 있는 표(보기·합성·파일럿·보정항·
       보정 후·95% CI·유효 n)와 적용선 판정을 함께 돌려준다.
    ⑤ 파일럿 입력이 깨지면 조용히 넘기지 않고 ValueError로 알린다.
    ⑥ λ=0이면 보정하지 않는다(보정 후 = 합성).
    ⑦ 적용선은 전체 마진과 교차 분석을 분리하고, 교차표에는 마진 보정을
       물려주지 않는다(flags.apply_ipf_crosstab == False).
    ⑧ 5단계가 실제로 이 섹션을 부르고, 섹션에 취약도·표·적용선 세 부분이 있다.
    ⑨ 결과 캐시는 프로젝트와 합성 분포에 묶인다 — 프로젝트를 옮겨도 같은 id의
       옛 보정 수치가 보이면 안 된다.
"""

import pandas as pd
import pytest

import app
from core import (assess_application_scope, estimate_table,
                  format_estimate_summary, format_scope_advice,
                  parse_distribution, pilot_allocation, ppi_estimate,
                  score_question_vulnerability)

QUESTIONS = [
    {"id": "Q1", "type": "single", "text": "이용 플랫폼",
     "options": ["쿠팡", "네이버쇼핑", "G마켓"]},
    {"id": "Q2", "type": "multi", "text": "선택 이유", "options": ["가격", "배송"]},
    {"id": "Q3", "type": "likert", "text": "만족도", "options": []},
    {"id": "Q4", "type": "single", "text": "빈 문항", "options": ["예", "아니오"]},
    {"id": "Q5", "type": "open", "text": "의견"},
]

PILOT_CSV = "보기,건수\n쿠팡,18\n네이버쇼핑,12\nG마켓,10"


def make_df(n: int = 60) -> pd.DataFrame:
    """Q1·Q3 응답이 있는 결과 DataFrame. Q4는 전부 무응답."""
    rows = []
    for i in range(n):
        rows.append({
            "프로필_연령대": ["20대", "30대", "40대"][i % 3],
            "프로필_성별": ["남성", "여성"][i % 2],
            "Q1": ["쿠팡", "네이버쇼핑", "쿠팡", "G마켓"][i % 4],
            "Q2": "가격",
            "Q3": ["매우 만족", "만족", "보통"][i % 3],
            "Q4": "",
            "Q5": "좋아요",
        })
    rows[0]["Q1"] = ""      # 무응답 1건 — 분포 분모에서 빠져야 한다
    return pd.DataFrame(rows)


# ① 공개 API ---------------------------------------------------------------
def test_core_exposes_ppi_api():
    from core import PpiDistribution

    assert callable(ppi_estimate)
    assert callable(parse_distribution)
    assert callable(pilot_allocation)
    assert callable(score_question_vulnerability)
    assert callable(assess_application_scope)
    assert callable(estimate_table)
    assert callable(format_estimate_summary)
    assert callable(format_scope_advice)
    assert PpiDistribution.__name__ == "Distribution"


# ② 대상 문항 --------------------------------------------------------------
def test_only_single_and_likert_questions_are_eligible():
    ids = [q["id"] for q in app._ppi_eligible_questions(QUESTIONS, make_df())]
    # Q2(다중선택)·Q4(전부 무응답)·Q5(주관식)는 빠지고 Q1·Q3만 남는다.
    assert ids == ["Q1", "Q3"]


def test_missing_result_column_is_not_eligible():
    df = make_df().drop(columns=["Q1"])
    ids = [q["id"] for q in app._ppi_eligible_questions(QUESTIONS, df)]
    assert "Q1" not in ids


# ③ 합성 분포 --------------------------------------------------------------
def test_synthetic_distribution_counts_answered_only():
    dist = app._ppi_synthetic_distribution(make_df(), "Q1")
    assert dist == {"쿠팡": 29, "네이버쇼핑": 15, "G마켓": 15}
    assert sum(dist.values()) == len(make_df()) - 1


def test_synthetic_distribution_empty_when_all_missing():
    assert app._ppi_synthetic_distribution(make_df(), "Q4") == {}


# ④ 보정 묶음 --------------------------------------------------------------
def test_estimate_bundle_table_columns_and_corrected_shares():
    df = make_df()
    question = QUESTIONS[0]
    payload = app._ppi_estimate_for_question(
        question, app._ppi_synthetic_distribution(df, "Q1"), PILOT_CSV,
        cell_sizes=app._ppi_cell_sizes(df, question),
    )
    table = pd.DataFrame(payload["table"])
    assert list(table.columns) == ["보기", "합성", "파일럿", "보정항(%p)",
                                   "보정 후", "95% CI", "유효 n"]
    assert list(table["보기"]) == ["쿠팡", "네이버쇼핑", "G마켓"]
    corrected = payload["estimate"]["corrected"]
    assert sum(corrected.values()) == pytest.approx(1.0)
    # λ=1·짝 없음: 보정 후 = 파일럿(정확도만 보정, 정밀도 이득 없음)
    for option, share in corrected.items():
        assert share == pytest.approx(
            payload["estimate"]["human_only"][option], abs=1e-9)
    assert payload["estimate"]["summary"]["mode"] == "bias_only"
    # 파일럿 40명이면 유효 표본은 파일럿 n을 넘지 않는다(짝 자료 없음).
    assert payload["estimate"]["summary"]["n_eff"] <= 40 + 1e-9


def test_estimate_bundle_keeps_question_id_and_scope():
    df = make_df()
    question = QUESTIONS[0]
    payload = app._ppi_estimate_for_question(
        question, app._ppi_synthetic_distribution(df, "Q1"), PILOT_CSV)
    assert payload["question_id"] == "Q1"
    scope = payload["scope"]
    assert scope["flags"]["apply_ipf_crosstab"] is False
    assert scope["flags"]["ipf_scope"] == "margin_only"
    assert scope["crosstab"]["level"] == "unknown"   # 셀 크기를 안 줬다


# ⑤ 실패는 알린다 ----------------------------------------------------------
@pytest.mark.parametrize("bad", ["", "보기,건수\n쿠팡,abc", "보기,건수\n쿠팡,0"])
def test_broken_pilot_input_raises_value_error(bad):
    with pytest.raises(ValueError):
        app._ppi_estimate_for_question(
            QUESTIONS[0], {"쿠팡": 10, "G마켓": 20}, bad)


def test_ratio_input_without_n_is_rejected():
    with pytest.raises(ValueError):
        app._ppi_estimate_for_question(
            QUESTIONS[0], {"쿠팡": 10, "G마켓": 20}, "보기,비율(%)\n쿠팡,60\nG마켓,40")


def test_ratio_input_with_n_works():
    payload = app._ppi_estimate_for_question(
        QUESTIONS[0], {"쿠팡": 10, "G마켓": 20},
        "보기,비율(%)\n쿠팡,60\nG마켓,40", n_human=80)
    assert payload["estimate"]["n_human"] == pytest.approx(80)


# ⑥ 보정 강도 --------------------------------------------------------------
def test_lambda_zero_keeps_synthetic_distribution():
    payload = app._ppi_estimate_for_question(
        QUESTIONS[0], {"쿠팡": 10, "G마켓": 20}, PILOT_CSV, lam=0.0)
    corrected = payload["estimate"]["corrected"]
    assert corrected["쿠팡"] == pytest.approx(10 / 30)
    assert corrected["G마켓"] == pytest.approx(20 / 30)


# ⑦ 적용선 분리 ------------------------------------------------------------
def test_small_cells_block_crosstab_but_not_necessarily_margin():
    df = make_df()
    question = QUESTIONS[0]
    cells = app._ppi_cell_sizes(df, question)
    assert cells and set(cells) <= {"프로필_연령대", "프로필_성별"}
    flat = [n for groups in cells.values() for row in groups.values()
            for n in row.values()]
    assert all(isinstance(n, int) for n in flat)
    payload = app._ppi_estimate_for_question(
        question, app._ppi_synthetic_distribution(df, "Q1"), PILOT_CSV,
        cell_sizes=cells)
    scope = payload["scope"]
    # 셀이 15명 미만인 표에서 교차표 값은 감춘다(원자료 기준 표시).
    if min(flat) < 15:
        assert scope["crosstab"]["level"] == "blocked"
        assert scope["flags"]["crosstab_report"] == "suppress_cells"
    # 어떤 경우에도 교차표에 마진 보정을 물려주지 않는다.
    assert scope["flags"]["apply_ipf_crosstab"] is False


def test_vulnerability_and_allocation_are_wired():
    df = make_df()
    eligible = app._ppi_eligible_questions(QUESTIONS, df)
    dists = {q["id"]: app._ppi_synthetic_distribution(df, q["id"]) for q in eligible}
    plan = pilot_allocation(eligible, distributions=dists, total_n=40)
    assert set(plan["allocation"]) == {"Q1", "Q3"}
    assert sum(plan["allocation"].values()) == 40
    diag = score_question_vulnerability(eligible[1], dists["Q3"])
    assert 0.0 <= diag["score"] <= 100.0
    assert diag["level"]


# ⑧ 화면 배선 (소스 가드) ---------------------------------------------------
def test_step5_renders_ppi_section():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "app.py").read_text(
        encoding="utf-8")
    step5_body = src.split("def step5():", 1)[1].split(
        "def _render_workflow_guide", 1)[0]
    assert "_render_ppi_calibration(" in step5_body
    section = src.split("def _render_ppi_calibration(", 1)[1]
    assert "① 문항별 LLM 취약도 진단 · 파일럿 배분 권고" in section
    assert "② 인간 파일럿 분포로 보정 계산" in section
    assert "③ 적용선 판정 — 전체 마진과 교차 분석을 분리합니다" in section
    assert "st.file_uploader(" in section
    assert "st.text_area(" in section
    assert "st.dataframe(" in section
    # 보고서 생성 구역(다른 작업이 만지는 파일)은 건드리지 않는다.
    assert "report_generator" not in src


# ⑨ 결과 캐시 키 -----------------------------------------------------------
def test_result_key_is_scoped_to_project_and_distribution():
    synth = {"쿠팡": 10, "G마켓": 20}
    key = app._ppi_result_key("proj-a", "Q1", synth)
    assert key == app._ppi_result_key("proj-a", "Q1", {"G마켓": 20, "쿠팡": 10})
    assert key.startswith("proj-a|Q1|")
    # 프로젝트가 다르면 다른 키 — 다른 프로젝트의 보정 수치가 보이면 안 된다.
    assert key != app._ppi_result_key("proj-b", "Q1", synth)
    # 같은 프로젝트라도 문항이 다르거나 합성 분포가 바뀌면 옛 결과는 무효다.
    assert key != app._ppi_result_key("proj-a", "Q2", synth)
    assert key != app._ppi_result_key("proj-a", "Q1", {"쿠팡": 11, "G마켓": 20})
    assert app._ppi_result_key(None, "Q1", synth).startswith("-|Q1|")


def test_step5_passes_project_id_to_ppi_section():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "app.py").read_text(
        encoding="utf-8")
    step5_body = src.split("def step5():", 1)[1].split(
        "def _render_workflow_guide", 1)[0]
    assert 'project_id=store.get("project_id")' in step5_body

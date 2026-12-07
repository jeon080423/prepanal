"""PPI 보정 결과 영구 저장·복원 테스트 (3단계 — 피주임, 이슈 신규).

배경: 5단계 PPI 하이브리드 보정 결과가 `st.session_state`에만 있어
새로고침·재접속·프로젝트 재선택 뒤 5단계 표와 결과 보고서 `[부록]`이
사라졌다. 이번 변경은 보정 결과를 프로젝트 저장 경로(PROJECT_STATE_KEYS)에
실어 다음 세션에서 자동 복원한다.

여기서 고정하는 계약:

    ① "ppi_results"가 프로젝트 저장 키 목록에 있다.
    ② 파일 저장소·Sheets 저장소 모두 보정 결과를 왕복 보존한다.
    ③ 저장 직렬화에서 무한대·NaN은 None으로 바뀐다(시트 문자열 안전).
    ④ 프로젝트를 다시 열면(`_load_project_to_store`) 5단계 결과가 복원된다.
       저장된 결과가 없는 프로젝트는 빈 dict로 복원된다(다른 프로젝트의
       보정 수치가 남지 않는다).
    ⑤ 계산 직후 저장을 시도하고, 결과를 저장했는지 화면에 알린다.
    ⑥ 설문지를 새로 올리면 옛 보정 결과를 버린다(합성 분포가 바뀐다).
"""

import json

import pytest

import app
from core.projects import PROJECT_STATE_KEYS, ProjectStore
from core.sheets_projects import SheetsProjectStore
from tests.test_save_durability import FakeWorksheet, _store_with

QUESTIONS = [
    {"id": "Q1", "type": "single", "text": "이용 플랫폼",
     "options": ["쿠팡", "네이버쇼핑", "G마켓"]},
]
PILOT_CSV = "보기,건수\n쿠팡,18\n네이버쇼핑,12\nG마켓,10"


def _payload():
    """5단계 계산 1건과 같은 묶음(저장 가능 형태로 정리한 것)."""
    payload = app._ppi_estimate_for_question(
        QUESTIONS[0], {"쿠팡": 20, "네이버쇼핑": 15, "G마켓": 15}, PILOT_CSV)
    payload = app._ppi_jsonable(payload)
    payload["source_name"] = "붙여넣은 표"
    payload["label"] = "Q1. 이용 플랫폼"
    return payload


def _key(payload, project_id="p1"):
    return app._ppi_result_key(project_id, payload["question_id"],
                               {"쿠팡": 20, "네이버쇼핑": 15, "G마켓": 15})


# ① 저장 키 -----------------------------------------------------------------
def test_ppi_results_is_a_project_state_key():
    assert "ppi_results" in PROJECT_STATE_KEYS


# ② 저장소 왕복 -------------------------------------------------------------
def test_file_store_roundtrip_keeps_ppi_results(tmp_path):
    store = ProjectStore(tmp_path)
    pid = store.create_project("PPI 저장")
    payload = _payload()
    store.save_project(pid, {"questions": QUESTIONS,
                             "ppi_results": {_key(payload): payload}})

    loaded = store.load_project(pid)
    got = loaded["ppi_results"][_key(payload)]
    assert got["question_id"] == "Q1"
    assert got["estimate"]["corrected"] == pytest.approx(
        payload["estimate"]["corrected"])
    assert got["table"] == payload["table"]
    assert got["source_name"] == "붙여넣은 표"
    # 파일에도 순수 JSON으로 들어간다(Infinity 문자열 없음).
    raw = (tmp_path / f"{pid}.json").read_text(encoding="utf-8")
    assert "Infinity" not in raw and "NaN" not in raw


def test_sheets_store_roundtrip_keeps_ppi_results():
    store, _ws = _store_with([["id", "name", "created_at", "updated_at"]])
    payload = _payload()
    state = {"questions": QUESTIONS, "ppi_results": {_key(payload): payload}}
    store.save_project("p1", state)

    loaded = store.load_project("p1")
    got = loaded["ppi_results"][_key(payload)]
    assert got["estimate"]["summary"]["mae_pp"] == pytest.approx(
        payload["estimate"]["summary"]["mae_pp"])
    assert got["estimate"]["rows"][0]["option"] == payload["estimate"]["rows"][0]["option"]


# ③ 직렬화 안전 -------------------------------------------------------------
def test_jsonable_replaces_non_finite_numbers():
    value = {"n_eff": float("inf"), "other": float("nan"),
             "rows": [{"n_eff": float("-inf"), "share": 0.5}], "label": "A"}
    out = app._ppi_jsonable(value)
    assert out["n_eff"] is None
    assert out["other"] is None
    assert out["rows"][0]["n_eff"] is None
    assert out["rows"][0]["share"] == 0.5
    assert out["label"] == "A"
    json.dumps(out, allow_nan=False)      # 예외 없이 직렬화된다


def test_estimate_payload_is_serializable_without_nan():
    payload = _payload()
    json.dumps(payload, allow_nan=False)


# ④ 새 세션 복원 -----------------------------------------------------------
@pytest.fixture
def restore_sandbox(monkeypatch, tmp_path):
    store = ProjectStore(tmp_path)
    monkeypatch.setattr(app, "_project_store", store)
    for key in PROJECT_STATE_KEYS:
        app.store.set(key, None)
    app.store.set("ppi_results", {})
    app.store.set("project_id", None)
    return store


def test_load_project_restores_ppi_results(restore_sandbox):
    payload = _payload()
    pid = restore_sandbox.create_project("복원")
    restore_sandbox.save_project(pid, {
        "questions": QUESTIONS,
        "ppi_results": {_key(payload, pid): payload},
    })

    app._load_project_to_store(pid)

    restored = app.store.get("ppi_results")
    assert _key(payload, pid) in restored
    assert restored[_key(payload, pid)]["estimate"]["summary"]["mode"] == "bias_only"

    # 복원된 결과가 그대로 보고서 묶음으로 넘어간다(부록 입력).
    import pandas as pd
    df = pd.DataFrame({"Q1": ["쿠팡"] * 20 + ["네이버쇼핑"] * 15 + ["G마켓"] * 15})
    report = app._ppi_report_payloads(QUESTIONS, df, pid)
    assert report and report[0]["question"]["id"] == "Q1"
    assert report[0]["synthetic_n"] == 50


def test_load_project_without_ppi_results_clears_them(restore_sandbox):
    app.store.set("ppi_results", {"old|Q9|deadbeef": {"stale": True}})
    pid = restore_sandbox.create_project("옛 프로젝트")
    restore_sandbox.save_project(pid, {"questions": QUESTIONS})

    app._load_project_to_store(pid)

    assert app.store.get("ppi_results") == {}


# ⑤ 계산 직후 저장 ---------------------------------------------------------
def test_persist_reports_session_only_without_project(monkeypatch):
    monkeypatch.setattr(app.store, "get", lambda key, default=None: (
        None if key == "project_id" else default))
    saved, note = app._persist_ppi_results()
    assert saved is False
    assert "이번 세션" in note


def test_persist_triggers_save_and_reports_success(monkeypatch):
    calls = []
    monkeypatch.setattr(app.store, "get", lambda key, default=None: (
        "p1" if key == "project_id" else default))
    monkeypatch.setattr(app, "_autosave_current_project",
                        lambda: calls.append("save"))
    monkeypatch.setattr(app, "_is_current_state_saved", lambda: True)

    saved, note = app._persist_ppi_results()

    assert calls == ["save"]
    assert saved is True and "새 세션" in note


def test_persist_reports_failure_without_raising(monkeypatch):
    def _boom():
        raise RuntimeError("429")

    monkeypatch.setattr(app.store, "get", lambda key, default=None: (
        "p1" if key == "project_id" else default))
    monkeypatch.setattr(app, "_autosave_current_project", _boom)
    monkeypatch.setattr(app, "_is_current_state_saved", lambda: False)

    saved, note = app._persist_ppi_results()

    assert saved is False
    assert "저장하지 못했습니다" in note


# ⑥ 화면 배선 (소스 가드) ---------------------------------------------------
def test_calc_branch_persists_result():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "app.py").read_text(
        encoding="utf-8")
    branch = src.split("if submitted:", 1)[1].split("payload = (st.session_state", 1)[0]
    assert "_persist_ppi_results()" in branch
    assert 'st.session_state["ppi_results"] = _results' in branch
    assert "st.success(_saved_note)" in branch


def test_new_questionnaire_drops_old_ppi_results():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "app.py").read_text(
        encoding="utf-8")
    block = src.split("def _replace_questionnaire", 1)[1].split("def step1", 1)[0]
    assert '"ppi_results"' in block


def test_restored_result_question_is_selected_by_default():
    """새 세션에서 복원된 결과가 기본 선택(Q1) 뒤에 가려지지 않는다."""
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "app.py").read_text(
        encoding="utf-8")
    section = src.split("def _render_ppi_calibration(", 1)[1]
    assert "_default_idx" in section
    assert "index=_default_idx" in section
    assert 'st.session_state.get("ppi_results")' in section

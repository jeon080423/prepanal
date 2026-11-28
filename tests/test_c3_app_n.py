"""C3 워커 D 테스트: n 저장 + 2단계 교차쿼터 표시 데이터 + app.py 로드.

- (a) "n"이 PROJECT_STATE_KEYS에 있음 (4단계 n이 프로젝트 저장·불러오기 경로를 탐).
- (b) _cross_quota_display_data 단위 테스트 — 비중 합계 1, 셀 인원 합계 == 기준 인원.
- (c) app.py가 import 오류 없이 로드됨.
- (d) ProjectStore 저장·불러오기에서 "n"이 유지됨.
"""


def test_n_in_project_state_keys():
    from core.projects import PROJECT_STATE_KEYS

    assert "n" in PROJECT_STATE_KEYS


def test_cross_quota_display_data_sums_n300():
    from app import _cross_quota_display_data

    data = _cross_quota_display_data(300)
    assert data["n"] == 300
    assert len(data["cells"]) == 9
    total_pct = sum(c["비중"] for c in data["cells"])
    assert abs(total_pct - 1.0) < 1e-9
    assert sum(c["인원"] for c in data["cells"]) == 300
    for c in data["cells"]:
        assert c["인원"] >= 0
    # 행·열 합계가 셀 합계와 일치한다.
    for interest, totals in data["row_totals"].items():
        row_cells = [c for c in data["cells"] if c["관심도"] == interest]
        assert abs(sum(c["비중"] for c in row_cells) - totals["비중"]) < 1e-9
        assert sum(c["인원"] for c in row_cells) == totals["인원"]
    for ideology, totals in data["col_totals"].items():
        col_cells = [c for c in data["cells"] if c["성향"] == ideology]
        assert abs(sum(c["비중"] for c in col_cells) - totals["비중"]) < 1e-9
        assert sum(c["인원"] for c in col_cells) == totals["인원"]


def test_cross_quota_display_data_sums_other_n():
    from app import _cross_quota_display_data

    for n_ref in (100, 30, 1000):
        data = _cross_quota_display_data(n_ref)
        assert abs(sum(c["비중"] for c in data["cells"]) - 1.0) < 1e-9
        assert sum(c["인원"] for c in data["cells"]) == n_ref


def test_cross_quota_display_data_rejects_non_positive_n():
    import pytest

    from app import _cross_quota_display_data

    with pytest.raises(ValueError):
        _cross_quota_display_data(0)


def test_app_imports_without_error():
    import app

    assert app is not None
    # 2단계 표시 헬퍼와 4단계 n 저장이 app.py에 있다.
    assert callable(app._cross_quota_display_data)
    assert callable(app._render_cross_quota_table)
    assert callable(app.step2)
    assert callable(app.step5)


def test_project_store_roundtrip_preserves_n(tmp_path):
    from core.projects import ProjectStore

    store = ProjectStore(projects_dir=tmp_path)
    pid = store.create_project("n 저장 테스트")
    store.save_project(pid, {"n": 300, "questions": []})
    loaded = store.load_project(pid)
    assert loaded.get("n") == 300

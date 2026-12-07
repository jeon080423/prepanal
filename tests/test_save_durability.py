"""시트 저장 내구성 — 저장 누락·덮어쓰기 (2026-12-05 서울대공원 60명).

실제 Sheets에 붙지 않는다. gspread 워크시트를 흉내 내는 가짜로
호출 순서·범위를 기록해 계약을 검증한다.

검증하는 계약
1. 저장 순서: 데이터 청크를 먼저 쓰고 updated_at을 맨 마지막에 쓴다.
   (예전: updated_at 먼저 → 중간 실패 시 '방금 저장'처럼 보이는데 내용은 예전)
2. 데이터는 한 번의 update로 쓰고, 이전 청크가 더 길었으면 꼬리도 지운다.
3. 청크가 22개를 넘어도 열 문자 계산이 틀리지 않고, 시트 밖이면 열을 늘린다.
4. base_updated_at보다 시트가 더 최근이면 StaleWriteError — 데이터를 건드리지 않는다.
5. HybridProjectStore는 StaleWriteError를 로컬 폴백으로 숨기지 않는다.
6. app._save_current_project는 base_updated_at을 넘기고, 충돌이면 "conflict".
7. 생성 완료 블록은 저장이 확인된 뒤에야 체크포인트를 지운다.
"""

import ast
import json
from pathlib import Path

import pytest

import core.hybrid_projects as hybrid_mod
from core.hybrid_projects import HybridProjectStore
from core.projects import (PROJECT_STATE_KEYS, ProjectStore, StaleWriteError)
from core.sheets_projects import SheetsProjectStore
from core.store import MemoryStore

APP_PATH = Path(__file__).resolve().parents[1] / "app.py"


# ---------------------------------------------------------------------------
# 가짜 워크시트
# ---------------------------------------------------------------------------
class FakeWorksheet:
    """gspread Worksheet 최소 스텁 — 호출 순서와 범위를 기록한다."""

    def __init__(self, rows: list[list[str]], col_count: int = 26):
        self.rows = [list(r) for r in rows]
        self.calls: list[tuple] = []
        self.col_count = col_count

    # --- 읽기 ---
    def get_all_values(self) -> list[list[str]]:
        width = max((len(r) for r in self.rows), default=0)
        return [r + [""] * (width - len(r)) for r in self.rows]

    def col_values(self, col: int) -> list[str]:
        values = self.get_all_values()
        return [r[col - 1] if col - 1 < len(r) else "" for r in values]

    def row_values(self, row_num: int) -> list[str]:
        return self.get_all_values()[row_num - 1]

    # --- 쓰기 ---
    def update(self, range_name, values, value_input_option=None):
        self.calls.append(("update", range_name, values,
                           value_input_option))
        start, end = range_name.split(":")
        start_col = _letters_to_index("".join(c for c in start if c.isalpha()))
        end_col = _letters_to_index("".join(c for c in end if c.isalpha()))
        row_num = int("".join(c for c in start if c.isdigit()))
        while len(self.rows) < row_num:
            self.rows.append([])
        row = self.rows[row_num - 1]
        while len(row) < end_col:
            row.append("")
        for i, value in enumerate(values[0]):
            col = start_col + i
            if col > end_col:
                break
            row[col - 1] = value

    def update_cell(self, row_num, col, value):
        self.calls.append(("update_cell", row_num, col, value))
        while len(self.rows) < row_num:
            self.rows.append([])
        row = self.rows[row_num - 1]
        while len(row) < col:
            row.append("")
        row[col - 1] = value

    def append_row(self, values):
        self.calls.append(("append_row", list(values)))
        self.rows.append(list(values))

    def add_cols(self, n):
        self.calls.append(("add_cols", n))
        self.col_count += n

    # --- 검증 도우미 ---
    def kinds(self):
        return [c[0] for c in self.calls]


def _letters_to_index(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch) - ord("A") + 1)
    return n


HEADER = ["id", "name", "created_at", "updated_at"]


def _store_with(rows: list[list[str]], col_count: int = 26):
    store = SheetsProjectStore()
    ws = FakeWorksheet(rows, col_count=col_count)
    store._ws = ws
    store._sh = object()
    return store, ws


def _row(pid="p1", updated="2026-12-05 10:04", chunks=None):
    return [pid, "서울대공원", "2026-12-05 09:00", updated] + list(chunks or [])


# ---------------------------------------------------------------------------
# 1~3. 저장 순서·범위
# ---------------------------------------------------------------------------
def test_save_writes_data_before_updated_at():
    old_chunk = json.dumps({"questions": [], "gen_meta": {"old": True}})
    store, ws = _store_with([HEADER, _row(chunks=[old_chunk])])

    store.save_project("p1", {"questions": [{"id": "Q1"}],
                              "gen_meta": {"응답자 수": 60}})

    kinds = ws.kinds()
    # 데이터 청크 update가 먼저, updated_at(D열) update가 마지막 한 번.
    d_writes = [c for c in ws.calls
                if c[0] == "update" and str(c[1]).startswith("D")]
    assert len(d_writes) == 1, ws.calls
    d_index = ws.calls.index(d_writes[0])
    assert all(i < d_index for i, c in enumerate(ws.calls)
               if c[0] == "update" and not str(c[1]).startswith("D"))
    # updated_at은 RAW로 쓴다(시트가 날짜 값으로 바꾸지 않도록).
    assert d_writes[0] == ("update", "D2:D2", [[store.last_saved_at]], "RAW")
    # 데이터는 한 번의 update로 쓴다 (지우기+쓰기 분리 없음)
    assert len([c for c in ws.calls
                if c[0] == "update" and not str(c[1]).startswith("D")]) == 1


def test_save_clears_previous_tail_when_new_state_is_shorter():
    """이전 청크가 더 길었으면 남은 꼬리를 빈 값으로 지운다."""
    long_state = {"questions": [{"id": "Q1", "text": "가" * 90000}]}
    store, ws = _store_with([HEADER, _row()])
    store.save_project("p1", long_state)
    assert len([c for c in ws.rows[1][4:] if c]) >= 2  # 여러 청크

    store.save_project("p1", {"questions": []})
    row = ws.rows[1]
    data_cells = row[4:]
    assert any(c == "" for c in data_cells), "이전 청크 꼬리가 지워져야 한다"
    # 남은 데이터만으로 상태가 복원된다
    restored = "".join(c for c in data_cells if c)
    assert json.loads(restored)["questions"] == []


def test_save_handles_more_than_22_chunks_and_grows_grid():
    """청크가 22개(Z)를 넘으면 열 문자 계산과 시트 열 확장이 맞아야 한다."""
    big_text = "가" * 40000
    state = {"questions": [{"id": f"Q{i}", "text": big_text}
                           for i in range(25)]}  # 1MB 이상 → 23청크 이상
    store, ws = _store_with([HEADER, _row()], col_count=26)
    store.save_project("p1", state)

    data_update = [c for c in ws.calls if c[0] == "update"][0]
    end_letter = "".join(ch for ch in data_update[1].split(":")[1]
                         if ch.isalpha())
    assert _letters_to_index(end_letter) > 26, data_update[1]
    assert ws.col_count >= 4 + len(data_update[2][0])  # 열이 늘어났다
    restored = "".join(c for c in ws.rows[1][4:] if c)
    assert len(json.loads(restored)["questions"]) == 25


# ---------------------------------------------------------------------------
# 4. 덮어쓰기 감지
# ---------------------------------------------------------------------------
def test_stale_write_is_rejected_without_touching_data():
    store, ws = _store_with([HEADER, _row(updated="2026-12-05 10:30")])
    with pytest.raises(StaleWriteError) as exc:
        store.save_project("p1", {"questions": [{"id": "Q1"}]},
                           base_updated_at="2026-12-05 10:04")
    assert "10:30" in str(exc.value)
    # 시트는 그대로 — 데이터 update도, updated_at 변경도 없다
    assert ws.kinds() == ["append_row"] or "update" not in ws.kinds()
    assert ws.rows[1][3] == "2026-12-05 10:30"


def test_same_base_saves_normally():
    store, ws = _store_with([HEADER, _row(updated="2026-12-05 10:04")])
    store.save_project("p1", {"questions": [{"id": "Q1"}]},
                       base_updated_at="2026-12-05 10:04")
    assert "update" in ws.kinds()
    assert ws.rows[1][3] == store.last_saved_at


# ---------------------------------------------------------------------------
# 5. Hybrid — 충돌은 폴백으로 숨기지 않는다
# ---------------------------------------------------------------------------
class StaleSheetsStore:
    """항상 StaleWriteError를 던지는 주 저장소 가짜."""

    def __init__(self):
        self.saved = 0
        self.last_saved_at = None

    def list_projects(self):
        return [{"id": "p1", "name": "서울대공원",
                 "created_at": "2026-12-05 09:00",
                 "updated_at": "2026-12-05 10:30"}]

    def save_project(self, project_id, state, base_updated_at=None):
        self.saved += 1
        raise StaleWriteError("2026-12-05 10:30", base_updated_at or "")

    def load_project(self, project_id):
        return {}

    def get_meta(self, project_id):
        return {}


@pytest.fixture(autouse=True)
def _no_retry_sleep(monkeypatch):
    monkeypatch.setattr(hybrid_mod, "SAVE_RETRY_DELAYS", (0, 0),
                        raising=False)


def test_hybrid_propagates_stale_write_and_skips_local(tmp_path):
    primary = StaleSheetsStore()
    hybrid = HybridProjectStore(primary_factory=lambda: primary,
                                fallback=ProjectStore(tmp_path / "projects"))
    hybrid.list_projects()  # 소유권 확정(primary)
    with pytest.raises(StaleWriteError):
        hybrid.save_project("p1", {"questions": [{"id": "Q1"}]},
                            base_updated_at="2026-12-05 10:04")
    assert primary.saved == 1          # 재시도하지 않는다
    assert hybrid.last_save_degraded is False
    assert hybrid.load_project("p1") == {}   # 로컬 폴백에 쓰지 않았다


# ---------------------------------------------------------------------------
# 6. app._save_current_project — base 전달·충돌 보고
# ---------------------------------------------------------------------------
class _CaptureStore:
    def __init__(self):
        self.calls = []
        self.last_saved_at = None

    def list_projects(self):
        return []

    def save_project(self, project_id, state, base_updated_at=None):
        self.calls.append(base_updated_at)
        raise StaleWriteError("2026-12-05 10:30", base_updated_at or "")

    def load_project(self, project_id):
        return {}

    def get_meta(self, project_id):
        return {}


class _St:
    def __init__(self):
        self.session_state = {}
        self.errors = []
        self.warnings = []

    def error(self, msg):
        self.errors.append(str(msg))

    def warning(self, msg):
        self.warnings.append(str(msg))


_SAVE_FUNCS = ("_now_kst", "_fmt_kst_now", "_state_fingerprint",
               "_current_state_snapshot", "_is_state_effectively_empty",
               "_save_current_project")


def _app_save_sandbox(store, project_store, session_state):
    src = APP_PATH.read_text(encoding="utf-8")
    tree = ast.parse(src)
    names = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in _SAVE_FUNCS:
            names[node.name] = ast.get_source_segment(src, node)
    assert set(names) == set(_SAVE_FUNCS), sorted(names)
    st = _St()
    st.session_state = session_state
    ns = {
        "st": st, "store": store, "_project_store": project_store,
        "PROJECT_STATE_KEYS": PROJECT_STATE_KEYS,
        "datetime": __import__("datetime").datetime,
        "timezone": __import__("datetime").timezone,
        "timedelta": __import__("datetime").timedelta,
        "json": json, "hashlib": __import__("hashlib"), "pd": __import__("pandas"),
        "StaleWriteError": StaleWriteError,
    }
    for name, src_fn in names.items():
        exec(src_fn, ns)  # noqa: S102 — 테스트용 소스 실행
    return ns, st


def test_app_save_passes_base_and_reports_conflict():
    store = MemoryStore()
    store.set("project_id", "p1")
    for key in PROJECT_STATE_KEYS:
        store.set(key, None)
    store.set("questions", [{"id": "Q1", "text": "문항", "type": "single",
                             "options": ["A", "B"]}])
    store.set("provider", "gemini")
    capture = _CaptureStore()
    session = {"_base_updated_at": "2026-12-05 10:04"}
    ns, fake_st = _app_save_sandbox(store, capture, session)

    status = ns["_save_current_project"]()

    assert status == "conflict"
    assert capture.calls == ["2026-12-05 10:04"]
    shown = " ".join(fake_st.errors)
    assert "다른 세션" in shown and "새로고침" in shown
    assert "_last_saved_fp" not in session   # 저장된 것처럼 표시하지 않는다
    assert not session.get("_saved_this_session")


# ---------------------------------------------------------------------------
# 7. 생성 완료 블록 — 저장 확인 뒤에 체크포인트 삭제
# ---------------------------------------------------------------------------
def test_generation_block_deletes_checkpoint_only_after_saved():
    src = APP_PATH.read_text(encoding="utf-8")
    start = src.index("생성 완료 후 프로젝트 자동 저장")
    block = src[start:start + 2500]
    save_at = block.index("_save_current_project()")
    delete_at = block.index("delete_checkpoint")
    assert save_at < delete_at, "저장 확인 전에 체크포인트를 지우면 안 된다"
    # 저장이 확인되지 않았을 때 안내 문구가 있다
    assert "저장되지 않았습니다" in block


# ---------------------------------------------------------------------------
# 8. 목록 조회는 메타 4열만 읽는다 (읽기 할당량·429 방지)
# ---------------------------------------------------------------------------
def test_list_projects_reads_only_meta_columns():
    class RangeWorksheet(FakeWorksheet):
        def __init__(self, rows, col_count=26):
            super().__init__(rows, col_count=col_count)
            self.get_ranges: list[str] = []

        def get(self, range_name):
            self.get_ranges.append(range_name)
            rows = self.get_all_values()
            start, _, end = range_name.partition(":")
            end_digits = "".join(c for c in end if c.isdigit())
            if not end_digits:
                return [r[:4] for r in rows]        # A1:D (끝 행 생략)
            num = int(end_digits)
            return [rows[num - 1][:4]]

    store = SheetsProjectStore()
    ws = RangeWorksheet([HEADER, _row("p1", chunks=["x" * 100])])
    store._ws = ws
    store._sh = object()

    projects = store.list_projects()

    assert projects[0]["id"] == "p1"
    assert ws.get_ranges == ["A1:D"]
    # get_meta도 메타 4열만
    meta = store.get_meta("p1")
    assert meta["updated_at"] == "2026-12-05 10:04"
    assert ws.get_ranges[-1] == "A2:D2"

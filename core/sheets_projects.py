"""Google Sheets 기반 프로젝트 저장소 (core/sheets_projects.py)

Streamlit Cloud의 임시 파일시스템 문제를 해결하기 위해
프로젝트 데이터를 Google Sheets에 저장한다.

설정 (Streamlit Secrets):
- GOOGLE_SERVICE_ACCOUNT: 서비스 계정 JSON (문자열)
- PROJECTS_SHEET_ID: 스프레드시트 ID (없으면 자동 생성 시도)

스프레드시트 구조:
- "projects" 시트: id | name | created_at | updated_at | data_1 | data_2 | ...
  (data는 JSON을 40000자씩 분할 저장 — 셀 50000자 제한 대응)
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime

import pandas as pd

from .projects import _json_safe, StaleWriteError, is_newer_saved_at, parse_saved_at

# 셀 문자 제한 (여유 있게 40000)
CHUNK_SIZE = 40000
HEADER = ["id", "name", "created_at", "updated_at"]


def _get_client():
    """AHPMASTER와 동일한 gcp_service_account secrets로 gspread 클라이언트 생성."""
    import streamlit as st
    from google.oauth2.service_account import Credentials

    if "gcp_service_account" not in st.secrets:
        raise RuntimeError(
            "gcp_service_account이 설정되지 않았습니다. "
            "AHPMASTER와 동일한 서비스 계정을 Streamlit Cloud Secrets에 등록하세요."
        )
    raw_auth = st.secrets.get("gcp_service_account", {})
    # dict(TOML) / JSON 문자열 / Base64 모두 지원 (AHPMASTER survey_manager와 동일)
    if isinstance(raw_auth, dict) or hasattr(raw_auth, "keys"):
        sa_info = dict(raw_auth)
    elif isinstance(raw_auth, str):
        import base64
        import re
        auth_str = raw_auth.strip().strip('"').strip("'")
        try:
            sa_info = json.loads(auth_str)
        except json.JSONDecodeError:
            clean_b64 = re.sub(r"\s+", "", auth_str)
            missing = len(clean_b64) % 4
            if missing:
                clean_b64 += "=" * (4 - missing)
            try:
                decoded = base64.b64decode(clean_b64)
            except Exception:
                decoded = base64.urlsafe_b64decode(clean_b64)
            sa_info = json.loads(decoded.decode("utf-8"))
    else:
        raise RuntimeError("gcp_service_account 형식을 인식할 수 없습니다.")
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    creds = Credentials.from_service_account_info(sa_info, scopes=scopes)
    import gspread
    return gspread.authorize(creds)


def _get_spreadsheet(client):
    """스프레드시트 열기 (없으면 생성)."""
    import streamlit as st
    sheet_id = st.secrets.get("PROJECTS_SHEET_ID", "")
    if sheet_id:
        return client.open_by_key(sheet_id)
    # 자동 생성
    sh = client.create("PrePanel Projects")
    return sh


def _get_worksheet(sh):
    """projects 시트 가져오기 (없으면 생성)."""
    try:
        ws = sh.worksheet("projects")
    except Exception:
        ws = sh.add_worksheet(title="projects", rows=100, cols=20)
        ws.append_row(HEADER)
    return ws


def _split_data(data_str: str) -> list[str]:
    return [data_str[i:i + CHUNK_SIZE]
            for i in range(0, len(data_str), CHUNK_SIZE)]


def _join_data(row: list[str], data_start_col: int) -> str:
    return "".join(cell for cell in row[data_start_col:] if cell)


def _col_letter(n: int) -> str:
    """1-based 열 번호 → 스프레드시트 열 문자 (1=A, 27=AA)."""
    s = ""
    while n > 0:
        n, r = divmod(n - 1, 26)
        s = chr(ord("A") + r) + s
    return s


def _parse_at(value) -> datetime | None:
    """시트의 updated_at 문자열 → datetime (core.projects 공용 구현)."""
    return parse_saved_at(value)


def _is_newer(candidate, base) -> bool:
    """candidate가 base보다 최신인가 — 시각으로 비교(못 읽으면 글자 비교)."""
    return is_newer_saved_at(candidate, base)



CHECKPOINT_HEADER = ["id", "updated_at"]


def _get_checkpoint_worksheet(sh):
    """checkpoints 시트 가져오기 (없으면 생성).

    구조: id | updated_at | data_1 | data_2 | ... (40000자씩 분할 저장).
    프로젝트 전체 상태와 분리된 가벼운 쓰기 경로다.
    """
    try:
        ws = sh.worksheet("checkpoints")
    except Exception:
        ws = sh.add_worksheet(title="checkpoints", rows=100, cols=20)
        ws.append_row(CHECKPOINT_HEADER)
    return ws


class SheetsProjectStore:
    """Google Sheets 기반 프로젝트 저장소.

    FileProjectStore(ProjectStore)와 동일한 인터페이스.
    """

    def __init__(self):
        self._client = None
        self._sh = None
        self._ws = None
        # 마지막으로 시트에 쓴 updated_at (저장소 시각 형식, 서버 UTC).
        # app.py가 다음 저장의 base_updated_at으로 써서 여러 세션의
        # 덮어쓰기를 감지한다.
        self.last_saved_at: str | None = None

    def _ensure(self):
        if self._ws is None:
            self._client = _get_client()
            self._sh = _get_spreadsheet(self._client)
            self._ws = _get_worksheet(self._sh)
        return self._ws

    @staticmethod
    def is_configured() -> bool:
        """Google Sheets 연동 설정 여부 (AHPMASTER와 동일한 gcp_service_account)."""
        try:
            import streamlit as st
            return "gcp_service_account" in st.secrets
        except Exception:
            return False

    @staticmethod
    def setup_guide() -> str:
        return """**Google Sheets 연동 설정 방법:**

AHPMASTER와 동일한 서비스 계정을 사용합니다.

1. AHPMASTER Streamlit Cloud → Settings → Secrets에서
   `gcp_service_account` 값을 복사
2. PrePanel Streamlit Cloud → Settings → Secrets에 붙여넣기
3. 새 Google 스프레드시트를 만들고 서비스 계정 이메일과 공유 (편집자 권한)
4. Secrets에 `PROJECTS_SHEET_ID` 추가 (스프레드시트 URL의 `/d/` 다음 ID 부분)
"""

    def list_projects(self) -> list[dict]:
        ws = self._ensure()
        # get_all_records()는 헤더 중복 시 예외를 던지므로 직접 파싱.
        # A:D(메타 4열)만 읽는다 — 데이터 청크(E열부터: 프로젝트당
        # 수십~수백KB)까지 전부 읽으면 목록 한 번에 수MB를 내려받아
        # Sheets 읽기 할당량(분당)을 금방 소모하고 429로 앱이 로컬 폴백으로
        # 떨어진다 (2026-12-05 서울대공원 저장 시도 중 관측).
        try:
            values = ws.get("A1:D")
        except Exception:
            values = ws.get_all_values()
        if not values:
            return []
        header = values[0]
        # 헤더가 올바르지 않으면 고침
        if header != HEADER:
            ws.update("A1", [HEADER])
            header = HEADER
        idx = {name: i for i, name in enumerate(header)}
        projects = []
        for row in values[1:]:
            pid = row[idx["id"]] if "id" in idx and idx["id"] < len(row) else ""
            if not pid:
                continue
            projects.append({
                "id": pid,
                "name": row[idx["name"]] if "name" in idx and idx["name"] < len(row) else pid,
                "created_at": row[idx["created_at"]] if "created_at" in idx and idx["created_at"] < len(row) else "",
                "updated_at": row[idx["updated_at"]] if "updated_at" in idx and idx["updated_at"] < len(row) else "",
            })
        projects.sort(key=lambda p: p["updated_at"], reverse=True)
        return projects

    def _find_row(self, project_id: str) -> int | None:
        """프로젝트 ID의 행 번호 (1-based). 헤더 제외."""
        ws = self._ensure()
        ids = ws.col_values(1)
        for i, v in enumerate(ids[1:], start=2):
            if v == project_id:
                return i
        return None

    def create_project(self, name: str) -> str:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("프로젝트 이름을 입력해 주세요.")
        if any(
            p["name"].strip().casefold() == clean_name.casefold()
            for p in self.list_projects()
        ):
            raise ValueError("같은 이름의 프로젝트가 있습니다. 다른 이름으로 입력해 주세요.")

        ws = self._ensure()
        project_id = uuid.uuid4().hex[:12]
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        ws.append_row([project_id, clean_name, now, now])
        return project_id

    def _find_row_with_meta(
            self, project_id: str) -> tuple[int | None, list[str]]:
        """프로젝트 행 번호와 그 행의 값(A..끝)을 한 번에 가져온다.

        반환: (행 번호 1-based | None, 그 행 값 목록). 없으면 (None, []).
        _find_row()가 A열만 읽는 것과 달리, 저장 시 기존 데이터 폭을 알아야
        꼬리(이전 청크가 더 길었을 때)를 지울 수 있다.
        """
        ws = self._ensure()
        row_num = self._find_row(project_id)
        if row_num is None:
            return None, []
        return row_num, ws.row_values(row_num)

    def _ensure_grid_width(self, ws, needed_cols: int) -> None:
        """데이터 청크가 들어갈 만큼 열을 늘린다.

        projects 시트는 26열로 시작하므로 청크가 22개를 넘으면(E..Z 초과)
        범위가 시트 밖이 되어 API 오류가 난다. 필요한 만큼 열을 추가한다.
        """
        try:
            current = int(getattr(ws, "col_count", 0) or 0)
        except Exception:
            current = 0
        if current and needed_cols > current:
            ws.add_cols(needed_cols - current)

    def save_project(self, project_id: str, state: dict,
                     base_updated_at: str | None = None) -> None:
        """프로젝트 상태를 시트 행에 저장한다.

        저장 순서를 지킨다: **데이터 청크를 먼저 한 번에 쓰고, updated_at을
        맨 마지막에 쓴다.** 예전 구현은 updated_at을 먼저 올린 뒤 데이터를
        지우고 다시 썼기 때문에, 중간에 실패하면 "저장 시각은 방금인데
        내용은 예전" 상태가 남아 저장된 것처럼 보였다 (2026-12-05 서울대공원
        60명 생성이 저장되지 않았는데 화면에 '저장되었습니다'가 뜬 증상).

        base_updated_at을 주면 시트의 현재 updated_at과 비교해, 더 최근
        저장이 있으면 StaleWriteError를 던져 낡은 세션의 덮어쓰기를 막는다.
        """
        # 직렬화 먼저 — 시트를 건드리기 전에 실패할 수 있는 일은 다 끝낸다.
        serializable = {}
        for k, v in state.items():
            if k == "results_df" and isinstance(v, pd.DataFrame):
                serializable[k] = {"__dataframe__": True,
                                   "records": v.to_dict("records")}
            else:
                serializable[k] = _json_safe(v)
        data_str = json.dumps(serializable, ensure_ascii=False)
        chunks = _split_data(data_str)

        ws = self._ensure()
        row_num, existing_row = self._find_row_with_meta(project_id)
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        if row_num is None:
            # 새로 추가 (updated_at 포함해 한 번에 — append는 한 요청이다).
            self._ensure_grid_width(ws, 4 + max(1, len(chunks)))
            ws.append_row([project_id, "새 프로젝트", now, now] + chunks)
            self.last_saved_at = now
            return

        # 덮어쓰기 충돌 감지: 이 세션이 불러온(또는 저장한) 시각보다 시트가
        # 더 최근이면 다른 세션이 먼저 저장한 것이다 — 데이터를 건드리지 않고
        # 중단한다.
        current_at = existing_row[3] if len(existing_row) > 3 else ""
        if base_updated_at and current_at and _is_newer(current_at,
                                                        base_updated_at):
            raise StaleWriteError(current_at, base_updated_at)

        # 1) 데이터 청크 — 이전 데이터 폭만큼 지우면서 한 번에 쓴다.
        old_width = max(0, len(existing_row) - 4)
        write_width = max(len(chunks), old_width)
        if write_width > 0:
            self._ensure_grid_width(ws, 4 + write_width)
            end_col = _col_letter(4 + write_width)
            values = list(chunks) + [""] * (write_width - len(chunks))
            ws.update(f"E{row_num}:{end_col}{row_num}", [values],
                      value_input_option="RAW")
        # 2) updated_at 마지막 — 데이터가 들어간 뒤에만 저장 시각을 올린다.
        # RAW로 써서 시트가 날짜/시간 값으로 바꾸지 않게 한다(그러면 읽을 때
        # "0:37"처럼 다시 그려져 이 세션의 저장 지점과 글자가 달라진다).
        try:
            ws.update(f"D{row_num}:D{row_num}", [[now]],
                      value_input_option="RAW")
        except TypeError:      # value_input_option을 모르는 구 클라이언트
            ws.update_cell(row_num, 4, now)
        self.last_saved_at = now

    def load_project(self, project_id: str) -> dict:
        ws = self._ensure()
        row_num = self._find_row(project_id)
        if row_num is None:
            return {}
        row = ws.row_values(row_num)
        data_str = _join_data(row, 4)
        if not data_str.strip():
            return {}
        state = json.loads(data_str)
        if isinstance(state.get("results_df"), dict):
            df_info = state["results_df"]
            if df_info.get("__dataframe__"):
                records = df_info.get("records", [])
                state["results_df"] = pd.DataFrame(records) if records else None
        return state

    def get_meta(self, project_id: str) -> dict:
        ws = self._ensure()
        row_num = self._find_row(project_id)
        if row_num is None:
            return {}
        # 메타 4열만 읽는다 (데이터 청크까지 읽지 않는다)
        try:
            row = ws.get(f"A{row_num}:D{row_num}")[0]
        except Exception:
            row = ws.row_values(row_num)
        return {
            "id": row[0] if len(row) > 0 else "",
            "name": row[1] if len(row) > 1 else "",
            "created_at": row[2] if len(row) > 2 else "",
            "updated_at": row[3] if len(row) > 3 else "",
        }

    def rename_project(self, project_id: str, new_name: str) -> None:
        clean_name = new_name.strip()
        if not clean_name:
            raise ValueError("프로젝트 이름을 입력해 주세요.")
        if any(
            p["id"] != project_id and p["name"].strip().casefold() == clean_name.casefold()
            for p in self.list_projects()
        ):
            raise ValueError("같은 이름의 프로젝트가 있습니다. 다른 이름으로 입력해 주세요.")

        ws = self._ensure()
        row_num = self._find_row(project_id)
        if row_num is None:
            return
        ws.update_cell(row_num, 2, clean_name)
        try:
            ws.update(f"D{row_num}:D{row_num}",
                      [[datetime.now().strftime("%Y-%m-%d %H:%M")]],
                      value_input_option="RAW")
        except TypeError:
            ws.update_cell(row_num, 4,
                           datetime.now().strftime("%Y-%m-%d %H:%M"))

    def delete_project(self, project_id: str) -> None:
        ws = self._ensure()
        row_num = self._find_row(project_id)
        if row_num is not None:
            ws.delete_rows(row_num)

    # ------------------------------------------------------------------
    # 체크포인트 전용 경로 (결함 1, 워커 A)
    #
    # 배치 중간 저장/재개 체크포인트 + gen_seed를 "checkpoints" 시트에
    # 프로젝트 전체 상태와 분리해 저장한다. save_project()는 상태 전체
    # JSON을 통째로 다시 쓰므로 배치마다 부르면 429를 유발한다 —
    # 체크포인트는 배치당 1회, 체크포인트 JSON만 쓴다.
    # ------------------------------------------------------------------
    def _ensure_checkpoint_ws(self):
        self._ensure()
        return _get_checkpoint_worksheet(self._sh)

    def _find_checkpoint_row(self, ws, project_id: str) -> int | None:
        """체크포인트 시트에서 프로젝트 ID의 행 번호 (1-based)."""
        ids = ws.col_values(1)
        for i, v in enumerate(ids[1:], start=2):
            if v == project_id:
                return i
        return None

    def save_checkpoint(self, project_id: str, checkpoint: dict,
                        gen_seed=None) -> None:
        ws = self._ensure_checkpoint_ws()
        payload = {
            "checkpoint": _json_safe(checkpoint),
            "gen_seed": _json_safe(gen_seed),
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        }
        data_str = json.dumps(payload, ensure_ascii=False)
        chunks = _split_data(data_str)
        row_num = self._find_checkpoint_row(ws, project_id)
        now = payload["updated_at"]
        if row_num is None:
            ws.append_row([project_id, now] + chunks)
            return
        # 기존 행 업데이트: 이전 데이터 길이만큼 지우고 새 청크를 쓴다
        # (이전 청크가 더 길었으면 꼬리가 남아 JSON이 오염되는 것을 막는다).
        old_len = 0
        try:
            old_row = ws.row_values(row_num)
            old_len = max(0, len(old_row) - 2)
        except Exception:
            old_len = 0
        ws.update_cell(row_num, 2, now)
        clear_width = max(len(chunks), old_len)
        if clear_width > 0:
            end_clear = _col_letter(2 + clear_width)
            ws.update(f"C{row_num}:{end_clear}{row_num}",
                      [[""] * clear_width], value_input_option="RAW")
        if chunks:
            end_col = _col_letter(2 + len(chunks))
            ws.update(f"C{row_num}:{end_col}{row_num}",
                      [chunks], value_input_option="RAW")

    def load_checkpoint(self, project_id: str) -> dict | None:
        ws = self._ensure_checkpoint_ws()
        row_num = self._find_checkpoint_row(ws, project_id)
        if row_num is None:
            return None
        row = ws.row_values(row_num)
        data_str = _join_data(row, 2)
        if not data_str.strip():
            return None
        try:
            payload = json.loads(data_str)
        except Exception:
            return None
        if not isinstance(payload, dict) or "checkpoint" not in payload:
            return None
        return payload

    def delete_checkpoint(self, project_id: str) -> None:
        ws = self._ensure_checkpoint_ws()
        row_num = self._find_checkpoint_row(ws, project_id)
        if row_num is not None:
            ws.delete_rows(row_num)

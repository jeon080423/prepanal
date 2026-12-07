"""프로젝트 관리 (core/projects.py)

여러 설문 프로젝트를 생성·저장·불러오기·수정·삭제한다.
각 프로젝트는 JSON 파일 하나로 저장되며, 설문 문항·페르소나·학습 분포·
생성 결과를 모두 포함한다.

저장 위치: <BASE_DIR>/projects/{project_id}.json
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path

import pandas as pd

from config import BASE_DIR

PROJECTS_DIR = BASE_DIR / "projects"

# 프로젝트에 저장하는 상태 키 목록
PROJECT_STATE_KEYS = [
    "questions",
    "persona_dims",
    "persona_source",
    "nemotron_quotas",
    "nemotron_quota_mode",
    "nemotron_count_quotas",
    "nemotron_region_level",
    "nemotron_facets",
    "youth_dims",  # 청소년 모드(#16): 축 쿼터. 구 프로젝트에는 없어 None으로 복원된다.
    "transcripts",
    "use_precision",
    "learned",
    "learned_file",
    "results_df",   # DataFrame → records로 변환
    "gen_meta",
    "gen_estimation",  # 워커 C: 추정 확률 계측 (프로젝트 저장 포함)
    "gen_execution",  # 워커 C: 실행 로그 (프로젝트 저장 포함)
    "provider",
    "n",  # C3 워커 D: 생성할 응답자 수 (4단계 기본값 복원용, 프로젝트 저장 포함)
    # PPI 하이브리드 보정 결과(5단계). 예전에는 세션에만 있어 새로고침·재접속
    # 뒤 5단계 표와 결과 보고서 [부록]이 사라졌다. 프로젝트 저장 경로에 실어
    # 재접속·재선택 시 자동 복원한다(구 프로젝트에는 없어 {}로 복원된다).
    "ppi_results",
    # 13차: 거시·주택시장 맥락 설정 (4단계). 구 프로젝트에는 없어 None으로 복원된다.
    "macro_enabled",
    "macro_survey_month",
]


class StaleWriteError(RuntimeError):
    """더 최근에 저장된 프로젝트를 이 세션의 낡은 상태로 덮어쓰려 할 때.

    여러 탭·세션이 같은 프로젝트를 열어 둔 상태에서 낡은 세션이 저장하면
    다른 세션이 방금 저장한 결과(예: 60명 생성)가 조용히 사라진다.
    save_project(base_updated_at=...)가 시트의 updated_at을 기준으로
    이 상황을 감지해 던진다. 호출부는 저장을 중단하고 사용자에게
    새로고침을 안내해야 한다 — 로컬 폴백으로 숨기면 안 된다.
    """

    def __init__(self, saved_at: str, base_at: str):
        self.saved_at = saved_at or ""
        self.base_at = base_at or ""
        super().__init__(
            f"다른 세션이 {self.saved_at}에 더 최근 내용을 저장했습니다 "
            f"(이 세션이 불러온 시점: {self.base_at}).")


def parse_saved_at(value) -> datetime | None:
    """저장 시각 문자열 → datetime. 해석할 수 없으면 None.

    구글 시트는 "2026-12-07 00:37"을 **날짜/시간 값**으로 저장하고, 읽을 때
    "2026-12-07 0:37"처럼 한 자리 시로 다시 그려 줄 수 있다. 글자 그대로
    비교하면 같은 시각도 "0:37" > "00:37"이 되어, 방금 저장한 세션이 다음
    저장에서 자기 자신을 '다른 세션의 더 최근 저장'으로 오판한다(2026-12-07
    PPI 보정 결과 저장이 이 오판으로 막혔다). 그래서 비교는 시각으로 한다.
    """
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f",
                "%Y-%m-%d %H:%M:%S.%f"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    # 한 자리 시·분·초("2026-12-07 0:37") — 직접 채운다.
    import re
    m = re.match(
        r"^(\d{4})-(\d{1,2})-(\d{1,2})[ T](\d{1,2}):(\d{1,2})(?::(\d{1,2}))?",
        text)
    if not m:
        return None
    parts = [int(g) if g else 0 for g in m.groups()]
    try:
        return datetime(*parts[:6])
    except ValueError:
        return None


def is_newer_saved_at(candidate, base) -> bool:
    """candidate가 base보다 최신인가 — 시각으로 비교하고, 못 읽으면 글자 비교."""
    c, b = parse_saved_at(candidate), parse_saved_at(base)
    if c is not None and b is not None:
        return c > b
    return str(candidate or "") > str(base or "")


def _json_safe(obj):
    """numpy 타입 등을 JSON 직렬화 가능하게 변환."""
    import numpy as np
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        return float(obj)
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, (np.ndarray,)):
        return obj.tolist()
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    return obj


class ProjectStore:
    """파일 기반 프로젝트 저장소."""

    def __init__(self, projects_dir: Path | None = None):
        self.dir = Path(projects_dir) if projects_dir else PROJECTS_DIR
        self.dir.mkdir(parents=True, exist_ok=True)

    def _path(self, project_id: str) -> Path:
        return self.dir / f"{project_id}.json"

    def list_projects(self) -> list[dict]:
        """메타데이터 목록 (updated_at 내림차순)."""
        projects = []
        for f in self.dir.glob("*.json"):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                meta = data.get("_meta", {})
                projects.append({
                    "id": f.stem,
                    "name": meta.get("name", f.stem),
                    "created_at": meta.get("created_at", ""),
                    "updated_at": meta.get("updated_at", ""),
                })
            except Exception:
                continue
        projects.sort(key=lambda p: p["updated_at"], reverse=True)
        return projects

    def create_project(self, name: str) -> str:
        """새 프로젝트 생성. 프로젝트 ID 반환."""
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("프로젝트 이름을 입력해 주세요.")
        if any(
            p["name"].strip().casefold() == clean_name.casefold()
            for p in self.list_projects()
        ):
            raise ValueError("같은 이름의 프로젝트가 있습니다. 다른 이름으로 입력해 주세요.")

        project_id = uuid.uuid4().hex[:12]
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        data = {
            "_meta": {
                "name": clean_name,
                "created_at": now,
                "updated_at": now,
            },
            "state": {},
        }
        self._path(project_id).write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return project_id

    def save_project(self, project_id: str, state: dict,
                     base_updated_at: str | None = None) -> None:
        """현재 상태를 프로젝트에 저장.

        base_updated_at은 Sheets 저장소와 인터페이스를 맞추기 위한 인자로,
        로컬 파일 저장소에서는 쓰지 않는다(로컬은 단일 프로세스 파일 쓰기).
        """
        path = self._path(project_id)
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
        else:
            now = datetime.now().strftime("%Y-%m-%d %H:%M")
            data = {"_meta": {"name": "새 프로젝트",
                              "created_at": now, "updated_at": now},
                    "state": {}}
        # DataFrame → records 변환
        serializable = {}
        for k, v in state.items():
            if k == "results_df" and isinstance(v, pd.DataFrame):
                serializable[k] = {"__dataframe__": True,
                                   "records": v.to_dict("records")}
            else:
                serializable[k] = _json_safe(v)
        data["state"] = serializable
        data["_meta"]["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def load_project(self, project_id: str) -> dict:
        """프로젝트 상태 불러오기. DataFrame 복원 포함."""
        path = self._path(project_id)
        if not path.exists():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        state = data.get("state", {})
        # DataFrame 복원
        if isinstance(state.get("results_df"), dict):
            df_info = state["results_df"]
            if df_info.get("__dataframe__"):
                records = df_info.get("records", [])
                state["results_df"] = pd.DataFrame(records) if records else None
        return state

    def get_meta(self, project_id: str) -> dict:
        path = self._path(project_id)
        if not path.exists():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data.get("_meta", {})

    def rename_project(self, project_id: str, new_name: str) -> None:
        path = self._path(project_id)
        if not path.exists():
            return
        clean_name = new_name.strip()
        if not clean_name:
            raise ValueError("프로젝트 이름을 입력해 주세요.")
        if any(
            p["id"] != project_id and p["name"].strip().casefold() == clean_name.casefold()
            for p in self.list_projects()
        ):
            raise ValueError("같은 이름의 프로젝트가 있습니다. 다른 이름으로 입력해 주세요.")
        data = json.loads(path.read_text(encoding="utf-8"))
        data["_meta"]["name"] = clean_name
        data["_meta"]["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def delete_project(self, project_id: str) -> None:
        path = self._path(project_id)
        if path.exists():
            path.unlink()

    # ------------------------------------------------------------------
    # 체크포인트 전용 경로 (결함 1, 워커 A)
    #
    # 배치 중간 저장/재개 체크포인트 + gen_seed를 프로젝트 전체 상태와
    # 분리해 가볍게 저장한다. save_project()는 results_df 등 상태 전체를
    # 통째로 다시 쓰므로 배치마다 부르면 429를 유발한다 — 체크포인트는
    # 배치당 1회, 체크포인트 JSON만 쓴다.
    # 파일명은 "{project_id}.checkpoint" (확장자 .json이 아님) —
    # list_projects()가 *.json을 glob하므로 프로젝트 목록에 걸리지 않는다.
    # ------------------------------------------------------------------
    def _checkpoint_path(self, project_id: str) -> Path:
        return self.dir / f"{project_id}.checkpoint"

    def save_checkpoint(self, project_id: str, checkpoint: dict,
                        gen_seed=None) -> None:
        """체크포인트 + gen_seed 저장 (프로젝트 상태와 분리)."""
        payload = {
            "checkpoint": _json_safe(checkpoint),
            "gen_seed": _json_safe(gen_seed),
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        }
        self._checkpoint_path(project_id).write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def load_checkpoint(self, project_id: str) -> dict | None:
        """저장된 체크포인트 payload 반환. 없거나 손상됐으면 None."""
        path = self._checkpoint_path(project_id)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(data, dict) or "checkpoint" not in data:
            return None
        return data

    def delete_checkpoint(self, project_id: str) -> None:
        """체크포인트 삭제 (없으면 no-op)."""
        path = self._checkpoint_path(project_id)
        if path.exists():
            path.unlink()

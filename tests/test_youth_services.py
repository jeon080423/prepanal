"""청소년 모드 배선 테스트 (이슈 #16).

검증 대상:
  1. `PERSONA_SOURCES`에 youth 등록 · `PROJECT_STATE_KEYS`에 youth_dims(저장·복원).
  2. 4단계 입력 확정(`_generation_inputs`) — youth면 respondent_mode 'youth'·
     축은 youth_dims, 그 외는 'adult'·persona_dims.
  3. 2단계 완료 판정(`_persona_configured`)이 youth_dims 합계를 본다.
  4. 2단계 청소년 쿼터 UI — 기본값 유효, 합계 오류 시 무효.
  5. 정치 블록 공동 추출(`BlockJointStrategy`)의 youth 제외 가드
     (성인 대조군은 같은 조건에서 지원).
  6. 청소년 생성 2→5단계 경로: 프로필 컬럼 순서·정치 컬럼 부재·고지 메타·
     배치 재개.

실제 LLM 호출 없음 — generate_fn 주입(mock)만 쓴다. 회차 식별자·실측 분포
수치는 쓰지 않는다.
"""
from __future__ import annotations

import json
import re

import pandas as pd
import pytest

import app
from config import PERSONA_SOURCES, STRATEGY_ORDER, YOUTH_MODE_LABEL
from core.projects import PROJECT_STATE_KEYS, ProjectStore
from core.services import GenerationService
from core.store import MemoryStore
from core.strategies import (GenerationContext, BlockJointStrategy,
                            select_strategy)
from core.youth_persona import (default_youth_dims, validate_youth_dims,
                                youth_profile_columns)

YOUTH_OPTS = ["전혀 존중받지 못한다", "존중받지 못하는 편이다",
              "존중받는 편이다", "매우 존중 받는다"]
PARTICIPATION_OPTS = ["전혀 그렇지 않다", "그렇지 않은 편이다",
                      "그런 편이다", "매우 그렇다"]
YOUTH_QUESTIONS = [
    {"id": "Q1", "text": "가정에서 나의 인권이 얼마나 존중받고 있다고 생각합니까?",
     "type": "single", "options": YOUTH_OPTS},
    {"id": "Q2", "text": "학교에서 나의 인권이 얼마나 존중받고 있다고 생각합니까?",
     "type": "single", "options": YOUTH_OPTS},
    {"id": "Q5", "text": "청소년도 사회문제나 정치문제에 관심을 갖고 의견을 제시하는 등 "
                        "사회에 참여할 필요가 있다",
     "type": "single", "options": PARTICIPATION_OPTS},
]


def _profile_count(prompt: str) -> int:
    return len(re.findall(r"(?m)^\d+\.\s", prompt))


def fake_youth_generate(provider_id, prompt, model):
    n = _profile_count(prompt)
    assert n > 0
    d4 = {YOUTH_OPTS[0]: 0.05, YOUTH_OPTS[1]: 0.10,
          YOUTH_OPTS[2]: 0.50, YOUTH_OPTS[3]: 0.35}
    d5 = {PARTICIPATION_OPTS[0]: 0.05, PARTICIPATION_OPTS[1]: 0.10,
          PARTICIPATION_OPTS[2]: 0.55, PARTICIPATION_OPTS[3]: 0.30}
    return json.dumps([{"Q1": d4, "Q2": d4, "Q5": d5} for _ in range(n)],
                      ensure_ascii=False)


# ----------------------------------------------------------------------------
# 1) 등록·저장 키
# ----------------------------------------------------------------------------
def test_persona_sources_registers_youth_last():
    assert PERSONA_SOURCES["youth"] == YOUTH_MODE_LABEL
    # 라디오 선택지 순서(기본값 nemotron이 첫 번째)는 그대로다.
    assert list(PERSONA_SOURCES)[0] == "nemotron"
    assert list(PERSONA_SOURCES)[-1] == "youth"


def test_youth_dims_is_a_project_state_key(tmp_path):
    assert "youth_dims" in PROJECT_STATE_KEYS
    store = ProjectStore(tmp_path)
    pid = "p-youth"
    store.save_project(pid, {"persona_source": "youth",
                             "youth_dims": default_youth_dims()})
    loaded = store.load_project(pid)
    assert loaded["youth_dims"]["학교급"] == {"초등학교": 34.2,
                                             "중학교": 33.5,
                                             "고등학교": 32.3}


# ----------------------------------------------------------------------------
# 2) 4단계 입력 확정
# ----------------------------------------------------------------------------
def test_generation_inputs_youth(monkeypatch):
    mem = MemoryStore({"persona_source": "youth",
                       "youth_dims": default_youth_dims(),
                       "persona_dims": {"성별": {"남성": 100.0}}})
    monkeypatch.setattr(app, "store", mem)
    source, mode, dims = app._generation_inputs()
    assert (source, mode) == ("youth", "youth")
    assert "학교급" in dims and "성별" in dims


def test_generation_inputs_adult_is_unchanged(monkeypatch):
    adult_dims = {"성별": {"남성": 50.0, "여성": 50.0}}
    mem = MemoryStore({"persona_source": "manual", "persona_dims": adult_dims,
                       "youth_dims": default_youth_dims()})
    monkeypatch.setattr(app, "store", mem)
    source, mode, dims = app._generation_inputs()
    assert (source, mode) == ("manual", "adult")
    assert dims is adult_dims


def test_generation_inputs_youth_falls_back_to_defaults(monkeypatch):
    mem = MemoryStore({"persona_source": "youth", "youth_dims": None})
    monkeypatch.setattr(app, "store", mem)
    _source, mode, dims = app._generation_inputs()
    assert mode == "youth"
    assert not validate_youth_dims(dims)


# ----------------------------------------------------------------------------
# 3) 2단계 완료 판정
# ----------------------------------------------------------------------------
def test_persona_configured_youth(monkeypatch):
    mem = MemoryStore({"persona_source": "youth", "youth_dims": None})
    monkeypatch.setattr(app, "store", mem)
    assert app._persona_configured() is False

    mem.set("youth_dims", default_youth_dims())
    assert app._persona_configured() is True

    broken = default_youth_dims()
    broken["성별"]["남학생"] = 60.0
    mem.set("youth_dims", broken)
    assert app._persona_configured() is False


# ----------------------------------------------------------------------------
# 4) 2단계 청소년 쿼터 UI
# ----------------------------------------------------------------------------
def test_youth_quota_ui_editable_dims_exclude_conditional_axes():
    assert "학년" not in app.YOUTH_QUOTA_EDITABLE_DIMS
    assert "고교유형" not in app.YOUTH_QUOTA_EDITABLE_DIMS
    assert {"성별", "학교급", "지역", "가족유형", "학업성적",
            "경제수준"} == set(app.YOUTH_QUOTA_EDITABLE_DIMS)


def test_youth_quota_ui_defaults_are_valid(monkeypatch):
    mem = MemoryStore({"youth_dims": None})
    monkeypatch.setattr(app, "store", mem)
    assert app._render_youth_quota_ui() is True
    saved = mem.get("youth_dims")
    assert set(saved) >= set(app.YOUTH_QUOTA_EDITABLE_DIMS)
    assert not validate_youth_dims(saved)


def test_youth_quota_ui_rejects_wrong_sum(monkeypatch):
    broken = default_youth_dims()
    broken["지역"]["대도시"] = 20.0
    mem = MemoryStore({"youth_dims": broken})
    monkeypatch.setattr(app, "store", mem)
    assert app._render_youth_quota_ui() is False


# ----------------------------------------------------------------------------
# 5) 정치 블록 공동 추출 youth 제외 가드
# ----------------------------------------------------------------------------
PARTY_Q = {"id": "Q2", "text": "지지하는 정당은?", "type": "single",
           "options": ["A당", "B당", "C당", "지지하는 정당 없다"]}
JOB_Q = {"id": "Q3", "text": "대통령 직무 수행 평가", "type": "single",
         "options": ["잘하고 있다", "잘못하고 있다"]}


def _political_ctx(mode: str) -> GenerationContext:
    ctx = GenerationContext(provider_id="fake", model="fake-model",
                            respondent_mode=mode)
    ctx.political_roles = {"Q2": "party", "Q3": "job"}
    ctx.n_resp = 300
    ctx.political_cells_ready = True
    return ctx


def test_block_joint_supports_adult_but_not_youth():
    strat = BlockJointStrategy()
    assert strat.supports(PARTY_Q, _political_ctx("adult")) is True
    assert strat.supports(PARTY_Q, _political_ctx("youth")) is False
    assert strat.supports(JOB_Q, _political_ctx("youth")) is False


def test_youth_selects_no_political_block_strategy():
    ctx = _political_ctx("youth")
    for q in (PARTY_Q, JOB_Q):
        chosen = select_strategy(q, ctx, STRATEGY_ORDER)
        assert chosen.name not in ("block_joint", "conditional")


# ----------------------------------------------------------------------------
# 6) 청소년 생성 경로 (2→5단계)
# ----------------------------------------------------------------------------
def _run_youth(n: int = 30, seed: int = 31, **kwargs):
    svc = GenerationService()
    df = svc.generate_responses(
        YOUTH_QUESTIONS, default_youth_dims(), n,
        provider_id="fake", model="fake-model",
        generate_fn=fake_youth_generate, seed=seed,
        persona_source="youth", respondent_mode="youth", **kwargs)
    return svc, df


def test_youth_generation_columns_and_meta():
    svc, df = _run_youth(30)
    assert len(df) == 30
    expected = youth_profile_columns() + [q["id"] for q in YOUTH_QUESTIONS]
    assert list(df.columns) == expected
    assert "프로필_정치 관심도" not in df.columns
    assert "프로필_정치 성향" not in df.columns
    meta = svc.last_gen_meta
    assert "청소년" in meta["페르소나 출처"]
    assert "내부 검증 전용" in meta["청소년 모드 고지"]


def test_youth_generation_resumes_from_checkpoint():
    svc = GenerationService()
    snapshots: list[dict] = []
    svc.generate_responses(
        YOUTH_QUESTIONS, default_youth_dims(), 10,
        provider_id="fake", model="fake-model",
        generate_fn=fake_youth_generate, seed=41,
        persona_source="youth", respondent_mode="youth",
        checkpoint_cb=snapshots.append)
    first_batch = snapshots[0]
    assert first_batch["completed_batches"] == 1

    svc2 = GenerationService()
    df = svc2.generate_responses(
        YOUTH_QUESTIONS, default_youth_dims(), 10,
        provider_id="fake", model="fake-model",
        generate_fn=fake_youth_generate, seed=41,
        persona_source="youth", respondent_mode="youth",
        checkpoint=first_batch)
    assert len(df) == 10
    assert svc2.last_resume_info["resumed_batches"] == 1
    assert list(df["프로필_학교급"].head(5)) == [
        r["프로필_학교급"] for r in first_batch["rows"]]


def test_youth_panel_has_school_quota_and_exact_school_counts():
    _svc, df = _run_youth(30)
    counts = df["프로필_학교급"].value_counts().to_dict()
    # n=30 → 10.26 / 10.05 / 9.69 → 내림 10/10/9, 잔여 1은 소수부가 가장 큰
    # 고등학교에 간다 (최대잔여법, seed 무관).
    assert counts == {"초등학교": 10, "중학교": 10, "고등학교": 10}
    assert set(df["프로필_학년"]) <= {
        "초등학교 4학년", "초등학교 5학년", "초등학교 6학년",
        "중학교 1학년", "중학교 2학년", "중학교 3학년",
        "고등학교 1학년", "고등학교 2학년", "고등학교 3학년"}
    # 고교유형은 고등학교에서만 채워진다.
    high = df[df["프로필_학교급"] == "고등학교"]
    others = df[df["프로필_학교급"] != "고등학교"]
    assert set(high["프로필_고교유형"]) <= {"일반계고", "특성화계고"}
    assert set(others["프로필_고교유형"]) == {""}


def test_youth_results_are_dataframe():
    _svc, df = _run_youth(6)
    assert isinstance(df, pd.DataFrame)

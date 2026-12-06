"""거시지표 ON 체크포인트 재개 — 생성 지문과 재개 지문의 일치 (680호 14차).

배경(2026-12-06, 팀방 #1048 피투 보고):
    680호 비정치 1,000명 실행이 세션 종료로 33%·6%·6%에서 끊겼는데, 재개가
    **항상** "이전 생성 중단 기록이 현재 설정과 맞지 않아"로 막혔다. 원인은
    지문 키 집합의 비대칭이었다.

        생성: core/services.py — `build_macro_context(...)` 결과의 block을
              `build_checkpoint_fingerprint(macro_block=...)`에 넘겨
              지문에 `macro_context_sha`가 들어간다(13차).
        재개: app.py 4단계 — `build_checkpoint_fingerprint(...)`에 macro_block을
              넘기지 않아 같은 조건인데도 지문이 어긋났다.

여기서 고정하는 계약:
    ① 거시지표 ON 생성의 체크포인트는, 같은 설정으로 계산한 재개 지문과
       **일치**한다(재개 가능).
    ② 조사 기준월이 다르면 불일치한다(월별 스냅샷이 다르므로 조건 변경).
    ③ 재개 시 거시지표를 끄면 불일치한다(프롬프트 조건이 실제로 바뀐다).
    ④ 주거·자산 문항이 아닌 설문은 양쪽 모두 블록이 없어, 월이 달라도
       재개된다(기존 체크포인트를 헛되이 막지 않는다).
    ⑤ 청소년 모드는 블록이 붙지 않는다(성인 프롬프트 전용).
"""

import json
import re

import app
from core.macro_context import fingerprint_block
from core.services import (GenerationService, build_checkpoint_fingerprint,
                           checkpoint_matches)

HOUSING_QUESTIONS = [
    {"id": "Q1", "text": "향후 1년간 집값 전망은?", "type": "single",
     "options": ["오를 것이다", "변화 없을 것이다", "내릴 것이다",
                 "잘 모르겠다(의견 유보)"]},
    {"id": "Q2", "text": "향후 1년간 주택 임대료 전망은?", "type": "single",
     "options": ["오를 것이다", "변화 없을 것이다", "내릴 것이다",
                 "잘 모르겠다(의견 유보)"]},
]

POLITICAL_QUESTIONS = [
    {"id": "Q1", "text": "대통령 직무 수행 평가는?", "type": "single",
     "options": ["잘하고 있다", "잘못하고 있다", "모르겠다"]},
    {"id": "Q2", "text": "지지하는 정당은?", "type": "single",
     "options": ["민주당", "국민의힘", "무당"]},
]

DIMS = {"성별": {"남성": 50.0, "여성": 50.0}}
SEED = 7
N = 10


def _profile_count(prompt: str) -> int:
    return len(re.findall(r"(?m)^\d+\.\s", prompt))


def _fake_generate(questions: list[dict]):
    """모든 문항에 균등분포 — 미매칭 질량 0(재시도 없음)."""
    def fake(provider_id, prompt, model):
        n = _profile_count(prompt) or 1
        if "[주관식 문항]" in prompt:
            return json.dumps([{} for _ in range(n)], ensure_ascii=False)
        row = {}
        for q in questions:
            opts = q.get("options") or []
            if opts:
                row[q["id"]] = {opt: 1.0 / len(opts) for opt in opts}
        return json.dumps([dict(row) for _ in range(n)], ensure_ascii=False)
    return fake


def _persona_dims(persona_source: str):
    """앱의 `_generation_inputs()`와 같은 축 선택(청소년은 youth_dims)."""
    if persona_source == "youth":
        from core.youth_persona import default_youth_dims
        return default_youth_dims()
    return DIMS


def _generation_checkpoint(questions, *, macro_enabled=True, month="2026-10",
                           persona_source="manual", respondent_mode="adult"):
    """실제 생성 경로로 체크포인트를 만든다(앱이 저장하는 것과 같은 스냅샷)."""
    svc = GenerationService()
    svc.generate_responses(
        questions=questions, persona_dims=_persona_dims(persona_source), n=N,
        provider_id="fake", model="m",
        generate_fn=_fake_generate(questions),
        seed=SEED, persona_source=persona_source,
        respondent_mode=respondent_mode, batch_size=5,
        macro_enabled=macro_enabled, macro_survey_month=month,
    )
    assert svc.last_checkpoint, "생성 경로가 체크포인트를 남기지 않았습니다"
    return svc.last_checkpoint


def _store(questions, *, persona_source="manual", macro_enabled=True,
           month="2026-10"):
    """app.py가 재개 판정에서 읽는 프로젝트 상태(store)의 최소 대역."""
    return {
        "questions": questions,
        "gen_seed": SEED,
        "persona_source": persona_source,
        "learned": None,
        "transcripts": None,
        "use_precision": False,
        "nemotron_quotas": None,
        "nemotron_count_quotas": None,
        "nemotron_quota_mode": None,
        "nemotron_region_level": "region",
        "nemotron_facets": None,
        "macro_enabled": macro_enabled,
        "macro_survey_month": month,
    }


def _resume_fingerprint(questions, *, persona_source="manual",
                        respondent_mode="adult", macro_enabled=True,
                        month="2026-10"):
    """앱 4단계가 쓰는 재개 지문(수정된 경로 그대로)."""
    return app._checkpoint_fingerprint(
        _store(questions, persona_source=persona_source,
               macro_enabled=macro_enabled, month=month),
        N,
        provider="fake", model="m",
        persona_dims=_persona_dims(persona_source),
        respondent_mode=respondent_mode,
        youth_variant="off",
        macro_enabled=macro_enabled,
        macro_survey_month=month,
    )


# ① 생성 ↔ 재개 지문 일치 ---------------------------------------------------
def test_resume_fingerprint_matches_generation_with_macro_on():
    cp = _generation_checkpoint(HOUSING_QUESTIONS, month="2026-10")
    assert "macro_context_sha" in cp["fingerprint"], \
        "거시 블록이 지문에 들어가지 않았습니다(테스트 전제 붕괴)"

    resume_fp = _resume_fingerprint(HOUSING_QUESTIONS, month="2026-10")
    assert resume_fp == cp["fingerprint"]
    assert checkpoint_matches(cp, resume_fp)


# ② 기준월이 다르면 불일치 ---------------------------------------------------
def test_resume_fingerprint_differs_when_month_changes():
    cp = _generation_checkpoint(HOUSING_QUESTIONS, month="2026-10")
    resume_fp = _resume_fingerprint(HOUSING_QUESTIONS, month="2026-11")
    assert resume_fp != cp["fingerprint"]
    assert not checkpoint_matches(cp, resume_fp)


# ③ 재개 시 거시지표를 끄면 불일치 -------------------------------------------
def test_resume_fingerprint_differs_when_macro_disabled():
    cp = _generation_checkpoint(HOUSING_QUESTIONS, month="2026-10")
    resume_fp = _resume_fingerprint(HOUSING_QUESTIONS, macro_enabled=False,
                                    month="2026-10")
    assert "macro_context_sha" not in resume_fp
    assert not checkpoint_matches(cp, resume_fp)


# ④ 주거·자산 문항이 아니면 월이 달라도 재개된다 -----------------------------
def test_political_survey_resumes_across_months():
    cp = _generation_checkpoint(POLITICAL_QUESTIONS, month="2026-10")
    assert "macro_context_sha" not in cp["fingerprint"]
    resume_fp = _resume_fingerprint(POLITICAL_QUESTIONS, month="2026-11")
    assert resume_fp == cp["fingerprint"]
    assert checkpoint_matches(cp, resume_fp)


# ⑤ 청소년 모드에는 블록이 붙지 않는다 ---------------------------------------
def test_youth_mode_has_no_macro_block():
    cp = _generation_checkpoint(HOUSING_QUESTIONS, month="2026-10",
                                persona_source="youth",
                                respondent_mode="youth")
    assert "macro_context_sha" not in cp["fingerprint"]
    resume_fp = _resume_fingerprint(HOUSING_QUESTIONS, persona_source="youth",
                                    respondent_mode="youth", month="2026-10")
    assert checkpoint_matches(cp, resume_fp)


def test_fingerprint_block_follows_generation_rule():
    """공용 규칙 함수가 생성과 같은 블록/생략 판단을 낸다."""
    assert fingerprint_block(HOUSING_QUESTIONS, "2026-10") is not None
    # 토글 OFF
    assert fingerprint_block(HOUSING_QUESTIONS, "2026-10",
                             enabled=False) is None
    # 청소년 모드
    assert fingerprint_block(HOUSING_QUESTIONS, "2026-10",
                             respondent_mode="youth") is None
    # 주거·자산 문항 아님
    assert fingerprint_block(POLITICAL_QUESTIONS, "2026-10") is None
    # 블록이 붙으면 지문에 키가 들어간다(생성·재개 공통)
    block = fingerprint_block(HOUSING_QUESTIONS, "2026-10")
    base = dict(questions=HOUSING_QUESTIONS, n=5, seed=1,
                provider_id="x", model="m", persona_source="manual")
    assert "macro_context_sha" in build_checkpoint_fingerprint(
        **base, macro_block=block)

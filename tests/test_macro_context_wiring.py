"""거시·주택시장 맥락 배선 (13차) — 주거 편향 보정의 프롬프트 경로.

배경: 680호 비정치 조사에서 Q1(집값)·Q2(임대료) '오를 것이다'가 실제(53·66%)
보다 낮게(38.7·48.3%) 나왔다. 하위집단 어디에서도 30~50%에 머물러 개인
조건화가 아니라 **모델이 지금 시장 국면을 모르는 전역 사전확률** 문제로
판정했고, 공표 지표 사실 블록(`core/macro_context`)을 분포추출 프롬프트
앞에 붙인다.

고정하는 계약:
    ① 주거·자산 키워드가 2개 이상인 성인 설문에만 블록이 붙는다(다른 설문 프롬프트 불변).
    ② 청소년 모드에는 붙지 않는다.
    ③ 블록이 붙으면 체크포인트 지문에 `macro_context_sha`가 들어가고,
       안 붙으면 키가 없다(기존 체크포인트 재개 유지).
    ④ 생성 메타에 `거시 맥락` 한 줄이 남는다.
"""

import json
import re

import pytest

from core.services import GenerationService, build_checkpoint_fingerprint
from core.strategies import GenerationContext, build_dist_prompt

HOUSING_QUESTIONS = [
    {"id": "Q1", "text": "향후 1년간 집값 전망은?",
     "type": "single",
     "options": ["오를 것이다", "변화 없을 것이다", "내릴 것이다", "잘 모르겠다(의견 유보)"]},
    {"id": "Q2", "text": "향후 1년간 주택 임대료 전망은?",
     "type": "single",
     "options": ["오를 것이다", "변화 없을 것이다", "내릴 것이다", "잘 모르겠다(의견 유보)"]},
    {"id": "Q3", "text": "주택 시장 정책 중점 방향은?",
     "type": "single", "options": ["집값 안정", "전월세 안정", "잘 모르겠다"]},
]

POLITICAL_QUESTIONS = [
    {"id": "Q1", "text": "대통령 직무 수행 평가는?", "type": "single",
     "options": ["잘하고 있다", "잘못하고 있다", "모르겠다"]},
    {"id": "Q2", "text": "지지하는 정당은?", "type": "single",
     "options": ["민주당", "국민의힘", "무당"]},
]

DIMS = {"성별": {"남성": 50.0, "여성": 50.0}}


def _profile_count(prompt: str) -> int:
    return len(re.findall(r"(?m)^\d+\.\s", prompt))


def _fake_generate(captured: list, questions: list[dict]):
    """모든 문항에 균등분포 — 미매칭 질량 0(재시도 없음)."""
    def fake(provider_id, prompt, model):
        captured.append(prompt)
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


def _ctx(**kwargs) -> GenerationContext:
    return GenerationContext(provider_id="x", model="m", **kwargs)


def test_block_prepended_for_adult(monkeypatch):
    from core.macro_context import build

    res = build(HOUSING_QUESTIONS, survey_month="2026-10")
    assert res["block"], res
    ctx = _ctx(macro_result=res)
    prompt = build_dist_prompt(ctx, HOUSING_QUESTIONS, ["30대 남성"])
    assert prompt.startswith(res["block"])
    assert "분포 추정 전문가" in prompt


def test_block_not_prepended_for_youth():
    from core.macro_context import build

    res = build(HOUSING_QUESTIONS, survey_month="2026-10")
    ctx = _ctx(macro_result=res, respondent_mode="youth")
    prompt = build_dist_prompt(ctx, HOUSING_QUESTIONS, ["중학생"])
    assert not prompt.startswith(res["block"])


def test_block_absent_when_no_macro_result():
    ctx = _ctx()
    prompt = build_dist_prompt(ctx, POLITICAL_QUESTIONS, ["30대 남성"])
    assert not prompt.startswith("[참고:")


def test_fingerprint_has_macro_key_only_with_block():
    base = dict(questions=HOUSING_QUESTIONS, n=10, seed=1,
                provider_id="x", model="m", persona_source="manual")
    without = build_checkpoint_fingerprint(**base)
    with_block = build_checkpoint_fingerprint(**base, macro_block="- 기준금리: 3.00%")
    assert "macro_context_sha" not in without
    assert "macro_context_sha" in with_block


def test_generation_uses_macro_block_for_housing_survey():
    captured: list = []
    svc = GenerationService()
    svc.generate_responses(
        questions=HOUSING_QUESTIONS, persona_dims=DIMS, n=3,
        provider_id="fake", model="m", generate_fn=_fake_generate(captured, HOUSING_QUESTIONS),
        seed=7, macro_survey_month="2026-10",
    )
    dist_prompts = [p for p in captured if "분포 추정 전문가" in p]
    assert dist_prompts, captured
    assert all(p.startswith("[참고: 최근 경제·주택시장 지표(사실)]")
               for p in dist_prompts)
    assert svc.last_gen_meta
    assert "거시 맥락" in svc.last_gen_meta
    assert "2026-10" in svc.last_gen_meta["거시 맥락"]


def test_generation_skips_macro_for_political_survey():
    captured: list = []
    svc = GenerationService()
    svc.generate_responses(
        questions=POLITICAL_QUESTIONS, persona_dims=DIMS, n=3,
        provider_id="fake", model="m", generate_fn=_fake_generate(captured, POLITICAL_QUESTIONS),
        seed=7, macro_survey_month="2026-10",
    )
    dist_prompts = [p for p in captured if "분포 추정 전문가" in p]
    assert dist_prompts
    assert not any(p.startswith("[참고:") for p in dist_prompts)
    assert "거시 맥락" not in (svc.last_gen_meta or {})


def test_generation_toggle_off_disables_block():
    captured: list = []
    svc = GenerationService()
    svc.generate_responses(
        questions=HOUSING_QUESTIONS, persona_dims=DIMS, n=3,
        provider_id="fake", model="m", generate_fn=_fake_generate(captured, HOUSING_QUESTIONS),
        seed=7, macro_enabled=False, macro_survey_month="2026-10",
    )
    assert not any(p.startswith("[참고:") for p in captured)

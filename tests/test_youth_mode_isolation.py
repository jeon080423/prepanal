"""청소년 모드 격리 보증(#15) — 성인 경로 무변경·정치 축/상한 차단.

검증 대상:
  1. 청소년 생성이 정치 축 부여 함수를 **한 번도 부르지 않는다** (monkeypatch 예외화).
  2. 결과 컬럼에 정치 관심도·성향이 없다.
  3. 유보·복합 라벨 상한과 군소정당 상한이 청소년 모드에서 적용되지 않는다.
  4. 조건부(앵커) 전략이 청소년 모드에서 선택되지 않는다.
  5. 역방향 — 성인 생성(수동·Nemotron)이 청소년 모듈을 부르지 않는다.
  6. 성인 결과가 구현 전과 **바이트 동일**(골든 해시) — #15 착수 전 main에서
     fake LLM·고정 seed로 30명을 생성해 채취한 값이다. LLM 비결정성과 무관한
     코드 경로 검증이며, 청소년 PR 머지 후에도 성인 결과가 그대로임을 보증한다.

실제 LLM 호출 없음 — generate_fn 주입(mock)만 쓴다. 비밀값·실측 응답 분포 없음.
"""
import hashlib
import json
import random
import re

import pytest

from config import STRATEGY_ORDER
from core.services import (GenerationService, _CHECKPOINT_VERSION,
                           build_checkpoint_fingerprint)
from core.strategies import (GenerationContext, _apply_cap_for_respondent,
                             _apply_party_balance, select_strategy)
from core.youth_persona import default_youth_dims

# ----------------------------------------------------------------------------
# 공용 픽스처
# ----------------------------------------------------------------------------
YOUTH_OPTS = ["전혀 존중받지 못한다", "존중받지 못하는 편이다",
              "존중받는 편이다", "매우 존중 받는다"]
PARTICIPATION_OPTS = ["전혀 그렇지 않다", "그렇지 않은 편이다",
                      "그런 편이다", "매우 그렇다"]

YOUTH_QUESTIONS = [
    {"id": "Q1", "text": "가정에서 나의 인권이 얼마나 존중받고 있다고 생각합니까? (가정)",
     "type": "single", "options": YOUTH_OPTS},
    {"id": "Q2", "text": "학교에서 나의 인권이 얼마나 존중받고 있다고 생각합니까? (학교)",
     "type": "single", "options": YOUTH_OPTS},
    {"id": "Q5", "text": "청소년도 사회문제나 정치문제에 관심을 갖고 의견을 제시하는 등 "
                        "사회에 참여할 필요가 있다",
     "type": "single", "options": PARTICIPATION_OPTS},
]

ADULT_QUESTIONS = [
    {"id": "Q1", "text": "정책 방향에 대한 생각은?", "type": "single",
     "options": ["찬성", "반대", "모르겠다"]},
    {"id": "Q2", "text": "다음 정책을 지지합니까?", "type": "single",
     "options": ["찬성", "반대", "모르겠다"]},
    {"id": "Q3", "text": "하고 싶은 말은?", "type": "open", "options": []},
]

ADULT_DIMS = {"성별": {"남성": 50.0, "여성": 50.0},
              "연령대": {"20대": 40.0, "30대": 30.0, "40대": 30.0},
              "지역": {"수도권": 50.0, "영남권": 50.0}}

# #15 착수 전 main(78a2f42) 체크아웃에서 이 파일의 fake_adult_generate·같은
# 시드(12345)·같은 조건으로 30명을 생성해 채취한 DataFrame 해시.
ADULT_GOLDEN_SHA256 = (
    "367cac8e846275634e96e5d6203404e3f832be1da406f190332718c19b6b53e7")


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


def fake_adult_generate(provider_id, prompt, model):
    n = _profile_count(prompt)
    assert n > 0
    if "[주관식 문항]" in prompt:
        return json.dumps([{"Q3": "좋아요"} for _ in range(n)],
                          ensure_ascii=False)
    dist = {"찬성": 0.5, "반대": 0.3, "모르겠다": 0.2}
    return json.dumps([{"Q1": dist, "Q2": dist} for _ in range(n)],
                      ensure_ascii=False)


def _raise(*_args, **_kwargs):
    raise AssertionError("청소년 모드가 성인 정치 축 경로를 호출했습니다.")


def _raise_youth(*_args, **_kwargs):
    raise AssertionError("성인 모드가 청소년 모듈을 호출했습니다.")


def _synthetic_nemotron_records(count_per_cell: int = 2):
    recs, pid = [], 0
    for sex in ("남성", "여성"):
        for age_band in ("20대", "30대"):
            for region in ("수도권", "영남권"):
                for _ in range(count_per_cell):
                    pid += 1
                    recs.append({
                        "pid": f"P{pid:04d}", "sex": sex, "age": 30,
                        "age_band": age_band, "province": "서울",
                        "district": "서울 어딘가", "region": region,
                        "education_level": "대학교 졸업", "occupation": "직장인",
                        "marital_status": "미혼",
                        "persona": "평범한 직장인",
                        "professional_persona": "사무직 직장인",
                    })
    return recs


def _run_youth(n: int = 6, seed: int = 5, **kwargs):
    svc = GenerationService()
    df = svc.generate_responses(
        YOUTH_QUESTIONS, default_youth_dims(), n,
        provider_id="fake", model="fake-model",
        generate_fn=fake_youth_generate, seed=seed,
        persona_source="youth", **kwargs)
    return svc, df


# ----------------------------------------------------------------------------
# 1) 정치 축 부여 호출 0 (요건 ③)
# ----------------------------------------------------------------------------
def test_youth_generation_never_calls_political_axes(monkeypatch):
    """정치 축 부여 함수를 예외화해도 청소년 생성은 끝까지 돈다."""
    # services가 직접 import해 쓰는 세 함수
    for name in ("attach_political_axes", "sample_political_axes_pair",
                 "sample_political_interest"):
        monkeypatch.setattr(f"core.services.{name}", _raise)
    # persona 모듈의 원본 정의 (우회 호출까지 막는다)
    for name in ("attach_political_axes", "attach_political_interest",
                 "sample_political_axes_pair", "sample_political_interest",
                 "sample_political_interests"):
        monkeypatch.setattr(f"core.persona.{name}", _raise)
    svc, df = _run_youth(6)
    assert len(df) == 6


def test_youth_columns_have_no_political_axes():
    _svc, df = _run_youth(6)
    cols = list(df.columns)
    assert "프로필_정치 관심도" not in cols
    assert "프로필_정치 성향" not in cols
    for dim in ("성별", "학교급", "학년", "지역", "가족유형", "학업성적",
                "경제수준", "고교유형"):
        assert f"프로필_{dim}" in cols


def test_youth_meta_has_notice_and_no_political_source():
    svc, _df = _run_youth(6)
    meta = svc.last_gen_meta
    assert "청소년" in meta["페르소나 출처"]
    assert "내부 검증 전용" in meta["청소년 모드 고지"]
    assert "쿼터 근거" in meta
    assert "정치 관심도 근거" not in meta
    assert "정치 성향 근거" not in meta


def test_youth_meta_does_not_leak_into_adult_run():
    """청소년 고지가 이어지는 성인 실행의 메타에 잔류하지 않는다."""
    svc, _df = _run_youth(5)
    assert "청소년 모드 고지" in svc.last_gen_meta
    svc.generate_responses(
        ADULT_QUESTIONS, ADULT_DIMS, 5, provider_id="fake",
        model="fake-model", generate_fn=fake_adult_generate, seed=5)
    assert "청소년 모드 고지" not in svc.last_gen_meta
    assert svc.last_gen_meta["정치 관심도 근거"]


# ----------------------------------------------------------------------------
# 2) 상한·앵커 차단 (요건 ③·⑤)
# ----------------------------------------------------------------------------
def _ctx(mode: str) -> GenerationContext:
    return GenerationContext(provider_id="fake", model="fake-model",
                             respondent_mode=mode)


def test_youth_skips_reserve_cap_but_adult_still_applies_it():
    q = {"id": "Q1", "text": "의견을 물어보는 문항", "type": "single",
         "options": ["그렇다", "그렇지 않다", "잘 모르겠다"]}
    probs = {"그렇다": 0.2, "그렇지 않다": 0.2, "잘 모르겠다": 0.6}

    youth_ctx = _ctx("youth")
    out, info = _apply_cap_for_respondent(youth_ctx, q, dict(probs), "낮음")
    assert out == probs
    assert info is None
    assert getattr(youth_ctx, "cap_log", []) == []

    adult_ctx = _ctx("adult")
    out_a, info_a = _apply_cap_for_respondent(adult_ctx, q, dict(probs), "낮음")
    assert info_a is not None and info_a.get("capped")
    assert out_a["잘 모르겠다"] < probs["잘 모르겠다"]
    assert adult_ctx.cap_log and adult_ctx.cap_log[0]["capped"]


def test_youth_skips_composite_cap():
    """복합 라벨('어느 쪽도 아니다 / 잘 모르겠다(의견 유보)')도 청소년은 그대로 둔다.

    성인 모드는 관심도 정보가 None이어도 composite_cap_for_level(None)이
    기본 상한(0.14)을 조용히 적용한다 — 청소년 모드의 가장 큰 누수 지점이다.
    """
    q = {"id": "Q1", "text": "직무 평가", "type": "single",
         "options": ["잘한다", "잘못한다", "어느 쪽도 아니다 / 잘 모르겠다(의견 유보)"]}
    probs = {"잘한다": 0.2, "잘못한다": 0.2,
             "어느 쪽도 아니다 / 잘 모르겠다(의견 유보)": 0.6}
    youth_ctx = _ctx("youth")
    out, info = _apply_cap_for_respondent(youth_ctx, q, dict(probs), None)
    assert out == probs and info is None
    adult_ctx = _ctx("adult")
    _out_a, info_a = _apply_cap_for_respondent(adult_ctx, q, dict(probs), None)
    assert info_a and info_a.get("capped")


def test_youth_skips_party_balance():
    q = {"id": "Q7", "text": "지지하는 정당은?", "type": "single",
         "options": ["A당", "B당", "C당"]}
    probs = {"A당": 0.2, "B당": 0.6, "C당": 0.2}
    youth_ctx = _ctx("youth")
    out, info = _apply_party_balance(youth_ctx, q, dict(probs), None)
    assert out == probs and info is None
    assert getattr(youth_ctx, "party_balancers", None) is None


def test_youth_never_selects_conditional_strategy():
    q = {"id": "Q7", "text": "지지하는 정당은?", "type": "single",
         "options": ["A당", "B당"]}
    youth = select_strategy(q, _ctx("youth"), STRATEGY_ORDER)
    assert youth.name != "conditional"


def test_adult_still_selects_conditional_strategy():
    """대조군 — 같은 문항·같은 조건의 성인 모드는 앵커 전략을 쓴다."""
    q = {"id": "Q7", "text": "지지하는 정당은?", "type": "single",
         "options": ["A당", "B당"]}
    adult = select_strategy(q, _ctx("adult"), STRATEGY_ORDER)
    assert adult.name == "conditional"


# ----------------------------------------------------------------------------
# 3) 역방향 — 성인 경로가 청소년 코드를 쓰지 않는다
# ----------------------------------------------------------------------------
def test_adult_generation_does_not_touch_youth_module(monkeypatch):
    for name in ("youth_persona_to_text",):
        monkeypatch.setattr(f"core.persona.{name}", _raise_youth)
        monkeypatch.setattr(f"core.strategies.{name}", _raise_youth)
    for name in ("sample_youth_personas", "youth_profile_columns"):
        monkeypatch.setattr(f"core.services.{name}", _raise_youth)
    svc = GenerationService()
    df = svc.generate_responses(
        ADULT_QUESTIONS, ADULT_DIMS, 10, provider_id="fake",
        model="fake-model", generate_fn=fake_adult_generate, seed=3)
    assert len(df) == 10


def test_adult_nemotron_does_not_touch_youth_module(monkeypatch):
    monkeypatch.setattr("core.services.load_nemotron_extract",
                        lambda: _synthetic_nemotron_records(2))
    monkeypatch.setattr("core.services.sample_youth_personas", _raise_youth)
    monkeypatch.setattr("core.services.youth_profile_columns", _raise_youth)
    svc = GenerationService()
    df = svc.generate_responses(
        ADULT_QUESTIONS, {"성별": {"남성": 50.0, "여성": 50.0}},
        10, provider_id="fake", model="fake-model",
        generate_fn=fake_adult_generate, seed=3,
        persona_source="nemotron", nemotron_quotas=None)
    assert len(df) == 10
    assert "프로필_정치 관심도" in df.columns


# ----------------------------------------------------------------------------
# 4) 성인 골든 해시 — 구현 전과 바이트 동일
# ----------------------------------------------------------------------------
def test_adult_golden_hash_unchanged():
    svc = GenerationService()
    df = svc.generate_responses(
        ADULT_QUESTIONS, ADULT_DIMS, 30, provider_id="fake",
        model="fake-model", generate_fn=fake_adult_generate, seed=12345)
    payload = df.to_csv(index=True, lineterminator="\n").encode("utf-8")
    assert hashlib.sha256(payload).hexdigest() == ADULT_GOLDEN_SHA256


# ----------------------------------------------------------------------------
# 5) 모드 계약·지문
# ----------------------------------------------------------------------------
def test_respondent_mode_mismatch_is_rejected():
    svc = GenerationService()
    with pytest.raises(ValueError):
        svc.generate_responses(
            YOUTH_QUESTIONS, default_youth_dims(), 5, provider_id="fake",
            model="fake-model", generate_fn=fake_youth_generate, seed=1,
            persona_source="manual", respondent_mode="youth")
    with pytest.raises(ValueError):
        svc.generate_responses(
            YOUTH_QUESTIONS, default_youth_dims(), 5, provider_id="fake",
            model="fake-model", generate_fn=fake_youth_generate, seed=1,
            persona_source="youth", respondent_mode="teen")


def test_youth_source_auto_sets_respondent_mode():
    """persona_source='youth'면 respondent_mode 기본값('adult')을 자동 정합한다."""
    svc, df = _run_youth(5)
    assert len(df) == 5
    assert svc.last_gen_meta["청소년 모드 고지"]


def test_fingerprint_key_set_unchanged():
    """성인 지문 dict의 키 집합이 그대로다 (신규 키 0 — 기존 체크포인트 재개 호환)."""
    fp = build_checkpoint_fingerprint(
        ADULT_QUESTIONS, 10, batch_size=5, seed=11,
        provider_id="fake", model="fake-model",
        persona_source="manual", persona_dims=ADULT_DIMS)
    assert set(fp) == {
        "version", "n", "batch_size", "total_batches", "seed", "provider_id",
        "model", "persona_source", "use_precision", "learned_qids",
        "learned_sha", "persona_dims_sha", "transcript_names",
        "transcripts_sha", "question_sha", "cross_quota_sha", "nemotron_sha",
    }
    assert fp["version"] == _CHECKPOINT_VERSION


def test_youth_fingerprint_differs_from_adult():
    common = dict(questions=YOUTH_QUESTIONS, n=10, batch_size=5, seed=11,
                  provider_id="fake", model="fake-model")
    fp_youth = build_checkpoint_fingerprint(
        persona_source="youth", persona_dims=default_youth_dims(), **common)
    fp_adult = build_checkpoint_fingerprint(
        persona_source="manual", persona_dims=ADULT_DIMS, **common)
    assert fp_youth != fp_adult
    assert fp_youth["persona_source"] == "youth"
    assert fp_youth["persona_dims_sha"] != fp_adult["persona_dims_sha"]


def test_youth_checkpoint_resume_completes_panel():
    """2배치 완료 체크포인트에서 이어서 진행하면 행이 정확히 n개다."""
    svc = GenerationService()
    snapshots = []
    svc.generate_responses(
        YOUTH_QUESTIONS, default_youth_dims(), 10, provider_id="fake",
        model="fake-model", generate_fn=fake_youth_generate, seed=21,
        persona_source="youth", checkpoint_cb=snapshots.append)
    first_batch = snapshots[0]
    assert first_batch["completed_batches"] == 1

    svc2 = GenerationService()
    df = svc2.generate_responses(
        YOUTH_QUESTIONS, default_youth_dims(), 10, provider_id="fake",
        model="fake-model", generate_fn=fake_youth_generate, seed=21,
        persona_source="youth", checkpoint=first_batch)
    assert len(df) == 10
    assert svc2.last_resume_info["resumed_batches"] == 1
    # row 1~5는 체크포인트 그대로, 6~10만 새로 붙는다.
    assert list(df["프로필_학교급"].head(5)) == \
        [r["프로필_학교급"] for r in first_batch["rows"]]


def test_youth_generation_is_reproducible():
    _svc1, df1 = _run_youth(10, seed=77)
    _svc2, df2 = _run_youth(10, seed=77)
    assert df1.equals(df2)

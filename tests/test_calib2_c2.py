"""2차 캘리브레이션 C2 테스트 (정치 관심도 축).

계획서 work-c/test-plan.md의 T1~T4를 구현 API에 맞춰 작성한 것이다.
실제 LLM 호출 없음 — generate_fn 스텁 주입 + 시드 고정 샘플링만 쓴다
(선행 tests/test_calib2.py C0+C1 테스트와 같은 관례). 비밀값 없음.

구현자 결정 사항 (계획서 말미 확정 요청 5가지에 대한 결정 — STATUS.md 기록):
  1. facet 키명·수준 라벨·기본 facets 포함 여부:
     facet 방식이 아니다. Nemotron 발췌본에 정치 관심 컬럼이 없어
     facet으로 유도할 수 없으므로, 별도 분포에서 샘플링하는 독립 축이다.
     차원명 config.POLITICAL_INTEREST_DIM = "정치 관심도",
     레코드 내부 키 "political_interest" (기존 레코드 키 pid/sex/age 관례),
     수준 라벨 높음/보통/낮음. NEMOTRON_FACETS 기본값에는 넣지 않는다
     (관심도는 facet이 아니라 패널 생성 시점에 부여하는 축이라
     nemotron_persona_to_text에서 "[정치 관심도]" 줄로 별도 삽입한다).
  2. 관심도 값의 출처: 레코드 필드 유도가 아니라 별도 분포 샘플링
     (config.POLITICAL_INTEREST_DIST). 패널 추출 직후 동일 rng로 1회 부여.
  3. 외부 근거 자료: 한국복지패널조사 2024 정치 관심도 5점 분포
     (한국보건사회연구원·서울대, KOSIS 수록 국가승인통계).
     5점: 매우 6.88 / 상당히 13.32 / 다소 34.84 / 별로 35.43 / 전혀 8.66.
     3수준: 높음 20.20 / 보통 34.84 / 낮음 44.09. 기준 시점 2024년.
     상수 위치: config.py (POLITICAL_INTEREST_DIST_5 /
     POLITICAL_INTEREST_DIST / POLITICAL_INTEREST_NARRATIVES /
     POLITICAL_INTEREST_SOURCE / POLITICAL_INTEREST_DIM).
     언론의 KOSIS 통계표 2차 분석 경유 확인 — KOSIS 원표 직접 대조는
     후속 과제 (상수·주석에 명시).
  4. 근거 수치의 프롬프트 포함 여부: 포함하지 않는다. 프롬프트에는
     수준+서술만 들어간다 ("정치 관심도: <서술>"). 분포 수치는 페르소나
     부여(샘플링)에만 반영한다. 따라서 T3-2는 "수치가 프롬프트에 없음"을
     검증하는 형태로 바뀌고, T3-3이 분포 일치를 검증한다.
  5. Q1~Q5 문항별 수치(가드 토큰 추가용): 부모 후속 과제 — 토큰 파일에
     아직 없으므로 이 테스트는 기존 두 쌍만으로 가드를 돌린다.
     값을 모른 채로 추측해서 채우지 않는다.

주의: 이 파일을 포함한 모든 테스트 파일에 외부 벤치마크 수치를
리터럴로 적지 않는다. 수치가 필요한 대조는 구현자의 상수를 import하거나
토큰 파일에서 읽은 값으로 간접 대조한다 (계획서 T4).
"""

import json
import math
import random
import re
from pathlib import Path

import pytest

from config import (DEFAULT_PERSONA, NEMOTRON_TEXT_MAX_CHARS,
                    POLITICAL_INTEREST_DIM, POLITICAL_INTEREST_DIST,
                    POLITICAL_INTEREST_DIST_5, POLITICAL_INTEREST_NARRATIVES,
                    POLITICAL_INTEREST_SOURCE)
from core import (attach_political_interest, political_interest_narrative,
                  sample_persona, sample_political_interests)
from core.persona import nemotron_persona_to_text
from core.services import (GenerationService, build_checkpoint_fingerprint,
                           checkpoint_matches)
from core.strategies import (DistributionElicitationStrategy,
                             GenerationContext, _build_dist_prompt)
from core.question_types import get_question_type

LEVELS = ("높음", "보통", "낮음")

# 분포 수치 리터럴 (복지패널 근거 — 계획서 T3-1의 단일 출처 대조용).
# 이 수치들은 벤치마크 수치가 아니라 C2 근거 상수 자체이며,
# config.py의 상수와 대조하는 것이 이 테스트의 목적이다.
DIST_5_VALUES = ("6.88", "13.32", "34.84", "35.43", "8.66")
DIST_3_VALUES = ("20.20", "34.84", "44.09")

HOLDOUT = "어느 쪽도 아니다 / 잘 모르겠다(의견 유보)"


@pytest.fixture
def q_holdout():
    """유보 복합 보기를 포함한 단일선택 문항 (test_calib2.py와 동일)."""
    return {"id": "Q1", "text": "이 정책에 찬성하십니까?",
            "type": "single",
            "options": ["찬성", "반대", HOLDOUT]}


@pytest.fixture
def persona_dims_legacy():
    """'정치 관심도' 차원이 없는 기존 프로젝트의 persona_dims."""
    return {"성별": {"남성": 50.0, "여성": 50.0},
            "연령대": {"20대": 50.0, "30대": 50.0}}


@pytest.fixture
def nemotron_record():
    """필수 필드만 갖춘 최소 Nemotron 합성 레코드."""
    return {"pid": "P00001", "sex": "여성", "age": 34, "age_band": "30대",
            "province": "서울", "district": "서울-강남구", "region": "수도권",
            "education_level": "대학교", "occupation": "직장인",
            "marital_status": "미혼",
            "persona": "요약 서술 예시 문장이다.",
            "professional_persona": "직업 서술 예시 문장이다."}


def _profile_count(prompt: str) -> int:
    """분포 추출 프롬프트 안의 응답자 프로필 수 (test_calib2.py와 같은 방식)."""
    return len(re.findall(r"(?m)^\d+\.\s", prompt))


# ----------------------------------------------------------------------------
# T1. 정치 관심도 축이 페르소나에 부여됨
# ----------------------------------------------------------------------------
def test_default_persona_has_political_interest_dim():
    """T1-1 (차원 방식): DEFAULT_PERSONA에 '정치 관심도' 차원이 있고,
    그 분포가 POLITICAL_INTEREST_DIST와 같다. sample_persona는 이 차원을
    수준 라벨(높음/보통/낮음) 중 하나로 샘플링한다."""
    assert POLITICAL_INTEREST_DIM in DEFAULT_PERSONA
    assert DEFAULT_PERSONA[POLITICAL_INTEREST_DIM] == POLITICAL_INTEREST_DIST
    persona = sample_persona(DEFAULT_PERSONA, random.Random(3))
    assert persona[POLITICAL_INTEREST_DIM] in LEVELS


def test_attach_political_interest_copies_records(nemotron_record):
    """T1-1 (별도 분포 샘플링): attach_political_interest는 원본 레코드를
    바꾸지 않고(발췌본 캐시 오염 방지) 복사본에 "political_interest" 키로
    수준을 부여한다. 같은 시드면 같은 수준 sequence가 나온다."""
    originals = [dict(nemotron_record), dict(nemotron_record, pid="P00002")]
    attached = attach_political_interest(originals, random.Random(5))
    assert len(attached) == 2
    assert all("political_interest" not in r for r in originals)
    assert all(r["political_interest"] in LEVELS for r in attached)
    again = attach_political_interest(originals, random.Random(5))
    assert [r["political_interest"] for r in again] == [
        r["political_interest"] for r in attached]


def test_nemotron_text_includes_narrative_within_limit(nemotron_record):
    """T1-2: 관심도가 있는 레코드는 "[정치 관심도]" 줄 + 저관여 서술이
    들어가고 550자 상한 안에 든다. 관심도가 없는 레코드는 해당 측면이
    통째로 빠진다 (빈 라벨이 남지 않는다)."""
    low = dict(nemotron_record, political_interest="낮음")
    text = nemotron_persona_to_text(low)
    assert "[정치 관심도]" in text
    assert POLITICAL_INTEREST_NARRATIVES["낮음"] in text
    assert len(text) <= NEMOTRON_TEXT_MAX_CHARS

    bare = nemotron_persona_to_text(nemotron_record)
    assert "[정치 관심도]" not in bare
    assert "정치 관심도" not in bare

    # 명시적 인자가 레코드 키보다 우선한다 (build_persona_texts 경유용).
    text2 = nemotron_persona_to_text(
        dict(nemotron_record, political_interest="높음"),
        political_interest="낮음")
    assert POLITICAL_INTEREST_NARRATIVES["낮음"] in text2
    assert POLITICAL_INTEREST_NARRATIVES["높음"] not in text2


def test_manual_text_uses_narrative_not_label():
    """T1-2 (수동 모드): persona_to_text는 라벨("정치 관심도 낮음") 대신
    수준별 서술 문장을 붙인다. 다른 차원은 기존 "차원 값" 형식을 유지한다."""
    from core.persona import persona_to_text
    text = persona_to_text({"성별": "여성", "정치 관심도": "낮음"})
    assert "정치 관심도 낮음" not in text
    assert POLITICAL_INTEREST_NARRATIVES["낮음"] in text
    assert text.startswith("성별 여성, 정치 관심도: ")
    # 알 수 없는 수준은 쓰레기 서술을 붙이지 않고 기존 형식을 유지한다.
    assert persona_to_text({"정치 관심도": "???"}) == "정치 관심도 ???"
    assert political_interest_narrative("???") == ""


def test_sample_distribution_matches_reference():
    """T1-3 + T3-3 (분포 일치): 근거 분포로 n=5000을 시드 고정 샘플링하면
    수준별 실현 비율이 목표 분포와 최대 2%p 안에 든다."""
    counts = {lv: 0 for lv in LEVELS}
    for lv in sample_political_interests(5000, random.Random(42)):
        counts[lv] += 1
    for lv in LEVELS:
        actual = counts[lv] / 5000 * 100.0
        assert abs(actual - POLITICAL_INTEREST_DIST[lv]) <= 2.0, (
            f"{lv}: 실현 {actual:.2f}% vs 목표 "
            f"{POLITICAL_INTEREST_DIST[lv]}% (n=5000, seed=42)")


def test_interest_reaches_prompt_nemotron(q_holdout, nemotron_record):
    """T1-4 (프롬프트 도달, Nemotron): 관심도가 붙은 레코드의 프로필
    텍스트가 _build_dist_prompt 결과에 그대로 들어간다. 저관여·고관여
    프로필이 섞여 있으면 두 서술이 모두 프롬프트에 있다."""
    records = [
        dict(nemotron_record, pid="P00001", political_interest="낮음"),
        dict(nemotron_record, pid="P00002", political_interest="높음"),
    ]
    ctx = GenerationContext(provider_id="gemini", model="dummy",
                            persona_source="nemotron",
                            nemotron_records=records)
    ptexts = DistributionElicitationStrategy().persona_texts(
        ctx, records, random.Random(1))
    prompt = _build_dist_prompt([q_holdout], ptexts)
    assert "[정치 관심도]" in prompt
    assert POLITICAL_INTEREST_NARRATIVES["낮음"] in prompt
    assert POLITICAL_INTEREST_NARRATIVES["높음"] in prompt


def test_interest_reaches_prompt_manual(q_holdout):
    """T1-4 (프롬프트 도달, 수동): '정치 관심도' 차원이 있는 페르소나의
    서술이 프롬프트에 들어간다."""
    personas = [
        {"성별": "남성", "연령대": "20대", "정치 관심도": "낮음"},
        {"성별": "여성", "연령대": "30대", "정치 관심도": "높음"},
    ]
    ctx = GenerationContext(provider_id="gemini", model="dummy")
    ptexts = DistributionElicitationStrategy().persona_texts(
        ctx, personas, random.Random(1))
    prompt = _build_dist_prompt([q_holdout], ptexts)
    assert POLITICAL_INTEREST_NARRATIVES["낮음"] in prompt
    assert POLITICAL_INTEREST_NARRATIVES["높음"] in prompt


def test_generate_responses_manual_has_interest_column(
        q_holdout, persona_dims_legacy):
    """T1 (종단, 수동): 기존 프로젝트 persona_dims(차원 없음)로 생성해도
    폴백으로 '프로필_정치 관심도' 컬럼이 생기고 값은 수준 라벨만 있다.
    DEFAULT_PERSONA(차원 있음)인 경우도 같은 컬럼이 있다."""
    def stub(pid, prompt, model):
        n = max(_profile_count(prompt), 1)
        row = {"Q1": {"찬성": 0.7, "반대": 0.2, HOLDOUT: 0.1}}
        return json.dumps([row for _ in range(n)], ensure_ascii=False)

    svc = GenerationService()
    df = svc.generate_responses(
        [q_holdout], persona_dims_legacy, 10,
        provider_id="gemini", model="dummy",
        batch_size=5, seed=11, generate_fn=stub)
    assert "프로필_정치 관심도" in df.columns
    assert set(df["프로필_정치 관심도"].unique()) <= set(LEVELS)

    svc2 = GenerationService()
    df2 = svc2.generate_responses(
        [q_holdout], DEFAULT_PERSONA, 10,
        provider_id="gemini", model="dummy",
        batch_size=5, seed=11, generate_fn=stub)
    assert "프로필_정치 관심도" in df2.columns
    assert set(df2["프로필_정치 관심도"].unique()) <= set(LEVELS)


def test_generate_responses_nemotron_has_interest_column(q_holdout):
    """T1 (종단, Nemotron): 실제 발췌본 패널로 생성하면
    '프로필_정치 관심도' 컬럼이 생기고, 프롬프트에 관심도 줄이 들어간다.
    (발췌본을 쓰는 선택적 스모크 테스트 — 기본 테스트는 발췌본 없이 돈다.)"""
    seen = {"prompts": []}

    def stub(pid, prompt, model):
        seen["prompts"].append(prompt)
        n = max(_profile_count(prompt), 1)
        row = {"Q1": {"찬성": 0.7, "반대": 0.2, HOLDOUT: 0.1}}
        return json.dumps([row for _ in range(n)], ensure_ascii=False)

    svc = GenerationService()
    df = svc.generate_responses(
        [q_holdout], DEFAULT_PERSONA, 10,
        provider_id="gemini", model="dummy", persona_source="nemotron",
        batch_size=5, seed=7, generate_fn=stub)
    assert "프로필_정치 관심도" in df.columns
    assert set(df["프로필_정치 관심도"].unique()) <= set(LEVELS)
    assert seen["prompts"], "스텁이 프롬프트를 받지 못함"
    # 9차(#70): 문항별 유보 목표 추출 프롬프트는 **응답자 없이** 모집단
    # 분포만 묻는다 — 페르소나 프롬프트가 아니므로 관심도 줄이 없는 게 맞다.
    persona_prompts = [p for p in seen["prompts"]
                       if "[문항별 유보 목표 추정]" not in p]
    assert persona_prompts, "페르소나 프롬프트가 한 건도 없음"
    assert all("[정치 관심도]" in p for p in persona_prompts)


def test_same_seed_same_interest_assignment(q_holdout):
    """재개 재현성: 같은 시드로 두 번 생성하면 정치 관심도 부여가
    행 단위로 동일하다 (패널 생성 시점 1회 샘플링의 재현성)."""
    def stub(pid, prompt, model):
        n = max(_profile_count(prompt), 1)
        row = {"Q1": {"찬성": 0.7, "반대": 0.2, HOLDOUT: 0.1}}
        return json.dumps([row for _ in range(n)], ensure_ascii=False)

    dfs = []
    for _ in range(2):
        svc = GenerationService()
        dfs.append(svc.generate_responses(
            [q_holdout], DEFAULT_PERSONA, 10,
            provider_id="gemini", model="dummy", persona_source="nemotron",
            batch_size=5, seed=7, generate_fn=stub))
    assert (dfs[0]["프로필_정치 관심도"].tolist()
            == dfs[1]["프로필_정치 관심도"].tolist())


# ----------------------------------------------------------------------------
# C-1 회귀: C2 이전 체크포인트 차단 (버전 상향 1→2)
# ----------------------------------------------------------------------------
def test_old_checkpoint_version1_is_rejected(q_holdout, persona_dims_legacy):
    """C-1 회귀: C2 이전 형태의 체크포인트(기존 dims, 버전 1, 관심도
    컬럼 없는 행)는 버전 불일치로 차단된다. 지문은 C2 전후로 동일해
    diverged 판정이 안 되므로, _CHECKPOINT_VERSION 상향(1→2)이 차단의
    유일한 근거다. 재개가 허용되면 앞 배치는 관심도 없는 행, 뒷 배치는
    관심도 있는 행으로 섞인다."""
    def stub(pid, prompt, model):
        n = max(_profile_count(prompt), 1)
        row = {"Q1": {"찬성": 0.7, "반대": 0.2, HOLDOUT: 0.1}}
        return json.dumps([row for _ in range(n)], ensure_ascii=False)

    fp = build_checkpoint_fingerprint(
        [q_holdout], 10, batch_size=5, seed=11,
        provider_id="gemini", model="dummy",
        persona_source="manual", persona_dims=persona_dims_legacy)
    old_fp = dict(fp)
    old_fp["version"] = 1
    old_rows = [{"프로필_성별": "남성", "프로필_연령대": "20대",
                 "Q1": "찬성"} for _ in range(5)]
    ckpt = {"version": 1, "fingerprint": old_fp,
            "completed_batches": 1, "total_batches": 2,
            "rows": old_rows, "branch_blanked": {},
            "cache_misses": 0, "status": "partial"}
    assert checkpoint_matches(ckpt, fp) is False
    svc = GenerationService()
    with pytest.raises(ValueError, match="이어서 진행할 수 없습니다"):
        svc.generate_responses(
            [q_holdout], persona_dims_legacy, 10,
            provider_id="gemini", model="dummy",
            batch_size=5, seed=11, generate_fn=stub, checkpoint=ckpt)


# ----------------------------------------------------------------------------
# T2. 저관여 페르소나가 유보 쪽으로 답하는 경향 (분포 방향, 결정적 단정 아님)
# ----------------------------------------------------------------------------
def _holdout_rate(values) -> float:
    return sum(1 for v in values if v == HOLDOUT) / max(len(values), 1)


def test_sampler_preserves_direction(q_holdout):
    """T2-2 (샘플러 방향 보존 — LLM 없이 검증 가능한 핵심):
    고정된 추출 분포를 sample_from_elicited에 넣고 시드 고정으로
    n=2000씩 샘플링하면, 유보 보기에 더 큰 질량을 준 저관여용 분포의
    유보 선택 비율이 고관여용보다 10%p 이상 높고, 차이의 1.96 표준오차
    구간이 0을 포함하지 않는다. 이 테스트는 "추출 분포의 방향이 최종
    응답 분포에 보존되는가"만 본다."""
    qtype = get_question_type("single")
    low_probs = {"찬성": 0.35, "반대": 0.35, HOLDOUT: 0.30}
    high_probs = {"찬성": 0.475, "반대": 0.475, HOLDOUT: 0.05}
    n = 2000
    low = [qtype.sample_from_elicited(q_holdout, low_probs, random.Random(2))
           for _ in range(n)]
    # 두 분포의 샘플링은 독립 rng로 한다 (같은 시드 재사용 시 순서가 얽힌다).
    high = [qtype.sample_from_elicited(q_holdout, high_probs, random.Random(3))
            for _ in range(n)]
    p_low = _holdout_rate(low)
    p_high = _holdout_rate(high)
    assert p_low - p_high >= 0.10, (
        f"저관여 유보율 {p_low:.3f} vs 고관여 {p_high:.3f} (차이 10%p 미만)")
    se = math.sqrt(p_low * (1 - p_low) / n + p_high * (1 - p_high) / n)
    assert (p_low - p_high) - 1.96 * se > 0, "차이의 신뢰구간이 0을 포함함"


def _oracle_stub_factory():
    """T2-3용 스텁 LLM 오라클: 프롬프트 안의 관심도 서술을 읽어,
    저관여 프로필에는 유보 질량을 높게, 고관여 프로필에는 낮게 담은
    고정 JSON을 반환한다. 실제 LLM이 그렇게 답한다는 증거가 아니다 —
    배선(페르소나→프롬프트→추출→샘플링→집계)이 이어졌는지만 본다."""
    low_narr = POLITICAL_INTEREST_NARRATIVES["낮음"]
    high_narr = POLITICAL_INTEREST_NARRATIVES["높음"]

    def stub(pid, prompt, model):
        n = max(_profile_count(prompt), 1)
        if low_narr in prompt and high_narr not in prompt:
            row = {"Q1": {"찬성": 0.35, "반대": 0.35, HOLDOUT: 0.30}}
        elif high_narr in prompt and low_narr not in prompt:
            row = {"Q1": {"찬성": 0.475, "반대": 0.475, HOLDOUT: 0.05}}
        else:
            row = {"Q1": {"찬성": 0.45, "반대": 0.45, HOLDOUT: 0.10}}
        return json.dumps([row for _ in range(n)], ensure_ascii=False)

    return stub


def test_end_to_end_oracle_direction(q_holdout):
    """T2-3 (종단 연결 — 스텁 오라클): 관심도를 전부 낮음 / 전부 높음으로
    고정한 두 번의 generate_responses에서, 유보 보기 비율이 저관여 쪽이
    고관여 쪽보다 5%p 이상 높다. 실제 LLM 경향은 별도 벤치마크 검증 대상이다."""
    stub = _oracle_stub_factory()
    rates = {}
    for level in ("낮음", "높음"):
        dims = {"성별": {"남성": 50.0, "여성": 50.0},
                "연령대": {"20대": 50.0, "30대": 50.0},
                POLITICAL_INTEREST_DIM: {level: 100.0}}
        svc = GenerationService()
        df = svc.generate_responses(
            [q_holdout], dims, 100,
            provider_id="gemini", model="dummy",
            batch_size=5, seed=13, generate_fn=stub)
        assert set(df["프로필_정치 관심도"].unique()) == {level}
        rates[level] = _holdout_rate(df["Q1"].tolist())
    assert rates["낮음"] - rates["높음"] >= 0.05, (
        f"저관여 유보율 {rates['낮음']:.3f} vs 고관여 {rates['높음']:.3f}")


def test_structural_zero_interaction_recorded(q_holdout):
    """T2-4 (상호작용 기록): 저관여 고정 생성의 집계와 C0+C1 진단을 함께
    돌린다. 유보 보기가 1번이라도 출현했으면 구조적 0 플래그가 뜨지
    않는다. 플래그 자체가 이 테스트의 실패 조건은 아니다 — 여기서는
    출현한 보기에 플래그가 붙지 않음을 확인한다."""
    from core.diagnostics import diagnose

    stub = _oracle_stub_factory()
    dims = {"성별": {"남성": 50.0, "여성": 50.0},
            "연령대": {"20대": 50.0, "30대": 50.0},
            POLITICAL_INTEREST_DIM: {"낮음": 100.0}}
    svc = GenerationService()
    df = svc.generate_responses(
        [q_holdout], dims, 100,
        provider_id="gemini", model="dummy",
        batch_size=5, seed=13, generate_fn=stub)
    assert _holdout_rate(df["Q1"].tolist()) > 0
    estimated = (svc.last_estimation or {}).get("mean_estimated_probs") or {}
    findings = diagnose(df, [q_holdout], estimated=estimated)
    assert isinstance(findings, list)
    assert not [f for f in findings
                if "보기 미출현(구조적 0)" in str(f.get("문제", ""))
                and HOLDOUT in " ".join(str(v) for v in f.values())]


# ----------------------------------------------------------------------------
# T3. 외부 근거 수치가 코드·프롬프트에 정확히 반영됨
# ----------------------------------------------------------------------------
def test_reference_values_single_source():
    """T3-1 (단일 출처): 근거 5점·3수준 수치 리터럴이 구현 파일
    (config.py + core/*.py) 중 config.py에만 있다. 같은 수치가 다른
    곳에 하드코딩돼 있으면 실패한다. 출처 표기도 config 상수에 함께 있다."""
    root = Path(__file__).resolve().parent.parent
    impl_files = [root / "config.py"] + sorted((root / "core").glob("*.py"))
    assert (root / "config.py").is_file()
    for value in DIST_5_VALUES + DIST_3_VALUES:
        holders = [p for p in impl_files
                   if value in p.read_text(encoding="utf-8")]
        assert holders == [root / "config.py"], (
            f"수치 {value}의 정의 위치가 config.py만이 아님: {holders}")
    # 3수준이 5점 합산과 일치한다 (상수 간 내부 일관성).
    assert POLITICAL_INTEREST_DIST["높음"] == pytest.approx(
        POLITICAL_INTEREST_DIST_5["매우 관심이 있다"]
        + POLITICAL_INTEREST_DIST_5["상당히 관심이 있다"])
    assert POLITICAL_INTEREST_DIST["보통"] == pytest.approx(
        POLITICAL_INTEREST_DIST_5["다소 관심이 있다"])
    assert POLITICAL_INTEREST_DIST["낮음"] == pytest.approx(
        POLITICAL_INTEREST_DIST_5["별로 관심 없다"]
        + POLITICAL_INTEREST_DIST_5["전혀 관심 없다"])
    # 5점 합계 99.13 (잔차는 무응답/미상 — config 주석 참조).
    assert sum(POLITICAL_INTEREST_DIST_5.values()) == pytest.approx(99.13)
    assert "한국복지패널조사 2024" in POLITICAL_INTEREST_SOURCE
    assert "KOSIS 원표 직접 대조는 후속 과제" in POLITICAL_INTEREST_SOURCE


def test_reference_numbers_not_in_prompt(q_holdout):
    """T3-2 (수치의 프롬프트 포함 여부 — 결정: 포함하지 않음):
    분포 추출 프롬프트에는 수준+서술만 들어가고, 근거 분포 수치는
    들어가지 않는다. 수치는 페르소나 부여(샘플링)에만 반영된다."""
    personas = [
        {"성별": "남성", "연령대": "20대", "정치 관심도": "낮음"},
        {"성별": "여성", "연령대": "30대", "정치 관심도": "높음"},
        {"성별": "여성", "연령대": "40대", "정치 관심도": "보통"},
    ]
    ctx = GenerationContext(provider_id="gemini", model="dummy")
    ptexts = DistributionElicitationStrategy().persona_texts(
        ctx, personas, random.Random(1))
    prompt = _build_dist_prompt([q_holdout], ptexts)
    for value in DIST_5_VALUES + DIST_3_VALUES + ("20.2",):
        assert value not in prompt, f"분포 수치 {value}가 프롬프트에 들어감"
    assert POLITICAL_INTEREST_NARRATIVES["낮음"] in prompt
    assert POLITICAL_INTEREST_NARRATIVES["높음"] in prompt
    assert POLITICAL_INTEREST_NARRATIVES["보통"] in prompt


def test_gen_meta_carries_source(q_holdout, persona_dims_legacy):
    """T3-4 (출처 표기 유지): 생성 결과 메타(last_gen_meta)에 정치 관심도
    축의 근거 출처가 남아 있다."""
    def stub(pid, prompt, model):
        n = max(_profile_count(prompt), 1)
        row = {"Q1": {"찬성": 0.7, "반대": 0.2, HOLDOUT: 0.1}}
        return json.dumps([row for _ in range(n)], ensure_ascii=False)

    svc = GenerationService()
    svc.generate_responses(
        [q_holdout], persona_dims_legacy, 5,
        provider_id="gemini", model="dummy",
        batch_size=5, seed=11, generate_fn=stub)
    assert svc.last_gen_meta is not None
    assert svc.last_gen_meta.get("정치 관심도 근거") == POLITICAL_INTEREST_SOURCE


# ----------------------------------------------------------------------------
# T4. 외부 벤치마크 수치 부재 (가드 연계 — 중복 작성 금지)
# ----------------------------------------------------------------------------
def test_no_leak_via_shared_guard():
    """T4: work-c의 가드 모듈(test_brand_leak_guard.py) 스캔 헬퍼를
    import해 같은 검사를 실행한다. 가드 모듈이 없으면 실패한다
    (조용히 스킵하지 않는다 — fail-closed). 토큰 쌍은
    forbidden_tokens.txt에서 읽는다 (이 파일에 수치를 적지 않는다)."""
    try:
        from tests.test_brand_leak_guard import (
            load_forbidden_pairs, resolve_scan_root, resolve_tokens_path,
            scan_tree)
    except ImportError:
        try:
            from test_brand_leak_guard import (
                load_forbidden_pairs, resolve_scan_root, resolve_tokens_path,
                scan_tree)
        except ImportError as exc:
            pytest.fail(
                "가드 모듈(test_brand_leak_guard.py)을 찾을 수 없습니다. "
                "가드 파일이 tests/에 함께 있어야 합니다: " + str(exc))
    pairs = load_forbidden_pairs(resolve_tokens_path())
    assert pairs, "금지 토큰 쌍이 비어 있습니다."
    root = resolve_scan_root()
    found = scan_tree(root, pairs)
    assert not found, (
        "금지 토큰 쌍 근접 출현이 발견되었습니다: "
        + "; ".join(f"{p}: {[(h['label'], h['value']) for h in hits]}"
                    for p, hits in found))


def test_no_benchmark_word_in_new_code():
    """T4 (보조): C2로 새로 쓰거나 고친 구현 파일(config.py,
    core/persona.py, core/services.py, core/__init__.py)에 벤치마크
    조사명이 직접 언급되지 않는다. 수치 리터럴은 이 테스트에 적지 않는다."""
    root = Path(__file__).resolve().parent.parent
    for rel in ("config.py", "core/persona.py", "core/services.py",
                "core/__init__.py"):
        text = (root / rel).read_text(encoding="utf-8")
        assert "갤럽" not in text, f"{rel}에 벤치마크 조사명이 들어 있음"

"""청소년 프롬프트 변형 A/B/C (#32) — 성인 경로 무변경·누설 가드·지문 호환.

검증 대상 (설계 §7.2):
  T1 성인 프롬프트 **바이트 동일** + 문자열 SHA256 상수 고정
  T2 성인 + youth_prompt_variant != off → ValueError
  T3 청소년 + off → 프롬프트가 현행과 동일(블록 미부착)
  T4 청소년 + A/B/C → 블록 부착 · 금지어/숫자 0건
  T5 재개 지문 — 성인·청소년(off) 키 집합 불변, 청소년 A만 키 추가
  T6 캐시 키 — 변형이 다르면 추출 프롬프트(=캐시 키)가 다르다
  T7 회귀 — 성인 골든 해시 불변

`ADULT_GOLDEN_SHA256`(test_youth_mode_isolation)는 fake LLM이 프롬프트를
무시하므로 프롬프트 변경을 잡지 못한다. 그래서 프롬프트 불변은 여기
`ADULT_PROMPT_SHA256`(문자열 해시)으로 따로 못박는다.

실제 LLM 호출 없음 — generate_fn 주입(mock)만 쓴다. 비밀값·실측 응답 분포 없음.
"""
import hashlib
import json
import re

import pytest

import config
from core.services import GenerationService, build_checkpoint_fingerprint
from core.strategies import (GenerationContext, _build_dist_prompt,
                             _cache_key, build_dist_prompt)
from core.youth_persona import default_youth_dims
from core.youth_prompt import (YOUTH_PROMPT_BLOCKS, YOUTH_PROMPT_VARIANT_NAMES,
                               normalize_youth_prompt_variant,
                               youth_prompt_block)

# ----------------------------------------------------------------------------
# 픽스처
# ----------------------------------------------------------------------------
ADULT_QUESTIONS = [
    {"id": "Q1", "text": "정책 방향에 대한 생각은?", "type": "single",
     "options": ["찬성", "반대", "모르겠다"]},
    {"id": "Q2", "text": "다음 정책을 지지합니까?", "type": "single",
     "options": ["찬성", "반대", "모르겠다"]},
]
ADULT_PROFILES = ["50대 남성 · 서울 · 회사원", "30대 여성 · 부산 · 주부"]

YOUTH_OPTS = ["전혀 존중받지 못한다", "존중받지 못하는 편이다",
              "존중받는 편이다", "매우 존중 받는다"]
YOUTH_QUESTIONS = [
    {"id": "Q1", "text": "가정에서 나의 인권이 얼마나 존중받고 있다고 생각합니까? (가정)",
     "type": "single", "options": YOUTH_OPTS},
    {"id": "Q2", "text": "학교에서 나의 인권이 얼마나 존중받고 있다고 생각합니까? (학교)",
     "type": "single", "options": YOUTH_OPTS},
]
YOUTH_PROFILES = ["중학교 2학년 남학생 · 중소도시 · 양부모 · 성적 중 · 형편 중",
                  "고등학교 1학년 여학생 · 대도시 · 한부모 · 성적 상 · 형편 상"]

# #32 구현 직전(main e368199) 문자열 그대로 — 블록 도입이 성인 프롬프트를
# 건드리지 않았음을 바이트 수준에서 고정한다.
ADULT_PROMPT_SHA256 = (
    "6df4087abdb4e94bdbdadab1c52b05de68f3892597f64ae649394feedc987fe8")

# 블록에 절대 들어가면 안 되는 토큰 (설계 부록 A '금지어 검사 목록').
FORBIDDEN_TOKENS = ("존중", "매우 존중", "존중받는 편", "그런 편이다",
                    "그렇지 않은 편", "한 번도 없음", "참여",
                    "실측", "정답", "목표", "비율",
                    # 갤럽 회차번호 같은 벤치마크 식별자
                    "갤럽", "홀드아웃")

ADULT_DIMS = {"성별": {"남성": 50.0, "여성": 50.0},
              "지역": {"수도권": 50.0, "영남권": 50.0}}


def _adult_prompt(variant: str = "off") -> str:
    ctx = GenerationContext(provider_id="fake", model="fake-model",
                            youth_prompt_variant=variant)
    return build_dist_prompt(ctx, ADULT_QUESTIONS, ADULT_PROFILES)


def _youth_prompt(variant: str) -> str:
    ctx = GenerationContext(provider_id="fake", model="fake-model",
                            respondent_mode="youth",
                            youth_prompt_variant=variant)
    return build_dist_prompt(ctx, YOUTH_QUESTIONS, YOUTH_PROFILES)


def _profile_count(prompt: str) -> int:
    return len(re.findall(r"(?m)^\d+\.\s", prompt))


def fake_adult_generate(provider_id, prompt, model):
    n = _profile_count(prompt)
    dist = {"찬성": 0.5, "반대": 0.3, "모르겠다": 0.2}
    return json.dumps([{"Q1": dist, "Q2": dist} for _ in range(n)],
                      ensure_ascii=False)


def recording_generate(store: dict):
    """분포추출 프롬프트를 기록하는 fake LLM (캐시 키 검증용)."""
    def _fn(provider_id, prompt, model):
        store["prompt"] = prompt
        n = _profile_count(prompt)
        d = {YOUTH_OPTS[0]: 0.05, YOUTH_OPTS[1]: 0.10,
             YOUTH_OPTS[2]: 0.50, YOUTH_OPTS[3]: 0.35}
        return json.dumps([{"Q1": d, "Q2": d} for _ in range(n)],
                          ensure_ascii=False)
    return _fn


def _run_youth(variant: str = "off", n: int = 6, seed: int = 7, **kwargs):
    svc = GenerationService()
    seen: dict = {}
    df = svc.generate_responses(
        YOUTH_QUESTIONS, default_youth_dims(), n,
        provider_id="fake", model="fake-model",
        generate_fn=recording_generate(seen), seed=seed,
        persona_source="youth", youth_prompt_variant=variant, **kwargs)
    return svc, df, seen


# ----------------------------------------------------------------------------
# T1 — 성인 프롬프트 바이트 동일 + SHA256 고정
# ----------------------------------------------------------------------------
def test_adult_prompt_is_byte_identical_and_sha_fixed():
    expected = _build_dist_prompt(ADULT_QUESTIONS, ADULT_PROFILES)
    got = _adult_prompt("off")
    assert got == expected
    assert hashlib.sha256(got.encode("utf-8")).hexdigest() == ADULT_PROMPT_SHA256


def test_adult_prompt_unaffected_by_variant_field():
    """성인 컨텍스트에 변형 이름이 남아 있어도 프롬프트는 그대로다."""
    base = _adult_prompt("off")
    for variant in ("A", "B", "C"):
        assert _adult_prompt(variant) == base


def test_adult_prompt_has_no_block_markers():
    prompt = _adult_prompt("off")
    assert "청소년 모드" not in prompt
    assert "청소년 프로필 축 읽기" not in prompt


# ----------------------------------------------------------------------------
# T2 — 성인 + 비-off → ValueError (조용한 누설 금지)
# ----------------------------------------------------------------------------
@pytest.mark.parametrize("variant", ["A", "B", "C"])
def test_adult_generation_rejects_experimental_variant(variant):
    svc = GenerationService()
    with pytest.raises(ValueError):
        svc.generate_responses(
            ADULT_QUESTIONS, ADULT_DIMS, 5, provider_id="fake",
            model="fake-model", generate_fn=fake_adult_generate, seed=1,
            persona_source="manual", youth_prompt_variant=variant)


def test_adult_generation_allows_off_and_blank():
    for variant in ("off", "", None):
        svc = GenerationService()
        df = svc.generate_responses(
            ADULT_QUESTIONS, ADULT_DIMS, 5, provider_id="fake",
            model="fake-model", generate_fn=fake_adult_generate, seed=1,
            persona_source="manual", youth_prompt_variant=variant)
        assert len(df) == 5


def test_unknown_variant_is_rejected():
    with pytest.raises(ValueError):
        normalize_youth_prompt_variant("D")
    with pytest.raises(ValueError):
        youth_prompt_block("d1")
    svc = GenerationService()
    with pytest.raises(ValueError):
        svc.generate_responses(
            YOUTH_QUESTIONS, default_youth_dims(), 5, provider_id="fake",
            model="fake-model", generate_fn=fake_adult_generate, seed=1,
            persona_source="youth", youth_prompt_variant="D")


# ----------------------------------------------------------------------------
# T3 — 청소년 + off → 현행과 동일
# ----------------------------------------------------------------------------
def test_youth_off_prompt_equals_current_prompt():
    base = _build_dist_prompt(YOUTH_QUESTIONS, YOUTH_PROFILES)
    assert _youth_prompt("off") == base
    assert _youth_prompt("") == base
    assert youth_prompt_block("off") == ""
    assert youth_prompt_block(None) == ""


def test_youth_off_generation_uses_current_prompt():
    """off 조는 실제 생성에서도 블록 없이 현행 프롬프트를 쓴다."""
    _svc, _df, seen = _run_youth("off")
    assert "청소년 모드 —" not in seen["prompt"]
    assert "청소년 프로필 축 읽기" not in seen["prompt"]
    # 현행 프롬프트의 마지막 지시로 끝난다(블록이 뒤에 붙지 않았다).
    assert seen["prompt"].endswith(
        "- 프로필(연령·직업·지역 등)에 따라 현실적인 차이를 반영하세요.")


# ----------------------------------------------------------------------------
# T4 — 청소년 + A/B/C → 블록 부착 · 누설 0건
# ----------------------------------------------------------------------------
@pytest.mark.parametrize("variant", ["A", "B", "C"])
def test_youth_variant_attaches_block(variant):
    base = _build_dist_prompt(YOUTH_QUESTIONS, YOUTH_PROFILES)
    prompt = _youth_prompt(variant)
    assert prompt.startswith(base)
    assert prompt == f"{base}\n\n{YOUTH_PROMPT_BLOCKS[variant]}"
    assert "청소년 프로필 축 읽기" in prompt


@pytest.mark.parametrize("variant", ["A", "B", "C"])
def test_youth_block_has_no_digits_and_no_forbidden_tokens(variant):
    block = YOUTH_PROMPT_BLOCKS[variant]
    assert block
    assert re.findall(r"\d", block) == []
    hits = [tok for tok in FORBIDDEN_TOKENS if tok in block]
    assert hits == []


def test_youth_block_c_is_composition_of_a_and_b():
    a = YOUTH_PROMPT_BLOCKS["A"]
    b = YOUTH_PROMPT_BLOCKS["B"]
    c = YOUTH_PROMPT_BLOCKS["C"]
    assert len(c) > len(a) and len(c) > len(b)
    # C는 A·B의 본문과 장면 근거를 모두 포함한다.
    assert "응답 태도" in c and "척도 읽기" in c and "장면 근거" in c


def test_variant_registry_matches_config():
    assert set(config.YOUTH_PROMPT_VARIANTS) == set(YOUTH_PROMPT_VARIANT_NAMES)
    assert config.YOUTH_PROMPT_VARIANT_DEFAULT == "off"
    assert set(YOUTH_PROMPT_VARIANT_NAMES) == set(YOUTH_PROMPT_BLOCKS)


# ----------------------------------------------------------------------------
# T5 — 재개 지문: 기존 키 집합 불변, 청소년 비-off만 키 추가
# ----------------------------------------------------------------------------
def test_adult_fingerprint_keys_unchanged():
    fp = build_checkpoint_fingerprint(
        ADULT_QUESTIONS, 10, batch_size=5, seed=11,
        provider_id="fake", model="fake-model",
        persona_source="manual", persona_dims=ADULT_DIMS)
    assert "youth_prompt_variant" not in fp


def test_youth_off_fingerprint_has_no_variant_key():
    fp = build_checkpoint_fingerprint(
        YOUTH_QUESTIONS, 10, batch_size=5, seed=11,
        provider_id="fake", model="fake-model",
        persona_source="youth", persona_dims=default_youth_dims(),
        respondent_mode="youth", youth_prompt_variant="off")
    assert "youth_prompt_variant" not in fp
    # 변형 인자를 안 준 기존 호출과도 완전히 같은 지문이다(재개 호환).
    legacy = build_checkpoint_fingerprint(
        YOUTH_QUESTIONS, 10, batch_size=5, seed=11,
        provider_id="fake", model="fake-model",
        persona_source="youth", persona_dims=default_youth_dims())
    assert fp == legacy


@pytest.mark.parametrize("variant", ["A", "B", "C"])
def test_youth_variant_fingerprint_adds_key(variant):
    common = dict(questions=YOUTH_QUESTIONS, n=10, batch_size=5, seed=11,
                  provider_id="fake", model="fake-model",
                  persona_source="youth",
                  persona_dims=default_youth_dims(), respondent_mode="youth")
    fp_off = build_checkpoint_fingerprint(
        youth_prompt_variant="off", **common)
    fp_var = build_checkpoint_fingerprint(
        youth_prompt_variant=variant, **common)
    assert fp_var["youth_prompt_variant"] == variant
    assert set(fp_var) - set(fp_off) == {"youth_prompt_variant"}
    assert fp_var != fp_off


def test_youth_variant_checkpoint_resume_same_variant():
    svc = GenerationService()
    snapshots = []
    svc.generate_responses(
        YOUTH_QUESTIONS, default_youth_dims(), 10, provider_id="fake",
        model="fake-model", generate_fn=recording_generate({}), seed=21,
        persona_source="youth", youth_prompt_variant="A",
        checkpoint_cb=snapshots.append)
    first = snapshots[0]
    assert first["completed_batches"] == 1

    svc2 = GenerationService()
    df = svc2.generate_responses(
        YOUTH_QUESTIONS, default_youth_dims(), 10, provider_id="fake",
        model="fake-model", generate_fn=recording_generate({}), seed=21,
        persona_source="youth", youth_prompt_variant="A", checkpoint=first)
    assert len(df) == 10
    assert svc2.last_resume_info["resumed_batches"] == 1


def test_youth_checkpoint_is_not_resumed_across_variants():
    """다른 조(변형)의 체크포인트를 이어받지 않는다 — 조가 섞이면 라벨이 오염된다."""
    svc = GenerationService()
    snapshots = []
    svc.generate_responses(
        YOUTH_QUESTIONS, default_youth_dims(), 10, provider_id="fake",
        model="fake-model", generate_fn=recording_generate({}), seed=21,
        persona_source="youth", youth_prompt_variant="A",
        checkpoint_cb=snapshots.append)
    svc2 = GenerationService()
    with pytest.raises(ValueError):
        svc2.generate_responses(
            YOUTH_QUESTIONS, default_youth_dims(), 10, provider_id="fake",
            model="fake-model", generate_fn=recording_generate({}), seed=21,
            persona_source="youth", youth_prompt_variant="B",
            checkpoint=snapshots[0])


# ----------------------------------------------------------------------------
# T6 — 캐시 키: 변형이 다르면 추출 프롬프트(=캐시 키)가 다르다
# ----------------------------------------------------------------------------
def test_cache_key_differs_by_variant():
    prompts = {v: _youth_prompt(v) for v in ("off", "A", "B", "C")}
    keys = {v: _cache_key("fake", "fake-model", p) for v, p in prompts.items()}
    assert len(set(keys.values())) == len(keys)


def test_generation_prompt_carries_variant_into_cache():
    _svc, _df, seen_off = _run_youth("off")
    _svc2, _df2, seen_a = _run_youth("A")
    assert seen_off["prompt"] != seen_a["prompt"]
    assert _cache_key("fake", "fake-model", seen_off["prompt"]) != \
        _cache_key("fake", "fake-model", seen_a["prompt"])


# ----------------------------------------------------------------------------
# 결과 메타 — 조 라벨링 교차 확인(5단계)
# ----------------------------------------------------------------------------
def test_youth_meta_reports_variant():
    svc, _df, _seen = _run_youth("A")
    assert svc.last_gen_meta["청소년 프롬프트 변형"] == "A · 자기보고 극단 허용"
    assert "청소년 모드 고지" in svc.last_gen_meta


def test_youth_off_meta_reports_baseline():
    svc, _df, _seen = _run_youth("off")
    assert svc.last_gen_meta["청소년 프롬프트 변형"] == "off · 기준선 (현행)"


def test_adult_meta_has_no_variant_line():
    svc = GenerationService()
    svc.generate_responses(
        ADULT_QUESTIONS, ADULT_DIMS, 5, provider_id="fake",
        model="fake-model", generate_fn=fake_adult_generate, seed=3)
    assert "청소년 프롬프트 변형" not in svc.last_gen_meta


# ----------------------------------------------------------------------------
# T7 — 회귀: 성인 골든 해시 불변
# ----------------------------------------------------------------------------
def test_adult_golden_hash_unchanged_by_variant_feature():
    from tests.test_youth_mode_isolation import (ADULT_DIMS as GOLD_DIMS,
                                                ADULT_GOLDEN_SHA256,
                                                ADULT_QUESTIONS as GOLD_Q,
                                                fake_adult_generate as gold_fn)
    svc = GenerationService()
    df = svc.generate_responses(
        GOLD_Q, GOLD_DIMS, 30, provider_id="fake", model="fake-model",
        generate_fn=gold_fn, seed=12345)
    payload = df.to_csv(index=True, lineterminator="\n").encode("utf-8")
    assert hashlib.sha256(payload).hexdigest() == ADULT_GOLDEN_SHA256

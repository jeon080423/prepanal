"""청소년 프롬프트 변형 A/B/C (#32) — 성인 경로 무변경·누설 가드·지문 호환.

검증 대상 (설계 §7.2):
  T1 성인 프롬프트 **바이트 동일** + 문자열 SHA256 상수 고정
  T2 성인 + youth_prompt_variant != off → ValueError
  T3 청소년 + off → 프롬프트가 현행과 동일(블록 미부착)
  T4 청소년 + A/B/C → 블록 부착 · 금지어/숫자 0건
  T5 재개 지문 — 성인·청소년(off) 키 집합 불변, 청소년 A만 키 추가
  T6 캐시 키 — 변형이 다르면 추출 프롬프트(=캐시 키)가 다르다
  T7 회귀 — 성인 골든 해시 불변

장면 생성 2단계 (이슈 #34, `SA`):
  T-S1 성인·청소년(off) 프롬프트 불변 (T1 확장 — SA 변형이 섞이지 않는다)
  T-S2 SA 블록·1단계·2단계 문구에 숫자·보기 라벨·판정 용어 0건
  T-S3 배치당 장면 1콜 + 분포 1콜 (프롬프트로 구분해 카운트)
  T-S4 장면 형식 오류는 재시도, 3회 실패는 예외 (조용한 폴백 없음)
  T-S5 장면 개수 불일치·빈 값·길이 초과·금지어 → ValueError
  T-S6 지문 — A 체크포인트로 SA 재개 차단, SA 자체 재개 허용
  T-S7 재개 캐시 — 세션 캐시를 비우고 재개해도 완료 배치 재호출 0(장면 포함)
  T-S8 CSV 열 — SA만 `장면` 열 추가, A·off·성인 열 집합 불변
  T-S9 1단계 프롬프트에 학교급·학년이 응답자별로 들어간다
  T-S10 리포트 도구의 SA 인식·`--baseline`·병목선은 test_youth_ab_report.py
  T-S11 1단계 원칙 — 큰 사건 창작 금지 유지 + 일상적 마찰 허용 명시
  T-S16 1단계 — 학교급·학년 생활 맥락 템플릿(세 학교급·학년 단계·세 생활 축)
  T-S17 1단계 — 마찰은 비율 문구가 아니라 묶음 배정으로 정해진다
  T-S18 1단계 — `S` 동결본(SHA256) · `SA`와 문구 분리 · 실행 경로별 본문
  T-S19 1단계 — 학교급별 대접 방향(초 > 중 > 고) 교정 문구
  T-S20 1단계 — 묶음 마찰 배정 결정성·자리 회전·첫 번째 제외
  T-S21 1단계 — 배정 블록은 `SA`에만 붙고 `S`는 바이트 동일
  T-S22 1단계 — 마찰 배정 주기 10%(두 묶음에 한 번)
  T-S23 1단계 — 학교급 서술 재배분(초 따뜻함·중등은 고등보다 부드럽게)
  T-S24 1단계 — 중등 학교 축 누르기·고등 과냉 완화
  T-S25 1단계 — 고등 부정 프레임 제거·상위 보기 상향·온라인 순서 보정

A 블록 제거 교차 (이슈 #38, `S`):
  T-S12 S 블록 = 공통 접두 + S 전용 장면 근거(2단계) — A 본문·A 참조 문구 0건
  T-S13 S도 배치당 장면 1콜 + 분포 1콜이고 `장면` 열이 붙는다
  T-S14 조 간 체크포인트 차단 — A·SA 체크포인트를 S로 이어받지 않고 S는 자기를 이어받는다
  T-S15 리포트 도구의 S 인식·교차 진단 표시·선택 제외는 test_youth_ab_report.py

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
from core.youth_prompt import (YOUTH_PROMPT_A, YOUTH_PROMPT_BLOCKS,
                               YOUTH_PROMPT_S_SCENE_USE, YOUTH_PROMPT_SCENE_GEN,
                               YOUTH_PROMPT_SCENE_GEN_S, YOUTH_PROMPT_SCENE_USE,
                               YOUTH_PROMPT_SHARED,
                               YOUTH_PROMPT_VARIANT_NAMES, YOUTH_SCENE_VARIANTS,
                               YOUTH_SCENE_FRICTION_ORDINALS,
                               YOUTH_SCENE_FRICTION_PERIOD,
                               YOUTH_SCENE_MAX_CHARS, build_scene_prompt,
                               is_scene_variant, normalize_youth_prompt_variant,
                               scene_friction_block, scene_friction_plan,
                               scene_friction_slot, scene_gen_text,
                               scene_school_level, validate_scenes,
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
                    # 판정 용어 (업체명 리터럴은 공개 레포에 두지 않는다)
                    "홀드아웃")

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
    for variant in ("A", "B", "C", "S", "SA"):
        assert _adult_prompt(variant) == base


def test_adult_prompt_has_no_block_markers():
    prompt = _adult_prompt("off")
    assert "청소년 모드" not in prompt
    assert "청소년 프로필 축 읽기" not in prompt


# ----------------------------------------------------------------------------
# T2 — 성인 + 비-off → ValueError (조용한 누설 금지)
# ----------------------------------------------------------------------------
@pytest.mark.parametrize("variant", ["A", "B", "C", "S", "SA"])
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
@pytest.mark.parametrize("variant", ["A", "B", "C", "S", "SA"])
def test_youth_variant_attaches_block(variant):
    base = _build_dist_prompt(YOUTH_QUESTIONS, YOUTH_PROFILES)
    prompt = _youth_prompt(variant)
    assert prompt.startswith(base)
    assert prompt == f"{base}\n\n{YOUTH_PROMPT_BLOCKS[variant]}"
    assert "청소년 프로필 축 읽기" in prompt


@pytest.mark.parametrize("variant", ["A", "B", "C", "S", "SA"])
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


@pytest.mark.parametrize("variant", ["A", "B", "C", "S", "SA"])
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
    prompts = {v: _youth_prompt(v) for v in ("off", "A", "B", "C", "S", "SA")}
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


# ===========================================================================
# 장면 생성 2단계 (이슈 #34, `SA`) — T-S1 ~ T-S9
#
# 실제 LLM 호출 없음. SceneAwareLLM이 장면 프롬프트와 분포 프롬프트를
# 구분해 응답하고 호출 수를 센다. 장면 문구·수치는 전부 가짜다.
# ===========================================================================
SCENE_TEXT = ("아침에 어머니가 오늘 준비물은 챙겼는지 물었고, 점심때 친구와 "
              "급식 줄에 서서 어제 본 영상을 이야기했다.")


class SceneAwareLLM:
    """장면 프롬프트(`YOUTH_PROMPT_SCENE_GEN`으로 시작)와 분포 프롬프트를 구분."""

    def __init__(self, scene_text=None):
        self.scene_calls = 0
        self.dist_calls = 0
        self.scene_prompts: list[str] = []
        self.dist_prompts: list[str] = []
        self._scene_text = scene_text or (lambda i: f"{SCENE_TEXT} ({i}번 학생)")

    @staticmethod
    def _dist_payload(n: int) -> str:
        d = {YOUTH_OPTS[0]: 0.05, YOUTH_OPTS[1]: 0.10,
             YOUTH_OPTS[2]: 0.50, YOUTH_OPTS[3]: 0.35}
        return json.dumps([{"Q1": dict(d), "Q2": dict(d)} for _ in range(n)],
                          ensure_ascii=False)

    def __call__(self, provider_id, prompt, model):
        n = _profile_count(prompt)
        if prompt.startswith((YOUTH_PROMPT_SCENE_GEN,
                              YOUTH_PROMPT_SCENE_GEN_S)):
            self.scene_calls += 1
            self.scene_prompts.append(prompt)
            return json.dumps(
                [{"장면": self._scene_text(i + 1)} for i in range(n)],
                ensure_ascii=False)
        self.dist_calls += 1
        self.dist_prompts.append(prompt)
        return self._dist_payload(n)


def _run_youth_llm(variant: str, n: int = 5, seed: int = 7, llm=None, **kwargs):
    llm = llm or SceneAwareLLM()
    svc = GenerationService()
    df = svc.generate_responses(
        YOUTH_QUESTIONS, default_youth_dims(), n,
        provider_id="fake", model="fake-model", generate_fn=llm, seed=seed,
        persona_source="youth", youth_prompt_variant=variant, **kwargs)
    return svc, df, llm


# ---------------------------------------------------------------------------
# T-S1 — 성인·청소년(off) 프롬프트 불변 (SA 변형이 섞이지 않는다)
# ---------------------------------------------------------------------------
def test_scene_feature_leaves_adult_and_youth_off_prompts_unchanged():
    adult = _adult_prompt("off")
    assert hashlib.sha256(adult.encode("utf-8")).hexdigest() == ADULT_PROMPT_SHA256
    # 성인 컨텍스트에 SA·S가 남아 있어도 문자열은 그대로다.
    assert _adult_prompt("SA") == adult
    assert _adult_prompt("S") == adult
    # 청소년 off는 현행 프롬프트 그대로(장면 블록·문구 없음).
    base = _build_dist_prompt(YOUTH_QUESTIONS, YOUTH_PROFILES)
    assert _youth_prompt("off") == base
    assert "[하루 장면]" not in base


# ---------------------------------------------------------------------------
# T-S2 — SA 블록·1단계·2단계 문구에 숫자·보기 라벨·판정 용어 0건
# ---------------------------------------------------------------------------
def test_scene_prompt_texts_have_no_digits_or_leak_tokens():
    for text in (YOUTH_PROMPT_SCENE_GEN, YOUTH_PROMPT_SCENE_USE,
                 YOUTH_PROMPT_S_SCENE_USE, YOUTH_PROMPT_BLOCKS["SA"],
                 YOUTH_PROMPT_BLOCKS["S"]):
        assert text
        assert re.findall(r"\d", text) == []
        hits = [tok for tok in FORBIDDEN_TOKENS if tok in text]
        assert hits == []


# T-S11 — 1단계 원칙: 극단 사건 창작 금지는 유지, 일상적 마찰은 드문 일로 절제
def test_scene_prompt_allows_everyday_friction_keeps_extreme_event_ban():
    """#40 — 마찰 허용(#36)은 유지하되 빈도·강도를 절제한다."""
    text = YOUTH_PROMPT_SCENE_GEN
    # 큰 사건 창작 금지 문구는 그대로 남아 있다.
    assert "지어내지 마세요" in text
    for extreme in ("질병", "이혼", "전학", "학대"):
        assert extreme in text
    # 마찰은 있을 수 있으나 "흔한 일"이 아니라고 못박는다.
    assert "흔한 일이 아닙니다" in text
    # 정도·빈도를 학생마다 달리 적으라는 지시는 남아 있다.
    assert "마찰" in text


def test_scene_use_block_is_added_on_top_of_a():
    sa = YOUTH_PROMPT_BLOCKS["SA"]
    a = YOUTH_PROMPT_BLOCKS["A"]
    # A 블록은 한 글자도 고치지 않고 그대로 앞에 온다.
    assert sa.startswith(a)
    assert YOUTH_PROMPT_SCENE_USE in sa
    assert sa == f"{a}\n\n{YOUTH_PROMPT_SCENE_USE}"


def test_is_scene_variant_flags_scene_arms():
    # 장면 2단계를 쓰는 조는 SA와 S 둘뿐이다(이슈 #34·#38).
    assert YOUTH_SCENE_VARIANTS == frozenset({"SA", "S"})
    for name in ("SA", "sa", "S", "s"):
        assert is_scene_variant(name) is True
    for other in ("off", "A", "B", "C", "", None):
        assert is_scene_variant(other) is False
    with pytest.raises(ValueError):
        is_scene_variant("D")


# ---------------------------------------------------------------------------
# T-S3 — 배치당 장면 1콜 + 분포 1콜
# ---------------------------------------------------------------------------
def test_sa_makes_one_scene_and_one_dist_call_per_batch():
    svc, df, llm = _run_youth_llm("SA", n=6)   # 5 + 1 → 2배치
    assert llm.scene_calls == 2
    assert llm.dist_calls == 2
    assert len(llm.scene_prompts) == 2
    # 분포 프롬프트에 장면이 붙고 2단계 문구가 뒤에 온다(블록은 A 뒤).
    assert "[하루 장면]" in llm.dist_prompts[0]
    assert YOUTH_PROMPT_SCENE_USE in llm.dist_prompts[0]
    # 메타 2줄
    assert svc.last_gen_meta["2단계 장면"] == "사용"
    assert "회" in svc.last_gen_meta["장면 호출"]


@pytest.mark.parametrize("variant", ["off", "A", "B", "C"])
def test_non_scene_variants_make_no_scene_calls(variant):
    svc, df, llm = _run_youth_llm(variant, n=5)
    assert llm.scene_calls == 0
    assert llm.dist_calls == 1
    assert "2단계 장면" not in svc.last_gen_meta
    assert "장면 호출" not in svc.last_gen_meta
    assert "[하루 장면]" not in llm.dist_prompts[0]


# ---------------------------------------------------------------------------
# T-S4 — 형식 오류는 재시도, 3회 실패는 예외 (조용한 폴백 없음)
# ---------------------------------------------------------------------------
def test_scene_format_error_retries_then_raises_without_fallback():
    llm = SceneAwareLLM(scene_text=lambda i: "")
    with pytest.raises(ValueError):
        _run_youth_llm("SA", n=5, llm=llm)
    assert llm.scene_calls == 3      # 최대 3회 재시도
    assert llm.dist_calls == 0       # 폴백으로 A 분포를 뽑지 않는다


def test_scene_json_error_is_retried():
    calls = {"n": 0}

    def flaky(provider_id, prompt, model):
        n = _profile_count(prompt)
        calls["n"] += 1
        if prompt.startswith(YOUTH_PROMPT_SCENE_GEN):
            if calls["n"] == 1:
                return "장면을 만들 수 없습니다"      # JSON 아님
            return json.dumps([{"장면": SCENE_TEXT} for _ in range(n)],
                              ensure_ascii=False)
        d = {YOUTH_OPTS[0]: 0.1, YOUTH_OPTS[1]: 0.2,
             YOUTH_OPTS[2]: 0.4, YOUTH_OPTS[3]: 0.3}
        return json.dumps([{"Q1": dict(d), "Q2": dict(d)} for _ in range(n)],
                          ensure_ascii=False)

    svc, df, _ = _run_youth_llm("SA", n=5, llm=flaky)
    assert len(df) == 5
    assert calls["n"] == 3           # 장면 2회 + 분포 1회


# ---------------------------------------------------------------------------
# T-S5 — 장면 검증 (개수·빈 값·길이·금지어)
# ---------------------------------------------------------------------------
def test_validate_scenes_accepts_valid_payload():
    assert validate_scenes([{"장면": SCENE_TEXT}], 1) == [SCENE_TEXT]


@pytest.mark.parametrize("parsed,expected", [
    ([], 1),                                   # 개수 부족
    ([{"장면": SCENE_TEXT}], 2),                # 개수 불일치
    ([{"장면": "   "}], 1),                     # 빈 값
    ([{"장면": None}], 1),                      # 빈 값(None)
    (["문자열"], 1),                            # 객체 아님
    ([{"장면": "가" * (YOUTH_SCENE_MAX_CHARS + 1)}], 1),   # 길이 초과
    ([{"장면": "우리 집은 늘 실측 분포와 같았다."}], 1),    # 금지어
    ([{"장면": "부모님은 늘 매우 존중 하셨다."}], 1),       # 보기 라벨
])
def test_validate_scenes_rejects_violations(parsed, expected):
    with pytest.raises(ValueError):
        validate_scenes(parsed, expected)


# ---------------------------------------------------------------------------
# T-S6 — 지문: A로 SA 재개 차단, SA는 SA 재개 허용
# ---------------------------------------------------------------------------
def test_a_checkpoint_is_not_resumed_as_sa():
    snaps: list = []
    _run_youth_llm("A", n=10, seed=31, checkpoint_cb=snaps.append)
    assert snaps[0]["completed_batches"] == 1
    with pytest.raises(ValueError):
        _run_youth_llm("SA", n=10, seed=31, checkpoint=snaps[0])


def test_sa_checkpoint_resumes_itself():
    snaps: list = []
    _run_youth_llm("SA", n=10, seed=31, checkpoint_cb=snaps.append)
    svc, df, _ = _run_youth_llm("SA", n=10, seed=31, checkpoint=snaps[0])
    assert svc.last_resume_info["resumed_batches"] == 1
    assert len(df) == 10


def test_sa_fingerprint_only_adds_variant_key():
    common = dict(questions=YOUTH_QUESTIONS, n=10, batch_size=5, seed=11,
                  provider_id="fake", model="fake-model",
                  persona_source="youth",
                  persona_dims=default_youth_dims(), respondent_mode="youth")
    fp_off = build_checkpoint_fingerprint(youth_prompt_variant="off", **common)
    fp_sa = build_checkpoint_fingerprint(youth_prompt_variant="SA", **common)
    assert fp_sa["youth_prompt_variant"] == "SA"
    assert set(fp_sa) - set(fp_off) == {"youth_prompt_variant"}
    # 성인 지문 키 집합은 변함없다.
    fp_adult = build_checkpoint_fingerprint(
        ADULT_QUESTIONS, 10, batch_size=5, seed=11, provider_id="fake",
        model="fake-model", persona_source="manual", persona_dims=ADULT_DIMS)
    assert "youth_prompt_variant" not in fp_adult


# ---------------------------------------------------------------------------
# T-S7 — 재개 캐시: 세션 캐시를 비우고 재개해도 완료 배치 재호출 0
# ---------------------------------------------------------------------------
def test_resume_replays_scene_and_dist_without_llm_calls():
    snaps: list = []
    svc1, df1, llm1 = _run_youth_llm("SA", n=10, seed=41,
                                     checkpoint_cb=snaps.append)
    assert llm1.scene_calls == 2 and llm1.dist_calls == 2   # 2배치
    # 새 서비스·빈 세션 캐시로 재개 (세션 중단 재현)
    svc2, df2, llm2 = _run_youth_llm("SA", n=10, seed=41,
                                     checkpoint=snaps[0])
    # 완료 배치(장면+분포)는 캐시 적중 → 남은 1배치만 호출
    assert llm2.scene_calls == 1 and llm2.dist_calls == 1
    assert svc2.last_resume_info["cache_misses"] == 0
    assert df1.equals(df2)


# ---------------------------------------------------------------------------
# T-S8 — CSV 열: SA만 '장면', A·off·성인 열 집합 불변
# ---------------------------------------------------------------------------
def test_scene_column_is_added_only_for_sa():
    svc, df, _ = _run_youth_llm("SA", n=5)
    cols = df.columns.tolist()
    assert "장면" in cols
    profile_cols = [c for c in cols if c.startswith("프로필_")]
    assert cols.index("장면") == len(profile_cols)     # 프로필 바로 뒤
    assert df["장면"].map(lambda v: bool(str(v).strip())).all()

    for variant in ("off", "A", "B", "C"):
        _svc, df2, _llm = _run_youth_llm(variant, n=5)
        assert "장면" not in df2.columns
        assert set(df2.columns) == set(cols) - {"장면"}

    adult = GenerationService().generate_responses(
        ADULT_QUESTIONS, ADULT_DIMS, 5, provider_id="fake",
        model="fake-model", generate_fn=fake_adult_generate, seed=3)
    assert "장면" not in adult.columns


# ---------------------------------------------------------------------------
# T-S9 — 1단계 프롬프트에 학교급·학년이 응답자별로 들어간다
# ---------------------------------------------------------------------------
def test_scene_prompt_names_school_level_and_grade_per_respondent():
    import random as _random
    from core.youth_persona import sample_youth_personas

    personas = sample_youth_personas(default_youth_dims(), 5, _random.Random(5))
    prompt = build_scene_prompt(personas)
    assert prompt.startswith(YOUTH_PROMPT_SCENE_GEN)
    lines = prompt.splitlines()
    for i, persona in enumerate(personas, start=1):
        line = next(l for l in lines if l.startswith(f"{i}. "))
        assert f"학교급: {persona['학교급']}" in line
        assert f"학년: {persona['학년']}" in line

    # 실제 생성 경로에서도 각 배치의 장면 프롬프트에 학교급·학년이 있다.
    _svc, _df, llm = _run_youth_llm("SA", n=6)
    for scene_prompt in llm.scene_prompts:
        assert "학교급: " in scene_prompt
        assert "학년: " in scene_prompt


# ===========================================================================
# A 블록 제거 교차 (이슈 #38, `S`) — T-S12 ~ T-S14
#
# `S`는 `SA`와 같은 1단계 장면 생성·2단계 분포추출을 쓰되 A 블록만 뺀
# 진단 조다. 아래 검사는 그 “A만 빠졌다”를 문자열·호출 수·지문으로 못박는다.
# ===========================================================================
def test_cross_s_block_is_shared_plus_scene_use_without_a():
    s = YOUTH_PROMPT_BLOCKS["S"]
    assert s == f"{YOUTH_PROMPT_SHARED}\n\n{YOUTH_PROMPT_S_SCENE_USE}"
    assert s.startswith(YOUTH_PROMPT_SHARED)
    # A 본문은 한 글자도 들어가지 않는다 — '전제 금지' 압박이 빠진다.
    assert YOUTH_PROMPT_A not in s
    assert "응답 태도" not in s            # A 블록 제목
    assert "전제하지 마세요" not in s       # A의 '전제 금지' 문구
    # A가 없으므로 A와의 화해 문구도 붙지 않는다(참조가 성립하지 않는다).
    assert "앞에서" not in s
    assert YOUTH_PROMPT_SCENE_USE not in s


def test_cross_s_differs_from_sa_by_the_a_block_only():
    s = YOUTH_PROMPT_BLOCKS["S"]
    sa = YOUTH_PROMPT_BLOCKS["SA"]
    # 공통 접두는 같다 — 두 조의 차이는 A와 그에 대한 화해 문구로 한정된다.
    assert s.startswith(YOUTH_PROMPT_SHARED)
    assert sa.startswith(YOUTH_PROMPT_SHARED)
    assert s != sa
    # 두 조 모두 장면을 근거로 쓰라는 지시의 공통 부분은 갖는다.
    for token in ("장면에 적힌 이 학생의 경험",
                  "일반 인상으로 채우지 마세요"):
        assert token in s and token in sa
    assert YOUTH_PROMPT_A in sa
    assert YOUTH_PROMPT_A not in s


def test_cross_s_is_registered_in_config():
    assert config.YOUTH_PROMPT_VARIANTS["S"] == "장면 2단계 (A 제거)"
    assert normalize_youth_prompt_variant("s") == "S"
    assert normalize_youth_prompt_variant(" S ") == "S"
    assert is_scene_variant("S") is True


# ---------------------------------------------------------------------------
# T-S13 — 배치당 장면 1콜 + 분포 1콜, '장면' 열, 5단계 메타
# ---------------------------------------------------------------------------
def test_cross_s_makes_one_scene_and_one_dist_call_per_batch():
    svc, df, llm = _run_youth_llm("S", n=6)     # 5 + 1 → 2배치
    assert llm.scene_calls == 2
    assert llm.dist_calls == 2
    assert "[하루 장면]" in llm.dist_prompts[0]
    assert YOUTH_PROMPT_S_SCENE_USE in llm.dist_prompts[0]
    assert YOUTH_PROMPT_A not in llm.dist_prompts[0]
    assert svc.last_gen_meta["청소년 프롬프트 변형"] == "S · 장면 2단계 (A 제거)"
    assert svc.last_gen_meta["2단계 장면"] == "사용"


def test_cross_s_adds_scene_column():
    _svc, df, _llm = _run_youth_llm("S", n=5)
    cols = df.columns.tolist()
    assert "장면" in cols
    profile_cols = [c for c in cols if c.startswith("프로필_")]
    assert cols.index("장면") == len(profile_cols)     # 프로필 바로 뒤
    assert df["장면"].map(lambda v: bool(str(v).strip())).all()


# ---------------------------------------------------------------------------
# T-S14 — 지문: A·SA 체크포인트로 S 재개 차단, S는 S 재개 허용
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("other", ["A", "SA"])
def test_cross_s_checkpoint_is_not_resumed_from_other_arms(other):
    snaps: list = []
    _run_youth_llm(other, n=10, seed=31, checkpoint_cb=snaps.append)
    with pytest.raises(ValueError):
        _run_youth_llm("S", n=10, seed=31, checkpoint=snaps[0])


def test_cross_s_checkpoint_resumes_itself():
    snaps: list = []
    _run_youth_llm("S", n=10, seed=31, checkpoint_cb=snaps.append)
    svc, df, _ = _run_youth_llm("S", n=10, seed=31, checkpoint=snaps[0])
    assert svc.last_resume_info["resumed_batches"] == 1
    assert len(df) == 10


# ===========================================================================
# 학교급·학년 템플릿 + 마찰 절제 (이슈 #40, `SA` v3) — T-S16 ~ T-S18
#
# 1단계 장면 생성 본문을 두 축으로 고쳤다. (1) 학교급·학년별 생활 맥락
# 템플릿으로 장면이 학교급·학년 축을 통과하게 하고, (2) #36의 "마찰은 흔한
# 경험" 문구를 "드문 일"로 되돌려 빈도·강도를 절제한다. `S`는 동결 조다.
# ===========================================================================
SCENE_GEN_S_SHA256 = (
    "c6c4d293cad88ae93e11807598a1a5cf70d93500dc36a3ac773e3a70094658bb"
)


def test_scene_prompt_has_school_level_and_grade_templates():
    """T-S16 — 세 학교급·학년 단계·세 생활 축이 1단계 본문에 있다."""
    text = YOUTH_PROMPT_SCENE_GEN
    assert "[학교급·학년별 생활 맥락]" in text
    # 각 학교급이 자기 줄을 갖는다(한 줄 요약이 아니라 학교급별 블록).
    for level in ("초등학교", "중학교", "고등학교"):
        assert f"- {level}:" in text
    # 같은 학교급 안에서도 학년 단계가 갈린다.
    for stage in ("중간 학년", "마지막 학년", "초반 학년"):
        assert stage in text
    # 가정·학교·온라인 세 생활 축이 원칙으로 들어간다.
    for token in ("가정에서는", "학교에서는", "온라인에서는"):
        assert token in text
    # 권리 존중 체감·자율성·참여를 장면에 통과시키는 지시.
    for token in ("어떻게 듣고", "스스로 정할 수 있는 일", "의견이 어떻게 반영",
                  "의견을 물을 때", "맡은 역할"):
        assert token in text
    # 템플릿을 그대로 옮기면 학교급 안 개인차가 죽는다 — 학생 조건에 맞게
    # 바꾸라고 명시한다.
    assert "그대로 옮겨 적지 말고" in text


def test_scene_prompt_assigns_friction_by_batch_rule():
    """T-S17 — 마찰은 비율 문구가 아니라 묶음 배정으로 정해진다(이슈 #42).

    "다섯 명에 한 명을 넘지 않게, 대개는 없게" 같은 비율 문구는 실행마다 0으로
    수렴했으므로, 어느 학생에 넣을지를 배정 블록이 지정한다.
    """
    text = YOUTH_PROMPT_SCENE_GEN
    # 본문은 마찰이 드문 일임을 밝히고, 배정 블록을 가리킨다.
    assert "흔한 일이 아닙니다" in text
    assert "[묶음 내 마찰 배정]" in text
    assert "배정에서 빠진 학생" in text
    # 강도: 가벼운 잔소리·짧은 다툼 수준으로 낮춘다(#50에서 빈도 표현 허용).
    assert "강도는 가볍게" in text
    assert "잔소리" in text
    assert "사소한 다툼" in text
    assert "공격적인 언행이나 모욕으로 키우지 마세요" in text
    # #36의 과보정 문구(전원 마찰 유도)는 사라진다.
    assert "흔한 경험입니다" not in text
    assert "빼지 마세요" not in text
    # 비율 문구로 되돌아가면 다시 0으로 수렴한다 — 비율 어구를 두지 않는다.
    assert "대개는 한 명도 없게" not in text
    assert "한 명을 넘지 않게" not in text


def test_s_scene_prompt_is_frozen_and_diverges_from_sa():
    """T-S18 — `S` 동결본은 바이트 동일, `SA`는 새 본문을 쓴다."""
    assert hashlib.sha256(
        YOUTH_PROMPT_SCENE_GEN_S.encode("utf-8")).hexdigest() == SCENE_GEN_S_SHA256
    assert scene_gen_text("S") == YOUTH_PROMPT_SCENE_GEN_S
    assert scene_gen_text("s") == YOUTH_PROMPT_SCENE_GEN_S
    assert scene_gen_text("SA") == YOUTH_PROMPT_SCENE_GEN
    assert YOUTH_PROMPT_SCENE_GEN_S != YOUTH_PROMPT_SCENE_GEN

    import random as _random
    from core.youth_persona import sample_youth_personas

    personas = sample_youth_personas(default_youth_dims(), 5, _random.Random(7))
    s_prompt = build_scene_prompt(personas, "S")
    sa_prompt = build_scene_prompt(personas, "SA")
    assert s_prompt.startswith(YOUTH_PROMPT_SCENE_GEN_S)
    assert sa_prompt.startswith(YOUTH_PROMPT_SCENE_GEN)
    assert s_prompt != sa_prompt
    # 동결본에는 새 템플릿이, 새 본문에는 동결본의 마찰 허용 문구가 없다.
    assert "[학교급·학년별 생활 맥락]" not in s_prompt
    assert "[학교급·학년별 생활 맥락]" in sa_prompt
    assert "빼지 마세요" not in sa_prompt


def test_scene_prompt_body_follows_the_arm_in_generation():
    """T-S18b — 실행 경로에서도 `SA`는 새 본문, `S`는 동결본을 쓴다."""
    _svc, _df, llm_sa = _run_youth_llm("SA", n=5)
    assert all(p.startswith(YOUTH_PROMPT_SCENE_GEN)
               for p in llm_sa.scene_prompts)
    _svc, _df, llm_s = _run_youth_llm("S", n=5)
    assert all(p.startswith(YOUTH_PROMPT_SCENE_GEN_S)
               for p in llm_s.scene_prompts)
    assert "[학교급·학년별 생활 맥락]" in llm_sa.scene_prompts[0]
    assert "[학교급·학년별 생활 맥락]" not in llm_s.scene_prompts[0]


# ===========================================================================
# 학교급 대접 방향 교정 + 묶음 마찰 배정 (이슈 #42, `SA` v4) — T-S19 ~ T-S21
# ===========================================================================
def test_scene_prompt_fixes_school_level_warmth_direction():
    """T-S19 — 가정·학교에서 말을 들어주는 정도가 초 > 중 > 고로 기운다."""
    text = YOUTH_PROMPT_SCENE_GEN
    # 원칙 1줄: 학교급이 올라갈수록 옅어진다 + 자율성과 다른 축임을 못박는다.
    assert "학교급이 올라갈수록 옅어집니다" in text
    assert "스스로 정하는 일의 많고 적음으로" in text
    assert "정하지 마세요" in text
    # 학교급별 서술에서 방향이 드러난다 — 초등은 듣기·칭찬, 고등은 압박·간섭.
    text_ele = text.split("- 초등학교:", 1)[1].split("- 중학교:", 1)[0]
    assert "끝까지 듣고" in text_ele
    assert "칭찬" in text_ele
    text_high = text.split("- 고등학교:", 1)[1].split("[출력 형식]", 1)[0]
    assert "간섭" in text_high
    assert "성적" in text_high
    # 온라인 서술은 손대지 않는다(직전 실행에서 방향이 맞았다).
    assert "온라인에서는 공부 정보를 찾고" in text_high
    # 스스로 정하는 일이 늘어난다는 서술만으로 대접을 올리지 않게 한다.
    assert "스스로 정하는 일은 늘지만 진로는 부모·학교와 함께 정합니다" in text_high


def test_friction_slot_is_deterministic_and_rotates():
    """T-S20 — 배정은 규칙으로 정해지고 첫 번째 학생은 쓰지 않는다."""
    assert YOUTH_SCENE_FRICTION_PERIOD >= 1
    size = 5
    slots = [scene_friction_slot(i, size) for i in range(12)]
    assigned = [s for s in slots if s is not None]
    # 배정된 자리는 모두 2..size 안에 있다 (첫 번째 학생 제외).
    assert assigned
    assert all(2 <= s <= size for s in assigned)
    # 자리가 회전한다 — 같은 자리에 몰리지 않는다.
    assert len(set(assigned)) == size - 1
    # 결정적이다 — 같은 묶음 번호는 늘 같은 자리.
    assert [scene_friction_slot(i, size) for i in range(12)] == slots
    # 크기가 둘 미만이면 배정하지 않는다.
    assert scene_friction_slot(0, 1) is None
    assert scene_friction_slot(0, 0) is None
    # 주기 2(10%)로 두면 두 묶음에 한 번만 배정된다 — 다음 판 상수 실험값.
    if YOUTH_SCENE_FRICTION_PERIOD == 2:
        assert len(assigned) == 6
        assert slots[1] is None
        assert "마찰을 넣지 마세요" in scene_friction_block(1, size)


def test_friction_block_names_one_student_and_leaves_others_calm():
    """T-S20b — 배정 블록은 한 명만 지목하고 나머지는 평온하게 쓴다."""
    block = scene_friction_block(0, 5)
    assert block.startswith("[묶음 내 마찰 배정]")
    ordinal = YOUTH_SCENE_FRICTION_ORDINALS[scene_friction_slot(0, 5) - 1]
    assert f"{ordinal} 번째 학생 한 명에게만" in block
    assert "나머지 학생의 장면에는 마찰·갈등·언성을 넣지 말고" in block
    assert "한두 문장 안에서" in block
    assert "공격적인 언행이나 모욕으로 키우지 마세요" in block
    # 숫자는 쓰지 않는다(프롬프트 누설 가드·프로필 줄 탐지 보호).
    assert re.findall(r"\d", block) == []


def test_friction_block_is_sa_only_and_s_prompt_is_byte_identical():
    """T-S21 — `S` 동결 프롬프트에는 배정 블록이 붙지 않는다."""
    import random as _random
    from core.youth_persona import sample_youth_personas
    from core.youth_prompt import _scene_profile_line

    personas = sample_youth_personas(default_youth_dims(), 5, _random.Random(11))
    s_prompt = build_scene_prompt(personas, "S", 3)
    expected_s = (f"{YOUTH_PROMPT_SCENE_GEN_S}\n\n[학생 프로필]\n"
                  + "\n".join(_scene_profile_line(i + 1, p)
                              for i, p in enumerate(personas)))
    assert s_prompt == expected_s
    assert "[묶음 내 마찰 배정]" not in s_prompt
    # 프로필 줄 뒤에 아무 블록도 붙지 않는다 — 마지막 줄이 프로필이다.
    assert s_prompt.splitlines()[-1].startswith("5. ")

    sa0 = build_scene_prompt(personas, "SA", 0)
    sa1 = build_scene_prompt(personas, "SA", 1)
    assert sa0.startswith(YOUTH_PROMPT_SCENE_GEN)
    assert "[묶음 내 마찰 배정]" in sa0 and "[묶음 내 마찰 배정]" in sa1
    # 묶음이 다르면 배정 자리가 달라 프롬프트도 달라진다(캐시 키 분리).
    assert sa0 != sa1


def test_generation_path_passes_batch_index_to_scene_prompt():
    """T-S21b — 실행 경로가 묶음 순서를 넘겨 배정이 묶음마다 바뀐다."""
    _svc, df, llm = _run_youth_llm("SA", n=15)
    assert len(llm.scene_prompts) == 3
    first, second, third = llm.scene_prompts
    assert all("[묶음 내 마찰 배정]" in p for p in (first, second, third))
    assert len({first, second, third}) == 3
    # 배정이 있는 묶음은 한 명을 학교급과 함께 지목한다(#50 — 학교급 배분).
    assert "번째 학생(" in first and "한 명에게만" in first
    assert "마찰을 넣지 마세요" in second            # 묶음 1 → 배정 없음
    assert "번째 학생(" in third and "한 명에게만" in third
    assert "장면" in df.columns


# ===========================================================================
# 마찰 주기 10% + 학교급 서술 재배분 (이슈 #44, `SA` v5) — T-S22 ~ T-S23
# ===========================================================================
def test_friction_period_assigns_one_student_per_two_batches():
    """T-S22 — 배정 주기는 두 묶음에 한 번(크기 다섯이면 10%)이다."""
    assert YOUTH_SCENE_FRICTION_PERIOD == 2
    size = 5
    slots = [scene_friction_slot(i, size) for i in range(12)]
    assigned = [s for i, s in enumerate(slots) if s is not None]
    # 60명·배치 다섯이면 12묶음 중 6명(10%)만 마찰을 갖는다.
    assert len(assigned) == 6
    assert all(slots[i] is None for i in (1, 3, 5, 7, 9, 11))
    # 배정 없는 묶음의 블록은 전원 평온을 지시한다 (한 명도 지목하지 않는다).
    calm = scene_friction_block(3, size)
    assert "마찰을 넣지 마세요" in calm
    assert "번째 학생 한 명에게만" not in calm
    # 배정이 있는 묶음은 한 명만 지목한다.
    for i in (0, 2, 4, 6, 8, 10):
        block = scene_friction_block(i, size)
        assert "번째 학생 한 명에게만" in block


def test_scene_prompt_rebalances_warmth_across_school_levels():
    """T-S23 — 학교급 서술 재배분: 초 따뜻함 상향, 중등은 고등보다 부드럽게."""
    text = YOUTH_PROMPT_SCENE_GEN
    # 원칙은 세 학교급을 풀어 쓰고, 중등을 고등보다 차갑게 두지 말라고 못박는다.
    assert "중학생은 들어주는 때도 있으나" in text
    assert "고등학생은 대화가 가장 짧고" in text
    assert "중학생을 고등학생보다 차갑게 그리지 마세요" in text
    assert "가족이 그 학생을 아끼고 챙긴다는 바탕" in text
    # 초등 가정: 묻고 듣고 칭찬하고 달래 준다.
    text_ele = text.split("- 초등학교:", 1)[1].split("- 중학교:", 1)[0]
    for token in ("끝까지 듣고", "칭찬", "함께 정하는 일이 많고", "달래 주고",
                  "기억했다가"):
        assert token in text_ele
    # 중등 가정: 잔소리는 남되 들어주고 달래 주는 쪽이 남아 있다.
    text_mid = text.split("- 중학교:", 1)[1].split("- 고등학교:", 1)[0]
    assert "잔소리를 하는 일이 늘" in text_mid
    assert "들어주며" in text_mid
    assert "달래 주고" in text_mid
    # 고등 가정: 가장 짧은 대화·기대·간섭.
    text_high = text.split("- 고등학교:", 1)[1].split("[출력 형식]", 1)[0]
    assert "세 학교급 가운데 가장 짧고" in text_high
    assert "기대와 간섭" in text_high
    # 중등 서술은 "대화가 줄고 하던 이야기로 돌아간다"는 #42의 차가운 문구를 쓰지 않는다.
    assert "하던 이야기로 돌아가는 일이 생깁니다" not in text_mid


# ===========================================================================
# 중학교 학교 축 누르기 + 고등 과냉 완화 (이슈 #46, `SA` v6) — T-S24
# ===========================================================================
def test_scene_prompt_presses_middle_school_axis_and_relieves_high_school():
    """T-S24 — 중등은 학교 축만 눌러 초등 아래로, 고등은 기본 배려가 남는 수준으로."""
    text = YOUTH_PROMPT_SCENE_GEN
    text_ele = text.split("- 초등학교:", 1)[1].split("- 중학교:", 1)[0]
    text_mid = text.split("- 중학교:", 1)[1].split("- 고등학교:", 1)[0]
    text_high = text.split("- 고등학교:", 1)[1].split("[출력 형식]", 1)[0]

    # 원칙 — 최상급을 빼고 "옅어지는 것은 다정함이지 배려가 아니다"를 못박는다.
    # (#48에서 부정 서술 대신 긍정 서술로 바꿨다 — T-S25)
    assert "가장 서운한 쪽으로" not in text
    assert "옅어지는 것은 다정함이지" in text

    # 중등 학교 축 — 초등과 겹치는 따뜻한 학교 묘사를 빼고 기준·규칙 중심으로.
    assert "그래도 손을 들면 들어주고 잘한 점을 짚어 주는 일이 있습니다" not in text_mid
    assert "교칙과 수행평가·성적 기준을 분명히 밝히고" in text_mid
    assert "받아들여지는 것은 기준과 결과에 달려 있어" in text_mid
    assert "초등학교처럼 다정하게 칭찬하고 격려해 주는 자리는 줄어듭니다" in text_mid
    # 초등은 학교에서도 여전히 끝까지 듣고 칭찬한다 — 중등이 그보다 옅다.
    assert ("손을 들어 말하면 끝까지 들어주고 잘한 점을 반 전체 앞에서"
            " 짚어 주기도 합니다") in text_ele

    # 중등 가정 축은 그대로 따뜻하다 (학교 축만 눌렀다).
    assert "하루를 물어보고 말을 꺼내면 들어주며" in text_mid
    assert "달래 주고 함께 방법을 찾아 주는 편입니다" in text_mid

    # 고등 — 가족의 배려가 남는다(#50에서 한 단계 낮춘 서술). 학교 축은 성적·진학 중심 유지.
    assert "꼭 필요할 때는 부모가 그 학생의 이야기를 들어주고 챙겨 주는" in text_high
    assert "교사가 성적과 진학을 앞세워 지시하고" in text_high


# ===========================================================================
# 고등 부정 프레임 제거 + 상위 보기 상향 + 온라인 순서 보정 (이슈 #48, `SA` v7) — T-S25
# ===========================================================================
def test_scene_prompt_uses_positive_framing_and_raises_top_option():
    """T-S25 — (#50에서 원칙을 가정 한정으로 좁혔다.) 고등은 부정 어휘 없이 차분하게."""
    text = YOUTH_PROMPT_SCENE_GEN
    text_ele = text.split("- 초등학교:", 1)[1].split("- 중학교:", 1)[0]
    text_mid = text.split("- 중학교:", 1)[1].split("- 고등학교:", 1)[0]
    text_high = text.split("- 고등학교:", 1)[1].split("[출력 형식]", 1)[0]

    # 부정 어휘 0건 — 고등 과냉 완화를 긍정 서술만으로 한다.
    for negative in ("무시", "함부로", "말을 끊"):
        assert negative not in text
    # 고등 가정은 한 단계 낮아진 서술을 쓴다(#50).
    assert "꼭 필요할 때는 부모가 그 학생의 이야기를 들어주고 챙겨 주는 정도의 배려" in text_high
    assert "한 사람의 인격으로 대해 주고" not in text
    assert "경청하는 배려가 살아" not in text

    # 긍정 경험 원칙은 가정에만 남는다(#50).
    assert "장면이 가정을 다룰 때는" in text
    assert "고개를 끄덕이며 받아 주거나" in text
    # 학교·온라인에는 긍정 경험을 새로 넣으라는 지시가 없다.
    assert "장면이 학교를 다룰 때는" not in text
    assert "잘한 점을 알아봐 주는 순간" not in text
    # 학교급이 올라갈수록 옅어지는 기존 방향과 중등 가정 축은 유지된다.
    assert "학교급이 올라갈수록 옅어집니다" in text
    assert "중학생을 고등학생보다 차갑게 그리지 마세요" in text
    assert "교사가 성적과 진학을 앞세워 지시하고" in text_high

    # 온라인 순서 보정 — 초등만 예의·다정한 답을 더하고 중·고등은 그대로.
    assert "서로 예의를 지키고 다정하게 답해 주는 편입니다" in text_ele
    assert "예의" not in text_mid
    assert "예의" not in text_high
    assert "온라인에서는 공부 정보를 찾고" in text_high


# ===========================================================================
# 긍정 지시 가정 한정 + 마찰 학교급 분산 (이슈 #50, `SA` v8) — T-S26 ~ T-S27
# ===========================================================================
def test_scene_prompt_limits_positive_cue_to_home_and_lowers_high_school():
    """T-S26 — 긍정 경험은 가정 장면에만, 고등 가정 문장은 한 단계 낮춘다."""
    text = YOUTH_PROMPT_SCENE_GEN
    text_high = text.split("- 고등학교:", 1)[1].split("[출력 형식]", 1)[0]

    # 가정 원칙은 남고, 범위는 가정으로 한정한다.
    assert "장면이 가정을 다룰 때는" in text
    assert "초등·중학생의 장면에서는 이 순간이 분명하고 따뜻하게" in text
    assert "고등학생의 장면에서는" in text
    # 학교·온라인 장면에 긍정 경험을 새로 넣으라는 지시는 없다(#48 원칙 제거).
    assert "잘한 점을 알아봐 주는 순간" not in text
    assert "학교를 다룰 때는" not in text

    # 고등 가정 — "인격·경청" 수준에서 "꼭 필요할 때 들어주고 챙기는" 수준으로.
    assert "학업·진로 이야기가 앞서고 대화가 짧은 편이지만" in text_high
    assert "꼭 필요할 때는 부모가 그 학생의 이야기를 들어주고 챙겨 주는" in text_high
    assert "한 사람의 인격으로" not in text
    # 원칙의 같은 문장도 낮춘다 — 초 > 중 > 고 방향 문구는 유지.
    assert "고등학생도 꼭 필요할 때는 부모와 교사가 이야기를 들어주고 챙겨 주는" in text
    assert "옅어지는 것은 다정함이지" in text
    assert "중학생을 고등학생보다 차갑게 그리지 마세요" in text

    # 마찰 장면은 배정 학생에게만, 빈도가 드러나게 한두 문장으로 구체화한다.
    assert "되풀이되는 잔소리" in text
    assert "한두 문장 안에서" in text
    assert "공격적인 언행이나 모욕으로 키우지 마세요" in text


def test_scene_friction_plan_spreads_school_levels():
    """T-S27 — 마찰 배정은 학교급을 돌려 고르게, 10%·결정성을 지킨다."""
    import random as _random
    from core.youth_persona import sample_youth_personas

    panel = sample_youth_personas(default_youth_dims(), 60, _random.Random(3))
    plan = scene_friction_plan(panel, 5)
    # 60명·배치 다섯이면 6명(10%)만 배정한다.
    assert len(plan) == 6
    assert sorted(plan) == [0, 2, 4, 6, 8, 10]
    levels = [scene_school_level(panel[b * 5 + (slot - 1)])
              for b, slot in plan.items()]
    # 세 학교급이 고르게(각 두 명) 걸린다 — 한 학교급 0건이 되지 않는다.
    assert sorted(levels) == ["고등학교", "고등학교", "중학교", "중학교",
                              "초등학교", "초등학교"]
    # 자리는 묶음 크기 안이고, 같은 패널이면 늘 같은 계획(재개 캐시 키).
    assert all(1 <= slot <= 5 for slot in plan.values())
    assert scene_friction_plan(panel, 5) == plan
    # 배정 블록은 그 자리의 학교급을 함께 적는다.
    for b, slot in plan.items():
        level = scene_school_level(panel[b * 5 + (slot - 1)])
        block = scene_friction_block(b, 5, slot=slot, school_level=level)
        assert f"({level})" in block
        assert "한 명에게만" in block
    # 학교급 축이 없는 묶음은 배정을 건너뛴다(예외 없음).
    assert scene_friction_plan([{"학교급": ""}] * 10, 5) == {}
    assert scene_friction_plan([], 5) == {}
    # 작은 패널도 배정 비율을 지킨다 — 두 묶음에 한 번.
    small = sample_youth_personas(default_youth_dims(), 10, _random.Random(5))
    assert sorted(scene_friction_plan(small, 5)) == [0]


# ===========================================================================
# 가정 긍정 지시 강도 복원 (이슈 #52, `SA` v9) — T-S28
# ===========================================================================
def test_scene_prompt_restores_home_positive_cue_strength():
    """T-S28 — 가정 긍정 지시는 #50의 축소 표현을 빼고 강도를 되올린다(#54에서 중간 강도로 조율)."""
    text = YOUTH_PROMPT_SCENE_GEN
    home = [line for line in text.splitlines()
            if line.startswith("- 장면이 가정을 다룰 때는")]
    assert len(home) == 1
    home = home[0]

    # 축소 표현(#50)은 사라지고, 가정 지시의 강도 표현은 남는다.
    assert "그런 순간은 하나만 담으세요" not in text
    assert "장면 가운데 하나를 골라" in home
    assert "그 순간을 분명히" in home

    # 범위는 계속 가정에만 둔다 — 학교·온라인으로 번지지 않는다.
    assert "학교를 다룰 때는" not in text
    assert "온라인을 다룰 때는" not in text

    # 고등 완화(#50)는 그대로 — 강도 조율이 고등까지 끌어올리지 않는다.
    assert "꼭 필요할 때 짧게 들어주고 챙기는 정도로 담담하게" in home

    # 부정 어휘 0건·숫자 0건(누설 가드)은 그대로다.
    for negative in ("무시", "함부로", "말을 끊"):
        assert negative not in text
    assert re.findall(r"\d", home) == []


# ===========================================================================
# 가정 긍정 지시 강도 중간 조율 (이슈 #54, `SA` v10) — T-S29
# ===========================================================================
def test_scene_prompt_keeps_cue_strength_between_v8_and_v9():
    """T-S29 — 강도는 #50과 #52 사이 — "분명히"는 남기고 "중심 장면" 지시는 뺀다."""
    text = YOUTH_PROMPT_SCENE_GEN
    home = [line for line in text.splitlines()
            if line.startswith("- 장면이 가정을 다룰 때는")]
    assert len(home) == 1
    home = home[0]

    # #52(강)의 "분명히"는 남고, 장면을 길게 만들던 "중심 장면" 지시는 빠진다.
    assert "그 순간을 분명히" in home
    assert "중심 장면" not in home
    assert "하루의 중심" not in home
    # #50(약)의 축소 표현도 돌아오지 않는다.
    assert "하나만 담으세요" not in home
    # 문장은 여전히 "장면 가운데 하나를 골라 … 구체적으로 넣으세요" 꼴로 끝난다.
    assert "장면 가운데 하나를 골라, 그 순간을 분명히 구체적으로 넣으세요" in home

    # 원칙 줄은 한 줄만 있고, 다른 원칙(마찰·학교급 방향)은 그대로다.
    assert "되풀이되는 잔소리" in text
    assert "한두 문장 안에서" in text
    assert "학교급이 올라갈수록 옅어집니다" in text
    assert "중학생을 고등학생보다 차갑게 그리지 마세요" in text
    # 초·중은 분명하고 따뜻하게 / 고등은 담담하게(#50) 유지.
    assert "초등·중학생의 장면에서는 이 순간이 분명하고 따뜻하게" in home
    assert "학업·진로 이야기가 앞서는 가운데 꼭 필요할 때 짧게 들어주고 챙기는 정도로 담담하게" in home

    # 누설 가드 — 숫자 0건·부정 어휘 0건.
    for negative in ("무시", "함부로", "말을 끊"):
        assert negative not in text
    assert re.findall(r"\d", home) == []

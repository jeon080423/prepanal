"""청소년 모드 코어(#15) — 축·샘플링·프로필 텍스트 단위 테스트.

대상: core/youth_persona.py (순수 함수). LLM·IO·전역 상태 없음.
실제 조사 응답 분포(타겟)는 여기에 넣지 않는다 — 축·쿼터(인구구성)만 쓴다
(tests/test_brand_leak_guard.py 가드).
"""
import random
from collections import Counter

from config import (YOUTH_AGE_BY_GRADE, YOUTH_DEFAULT_DIMS,
                    YOUTH_PROFILE_DIM_ORDER, YOUTH_TEXT_MAX_CHARS)
from core.youth_persona import (_exact_counts, default_youth_dims,
                                sample_youth_personas, validate_youth_dims,
                                youth_age_of, youth_persona_to_text,
                                youth_profile_columns)

# 프로필 텍스트에 섞이면 안 되는 성인 축 단어 (요건 ②·③)
FORBIDDEN_TEXT_WORDS = ("정치", "직업", "결혼", "정당", "이념", "연령대", "직장인")


def _by_level(personas, level):
    return [p for p in personas if p["학교급"] == level]


# ----------------------------------------------------------------------------
# 1) 학교급 쿼터 (요건 ① — 최대잔여법 정확 배분)
# ----------------------------------------------------------------------------
def test_school_level_quota_exact_at_300():
    """n=300이면 학교급이 정확히 103/100/97로 배분된다 (34.2/33.5/32.3)."""
    personas = sample_youth_personas(None, 300, random.Random(20261129))
    counts = Counter(p["학교급"] for p in personas)
    assert counts == {"초등학교": 103, "중학교": 100, "고등학교": 97}
    assert len(personas) == 300


def test_school_level_quota_exact_at_100():
    """n=100이면 34/34/32 (잔여 1은 중학교로 간다 — 소수부 .5가 최대)."""
    personas = sample_youth_personas(None, 100, random.Random(1))
    counts = Counter(p["학교급"] for p in personas)
    assert counts == {"초등학교": 34, "중학교": 34, "고등학교": 32}


def test_school_level_quota_is_seed_independent():
    """최대잔여법이라 seed를 바꿔도 학교급 구성은 같다 (흔들림 0)."""
    for seed in (1, 7, 42, 2026):
        counts = Counter(
            p["학교급"] for p in sample_youth_personas(None, 300,
                                                       random.Random(seed)))
        assert counts == {"초등학교": 103, "중학교": 100, "고등학교": 97}


def test_exact_counts_always_sums_to_n():
    dist = {"a": 34.2, "b": 33.5, "c": 32.3}
    for n in (0, 1, 2, 5, 7, 50, 100, 299, 300, 301):
        counts = _exact_counts(dist, n)
        assert sum(counts.values()) == n
        assert set(counts) == set(dist)


def test_exact_counts_zero_total_distributes_evenly():
    """합이 0인 분포라도 n을 정확히 나눈다 (0으로 나누기 없음)."""
    counts = _exact_counts({"a": 0.0, "b": 0.0}, 5)
    assert sum(counts.values()) == 5


# ----------------------------------------------------------------------------
# 2) 조건부 축 (학년·고교유형)
# ----------------------------------------------------------------------------
def test_grade_is_conditional_within_school_level():
    """학년은 자기 학교급 안에서만 뽑힌다."""
    personas = sample_youth_personas(None, 300, random.Random(3))
    prefix = {"초등학교": "초등학교", "중학교": "중학교", "고등학교": "고등학교"}
    for p in personas:
        assert p["학년"].startswith(prefix[p["학교급"]])


def test_high_school_type_only_for_high_school():
    """고교유형은 고등학교에서만 채워지고, 초·중학생은 빈 문자열(컬럼 유지)."""
    personas = sample_youth_personas(None, 300, random.Random(4))
    for p in personas:
        if p["학교급"] == "고등학교":
            assert p["고교유형"] in ("일반계고", "특성화계고")
        else:
            assert p["고교유형"] == ""
    assert any(p["고교유형"] for p in personas)


def test_every_profile_uses_declared_axis_labels():
    """모든 응답자의 축 값이 config 기본 분포의 보기 안에 있다 (오타·누락 없음)."""
    personas = sample_youth_personas(None, 200, random.Random(5))
    for dim in ("성별", "지역", "가족유형", "학업성적", "경제수준"):
        allowed = set(YOUTH_DEFAULT_DIMS[dim])
        assert {p[dim] for p in personas} <= allowed, dim
    assert {p["학교급"] for p in personas} <= {"초등학교", "중학교", "고등학교"}
    assert all(set(p) == set(YOUTH_PROFILE_DIM_ORDER) for p in personas)


# ----------------------------------------------------------------------------
# 3) 재현성·커스텀 쿼터
# ----------------------------------------------------------------------------
def test_same_seed_is_reproducible():
    a = sample_youth_personas(None, 60, random.Random(99))
    b = sample_youth_personas(None, 60, random.Random(99))
    assert a == b


def test_custom_quota_is_respected():
    """화면에서 쿼터를 바꾸면 그 비율대로 배분된다 (n=10 → 5/3/2)."""
    dims = default_youth_dims()
    dims["학교급"] = {"초등학교": 50.0, "중학교": 30.0, "고등학교": 20.0}
    personas = sample_youth_personas(dims, 10, random.Random(11))
    assert Counter(p["학교급"] for p in personas) == {
        "초등학교": 5, "중학교": 3, "고등학교": 2}


def test_missing_optional_axis_falls_back_to_default():
    """고교유형을 넘기지 않으면 기본값(81.8/18.2)을 쓴다 — 필수 축이 아니다."""
    dims = default_youth_dims()
    del dims["고교유형"]
    assert validate_youth_dims(dims) == []
    personas = sample_youth_personas(dims, 30, random.Random(2))
    high = _by_level(personas, "고등학교")
    assert high and all(p["고교유형"] in ("일반계고", "특성화계고") for p in high)


# ----------------------------------------------------------------------------
# 4) 프로필 텍스트 (요건 ② — 템플릿형, 자유서술 없음)
# ----------------------------------------------------------------------------
def test_profile_text_format_and_length():
    personas = sample_youth_personas(None, 300, random.Random(6))
    for p in personas:
        text = youth_persona_to_text(p)
        assert text.startswith("[청소년 프로필] ")
        assert len(text) <= YOUTH_TEXT_MAX_CHARS
        assert p["학교급"] in text
        assert p["학년"] in text
        assert p["지역"] in text


def test_profile_text_has_no_adult_axes():
    """정치·직업·결혼 등 성인 축 서술이 프로필 텍스트에 섞이지 않는다."""
    personas = sample_youth_personas(None, 300, random.Random(8))
    for p in personas:
        text = youth_persona_to_text(p)
        for word in FORBIDDEN_TEXT_WORDS:
            assert word not in text, (word, text)


def test_profile_text_age_is_derived_from_grade():
    """만 나이는 학년 매핑에서 결정적으로 나온다 (초4=10 … 고3=18)."""
    personas = sample_youth_personas(None, 120, random.Random(9))
    for p in personas:
        text = youth_persona_to_text(p)
        expected = YOUTH_AGE_BY_GRADE[p["학년"]]
        assert f"만 {expected}세" in text
        assert youth_age_of(p["학년"]) == expected


def test_profile_text_high_school_includes_type():
    personas = sample_youth_personas(None, 120, random.Random(10))
    for p in _by_level(personas, "고등학교"):
        assert f"{p['학년']}({p['고교유형']})" in youth_persona_to_text(p)


def test_profile_text_without_grade_omits_age():
    """학년이 비어 있으면 나이를 임의로 만들지 않는다."""
    text = youth_persona_to_text({"성별": "남학생", "지역": "대도시"})
    assert "만 " not in text
    assert text.startswith("[청소년 프로필] ")


def test_youth_age_of_unknown_grade_is_none():
    assert youth_age_of("고등학교 4학년") is None
    assert youth_age_of("") is None


# ----------------------------------------------------------------------------
# 5) 축 검증 (validate_youth_dims)
# ----------------------------------------------------------------------------
def test_validate_default_dims_ok():
    assert validate_youth_dims(default_youth_dims()) == []


def test_validate_detects_sum_error():
    dims = default_youth_dims()
    dims["성별"] = {"남학생": 60.0, "여학생": 50.0}
    errors = validate_youth_dims(dims)
    assert any("성별" in e and "합계" in e for e in errors)


def test_validate_detects_missing_axis():
    dims = default_youth_dims()
    del dims["지역"]
    errors = validate_youth_dims(dims)
    assert any("지역" in e for e in errors)


def test_validate_detects_unknown_label_and_axis():
    dims = default_youth_dims()
    dims["성별"] = {"남학생": 50.0, "여성": 50.0}
    dims["연령대"] = {"20대": 100.0}
    errors = validate_youth_dims(dims)
    assert any("여성" in e for e in errors)
    assert any("연령대" in e for e in errors)


def test_validate_empty_dims():
    assert validate_youth_dims({}) == ["청소년 축 설정이 비어 있습니다."]


def test_sample_rejects_invalid_dims():
    dims = default_youth_dims()
    dims["학교급"] = {"초등학교": 50.0, "중학교": 50.0, "고등학교": 50.0}
    try:
        sample_youth_personas(dims, 10, random.Random(1))
    except ValueError as err:
        assert "학교급" in str(err)
    else:  # pragma: no cover - 실패해야 정상
        raise AssertionError("합계 150% 설정이 통과했습니다.")


# ----------------------------------------------------------------------------
# 6) 컬럼 스키마·기본값 불변
# ----------------------------------------------------------------------------
def test_profile_columns_fixed_schema():
    cols = youth_profile_columns()
    assert cols == [f"프로필_{dim}" for dim in YOUTH_PROFILE_DIM_ORDER]
    assert len(cols) == 8
    assert "프로필_정치 관심도" not in cols
    assert "프로필_정치 성향" not in cols


def test_default_dims_is_a_copy():
    dims = default_youth_dims()
    dims["성별"]["남학생"] = 0.0
    assert YOUTH_DEFAULT_DIMS["성별"]["남학생"] == 51.5
    assert default_youth_dims()["성별"]["남학생"] == 51.5


def test_no_political_axis_in_youth_defaults():
    assert not any("정치" in dim for dim in YOUTH_DEFAULT_DIMS)
    assert not any("정치" in dim for dim in YOUTH_PROFILE_DIM_ORDER)

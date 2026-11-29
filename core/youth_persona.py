"""청소년 모드 페르소나 (이슈 #15 — 코어 A1).

만 10~18세 재학생 패널을 **구조화 축만으로** 샘플링한다.
Nemotron(성인 전용)과 임의 자유서술을 쓰지 않는 이유:

- Nemotron-Personas-Korea는 만 19세 이상만 포함한다 (청소년 조사에 쓸 수 없음).
- 청소년 페르소나 데이터셋이 없어, LLM이 자유서술을 창작하면 성인 생활
  서술(직업·결혼·정치)이 섞여 축이 오염된다 (설계 §4.2).

그래서 이 모듈은 **순수 함수**만 둔다 — LLM·IO·전역 상태·난수 시드 없음
(random.Random 인스턴스를 인자로 받는다). 정치 축은 여기서 만들지 않는다
(요건 ③). 성인 코드는 이 모듈을 persona_source == "youth"에서만 호출한다.

축 (config.YOUTH_DEFAULT_DIMS 근거는 2024 아동·청소년 인권실태조사 인구구성):
    성별 / 학교급 / 학년 / 지역 / 가족유형 / 학업성적 / 경제수준 / 고교유형

학교급만 **최대잔여법으로 정확 배분**한다. n=300에서 독립 비율 샘플링은
seed별로 초등학교가 91~113명까지 흔들렸고(설계 §4.1 20 seed 시뮬레이션),
청소년 응답의 최대 결정축이 학교급이라 그 흔들림이 방향 판정을 오염시킨다.
나머지 축은 비율 독립 샘플링이다(달성률은 결과에서 확인).
"""

from __future__ import annotations

import random

from config import (YOUTH_AGE_BY_GRADE, YOUTH_DEFAULT_DIMS, YOUTH_GRADE_SHARES,
                    YOUTH_PROFILE_DIM_ORDER, YOUTH_SCHOOL_LEVELS,
                    YOUTH_TEXT_MAX_CHARS)

# 축 이름 (오타 방지용 — 문자열을 여기저기 흩지 않는다).
DIM_GENDER = "성별"
DIM_SCHOOL = "학교급"
DIM_GRADE = "학년"
DIM_REGION = "지역"
DIM_FAMILY = "가족유형"
DIM_ACHIEVEMENT = "학업성적"
DIM_ECONOMY = "경제수준"
DIM_HIGH_SCHOOL_TYPE = "고교유형"

# 필수 축 (편집 가능한 쿼터). 고교유형은 조건부 축이라 없으면 기본값을 쓴다.
REQUIRED_DIMS = (DIM_GENDER, DIM_SCHOOL, DIM_REGION, DIM_FAMILY,
                 DIM_ACHIEVEMENT, DIM_ECONOMY)

# 프로필 텍스트에 쓰는 가족유형 표기 (축 값 → 문장형).
FAMILY_LABELS = {
    "양부모": "양부모가정",
    "한부모": "한부모가정",
    "조손": "조손가정",
    "기타": "기타 가족형태",
}

# 쿼터 합계 허용 오차 (%p). 화면 입력이 소수 1자리라 반올림 잔차를 허용한다.
SUM_TOLERANCE = 0.05


def default_youth_dims() -> dict[str, dict[str, float]]:
    """청소년 축 기본 분포의 깊은 복사본 (호출부가 수정해도 원본 불변)."""
    return {dim: dict(dist) for dim, dist in YOUTH_DEFAULT_DIMS.items()}


def youth_age_of(grade: str) -> int | None:
    """학년 → 만 나이. 매핑에 없는 학년이면 None."""
    return YOUTH_AGE_BY_GRADE.get(str(grade or "").strip())


def _exact_counts(dist: dict[str, float], n: int) -> dict[str, int]:
    """최대잔여법으로 n명을 dist 비율대로 정확히 배분한다 (합 == n).

    core/persona.py의 사설 _allocate_targets와 같은 발상이지만, 청소년
    모드가 비공개 함수에 결합되지 않도록 여기 4줄로 둔다.
    dist 합이 0이면 균등 배분한다 (0으로 나누기 방지).
    """
    if n <= 0:
        return {k: 0 for k in dist}
    total = float(sum(v for v in dist.values() if v > 0))
    if total <= 0:
        total = float(len(dist) or 1)
        weights = {k: 1.0 for k in dist}
    else:
        weights = {k: max(0.0, float(v)) for k, v in dist.items()}
    raw = {k: weights[k] / total * n for k in weights}
    counts = {k: int(raw[k]) for k in weights}
    remainder = n - sum(counts.values())
    # 잔여는 소수부가 큰 순서로, 같으면 키 순서(결정적)로 배분한다.
    order = sorted(weights, key=lambda k: (-(raw[k] - counts[k]), k))
    for k in order[:max(0, remainder)]:
        counts[k] += 1
    return counts


def _weighted(dist: dict[str, float], rng: random.Random) -> str:
    """비율 가중 1회 추출. 빈 분포면 빈 문자열 (검증에서 이미 걸러진다)."""
    items = [(k, max(0.0, float(v))) for k, v in dist.items()]
    total = sum(v for _, v in items)
    if not items or total <= 0:
        return ""
    pick = rng.random() * total
    acc = 0.0
    for label, weight in items:
        acc += weight
        if pick < acc:
            return label
    return items[-1][0]


def sample_youth_personas(dims: dict[str, dict[str, float]] | None,
                          n: int, rng: random.Random) -> list[dict]:
    """청소년 페르소나 n명을 샘플링한다 (배치 루프 전 1회 — 재개 재현성).

    - 학교급: 최대잔여법 정확 배분 후 순서를 섞는다 (rng 소비 결정적).
    - 학년: 학교급 안에서만 뽑는다 (조건부).
    - 고교유형: 고등학교에서만 뽑고, 그 외는 빈 문자열 (컬럼은 유지).
    - 정치 관심도·성향: 만들지 않는다.

    반환 dict의 키 순서는 YOUTH_PROFILE_DIM_ORDER로 고정된다.
    """
    dims = dims if dims else default_youth_dims()
    errors = validate_youth_dims(dims)
    if errors:
        raise ValueError("청소년 축 설정이 올바르지 않습니다: " + "; ".join(errors))
    dims = {**default_youth_dims(), **{k: dict(v) for k, v in dims.items()}}

    counts = _exact_counts(dims[DIM_SCHOOL], n)
    levels: list[str] = []
    for level in YOUTH_SCHOOL_LEVELS:
        levels.extend([level] * int(counts.get(level, 0)))
    rng.shuffle(levels)

    personas: list[dict] = []
    for level in levels:
        row = {
            DIM_GENDER: _weighted(dims[DIM_GENDER], rng),
            DIM_SCHOOL: level,
            DIM_GRADE: _weighted(YOUTH_GRADE_SHARES[level], rng),
            DIM_REGION: _weighted(dims[DIM_REGION], rng),
            DIM_FAMILY: _weighted(dims[DIM_FAMILY], rng),
            DIM_ACHIEVEMENT: _weighted(dims[DIM_ACHIEVEMENT], rng),
            DIM_ECONOMY: _weighted(dims[DIM_ECONOMY], rng),
            DIM_HIGH_SCHOOL_TYPE: "",
        }
        if level == "고등학교":
            row[DIM_HIGH_SCHOOL_TYPE] = _weighted(dims[DIM_HIGH_SCHOOL_TYPE], rng)
        personas.append({dim: row.get(dim, "") for dim in YOUTH_PROFILE_DIM_ORDER})
    return personas


def youth_profile_columns(dims: dict[str, dict[str, float]] | None = None
                          ) -> list[str]:
    """결과 DataFrame의 프로필 컬럼 목록 (스키마 고정 — 조건부 축도 유지).

    dims는 받기만 하고 순서에 쓰지 않는다. 축 이름을 바꾸려면
    YOUTH_PROFILE_DIM_ORDER를 바꾸고 여기·행 생성이 함께 따라간다.
    """
    return [f"프로필_{dim}" for dim in YOUTH_PROFILE_DIM_ORDER]


def youth_persona_to_text(persona: dict) -> str:
    """구조화 축 → 프로필 텍스트 1줄 (자유서술 없음, 정치·직업 서술 없음).

    예: [청소년 프로필] 만 13세 남학생, 중학교 1학년, 대도시, 양부모가정,
        학업성적 중, 경제적 수준 상

    만 나이는 학년에서 결정적으로 유도한다(초4=10 … 고3=18). 학년이
    비어 있으면 나이를 넣지 않는다 (임의 추정 금지).
    """
    persona = persona or {}
    grade = str(persona.get(DIM_GRADE, "") or "")
    high_type = str(persona.get(DIM_HIGH_SCHOOL_TYPE, "") or "")
    grade_text = grade
    if grade_text and high_type:
        grade_text = f"{grade_text}({high_type})"

    parts: list[str] = []
    age = youth_age_of(grade)
    gender = str(persona.get(DIM_GENDER, "") or "")
    if age is not None and gender:
        parts.append(f"만 {age}세 {gender}")
    elif gender:
        parts.append(gender)
    if grade_text:
        parts.append(grade_text)
    region = str(persona.get(DIM_REGION, "") or "")
    if region:
        parts.append(region)
    family = str(persona.get(DIM_FAMILY, "") or "")
    if family:
        parts.append(FAMILY_LABELS.get(family, family))
    achievement = str(persona.get(DIM_ACHIEVEMENT, "") or "")
    if achievement:
        parts.append(f"학업성적 {achievement}")
    economy = str(persona.get(DIM_ECONOMY, "") or "")
    if economy:
        parts.append(f"경제적 수준 {economy}")

    label = "[청소년 프로필] "
    return (label + ", ".join(parts))[:YOUTH_TEXT_MAX_CHARS]


def validate_youth_dims(dims: dict[str, dict[str, float]] | None) -> list[str]:
    """청소년 축 설정 검증. 오류 문자열 목록을 반환한다 (빈 목록 = 정상).

    검사: 필수 축 존재 / 알 수 없는 축 / 보기 이름 / 음수·0 합계 /
    합계 100±SUM_TOLERANCE. 화면(2단계)이 이 목록을 그대로 안내에 쓴다.
    """
    if not dims:
        return ["청소년 축 설정이 비어 있습니다."]
    errors: list[str] = []
    for dim in REQUIRED_DIMS:
        if dim not in dims or not dims.get(dim):
            errors.append(f"축 '{dim}'이(가) 없습니다.")
    allowed = set(YOUTH_PROFILE_DIM_ORDER) - {DIM_GRADE}
    for dim in dims:
        if dim not in allowed:
            errors.append(f"알 수 없는 축입니다: '{dim}'")
            continue
        dist = dims.get(dim) or {}
        if dim == DIM_SCHOOL:
            valid_labels = set(YOUTH_SCHOOL_LEVELS)
        else:
            valid_labels = set(YOUTH_DEFAULT_DIMS.get(dim, {}).keys())
        for label, value in dist.items():
            if valid_labels and label not in valid_labels:
                errors.append(f"축 '{dim}'에 없는 보기입니다: '{label}'")
            try:
                num = float(value)
            except (TypeError, ValueError):
                errors.append(f"축 '{dim}'의 '{label}' 값이 숫자가 아닙니다.")
                continue
            if num < 0:
                errors.append(f"축 '{dim}'의 '{label}' 값이 음수입니다.")
        total = 0.0
        for value in dist.values():
            try:
                total += float(value)
            except (TypeError, ValueError):
                pass
        if abs(total - 100.0) > SUM_TOLERANCE:
            errors.append(
                f"축 '{dim}'의 합계가 {total:.1f}%입니다 (100%여야 합니다).")
    return errors

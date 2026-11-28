"""C3 이념 축 테스트 (워커 A).

대상: config.POLITICAL_IDEOLOGY_DIM / POLITICAL_IDEOLOGY_NARRATIVES,
core/persona.py의 build_assignment_list / attach_political_axes /
sample_political_axes_pair / persona_to_text / nemotron_persona_to_text /
build_persona_texts 확장분.

공유 계약 C1(attach_political_axes)·C2(sample_political_axes_pair)를
검증한다. 결합분포·가드·셀 건수 자체는 core/cross_quota.py의 몫이라
여기서 재구현하지 않고, 피주임 모듈의 함수를 import해 대조한다.
실제 LLM 호출 없음 — 시드 고정 샘플링만 쓴다.

주의: 이 파일에 벤치마크 수치를 리터럴로 적지 않는다. 수치가 필요한
대조는 cross_quota.CROSS_QUOTA를 import해 간접 대조한다.
"""

import random

import pytest

from config import (NEMOTRON_TEXT_MAX_CHARS, POLITICAL_IDEOLOGY_DIM,
                    POLITICAL_IDEOLOGY_NARRATIVES)
from core.cross_quota import (CROSS_QUOTA, IDEOLOGY_LEVELS,
                              INTEREST_LEVELS, JOINT_SOURCE,
                              apply_cell_guard, cell_counts)
from core.persona import (attach_political_axes, build_assignment_list,
                          build_persona_texts, nemotron_persona_to_text,
                          persona_to_text, political_ideology_narrative,
                          sample_political_axes_pair)

# 답 지시 금지 표현 (설계 §2·§5.2 — 서술은 태도·행동 경향만 묘사한다).
FORBIDDEN_PHRASES = (
    "잘 모르겠다고 답",
    "무당으로 답",
    "무당",
    "정당",
    "라고 답",
    "답하는 편",
    "지지하는 편",
    "민주당",
    "국민의힘",
)


@pytest.fixture
def nemotron_record():
    """필수 필드만 갖춘 최소 Nemotron 합성 레코드."""
    return {"pid": "P00001", "sex": "여성", "age": 34, "age_band": "30대",
            "province": "서울", "district": "서울-강남구", "region": "수도권",
            "education_level": "대학교", "occupation": "직장인",
            "marital_status": "미혼",
            "persona": "요약 서술 예시 문장이다.",
            "professional_persona": "직업 서술 예시 문장이다."}


def _records(n, nemotron_record):
    return [dict(nemotron_record, pid=f"P{i + 1:05d}") for i in range(n)]


# ----------------------------------------------------------------------------
# (a) 동일 seed → 동일 배정 목록
# ----------------------------------------------------------------------------
def test_build_assignment_list_same_seed_same_list():
    """(a) 같은 seed의 rng로 build_assignment_list를 두 번 부르면
    같은 쌍 목록이 나온다 (재개 재현성)."""
    counts = cell_counts(CROSS_QUOTA, 300)
    first = build_assignment_list(counts, random.Random(7))
    second = build_assignment_list(counts, random.Random(7))
    assert first == second
    assert len(first) == 300
    # 입력 셀 건수와 쌍 목록의 셀별 건수가 일치한다.
    for interest in INTEREST_LEVELS:
        for ideology in IDEOLOGY_LEVELS:
            assert first.count((interest, ideology)) == counts[interest][ideology]


def test_attach_same_seed_same_assignment(nemotron_record):
    """(a) attach_political_axes도 같은 seed면 행 단위로 같은 부여가 나온다."""
    recs = _records(60, nemotron_record)
    first, _ = attach_political_axes(recs, random.Random(11))
    second, _ = attach_political_axes(recs, random.Random(11))
    assert [(r["political_interest"], r["political_ideology"])
            for r in first] == [
        (r["political_interest"], r["political_ideology"]) for r in second]


# ----------------------------------------------------------------------------
# (b) 셀 건수 합계 == n 및 cell_counts와 일치
# ----------------------------------------------------------------------------
def test_attach_counts_sum_to_n_and_match_cell_counts(nemotron_record):
    """(b) info["counts"]의 합계가 n이고, 가드 적용된 결합분포에
    cell_counts를 돌린 값과 같다 (이중 가드 없음 — min_cell 미전달)."""
    n = 300
    recs = _records(n, nemotron_record)
    _, info = attach_political_axes(recs, random.Random(3))
    counts = info["counts"]
    assert sum(sum(r.values()) for r in counts.values()) == n
    adjusted, _ = apply_cell_guard(CROSS_QUOTA, n, 15)
    assert counts == cell_counts(adjusted, n)
    assert min(min(r.values()) for r in counts.values()) >= 15


def test_attach_guard_fires_on_tiny_cell(nemotron_record):
    """(b·가드) 한 셀이 극히 작은 결합분포를 넣으면 가드가 발동하고
    최종 셀 건수의 최소값이 가드 목표 이상이 된다."""
    tiny = {i: dict(CROSS_QUOTA[i]) for i in INTEREST_LEVELS}
    tiny["높음"]["중도"] = 0.001
    total = sum(sum(r.values()) for r in tiny.values())
    tiny = {i: {j: v / total for j, v in r.items()}
            for i, r in tiny.items()}
    recs = _records(300, nemotron_record)
    _, info = attach_political_axes(recs, random.Random(3), joint=tiny)
    assert info["guard"]["adjusted"] is True
    assert min(min(r.values()) for r in info["counts"].values()) >= 15


# ----------------------------------------------------------------------------
# (c) attach가 전 레코드에 두 키 부여 + 원본 미변경
# ----------------------------------------------------------------------------
def test_attach_gives_both_keys_to_every_record(nemotron_record):
    """(c) attach_political_axes는 모든 레코드에 political_interest와
    political_ideology를 부여하고, 원본 레코드는 바꾸지 않는다."""
    originals = _records(50, nemotron_record)
    attached, _ = attach_political_axes(originals, random.Random(5))
    assert len(attached) == 50
    assert all("political_interest" not in r for r in originals)
    assert all("political_ideology" not in r for r in originals)
    assert all(r["political_interest"] in INTEREST_LEVELS
               for r in attached)
    assert all(r["political_ideology"] in IDEOLOGY_LEVELS
               for r in attached)


# ----------------------------------------------------------------------------
# (d) 서술이 persona_to_text / nemotron_persona_to_text에 도달
# ----------------------------------------------------------------------------
def test_manual_text_uses_ideology_narrative_not_label():
    """(d·수동) persona_to_text는 라벨("정치 성향 진보") 대신 서술 문장을
    붙인다. 알 수 없는 수준은 기존 형식을 유지한다."""
    text = persona_to_text({"성별": "여성", "정치 성향": "진보"})
    assert "정치 성향 진보" not in text
    assert POLITICAL_IDEOLOGY_NARRATIVES["진보"] in text
    assert text.startswith("성별 여성, 정치 성향: ")
    assert persona_to_text({"정치 성향": "???"}) == "정치 성향 ???"
    assert political_ideology_narrative("???") == ""


def test_nemotron_text_includes_ideology_line(nemotron_record):
    """(d·Nemotron) 성향이 있는 레코드는 "[정치 성향]" 줄 + 서술이
    들어가고 550자 상한 안에 든다. 성향이 없는 레코드는 해당 줄이
    통째로 빠진다. [정치 성향] 줄은 [정치 관심도] 줄 바로 뒤에 온다."""
    rec = dict(nemotron_record, political_interest="높음",
               political_ideology="보수")
    text = nemotron_persona_to_text(rec)
    assert "[정치 성향]" in text
    assert POLITICAL_IDEOLOGY_NARRATIVES["보수"] in text
    assert len(text) <= NEMOTRON_TEXT_MAX_CHARS
    assert text.index("[정치 관심도]") < text.index("[정치 성향]")

    bare = nemotron_persona_to_text(nemotron_record)
    assert "[정치 성향]" not in bare
    assert "정치 성향" not in bare

    # 명시적 인자가 레코드 키보다 우선한다 (관심도 패턴과 동일).
    text2 = nemotron_persona_to_text(
        dict(nemotron_record, political_interest="높음",
             political_ideology="진보"),
        political_ideology="보수")
    assert POLITICAL_IDEOLOGY_NARRATIVES["보수"] in text2
    assert POLITICAL_IDEOLOGY_NARRATIVES["진보"] not in text2

    # 레코드 "정치 성향" 키(한글 키)도 읽는다.
    text3 = nemotron_persona_to_text(
        dict(nemotron_record, **{POLITICAL_IDEOLOGY_DIM: "중도"}))
    assert POLITICAL_IDEOLOGY_NARRATIVES["중도"] in text3


def test_build_persona_texts_carries_ideologies(nemotron_record):
    """(d·build_persona_texts) political_ideologies 인자가 Nemotron·수동
    양쪽 경로의 텍스트에 도달한다 (political_interests 패턴과 동일)."""
    recs = [dict(nemotron_record, pid="P00001",
                 political_interest="높음"),
            dict(nemotron_record, pid="P00002",
                 political_interest="낮음")]
    texts = build_persona_texts(
        recs, random.Random(1), persona_source="nemotron",
        political_interests=["높음", "낮음"],
        political_ideologies=["진보", "보수"])
    assert POLITICAL_IDEOLOGY_NARRATIVES["진보"] in texts[0]
    assert POLITICAL_IDEOLOGY_NARRATIVES["보수"] in texts[1]
    assert "[정치 성향]" in texts[0]

    # 수동 모드: 차원이 없으면 인자 서술을 덧붙인다.
    personas = [{"성별": "남성", "연령대": "20대"},
                {"성별": "여성", "연령대": "30대"}]
    manual = build_persona_texts(
        personas, random.Random(1), persona_source="manual",
        political_interests=["보통", "높음"],
        political_ideologies=["중도", "진보"])
    assert POLITICAL_IDEOLOGY_NARRATIVES["중도"] in manual[0]
    assert POLITICAL_IDEOLOGY_NARRATIVES["진보"] in manual[1]

    # 수동 모드: 차원이 이미 있으면 인자는 덧붙이지 않는다 (중복 방지).
    with_dim = build_persona_texts(
        [{"성별": "남성", "정치 성향": "보수"}], random.Random(1),
        persona_source="manual", political_ideologies=["진보"])
    assert with_dim[0].count("정치 성향: ") == 1
    assert POLITICAL_IDEOLOGY_NARRATIVES["보수"] in with_dim[0]
    assert POLITICAL_IDEOLOGY_NARRATIVES["진보"] not in with_dim[0]


# ----------------------------------------------------------------------------
# (e) 서술에 답 지시 금지 표현 없음
# ----------------------------------------------------------------------------
def test_ideology_narratives_have_no_answer_directing_phrases():
    """(e) 이념 서술 3종에 답 지시 금지 표현이 없고, 정당명·숫자도 없다.
    각 서술은 1문장이다."""
    assert set(POLITICAL_IDEOLOGY_NARRATIVES) == set(IDEOLOGY_LEVELS)
    for level, narrative in POLITICAL_IDEOLOGY_NARRATIVES.items():
        for phrase in FORBIDDEN_PHRASES:
            assert phrase not in narrative, (
                f"{level} 서술에 금지 표현 '{phrase}' 포함: {narrative}")
        assert not any(ch.isdigit() for ch in narrative), (
            f"{level} 서술에 숫자 포함: {narrative}")
        assert narrative.count(".") == 1  # 마침표 1개 = 1문장
        assert narrative.endswith("다."), f"{level} 서술이 1문장이 아님"
        assert narrative == narrative.strip()


# ----------------------------------------------------------------------------
# (f) pair 샘플러 분포가 결합분포와 대략 일치
# ----------------------------------------------------------------------------
def test_pair_sampler_distribution_matches_joint():
    """(f) sample_political_axes_pair를 n=5000 고정 시드로 돌리면
    셀별 실현 비율이 결합분포와 최대 2%p 안에 든다 (C2 T1-3과 같은
    허용오차)."""
    n = 5000
    counts = {(i, j): 0 for i in INTEREST_LEVELS for j in IDEOLOGY_LEVELS}
    rng = random.Random(42)
    for _ in range(n):
        counts[sample_political_axes_pair(CROSS_QUOTA, rng)] += 1
    for i in INTEREST_LEVELS:
        for j in IDEOLOGY_LEVELS:
            actual = counts[(i, j)] / n * 100.0
            target = CROSS_QUOTA[i][j] * 100.0
            assert abs(actual - target) <= 2.0, (
                f"{i}×{j}: 실현 {actual:.2f}% vs 목표 {target:.2f}% "
                f"(n=5000, seed=42)")


def test_pair_sampler_returns_valid_cells():
    """(f·보조) pair 샘플러는 항상 9셀 중 하나를 반환하고, 같은 seed면
    같은 순서의 쌍이 나온다."""
    first = [sample_political_axes_pair(CROSS_QUOTA, random.Random(9))
             for _ in range(50)]
    second = [sample_political_axes_pair(CROSS_QUOTA, random.Random(9))
              for _ in range(50)]
    assert first == second
    assert all(i in INTEREST_LEVELS and j in IDEOLOGY_LEVELS
               for i, j in first)


# ----------------------------------------------------------------------------
# (g) 반환 info에 guard/counts 존재
# ----------------------------------------------------------------------------
def test_attach_info_has_guard_and_counts(nemotron_record):
    """(g) info = {"guard": ..., "counts": ..., "joint_source": ...}.
    guard는 apply_cell_guard 결과 형태, joint_source는 JOINT_SOURCE."""
    recs = _records(300, nemotron_record)
    _, info = attach_political_axes(recs, random.Random(3))
    assert set(info) == {"guard", "counts", "joint_source"}
    assert info["joint_source"] == JOINT_SOURCE
    guard = info["guard"]
    assert set(guard) >= {"adjusted", "t", "min_cell_before",
                          "min_cell_after", "min_cell_target"}
    assert guard["adjusted"] is False  # n=300 기본표는 최소 셀 16으로 미발동
    assert guard["min_cell_target"] == 15
    assert set(info["counts"]) == set(INTEREST_LEVELS)
    assert all(set(r) == set(IDEOLOGY_LEVELS)
               for r in info["counts"].values())


# ----------------------------------------------------------------------------
# (h) n==0 처리
# ----------------------------------------------------------------------------
def test_attach_empty_records(nemotron_record):
    """(h) n==0이면 빈 목록 + counts {} + 가드 미발동 info를 반환한다
    (apply_cell_guard는 n=0에서 예외라 조기 반환해야 한다)."""
    attached, info = attach_political_axes([], random.Random(3))
    assert attached == []
    assert info["counts"] == {}
    assert info["guard"]["adjusted"] is False
    assert info["joint_source"] == JOINT_SOURCE

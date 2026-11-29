"""C3 워커 B 계약 테스트 — services.py 훅·지문·체크포인트 v3 + diagnostics.py.

대상: core/services.py (체크포인트 v3·결합분포 지문·정치 축 훅·
프로필 컬럼·상한 요약), core/diagnostics.py (교차 셀 진단·앵커 계측).

실제 LLM 호출 없음 — generate_fn 주입(mock)만 쓴다. 비밀값 없음.
보기 라벨 텍스트만 쓴 가짜 문항을 쓰며, 외부 벤치마크 수치는
어디에도 넣지 않는다 (누설 가드).
"""
import json
import re

import pandas as pd
import pytest

from config import POLITICAL_INTEREST_DIM, POLITICAL_INTEREST_DIST
from core import diagnostics as diag_mod
from core.cross_quota import CROSS_QUOTA, apply_cell_guard, cell_counts
from core.diagnostics import (build_anchor_rules, compute_anchor_mismatch,
                              cross_quota_panel_reference, diagnose,
                              diagnose_cross_quota_cells)
from core.reserve_cap import summarize_cap_log
from core.services import (GenerationService, _CHECKPOINT_VERSION,
                           _sha_short, build_checkpoint_fingerprint,
                           checkpoint_matches)

IDEOLOGY_DIM = "정치 성향"
INTEREST_LEVELS = ("높음", "보통", "낮음")
IDEOLOGY_LEVELS = ("진보", "중도", "보수")


def _profile_count(prompt: str) -> int:
    return len(re.findall(r"(?m)^\d+\.\s", prompt))


def fake_generate(provider_id, prompt, model):
    """test_checkpoint_resume.py의 fake_generate와 동일한 동작."""
    n = _profile_count(prompt)
    assert n > 0
    if "[주관식 문항]" in prompt:
        return json.dumps([{"Q3": "배송이 빨라서 좋아요"} for _ in range(n)],
                          ensure_ascii=False)
    return json.dumps([{"Q2": {"예": 0.7, "아니오": 0.3}} for _ in range(n)],
                      ensure_ascii=False)


def _synthetic_nemotron_records(count_per_cell: int = 2):
    """합성 Nemotron 레코드 (test_checkpoint_resume.py 패턴)."""
    recs = []
    pid = 0
    for sex in ("남성", "여성"):
        for age_band in ("20대", "30대", "40대"):
            for region, province in (("수도권", "서울"), ("영남권", "부산"),
                                     ("호남권", "광주")):
                for _ in range(count_per_cell):
                    pid += 1
                    recs.append({
                        "pid": f"P{pid:04d}", "sex": sex, "age": 25,
                        "age_band": age_band, "province": province,
                        "district": f"{province} 어딘가", "region": region,
                        "education_level": "대학교 졸업",
                        "occupation": "직장인", "marital_status": "미혼",
                        "persona": "평범한 직장인",
                        "professional_persona": "사무직 직장인",
                    })
    return recs


@pytest.fixture
def persona_dims_legacy():
    return {"성별": {"남성": 50.0, "여성": 50.0},
            "연령대": {"20대": 50.0, "30대": 50.0}}


@pytest.fixture
def mixed_questions():
    return [
        {"id": "Q1", "text": "학습된 문항", "type": "single",
         "options": ["A", "B"]},
        {"id": "Q2", "text": "미학습 문항", "type": "single",
         "options": ["예", "아니오"]},
        {"id": "Q3", "text": "주관식 문항", "type": "open", "options": []},
    ]


@pytest.fixture
def learned():
    return {"Q1": {"matched_col": "c", "type": "single",
                   "dist": {"A": 0.5, "B": 0.5}, "n": 50}}


@pytest.fixture
def gallup_style_questions():
    """보기 라벨만으로 구성한 가짜 문항 (수치 없음)."""
    return [
        {"id": "Q1", "text": "대통령의 직무 수행 평가",
         "type": "single",
         "options": ["잘하고 있다", "잘못하고 있다",
                     "어느 쪽도 아니다 / 잘 모르겠다"]},
        {"id": "Q2", "text": "지지하는 정당",
         "type": "single",
         "options": ["더불어민주당", "국민의힘", "조국혁신당",
                     "지지하는 정당 없다 / 잘 모르겠다"]},
        {"id": "Q3", "text": "다음 총선에서 어느 쪽 후보가 많이 당선될 것인가",
         "type": "single",
         "options": ["여당 후보가 많이 당선될 것이다",
                     "야당 후보가 많이 당선될 것이다",
                     "잘 모르겠다"]},
    ]


def _anchor_rows():
    """100행 합성 응답 — 규칙별 건수를 정확히 알 수 있게 구성한다.
    규칙1(직무) 15건, 규칙2(총선) 25건, 양쪽 모두 5건,
    불일치 응답자 35건.
    65행은 3규칙 하에서도 불일치 없음(민주+여당 다수)."""
    rows = []
    for _ in range(10):  # 규칙1만
        rows.append({"Q1": "잘하고 있다", "Q2": "국민의힘",
                     "Q3": "야당 후보가 많이 당선될 것이다"})
    for _ in range(20):  # 규칙2만
        rows.append({"Q1": "잘못하고 있다", "Q2": "국민의힘",
                     "Q3": "여당 후보가 많이 당선될 것이다"})
    for _ in range(5):  # 양쪽 모두
        rows.append({"Q1": "잘하고 있다", "Q2": "국민의힘",
                     "Q3": "여당 후보가 많이 당선될 것이다"})
    for _ in range(65):  # 불일치 없음
        rows.append({"Q1": "잘못하고 있다", "Q2": "더불어민주당",
                     "Q3": "여당 후보가 많이 당선될 것이다"})
    return rows


# ----------------------------------------------------------------------------
# (a) 구 체크포인트(버전 2) 거부 회귀
# ----------------------------------------------------------------------------
def test_checkpoint_version_is_3():
    assert _CHECKPOINT_VERSION == 3


def test_old_checkpoint_version2_is_rejected(mixed_questions,
                                             persona_dims_legacy, learned):
    """C3: 버전 2 체크포인트는 버전 불일치로 차단된다. 지문은 v2·v3
    동일할 수 있어 버전 상향이 차단의 근거다 (C2 C-1 교훈과 동일)."""
    fp = build_checkpoint_fingerprint(
        mixed_questions, 10, batch_size=5, seed=11,
        provider_id="gemini", model="dummy",
        persona_source="manual", persona_dims=persona_dims_legacy,
        learned=learned)
    assert fp["version"] == 3
    old_fp = dict(fp)
    old_fp["version"] = 2
    old_rows = [{"프로필_성별": "남성", "프로필_연령대": "20대",
                 "프로필_정치 관심도": "낮음", "Q1": "A"} for _ in range(5)]
    ckpt = {"version": 2, "fingerprint": old_fp,
            "completed_batches": 1, "total_batches": 2,
            "rows": old_rows, "branch_blanked": {},
            "cache_misses": 0, "status": "partial"}
    assert checkpoint_matches(ckpt, fp) is False
    svc = GenerationService()
    with pytest.raises(ValueError, match="이어서 진행할 수 없습니다"):
        svc.generate_responses(
            mixed_questions, persona_dims_legacy, 10,
            provider_id="gemini", model="dummy",
            batch_size=5, seed=11, generate_fn=fake_generate,
            learned=learned, checkpoint=ckpt)


def test_current_checkpoint_version3_matches(mixed_questions,
                                            persona_dims_legacy, learned):
    """버전 3 체크포인트는 지문이 맞으면 재개 가능하다 (상향의 반대편)."""
    fp = build_checkpoint_fingerprint(
        mixed_questions, 10, batch_size=5, seed=11,
        provider_id="gemini", model="dummy",
        persona_source="manual", persona_dims=persona_dims_legacy,
        learned=learned)
    ckpt = {"version": _CHECKPOINT_VERSION, "fingerprint": fp,
            "completed_batches": 1, "total_batches": 2,
            "rows": [{"프로필_성별": "남성", "프로필_연령대": "20대",
                      "프로필_정치 관심도": "낮음", "Q1": "A"}
                     for _ in range(5)],
            "branch_blanked": {}, "cache_misses": 0, "status": "partial"}
    assert checkpoint_matches(ckpt, fp) is True


# ----------------------------------------------------------------------------
# (b) 지문이 결합분포 변경에 반응
# ----------------------------------------------------------------------------
def test_fingerprint_contains_cross_quota_hash(mixed_questions,
                                              persona_dims_legacy, learned):
    fp = build_checkpoint_fingerprint(
        mixed_questions, 10, batch_size=5, seed=11,
        provider_id="gemini", model="dummy",
        persona_source="manual", persona_dims=persona_dims_legacy,
        learned=learned)
    assert fp["cross_quota_sha"] == _sha_short(CROSS_QUOTA)


def test_fingerprint_reacts_to_joint_change(mixed_questions,
                                            persona_dims_legacy, learned,
                                            monkeypatch):
    """결합분포를 바꾸면 지문이 달라져 구 체크포인트 재개가 차단된다.
    버전 상향만으로는 조건 변경 감지가 안 된다는 설계 지적(§5.1)의
    회귀 테스트다."""
    fp = build_checkpoint_fingerprint(
        mixed_questions, 10, batch_size=5, seed=11,
        provider_id="gemini", model="dummy",
        persona_source="manual", persona_dims=persona_dims_legacy,
        learned=learned)
    changed = {i: dict(row) for i, row in CROSS_QUOTA.items()}
    changed["높음"]["진보"], changed["높음"]["중도"] = (
        changed["높음"]["중도"], changed["높음"]["진보"])
    monkeypatch.setattr("core.services.CROSS_QUOTA", changed)
    fp_changed = build_checkpoint_fingerprint(
        mixed_questions, 10, batch_size=5, seed=11,
        provider_id="gemini", model="dummy",
        persona_source="manual", persona_dims=persona_dims_legacy,
        learned=learned)
    assert fp_changed["cross_quota_sha"] != fp["cross_quota_sha"]
    assert fp_changed != fp
    ckpt = {"version": _CHECKPOINT_VERSION, "fingerprint": fp,
            "completed_batches": 1, "total_batches": 2,
            "rows": [{}] * 5, "branch_blanked": {},
            "cache_misses": 0, "status": "partial"}
    assert checkpoint_matches(ckpt, fp_changed) is False


# ----------------------------------------------------------------------------
# (c) 프로필 컬럼 존재 (Nemotron + 수동 합동 부여)
# ----------------------------------------------------------------------------
def test_nemotron_profile_has_ideology_column(mixed_questions, monkeypatch):
    """Nemotron 모드: '프로필_정치 성향' 컬럼이 관심도 바로 뒤에 있고,
    값은 성향 수준 라벨만 있다. last_gen_meta에 교차쿼터 4종이 남는다."""
    monkeypatch.setattr("core.services.load_nemotron_extract",
                        lambda: _synthetic_nemotron_records(4))
    svc = GenerationService()
    df = svc.generate_responses(
        mixed_questions, {"성별": {"남성": 50.0, "여성": 50.0},
                          "연령대": {"20대": 50.0, "30대": 50.0}},
        30, provider_id="gemini", model="dummy",
        batch_size=5, seed=7, generate_fn=fake_generate,
        persona_source="nemotron", nemotron_quotas=None)
    cols = list(df.columns)
    assert "프로필_정치 관심도" in cols
    assert "프로필_정치 성향" in cols
    assert cols.index("프로필_정치 성향") == \
        cols.index("프로필_정치 관심도") + 1
    assert set(df["프로필_정치 관심도"].unique()) <= set(INTEREST_LEVELS)
    assert set(df["프로필_정치 성향"].unique()) <= set(IDEOLOGY_LEVELS)
    meta = svc.last_gen_meta
    assert meta["정치 관심도 근거"]
    assert meta["정치 성향 근거"]
    assert meta["교차쿼터 출처"]
    assert "최소 셀" in meta["교차쿼터 가드"]
    counts = [int(v) for v in re.findall(r"(\d+)명", meta["교차쿼터 셀 건수"])]
    assert len(counts) == 9 and sum(counts) == 30


def test_nemotron_axes_assignment_reproducible(mixed_questions, monkeypatch):
    """같은 시드로 두 번 생성하면 관심도·성향 부여가 행 단위로 동일하다."""
    monkeypatch.setattr("core.services.load_nemotron_extract",
                        lambda: _synthetic_nemotron_records(4))
    kw = dict(provider_id="gemini", model="dummy", batch_size=5, seed=7,
              generate_fn=fake_generate, persona_source="nemotron",
              nemotron_quotas=None)
    dims = {"성별": {"남성": 50.0, "여성": 50.0},
            "연령대": {"20대": 50.0, "30대": 50.0}}
    dfs = [GenerationService().generate_responses(
        mixed_questions, dims, 30, **kw) for _ in range(2)]
    pd.testing.assert_frame_equal(dfs[0], dfs[1])


def test_manual_joint_assignment_both_dims(mixed_questions, learned):
    """수동 모드: persona_dims에 두 차원이 모두 있으면 합동 부여로
    두 컬럼이 생기고 값은 수준 라벨만 있다. 같은 시드면 재현된다."""
    dims = {"성별": {"남성": 50.0, "여성": 50.0},
            "연령대": {"20대": 50.0, "30대": 50.0},
            POLITICAL_INTEREST_DIM: dict(POLITICAL_INTEREST_DIST),
            IDEOLOGY_DIM: {"진보": 33.0, "중도": 34.0, "보수": 33.0}}
    kw = dict(provider_id="gemini", model="dummy", batch_size=5, seed=11,
              generate_fn=fake_generate, learned=learned)
    svc = GenerationService()
    df = svc.generate_responses(mixed_questions, dims, 20, **kw)
    assert "프로필_정치 관심도" in df.columns
    assert "프로필_정치 성향" in df.columns
    assert set(df["프로필_정치 관심도"].unique()) <= set(INTEREST_LEVELS)
    assert set(df["프로필_정치 성향"].unique()) <= set(IDEOLOGY_LEVELS)
    df2 = GenerationService().generate_responses(mixed_questions, dims, 20,
                                                 **kw)
    pd.testing.assert_frame_equal(df, df2)


def test_manual_without_ideology_dim_falls_back(mixed_questions, learned):
    """수동 모드: 성향 차원이 없으면 기존 독립 폴백을 탄다 — 관심도
    컬럼만 생기고 생성은 실패하지 않는다."""
    dims = {"성별": {"남성": 50.0, "여성": 50.0},
            "연령대": {"20대": 50.0, "30대": 50.0},
            POLITICAL_INTEREST_DIM: dict(POLITICAL_INTEREST_DIST)}
    svc = GenerationService()
    df = svc.generate_responses(
        mixed_questions, dims, 10, provider_id="gemini", model="dummy",
        batch_size=5, seed=11, generate_fn=fake_generate, learned=learned)
    assert "프로필_정치 관심도" in df.columns
    assert "프로필_정치 성향" not in df.columns


def test_manual_mode_clears_previous_axes_meta(mixed_questions, learned,
                                               monkeypatch):
    """리뷰 권고 1: 같은 GenerationService 인스턴스(앱은 모듈 레벨
    싱글턴)로 Nemotron 실행 뒤 수동 실행을 하면, 직전 Nemotron 실행의
    교차쿼터 메타가 last_gen_meta에 잔류하지 않아야 한다."""
    monkeypatch.setattr("core.services.load_nemotron_extract",
                        lambda: _synthetic_nemotron_records(4))
    svc = GenerationService()
    svc.generate_responses(
        mixed_questions, {"성별": {"남성": 50.0, "여성": 50.0},
                          "연령대": {"20대": 50.0, "30대": 50.0}},
        10, provider_id="gemini", model="dummy",
        batch_size=5, seed=7, generate_fn=fake_generate,
        persona_source="nemotron", nemotron_quotas=None)
    assert "교차쿼터 셀 건수" in svc.last_gen_meta
    dims = {"성별": {"남성": 50.0, "여성": 50.0},
            "연령대": {"20대": 50.0, "30대": 50.0},
            POLITICAL_INTEREST_DIM: dict(POLITICAL_INTEREST_DIST),
            IDEOLOGY_DIM: {"진보": 33.0, "중도": 34.0, "보수": 33.0}}
    svc.generate_responses(
        mixed_questions, dims, 10, provider_id="gemini", model="dummy",
        batch_size=5, seed=7, generate_fn=fake_generate,
        persona_source="manual", learned=learned)
    assert "교차쿼터 셀 건수" not in svc.last_gen_meta
    assert "교차쿼터 가드" not in svc.last_gen_meta
    assert "교차쿼터 출처" not in svc.last_gen_meta
    assert "정치 성향 근거" not in svc.last_gen_meta


# ----------------------------------------------------------------------------
# 상한 요약 (계약 C3) — cap_log를 그대로 summarize한다
# ----------------------------------------------------------------------------
def test_last_estimation_cap_summary(mixed_questions, learned, monkeypatch):
    """cap_log가 있으면 last_estimation["상한 적용"]에
    summarize_cap_log(cap_log) 결과가 그대로 들어간다.
    가짜 전략이 ctx.cap_log에 걸린 것·안 걸린 것을 함께 쌓는다."""
    entries = [
        {"capped": True, "reserve_before": 0.30, "reserve_after": 0.20,
         "moved": 0.10, "cap": 0.20, "reason": "capped"},
        {"capped": False, "reserve_before": 0.10, "reserve_after": 0.10,
         "moved": 0.0, "cap": 0.20, "reason": "under_cap"},
        {"capped": True, "reserve_before": 0.25, "reserve_after": 0.20,
         "moved": 0.05, "cap": 0.20, "reason": "capped"},
    ]

    class _FakeStrategy:
        name = "fake-cap"

        def generate(self, ctx, qs, personas, rng):
            log = getattr(ctx, "cap_log", None)
            if log is None:
                log = ctx.cap_log = []
            log.extend(entries)
            return [{qq["id"]: "예" for qq in qs} for _ in personas]

    monkeypatch.setattr("core.services.get_strategy",
                        lambda name: _FakeStrategy())
    monkeypatch.setattr("core.services.select_strategy",
                        lambda q, ctx, order: _FakeStrategy())
    svc = GenerationService()
    svc.generate_responses(
        mixed_questions, {"성별": {"남성": 50.0, "여성": 50.0}},
        4, provider_id="gemini", model="dummy",
        batch_size=4, seed=1, learned=learned)
    assert svc.last_estimation["상한 적용"] == summarize_cap_log(entries)
    # 분모가 전체 평가 건수(3건)라 비율이 2/3이다 — capped만 필터링하면
    # 1.0이 되어 버린다. summarize_cap_log는 비율을 소수 4자리로 반올림한다.
    assert svc.last_estimation["상한 적용"]["상한 적용 비율"] == pytest.approx(0.6667)


def test_last_estimation_no_cap_key_when_log_empty(mixed_questions, learned):
    """cap_log가 비어 있으면 "상한 적용" 키를 넣지 않는다.
    관심도를 '높음' 100%로 고정하면 상한 평가 자체가 없어
    cap_log가 만들어지지 않는다 (상한은 '낮음' 응답자에게만 적용)."""
    dims = {"성별": {"남성": 50.0, "여성": 50.0},
            POLITICAL_INTEREST_DIM: {"높음": 100.0}}
    svc = GenerationService()
    svc.generate_responses(
        mixed_questions, dims,
        4, provider_id="gemini", model="dummy",
        batch_size=4, seed=1, generate_fn=fake_generate, learned=learned)
    assert "상한 적용" not in (svc.last_estimation or {})


# ----------------------------------------------------------------------------
# (d) 앵커 규칙 빌더 — 가짜 문항에서 규칙 생성 + 불일치율 정확 계산
# ----------------------------------------------------------------------------
def test_build_anchor_rules_from_fake_questions(gallup_style_questions):
    rules = build_anchor_rules(gallup_style_questions)
    assert len(rules) == 3
    by_label = {r.label: r for r in rules}
    assert by_label["국민의힘 지지 + 대통령 직무 긍정"].anchor_qid == "Q2"
    assert by_label["국민의힘 지지 + 대통령 직무 긍정"].target_qid == "Q1"
    assert by_label["국민의힘 지지 + 대통령 직무 긍정"].anchor_values == \
        ("국민의힘",)
    assert by_label["국민의힘 지지 + 대통령 직무 긍정"].incoherent_values == \
        ("잘하고 있다",)
    assert by_label["국민의힘 지지 + 여당 다수 기대"].anchor_qid == "Q2"
    assert by_label["국민의힘 지지 + 여당 다수 기대"].target_qid == "Q3"
    assert by_label["국민의힘 지지 + 여당 다수 기대"].incoherent_values == \
        ("여당 후보가 많이 당선될 것이다",)
    assert by_label["더불어민주당 지지 + 야당 다수 기대"].anchor_qid == "Q2"
    assert by_label["더불어민주당 지지 + 야당 다수 기대"].target_qid == "Q3"
    assert by_label["더불어민주당 지지 + 야당 다수 기대"].anchor_values == \
        ("더불어민주당",)
    assert by_label["더불어민주당 지지 + 야당 다수 기대"].incoherent_values == \
        ("야당 후보가 많이 당선될 것이다",)


def test_compute_anchor_mismatch_exact_rates(gallup_style_questions):
    df = pd.DataFrame(_anchor_rows())
    summary = compute_anchor_mismatch(df, gallup_style_questions)
    assert summary is not None
    assert summary["n"] == 100
    assert summary["불일치 응답자"] == 35
    assert summary["불일치율"] == pytest.approx(35.0)
    by_rule = {r["규칙"]: r for r in summary["규칙별"]}
    assert by_rule["국민의힘 지지 + 대통령 직무 긍정"]["건수"] == 15
    assert by_rule["국민의힘 지지 + 대통령 직무 긍정"]["비율"] == pytest.approx(15.0)
    assert by_rule["국민의힘 지지 + 여당 다수 기대"]["건수"] == 25
    assert by_rule["국민의힘 지지 + 여당 다수 기대"]["비율"] == pytest.approx(25.0)


def test_compute_anchor_mismatch_no_violations(gallup_style_questions):
    rows = [{"Q1": "잘못하고 있다", "Q2": "더불어민주당",
             "Q3": "여당 후보가 많이 당선될 것이다"} for _ in range(10)]
    summary = compute_anchor_mismatch(pd.DataFrame(rows),
                                      gallup_style_questions)
    assert summary is not None
    assert summary["불일치 응답자"] == 0
    assert summary["불일치율"] == pytest.approx(0.0)


# ----------------------------------------------------------------------------
# (e) 앵커 문항이 없으면 None
# ----------------------------------------------------------------------------
def test_compute_anchor_mismatch_none_without_anchor():
    questions = [
        {"id": "Q1", "text": "대통령의 직무 수행 평가", "type": "single",
         "options": ["잘하고 있다", "잘못하고 있다"]},
        {"id": "Q3", "text": "다음 총선 전망", "type": "single",
         "options": ["여당 후보가 많이 당선될 것이다",
                     "야당 후보가 많이 당선될 것이다"]},
    ]
    assert build_anchor_rules(questions) == []
    df = pd.DataFrame([{"Q1": "잘하고 있다",
                        "Q3": "여당 후보가 많이 당선될 것이다"}])
    assert compute_anchor_mismatch(df, questions) is None
    assert compute_anchor_mismatch(df, []) is None


# ----------------------------------------------------------------------------
# (f) diagnose()가 앵커 finding을 내보냄
# ----------------------------------------------------------------------------
def test_diagnose_emits_anchor_finding(gallup_style_questions):
    df = pd.DataFrame(_anchor_rows())
    findings = diagnose(df, gallup_style_questions)
    anchor = [f for f in findings if f["문항"] == "(앵커 일관성)"]
    assert len(anchor) == 1
    assert anchor[0]["심각도"] == "참고"
    assert "35건" in anchor[0]["근거"] and "35.0%" in anchor[0]["근거"]
    assert "국민의힘 지지 + 대통령 직무 긍정 15건" in anchor[0]["근거"]
    assert "국민의힘 지지 + 여당 다수 기대 25건" in anchor[0]["근거"]


def test_diagnose_anchor_finding_at_zero_violations(
        gallup_style_questions):
    # 팀장 결정: 규칙이 있으면 불일치 0건이어도 계측 기록용 finding을
    # 내보낸다 (심각도 "info"). 엑셀 리포트에 계측 자체가 보여야
    # "측정 안 됨"과 구분된다.
    rows = [{"Q1": "잘못하고 있다", "Q2": "더불어민주당",
             "Q3": "여당 후보가 많이 당선될 것이다"} for _ in range(10)]
    findings = diagnose(pd.DataFrame(rows), gallup_style_questions)
    anchor = [f for f in findings if f["문항"] == "(앵커 일관성)"]
    assert len(anchor) == 1
    assert anchor[0]["심각도"] == "info"
    assert "0건" in anchor[0]["근거"] and "0.0%" in anchor[0]["근거"]


# ----------------------------------------------------------------------------
# (g) 교차 셀 진단 기록
# ----------------------------------------------------------------------------
def test_cross_quota_cells_match_target_no_finding():
    """관측 셀이 목표 셀 건수와 정확히 일치하면 finding이 없다."""
    targets = cell_counts(CROSS_QUOTA, 300)
    rows = []
    for interest in INTEREST_LEVELS:
        for ideology in IDEOLOGY_LEVELS:
            rows += [{"프로필_정치 관심도": interest,
                      "프로필_정치 성향": ideology}] * targets[interest][ideology]
    assert len(rows) == 300
    assert diagnose_cross_quota_cells(pd.DataFrame(rows)) == []


def test_cross_quota_cells_use_guard_applied_targets():
    """리뷰 권고 2: n=200에서는 셀 가드가 발동하므로, 가드 미적용 목표와
    비교하면 의도대로 동작한 쿼터가 편차 finding이 된다. 가드 적용 후
    목표와 정확히 일치하면 finding이 없어야 한다."""
    _, guard_info = apply_cell_guard(CROSS_QUOTA, 200)
    assert guard_info["adjusted"] is True
    guarded, _ = apply_cell_guard(CROSS_QUOTA, 200)
    targets = cell_counts(guarded, 200)
    rows = []
    for interest in INTEREST_LEVELS:
        for ideology in IDEOLOGY_LEVELS:
            rows += [{"프로필_정치 관심도": interest,
                      "프로필_정치 성향": ideology}] * targets[interest][ideology]
    assert len(rows) == 200
    assert diagnose_cross_quota_cells(pd.DataFrame(rows)) == []


def test_cross_quota_cells_skewed_reports_deviation_and_structural_zero():
    """한 셀에 전부 쏠리면 편차 셀 + 구조적 0 셀이 '참고'로 기록된다."""
    rows = [{"프로필_정치 관심도": "낮음", "프로필_정치 성향": "중도"}
            for _ in range(90)]
    findings = diagnose_cross_quota_cells(pd.DataFrame(rows))
    assert findings
    assert all(f["심각도"] == "참고" for f in findings)
    assert all(f["문항"] == "(교차쿼터 셀)" for f in findings)
    zeros = [f for f in findings if "구조적 0" in f["문제"]]
    assert len(zeros) == 8  # 9셀 중 관측 있는 1셀 제외
    assert any("낮음×중도" in f["근거"] and "편차" in f["문제"]
               for f in findings)


def test_cross_quota_cells_missing_columns_empty():
    df = pd.DataFrame([{"프로필_정치 관심도": "높음"} for _ in range(10)])
    assert diagnose_cross_quota_cells(df) == []
    assert diagnose_cross_quota_cells(pd.DataFrame()) == []


def test_diagnose_emits_cross_quota_cells():
    """diagnose()가 교차 셀 finding을 함께 내보낸다."""
    rows = [{"프로필_정치 관심도": "낮음", "프로필_정치 성향": "중도",
             "Q1": "A"} for _ in range(90)]
    q = [{"id": "Q1", "text": "문항", "type": "single",
          "options": ["A", "B"]}]
    findings = diagnose(pd.DataFrame(rows), q)
    cells = [f for f in findings if f["문항"] == "(교차쿼터 셀)"]
    assert cells


# ----------------------------------------------------------------------------
# 패널 참조 — cross_quota marginals에서 공급, 기존 참조와 충돌 없음
# ----------------------------------------------------------------------------
def test_cross_quota_panel_reference_marginals():
    ref = cross_quota_panel_reference()
    assert set(ref) == {"정치 관심도", "정치 성향"}
    assert sum(ref["정치 관심도"].values()) == pytest.approx(100.0)
    assert sum(ref["정치 성향"].values()) == pytest.approx(100.0)
    assert set(ref["정치 관심도"]) == set(INTEREST_LEVELS)
    assert set(ref["정치 성향"]) == set(IDEOLOGY_LEVELS)


def test_diagnose_panel_merges_cross_quota_reference():
    """panel_reference를 주면 관심도·성향 차원도 발췌본 참조와 함께
    진단된다. 참조를 안 주면 패널 진단은 나오지 않는다 (기존 동작)."""
    rows = [{"프로필_성별": "여성", "프로필_연령대": "20대",
             "프로필_지역": "수도권",
             "프로필_정치 관심도": "높음",
             "프로필_정치 성향": "진보"} for _ in range(100)]
    df = pd.DataFrame(rows)
    ref = {"성별": {"여성": 50.0, "남성": 50.0},
           "연령대": {"20대": 20.0, "30대": 80.0},
           "지역": {"수도권": 50.0, "영남권": 50.0}}
    findings = diagnose(df, [], panel_reference=ref)
    panel = [f for f in findings if f["문항"] == "(패널 구성)"]
    problems = " ".join(f["문제"] for f in panel)
    assert "정치 관심도" in problems
    assert "정치 성향" in problems
    assert "성별" in problems  # 기존 발췌본 참조 차원도 그대로 진단됨
    assert not [f for f in diagnose(df, [])
                if f["문항"] == "(패널 구성)"]


def test_diagnostics_module_exports_new_entry_points():
    assert callable(diag_mod.compute_anchor_mismatch)
    assert callable(diag_mod.build_anchor_rules)
    assert callable(diag_mod.diagnose_cross_quota_cells)
    assert callable(diag_mod.cross_quota_panel_reference)

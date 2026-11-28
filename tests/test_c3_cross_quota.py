"""C3 관심도 × 이념 교차 쿼터 계약 테스트 (피주임).

대상: core/cross_quota.py
- 두 주변분포 재현(IPF), 결합 구조(고관심 진보 ≥ 보수 > 중도) 보존
- 정당 지지도 미사용(타겟 누수 금지) — 이념 축은 주관적 이념 3수준
- 셀 최소 인원 가드와 정수 배분(합 = n)
"""

from __future__ import annotations

import copy

import pytest

def _flat(d):
    """{i: {j: v}} -> {(i, j): v} (pytest.approx가 중첩 dict를 지원하지 않는다)."""
    return {(i, j): v for i, r in d.items() for j, v in r.items()}


from core.cross_quota import (
    CROSS_QUOTA,
    DEFAULT_MIN_CELL,
    IDEOLOGY_DIST,
    IDEOLOGY_LEVELS,
    INTEREST_LEVELS,
    SEED_ODDS,
    apply_cell_guard,
    blend_toward_independence,
    build_joint,
    cell_counts,
    ideology_marginal,
    independent_joint,
    interest_marginal,
    ipf,
    level_caps,
)


class TestAxisDefinition:
    def test_ideology_levels(self):
        assert IDEOLOGY_LEVELS == ("진보", "중도", "보수")

    def test_interest_levels(self):
        assert INTEREST_LEVELS == ("높음", "보통", "낮음")

    def test_marginals_sum_to_one(self):
        assert sum(interest_marginal().values()) == pytest.approx(1.0)
        assert sum(ideology_marginal().values()) == pytest.approx(1.0)

    def test_marginals_match_sources(self):
        # 이념 주변분포는 외부 조사 값 그대로
        assert ideology_marginal()["진보"] == pytest.approx(27.1 / 100.1, rel=1e-6)
        # 관심도는 config의 3수준 분포 정규화
        assert interest_marginal()["낮음"] > interest_marginal()["보통"]

    def test_no_party_label_as_ideology(self):
        # 정당 지지도를 성향 축으로 쓰지 않는다 (타겟 누수 방지)
        for name in IDEOLOGY_LEVELS:
            assert "당" not in name
        assert IDEOLOGY_DIST.get("무당") is None


class TestIPF:
    def test_reproduces_both_marginals(self):
        row = interest_marginal()
        col = ideology_marginal()
        m = ipf([[35, 26, 30], [24, 38, 30], [18, 55, 22]],
                [row[i] for i in INTEREST_LEVELS],
                [col[j] for j in IDEOLOGY_LEVELS])
        for a, i in enumerate(INTEREST_LEVELS):
            assert sum(m[a]) == pytest.approx(row[i], abs=1e-8)
        for b, j in enumerate(IDEOLOGY_LEVELS):
            assert sum(m[a][b] for a in range(3)) == pytest.approx(col[j], abs=1e-8)
        assert sum(sum(r) for r in m) == pytest.approx(1.0)

    def test_seed_shape_validation(self):
        with pytest.raises(ValueError):
            ipf([[1, 2]], [0.5, 0.5], [0.5, 0.5])
        with pytest.raises(ValueError):
            ipf([[0, 1], [1, 1]], [0.5, 0.5], [0.5, 0.5])

    def test_does_not_mutate_seed(self):
        seed = [[35.0, 26.0, 30.0], [24.0, 38.0, 30.0], [18.0, 55.0, 22.0]]
        snapshot = copy.deepcopy(seed)
        ipf(seed, [0.2, 0.35, 0.45], [0.27, 0.43, 0.30])
        assert seed == snapshot

    def test_seed_structure_preserved(self):
        # seed에서 진보가 보수보다 큰 행은 IPF 후에도 유지된다(오즈비 보존)
        m = ipf([[35, 26, 30], [24, 38, 30], [18, 55, 22]],
                [0.2, 0.35, 0.45], [0.27, 0.43, 0.30])
        # 높음 행: 진보 > 보수 > 중도
        assert m[0][0] > m[0][2] > m[0][1]


class TestBuildJoint:
    def test_rows_and_cols(self):
        d = build_joint()
        assert set(d) == set(INTEREST_LEVELS)
        assert all(set(r) == set(IDEOLOGY_LEVELS) for r in d.values())
        assert sum(sum(r.values()) for r in d.values()) == pytest.approx(1.0)

    def test_marginals_reproduced(self):
        d = build_joint()
        row = interest_marginal()
        col = ideology_marginal()
        for i in INTEREST_LEVELS:
            assert sum(d[i].values()) == pytest.approx(row[i], abs=1e-8)
        for j in IDEOLOGY_LEVELS:
            assert sum(d[i][j] for i in INTEREST_LEVELS) == pytest.approx(col[j], abs=1e-8)

    def test_high_interest_progressive_not_below_conservative(self):
        # C2에서는 고관심이 보수 41 : 진보 35로 역전돼 있었다. 구조 제약은 반대다.
        d = build_joint()
        assert d["높음"]["진보"] >= d["높음"]["보수"]

    def test_low_interest_moderate_concentrated(self):
        d = build_joint()
        share_moderate = d["낮음"]["중도"] / sum(d["낮음"].values())
        assert share_moderate > 0.45

    def test_deterministic(self):
        assert build_joint() == build_joint()

    def test_module_constant_matches_builder(self):
        assert CROSS_QUOTA == build_joint()

    def test_custom_seed(self):
        flat_seed = {i: {j: 1.0 for j in IDEOLOGY_LEVELS} for i in INTEREST_LEVELS}
        d = build_joint(flat_seed)
        # 균등 seed면 결합 = 독립
        ind = independent_joint()
        for i in INTEREST_LEVELS:
            for j in IDEOLOGY_LEVELS:
                assert d[i][j] == pytest.approx(ind[i][j], abs=1e-8)

    def test_seed_odds_not_benchmark_targets(self):
        # seed는 오즈(구조)일 뿐 확률이 아니다 — 합이 1이면 목표치를 그대로
        # 넣은 것일 수 있으므로 확인한다.
        for i in INTEREST_LEVELS:
            assert sum(SEED_ODDS[i].values()) != pytest.approx(100.0)


class TestCellGuard:
    def test_no_change_when_cells_are_large_enough(self):
        d = build_joint()
        adj, info = apply_cell_guard(d, 1000, min_cell=DEFAULT_MIN_CELL)
        assert info["adjusted"] is False
        assert _flat(adj) == pytest.approx(_flat(d))

    def test_adjusts_when_cell_too_small(self):
        d = build_joint()
        adj, info = apply_cell_guard(d, 300, min_cell=60)
        assert info["adjusted"] is True
        assert info["min_cell_after"] >= info["min_cell_before"]
        # 주변분포는 유지된다
        row = interest_marginal()
        for i in INTEREST_LEVELS:
            assert sum(adj[i].values()) == pytest.approx(row[i], abs=1e-8)

    def test_300_counts_min_cell_at_default(self):
        counts = cell_counts(build_joint(), 300, min_cell=DEFAULT_MIN_CELL)
        total = sum(sum(r.values()) for r in counts.values())
        assert total == 300
        assert min(min(r.values()) for r in counts.values()) >= DEFAULT_MIN_CELL

    def test_counts_sum_exactly_n_for_various_n(self):
        d = build_joint()
        for n in (30, 100, 300, 1000):
            counts = cell_counts(d, n)
            assert sum(sum(r.values()) for r in counts.values()) == n

    def test_guard_is_minimal(self):
        # 필요 이상으로 독립 쪽으로 당기지 않는다 (t가 1에 가까우면 과잉)
        d = build_joint()
        _, info = apply_cell_guard(d, 300, min_cell=DEFAULT_MIN_CELL)
        assert info["t"] < 0.95

    def test_invalid_n(self):
        with pytest.raises(ValueError):
            apply_cell_guard(build_joint(), 0)


class TestBlend:
    def test_t_zero_identity(self):
        d = build_joint()
        assert _flat(blend_toward_independence(d, 0.0)) == pytest.approx(_flat(d))

    def test_t_one_independent(self):
        d = build_joint()
        ind = independent_joint()
        assert _flat(blend_toward_independence(d, 1.0)) == pytest.approx(_flat(ind))

    def test_clamped(self):
        d = build_joint()
        assert _flat(blend_toward_independence(d, 5.0)) == pytest.approx(_flat(independent_joint()))


class TestLevelCaps:
    def test_shape(self):
        caps = level_caps()
        assert len(caps) == len(INTEREST_LEVELS) * len(IDEOLOGY_LEVELS)
        sample = caps["높음×진보"]
        assert sample["관심도"] == "높음"
        assert sample["이념"] == "진보"
        assert 0 < sample["비율"] < 100

    def test_ratios_sum_to_100(self):
        caps = level_caps()
        assert sum(v["비율"] for v in caps.values()) == pytest.approx(100.0, abs=0.3)

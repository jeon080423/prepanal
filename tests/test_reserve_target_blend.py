"""유보 목표 보정(추출 ↔ 생성 실현 평균) 테스트 — 11차 (피주임).

대상: core/reserve_target.blend_reserve_targets

고정하는 계약:
    ① 평균 — 적용 목표는 추출 목표와 실현 유보 비중의 가중 산술평균이다.
    ② 단위 — 실현은 `realized_reserve_shares`의 **퍼센트**를 받고, 목표는
       0~1 비중으로 돌려준다(두 단위를 섞지 않는다).
    ③ 실현 없음/이상값(0·100 초과·문자열) → 그 문항은 추출 목표 유지.
    ④ 허용 범위 — 결과는 항상 [low, high] 안으로 잘린다.
    ⑤ 순수 — 입력 dict를 수정하지 않고, 같은 입력이면 같은 결과.

실제 LLM 호출 없음. 벤치마크 수치 없음(tests/forbidden_tokens.txt 가드 전제).
"""

from __future__ import annotations

import pytest

from core.reserve_target import (RESERVE_TARGET_BLEND_WEIGHT,
                                 RESERVE_TARGET_MAX, RESERVE_TARGET_MIN,
                                 blend_reserve_targets)


class TestBlend:
    def test_takes_weighted_mean(self):
        out, info = blend_reserve_targets({"Q1": 0.07, "Q4": 0.17},
                                          {"Q1": 12.5, "Q4": 22.7})
        assert info["적용"] is True
        assert out["Q1"] == pytest.approx((0.07 + 0.125) / 2, abs=1e-9)
        assert out["Q4"] == pytest.approx((0.17 + 0.227) / 2, abs=1e-9)
        assert info["추출"]["Q1"] == pytest.approx(7.0, abs=0.05)
        assert info["실현"]["Q1"] == pytest.approx(12.5, abs=0.05)
        assert info["보정"]["Q1"] == pytest.approx(9.8, abs=0.05)
        assert info["변화"]["Q1"] == pytest.approx(2.8, abs=0.1)

    def test_default_weight_is_the_module_constant(self):
        out, info = blend_reserve_targets({"Q3": 0.10}, {"Q3": 20.0})
        assert info["가중"] == pytest.approx(RESERVE_TARGET_BLEND_WEIGHT)
        assert out["Q3"] == pytest.approx(
            RESERVE_TARGET_BLEND_WEIGHT * 0.10
            + (1.0 - RESERVE_TARGET_BLEND_WEIGHT) * 0.20, abs=1e-9)

    def test_weight_endpoints(self):
        only_extract, _ = blend_reserve_targets({"Q1": 0.08}, {"Q1": 30.0},
                                                weight=1.0)
        assert only_extract["Q1"] == pytest.approx(0.08)
        only_realized, _ = blend_reserve_targets({"Q1": 0.08}, {"Q1": 30.0},
                                                 weight=0.0)
        assert only_realized["Q1"] == pytest.approx(0.30)

    def test_missing_realized_keeps_extraction_target(self):
        out, info = blend_reserve_targets({"Q1": 0.08, "Q5": 0.13},
                                          {"Q1": 11.0})
        assert out["Q1"] == pytest.approx((0.08 + 0.11) / 2, abs=1e-9)
        assert out["Q5"] == pytest.approx(0.13)     # 실현 없음 → 추출 그대로
        assert "Q5" not in info["보정"]
        assert info["적용"] is True

    def test_no_realized_at_all_is_noop(self):
        out, info = blend_reserve_targets({"Q1": 0.08}, {})
        assert info["적용"] is False
        assert out == pytest.approx({"Q1": 0.08})

    def test_out_of_range_realized_is_ignored(self):
        # 0%·100% 초과·문자열은 실현으로 읽지 않는다(0으로 눌러 버리지 않는다).
        out, info = blend_reserve_targets(
            {"Q1": 0.10, "Q3": 0.10, "Q4": 0.10},
            {"Q1": 0.0, "Q3": 140.0, "Q4": "없음"})
        for qid in ("Q1", "Q3", "Q4"):
            assert out[qid] == pytest.approx(0.10)
            assert qid not in info["보정"]
        assert info["적용"] is False

    def test_result_is_clamped_to_allowed_range(self):
        out, info = blend_reserve_targets({"Q4": 0.40}, {"Q4": 90.0})
        assert out["Q4"] <= RESERVE_TARGET_MAX + 1e-12
        low, _ = blend_reserve_targets({"Q1": 0.03}, {"Q1": 0.1})
        assert low["Q1"] >= RESERVE_TARGET_MIN - 1e-12

    def test_blank_realized_share_keeps_target(self):
        # 응답이 하나도 없어 실현을 셀 수 없는 문항(빈 dict)도 추출 목표 유지.
        out, info = blend_reserve_targets({"Q2": 0.11}, {})
        assert out["Q2"] == pytest.approx(0.11)
        assert info["사유"] == "실현 값 없음 — 추출 목표 유지"

    def test_inputs_are_not_mutated_and_deterministic(self):
        targets = {"Q1": 0.07}
        realized = {"Q1": 12.5}
        first, _ = blend_reserve_targets(targets, realized)
        second, _ = blend_reserve_targets(targets, realized)
        assert targets == {"Q1": 0.07} and realized == {"Q1": 12.5}
        assert first == second

    def test_empty_targets(self):
        out, info = blend_reserve_targets({}, {"Q1": 12.0})
        assert out == {}
        assert info["적용"] is False


class TestWiring:
    """services 배선 — 배분 목표가 보정값이고 계측에 남는다."""

    def _rows(self, n_res=30, n_sub=70):
        res = "잘 모르겠다(의견 유보)"
        return ([{"Q3": "그렇다"}] * (n_sub // 2)
                + [{"Q3": "아니다"}] * (n_sub - n_sub // 2)
                + [{"Q3": res}] * n_res)

    def test_allocate_uses_blended_target(self):
        from core.reserve_alloc import allocate_reserve

        rows = self._rows()                      # 실현 유보 30%
        applied, info = blend_reserve_targets({"Q3": 0.10}, {"Q3": 30.0})
        out, alloc = allocate_reserve(rows, [
            {"id": "Q3", "text": "문항", "type": "single",
             "options": ["그렇다", "아니다", "잘 모르겠다(의견 유보)"]}],
            applied)
        assert info["적용"] is True
        assert applied["Q3"] == pytest.approx(0.20)
        assert alloc["문항"]["Q3"]["목표"] == pytest.approx(20.0, abs=0.05)
        assert alloc["문항"]["Q3"]["배분 후"] == pytest.approx(20.0, abs=1.0)
        # 보정이 없었다면(추출 10%) 더 많이 깎였을 것 — 실현 유보가 더 남는다.
        out2, alloc2 = allocate_reserve(rows, [
            {"id": "Q3", "text": "문항", "type": "single",
             "options": ["그렇다", "아니다", "잘 모르겠다(의견 유보)"]}],
            {"Q3": 0.10})
        assert alloc2["문항"]["Q3"]["이동 건수"] > alloc["문항"]["Q3"]["이동 건수"]

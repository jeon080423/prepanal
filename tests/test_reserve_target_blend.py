"""유보 목표 보정(추출 ↔ 생성 실현) 테스트 — 11차 · 12차 안전장치 (피주임).

대상: core/reserve_target.blend_reserve_targets

고정하는 계약:
    ① 평균 — 적용 목표는 추출 목표와 실현 유보 비중의 가중 산술평균이다
       (평균이 추출 목표를 **올리는** 경우).
    ② 하향 금지(12차) — 평균이 추출 목표보다 낮아지면 평균을 버리고 추출
       목표를 유지한다(둘 다 과소인 문항에서 목표를 더 끌어내리지 않는다).
       `allow_downgrade=True`로 11차 동작을 그대로 되살릴 수 있다.
    ③ 단위 — 실현은 `realized_reserve_shares`의 **퍼센트**를 받고, 목표는
       0~1 비중으로 돌려준다(두 단위를 섞지 않는다).
    ④ 실현 없음/이상값(0·100 초과·문자열) → 그 문항은 추출 목표 유지.
    ⑤ 허용 범위 — 결과는 항상 [low, high] 안으로 잘리고, 하한으로 잘린 값이
       추출 목표보다 낮아도 추출 목표를 지킨다.
    ⑥ 순수 — 입력 dict를 수정하지 않고, 같은 입력이면 같은 결과.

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


class TestDownwardSafety:
    """12차 안전장치 — 하향 보정 금지(둘 다 과소일 때 목표를 끌어내리지 않는다)."""

    def test_downward_mean_is_blocked(self):
        # 추출 7.0 · 실현 5.7 — 평균 6.3 대신 추출 7.0을 지킨다.
        out, info = blend_reserve_targets({"Q5": 0.07}, {"Q5": 5.7})
        assert out["Q5"] == pytest.approx(0.07, abs=1e-9)
        assert info["유지"]["Q5"] == pytest.approx(7.0, abs=0.05)
        assert info["차단"]["Q5"] == pytest.approx(-0.65, abs=0.05)
        assert "Q5" not in info["보정"]
        assert "Q5" not in info["변화"]
        assert info["적용"] is True
        assert info["사유"] == "하향 보정 차단 — 추출 목표 유지"

    def test_upward_mean_still_applies(self):
        # 11차가 개선한 쪽(실현 > 추출)은 그대로 평균한다 — 684호 Q4·Q5 재현.
        out, info = blend_reserve_targets({"Q4": 0.17}, {"Q4": 22.9})
        assert out["Q4"] == pytest.approx((0.17 + 0.229) / 2, abs=1e-9)
        assert info["보정"]["Q4"] == pytest.approx(20.0, abs=0.1)
        assert info["유지"] == {}

    def test_mixed_up_and_down(self):
        out, info = blend_reserve_targets(
            {"Q1": 0.10, "Q3": 0.08, "Q5": 0.07},
            {"Q1": 16.0, "Q3": 20.0, "Q5": 5.7})
        assert out["Q1"] == pytest.approx(0.13, abs=1e-9)      # 올라감
        assert out["Q3"] == pytest.approx(0.14, abs=1e-9)      # 올라감
        assert out["Q5"] == pytest.approx(0.07, abs=1e-9)      # 유지
        assert set(info["보정"]) == {"Q1", "Q3"}
        assert set(info["유지"]) == {"Q5"}
        assert "하향 보정 차단 1건" in info["사유"]

    def test_equal_values_do_not_move_target(self):
        out, info = blend_reserve_targets({"Q2": 0.12}, {"Q2": 12.0})
        assert out["Q2"] == pytest.approx(0.12, abs=1e-9)
        assert info["유지"] == {}

    def test_clamp_floor_never_lowers_below_extract(self):
        # 평균이 하한(2%)으로 잘려도 추출 목표(2.3%)보다 낮추지는 않는다.
        out, info = blend_reserve_targets({"Q1": 0.023}, {"Q1": 0.1})
        assert out["Q1"] == pytest.approx(0.023, abs=1e-9)
        assert info["유지"]["Q1"] == pytest.approx(2.3, abs=0.05)

    def test_allow_downgrade_restores_11th_behavior(self):
        out, info = blend_reserve_targets({"Q5": 0.07}, {"Q5": 5.7},
                                          allow_downgrade=True)
        assert out["Q5"] == pytest.approx((0.07 + 0.057) / 2, abs=1e-9)
        assert info["보정"]["Q5"] == pytest.approx(6.3, abs=0.05)
        assert info["유지"] == {}

    def test_safety_is_the_default(self):
        from core.reserve_target import RESERVE_TARGET_ALLOW_DOWNGRADE
        assert RESERVE_TARGET_ALLOW_DOWNGRADE is False
        out, _ = blend_reserve_targets({"Q5": 0.07}, {"Q5": 5.7})
        assert out["Q5"] == pytest.approx(0.07, abs=1e-9)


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

    def test_allocate_keeps_extract_target_when_realized_is_lower(self):
        """실현(5.7%)이 추출(7.0%)보다 낮아도 배분 목표는 7.0%에서 내려가지 않는다."""
        from core.reserve_alloc import allocate_reserve

        rows = ([{"Q5": "주식"}] * 94
                + [{"Q5": "잘 모르겠다(의견 유보)"}] * 6)      # 실현 유보 6%
        applied, info = blend_reserve_targets({"Q5": 0.07}, {"Q5": 6.0})
        assert applied["Q5"] == pytest.approx(0.07, abs=1e-9)
        out, alloc = allocate_reserve(rows, [
            {"id": "Q5", "text": "문항", "type": "single",
             "options": ["주식", "잘 모르겠다(의견 유보)"]}], applied)
        assert alloc["문항"]["Q5"]["목표"] == pytest.approx(7.0, abs=0.05)
        # 유보가 이미 목표 이하이면 배분이 깎을 것이 없다.
        assert alloc["문항"]["Q5"]["이동 건수"] == 0

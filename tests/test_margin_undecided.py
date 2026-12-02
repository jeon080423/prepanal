"""무당·유보 목표 보정 (이슈 #68) 테스트.

7차 검증에서 Q2 무당·유보가 목표(별도 마진 추출 중앙값)에 눌려 실측보다
크게 부족했고, 그 부족분이 민주·국힘을 비례 팽창시켜 Q2 TVD를 키웠다.
이 회차는 무당·유보 목표만 **별도 추출값과 표 셀가중값의 산술평균**으로
보정하고, 정당 지지 문항을 유보 상한 경로에서 완전히 뺀다.

검증 축:
    1) cell_weighted_party — IPF `보정 전`과 같은 정의(일치 고정)
    2) blend_undecided_margin — 평균 적용·스케일·질량 보존·no-op 경계
    3) 배선 — 목표·계측이 혼합값을 가리킨다, 표 행 폴백은 기존 그대로
    4) 상한 — 정당 문항은 (probs, None)·로그 없음
    5) 프롬프트 — 무당을 잔여로 계산하지 말라는 지시(수치 없음)

실제 LLM 호출·네트워크 없음. 비밀값 없음. 벤치마크 수치 없음.
"""

from __future__ import annotations

import json

import pytest

from core import political_block as pb
from core.political_block import (CELL_LABELS, UNDECIDED_BLEND_WEIGHT,
                                  blend_undecided_margin,
                                  build_margin_prompt, cell_weighted_party,
                                  detect_political_roles,
                                  reconcile_party_margin)
from core.strategies import _apply_cap_for_respondent
from tests.test_political_block import (CELL_WEIGHTS, MARGIN_ROW, NONE_OPT,
                                        NUDGED_MARGIN, POLITICAL_QS, PARTY_Q,
                                        _MarginStub, _raw, _run_service,
                                        _skewed_obj)

SQUEEZED = {
    "더불어민주당": 0.35, "국민의힘": 0.37, "조국혁신당": 0.05,
    "진보당": 0.01, "개혁신당": 0.02, "이외 정당/단체": 0.02, NONE_OPT: 0.18,
}
_PARTY_ONLY = {k: v for k, v in SQUEEZED.items() if k != NONE_OPT}


def _margin_row(none: float) -> dict:
    """무당·유보가 `none`인 정규화된 정당 분포(합 1)."""
    scale = (1.0 - none) / sum(_PARTY_ONLY.values())
    row = {k: v * scale for k, v in _PARTY_ONLY.items()}
    row[NONE_OPT] = none
    return row


LOW_UNDECIDED = _margin_row(0.10)
HIGH_UNDECIDED = _margin_row(0.29)


# ---------------------------------------------------------------------------
# 1) cell_weighted_party — IPF 보정 전과 같은 정의
# ---------------------------------------------------------------------------
class TestCellWeightedParty:
    def _table(self, margin=None) -> dict:
        return pb.parse_block_table(_raw(_skewed_obj(margin)), CELL_LABELS,
                                    POLITICAL_QS)

    def test_matches_reconcile_before(self):
        """IPF 계측의 '보정 전'과 같은 값이어야 한다(두 경로가 어긋나면
        무당 목표 혼합이 조용히 다른 분포를 기준으로 계산된다)."""
        table = self._table()
        weighted = cell_weighted_party(table, CELL_WEIGHTS)
        _new, info = reconcile_party_margin(table, CELL_WEIGHTS)
        for opt, value in info["보정 전"].items():
            assert weighted[opt] == pytest.approx(value, abs=1e-4)
        assert sum(weighted.values()) == pytest.approx(1.0)

    def test_empty_weights_are_even(self):
        table = self._table()
        even = {c: 1 for c in CELL_LABELS}
        assert cell_weighted_party(table, {}) == pytest.approx(
            cell_weighted_party(table, even))

    def test_missing_or_empty_table(self):
        assert cell_weighted_party(None) == {}
        assert cell_weighted_party({}) == {}
        assert cell_weighted_party({"cells": {}, "party_options": ["가"]}) == {}

    def test_cell_rows_are_normalized_like_reconcile(self):
        """셀 행 합이 1이 아니어도(모델이 소수점을 흘린 표) IPF와 같이
        행을 정규화한 뒤 가중한다."""
        table = self._table()
        for cell in table["cells"].values():
            cell["party"] = {k: v * 2.0 for k, v in cell["party"].items()}
        assert cell_weighted_party(table, CELL_WEIGHTS) == pytest.approx(
            cell_weighted_party(self._table(), CELL_WEIGHTS))


# ---------------------------------------------------------------------------
# 2) blend_undecided_margin — 순수 함수
# ---------------------------------------------------------------------------
class TestBlendUndecided:
    def _dist(self, none: float) -> dict:
        rest = {
            "더불어민주당": 0.40, "국민의힘": 0.32, "조국혁신당": 0.06,
            "진보당": 0.01, "개혁신당": 0.02, "이외 정당/단체": 0.01,
        }
        scale = (1.0 - none) / sum(rest.values())
        dist = {o: v * scale for o, v in rest.items()}
        dist[NONE_OPT] = none
        return dist

    def test_takes_arithmetic_mean(self):
        target = self._dist(0.10)
        table = self._dist(0.30)
        out, info = blend_undecided_margin(target, table)
        assert info["적용됨"] is True
        assert info["별도 추출"] == pytest.approx(0.10, abs=1e-4)
        assert info["표 셀가중"] == pytest.approx(0.30, abs=1e-4)
        # 11차: 가중은 상수가 정한다(추출 0.25 · 표 0.75).
        expected = (UNDECIDED_BLEND_WEIGHT * 0.10
                    + (1.0 - UNDECIDED_BLEND_WEIGHT) * 0.30)
        assert out[NONE_OPT] == pytest.approx(expected, abs=1e-4)
        assert UNDECIDED_BLEND_WEIGHT <= 0.5      # 표 셀가중 쪽에 무게
        assert sum(out.values()) == pytest.approx(1.0)
        assert info["변화(%p)"] == pytest.approx((expected - 0.10) * 100,
                                                abs=0.1)

    def test_party_options_keep_relative_structure(self):
        target = self._dist(0.10)
        out, _info = blend_undecided_margin(target, self._dist(0.30))
        ratio_before = target["더불어민주당"] / target["국민의힘"]
        ratio_after = out["더불어민주당"] / out["국민의힘"]
        assert ratio_after == pytest.approx(ratio_before)
        # 비무당 보기는 모두 같은 비율로 스케일된다.
        scale = out["더불어민주당"] / target["더불어민주당"]
        for opt in ("국민의힘", "조국혁신당", "진보당"):
            assert out[opt] == pytest.approx(target[opt] * scale)

    def test_inputs_are_not_mutated(self):
        target = self._dist(0.10)
        table = self._dist(0.30)
        snapshot = (dict(target), dict(table))
        blend_undecided_margin(target, table)
        assert target == snapshot[0] and table == snapshot[1]

    def test_multiple_undecided_options_keep_split(self):
        target = {"더불어민주당": 0.70, "지지하는 정당 없다": 0.20,
                  "잘 모르겠다": 0.10}
        table = {"더불어민주당": 0.40, "지지하는 정당 없다": 0.30,
                 "잘 모르겠다": 0.30}
        out, info = blend_undecided_margin(target, table)
        assert info["무당 보기"] == ["지지하는 정당 없다", "잘 모르겠다"]
        total = out["지지하는 정당 없다"] + out["잘 모르겠다"]
        expected = (UNDECIDED_BLEND_WEIGHT * 0.30
                    + (1.0 - UNDECIDED_BLEND_WEIGHT) * 0.60)
        assert total == pytest.approx(expected, abs=1e-4)
        assert out["지지하는 정당 없다"] / out["잘 모르겠다"] == pytest.approx(2.0)

    def test_no_undecided_option_is_noop(self):
        target = {"찬성": 0.6, "반대": 0.4}
        out, info = blend_undecided_margin(target, {"찬성": 0.9, "반대": 0.1})
        assert info["적용됨"] is False
        assert info["사유"] == "무당·유보 보기 없음"
        assert out == pytest.approx(target)

    def test_table_without_undecided_mass_is_noop(self):
        target = self._dist(0.12)
        table = dict(self._dist(0.30))
        table.pop(NONE_OPT)
        out, info = blend_undecided_margin(target, table)
        assert info["적용됨"] is False
        assert info["사유"] == "표에 무당 질량 없음"
        assert out[NONE_OPT] == pytest.approx(0.12, abs=1e-4)

    def test_target_without_undecided_is_noop(self):
        target = dict(self._dist(0.12))
        target[NONE_OPT] = 0.0
        out, info = blend_undecided_margin(target, self._dist(0.30))
        assert info["적용됨"] is False
        assert info["사유"] == "별도 추출 무당 없음"
        assert out[NONE_OPT] == pytest.approx(0.0)

    def test_empty_target(self):
        out, info = blend_undecided_margin({}, {})
        assert out == {} and info["적용됨"] is False

    def test_weight_endpoints(self):
        target = self._dist(0.10)
        table = self._dist(0.30)
        only_sep, info = blend_undecided_margin(target, table, weight=1.0)
        assert info["적용됨"] is False            # 별도 추출 그대로
        assert only_sep[NONE_OPT] == pytest.approx(0.10, abs=1e-4)
        only_table, info = blend_undecided_margin(target, table, weight=0.0)
        assert info["적용됨"] is True
        assert only_table[NONE_OPT] == pytest.approx(0.30, abs=1e-4)

    def test_partial_weight(self):
        target = self._dist(0.10)
        table = self._dist(0.30)
        out, _info = blend_undecided_margin(target, table, weight=0.25)
        assert out[NONE_OPT] == pytest.approx(0.25 * 0.10 + 0.75 * 0.30,
                                              abs=1e-4)


# ---------------------------------------------------------------------------
# 3) 배선 — 마진 추출 뒤 목표가 혼합값이고 계측이 남는다
# ---------------------------------------------------------------------------
class TestMarginWiring:
    def test_target_undecided_is_blended(self):
        stub = _MarginStub(table=_skewed_obj(LOW_UNDECIDED),
                           margin_rows=[LOW_UNDECIDED, LOW_UNDECIDED])
        svc, df = _run_service(POLITICAL_QS, stub)
        summary = (svc.last_estimation or {})["정치 블록 표"]
        est = summary["마진 추정"]
        und = est["무당 목표"]
        assert und["적용됨"] is True
        assert est["중앙값"][NONE_OPT] == pytest.approx(und["적용"], abs=1e-3)
        # 원값(별도 추출 중앙값)은 보존된다.
        assert est["별도 추출 중앙값"][NONE_OPT] == pytest.approx(0.10, abs=1e-3)
        # 적용 목표는 두 값 사이에 있다.
        assert und["별도 추출"] < und["적용"] < und["표 셀가중"]
        # IPF 목표도 혼합값이다(무당이 표 셀가중 쪽에서 내려온다).
        margin = summary["마진 보정"]
        assert margin["적용"] is True and margin["수렴"] is True
        assert margin["목표"][NONE_OPT] == pytest.approx(und["적용"], abs=1e-3)
        # 최종 Q2는 표본 변동이 있어도 무당이 별도 추출값보다 많다.
        share = (df["Q2"] == NONE_OPT).mean()
        assert share > und["별도 추출"]

    def test_no_undecided_mass_keeps_plain_median(self):
        obj = _skewed_obj(LOW_UNDECIDED)
        for cell in obj:
            if cell == "전체":
                continue
            # 표에 무당 보기가 아예 없는 셀 행(합 1 유지).
            obj[cell]["party"] = dict(_margin_row(0.0))
        stub = _MarginStub(table=obj, margin_rows=[LOW_UNDECIDED])
        svc, _df = _run_service(POLITICAL_QS, stub)
        est = (svc.last_estimation or {})["정치 블록 표"]["마진 추정"]
        assert est["무당 목표"]["적용됨"] is False
        assert est["중앙값"][NONE_OPT] == pytest.approx(0.10, abs=1e-3)
        assert "별도 추출 중앙값" not in est

    def test_fallback_to_table_row_is_unchanged(self):
        stub = _MarginStub(table=_skewed_obj(SQUEEZED),
                           margin_raw="추정할 수 없습니다")
        svc, df = _run_service(POLITICAL_QS, stub)
        summary = (svc.last_estimation or {})["정치 블록 표"]
        assert summary["마진 추정"]["적용"] is False
        assert summary["마진 보정"]["목표 출처"] == "표 행"
        assert len(df) == 300


# ---------------------------------------------------------------------------
# 4) 정당 문항은 유보 상한 경로에서 빠진다
# ---------------------------------------------------------------------------
class TestPartyQuestionSkipsCap:
    def _ctx(self):
        class _Ctx:
            pass

        return _Ctx()

    def test_pure_reserve_in_party_question_is_untouched(self):
        """정당 지지 문항에 순수 유보 보기('잘 모르겠다')가 따로 있어도
        상한을 걸지 않는다(무당은 실제 응답 범주)."""
        q = {"id": "Q2", "text": "현재 어느 정당을 지지하십니까?", "type": "single",
             "options": ["더불어민주당", "국민의힘", "잘 모르겠다"]}
        probs = {"더불어민주당": 0.35, "국민의힘": 0.30, "잘 모르겠다": 0.35}
        ctx = self._ctx()
        out, info = _apply_cap_for_respondent(ctx, q, probs, "낮음")
        assert info is None
        assert out is probs
        assert getattr(ctx, "cap_log", None) is None

    def test_non_party_question_is_still_capped(self):
        q = {"id": "Q3", "text": "이 정책에 찬성하십니까?", "type": "single",
             "options": ["찬성", "반대", "잘 모르겠다(의견 유보)"]}
        probs = {"찬성": 0.35, "반대": 0.30, "잘 모르겠다(의견 유보)": 0.35}
        ctx = self._ctx()
        out, info = _apply_cap_for_respondent(ctx, q, probs, "낮음")
        assert info["capped"] is True
        assert out["잘 모르겠다(의견 유보)"] == pytest.approx(0.20)


# ---------------------------------------------------------------------------
# 5) 프롬프트 — 무당을 잔여로 계산하지 말라는 지시
# ---------------------------------------------------------------------------
class TestMarginPrompt:
    def _prompt(self) -> str:
        return build_margin_prompt(detect_political_roles(POLITICAL_QS),
                                   POLITICAL_QS)

    def test_asks_not_to_treat_undecided_as_residual(self):
        prompt = self._prompt()
        assert "잔여로 계산하지 마세요" in prompt
        assert "먼저 정하고" in prompt
        assert NONE_OPT in prompt

    def test_still_has_no_benchmark_numbers(self):
        prompt = self._prompt()
        # 수치 자체는 tests/forbidden_tokens.txt의 전역 가드가 막는다
        # (여기서 그 값을 다시 적으면 가드가 이 파일을 먼저 잡는다).
        for token in ("갤럽", "684", "실제 조사 결과"):
            assert token not in prompt


# ---------------------------------------------------------------------------
# 6) 표시 — 한 줄 요약과 상세 표가 적용 목표를 가리킨다
# ---------------------------------------------------------------------------
class TestDisplay:
    def _summary(self) -> dict:
        return {
            "사용": True, "셀 수": 9, "시도": 1, "응답자": 300,
            "마진 추정": {"적용": True, "표본 수": 2,
                          "회차": [dict(NUDGED_MARGIN), dict(NUDGED_MARGIN)],
                          "중앙값": {**dict(NUDGED_MARGIN), NONE_OPT: 0.16},
                          "별도 추출 중앙값": dict(NUDGED_MARGIN),
                          "무당 목표": {"적용됨": True, "별도 추출": 0.22,
                                        "표 셀가중": 0.10, "적용": 0.16}},
            "마진 보정": {"적용": True, "목표 출처": "별도 추출",
                          "목표": {**dict(NUDGED_MARGIN), NONE_OPT: 0.16},
                          "보정 전": dict(NUDGED_MARGIN),
                          "보정 후": {**dict(NUDGED_MARGIN), NONE_OPT: 0.16},
                          "최대편차": 0.001, "반복": 4, "수렴": True},
        }

    def test_summary_line_mentions_blend(self):
        from core.diagnostics import format_political_block

        text = format_political_block(self._summary())
        assert "마진 보정(목표: 별도 추출 2회 중앙값)" in text
        assert "무당·유보 혼합" in text

    def test_detail_table_shows_applied_target(self):
        from core.diagnostics import margin_detail_tables

        margin_rows, _rec = margin_detail_tables(self._summary())
        row = next(r for r in margin_rows if r["보기"] == NONE_OPT)
        assert row["중앙값·목표(%)"] == pytest.approx(16.0)

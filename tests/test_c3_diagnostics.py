"""C3 진단 스크립트 계약 테스트 (피주임).

대상: benchmarks/c3_diagnostics.py
- 실제치를 하드코딩하지 않고 인자로 받는다(누설 가드·과적합 방지)
- 판정선이 사전 등록 값으로 PASS/FAIL을 내고, C2와 같은 결과를 재현한다
- 관심도·이념 교차표와 무당 제외 비율을 계산한다
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "benchmarks" / "c3_diagnostics.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("c3_diagnostics", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


diag = _load_module()

ACTUALS = {
    "Q1": {"잘하고 있다": 41, "잘못하고 있다": 50,
           "어느 쪽도 아니다 / 잘 모르겠다(의견 유보)": 9},
    "Q2": {"더불어민주당": 37, "국민의힘": 30,
           "지지하는 정당 없다 / 잘 모르겠다": 26, "조국혁신당": 7},
}


def _rows(q1, q2, interest, ideology=None):
    out = []
    for a, b, i in zip(q1, q2, interest):
        row = {"Q1": a, "Q2": b, "프로필_정치 관심도": i}
        if ideology:
            row["프로필_정치 성향"] = ideology[len(out) % len(ideology)]
        out.append(row)
    return out


class TestBasics:
    def test_reserve_detection(self):
        assert diag.is_reserve("잘 모르겠다(의견 유보)")
        assert diag.is_reserve("지지하는 정당 없다 / 잘 모르겠다")
        assert not diag.is_reserve("더불어민주당")

    def test_distribution_sums_to_100(self):
        rows = _rows(["가"] * 3 + ["나"] * 1, ["민주"] * 4, ["높음"] * 4)
        d = diag.distribution(rows, "Q1")
        assert sum(d.values()) == pytest.approx(100.0)

    def test_first_rank_excludes_reserve(self):
        rows = _rows(["잘 모르겠다(의견 유보)"] * 8 + ["잘못하고 있다"] * 2,
                     ["민주"] * 10, ["낮음"] * 10)
        assert diag.first_rank(diag.distribution(rows, "Q1")) == "잘못하고 있다"


class TestEvaluate:
    def test_reserved_overshoot_fails(self):
        # Q1 유보를 과대하게 만든 표본 → 판정선 FAIL
        n = 100
        q1 = ["어느 쪽도 아니다 / 잘 모르겠다(의견 유보)"] * 16 + ["잘못하고 있다"] * 50 + ["잘하고 있다"] * 34
        q2 = ["더불어민주당"] * 27 + ["국민의힘"] * 31 + ["지지하는 정당 없다 / 잘 모르겠다"] * 26 + ["조국혁신당"] * 16
        rows = _rows(q1, q2, ["보통"] * n)
        rep = diag.evaluate(rows, ACTUALS)
        checks = {c["항목"]: c["결과"] for c in rep["판정선"]}
        assert any(k.startswith("Q1 유보") and v == "FAIL" for k, v in checks.items())
        assert any(k.startswith("Q2 1순위") and v == "FAIL" for k, v in checks.items())

    def test_good_sample_passes(self):
        n = 100
        q1 = ["어느 쪽도 아니다 / 잘 모르겠다(의견 유보)"] * 9 + ["잘못하고 있다"] * 50 + ["잘하고 있다"] * 41
        q2 = ["더불어민주당"] * 37 + ["국민의힘"] * 30 + ["지지하는 정당 없다 / 잘 모르겠다"] * 26 + ["조국혁신당"] * 7
        rows = _rows(q1, q2, ["보통"] * n)
        rep = diag.evaluate(rows, ACTUALS)
        q2_check = [c for c in rep["판정선"] if c["항목"].startswith("Q2 1순위")][0]
        assert q2_check["결과"] == "PASS"

    def test_crosstab_decided_shares(self):
        n = 40
        q2 = (["더불어민주당"] * 20 + ["국민의힘"] * 10
              + ["지지하는 정당 없다 / 잘 모르겠다"] * 10)
        rows = _rows(["가"] * n, q2, ["높음"] * n)
        rep = diag.evaluate(rows, ACTUALS)
        g = rep["관심도별 Q2"]["높음"]
        assert g["n"] == n
        assert g["유보·무당"] == pytest.approx(25.0)
        assert g["무당 제외"]["더불어민주당"] == pytest.approx(66.7)

    def test_ideology_crosstab_when_column_present(self):
        n = 30
        rows = _rows(["가"] * n, ["더불어민주당"] * n, ["보통"] * n,
                     ideology=["진보", "중도", "보수"])
        rep = diag.evaluate(rows, ACTUALS)
        assert "이념별 Q2" in rep
        assert set(rep["이념별 Q2"]) == {"진보", "중도", "보수"}
        assert sum(rep["관심도×이념 셀"].values()) == n


class TestNoHardcodedTargets:
    def test_script_does_not_embed_benchmark_numbers(self):
        # 실제치는 --actuals로만 받는다. 스크립트 본문에 금지 토큰 쌍
        # (라벨 + 벤치마크 수치)이 근접 출현하면 과적합·누설 위험이다.
        # 금지 토큰은 tests/forbidden_tokens.txt에서 읽는다 — 테스트 파일
        # 자체가 그 수치를 담지 않게 하기 위해서다.
        tokens_path = REPO / "tests" / "forbidden_tokens.txt"
        pairs = [line.split("\t") for line in
                 tokens_path.read_text(encoding="utf-8").splitlines()
                 if line.strip() and not line.startswith("#")]
        text = SCRIPT.read_text(encoding="utf-8")
        for pair in pairs:
            label, value = pair[0].strip(), pair[1].strip()
            if label not in text or value not in text:
                continue
            # 두 토큰이 2000자 안에 함께 있으면 누설
            li = text.find(label)
            vi = text.find(value)
            assert abs(li - vi) > 2000, f"누설 의심: {label} + {value}"

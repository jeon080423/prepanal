"""청소년 판정 도구 계약 테스트 (이슈 #17).

대상: benchmarks/youth_2024_validation.py
- 실측 기준값을 코드에 두지 않고 인자로 받는다(누설 가드·과적합 방지)
- 사전 등록 판정선 3개(평균 MAE·1순위·평균 TVD)로 PASS/FAIL을 낸다
- 방향(학교급·프로필 축)·개인 수준 앵커(P1·P2)를 보조로 산출한다
- 요약/문항별/학교급별/앵커 4시트 xlsx와 md를 만든다

테스트의 기준값은 전부 **가짜 수치**다 — 실제 조사 수치는 저장소에 넣지 않는다.
"""

from __future__ import annotations

import csv
import importlib.util
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "benchmarks" / "youth_2024_validation.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("youth_2024_validation", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


val = _load_module()

# 보기 이름은 방향 규칙의 표식('매우', '한 번도 없음')이 해석되도록 고른다.
OPTS = ["한 번도 없음", "가끔", "매우 그렇다"]


def _question(qid: str, overall: dict, groups: dict | None = None) -> dict:
    return {"label": f"{qid} 테스트", "options": OPTS, "table": f"T-{qid}",
            "n": 1000, "overall": overall, "groups": groups or {}}


TARGETS = {
    "source": {"survey": "테스트 조사(가짜 수치)"},
    "questions": {
        "Q1": _question(
            "Q1", {"한 번도 없음": 20.0, "가끔": 30.0, "매우 그렇다": 50.0},
            {"학교급": {
                "초등학교": {"한 번도 없음": 10.0, "가끔": 20.0, "매우 그렇다": 70.0},
                "중학교": {"한 번도 없음": 20.0, "가끔": 30.0, "매우 그렇다": 50.0},
                "고등학교": {"한 번도 없음": 30.0, "가끔": 40.0, "매우 그렇다": 30.0},
            },
                "학업성적": {
                "상": {"매우 그렇다": 80.0}, "중": {"매우 그렇다": 60.0},
                "하": {"매우 그렇다": 40.0},
            }}),
        "Q2": _question("Q2", {"한 번도 없음": 10.0, "가끔": 40.0,
                               "매우 그렇다": 50.0}),
    },
}

PERFECT = {"Q1": {"한 번도 없음": 20, "가끔": 30, "매우 그렇다": 50},
           "Q2": {"한 번도 없음": 10, "가끔": 40, "매우 그렇다": 50}}


def _rows_for(spec: dict[str, dict[str, int]],
              school: str | None = None) -> list[dict]:
    """{문항: {보기: 인원}} → 문항별로 만든 행을 합친 목록."""
    per_q: list[list[dict]] = []
    for qid, counts in spec.items():
        items: list[dict] = []
        for option, n in counts.items():
            items.extend({qid: option} for _ in range(n))
        per_q.append(items)
    total = max(len(items) for items in per_q)
    rows: list[dict] = []
    for i in range(total):
        row: dict = {}
        for items in per_q:
            if i < len(items):
                row.update(items[i])
        if school:
            row["프로필_학교급"] = school
        rows.append(row)
    return rows


def _rows(counts: dict[str, int], school: str | None = None,
          extra: dict | None = None, qid: str = "Q1") -> list[dict]:
    rows = _rows_for({qid: counts}, school)
    if extra:
        for row in rows:
            row.update(extra)
    return rows


# ---------------------------------------------------------------------------
# 순수 계산
# ---------------------------------------------------------------------------
class TestMetrics:
    def test_answer_stats_and_missing(self):
        rows = _rows({"매우 그렇다": 3, "한 번도 없음": 1}) + [{"Q1": ""}, {"Q1": None}]
        stats = val.answer_stats(rows, "Q1", OPTS)
        assert stats["응답"] == 4
        assert stats["결측"] == 2
        assert stats["분포"]["매우 그렇다"] == pytest.approx(75.0)
        assert stats["분포"]["가끔"] == pytest.approx(0.0)

    def test_unknown_option_is_reported_not_dropped(self):
        rows = _rows({"매우 그렇다": 3}) + [{"Q1": "모름"}]
        stats = val.answer_stats(rows, "Q1", OPTS)
        assert stats["정의 밖"] == {"모름": 1}
        # 정의 밖 응답은 분모에 남는다 → 합이 100 미만
        assert sum(stats["분포"].values()) == pytest.approx(75.0)

    def test_mae_and_tvd(self):
        dist = {"낮음": 10.0, "중간": 20.0, "높음": 70.0}
        real = {"낮음": 20.0, "중간": 30.0, "높음": 50.0}
        assert val.mae(dist, real) == pytest.approx((10 + 10 + 20) / 3)
        assert val.tvd(dist, real) == pytest.approx(20.0)

    def test_first_rank_is_deterministic_on_tie(self):
        assert val.first_rank({"나": 50.0, "가": 50.0}) == "가"

    def test_first_rank_on_empty(self):
        assert val.first_rank({}) is None

    def test_judgment_thresholds_are_pre_registered(self):
        # 판정선은 사전 등록값 — 바뀌면 설계 §7과 어긋난다.
        assert val.MEAN_MAE_MAX == 4.0
        assert val.TOP1_MIN == 4
        assert val.MEAN_TVD_MAX == 12.0

    def test_module_has_no_benchmark_values(self):
        text = SCRIPT.read_text(encoding="utf-8")
        assert "갤럽" not in text
        assert "Ⅲ-" not in text  # 표 번호는 기준값 파일에서 온다


# ---------------------------------------------------------------------------
# 방향 규칙
# ---------------------------------------------------------------------------
class TestDirection:
    def _rule(self, rule_id: str) -> dict:
        return next(r for r in val.DIRECTION_RULES if r["id"] == rule_id)

    def test_school_direction_matches(self):
        rows = (_rows({"한 번도 없음": 10, "가끔": 20, "매우 그렇다": 70}, "초등학교")
                + _rows({"한 번도 없음": 20, "가끔": 30, "매우 그렇다": 50}, "중학교")
                + _rows({"한 번도 없음": 30, "가끔": 40, "매우 그렇다": 30}, "고등학교"))
        result = val.evaluate_direction(rows, TARGETS, self._rule("D4"))
        assert result["일치"] is True
        assert result["상태"] == "일치"

    def test_school_direction_mismatch(self):
        rows = (_rows({"한 번도 없음": 10, "가끔": 20, "매우 그렇다": 10}, "초등학교")
                + _rows({"한 번도 없음": 20, "가끔": 30, "매우 그렇다": 50}, "중학교")
                + _rows({"한 번도 없음": 30, "가끔": 40, "매우 그렇다": 70}, "고등학교"))
        result = val.evaluate_direction(rows, TARGETS, self._rule("D4"))
        assert result["일치"] is False

    def test_missing_group_is_not_judged(self):
        rows = (_rows({"한 번도 없음": 10, "가끔": 20, "매우 그렇다": 70}, "초등학교")
                + _rows({"한 번도 없음": 20, "가끔": 30, "매우 그렇다": 50}, "중학교"))
        result = val.evaluate_direction(rows, TARGETS, self._rule("D4"))
        assert result["일치"] is None
        assert result["상태"] == "확인 불가"

    def test_missing_target_group_is_not_judged(self):
        # 기준값에 학업성적 집단이 없는 Q2 → D1/Q2 조합은 확인 불가
        rows = _rows({"매우 그렇다": 5}, "중학교", {"프로필_학업성적": "상"}, qid="Q2")
        result = val.evaluate_direction(rows, TARGETS, self._rule("D1"))
        assert result["일치"] is None

    def test_profile_direction_uses_target_values(self):
        # Q1 '매우' × 학업성적: 실측 상>중>하에 맞게 생성되면 일치
        rows = (_rows({"매우 그렇다": 8, "가끔": 2}, extra={"프로필_학업성적": "상"})
                + _rows({"매우 그렇다": 6, "가끔": 4}, extra={"프로필_학업성적": "중"})
                + _rows({"매우 그렇다": 4, "가끔": 6}, extra={"프로필_학업성적": "하"}))
        result = val.evaluate_direction(rows, TARGETS, self._rule("D1"))
        assert result["일치"] is True

    def test_option_marker_resolution(self):
        question = {"options": ["전혀 그렇지 않다", "매우 그렇다"]}
        assert val.resolve_option(question, "매우") == "매우 그렇다"
        assert val.resolve_option(question, "없는 표식") is None


# ---------------------------------------------------------------------------
# 로딩
# ---------------------------------------------------------------------------
class TestLoading:
    def test_load_responses_handles_bom_and_korean(self, tmp_path):
        path = tmp_path / "responses.csv"
        with path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=["프로필_학교급", "Q1"])
            writer.writeheader()
            writer.writerow({"프로필_학교급": "중학교", "Q1": "매우 그렇다"})
        columns, rows = val.load_responses(path)
        assert columns == ["프로필_학교급", "Q1"]
        assert rows == [{"프로필_학교급": "중학교", "Q1": "매우 그렇다"}]

    def test_load_responses_empty_file(self, tmp_path):
        path = tmp_path / "empty.csv"
        path.write_text("Q1\n", encoding="utf-8")
        with pytest.raises(ValueError, match="행이 없습니다"):
            val.load_responses(path)

    def test_load_targets_rejects_missing_option(self, tmp_path):
        bad = json.loads(json.dumps(TARGETS))
        bad["questions"]["Q1"]["overall"] = {"한 번도 없음": 50.0, "가끔": 50.0}
        path = tmp_path / "targets.json"
        path.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
        with pytest.raises(ValueError, match="없는 보기"):
            val.load_targets(path)

    def test_load_targets_rejects_non_numeric(self, tmp_path):
        bad = json.loads(json.dumps(TARGETS))
        bad["questions"]["Q1"]["overall"]["매우 그렇다"] = "오십"
        path = tmp_path / "targets.json"
        path.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
        with pytest.raises(ValueError, match="숫자가 아닙니다"):
            val.load_targets(path)

    def test_require_columns_reports_missing(self):
        with pytest.raises(ValueError, match="Q2"):
            val.require_columns(["Q1", "프로필_학교급"], TARGETS)


# ---------------------------------------------------------------------------
# 평가·판정
# ---------------------------------------------------------------------------
class TestEvaluate:
    def test_perfect_sample_passes(self):
        report = val.evaluate(_rows_for(PERFECT), TARGETS)
        assert report["1차 판정"] == "통과"
        assert report["미달 항목"] == []
        assert report["문항"]["Q1"]["MAE"] == pytest.approx(0.0)
        assert report["문항"]["Q1"]["1순위 일치"] is True
        assert report["판정선"][1]["측정"] == "2/2"

    def test_skewed_sample_fails(self):
        report = val.evaluate(_rows_for(
            {"Q1": {"가끔": 100}, "Q2": {"가끔": 100}}), TARGETS)
        assert report["1차 판정"] == "미달"
        assert "평균 MAE" in report["미달 항목"]
        assert "평균 TVD" in report["미달 항목"]

    def test_n_warning(self):
        small = val.evaluate(_rows_for(PERFECT), TARGETS)
        assert any("표본 수" in w for w in small["경고"])
        big_counts = {q: {opt: n * 3 for opt, n in dist.items()}
                      for q, dist in PERFECT.items()}
        big = val.evaluate(_rows_for(big_counts), TARGETS)
        assert not any("표본 수" in w for w in big["경고"])
        off = val.evaluate(_rows_for(
            {"Q1": {"한 번도 없음": 20, "가끔": 30, "매우 그렇다": 50},
             "Q2": {"한 번도 없음": 10, "가끔": 40, "매우 그렇다": 50, "여분": 1}}),
            TARGETS)
        assert any("표본 수" in w for w in off["경고"])

    def test_personal_none_without_questions(self):
        report = val.evaluate(_rows({"매우 그렇다": 10}), TARGETS, None)
        assert report["개인 수준"]["P1"] is None
        p_rows = [s for s in report["보조"] if s["지표"].startswith("P1")]
        assert p_rows[0]["측정"] == "계산 안 함"

    def test_personal_measured_with_questions(self):
        questions = [
            {"id": "Q1", "type": "single",
             "options": ["전혀 그렇지 않다", "그렇지 않은 편이다", "그런 편이다",
                         "매우 그렇다"]},
            {"id": "Q4", "type": "single",
             "options": ["한 번도 없음", "일 년에 1-2회 정도",
                         "2-3개월에 1-2회 정도", "한 달에 1-2회 정도",
                         "1주일에 1-2회 이상"]},
        ]
        rows = []
        for option in ("매우 그렇다", "그런 편이다"):
            for q4 in ("한 번도 없음", "한 달에 1-2회 정도"):
                rows.append({"Q1": option, "Q4": q4, "프로필_학교급": "중학교"})
        report = val.evaluate(rows, TARGETS, questions)
        assert report["개인 수준"]["P1"] is not None
        assert report["개인 수준"]["P2"] is not None
        assert any(s["지표"].startswith("P1") and "(" in s["측정"]
                   for s in report["보조"])

    def test_direction_rows_cover_all_rules(self):
        report = val.evaluate(_rows({"매우 그렇다": 10}, "중학교"), TARGETS)
        assert len(report["방향"]) == len(val.DIRECTION_RULES)
        states = {d["규칙"]: d["상태"] for d in report["방향"]}
        assert states["D4"] == "확인 불가"  # 학교급 집단이 하나뿐


# ---------------------------------------------------------------------------
# 출력 (md·xlsx)
# ---------------------------------------------------------------------------
class TestOutput:
    def _report(self):
        return val.evaluate(_rows_for(PERFECT), TARGETS, label="t", seed="42",
                            note="메모", responses_name="r.csv",
                            targets_name="t.json")

    def test_markdown_sections_and_tables(self, tmp_path):
        report = self._report()
        path = val.write_markdown(report, tmp_path / "out.md")
        text = path.read_text(encoding="utf-8")
        for title in ("## 1. 요약", "## 2. 문항별", "## 3. 학교급별", "## 4. 앵커",
                      "## 5. 출처·표 번호"):
            assert title in text
        assert "T-Q1" in text          # 표 번호가 산출물에 남는다
        assert "PASS" in text and "1차 판정" in text
        assert "저장소에 커밋하지 않는다" in text

    def test_xlsx_has_four_sheets(self, tmp_path):
        openpyxl = pytest.importorskip("openpyxl")
        report = self._report()
        path = val.write_xlsx(report, tmp_path / "out.xlsx")
        wb = openpyxl.load_workbook(path)
        assert wb.sheetnames == ["요약", "문항별", "학교급별", "앵커"]
        summary_values = [str(c.value) for row in wb["요약"].iter_rows()
                          for c in row if c.value is not None]
        assert any("평균 MAE" in v for v in summary_values)
        assert any(v == "보조" for v in summary_values)

    def test_cli_reproducible_and_fail_on_miss(self, tmp_path):
        targets = tmp_path / "targets.json"
        targets.write_text(json.dumps(TARGETS, ensure_ascii=False), encoding="utf-8")

        good = tmp_path / "good.csv"
        with good.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=["프로필_학교급", "Q1", "Q2"])
            writer.writeheader()
            for row in _rows_for(PERFECT, "중학교"):
                writer.writerow({"프로필_학교급": "중학교",
                                 "Q1": row["Q1"], "Q2": row["Q2"]})
        code = val.main(["--responses", str(good), "--targets", str(targets),
                         "--out-dir", str(tmp_path / "out"), "--label", "run1"])
        assert code == 0
        md = tmp_path / "out" / "youth-validation-run1.md"
        assert md.exists()
        assert (tmp_path / "out" / "youth-validation-run1.xlsx").exists()
        first = md.read_text(encoding="utf-8")
        # 같은 입력으로 다시 실행하면 같은 표가 나온다(시각 줄 제외)
        val.main(["--responses", str(good), "--targets", str(targets),
                  "--out-dir", str(tmp_path / "out"), "--label", "run1"])
        second = md.read_text(encoding="utf-8")
        strip = lambda text: [ln for ln in text.splitlines()
                              if not ln.startswith("- 작성 시각")]
        assert strip(first) == strip(second)

        bad = tmp_path / "bad.csv"
        with bad.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=["Q1", "Q2"])
            writer.writeheader()
            for _ in range(20):
                writer.writerow({"Q1": "가끔", "Q2": "가끔"})
        code = val.main(["--responses", str(bad), "--targets", str(targets),
                         "--out-dir", str(tmp_path / "out"), "--label", "run2",
                         "--fail-on-miss"])
        assert code == 1

    def test_cli_reports_missing_column(self, tmp_path, capsys):
        targets = tmp_path / "targets.json"
        targets.write_text(json.dumps(TARGETS, ensure_ascii=False), encoding="utf-8")
        path = tmp_path / "r.csv"
        path.write_text("Q1\n매우 그렇다\n", encoding="utf-8")
        code = val.main(["--responses", str(path), "--targets", str(targets),
                         "--out-dir", str(tmp_path / "out")])
        assert code == 2
        assert "Q2" in capsys.readouterr().err

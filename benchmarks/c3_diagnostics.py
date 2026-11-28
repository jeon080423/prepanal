"""C3 진단 스크립트 — 관심도·이념별 교차 진단 + 판정선 사전 등록 평가.

용도:
    C3(교차 쿼터 + 유보 상한) 배포 후 300명 CSV를 받아, C2에서 생긴 부작용이
    실제로 되돌아갔는지 **미리 정한 판정선**으로 판정한다. 사후에 기준을
    맞추지 않기 위해 판정선을 코드에 고정해 둔다.

사용:
    python benchmarks/c3_diagnostics.py \
        --csv synthetic_responses.csv \
        --actuals actuals.json \
        [--json result.json]

actuals.json 형식(벤치마크 실제치 — 저장소에 커밋하지 않는다):
    {
      "Q1": {"잘하고 있다": 41, "잘못하고 있다": 50,
             "어느 쪽도 아니다 / 잘 모르겠다(의견 유보)": 9},
      "Q2": {"더불어민주당": 37, "국민의힘": 30, "지지하는 정당 없다 / 잘 모르겠다": 26, ...}
    }

실제치를 이 파일에 하드코딩하지 않는 이유: 벤치마크 수치가 코드에 들어가면
`tests/forbidden_tokens.txt` 누설 가드에 걸리고, 무엇보다 파라미터가
벤치마크에 과적합된다. 실제치는 실행 시 인자로만 받는다.

출력:
    1) 문항별 분포·MAE·유보/무당 비율·1순위 판정
    2) 관심도별 Q2 교차표(무당 포함·무당 제외 민주/국힘)
    3) 이념 성향 컬럼이 있으면 이념별 교차표
    4) 판정선 표(pass/fail/미측정)
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from pathlib import Path

INTEREST_COL = "프로필_정치 관심도"
IDEOLOGY_COL = "프로필_이념 성향"
INTEREST_LEVELS = ("높음", "보통", "낮음")
IDEOLOGY_LEVELS = ("진보", "중도", "보수")

RESERVE_MARKERS = (
    "잘 모르겠다", "모르겠다", "어느 쪽도 아니다",
    "지지하는 정당 없다", "무응답", "모름", "의견 유보",
)

# 판정선 (사전 등록).
# 유보/무당 항목: 실제치 ± 허용오차(%p). 문항별로 다르다 —
# Q4·Q5는 표본 변동이 커서 ±5, Q1·Q3는 ±3.
RESERVE_TOLERANCE = {"Q1": 3.0, "Q2": 4.0, "Q3": 3.0, "Q4": 5.0, "Q5": 5.0}
# Q2 1순위: 민주가 1위이고, 민주 - 국힘 격차 허용 범위(%p, 부호 민주+).
Q2_FIRST_RANK_GAP_MAX = 3.0
# 평균 MAE·TVD 상한(C2에서 얻은 값 — C3가 악화시키지 않아야 한다).
MEAN_MAE_MAX = 3.4
Q2_TVD_MAX = 12.0


def is_reserve(label: str) -> bool:
    return any(m in str(label) for m in RESERVE_MARKERS)


def load_csv(path: str | Path) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def load_actuals(path: str | Path) -> dict:
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    return {q: {str(k): float(v) for k, v in dist.items()}
            for q, dist in raw.items()}


def qids(rows: list[dict], actuals: dict) -> list[str]:
    """문항 ID 목록. 실제치 파일의 키 순서를 우선한다."""
    return [q for q in actuals if q in (rows[0] if rows else {})]


def distribution(rows: list[dict], qid: str) -> dict[str, float]:
    n = len(rows)
    c = Counter(r.get(qid, "") for r in rows)
    return {k: v / n * 100 for k, v in c.items()} if n else {}


def reserved_share(dist_pct: dict[str, float]) -> float:
    return sum(v for k, v in dist_pct.items() if is_reserve(k))


def mae(dist_pct: dict[str, float], actual: dict[str, float]) -> float:
    keys = set(dist_pct) | set(actual)
    return sum(abs(dist_pct.get(k, 0.0) - actual.get(k, 0.0)) for k in keys) / len(keys)


def tvd(dist_pct: dict[str, float], actual: dict[str, float]) -> float:
    keys = set(dist_pct) | set(actual)
    return 0.5 * sum(abs(dist_pct.get(k, 0.0) - actual.get(k, 0.0)) for k in keys)


def first_rank(dist_pct: dict[str, float]) -> str | None:
    """1순위 보기(유보·무당 제외). 동률이면 이름순 첫 값."""
    cand = {k: v for k, v in dist_pct.items() if not is_reserve(k)}
    if not cand:
        return None
    top = max(cand.values())
    return sorted(k for k, v in cand.items() if abs(v - top) < 1e-9)[0]


def first_rank_matches(dist_pct: dict[str, float], actual: dict[str, float]) -> bool:
    a = first_rank(dist_pct)
    b = first_rank(actual)
    return a is not None and a == b


def group_crosstab(rows: list[dict], col: str, qid: str,
                   levels: tuple[str, ...]) -> dict[str, dict]:
    """관심도(또는 이념)별 Q2 분포와 무당 제외 민주/국힘."""
    out = {}
    for lv in levels:
        sub = [r for r in rows if r.get(col, "") == lv]
        if not sub:
            continue
        c = Counter(r.get(qid, "") for r in sub)
        n = len(sub)
        dist = {k: v / n * 100 for k, v in c.items()}
        res = reserved_share(dist)
        decided = [k for k in dist if not is_reserve(k)]
        dsum = sum(dist[k] for k in decided) or 1.0
        out[lv] = {
            "n": n,
            "분포": {k: round(v, 1) for k, v in sorted(dist.items(), key=lambda x: -x[1])},
            "유보·무당": round(res, 1),
            "무당 제외": {k: round(dist[k] / dsum * 100, 1) for k in decided},
        }
    return out


def party_pair(dist_pct: dict[str, float], a_label: str, b_label: str) -> tuple[float, float]:
    return dist_pct.get(a_label, 0.0), dist_pct.get(b_label, 0.0)


def evaluate(rows: list[dict], actuals: dict,
             party_a: str = "더불어민주당", party_b: str = "국민의힘") -> dict:
    ids = qids(rows, actuals)
    report: dict = {"n": len(rows), "문항": {}, "판정선": []}
    maes = []
    for qid in ids:
        dist = distribution(rows, qid)
        act = actuals[qid]
        m = mae(dist, act)
        maes.append(m)
        report["문항"][qid] = {
            "분포": {k: round(v, 1) for k, v in sorted(dist.items(), key=lambda x: -x[1])},
            "실제": act,
            "MAE": round(m, 1),
            "TVD": round(tvd(dist, act), 1),
            "유보·무당": round(reserved_share(dist), 1),
            "실제 유보·무당": round(reserved_share(act), 1),
            "1순위": first_rank(dist),
            "1순위 일치": first_rank_matches(dist, act),
        }
    report["평균 MAE"] = round(sum(maes) / len(maes), 1) if maes else None

    # 판정선 1: Q2 1순위 민주 + 격차
    q2 = report["문항"].get("Q2")
    if q2:
        a, b = party_pair(distribution(rows, "Q2"), party_a, party_b)
        gap = round(a - b, 1)
        ok = q2["1순위"] == party_a and gap >= -Q2_FIRST_RANK_GAP_MAX
        report["판정선"].append({
            "항목": f"Q2 1순위 {party_a} (격차 {Q2_FIRST_RANK_GAP_MAX}%p 이내)",
            "측정": f"{party_a} {a:.1f} vs {party_b} {b:.1f} (격차 {gap:+.1f})",
            "결과": "PASS" if ok else "FAIL",
        })
    # 판정선 2: 유보·무당 허용 범위
    for qid in ids:
        tol = RESERVE_TOLERANCE.get(qid)
        if tol is None:
            continue
        got = reserved_share(distribution(rows, qid))
        want = reserved_share(actuals[qid])
        ok = abs(got - want) <= tol
        report["판정선"].append({
            "항목": f"{qid} 유보·무당 실제±{tol}%p",
            "측정": f"{got:.1f} vs {want:.1f} ({got - want:+.1f})",
            "결과": "PASS" if ok else "FAIL",
        })
    # 판정선 3: 평균 MAE·Q2 TVD
    if report["평균 MAE"] is not None:
        report["판정선"].append({
            "항목": f"평균 MAE ≤ {MEAN_MAE_MAX}%p",
            "측정": f"{report['평균 MAE']}",
            "결과": "PASS" if report["평균 MAE"] <= MEAN_MAE_MAX else "FAIL",
        })
    if q2:
        report["판정선"].append({
            "항목": f"Q2 TVD ≤ {Q2_TVD_MAX}%p",
            "측정": f"{q2['TVD']}",
            "결과": "PASS" if q2["TVD"] <= Q2_TVD_MAX else "FAIL",
        })
    # 판정선 4: 1순위 일치 수
    hits = sum(1 for q in report["문항"].values() if q["1순위 일치"])
    report["판정선"].append({
        "항목": "1순위 일치 4/5 이상",
        "측정": f"{hits}/{len(report['문항'])}",
        "결과": "PASS" if hits >= 4 else "FAIL",
    })

    # 교차표
    report["관심도별 Q2"] = group_crosstab(rows, INTEREST_COL, "Q2", INTEREST_LEVELS)
    if rows and IDEOLOGY_COL in rows[0]:
        report["이념별 Q2"] = group_crosstab(rows, IDEOLOGY_COL, "Q2", IDEOLOGY_LEVELS)
        report["관심도×이념 셀"] = {
            f"{i}×{j}": sum(1 for r in rows
                            if r.get(INTEREST_COL) == i and r.get(IDEOLOGY_COL) == j)
            for i in INTEREST_LEVELS for j in IDEOLOGY_LEVELS
        }
    return report


def render(report: dict) -> str:
    lines = [f"C3 진단 — n={report['n']}, 평균 MAE {report['평균 MAE']}%p", ""]
    lines.append("■ 문항별")
    for qid, q in report["문항"].items():
        lines.append(f"  {qid}: MAE {q['MAE']} / TVD {q['TVD']} / "
                     f"유보·무당 {q['유보·무당']}% (실제 {q['실제 유보·무당']}%) / "
                     f"1순위 {q['1순위']} {'O' if q['1순위 일치'] else 'X'}")
    lines.append("")
    lines.append("■ 관심도별 Q2")
    for lv, g in report.get("관심도별 Q2", {}).items():
        decided = g["무당 제외"]
        pair = " / ".join(f"{k} {v}" for k, v in list(decided.items())[:3])
        lines.append(f"  {lv} n={g['n']}: 무당·유보 {g['유보·무당']}% | 무당 제외 {pair}")
    if "이념별 Q2" in report:
        lines.append("")
        lines.append("■ 이념별 Q2")
        for lv, g in report["이념별 Q2"].items():
            lines.append(f"  {lv} n={g['n']}: 무당·유보 {g['유보·무당']}%")
        lines.append("")
        lines.append("■ 관심도×이념 셀 인원")
        lines.append("  " + " / ".join(f"{k} {v}" for k, v in report["관심도×이념 셀"].items()))
    lines.append("")
    lines.append("■ 판정선")
    for c in report["판정선"]:
        lines.append(f"  [{c['결과']}] {c['항목']} — {c['측정']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="C3 진단·판정선 평가")
    ap.add_argument("--csv", required=True, help="합성응답 CSV (프로필_정치 관심도 포함)")
    ap.add_argument("--actuals", required=True, help="벤치마크 실제치 JSON (저장소 밖)")
    ap.add_argument("--json", help="결과를 JSON으로 저장할 경로")
    args = ap.parse_args(argv)

    rows = load_csv(args.csv)
    actuals = load_actuals(args.actuals)
    report = evaluate(rows, actuals)
    print(render(report))
    if args.json:
        Path(args.json).write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())

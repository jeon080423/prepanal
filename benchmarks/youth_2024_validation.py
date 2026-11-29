"""청소년 모드 판정 도구 (이슈 #17) — 5문항 MAE·TVD·1순위·방향·앵커.

용도
    청소년 모드 4단계에서 생성한 결과(CSV)를 2024 아동·청소년 인권실태조사
    5문항 실측 분포와 비교해 **사전 등록 판정선**으로 판정한다. 판정선은
    설계 §7에서 정한 3개(평균 MAE ≤ 4.0%p · 1순위 ≥ 4/5 · 평균 TVD ≤
    12.0%p)이고, 방향(학교급 5건·프로필 축 6건)과 개인 수준 앵커(P1·P2)는
    보조 지표다. 1차 판정은 3개로만 한다(다중 비교로 판정선을 흔들지 않는다).

사용
    python benchmarks/youth_2024_validation.py \
        --responses synthetic_responses.csv \
        --targets ../youth-targets.json \
        [--questions ../youth-package-questions.json] \
        [--out-dir ../out] [--label 300-seed1234] [--seed 1234] \
        [--note "5단계 CSV 다운로드 파일"] [--fail-on-miss]

입력
    --responses  앱 5단계 'CSV 다운로드' 파일. 컬럼 = `프로필_*` + 문항 ID.
                 같은 CSV로 다시 실행하면 같은 산출물이 나온다(순수 계산).
    --targets    실측 분포 JSON — **저장소 밖** 파일이어야 한다. 형식:
                 {
                   "source": {"survey": "...", "note": "..."},
                   "questions": {
                     "Q1": {"label": "...", "options": ["보기1", "보기2"],
                            "table": "표 번호", "n": 1000,
                            "overall": {"보기1": 30.0, "보기2": 70.0},
                            "groups": {"학교급": {"초등학교": {"보기2": 80.0}}}}
                   }
                 }
    --questions  (선택) 설문지 JSON. 주면 P1·P2 계측(core.youth_anchor)을 더한다.

출력
    --out-dir(기본: 기준값 파일 옆)에
      youth-validation-<label>.md    요약/문항별/학교급별/앵커 표
      youth-validation-<label>.xlsx  같은 4시트
    를 만든다. **산출물에는 실측 수치가 들어 있으므로 저장소에 커밋하지
    않는다.** 판정 결과만 채팅방·보고서에 옮긴다.

누설 방지
    실측 분포·방향 수치는 이 스크립트에 두지 않는다(`tests/forbidden_tokens.txt`
    가드와 같은 원칙). 코드에는 '규칙'(어느 축·보기·쌍을 비교하는가)과
    '판정선'(기준값)만 둔다. 기준값은 실행 시 인자로만 받는다.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

PROFILE_PREFIX = "프로필_"
MISSING_TOKENS = {"", "nan", "none", "null", "na", "-"}

# 판정선 (사전 등록 — 설계 §7). 실측 수치가 아니라 '기준'이므로 코드에 고정한다.
MEAN_MAE_MAX = 4.0         # 평균 MAE 상한 (%p)
TOP1_MIN = 4               # 1순위 일치 최소 문항 수 (/5)
MEAN_TVD_MAX = 12.0        # 평균 TVD 상한 (%p)
SCHOOL_DIRECTION_MIN = 4   # 학교급 방향 일치 최소 (/5, 보조)
PROFILE_DIRECTION_MIN = 4  # 프로필 축 방향 일치 최소 (/6, 보조)
MIN_REAL_GAP = 0.5         # 방향 판정에 필요한 최소 실측 격차 (%p)
EXPECTED_N = 300           # 설계 기준 표본 수 (다르면 경고만)
EXPECTED_QUESTIONS = 5     # 설계 기준 문항 수 (다르면 경고만)

# 방향 규칙 (설계 §4.5 D1~D10 + Q4×학업성적·가족유형). pairs는 (클 것, 작을 것).
# 'option'은 보기 문구 전체가 아니라 표식이다 — 실제 문구는 문항 보기에서
# 해석한다(core/youth_anchor.py와 같은 방식).
# kind: "school"=학교급 5건(보조 판정선) / "profile"=프로필 축 6건(보조 판정선)
#       / "etc"=고교유형(표시만, 판정선 제외)
DIRECTION_RULES: tuple[dict, ...] = (
    {"id": "D1", "kind": "profile", "qid": "Q1", "option": "매우",
     "dim": "학업성적", "pairs": (("상", "중"), ("중", "하")),
     "expect": "학업성적 상 > 중 > 하"},
    {"id": "D2", "kind": "profile", "qid": "Q1", "option": "매우",
     "dim": "경제수준", "pairs": (("상", "중"), ("중", "하")),
     "expect": "경제수준 상 > 중 > 하"},
    {"id": "D3", "kind": "profile", "qid": "Q1", "option": "매우",
     "dim": "가족유형", "pairs": (("양부모", "한부모"),),
     "expect": "양부모 > 한부모"},
    {"id": "D4", "kind": "school", "qid": "Q1", "option": "매우",
     "dim": "학교급", "pairs": (("초등학교", "중학교"), ("중학교", "고등학교")),
     "expect": "초 > 중 > 고"},
    {"id": "D5", "kind": "school", "qid": "Q2", "option": "매우",
     "dim": "학교급", "pairs": (("초등학교", "중학교"), ("중학교", "고등학교")),
     "expect": "초 > 중 > 고"},
    {"id": "D6", "kind": "school", "qid": "Q3", "option": "매우",
     "dim": "학교급", "pairs": (("초등학교", "중학교"), ("중학교", "고등학교")),
     "expect": "초 > 중 > 고"},
    {"id": "D7", "kind": "school", "qid": "Q4", "option": "한 번도 없음",
     "dim": "학교급", "pairs": (("고등학교", "초등학교"), ("초등학교", "중학교")),
     "expect": "고 > 초 > 중"},
    {"id": "D8", "kind": "profile", "qid": "Q4", "option": "한 번도 없음",
     "dim": "경제수준", "pairs": (("상", "중"), ("중", "하")),
     "expect": "경제수준 상 > 중 > 하"},
    # Q5는 단조가 아니다 — 초·고가 높고 중이 낮다. 두 쌍으로만 본다.
    {"id": "D9", "kind": "school", "qid": "Q5", "option": "매우",
     "dim": "학교급", "pairs": (("초등학교", "중학교"), ("고등학교", "중학교")),
     "expect": "초 > 중, 고 > 중"},
    {"id": "D10", "kind": "etc", "qid": "Q4", "option": "한 번도 없음",
     "dim": "고교유형", "pairs": (("특성화계고", "일반계고"),),
     "expect": "일반계고 < 특성화계고"},
    {"id": "D11", "kind": "profile", "qid": "Q4", "option": "한 번도 없음",
     "dim": "학업성적", "pairs": (("상", "중"), ("중", "하")),
     "expect": "학업성적 상 > 중 > 하"},
    {"id": "D12", "kind": "profile", "qid": "Q4", "option": "한 번도 없음",
     "dim": "가족유형", "pairs": (("양부모", "한부모"),),
     "expect": "양부모 > 한부모"},
)

P1_NOTE = ("개인 수준: Q4 '한 달 1-2회 이상' 응답자의 Q1 '매우' 비율이 "
           "Q4 '한 번도 없음' 응답자보다 낮다")
P2_NOTE = ("개인 수준: Q1 '매우'와 Q2 '매우'가 같은 사람에서 함께 나타나는 "
           "비율이 독립 기대보다 높다")
MEASURE_ONLY = "계측만 — 판정선 제외"


def describe_personal(key: str, item: dict | None) -> str:
    """P1·P2 계측 결과를 한 줄 문구로 만든다 (원자료 dict를 그대로 내보내지 않는다)."""
    if not item:
        return "계산 안 함"
    if item.get("일치") is None:
        return str(item.get("상태") or "확인 불가")
    verdict = "일치" if item["일치"] else "불일치"
    obs = item.get("관측") or {}
    if key == "P1":
        bits = []
        for label, value in obs.items():
            if isinstance(value, dict) and value.get("비율") is not None:
                bits.append(f"{label} {value['비율']:.1f}% (n={value['표본']})")
            else:
                bits.append(f"{label} —")
        return f"{' · '.join(bits)} — {verdict}"
    if key == "P2":
        return (f"동시 {obs.get('동시 비율', 0.0):.1f}% vs 독립 기대 "
                f"{obs.get('독립 기대', 0.0):.1f}% — {verdict}")
    return verdict


# ---------------------------------------------------------------------------
# 로딩
# ---------------------------------------------------------------------------
def load_targets(path: str | Path) -> dict:
    """실측 분포 JSON을 읽고 형식을 검증한다 (조용히 넘어가지 않는다)."""
    path = Path(path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"기준값 파일을 찾을 수 없습니다: {path}") from None
    except json.JSONDecodeError as exc:
        raise ValueError(f"기준값 JSON 형식이 아닙니다: {path} ({exc})") from None
    questions = raw.get("questions")
    if not isinstance(questions, dict) or not questions:
        raise ValueError("기준값 파일에 'questions' 사전이 없습니다.")
    for qid, q in questions.items():
        if not isinstance(q, dict):
            raise ValueError(f"{qid}: 문항 정보가 사전이 아닙니다.")
        options = q.get("options")
        if not isinstance(options, list) or not options:
            raise ValueError(f"{qid}: 'options' 목록이 없습니다.")
        overall = q.get("overall")
        if not isinstance(overall, dict) or not overall:
            raise ValueError(f"{qid}: 'overall' 분포가 없습니다.")
        missing = [o for o in options if o not in overall]
        if missing:
            raise ValueError(f"{qid}: 'overall'에 없는 보기가 있습니다: {missing}")
        try:
            q["overall"] = {str(k): float(v) for k, v in overall.items()}
        except (TypeError, ValueError):
            raise ValueError(f"{qid}: 'overall' 값이 숫자가 아닙니다.") from None
        groups = q.get("groups") or {}
        if not isinstance(groups, dict):
            raise ValueError(f"{qid}: 'groups'가 사전이 아닙니다.")
        for dim, by_group in groups.items():
            if not isinstance(by_group, dict):
                raise ValueError(f"{qid}.{dim}: 집단별 분포가 사전이 아닙니다.")
            for group, dist in by_group.items():
                if not isinstance(dist, dict):
                    raise ValueError(f"{qid}.{dim}.{group}: 분포가 사전이 아닙니다.")
                try:
                    by_group[group] = {str(k): float(v) for k, v in dist.items()}
                except (TypeError, ValueError):
                    raise ValueError(
                        f"{qid}.{dim}.{group}: 분포 값이 숫자가 아닙니다.") from None
        q["groups"] = groups
    raw["questions"] = questions
    return raw


def load_questions(path: str | Path | None) -> list[dict] | None:
    """설문지 JSON(선택). 없으면 None — P1·P2 계측만 빠진다."""
    if not path:
        return None
    path = Path(path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"설문지 파일을 찾을 수 없습니다: {path}") from None
    except json.JSONDecodeError as exc:
        raise ValueError(f"설문지 JSON 형식이 아닙니다: {path} ({exc})") from None
    if not isinstance(raw, list):
        raise ValueError("설문지 파일은 문항 목록(배열)이어야 합니다.")
    return raw


def load_responses(path: str | Path) -> tuple[list[str], list[dict]]:
    """결과 CSV를 읽는다 (앱 다운로드는 utf-8-sig — BOM 허용)."""
    path = Path(path)
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            rows = list(reader)
            columns = list(reader.fieldnames or [])
    except FileNotFoundError:
        raise ValueError(f"결과 CSV를 찾을 수 없습니다: {path}") from None
    if not rows:
        raise ValueError(f"결과 CSV에 행이 없습니다: {path}")
    return columns, rows


def require_columns(columns: list[str], targets: dict) -> None:
    """문항 컬럼이 결과 CSV에 있는지 확인한다 (없으면 무엇이 빠졌는지 알린다)."""
    missing = [qid for qid in targets["questions"] if qid not in columns]
    if missing:
        raise ValueError(
            "결과 CSV에 문항 컬럼이 없습니다: " + ", ".join(missing)
            + f" (있는 컬럼: {', '.join(columns[:12])}"
            + (" …" if len(columns) > 12 else "") + ")")


# ---------------------------------------------------------------------------
# 분포·지표 (순수 계산)
# ---------------------------------------------------------------------------
def resolve_option(question: dict, marker: str) -> str | None:
    """문항 보기 중 marker를 포함하는 문구를 찾는다 (없으면 None)."""
    options = [str(o) for o in (question.get("options") or [])]
    for opt in options:
        if opt.strip() == marker:
            return opt
    hits = [opt for opt in options if marker in opt]
    return hits[-1] if hits else None


def _is_missing(value) -> bool:
    if value is None:
        return True
    return str(value).strip().lower() in MISSING_TOKENS


def answer_stats(rows: list[dict], qid: str,
                 options: list[str]) -> dict:
    """응답 분포(%)·응답자 수·결측·정의 밖 보기. 분모는 '응답한 사람'이다."""
    counts = {opt: 0 for opt in options}
    other: dict[str, int] = {}
    missing = 0
    for row in rows:
        value = row.get(qid)
        if _is_missing(value):
            missing += 1
            continue
        text = str(value).strip()
        if text in counts:
            counts[text] += 1
        else:
            other[text] = other.get(text, 0) + 1
    n = sum(counts.values()) + sum(other.values())
    dist = {opt: (counts[opt] / n * 100.0 if n else 0.0) for opt in options}
    return {"분포": dist, "응답": n, "결측": missing, "정의 밖": other}


def group_share(rows: list[dict], dim: str, group: str, qid: str,
                option: str) -> tuple[float | None, int]:
    """프로필 축 집단 안에서 option 응답 비율(%)과 응답 표본 수."""
    col = f"{PROFILE_PREFIX}{dim}"
    subset = [r for r in rows if str(r.get(col, "") or "").strip() == group]
    answered = [str(r.get(qid, "")).strip() for r in subset
                if not _is_missing(r.get(qid))]
    if not answered:
        return None, 0
    share = sum(1 for v in answered if v == option) / len(answered) * 100.0
    return share, len(answered)


def mae(dist: dict[str, float], real: dict[str, float]) -> float:
    """평균 절대 오차(%p) — 두 분포 보기의 합집합 기준."""
    keys = sorted(set(dist) | set(real))
    return sum(abs(dist.get(k, 0.0) - real.get(k, 0.0)) for k in keys) / len(keys)


def tvd(dist: dict[str, float], real: dict[str, float]) -> float:
    """총변이거리(%p) = 0.5 × Σ|생성 − 실측|."""
    keys = sorted(set(dist) | set(real))
    return 0.5 * sum(abs(dist.get(k, 0.0) - real.get(k, 0.0)) for k in keys)


def first_rank(dist: dict[str, float]) -> str | None:
    """1순위 보기. 동률이면 이름순 첫 값(결정적)."""
    if not dist:
        return None
    top = max(dist.values())
    return sorted(k for k, v in dist.items() if abs(v - top) < 1e-9)[0]


# ---------------------------------------------------------------------------
# 평가
# ---------------------------------------------------------------------------
def _fmt_pct(value: float | None) -> str:
    return "—" if value is None else f"{value:.1f}"


def _school_rows(rows: list[dict], question: dict,
                 options: list[str]) -> list[dict]:
    """학교급별 실측·생성 대조표 (기준값에 학교급 집단 분포가 있을 때만)."""
    qid = question.get("id")
    groups = (question.get("groups") or {}).get("학교급") or {}
    if not qid or not groups:
        return []
    out: list[dict] = []
    for level, real_dist in groups.items():
        for opt in options:
            got, n_group = group_share(rows, "학교급", level, qid, opt)
            want = real_dist.get(opt)
            out.append({
                "학교급": level, "보기": opt,
                "실측": want, "생성": got,
                "차이": (None if want is None or got is None else got - want),
                "표본": n_group,
            })
    return out


def evaluate_direction(rows: list[dict], targets: dict, rule: dict) -> dict:
    """방향 규칙 1건 — 실측 방향(기준값)과 생성 방향을 쌍별로 비교한다.

    실측 격차가 MIN_REAL_GAP 미만인 쌍은 방향 판정에서 뺀다(반올림 잡음).
    비교할 집단이 생성 결과에 없으면 '확인 불가'.
    """
    question = targets["questions"].get(rule["qid"]) or {}
    out = {
        "규칙": rule["id"], "문항": rule["qid"], "축": rule["dim"],
        "기대": rule["expect"], "보기": "", "쌍": [], "일치": None,
        "상태": "확인 불가", "실측 요약": "", "생성 요약": "",
    }
    if not question:
        return out
    option = resolve_option(question, rule["option"])
    out["보기"] = option or ""
    if not option:
        return out
    real_groups = (question.get("groups") or {}).get(rule["dim"]) or {}
    real_bits: list[str] = []
    gen_bits: list[str] = []
    judged: list[bool] = []
    for hi, lo in rule["pairs"]:
        real_hi = (real_groups.get(hi) or {}).get(option)
        real_lo = (real_groups.get(lo) or {}).get(option)
        gen_hi, n_hi = group_share(rows, rule["dim"], hi, rule["qid"], option)
        gen_lo, n_lo = group_share(rows, rule["dim"], lo, rule["qid"], option)
        pair = {"높음": hi, "낮음": lo,
                "실측 높음": real_hi, "실측 낮음": real_lo,
                "생성 높음": gen_hi, "생성 낮음": gen_lo,
                "생성 표본": [n_hi, n_lo], "상태": "확인 불가", "일치": None}
        if None in (real_hi, real_lo):
            pair["상태"] = "기준값 없음"
        elif abs(real_hi - real_lo) < MIN_REAL_GAP:
            pair["상태"] = "실측 격차 미미(판정 제외)"
        elif None in (gen_hi, gen_lo):
            pair["상태"] = "생성 표본 없음"
        else:
            same = (real_hi > real_lo) == (gen_hi > gen_lo)
            pair["상태"] = "일치" if same else "불일치"
            pair["일치"] = same
            judged.append(same)
        if real_hi is not None and real_lo is not None:
            real_bits.append(f"{hi} {real_hi:.1f} {'>' if real_hi > real_lo else '<'} "
                             f"{lo} {real_lo:.1f}")
        if gen_hi is not None and gen_lo is not None:
            gen_bits.append(f"{hi} {gen_hi:.1f} {'>' if gen_hi > gen_lo else '<'} "
                            f"{lo} {gen_lo:.1f}")
        out["쌍"].append(pair)
    out["실측 요약"] = " · ".join(real_bits)
    out["생성 요약"] = " · ".join(gen_bits)
    # 한 쌍이라도 비교 자료가 없으면 규칙 전체를 판정하지 않는다
    # (core/youth_anchor.py와 같은 원칙 — 반쪽짜리 판정을 내지 않는다).
    if any(pair["상태"] in ("기준값 없음", "생성 표본 없음")
           for pair in out["쌍"]):
        return out
    if judged:
        out["일치"] = all(judged)
        out["상태"] = "일치" if out["일치"] else "불일치"
    return out


def anchor_personal(rows: list[dict], questions: list[dict] | None) -> dict:
    """P1·P2 개인 수준 계측 (core.youth_anchor 재사용 — 판정선 제외)."""
    out: dict = {"P1": None, "P2": None, "상태": "설문지 미지정"}
    if not questions:
        return out
    try:
        import pandas as pd
        from core.youth_anchor import youth_direction_report
    except Exception as exc:  # noqa: BLE001 — 없으면 계측만 건너뛴다
        out["상태"] = f"계측 모듈을 불러오지 못했습니다: {exc}"
        return out
    report = youth_direction_report(pd.DataFrame(rows), questions)
    if not report:
        out["상태"] = "대상 문항이 없어 계산하지 않았습니다."
        return out
    out["P1"] = report.get("P1")
    out["P2"] = report.get("P2")
    out["상태"] = "계산"
    return out


def evaluate(rows: list[dict], targets: dict, questions: list[dict] | None = None,
             *, label: str = "", seed: str | None = None, note: str = "",
             responses_name: str = "", targets_name: str = "",
             now: datetime | None = None) -> dict:
    """전체 판정 리포트를 만든다 (순수 계산 — 같은 입력이면 같은 결과)."""
    questions_t = targets["questions"]
    qids = list(questions_t)
    warnings: list[str] = []
    n = len(rows)
    if n != EXPECTED_N:
        warnings.append(f"표본 수 {n}명 — 판정 설계 기준은 {EXPECTED_N}명입니다.")

    per_q: dict[str, dict] = {}
    maes: list[float] = []
    tvds: list[float] = []
    top1_hits = 0
    for qid in qids:
        q = {**questions_t[qid], "id": qid}
        options = [str(o) for o in q["options"]]
        stats = answer_stats(rows, qid, options)
        real = dict(q["overall"])
        if stats["정의 밖"]:
            warnings.append(
                f"{qid}: 기준값 보기에 없는 응답이 {sum(stats['정의 밖'].values())}건 "
                f"있습니다 (예: {next(iter(stats['정의 밖']))}).")
        if stats["결측"]:
            warnings.append(f"{qid}: 결측 {stats['결측']}건 (분모에서 제외).")
        rows_q = []
        for opt in options:
            got = stats["분포"][opt]
            want = real.get(opt, 0.0)
            rows_q.append({"보기": opt, "실측": want, "생성": got,
                           "차이": got - want, "절대차": abs(got - want)})
        q_mae = mae(stats["분포"], real)
        q_tvd = tvd(stats["분포"], real)
        top_real = first_rank(real)
        top_gen = first_rank(stats["분포"])
        match = top_real is not None and top_real == top_gen
        top1_hits += 1 if match else 0
        maes.append(q_mae)
        tvds.append(q_tvd)
        per_q[qid] = {
            "문항": qid, "문항명": q.get("label", ""), "표": q.get("table", ""),
            "실측 N": q.get("n"), "생성 N": stats["응답"],
            "결측": stats["결측"], "보기별": rows_q,
            "학교급별": _school_rows(rows, q, options),
            "MAE": q_mae, "TVD": q_tvd,
            "1순위 실측": top_real, "1순위 생성": top_gen, "1순위 일치": match,
        }

    mean_mae = sum(maes) / len(maes) if maes else None
    mean_tvd = sum(tvds) / len(tvds) if tvds else None

    # 방향 규칙 (기준값의 집단별 분포가 있어야 판정된다)
    directions = [evaluate_direction(rows, targets, rule) for rule in DIRECTION_RULES]
    by_kind: dict[str, list[dict]] = {"school": [], "profile": [], "etc": []}
    for rule, result in zip(DIRECTION_RULES, directions):
        by_kind[rule["kind"]].append(result)

    def _summary(kind: str) -> dict:
        judged = [d for d in by_kind[kind] if d["일치"] is not None]
        hits = [d for d in judged if d["일치"]]
        return {"판정": len(judged), "일치": len(hits),
                "규칙 수": len(by_kind[kind]),
                "미판정": [d["규칙"] for d in by_kind[kind]
                           if d["일치"] is None]}

    school = _summary("school")
    profile = _summary("profile")
    etc = _summary("etc")

    # 판정선 3개 (사전 등록 — 1차 판정)
    checks: list[dict] = []
    required_top1 = min(TOP1_MIN, len(qids))
    if len(qids) != EXPECTED_QUESTIONS:
        warnings.append(f"문항 수 {len(qids)}개 — 판정 설계는 {EXPECTED_QUESTIONS}문항 기준입니다.")
    if mean_mae is not None:
        checks.append({"구분": "판정선", "지표": "평균 MAE",
                       "측정": f"{mean_mae:.1f}%p",
                       "기준": f"≤ {MEAN_MAE_MAX}%p",
                       "결과": "PASS" if mean_mae <= MEAN_MAE_MAX else "FAIL"})
    checks.append({"구분": "판정선", "지표": "1순위 일치",
                   "측정": f"{top1_hits}/{len(qids)}",
                   "기준": f"≥ {required_top1}/{len(qids)}",
                   "결과": "PASS" if top1_hits >= required_top1 else "FAIL"})
    if mean_tvd is not None:
        checks.append({"구분": "판정선", "지표": "평균 TVD",
                       "측정": f"{mean_tvd:.1f}%p",
                       "기준": f"≤ {MEAN_TVD_MAX}%p",
                       "결과": "PASS" if mean_tvd <= MEAN_TVD_MAX else "FAIL"})
    failed = [c["지표"] for c in checks if c["결과"] == "FAIL"]
    verdict = "통과" if not failed else "미달"

    # 보조 지표 (판정선이 아니라 원인 진단용)
    subs: list[dict] = []

    def _sub(name: str, judged: int, hits: int, need: int) -> dict:
        if judged == 0:
            return {"구분": "보조", "지표": name, "측정": "확인 불가",
                    "기준": f"{need}건 이상", "결과": "—"}
        return {"구분": "보조", "지표": name,
                "측정": f"{hits}/{judged} (판정 가능 규칙)",
                "기준": f"{need}건 이상",
                "결과": "PASS" if hits >= need else "FAIL"}

    subs.append(_sub("학교급 방향 일치", school["판정"], school["일치"],
                     SCHOOL_DIRECTION_MIN))
    subs.append(_sub("프로필 축 방향 일치", profile["판정"], profile["일치"],
                     PROFILE_DIRECTION_MIN))
    if etc["판정"]:
        subs.append({"구분": "보조",
                     "지표": "고교유형 방향(표시만)",
                     "측정": f"{etc['일치']}/{etc['판정']}",
                     "기준": "판정선 제외", "결과": "—"})
    personal = anchor_personal(rows, questions)
    for key in ("P1", "P2"):
        subs.append({"구분": "보조", "지표": f"{key} 개인 수준",
                     "측정": describe_personal(key, personal.get(key)),
                     "기준": MEASURE_ONLY, "결과": "—"})

    source = targets.get("source") or {}
    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    return {
        "label": label, "seed": seed, "note": note, "생성 시각": stamp,
        "n": n, "결과 파일": responses_name, "기준값 파일": targets_name,
        "출처": source, "경고": warnings,
        "문항": per_q, "요약 지표": {"평균 MAE": mean_mae, "평균 TVD": mean_tvd,
                                     "1순위 일치 수": top1_hits,
                                     "문항 수": len(qids)},
        "판정선": checks, "보조": subs,
        "1차 판정": verdict, "미달 항목": failed,
        "방향": directions,
        "방향 요약": {"school": school, "profile": profile, "etc": etc},
        "개인 수준": personal,
    }


# ---------------------------------------------------------------------------
# 출력
# ---------------------------------------------------------------------------
def render_markdown(report: dict) -> str:
    """비교표를 Markdown으로 만든다 — 요약/문항별/학교급별/앵커."""
    src = report["출처"]
    lines: list[str] = [f"# 청소년 모드 판정 — {report['label'] or '(label 없음)'}", ""]
    lines.append(f"- 생성 결과: `{report['결과 파일']}` (n={report['n']})")
    lines.append(f"- 기준값: `{report['기준값 파일']}`")
    if src:
        bits = [f"{k}: {v}" for k, v in src.items()]
        lines.append("- 출처: " + " · ".join(bits))
    cond = []
    if report.get("seed") is not None:
        cond.append(f"seed={report['seed']}")
    if report.get("note"):
        cond.append(report["note"])
    if cond:
        lines.append("- 실행 조건: " + " · ".join(cond))
    lines.append(f"- 작성 시각: {report['생성 시각']}")
    lines.append("")

    # 1. 요약
    lines.append("## 1. 요약 — 사전 등록 판정선 3개")
    lines.append("")
    lines.append("| 구분 | 지표 | 측정 | 기준 | 결과 |")
    lines.append("|---|---|---|---|---|")
    for c in report["판정선"] + report["보조"]:
        lines.append(f"| {c['구분']} | {c['지표']} | {c['측정']} | {c['기준']} | {c['결과']} |")
    lines.append("")
    if report["1차 판정"] == "통과":
        lines.append(f"**1차 판정: {report['1차 판정']}** (판정선 3개 모두 PASS)")
    else:
        lines.append(f"**1차 판정: {report['1차 판정']}** "
                     f"(미달: {', '.join(report['미달 항목'])})")
    lines.append("")
    lines.append("보조 지표는 판정선이 아니라 원인 진단용입니다. 개인 수준 규칙"
                 "(P1·P2)은 실측 교차표가 없어 판정선에서 제외하고 표시만 합니다.")
    if report["경고"]:
        lines.append("")
        lines.append("**경고**")
        for w in report["경고"]:
            lines.append(f"- {w}")
    lines.append("")

    # 2. 문항별
    lines.append("## 2. 문항별 분포")
    lines.append("")
    lines.append("| 문항 | 표 | MAE(%p) | TVD(%p) | 1순위 실측 | 1순위 생성 | 일치 |")
    lines.append("|---|---|---|---|---|---|---|")
    for qid, q in report["문항"].items():
        mark = "O" if q["1순위 일치"] else "X"
        lines.append(f"| {qid} {q['문항명']} | {q['표']} | {q['MAE']:.1f} | "
                     f"{q['TVD']:.1f} | {q['1순위 실측']} | {q['1순위 생성']} | {mark} |")
    lines.append("")
    for qid, q in report["문항"].items():
        n_text = (f"(실측 N {q['실측 N']:,})" if isinstance(q["실측 N"], int)
                  else f"(실측 N {q['실측 N']})" if q["실측 N"] else "")
        lines.append(f"### {qid} {q['문항명']} — 표 {q['표']} {n_text}".rstrip())
        lines.append("")
        lines.append(f"생성 응답 {q['생성 N']}명 · 결측 {q['결측']}건")
        lines.append("")
        lines.append("| 보기 | 실측 % | 생성 % | 차이 %p |")
        lines.append("|---|---|---|---|")
        for row in q["보기별"]:
            lines.append(f"| {row['보기']} | {row['실측']:.1f} | {row['생성']:.1f} | "
                         f"{row['차이']:+.1f} |")
        lines.append("")

    # 3. 학교급별
    lines.append("## 3. 학교급별")
    lines.append("")
    lines.append("| 문항 | 학교급 | 보기 | 실측 % | 생성 % | 차이 %p | 생성 표본 |")
    lines.append("|---|---|---|---|---|---|---|")
    for qid, q in report["문항"].items():
        for row in q.get("학교급별") or []:
            want, got, diff = row["실측"], row["생성"], row["차이"]
            want_text = "—" if want is None else f"{want:.1f}"
            got_text = "—" if got is None else f"{got:.1f}"
            diff_text = "—" if diff is None else f"{diff:+.1f}"
            lines.append(f"| {qid} | {row['학교급']} | {row['보기']} | {want_text} | "
                         f"{got_text} | {diff_text} | {row['표본']} |")
    if not any(q.get("학교급별") for q in report["문항"].values()):
        lines.append("| — | — | 기준값에 학교급 집단 분포가 없습니다 | — | — | — | — |")
    lines.append("")

    # 4. 앵커
    lines.append("## 4. 앵커 — 방향 규칙·개인 수준 (계측 전용)")
    lines.append("")
    lines.append("| 규칙 | 구분 | 문항 | 보기 | 축 | 기대 방향 | 실측 | 생성 | 판정 |")
    lines.append("|---|---|---|---|---|---|---|---|---|")
    kind_label = {"school": "학교급", "profile": "프로필 축", "etc": "고교유형"}
    for rule, d in zip(DIRECTION_RULES, report["방향"]):
        lines.append(f"| {d['규칙']} | {kind_label[rule['kind']]} | {d['문항']} | "
                     f"{d['보기']} | {d['축']} | {d['기대']} | {d['실측 요약'] or '—'} | "
                     f"{d['생성 요약'] or '—'} | {d['상태']} |")
    lines.append("")
    personal = report["개인 수준"]
    lines.append(f"- P1 — {P1_NOTE}: {describe_personal('P1', personal.get('P1'))}")
    lines.append(f"- P2 — {P2_NOTE}: {describe_personal('P2', personal.get('P2'))}")
    lines.append("")

    # 5. 출처
    lines.append("## 5. 출처·표 번호")
    lines.append("")
    lines.append("| 문항 | 표 번호 | 실측 N |")
    lines.append("|---|---|---|")
    for qid, q in report["문항"].items():
        lines.append(f"| {qid} {q['문항명']} | {q['표']} | {q['실측 N']} |")
    lines.append("")
    lines.append("## 주의")
    lines.append("")
    lines.append("- 이 산출물에는 실측 분포 수치가 들어 있으므로 저장소에 커밋하지 않는다.")
    lines.append("- 생성 결과는 합성 응답이며 실제 아동·청소년의 응답이 아니다"
                 "(내부 검증 전용).")
    lines.append("")
    return "\n".join(lines)


def write_markdown(report: dict, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_markdown(report), encoding="utf-8")
    return path


def write_xlsx(report: dict, path: str | Path) -> Path:
    """4시트 비교표(요약/문항별/학교급별/앵커)를 만든다."""
    import pandas as pd

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    summary_rows = [{"구분": c["구분"], "지표": c["지표"], "측정": c["측정"],
                     "기준": c["기준"], "결과": c["결과"]}
                    for c in report["판정선"] + report["보조"]]
    summary = pd.DataFrame(summary_rows)
    meta_rows = [
        {"항목": "생성 결과", "값": f"{report['결과 파일']} (n={report['n']})"},
        {"항목": "기준값", "값": report["기준값 파일"]},
        {"항목": "1차 판정", "값": report["1차 판정"]},
        {"항목": "미달 항목", "값": ", ".join(report["미달 항목"]) or "없음"},
        {"항목": "seed", "값": report.get("seed")},
        {"항목": "메모", "값": report.get("note") or ""},
        {"항목": "작성 시각", "값": report["생성 시각"]},
    ]
    for key, value in (report.get("출처") or {}).items():
        meta_rows.append({"항목": f"출처·{key}", "값": value})
    meta = pd.DataFrame(meta_rows)

    per_q_rows = []
    option_rows = []
    for qid, q in report["문항"].items():
        per_q_rows.append({
            "문항": qid, "문항명": q["문항명"], "표": q["표"],
            "실측 N": q["실측 N"], "생성 N": q["생성 N"], "결측": q["결측"],
            "MAE(%p)": round(q["MAE"], 1), "TVD(%p)": round(q["TVD"], 1),
            "1순위 실측": q["1순위 실측"], "1순위 생성": q["1순위 생성"],
            "1순위 일치": "O" if q["1순위 일치"] else "X",
        })
        for row in q["보기별"]:
            option_rows.append({"문항": qid, "보기": row["보기"],
                                "실측 %": round(row["실측"], 1),
                                "생성 %": round(row["생성"], 1),
                                "차이 %p": round(row["차이"], 1)})
    per_q = pd.DataFrame(per_q_rows)
    options = pd.DataFrame(option_rows)

    school_rows = []
    for qid, q in report["문항"].items():
        for row in q.get("학교급별") or []:
            school_rows.append({
                "문항": qid, "보기": row["보기"], "학교급": row["학교급"],
                "실측 %": None if row["실측"] is None else round(row["실측"], 1),
                "생성 %": None if row["생성"] is None else round(row["생성"], 1),
                "차이 %p": None if row["차이"] is None else round(row["차이"], 1),
                "생성 표본": row["표본"],
            })
    school = pd.DataFrame(school_rows)

    kind_label = {"school": "학교급", "profile": "프로필 축", "etc": "고교유형"}
    direction_rows = []
    for rule, d in zip(DIRECTION_RULES, report["방향"]):
        direction_rows.append({"규칙": d["규칙"], "구분": kind_label[rule["kind"]],
                               "문항": d["문항"], "보기": d["보기"], "축": d["축"],
                               "기대 방향": d["기대"], "실측": d["실측 요약"],
                               "생성": d["생성 요약"], "판정": d["상태"]})
    personal = report["개인 수준"]
    direction_rows.append({"규칙": "P1", "구분": "개인 수준", "문항": "Q1×Q4",
                           "보기": "", "축": "", "기대 방향": P1_NOTE,
                           "실측": "", "생성": "",
                           "판정": describe_personal("P1", personal.get("P1"))})
    direction_rows.append({"규칙": "P2", "구분": "개인 수준", "문항": "Q1×Q2",
                           "보기": "", "축": "", "기대 방향": P2_NOTE,
                           "실측": "", "생성": "",
                           "판정": describe_personal("P2", personal.get("P2"))})
    directions = pd.DataFrame(direction_rows)

    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        meta.to_excel(writer, sheet_name="요약", index=False, startrow=0)
        summary.to_excel(writer, sheet_name="요약", index=False,
                         startrow=len(meta) + 2)
        per_q.to_excel(writer, sheet_name="문항별", index=False)
        options.to_excel(writer, sheet_name="문항별", index=False,
                         startrow=len(per_q) + 2)
        school.to_excel(writer, sheet_name="학교급별", index=False)
        directions.to_excel(writer, sheet_name="앵커", index=False)
    return path


# ---------------------------------------------------------------------------
# 실행
# ---------------------------------------------------------------------------
def _safe_label(text: str) -> str:
    label = re.sub(r"[^0-9A-Za-z가-힣._-]+", "-", str(text or "")).strip("-._")
    return label or "run"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="청소년 모드 판정 (5문항 MAE·TVD·1순위·방향·앵커)")
    ap.add_argument("--responses", required=True,
                    help="생성 결과 CSV (앱 5단계 다운로드 파일)")
    ap.add_argument("--targets", required=True,
                    help="실측 분포 JSON — 저장소 밖 파일")
    ap.add_argument("--questions",
                    help="설문지 JSON (선택 — 주면 P1·P2 계측)")
    ap.add_argument("--out-dir", help="산출물 폴더 (기본: 기준값 파일 옆)")
    ap.add_argument("--label", help="산출물 파일 이름에 쓸 실행 이름")
    ap.add_argument("--seed", help="생성에 쓴 seed (기록용)")
    ap.add_argument("--note", default="", help="실행 메모 (산출물에 남는다)")
    ap.add_argument("--fail-on-miss", action="store_true",
                    help="1차 판정 미달이면 종료 코드 1")
    args = ap.parse_args(argv)

    try:
        targets = load_targets(args.targets)
        columns, rows = load_responses(args.responses)
        require_columns(columns, targets)
        questions = load_questions(args.questions)
    except ValueError as exc:
        print(f"[오류] {exc}", file=sys.stderr)
        return 2

    label = args.label or Path(args.responses).stem
    report = evaluate(rows, targets, questions, label=label, seed=args.seed,
                      note=args.note,
                      responses_name=str(args.responses),
                      targets_name=str(args.targets))

    out_dir = Path(args.out_dir) if args.out_dir else Path(args.targets).parent
    stem = f"youth-validation-{_safe_label(label)}"
    md_path = write_markdown(report, out_dir / f"{stem}.md")
    xlsx_path = write_xlsx(report, out_dir / f"{stem}.xlsx")

    summary = report["요약 지표"]
    print(f"청소년 판정 — n={report['n']}, 1차 판정: {report['1차 판정']}")
    print(f"  평균 MAE {_fmt_pct(summary['평균 MAE'])}%p · "
          f"1순위 {summary['1순위 일치 수']}/{summary['문항 수']} · "
          f"평균 TVD {_fmt_pct(summary['평균 TVD'])}%p")
    for c in report["판정선"]:
        print(f"  [{c['결과']}] {c['지표']} {c['측정']} (기준 {c['기준']})")
    print(f"  산출물: {md_path} · {xlsx_path}")
    print("  주의: 산출물에 실측 수치가 들어 있습니다 — 저장소에 커밋하지 마세요.")
    if args.fail_on_miss and report["1차 판정"] != "통과":
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

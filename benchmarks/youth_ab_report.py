"""청소년 모드 A/B 리포트 (이슈 #32·#34) — 조별 지표 + 사전 등록 선택 규칙.

용도
    청소년 모드 프롬프트 변형 조(`off`·`A`·`B`·`C`·`SA`)를 소규모
    (조당 60명)로 돌린 결과 CSV들을 나란히 놓고, 설계 §4.2·§5.4 지표와
    사전 등록 선택 규칙을 자동 산출한다. 판정 규칙은 실행 전에 고정된
    것이며 이 도구가 바꾸지 않는다(사후 조정 금지).
    `SA`(이슈 #34)는 장면 생성 2단계 조다 — 기준선은 `?ypv=A`이므로
    `--baseline A`를 주고 본다. 이 조에만 병목선 (d)(e)과 60명
    미리보기(§4.3)를 건다.

사용
    python benchmarks/youth_ab_report.py \\
        --arms A=../ab-small/A.csv SA=../ab-small/SA.csv \\
        --baseline A \\
        --questions ../youth-package-questions.json \\
        --targets ../youth-targets.json \\
        [--meta A=../ab-small/A-meta.md] [--out-dir ../out] [--label 2026-11-30]

입력
    --arms        `조=CSV경로` (쉼표 없이 공백 구분, 1개 이상).
                  CSV = 앱 5단계 'CSV 다운로드' 파일(프로필_* + 문항 ID).
    --baseline    비교 기준선 조 (기본: `off`, 없으면 ARMS_ORDER상 첫 조).
                  지정한 조가 --arms에 없으면 ValueError.
    --questions   설문지 JSON(문항 목록 배열). 4점 문항 판별·보기 라벨·
                  방향 규칙(D4~D6)은 여기서 해석한다.
    --targets     (선택) 실측 분포 JSON — **저장소 밖** 파일. 주면
                  안전선 (a) ΔMAE와 시트 2의 MAE·TVD가 채워진다. 없으면
                  그 두 칸은 '판정 불가'로 남고 선택 근거에서 빠진다.
    --meta        (선택) `조=파일` — 5단계 화면 메타를 옮겨 적은 텍스트.
                  '청소년 프롬프트 변형' 줄을 읽어 조 라벨과 대조한다
                  (라벨링 사고 방지, 설계 §5.6-3).
    --safe-questions  안전선 (a) 대상 문항 (기본 Q4,Q5)
    --neg-questions   안전선 (b)·병목선 대상 문항 (기본 Q1,Q2)
    --out-dir     산출물 폴더 (기본: 첫 CSV 옆)
    --label       산출물 파일 이름 접미사

출력
    youth-ab-<label>.md / .xlsx — 시트 4개(조 요약·문항별·분화·원자료 검사).
    **산출물에는 실측 수치가 들어 있으므로 저장소에 커밋하지 않는다.**

누설 방지
    실측 분포·문항별 기대 수치는 이 스크립트에 두지 않는다. 코드에는
    '규칙'(어느 조·문항·보기를 비교하는가)과 '기준값'(판정선)만 둔다.
    실측 값은 실행 시 `--targets`로만 들어온다.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

PROFILE_PREFIX = "프로필_"
MISSING_TOKENS = {"", "nan", "none", "null", "na", "-"}

# ---------------------------------------------------------------------------
# 사전 등록 규칙 (설계 §4.2·§5.5) — 실행 전에 고정. 이 값은 '기준'이지 실측이 아니다.
# ---------------------------------------------------------------------------
# `SA` = A 블록 + 장면 생성 2단계 (이슈 #34). 2단계 고유선(병목선)은 이 조에만 건다.
ARMS_ORDER = ("off", "A", "B", "C", "S", "SA")
INTERVENTION_ORDER = ("A", "B", "C", "S", "SA")   # 동률이면 개입이 작은 순
SCENE_ARMS = ("SA", "S")         # 1단계 장면 생성 + 2단계 분포추출 조
# A 블록만 빼고 장면 2단계를 단독 검증하는 교차 진단 조 (이슈 #38).
# 안전선·병목선·미리보기는 같은 규칙으로 계산하되 최종 선택(채택) 대상에서는
# 뺀다 — A가 올린 수준이 함께 빠질 수 있어 S 단독으로 채택을 정할 수 없다.
CROSS_ARMS = ("S",)

SAFE_MAE_DELTA_MAX = 10.0        # 1(a) Q4·Q5 MAE 악화 허용 폭 (%p)
NEG_SUM_DELTA_MAX = 8.0          # 1(b) 부정 보기 합 증가 허용 폭 (%p)
MIN_OPTION_USE_PCT = 2.0         # 1(c) 보기 사용률 하한 (%)
MAX_OPTION_CONCENTRATION_PCT = 80.0  # 1(c) 최대 보기 집중 상한 (%)
EFFECT_TOP_DELTA_MIN = 8.0       # 2 효과선 — 최상위 질량 평균 증가 (%p)
AMBIGUOUS_TIE_PCT = 5.0          # 6 애매 시 — 1·2위 T 차이 (%p)

# 병목선 (d)(e) — 장면 처방의 표적 지표가 실제로 움직였는지 (설계 §4.2).
BOTTLENECK_TAIL_DELTA_MIN = 5.0  # (d) Q1·2 부정 2보기 합 '평균'이 기준선보다 5%p 이상 감소
BOTTLENECK_Q_MAE_DELTA_MIN = 3.0 # (e) Q1 또는 Q2 MAE가 기준선보다 3%p 이상 감소

# 60명 미리보기 (설계 §4.3 G2) — 300명 판정선의 이동 보정값.
PREVIEW_MAE_MAX = 5.0
PREVIEW_TVD_MAX = 13.5
PREVIEW_TOP_MATCH_MIN = 4       # 1순위 일치 4/5 이상

ORDER_RULE_IDS = ("D4", "D5", "D6")  # 4 질서선 — 학교급 방향 규칙
ORDER_MIN_HITS = 2                   # 그중 2/3 이상 유지 + 뒤집힘 0

DEFAULT_SAFE_QUESTIONS = "Q4,Q5"
DEFAULT_NEG_QUESTIONS = "Q1,Q2"
EXPECTED_ARM_N = 60              # 소규모 A/B 설계 표본 (다르면 경고만)

# 4점 문항의 위치 의미 — 중간 보기 = 3번째, 최상위 = 4번째.
FOUR_POINT_OPTION_COUNT = 4
MID_INDEX = 2
TOP_INDEX = 3
NEG_INDICES = (0, 1)


# ---------------------------------------------------------------------------
# 로딩
# ---------------------------------------------------------------------------
def parse_arm_args(items: list[str]) -> dict[str, Path]:
    """`조=경로` 목록을 dict로. 형식 오류·중복은 ValueError.

    기준선 조(`off`)는 **필수가 아니다** — `?ypv=A` 기준선과 비교하는
    2단계 A/B처럼 기준선을 `--baseline`으로 지정하는 경우가 있다
    (`resolve_baseline`이 기본값을 정한다).
    """
    arms: dict[str, Path] = {}
    for item in items:
        if "=" not in item:
            raise ValueError(f"--arms 형식은 '조=CSV경로'입니다: {item!r}")
        name, path = item.split("=", 1)
        name = name.strip()
        if not name:
            raise ValueError(f"--arms 조 이름이 비었습니다: {item!r}")
        if name in arms:
            raise ValueError(f"--arms 조가 중복됩니다: {name}")
        arms[name] = Path(path.strip())
    if not arms:
        raise ValueError("--arms가 비었습니다.")
    unknown = [name for name in arms if name not in ARMS_ORDER]
    if unknown:
        raise ValueError(
            "알 수 없는 조 이름: " + ", ".join(unknown)
            + f" (허용: {', '.join(ARMS_ORDER)})")
    return arms


def resolve_baseline(arms: dict[str, Path], baseline: str | None = None) -> str:
    """비교 기준선 조 이름 — `--baseline`이 있으면 그 조, 없으면 `off`,
    `off`도 없으면 `ARMS_ORDER` 순서상 첫 조.

    Δ·안전선·효과선은 모두 이 기준선 대비로 계산한다. 지정한 조가
    `--arms`에 없으면 조용히 다른 기준선을 쓰지 않고 ValueError한다
    (기준선이 바뀌면 판정 전체가 달라진다).
    """
    if baseline:
        name = str(baseline).strip()
        if name not in arms:
            raise ValueError(
                f"--baseline 조 {name!r}이(가) --arms에 없습니다 "
                f"(있는 조: {', '.join(arms)}).")
        return name
    if "off" in arms:
        return "off"
    for name in ARMS_ORDER:
        if name in arms:
            return name
    return next(iter(arms))


def load_questions(path: str | Path) -> list[dict]:
    path = Path(path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"설문지 파일을 찾을 수 없습니다: {path}") from None
    except json.JSONDecodeError as exc:
        raise ValueError(f"설문지 JSON 형식이 아닙니다: {path} ({exc})") from None
    if not isinstance(raw, list) or not raw:
        raise ValueError("설문지 파일은 문항 목록(배열)이어야 합니다.")
    return [q for q in raw if isinstance(q, dict) and q.get("id")]


def load_targets(path: str | Path) -> dict:
    """실측 분포 JSON — `{"questions": {qid: {"options", "overall"}}}`."""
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
    for qid, item in questions.items():
        if not isinstance(item, dict):
            raise ValueError(f"{qid}: 문항 정보가 사전이 아닙니다.")
        overall = item.get("overall")
        if not isinstance(overall, dict) or not overall:
            raise ValueError(f"{qid}: 'overall' 분포가 없습니다.")
        try:
            item["overall"] = {str(k): float(v) for k, v in overall.items()}
        except (TypeError, ValueError):
            raise ValueError(f"{qid}: 'overall' 값이 숫자가 아닙니다.") from None
    return raw


def load_responses(path: str | Path) -> tuple[list[str], list[dict]]:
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


def load_meta_file(path: str | Path) -> str:
    """5단계 메타를 옮겨 적은 파일에서 '청소년 프롬프트 변형' 표기를 뽑는다."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ValueError(f"메타 파일을 찾을 수 없습니다: {path}") from None
    for line in text.splitlines():
        if "청소년 프롬프트 변형" in line:
            value = line.split("청소년 프롬프트 변형", 1)[1]
            return re.sub(r"^[\s:：—\-·]+", "", value).strip()
    return ""


def parse_meta_args(items: list[str]) -> dict[str, str]:
    metas: dict[str, str] = {}
    for item in items or []:
        if "=" not in item:
            raise ValueError(f"--meta 형식은 '조=파일'입니다: {item!r}")
        name, path = item.split("=", 1)
        metas[name.strip()] = load_meta_file(path.strip())
    return metas


# ---------------------------------------------------------------------------
# 분포·지표 (순수 계산)
# ---------------------------------------------------------------------------
def _is_missing(value) -> bool:
    return value is None or str(value).strip().lower() in MISSING_TOKENS


def answer_stats(rows: list[dict], qid: str, options: list[str]) -> dict:
    """응답 분포(%)·응답자 수·결측·정의 밖 보기. 분모는 '응답한 사람'."""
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
    return {"분포": dist, "응답": n, "결측": missing, "정의 밖": other,
            "사용률": {opt: (counts[opt] / n * 100.0 if n else 0.0)
                       for opt in options}}


def group_share(rows: list[dict], dim: str, group: str, qid: str,
                option: str) -> tuple[float | None, int]:
    col = f"{PROFILE_PREFIX}{dim}"
    subset = [r for r in rows if str(r.get(col, "") or "").strip() == group]
    answered = [str(r.get(qid, "")).strip() for r in subset
                if not _is_missing(r.get(qid))]
    if not answered:
        return None, 0
    share = sum(1 for v in answered if v == option) / len(answered) * 100.0
    return share, len(answered)


def group_sum_share(rows: list[dict], dim: str, group: str, qid: str,
                    options: list[str]) -> tuple[float | None, int]:
    """집단 안에서 options(여러 보기) 합의 비율(%)과 표본 수."""
    total = None
    n = 0
    for opt in options:
        share, count = group_share(rows, dim, group, qid, opt)
        if share is None:
            continue
        total = (total or 0.0) + share
        n = max(n, count)
    return total, n


def mae(dist: dict[str, float], real: dict[str, float]) -> float:
    keys = sorted(set(dist) | set(real))
    return sum(abs(dist.get(k, 0.0) - real.get(k, 0.0)) for k in keys) / len(keys)


def tvd(dist: dict[str, float], real: dict[str, float]) -> float:
    keys = sorted(set(dist) | set(real))
    return 0.5 * sum(abs(dist.get(k, 0.0) - real.get(k, 0.0)) for k in keys)


def pstdev(values: list[float]) -> float | None:
    if not values:
        return None
    mean = sum(values) / len(values)
    return math.sqrt(sum((v - mean) ** 2 for v in values) / len(values))


def mean_or_none(values: list[float]) -> float | None:
    return (sum(values) / len(values)) if values else None


def _fmt(value, digits: int = 1) -> str:
    if value is None:
        return "—"
    return f"{value:.{digits}f}"


def _signed(value, digits: int = 1) -> str:
    if value is None:
        return "—"
    return f"{value:+.{digits}f}"


# ---------------------------------------------------------------------------
# 조별 지표
# ---------------------------------------------------------------------------
def four_point_qids(questions: list[dict]) -> list[str]:
    return [str(q["id"]) for q in questions
            if len([o for o in (q.get("options") or [])])
            == FOUR_POINT_OPTION_COUNT]


def option_list(questions: list[dict], qid: str) -> list[str]:
    for q in questions:
        if str(q["id"]) == qid:
            return [str(o) for o in (q.get("options") or [])]
    return []


def direction_rows_for(rows: list[dict], questions: list[dict]) -> dict:
    """방향 규칙 리포트 (core.youth_anchor 재사용 — 계측 전용)."""
    try:
        import pandas as pd
        from core.youth_anchor import youth_direction_report
    except Exception as exc:  # noqa: BLE001
        return {"상태": f"계측 모듈을 불러오지 못했습니다: {exc}",
                "규칙": [], "P1": None, "P2": None}
    report = youth_direction_report(pd.DataFrame(rows), questions)
    if not report:
        return {"상태": "대상 문항이 없어 계산하지 않았습니다.",
                "규칙": [], "P1": None, "P2": None}
    return {**report, "상태": "계산"}


def arm_metrics(label: str, rows: list[dict], questions: list[dict],
                targets: dict | None, safe_qids: list[str],
                neg_qids: list[str], meta_label: str = "") -> dict:
    """조 1개의 §5.4 지표 묶음."""
    qids = [str(q["id"]) for q in questions]
    four = four_point_qids(questions)
    per_q: dict[str, dict] = {}
    for qid in qids:
        options = option_list(questions, qid)
        if not options:
            continue
        stats = answer_stats(rows, qid, options)
        item = {
            "문항": qid, "보기": options, "분포": stats["분포"],
            "응답": stats["응답"], "결측": stats["결측"],
            "정의 밖": stats["정의 밖"],
            "최소 사용률": min(stats["사용률"].values()) if stats["응답"] else None,
            "최대 집중": max(stats["분포"].values()) if stats["응답"] else None,
            "MAE": None, "TVD": None,
        }
        if qid in four:
            item["최상위"] = stats["분포"][options[TOP_INDEX]]
            item["중간"] = stats["분포"][options[MID_INDEX]]
            item["부정합"] = sum(stats["분포"][options[i]] for i in NEG_INDICES)
        else:
            # 4점 아닌 문항(예: 5점 빈도형)에는 '최상위/중간/부정 합'의 의미가
            # 다르다 — 보기 순서가 우리 척도 가정과 다를 수 있으므로
            # 계산하지 않고 비워 둔다(그럴듯한 오해를 만들지 않는다).
            item["최상위"] = None
            item["중간"] = None
            item["부정합"] = None
        if targets:
            real = (targets.get("questions", {}).get(qid) or {}).get("overall")
            if real:
                item["MAE"] = mae(stats["분포"], real)
                item["TVD"] = tvd(stats["분포"], real)
        per_q[qid] = item

    tops = [per_q[q]["최상위"] for q in four if q in per_q]
    mids = [per_q[q]["중간"] for q in four if q in per_q and per_q[q]["중간"] is not None]
    directions = direction_rows_for(rows, questions)
    direction_by_id = {d.get("id"): d for d in directions.get("규칙", [])}

    # 60명 미리보기(설계 §4.3 G2): 평균 MAE·TVD와 4점 문항 1순위 일치 수.
    mae_values = [i["MAE"] for i in per_q.values() if i["MAE"] is not None]
    tvd_values = [i["TVD"] for i in per_q.values() if i["TVD"] is not None]
    top_hits, top_total = 0, 0
    if targets:
        for qid in four:
            item = per_q.get(qid)
            real = (targets.get("questions", {}).get(qid) or {}).get("overall")
            if not item or not real:
                continue
            top_total += 1
            gen_top = max(item["분포"], key=lambda k: item["분포"][k])
            real_top = max(real, key=lambda k: real[k])
            if gen_top == real_top:
                top_hits += 1

    # 안전선 (b): 부정 보기 합의 기준선 대비 증가는 문항별로 보고, 판정은 최대 증가로.
    neg_sums = {q: per_q[q]["부정합"] for q in neg_qids
                if q in per_q and per_q[q]["부정합"] is not None}

    # 분화 시트용: Q1(첫 4점 문항) 부정 합의 경제수준 격차.
    econ_tail: dict[str, dict] = {}
    if four and targets is not None:
        first = four[0]
        q_opts = option_list(questions, first)
        neg_opts = [q_opts[i] for i in NEG_INDICES if i < len(q_opts)]
        for level in ("상", "중", "하"):
            share, n = group_sum_share(rows, "경제수준", level, first, neg_opts)
            econ_tail[level] = {"부정합": share, "표본": n}

    return {
        "조": label,
        "행 수": len(rows),
        "문항": per_q,
        "4점 문항": four,
        "T": mean_or_none(tops),
        "M": mean_or_none(mids),
        "SD_top": pstdev(tops),
        "부정합": neg_sums,
        "최소 사용률": min((per_q[q]["최소 사용률"] for q in four
                           if q in per_q and per_q[q]["최소 사용률"] is not None),
                          default=None),
        "최대 집중": max((per_q[q]["최대 집중"] for q in four
                         if q in per_q and per_q[q]["최대 집중"] is not None),
                        default=None),
        "방향": directions,
        "방향 by id": direction_by_id,
        "P1": (directions.get("P1") or {}).get("관측"),
        "P2": (directions.get("P2") or {}).get("관측"),
        "경제 격차": econ_tail,
        "메타 표기": meta_label,
        "MAE_safe": {q: per_q[q]["MAE"] for q in safe_qids if q in per_q},
        "MAE_q": {q: per_q[q]["MAE"] for q in per_q},
        "평균 MAE": mean_or_none(mae_values),
        "평균 TVD": mean_or_none(tvd_values),
        "1순위 일치": {"일치": top_hits, "판정": top_total},
        "결측 합": sum(per_q[q]["결측"] for q in per_q),
        "정의 밖 합": sum(sum(per_q[q]["정의 밖"].values()) for q in per_q),
    }


# ---------------------------------------------------------------------------
# §5.5 선택 규칙
# ---------------------------------------------------------------------------
def _delta(new, base):
    if new is None or base is None:
        return None
    return new - base


def judge_arm(metrics: dict, base: dict, safe_qids: list[str],
              neg_qids: list[str], scene_mode: bool = False) -> dict:
    """조 1개의 판정 — 안전선(필수)·효과선·분화선·질서선 (+장면 조는 병목선).

    `base`는 비교 기준선 조(`--baseline`, 기본 `off`)의 metrics다.
    `scene_mode`가 True인 조(SA·S)에만 2단계 고유선(병목선 (d)(e))과
    60명 미리보기(§4.3 G2)를 건다 — 다른 조에는 해당 없음(None)이다.
    교차 진단 조(`CROSS_ARMS`)는 `교차 진단`이 True로 표시된다.
    """
    notes: list[str] = []

    # 1(a) 안전선 — Q4·Q5 MAE 악화 폭
    safe_deltas: dict[str, float | None] = {}
    for qid in safe_qids:
        new = metrics["MAE_safe"].get(qid)
        base_value = base["MAE_safe"].get(qid)
        safe_deltas[qid] = _delta(new, base_value)
    judged_safe = [v for v in safe_deltas.values() if v is not None]
    if not judged_safe:
        safe_a = None
        notes.append("안전선 (a): 기준값이 없어 판정 불가")
    else:
        safe_a = all(v <= SAFE_MAE_DELTA_MAX for v in judged_safe)
        if not safe_a:
            worst = max(judged_safe)
            notes.append(f"안전선 (a) 탈락: MAE 악화 {worst:+.1f}%p")

    # 1(b) 안전선 — 부정 보기 합 증가
    neg_deltas: dict[str, float | None] = {}
    for qid in neg_qids:
        neg_deltas[qid] = _delta(metrics["부정합"].get(qid),
                                 base["부정합"].get(qid))
    judged_neg = [v for v in neg_deltas.values() if v is not None]
    if not judged_neg:
        safe_b = None
        notes.append("안전선 (b): 비교할 문항이 없어 판정 불가")
    else:
        safe_b = all(v <= NEG_SUM_DELTA_MAX for v in judged_neg)
        if not safe_b:
            notes.append(f"안전선 (b) 탈락: 부정 합 {max(judged_neg):+.1f}%p")

    # 1(c) 안전선 — 퇴화 없음
    if metrics["최소 사용률"] is None or metrics["최대 집중"] is None:
        safe_c = None
        notes.append("안전선 (c): 보기 사용률을 계산할 문항이 없음")
    else:
        safe_c = (metrics["최소 사용률"] >= MIN_OPTION_USE_PCT
                  and metrics["최대 집중"] <= MAX_OPTION_CONCENTRATION_PCT)
        if not safe_c:
            notes.append(
                f"안전선 (c) 탈락: 최소 사용률 {metrics['최소 사용률']:.1f}% / "
                f"최대 집중 {metrics['최대 집중']:.1f}%")

    safety_ok = (safe_a is not False and safe_b is not False
                 and safe_c is not False)

    # 2 효과선
    top_delta = _delta(metrics["T"], base["T"])
    effect_ok = top_delta is not None and top_delta >= EFFECT_TOP_DELTA_MIN
    if top_delta is not None and not effect_ok:
        notes.append(f"효과선 미달: T {top_delta:+.1f}%p")

    # 3 분화선
    sd_delta = _delta(metrics["SD_top"], base["SD_top"])
    mid_delta = _delta(metrics["M"], base["M"])
    divergence_ok = (sd_delta is not None and mid_delta is not None
                     and sd_delta > 0 and mid_delta < 0)
    # 3이 '큰' 안 판정용 합성 점수 (같을 때만 쓴다).
    divergence_score = ((sd_delta or 0.0) + (-(mid_delta or 0.0)))

    # 4 질서선 — 학교급 방향 D4·D5·D6
    order_judged, order_hits, order_reversed = 0, 0, []
    for rule_id in ORDER_RULE_IDS:
        row = metrics["방향 by id"].get(rule_id) or {}
        if row.get("일치") is None:
            continue
        order_judged += 1
        if row["일치"]:
            order_hits += 1
        else:
            order_reversed.append(rule_id)
    if order_judged == 0:
        order_ok = None
        notes.append("질서선: 방향 판정 표본이 없어 판정 불가")
    else:
        order_ok = order_hits >= ORDER_MIN_HITS and not order_reversed
        if not order_ok:
            notes.append(f"질서선 미달: {order_hits}/{order_judged} 일치"
                         + (f", 뒤집힘 {', '.join(order_reversed)}"
                            if order_reversed else ""))

    # 5 병목선 (d)(e) — 2단계 고유 (설계 §4.2). 장면 조에만 적용한다.
    bottleneck_d = bottleneck_e = bottleneck_ok = None
    tail_delta = None
    q_mae_deltas: dict[str, float | None] = {}
    preview_ok = None
    preview_bits: list[str] = []
    if scene_mode:
        tail_pairs = [(metrics["부정합"].get(q), base["부정합"].get(q))
                      for q in neg_qids]
        tail_pairs = [(c, r) for c, r in tail_pairs
                      if c is not None and r is not None]
        if not tail_pairs:
            notes.append("병목선 (d): 부정 합을 비교할 문항이 없어 판정 불가")
        else:
            tail_delta = sum(c - r for c, r in tail_pairs) / len(tail_pairs)
            bottleneck_d = tail_delta <= -BOTTLENECK_TAIL_DELTA_MIN
            if not bottleneck_d:
                notes.append(f"병목선 (d) 미달: 부정 합 평균 {tail_delta:+.1f}%p")
        cur_mae = metrics.get("MAE_q") or {}
        base_mae = base.get("MAE_q") or {}
        for qid in neg_qids:
            q_mae_deltas[qid] = _delta(cur_mae.get(qid), base_mae.get(qid))
        judged_mae = [v for v in q_mae_deltas.values() if v is not None]
        if not judged_mae:
            notes.append("병목선 (e): 문항 MAE를 비교할 기준값이 없어 판정 불가")
        else:
            bottleneck_e = any(v <= -BOTTLENECK_Q_MAE_DELTA_MIN
                               for v in judged_mae)
            if not bottleneck_e:
                best = min(judged_mae)
                notes.append(
                    f"병목선 (e) 미달: Q1·Q2 MAE 최대 감소 {best:+.1f}%p")
        bottleneck_ok = (bottleneck_d is not False
                         and bottleneck_e is not False)

        # 60명 미리보기 (설계 §4.3 G2)
        pm, pt = metrics.get("평균 MAE"), metrics.get("평균 TVD")
        tr = metrics.get("1순위 일치") or {}
        hits, total = tr.get("일치"), tr.get("판정")
        if pm is None or pt is None or not total:
            notes.append("60명 미리보기: 기준값이 없어 판정 불가")
        else:
            preview_ok = (pm <= PREVIEW_MAE_MAX
                          and pt <= PREVIEW_TVD_MAX
                          and hits >= min(PREVIEW_TOP_MATCH_MIN, total))
            preview_bits = [f"MAE {pm:.1f}", f"TVD {pt:.1f}",
                            f"1순위 {hits}/{total}"]
            if not preview_ok:
                notes.append("60명 미리보기 미달: " + ", ".join(preview_bits))

    # 채택 — 안전선 + (장면 조는 병목선까지). 병목선만 탈락하면 §4.2-3에 따라
    # "1단계 문구 1회 수정 후 같은 조 1회 재실행" 대상이지 채택이 아니다.
    adopt = safety_ok
    if scene_mode and bottleneck_ok is False:
        adopt = False

    return {
        "조": metrics["조"],
        "안전선": safety_ok,
        "안전선 a": safe_a, "안전선 b": safe_b, "안전선 c": safe_c,
        "효과선": effect_ok,
        "분화선": divergence_ok,
        "질서선": order_ok,
        "병목선": bottleneck_ok,
        "병목선 대상": bool(scene_mode),
        "교차 진단": metrics["조"] in CROSS_ARMS,
        "병목선 d": bottleneck_d, "병목선 e": bottleneck_e,
        "부정 합 평균 변화": tail_delta,
        "Q MAE 변화": q_mae_deltas,
        "미리보기": preview_ok,
        "미리보기 지표": preview_bits,
        "채택": adopt,
        "자격": safety_ok,
        "T": metrics["T"], "T 증가": top_delta,
        "SD_top": metrics["SD_top"], "SD 증가": sd_delta,
        "M": metrics["M"], "M 변화": mid_delta,
        "분화 점수": divergence_score,
        "MAE_safe": safe_deltas,
        "부정합": neg_deltas,
        "질서 일치": order_hits, "질서 판정": order_judged,
        "사유": "; ".join(notes),
    }


def select(judgements: list[dict]) -> dict:
    """§5.5-5·6·7 — 자격 안 중 효과선 최대, 동률 처리, 전부 실패 처리."""
    eligible = [j for j in judgements if j["자격"]]
    if not eligible:
        return {
            "선택": None,
            "사유": ("안전선을 통과한 안이 없다 — 300명 실행을 하지 않고 "
                     "설계 §6.3 다음 지렛대(1: 남은 안 교차 실행)로 넘어간다."),
            "애매": False, "재실행": [], "순위": [],
        }

    def _key(j: dict):
        return (j["T"] if j["T"] is not None else -1e9,
                j["분화 점수"],
                -INTERVENTION_ORDER.index(j["조"])
                if j["조"] in INTERVENTION_ORDER else 0)

    ranked = sorted(eligible, key=_key, reverse=True)
    top = ranked[0]
    if len(ranked) == 1:
        return {
            "선택": top["조"],
            "사유": (f"안전선 통과 안이 1개뿐 — T {_fmt(top['T'])}%p"
                     f"({_signed(top['T 증가'])}%p)"),
            "애매": False, "재실행": [], "순위": [j["조"] for j in ranked],
        }
    second = ranked[1]
    gap = ((top["T"] or 0.0) - (second["T"] or 0.0))
    if gap <= AMBIGUOUS_TIE_PCT:
        smaller = min((top, second),
                      key=lambda j: INTERVENTION_ORDER.index(j["조"])
                      if j["조"] in INTERVENTION_ORDER else 99)
        return {
            "선택": smaller["조"],
            "사유": (f"1위 {top['조']}와 2위 {second['조']}의 T 차이가 "
                     f"{gap:.1f}%p ≤ {AMBIGUOUS_TIE_PCT}%p — 설계 §5.5-6에 따라 "
                     "두 안을 새 seed로 1회씩 반복해 평균으로 결정한다. "
                     f"(반복 전 잠정: 개입이 작은 {smaller['조']})"),
            "애매": True, "재실행": [top["조"], second["조"]],
            "순위": [j["조"] for j in ranked],
        }
    return {
        "선택": top["조"],
        "사유": (f"안전선 통과 안 중 효과선 최대 — {top['조']} "
                 f"T {_fmt(top['T'])}%p ({_signed(top['T 증가'])}%p), "
                 f"2위 {second['조']} {_fmt(second['T'])}%p"),
        "애매": False, "재실행": [], "순위": [j["조"] for j in ranked],
    }


# ---------------------------------------------------------------------------
# 리포트
# ---------------------------------------------------------------------------
def build_report(arms: dict[str, Path], questions: list[dict],
                 targets: dict | None, safe_qids: list[str],
                 neg_qids: list[str], metas: dict[str, str],
                 label: str = "", now: datetime | None = None,
                 baseline: str | None = None) -> dict:
    warnings: list[str] = []
    metrics: dict[str, dict] = {}
    base_name = resolve_baseline(arms, baseline)
    for name in [n for n in ARMS_ORDER if n in arms]:
        columns, rows = load_responses(arms[name])
        qids = [str(q["id"]) for q in questions]
        missing = [qid for qid in qids if qid not in columns]
        if missing:
            raise ValueError(
                f"{name} 조 CSV에 문항 컬럼이 없습니다: {', '.join(missing)}")
        if len(rows) != EXPECTED_ARM_N:
            warnings.append(
                f"{name}: 행 수 {len(rows)} — 소규모 A/B 설계는 조당 "
                f"{EXPECTED_ARM_N}명입니다.")
        metrics[name] = arm_metrics(name, rows, questions, targets,
                                    safe_qids, neg_qids,
                                    metas.get(name, ""))
        if metrics[name]["결측 합"]:
            warnings.append(f"{name}: 결측 {metrics[name]['결측 합']}건")
        if metrics[name]["정의 밖 합"]:
            warnings.append(
                f"{name}: 보기 목록 밖 응답 {metrics[name]['정의 밖 합']}건")
        meta_label = metas.get(name)
        if meta_label and name != "off":
            head = meta_label.split("·")[0].strip()
            if head and head != name:
                warnings.append(
                    f"{name}: 5단계 메타의 프롬프트 변형 표기({meta_label})가 "
                    "조 이름과 다릅니다 — 라벨링을 확인하세요.")

    base = metrics.get(base_name)
    if base is None:
        raise ValueError(f"기준선 조 {base_name!r}의 결과가 없습니다.")
    # 장면 조는 1단계 장면 생성 + 2단계 분포추출을 한 조다(병목선 대상).
    scene_arm_names = [m for m in arms if m in SCENE_ARMS]
    if scene_arm_names and "A" in arms and base_name != "A":
        warnings.append(
            f"장면 조({'·'.join(scene_arm_names)})의 기준선은 A 조입니다 — "
            "`--baseline A`로 비교해야 1단계 추가 효과가 분리됩니다.")
    judgements = [judge_arm(metrics[n], base, safe_qids, neg_qids,
                           scene_mode=(n in SCENE_ARMS))
                  for n in [m for m in ARMS_ORDER if m in metrics
                            and m != base_name]]
    # 교차 진단 조(`S`)는 판정만 남기고 선택(채택) 후보에서는 뺀다 — A 블록을
    # 뺀 조라 A가 올린 수준이 함께 빠질 수 있어 단독으로 채택을 정할 수 없다.
    candidates = [j for j in judgements if not j.get("교차 진단")]
    cross_arms = [j["조"] for j in judgements if j.get("교차 진단")]
    if candidates:
        decision = select(candidates)
    else:
        decision = {"선택": None,
                    "사유": ("채택 후보 조가 없다 — 교차 진단 조만 들어왔다"
                             "(S는 원인 분리용이라 채택 대상이 아니다)."),
                    "애매": False, "재실행": [], "순위": []}
    if cross_arms:
        decision = dict(decision)
        decision["교차 진단"] = cross_arms
        decision["사유"] = (
            decision["사유"] + f" · 교차 진단 조({', '.join(cross_arms)})는 "
            "A 블록 제거 효과 분리용이므로 채택 판단에서 제외했다.")
    # 선택된 조가 장면 조이고 병목선을 못 넘었으면 채택이 아니라 재실행 대상이다.
    chosen = next((j for j in judgements
                   if j["조"] == decision.get("선택")), None)
    if chosen is not None and chosen.get("채택") is False:
        decision = dict(decision)
        decision["채택"] = False
        decision["사유"] = (decision["사유"] + " 단, 병목선 미달로 채택이 "
                            "아니라 설계 §4.2-3(1단계 문구 1회 수정 후 "
                            "같은 조 1회 재실행) 대상이다.")
    if targets is None:
        warnings.append(
            "기준값(--targets)이 없어 안전선 (a)·MAE·TVD·경제 격차를 "
            "채우지 못했습니다 — 선택 근거가 약해집니다.")
    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    return {
        "label": label, "작성 시각": stamp,
        "조 파일": {name: str(path) for name, path in arms.items()},
        "문항": [str(q["id"]) for q in questions],
        "4점 문항": four_point_qids(questions),
        "안전 문항": safe_qids, "부정 감시 문항": neg_qids,
        "기준선": base_name,
        "기준값": "있음" if targets else "없음",
        "메타": metas,
        "지표": metrics, "판정": judgements, "결정": decision,
        "경고": warnings,
    }


def render_markdown(report: dict) -> str:
    decision = report["결정"]
    lines: list[str] = [
        f"# 청소년 모드 A/B 리포트 — {report['label'] or '(label 없음)'}", "",
    ]
    for name, path in report["조 파일"].items():
        lines.append(f"- {name}: `{path}`")
    lines.append(f"- 4점 문항: {', '.join(report['4점 문항']) or '—'} · "
                 f"안전 문항: {', '.join(report['안전 문항'])} · "
                 f"부정 감시: {', '.join(report['부정 감시 문항'])}")
    lines.append(f"- 기준선: {report['기준선']}")
    if report["메타"]:
        for name, value in report["메타"].items():
            lines.append(f"- {name} 5단계 메타 표기: {value or '—'}")
    lines.append(f"- 작성 시각: {report['작성 시각']}")
    lines.append("")
    if report["경고"]:
        lines.append("**경고**")
        for w in report["경고"]:
            lines.append(f"- {w}")
        lines.append("")

    # 1. 조 요약
    lines.append("## 1. 조 요약 — §5.5 사전 등록 판정")
    lines.append("")
    header = ("| 조 | 행 | T(%p) | M(%p) | SD_top | 최소 사용률 | 최대 집중 | "
              "ΔMAE 안전 | 부정 합 변화 | 안전선 | 효과선 | 분화선 | 질서선 | 자격 |")
    lines.append(header)
    lines.append("|" + "---|" * 15)
    for name, m in report["지표"].items():
        j = next((x for x in report["판정"] if x["조"] == name), None)
        if j is None:
            t_delta, safe_txt, neg_txt = None, f"—({report['기준선']})", f"—({report['기준선']})"
            flags = ("—", "—", "—", "—", "기준선")
            j = {}
        else:
            t_delta = j["T 증가"]
            safe_bits = [f"{q} {_fmt(v, 1)}" for q, v in j["MAE_safe"].items()
                         if v is not None]
            safe_txt = ", ".join(safe_bits) if safe_bits else "판정 불가"
            neg_bits = [f"{q} {_fmt(v, 1)}" for q, v in j["부정합"].items()
                        if v is not None]
            neg_txt = ", ".join(neg_bits) if neg_bits else "판정 불가"
            flags = (_mark(j.get("안전선")), _mark(j.get("효과선")),
                     _mark(j.get("분화선")), _mark(j.get("질서선")),
                     "통과" if j.get("자격") else "탈락")
        lines.append(
            f"| {name} | {m['행 수']} | {_fmt(m['T'])} | {_fmt(m['M'])} | "
            f"{_fmt(m['SD_top'], 2)} | {_fmt(m['최소 사용률'])} | "
            f"{_fmt(m['최대 집중'])} | {safe_txt} | {neg_txt} | "
            + " | ".join(flags) + " |")
    lines.append("")
    lines.append(f"- T = 4점 문항 최상위 보기 질량 평균"
                 f"{'' if t_delta is None else ' (Δ는 기준선 대비)'}")
    lines.append(f"- M = 4점 문항 중간 보기 질량 평균 · SD_top = 문항 간 표준편차")
    lines.append("")
    for j in report["판정"]:
        lines.append(f"- **{j['조']}**: {'통과' if j['자격'] else '탈락'} — "
                     f"T {_fmt(j['T'])}%p ({_fmt(j['T 증가'], 1)}), "
                     f"SD {_fmt(j['SD_top'], 2)} ({_fmt(j['SD 증가'], 2)}), "
                     f"M {_fmt(j['M'])} ({_fmt(j['M 변화'], 1)})"
                     + (f" · {j['사유']}" if j["사유"] else ""))
    lines.append("")
    lines.append("## 2. 선택 결론 (§5.5-5~7)")
    lines.append("")
    lines.append(f"**선택: {decision['선택'] or '없음'}**")
    lines.append("")
    lines.append(f"- {decision['사유']}")
    if decision["애매"]:
        lines.append(f"- 반복 실행 대상: {', '.join(decision['재실행'])} "
                     "(새 seed, 설계 §5.5-6)")
    if decision["순위"]:
        lines.append(f"- 자격 안 순위(효과선 → 분화 → 개입 작은 순): "
                     f"{' > '.join(decision['순위'])}")
    if decision.get("교차 진단"):
        lines.append(
            f"- 교차 진단 조({', '.join(decision['교차 진단'])})는 채택 후보가 "
            "아니라 A 블록 제거 효과를 분리하는 진단 조다 — SA와 함께 읽고, "
            "S만 보고 채택하지 않는다.")
    lines.append("")

    # 2-1. 장면 2단계 고유선 (병목선·60명 미리보기)
    scene_judgements = [j for j in report["판정"] if j.get("병목선") is not None
                        or j.get("미리보기") is not None]
    if scene_judgements:
        lines.append("## 2-1. 장면 2단계 고유선·60명 미리보기 (설계 §4.2·§4.3)")
        lines.append("")
        lines.append("| 조 | 병목선 (d) 부정 합 평균 | 병목선 (e) Q1·Q2 MAE | "
                     "병목선 | 60명 미리보기 |")
        lines.append("|---|---|---|---|---|")
        for j in scene_judgements:
            q_mae = ", ".join(f"{q} {_signed(v)}" for q, v in
                              (j.get("Q MAE 변화") or "").items()
                              if v is not None) if j.get("Q MAE 변화") else "—"
            lines.append(
                f"| {j['조']}{' (교차 진단)' if j.get('교차 진단') else ''} "
                f"| {_signed(j.get('부정 합 평균 변화'))} | {q_mae} | "
                f"{_mark(j.get('병목선'))} | "
                f"{_mark(j.get('미리보기'))} "
                f"{', '.join(j.get('미리보기 지표') or [])} |")
        lines.append("")
        lines.append("- 병목선 = 안전선과 별개의 2단계 고유 관문이다. 병목선만 탈락하면"
                     " 채택이 아니라 1단계 문구 1회 수정 후 같은 조 1회 재실행이다.")
        lines.append("")

    # 2. 문항별
    lines.append("## 3. 문항별")
    lines.append("")
    lines.append("| 조 | 문항 | 보기 | 응답 % | 최상위 | 중간 | 부정 합 | MAE | TVD |")
    lines.append("|---|---|---|---|---|---|---|---|---|")
    for name, m in report["지표"].items():
        for qid, item in m["문항"].items():
            for opt in item["보기"]:
                lines.append(
                    f"| {name} | {qid} | {opt} | {item['분포'][opt]:.1f} | "
                    f"{_fmt(item['최상위'])} | {_fmt(item['중간'])} | "
                    f"{_fmt(item['부정합'])} | {_fmt(item['MAE'])} | "
                    f"{_fmt(item['TVD'])} |")
    lines.append("")
    lines.append("| 조 | 문항 | 응답 | 결측 | 최소 사용률 | 최대 집중 |")
    lines.append("|---|---|---|---|---|---|")
    for name, m in report["지표"].items():
        for qid, item in m["문항"].items():
            lines.append(f"| {name} | {qid} | {item['응답']} | {item['결측']} | "
                         f"{_fmt(item['최소 사용률'])} | {_fmt(item['최대 집중'])} |")
    lines.append("")

    # 3. 분화
    lines.append("## 4. 분화 — 문항 간 표준편차·개인차·부정 꼬리")
    lines.append("")
    lines.append("| 조 | SD_top | 최상위 문항별 | P1 | P2 |")
    lines.append("|---|---|---|---|---|")
    for name, m in report["지표"].items():
        tops = ", ".join(f"{q} {_fmt(m['문항'][q]['최상위'])}"
                         for q in m["4점 문항"] if q in m["문항"])
        lines.append(f"| {name} | {_fmt(m['SD_top'], 2)} | {tops} | "
                     f"{_p1_text(m.get('P1'))} | {_p2_text(m.get('P2'))} |")
    lines.append("")
    lines.append("| 조 | 경제 상 부정 합 | 경제 중 | 경제 하 |")
    lines.append("|---|---|---|---|")
    for name, m in report["지표"].items():
        econ = m.get("경제 격차") or {}
        lines.append(f"| {name} | {_fmt((econ.get('상') or {}).get('부정합'))} | "
                     f"{_fmt((econ.get('중') or {}).get('부정합'))} | "
                     f"{_fmt((econ.get('하') or {}).get('부정합'))} |")
    lines.append("")
    lines.append("| 조 | 규칙 | 판정 | 관측 |")
    lines.append("|---|---|---|---|")
    for name, m in report["지표"].items():
        for row in (m["방향"].get("규칙") or []):
            obs = ", ".join(
                f"{g} {_fmt(v.get('비율'))}% (n={v.get('표본')})"
                for g, v in (row.get("관측") or {}).items())
            lines.append(f"| {name} | {row.get('id')} {row.get('라벨')} | "
                         f"{row.get('상태')} "
                         f"{'O' if row.get('일치') else 'X' if row.get('일치') is False else ''} | "
                         f"{obs} |")
    lines.append("")

    # 4. 원자료 검사
    lines.append("## 5. 원자료 검사")
    lines.append("")
    lines.append("| 조 | 행 수 | 결측 | 보기 밖 | 최소 사용률 | 최대 집중 | 5단계 메타 표기 |")
    lines.append("|---|---|---|---|---|---|---|")
    for name, m in report["지표"].items():
        lines.append(f"| {name} | {m['행 수']} | {m['결측 합']} | "
                     f"{m['정의 밖 합']} | {_fmt(m['최소 사용률'])} | "
                     f"{_fmt(m['최대 집중'])} | {m.get('메타 표기') or '미확인'} |")
    lines.append("")
    lines.append("## 주의")
    lines.append("")
    lines.append("- 이 산출물에는 실측 분포 수치가 들어 있으므로 저장소에 커밋하지 않는다.")
    lines.append("- 합성 응답 비교이며 실제 아동·청소년의 응답이 아니다(내부 검증 전용).")
    lines.append("- 판정 규칙은 설계 §5.5에서 실행 전에 등록된 것이다 — 결과를 본 뒤")
    lines.append("  기준을 고치지 않는다.")
    lines.append("")
    return "\n".join(lines)


def _mark(value) -> str:
    if value is None:
        return "판정 불가"
    return "통과" if value else "탈락"


def _p1_text(obs) -> str:
    if not obs:
        return "—"
    bits = []
    for label, value in obs.items():
        if isinstance(value, dict) and value.get("비율") is not None:
            bits.append(f"{label} {value['비율']:.1f}% (n={value['표본']})")
        else:
            bits.append(f"{label} —")
    return " · ".join(bits)


def _p2_text(obs) -> str:
    if not obs:
        return "—"
    return (f"동시 {obs.get('동시 비율', 0.0):.1f}% vs 독립 "
            f"{obs.get('독립 기대', 0.0):.1f}%")


def write_markdown(report: dict, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_markdown(report), encoding="utf-8")
    return path


def write_xlsx(report: dict, path: str | Path) -> Path:
    """시트 4개(조 요약·문항별·분화·원자료 검사)."""
    import pandas as pd

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    summary_rows = []
    for name, m in report["지표"].items():
        j = next((x for x in report["판정"] if x["조"] == name), None)
        row = {
            "조": name, "행 수": m["행 수"],
            "T(%p)": None if m["T"] is None else round(m["T"], 1),
            "M(%p)": None if m["M"] is None else round(m["M"], 1),
            "SD_top": None if m["SD_top"] is None else round(m["SD_top"], 2),
            "최소 사용률(%)": None if m["최소 사용률"] is None
            else round(m["최소 사용률"], 1),
            "최대 집중(%)": None if m["최대 집중"] is None
            else round(m["최대 집중"], 1),
            "안전선": "기준선" if j is None else _mark(j["안전선"]),
            "효과선": "—" if j is None else _mark(j["효과선"]),
            "분화선": "—" if j is None else _mark(j["분화선"]),
            "질서선": "—" if j is None else _mark(j["질서선"]),
            "자격": "기준선" if j is None else ("통과" if j["자격"] else "탈락"),
            "병목선": "—" if j is None or not j.get("병목선 대상")
            else _mark(j.get("병목선")),
            "교차 진단": "진단 조" if j is not None and j.get("교차 진단") else "",
            "60명 미리보기": "—" if j is None or not j.get("병목선 대상")
            else _mark(j.get("미리보기")),
            "선택": "◀" if report["결정"]["선택"] == name else "",
        }
        if j is not None:
            row["T 증가(%p)"] = None if j["T 증가"] is None else round(j["T 증가"], 1)
            for qid, value in j["MAE_safe"].items():
                row[f"ΔMAE {qid}(%p)"] = None if value is None else round(value, 1)
            for qid, value in j["부정합"].items():
                row[f"부정합 변화 {qid}(%p)"] = None if value is None else round(value, 1)
            row["사유"] = j["사유"]
        summary_rows.append(row)
    summary = pd.DataFrame(summary_rows)

    meta_rows = [
        {"항목": "선택", "값": report["결정"]["선택"] or "없음"},
        {"항목": "선택 사유", "값": report["결정"]["사유"]},
        {"항목": "기준선", "값": report["기준선"]},
        {"항목": "애매(재실행 필요)", "값": "예" if report["결정"]["애매"] else "아니오"},
        {"항목": "반복 대상", "값": ", ".join(report["결정"]["재실행"]) or "없음"},
        {"항목": "교차 진단 조(선택 제외)",
         "값": ", ".join(report["결정"].get("교차 진단") or []) or "없음"},
        {"항목": "4점 문항", "값": ", ".join(report["4점 문항"])},
        {"항목": "안전 문항", "값": ", ".join(report["안전 문항"])},
        {"항목": "부정 감시 문항", "값": ", ".join(report["부정 감시 문항"])},
        {"항목": "작성 시각", "값": report["작성 시각"]},
        {"항목": "경고", "값": " / ".join(report["경고"])},
    ]
    for name, path_text in report["조 파일"].items():
        meta_rows.append({"항목": f"파일·{name}", "값": path_text})
        meta_rows.append({"항목": f"메타 표기·{name}",
                          "값": report["메타"].get(name) or "미확인"})
    meta = pd.DataFrame(meta_rows)

    per_q_rows, option_rows = [], []
    for name, m in report["지표"].items():
        for qid, item in m["문항"].items():
            per_q_rows.append({
                "조": name, "문항": qid, "응답": item["응답"],
                "결측": item["결측"],
                "최상위(%)": None if item["최상위"] is None else round(item["최상위"], 1),
                "중간(%)": None if item["중간"] is None else round(item["중간"], 1),
                "부정 합(%)": None if item["부정합"] is None
                else round(item["부정합"], 1),
                "MAE(%p)": None if item["MAE"] is None else round(item["MAE"], 1),
                "TVD(%p)": None if item["TVD"] is None else round(item["TVD"], 1),
                "최소 사용률(%)": None if item["최소 사용률"] is None
                else round(item["최소 사용률"], 1),
                "최대 집중(%)": None if item["최대 집중"] is None
                else round(item["최대 집중"], 1),
            })
            for opt in item["보기"]:
                option_rows.append({"조": name, "문항": qid, "보기": opt,
                                    "응답(%)": round(item["분포"][opt], 1)})
    per_q = pd.DataFrame(per_q_rows)
    options = pd.DataFrame(option_rows)

    div_rows = []
    for name, m in report["지표"].items():
        econ = m.get("경제 격차") or {}
        div_rows.append({
            "조": name,
            "SD_top": None if m["SD_top"] is None else round(m["SD_top"], 2),
            "최상위 문항별": " · ".join(
                f"{q} {m['문항'][q]['최상위']:.1f}"
                for q in m["4점 문항"] if q in m["문항"]),
            "P1": _p1_text(m.get("P1")),
            "P2": _p2_text(m.get("P2")),
            "경제 상 부정 합(%)": (econ.get("상") or {}).get("부정합"),
            "경제 중 부정 합(%)": (econ.get("중") or {}).get("부정합"),
            "경제 하 부정 합(%)": (econ.get("하") or {}).get("부정합"),
        })
    direction_rows = []
    for name, m in report["지표"].items():
        for row in (m["방향"].get("규칙") or []):
            direction_rows.append({
                "조": name, "규칙": row.get("id"), "문항": row.get("문항"),
                "보기": row.get("보기"), "축": row.get("축"),
                "기대": row.get("기대"), "상태": row.get("상태"),
                "일치": ("O" if row.get("일치")
                         else "X" if row.get("일치") is False else "—"),
            })
    divergence = pd.DataFrame(div_rows)
    directions = pd.DataFrame(direction_rows)

    raw_rows = []
    for name, m in report["지표"].items():
        raw_rows.append({
            "조": name, "행 수": m["행 수"], "결측": m["결측 합"],
            "보기 밖": m["정의 밖 합"],
            "최소 사용률(%)": None if m["최소 사용률"] is None
            else round(m["최소 사용률"], 1),
            "최대 집중(%)": None if m["최대 집중"] is None
            else round(m["최대 집중"], 1),
            "5단계 메타 표기": m.get("메타 표기") or "미확인",
        })
    raw = pd.DataFrame(raw_rows)

    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        meta.to_excel(writer, sheet_name="조 요약", index=False, startrow=0)
        summary.to_excel(writer, sheet_name="조 요약", index=False,
                         startrow=len(meta) + 2)
        per_q.to_excel(writer, sheet_name="문항별", index=False)
        options.to_excel(writer, sheet_name="문항별", index=False,
                         startrow=len(per_q) + 2)
        divergence.to_excel(writer, sheet_name="분화", index=False)
        directions.to_excel(writer, sheet_name="분화", index=False,
                            startrow=len(divergence) + 2)
        raw.to_excel(writer, sheet_name="원자료 검사", index=False)
    return path


# ---------------------------------------------------------------------------
# 실행
# ---------------------------------------------------------------------------
def _safe_label(text: str) -> str:
    label = re.sub(r"[^0-9A-Za-z가-힣._-]+", "-", str(text or "")).strip("-._")
    return label or "run"


def _split_qids(text: str) -> list[str]:
    return [part.strip() for part in str(text or "").split(",") if part.strip()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="청소년 모드 A/B 리포트 — §5.4 지표·§5.5 사전 등록 선택 규칙")
    ap.add_argument("--arms", nargs="+", required=True,
                    help="조=CSV경로. 예: A=a.csv SA=sa.csv (off 없으면 첫 조가 기준선)")
    ap.add_argument("--baseline", default=None,
                    help="비교 기준선 조 (기본: off, 없으면 첫 조). "
                         "장면 2단계 A/B는 --baseline A")
    ap.add_argument("--questions", required=True,
                    help="설문지 JSON (문항 목록 배열)")
    ap.add_argument("--targets", help="실측 분포 JSON — 저장소 밖 파일 (선택)")
    ap.add_argument("--meta", nargs="*", default=[],
                    help="조=메타파일 (선택). 5단계 화면 메타를 옮겨 적은 텍스트")
    ap.add_argument("--safe-questions", default=DEFAULT_SAFE_QUESTIONS,
                    help=f"안전선 (a) 대상 문항 (기본 {DEFAULT_SAFE_QUESTIONS})")
    ap.add_argument("--neg-questions", default=DEFAULT_NEG_QUESTIONS,
                    help=f"안전선 (b) 부정 합 감시 문항 (기본 {DEFAULT_NEG_QUESTIONS})")
    ap.add_argument("--out-dir", help="산출물 폴더 (기본: 첫 CSV 옆)")
    ap.add_argument("--label", help="산출물 파일 이름 접미사")
    args = ap.parse_args(argv)

    try:
        arms = parse_arm_args(args.arms)
        questions = load_questions(args.questions)
        targets = load_targets(args.targets) if args.targets else None
        metas = parse_meta_args(args.meta)
    except ValueError as exc:
        print(f"[오류] {exc}", file=sys.stderr)
        return 2

    safe_qids = _split_qids(args.safe_questions)
    neg_qids = _split_qids(args.neg_questions)
    label = args.label or "ab"
    try:
        report = build_report(arms, questions, targets, safe_qids, neg_qids,
                              metas, label=label, baseline=args.baseline)
    except ValueError as exc:
        print(f"[오류] {exc}", file=sys.stderr)
        return 2

    first_csv = next(iter(arms.values()))
    out_dir = Path(args.out_dir) if args.out_dir else first_csv.parent
    stem = f"youth-ab-{_safe_label(label)}"
    md_path = write_markdown(report, out_dir / f"{stem}.md")
    xlsx_path = write_xlsx(report, out_dir / f"{stem}.xlsx")

    decision = report["결정"]
    print(f"청소년 A/B — 기준선 {report['기준선']} · 조 {', '.join(report['지표'])}")
    for name, m in report["지표"].items():
        print(f"  {name}: n={m['행 수']} T={_fmt(m['T'])}%p "
              f"M={_fmt(m['M'])} SD_top={_fmt(m['SD_top'], 2)}")
    for j in report["판정"]:
        print(f"  [{j['조']}] {'통과' if j['자격'] else '탈락'} — {j['사유'] or '사유 없음'}")
    print(f"  선택: {decision['선택'] or '없음'} — {decision['사유']}")
    for w in report["경고"]:
        print(f"  경고: {w}")
    print(f"  산출물: {md_path} · {xlsx_path}")
    print("  주의: 산출물에 실측 수치가 들어 있습니다 — 저장소에 커밋하지 마세요.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

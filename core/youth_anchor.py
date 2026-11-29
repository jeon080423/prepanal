"""청소년판 앵커·방향 진단 (이슈 #16 — 계측 전용).

성인 앵커(지지정당 × 직무/전망 일관성)의 청소년 대응은 두 층이다(설계 §4.5).

(A) 생성 앵커: 없음 — 정치 축을 빼고 프로필 축이 조건 역할을 한다.
(B) 진단 앵커: 방향 규칙 10건(D1~D10) + 개인 수준 규칙 2건(P1·P2).

이 모듈은 (B)만 담당한다. 성인 `core/diagnostics.py`의 앵커와 같은 원칙으로
**응답을 고치거나 버리지 않는다** — 응답자 집단별 비율을 세어 실측 방향과
맞는지만 계측한다. P1·P2는 개인 수준 교차표가 원보고서에 없어 '기대 방향'만
등록하고 판정선에서 제외한다(표시만).

규칙의 비교 대상은 응답 분포 수치가 아니라 **방향(부등호)**이다. 실측 수치는
저장소 밖(`work/prepanel-youth-mode-2026-11-29/youth-package-targets.md`)에만
두고 코드·테스트에는 넣지 않는다 (타겟 누설 가드와 같은 원칙).

비밀값·LLM 호출 없음 — pandas DataFrame 연산만 한다.
"""

from __future__ import annotations

import pandas as pd

# 문항 보기에서 방향 규칙의 대상 보기를 찾는 표식 (실제 보기 문구 일부).
OPTION_MARKER_VERY = "매우"
OPTION_MARKER_NEVER = "한 번도 없음"

# Q4에서 '자주' 경험으로 묶는 보기 표식 (P1). 설문지 원문 표기 그대로.
Q4_MONTHLY_MARKER = "한 달"
Q4_WEEKLY_MARKER = "1주일"

PROFILE_COLUMN_PREFIX = "프로필_"

# 방향 규칙 (D1~D10). pairs는 (클 것, 작을 것) 쌍이다 — 같은 축의 구분끼리만
# 비교한다. 축 이름은 core/youth_persona.py의 축 이름과 같다.
YOUTH_DIRECTION_RULES: tuple[dict, ...] = (
    {"id": "D1", "qid": "Q1", "option": OPTION_MARKER_VERY, "dim": "학업성적",
     "pairs": (("상", "중"), ("중", "하")), "expect": "상 > 중 > 하"},
    {"id": "D2", "qid": "Q1", "option": OPTION_MARKER_VERY, "dim": "경제수준",
     "pairs": (("상", "중"), ("중", "하")), "expect": "상 > 중 > 하"},
    {"id": "D3", "qid": "Q1", "option": OPTION_MARKER_VERY, "dim": "가족유형",
     "pairs": (("양부모", "한부모"),), "expect": "양부모 > 한부모"},
    {"id": "D4", "qid": "Q1", "option": OPTION_MARKER_VERY, "dim": "학교급",
     "pairs": (("초등학교", "중학교"), ("중학교", "고등학교")),
     "expect": "초 > 중 > 고"},
    {"id": "D5", "qid": "Q2", "option": OPTION_MARKER_VERY, "dim": "학교급",
     "pairs": (("초등학교", "중학교"), ("중학교", "고등학교")),
     "expect": "초 > 중 > 고"},
    {"id": "D6", "qid": "Q3", "option": OPTION_MARKER_VERY, "dim": "학교급",
     "pairs": (("초등학교", "중학교"), ("중학교", "고등학교")),
     "expect": "초 > 중 > 고"},
    {"id": "D7", "qid": "Q4", "option": OPTION_MARKER_NEVER, "dim": "학교급",
     "pairs": (("고등학교", "초등학교"), ("초등학교", "중학교")),
     "expect": "고 > 초 > 중"},
    {"id": "D8", "qid": "Q4", "option": OPTION_MARKER_NEVER, "dim": "경제수준",
     "pairs": (("상", "중"), ("중", "하")), "expect": "상 > 중 > 하"},
    # Q5는 단조가 아니다 — 초·고가 높고 중이 낮다. 두 쌍으로만 판정한다.
    {"id": "D9", "qid": "Q5", "option": OPTION_MARKER_VERY, "dim": "학교급",
     "pairs": (("초등학교", "중학교"), ("고등학교", "중학교")),
     "expect": "초 > 중, 고 > 중"},
    {"id": "D10", "qid": "Q4", "option": OPTION_MARKER_NEVER,
     "dim": "고교유형",
     "pairs": (("특성화계고", "일반계고"),), "expect": "일반계고 < 특성화계고"},
)

P1_LABEL = ("개인 수준: Q4 '한 달 1-2회 이상' 응답자의 Q1 '매우' 비율이 "
            "Q4 '한 번도 없음' 응답자보다 낮다")
P2_LABEL = ("개인 수준: Q1 '매우'와 Q2 '매우'가 같은 사람에서 함께 나타나는 "
            "비율이 독립 기대보다 높다")
MEASURE_ONLY = "계측만 — 판정선 제외"


def _is_missing(value) -> bool:
    if value is None:
        return True
    try:
        if pd.isna(value):
            return True
    except (TypeError, ValueError):
        pass
    return str(value).strip() in ("", "nan", "None", "NaN")


def _questions_by_id(questions) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for q in (questions or []):
        if isinstance(q, dict) and q.get("id"):
            out[str(q["id"])] = q
    return out


def resolve_option(question: dict, marker: str) -> str | None:
    """문항 보기 중 marker를 포함하는 보기 문구를 찾는다 (없으면 None).

    보기 문구를 코드에 복사하지 않고 설문지 원문에서 해석한다 — 보기 표기가
    바뀌어도 규칙이 엉뚱한 보기를 세지 않게(확인 불가로 남게) 하기 위함이다.
    """
    options = [str(o) for o in (question.get("options") or [])]
    for opt in options:
        if opt.strip() == marker:
            return opt
    hits = [opt for opt in options if marker in opt]
    return hits[-1] if hits else None


def _resolve_rules(questions) -> list[dict]:
    """문항 목록에서 실제 보기 문구까지 해석한 규칙 목록 (해석 실패는 뺀다)."""
    by_id = _questions_by_id(questions)
    resolved: list[dict] = []
    for rule in YOUTH_DIRECTION_RULES:
        q = by_id.get(rule["qid"])
        if not q:
            continue
        option = resolve_option(q, rule["option"])
        if not option:
            continue
        resolved.append({**rule, "option_text": option})
    return resolved


def _group_share(df: pd.DataFrame, qid: str, option: str, dim: str,
                 group: str) -> tuple[float | None, int]:
    """집단 안에서 option 응답 비율(%)과 응답 표본 수. 표본 0이면 (None, 0)."""
    col = f"{PROFILE_COLUMN_PREFIX}{dim}"
    if df is None or df.empty or col not in df.columns or qid not in df.columns:
        return None, 0
    subset = df[df[col].astype(str) == str(group)]
    if subset.empty:
        return None, 0
    answers = subset[qid]
    answered = answers[[not _is_missing(v) for v in answers]]
    if answered.empty:
        return None, 0
    share = float((answered.astype(str) == str(option)).mean() * 100.0)
    return share, int(len(answered))


def _is_true_rule(df, rule) -> dict:
    """방향 규칙 1건 판정 — 축별 관측값과 일치 여부."""
    observed: dict[str, dict] = {}
    n_needed = 0
    for pair in rule["pairs"]:
        for group in pair:
            if group in observed:
                continue
            share, n = _group_share(df, rule["qid"], rule["option_text"],
                                    rule["dim"], group)
            observed[group] = {"비율": share, "표본": n}
            n_needed += 1
    out = {
        "id": rule["id"],
        "라벨": f"{rule['qid']} '{rule['option_text']}' {rule['expect']}",
        "문항": rule["qid"],
        "보기": rule["option_text"],
        "축": rule["dim"],
        "기대": rule["expect"],
        "관측": observed,
        "일치": None,
        "상태": "확인 불가",
    }
    if any(v["비율"] is None for v in observed.values()):
        # 비교할 구분이 표본에 없으면(예: 조손 0명) 판정하지 않는다.
        return out
    ok = all(observed[hi]["비율"] > observed[lo]["비율"]
             for hi, lo in rule["pairs"])
    out["일치"] = bool(ok)
    out["상태"] = "판정"
    return out


def _personal_q1_very(df: pd.DataFrame) -> tuple[str | None, int]:
    """Q1의 '매우' 보기 문구를 df/문항에서 해석한다 — questions 없이도 쓴다."""
    if df is None or df.empty or "Q1" not in df.columns:
        return None, 0
    answers = df["Q1"]
    answered = [str(v) for v in answers if not _is_missing(v)]
    if not answered:
        return None, 0
    counts: dict[str, int] = {}
    for value in answered:
        counts[value] = counts.get(value, 0) + 1
    candidates = [v for v in counts if OPTION_MARKER_VERY in v]
    if not candidates:
        return None, 0
    return max(candidates, key=lambda v: counts[v]), len(answered)


def _personal_p1(df: pd.DataFrame, option: str | None) -> dict:
    """P1 — Q4 경험 빈도 집단별 Q1 '매우' 비율 (방향만 계측)."""
    out = {"라벨": P1_LABEL, "상태": MEASURE_ONLY, "기대": "한 달 1-2회 이상 < 한 번도 없음",
           "관측": {}, "일치": None}
    if df is None or df.empty or option is None:
        out["상태"] = "확인 불가"
        return out
    if "Q4" not in df.columns or "Q1" not in df.columns:
        out["상태"] = "확인 불가"
        return out
    often = df["Q4"].astype(str).map(
        lambda v: Q4_MONTHLY_MARKER in v or Q4_WEEKLY_MARKER in v)
    never = df["Q4"].astype(str).map(lambda v: OPTION_MARKER_NEVER in v)
    for label, mask in (("한 달 1-2회 이상", often), ("한 번도 없음", never)):
        subset = df[mask]
        answered = subset["Q1"][[not _is_missing(v) for v in subset["Q1"]]]
        share = (float((answered.astype(str) == option).mean() * 100.0)
                 if len(answered) else None)
        out["관측"][label] = {"비율": share, "표본": int(len(answered))}
    hi = out["관측"]["한 달 1-2회 이상"]["비율"]
    lo = out["관측"]["한 번도 없음"]["비율"]
    if hi is not None and lo is not None:
        out["일치"] = bool(hi < lo)
    return out


def _personal_p2(df: pd.DataFrame) -> dict:
    """P2 — Q1·Q2 '매우' 동시 응답률 vs 독립 기대 (방향만 계측)."""
    out = {"라벨": P2_LABEL, "상태": MEASURE_ONLY,
           "기대": "동시 비율 > 독립 기대", "관측": None, "일치": None}
    if df is None or df.empty or "Q1" not in df.columns or "Q2" not in df.columns:
        out["상태"] = "확인 불가"
        return out
    very1 = df["Q1"].astype(str).map(lambda v: OPTION_MARKER_VERY in v)
    very2 = df["Q2"].astype(str).map(lambda v: OPTION_MARKER_VERY in v)
    answered = (~df["Q1"].map(_is_missing)) & (~df["Q2"].map(_is_missing))
    if not answered.any():
        out["상태"] = "확인 불가"
        return out
    both = float((very1 & very2 & answered).sum()) / float(answered.sum())
    p1 = float((very1 & answered).sum()) / float(answered.sum())
    p2 = float((very2 & answered).sum()) / float(answered.sum())
    expected = p1 * p2
    out["관측"] = {"동시 비율": both * 100.0, "독립 기대": expected * 100.0}
    out["일치"] = bool(both > expected)
    return out


def youth_direction_report(df: pd.DataFrame, questions) -> dict | None:
    """청소년 방향 진단 리포트 (계측 전용 — 응답을 고치지 않는다).

    Args:
        df: 생성 결과 DataFrame (프로필_* 컬럼 + 문항 컬럼).
        questions: 설문 문항 목록 (보기 문구를 여기서 해석한다).

    Returns:
        규칙을 하나도 해석할 수 없으면(청소년 5문항이 아님) None.
        아니면 다음 dict:
          {"n", "규칙": [...], "판정 수", "일치 수", "일치율", "P1", "P2"}
        규칙별 "일치"는 True/False, 판정 불가면 None(상태 "확인 불가").
    """
    rules = _resolve_rules(questions)
    if not rules:
        return None
    rows = [_is_true_rule(df, rule) for rule in rules]
    judged = [r for r in rows if r["일치"] is not None]
    matched = [r for r in judged if r["일치"]]
    option, _n = _personal_q1_very(df)
    return {
        "n": int(len(df)) if df is not None else 0,
        "규칙": rows,
        "판정 수": len(judged),
        "일치 수": len(matched),
        "일치율": (len(matched) / len(judged) * 100.0) if judged else None,
        "P1": _personal_p1(df, option),
        "P2": _personal_p2(df),
    }


def format_youth_direction(report: dict | None) -> str:
    """5단계 캡션용 한 줄 요약. 판정 불가·리포트 없음도 문구로 남긴다."""
    if not report:
        return "청소년 방향 진단: 대상 문항이 없어 계산하지 않았습니다."
    if not report.get("판정 수"):
        return ("청소년 방향 진단: 방향 규칙을 판정할 표본이 없습니다 "
                "(프로필 축·문항 컬럼을 확인하세요).")
    rate = report.get("일치율")
    rate_text = f"{rate:.1f}%" if rate is not None else "—"
    return (f"청소년 방향 진단: 방향 규칙 {report['일치 수']}/{report['판정 수']} "
            f"일치 ({rate_text}) — 계측 전용, 판정 기준 아님")

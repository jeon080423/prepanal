"""유보 비율 정규화(부동층 비례 배분) — 10차 캘리브레이션 (피주임, 이슈 #72).

## 왜 필요한가

9차는 문항별 유보 목표를 **응답자별 확률 상한**으로 걸었다. 목표 추출과 배선은
정상이었지만 결과가 나빠졌다. 유보 확률을 누르면 초과분이 **그 응답자의 실질
보기 비율**대로 재배분되는데, 유보가 많은 저관여 응답자일수록 LLM 안에서
의견이 중도적이기 때문이다(684 Q3 낮음: 내란 50.4 vs 아니다 45.1). 유보를
20%→4%로 깎자 '아니다'가 실측보다 크게 부풀었다.

반면 모델의 **의견 비율**은 정확했다(Q3 64:36 vs 실제 65:35, Q4 61:39 vs
60:40). 틀린 것은 유보 수준 하나뿐이다. 그러므로 필요한 보정은
"유보 비율만 목표로 낮추고 의견 비율은 그대로 두는 것"이다.

## 방법

생성이 끝난 뒤(집계 단계) 문항별로:

1. 실현 유보 비중이 목표보다 크면, 초과분 `m`명을 유보 응답자 중에서
   **균등 간격(stride)** 으로 고른다 — 로스터 순서에 치우치지 않고 결정론적이다.
2. 고른 응답자의 답을 실질 보기로 재배정한다. 배정 수량은 그 문항의 **집계
   실질 응답 비율**을 최대잔여법으로 나눠 정하고, 배정 순서는 고정 배수
   순열로 섞는다. 그래서 문항의 의견 비율이 보존된다.
3. 실현 유보가 목표 이하이면 **아무것도 하지 않는다**. 유보를 새로 만들지
   않는다(없는 의견을 지어내지 않기 위함).

## 원칙

- 순수 함수. 입력 rows를 수정하지 않고 새 리스트를 돌려준다. 난수를 쓰지
  않는다(재현 가능 — 재개·재실행에서 같은 결과).
- 목표가 없는 문항, 유보/실질 보기가 없는 문항은 건드리지 않는다.
- 바꾼 내용을 전부 계측으로 남긴다(배분 전→후 유보율, 이동 건수, 재배정 분포).
  이 처리는 개별 응답 행의 답을 바꾸므로 5단계·방법론_안내에 고지한다.
"""

from __future__ import annotations

from .question_types import get_question_type
from .reserve_cap import is_composite_label, is_reserve_option

# 배분을 적용할 최소 격차(비중). 0.5%p 안쪽 차이는 건드리지 않는다
# (표본 변동으로 보이는 차이를 굳이 응답 재배정으로 메우지 않기 위함).
ALLOC_MIN_GAP = 0.005

# 배정 순서를 섞는 고정 승수(결정론적 순열). 난수를 쓰지 않기 위한 값.
_ORDER_MULTIPLIER = 2654435761
_ORDER_MODULUS = 1000003


def reserve_options_of(q: dict) -> tuple[list[str], list[str]]:
    """문항 → (유보 대상 보기, 실질 보기). 순서는 보기 원문 순서."""
    if not isinstance(q, dict):
        return [], []
    qtype = get_question_type(str(q.get("type") or "single"))
    try:
        opts = list(qtype.options_for(q))
    except Exception:
        return [], []
    reserve = [o for o in opts
               if is_reserve_option(o) or is_composite_label(o)]
    if not reserve or len(reserve) == len(opts):
        return [], []
    reserve_set = set(reserve)
    substantive = [o for o in opts if o not in reserve_set]
    return reserve, substantive


def _largest_remainder(counts: list[int], total: int) -> list[int]:
    """최대잔여법: 비율 counts로 total개를 나눈 정수 배정(합 == total)."""
    base = sum(counts)
    if base <= 0 or total <= 0:
        return [0 for _ in counts]
    quota = [total * c / base for c in counts]
    floors = [int(q) for q in quota]
    rest = total - sum(floors)
    order = sorted(range(len(counts)),
                   key=lambda i: (-(quota[i] - floors[i]), i))
    for i in order[:max(0, rest)]:
        floors[i] += 1
    return floors


def _fair_sequence(groups: list[list[str]]) -> list[str]:
    """여러 묶음을 번갈아 이어 붙인 순서(같은 보기가 몰리지 않게)."""
    out: list[str] = []
    idx = [0] * len(groups)
    remaining = True
    while remaining:
        remaining = False
        for i, group in enumerate(groups):
            if idx[i] < len(group):
                out.append(group[idx[i]])
                idx[i] += 1
                remaining = True
    return out


def allocate_reserve(rows: list[dict], questions: list[dict] | None,
                     targets: dict[str, float] | None,
                     min_gap: float = ALLOC_MIN_GAP
                     ) -> tuple[list[dict], dict]:
    """문항별 유보 비중을 목표로 정규화한다(초과분만 배분).

    Args:
        rows: 응답 행 목록(문항 id를 키로 답을 담은 dict).
        questions: 문항 목록.
        targets: {문항 id: 유보 비중 목표(0~1)}.
        min_gap: 이 값보다 작은 격차는 건드리지 않는다(비중 기준).

    Returns:
        (new_rows, info)
        new_rows: 재배정을 반영한 새 행 목록(입력은 수정하지 않는다).
        info: {"적용": bool, "문항": {qid: {...계측...}}, "이동 합계": int,
               "사유": str}
              문항 계측 = {목표, 배분 전, 배분 후, 이동 건수, 재배정 분포}
    """
    info: dict = {"적용": False, "문항": {}, "이동 합계": 0, "사유": ""}
    if not rows or not targets:
        info["사유"] = "대상 없음"
        return [dict(r) for r in (rows or [])], info

    out = [dict(r) for r in rows]
    n = len(out)
    by_id = {str(q.get("id")): q for q in (questions or [])
             if isinstance(q, dict)}
    moved_any = 0
    for qid, target in targets.items():
        q = by_id.get(str(qid))
        if q is None:
            continue
        try:
            goal = float(target)
        except (TypeError, ValueError):
            continue
        if not (0.0 < goal < 1.0):
            continue
        reserve, substantive = reserve_options_of(q)
        if not reserve or not substantive:
            continue
        reserve_set = set(reserve)
        answers = [str(out[i].get(qid, "") or "").strip() for i in range(n)]
        answered = [i for i in range(n) if answers[i]]
        if not answered:
            continue
        reserve_idx = [i for i in answered if answers[i] in reserve_set]
        before = len(reserve_idx) / len(answered)
        gap = before - goal
        if gap <= float(min_gap):
            info["문항"][qid] = {"목표": round(goal * 100, 1),
                                 "배분 전": round(before * 100, 1),
                                 "배분 후": round(before * 100, 1),
                                 "이동 건수": 0,
                                 "사유": "목표 이하 — 배분 없음"}
            continue
        want = int(round(len(answered) * goal))
        dropped = int(round(len(answered) * before)) - want
        move = max(0, min(dropped, len(reserve_idx)))
        if move <= 0:
            continue

        # 1) 옮길 응답자: 유보 응답자 목록에서 균등 간격으로 고른다(결정론).
        step = len(reserve_idx) / move
        picked = []
        seen: set[int] = set()
        for j in range(move):
            pos = min(len(reserve_idx) - 1, int(j * step))
            while pos in seen and pos + 1 < len(reserve_idx):
                pos += 1
            if pos in seen:
                break
            seen.add(pos)
            picked.append(reserve_idx[pos])
        if not picked:
            continue

        # 2) 배정 수량: 집계 실질 응답 비율을 최대잔여법으로 나눈다.
        counts = []
        for opt in substantive:
            counts.append(sum(1 for i in answered if answers[i] == opt))
        shares = _largest_remainder(counts, len(picked))
        groups = [[opt] * cnt for opt, cnt in zip(substantive, shares) if cnt]
        seq = _fair_sequence(groups)
        if not seq:
            continue

        # 3) 배정 순서: 고정 승수 순열로 섞는다(로스터 순서와 무관하게).
        ordered = sorted(picked,
                         key=lambda i: (i * _ORDER_MULTIPLIER) % _ORDER_MODULUS)
        assigned: dict[str, int] = {}
        for i, opt in zip(ordered, seq):
            out[i][qid] = opt
            assigned[opt] = assigned.get(opt, 0) + 1
        after_idx = [i for i in answered if out[i].get(qid) in reserve_set]
        moved_any += len(ordered)
        info["문항"][qid] = {
            "목표": round(goal * 100, 1),
            "배분 전": round(before * 100, 1),
            "배분 후": round(len(after_idx) / len(answered) * 100, 1),
            "이동 건수": len(ordered),
            "재배정": {k: v for k, v in assigned.items()},
        }
    info["적용"] = moved_any > 0
    info["이동 합계"] = moved_any
    if not info["적용"] and not info["사유"]:
        info["사유"] = "목표 대비 초과 없음"
    return out, info


def format_reserve_alloc(info: dict | None) -> str:
    """배분 계측 → 5단계 표시용 한 줄 (표시 전용 순수 함수).

    예: "문항 4개 · 이동 79건 · Q1 15.0→7.0 · Q3 20.0→9.0 (%)"
    """
    info = info or {}
    if not info.get("적용"):
        return f"미적용({info.get('사유') or '대상 없음'})"
    parts = []
    for qid, row in (info.get("문항") or {}).items():
        if not row.get("이동 건수"):
            continue
        parts.append(f"{qid} {row.get('배분 전')}→{row.get('배분 후')}")
    text = (f"문항 {len(parts)}개 · 이동 {int(info.get('이동 합계') or 0)}건")
    if parts:
        text += " · " + " · ".join(parts) + " (%)"
    return text

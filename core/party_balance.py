"""정당 지지 분포의 군소정당 과대 보정 (4차 릴리스 ①-A — 피주임).

683 C3수정 Q2(정당 지지)의 절대편차 합 25.0(=TVD 12.5)은 세 덩어리였다:
    · 군소정당 과대 8.0%p (조국혁신 7.3 vs 3, 진보당 3.0 vs 1, 이외 정당 2.7 vs 1)
    · 무당 부족 7.3%p (20.7% vs 28%)
    · 주요 정당 9.0%p (민주·국힘 순부는 -0.4%p로 작다)
군소 과대와 무당 부족이 거의 1:1이라는 것은, 모델이 "무당으로 갈 질량"을
군소정당에 나눠주고 있다는 뜻이다. 이 모듈은 그 질량을 무당으로 되돌린다.

설계 원칙 (설계 문서 §1.2)
1. **정당 지지 문항에서만** 동작한다(문항 역할 판정). 다른 문항·다른 축은
   건드리지 않는다.
2. 상한은 **셀(정치 관심도 × 정치 성향, 9셀) 단위 비중**으로 건다. 개인
   단위로 걸면 "조국혁신을 확신하는 응답자"의 확률까지 10%로 깎여 실제
   군소 지지가 소멸한다. 셀 집계에서 초과분만 압축하고, 개인은 자기 군소
   확률을 **같은 비율로** 축소한다(비율 보존).
3. 초과분은 **무당·유보 보기로만** 보낸다. 민주·국힘으로 보내면 오히려
   집계 TVD가 커진다(설계 문서 §1.3 대조군).
4. 상한값은 683 실측(7%)이 아니라 구조 가정값 **0.10**으로 고정한다
   ("군소정당 합계는 통상 한 자릿수"). 683에는 그대로 1회 적용하고 조정은
   684·685에서만 한다 — 벤치마크 수치에 맞춘 튜닝은 과적합이다.

계측과 순수성
- `compress_minor_share()`는 순수 함수(입력 불변·질량 보존·난수 없음)다.
  `reserve_cap.py`와 같은 패턴.
- 셀 누적은 `PartyBalanceTracker`가 **온라인**으로 한다(현재 응답자까지의
  셀 누적 군소 비중이 cap을 넘으면 그 응답자 몫을 압축). 단일 패스·결정적.
- 배선은 `strategies._apply_party_balance()` — 유보 상한
  (`_apply_cap_for_respondent`) **다음**에 부른다.

알려진 한계
- 체크포인트 재개 시 완료 배치를 재생성하는 경로에서 그 배치가 셀 누적에
  더해진다(패널의 1배치=5명). 누적은 상한을 계속 강제하므로 방향은
  유지되지만, 재개가 잦은 실행에서는 셀 누적이 완만히 앞선다.
- 셀 순서 의존: 압축은 온라인이라 응답자 순서(seed로 결정)에 따라 개인
  값은 달라질 수 있다. 셀 집계와 분포 수준의 결과는 같다.
"""

from __future__ import annotations

from .reserve_cap import (NONOPINION_SUBSTANTIVE_MARKERS,
                          PURE_RESERVE_MARKERS)

# ---------------------------------------------------------------------------
# 상수 (구조 가정값 — 벤치마크 수치가 아니다)
# ---------------------------------------------------------------------------
# 셀 안의 군소정당 합계 비중 상한.
MINOR_PARTY_CAP = 0.10

# 관심도·성향 정보가 없는 응답자(수동 페르소나 프로젝트)도 같은 값을 쓴다.
DEFAULT_MINOR_PARTY_CAP = MINOR_PARTY_CAP

# 부동소수점 비교 허용 오차 (확률 1 기준).
EPS = 1e-12

# 주요 정당 마커 — 이 보기는 군소정당 상한 대상이 아니다.
# (정당명은 조사 시점에 따라 바뀌므로 큰 틀의 이름만 둔다. 새 정당이
#  주요 정당이 되면 여기 한 줄 추가한다.)
MAJOR_PARTY_MARKERS = (
    "더불어민주당",
    "국민의힘",
    "새누리당",
    "자유한국당",
    "미래통합당",
    "한나라당",
)

# 부분 문자열로 잡으면 '열린민주당' 같은 군소정당까지 주요 정당이 되므로,
# 짧은 이름은 보기 전체가 정확히 일치할 때만 주요 정당으로 본다.
MAJOR_PARTY_EXACT = (
    "민주당",
    "국민의 힘",
)

# 정당 지지 문항 판정 — 보기 문자열이 아니라 **문항**을 본다.
PARTY_QUESTION_TEXT_MARKERS = (
    "지지하는 정당",
    "지지 정당",
    "지지정당",
    "정당을 지지",
    "어느 정당",
    "정당 지지",
    "정당은 어디",
    "정당을 선택",
)

PARTY_QUESTION_ID_MARKERS = ("party",)


# ---------------------------------------------------------------------------
# 문항·보기 판정
# ---------------------------------------------------------------------------
def is_party_question(q: dict | None) -> bool:
    """정당 지지 문항인가 (문항 역할 판정).

    문항 id의 `party` 또는 문항 텍스트의 지지-정당 표현으로 판정한다.
    "여당 후보가 많이 당선돼야" 같은 선거·견제 문항은 False다(그 문항의
    유보는 순수 유보이며, 복합 라벨 상한 대상이 아니다).
    """
    if not isinstance(q, dict):
        return False
    qid = str(q.get("id") or "").lower()
    if any(k in qid for k in PARTY_QUESTION_ID_MARKERS):
        return True
    text = str(q.get("text") or "")
    return any(k in text for k in PARTY_QUESTION_TEXT_MARKERS)


def _compact(text) -> str:
    """비교용 압축 — 공백 제거('국민의 힘' == '국민의힘')."""
    return str(text or "").replace(" ", "")


def is_major_party_option(option) -> bool:
    """주요 정당 보기인가 (군소 판정의 여집합 기준)."""
    compact = _compact(option)
    if not compact:
        return False
    if any(_compact(m) in compact for m in MAJOR_PARTY_MARKERS):
        return True
    return compact in {_compact(m) for m in MAJOR_PARTY_EXACT}


def is_none_option(option) -> bool:
    """무당·유보 보기인가 ('지지하는 정당 없다 / 잘 모르겠다' 등).

    reserve_cap의 두 계층(순수 유보·실질 비의견)을 모두 무당 보기로 본다 —
    정당 지지 문항에서 이 보기들은 "지지 정당 없음"이라는 같은 응답 범주다.
    """
    text = str(option or "")
    if any(m in text for m in NONOPINION_SUBSTANTIVE_MARKERS):
        return True
    return any(m in text for m in PURE_RESERVE_MARKERS)


def party_question_parts(options: list[str] | None) -> dict:
    """정당 문항 보기를 무당 / 주요 / 군소 / 그 외로 나눈다.

    Returns: {"none": [...], "major": [...], "minor": [...], "other": [...]}
    """
    parts = {"none": [], "major": [], "minor": [], "other": []}
    for o in (options or []):
        if is_none_option(o):
            parts["none"].append(o)
        elif is_major_party_option(o):
            parts["major"].append(o)
        else:
            parts["minor"].append(o)
    return parts


# ---------------------------------------------------------------------------
# 재배분 도우미
# ---------------------------------------------------------------------------
def _distribute(result: dict, targets: list[str], mass: float,
                snapshot: dict) -> None:
    """mass를 targets에 **원래 확률 비율**로 더한다 (모두 0이면 균등)."""
    if not targets or mass <= 0:
        return
    base = sum(snapshot.get(o, 0.0) for o in targets)
    if base <= 0:
        each = mass / len(targets)
        for o in targets:
            result[o] = snapshot.get(o, 0.0) + each
        return
    for o in targets:
        result[o] = snapshot.get(o, 0.0) + mass * (snapshot.get(o, 0.0) / base)


# ---------------------------------------------------------------------------
# 순수 함수 — 한 응답자 분포의 군소 비중 압축
# ---------------------------------------------------------------------------
def compress_minor_share(
    probs: dict[str, float],
    options: list[str],
    cap: float = MINOR_PARTY_CAP,
) -> tuple[dict[str, float], dict]:
    """한 응답자 분포의 군소정당 비중을 cap까지 압축하고 초과분을 무당으로 보낸다.

    Args:
        probs:   {보기: 확률}. 0~1 범위가 아니어도 된다(정규화 전 허용).
        options: 정당 문항의 보기 목록(순서 보존).
        cap:     군소정당 합계 **비중** 상한 (0~1).

    Returns:
        (new_probs, info). new_probs는 options를 모두 키로 갖는 새 dict다.
        무당 보기가 없거나(`no_none_option`), 군소 보기가 없거나
        (`no_minor_option`), 이미 상한 이하이면(`under_cap`) 입력을 그대로
        복사한다.

    질량은 보존된다(입력 합 == 출력 합). 군소 보기끼리는 원래 비율을
    유지하며 줄고, 초과분은 무당 보기의 원래 비율대로 더해진다.
    """
    result = {o: max(0.0, float(probs.get(o, 0) or 0)) for o in options}
    parts = party_question_parts(options)
    minor, none = parts["minor"], parts["none"]
    info = {
        "capped": False,
        "cap": float(cap),
        "reason": "",
        "total": 0.0,
        "minor_before": 0.0,
        "minor_after": 0.0,
        "minor_share_before": 0.0,
        "minor_share_after": 0.0,
        "moved": 0.0,
        "none_options": list(none),
        "minor_options": list(minor),
    }

    total = sum(result.values())
    minor_before = sum(result[o] for o in minor)
    share_before = (minor_before / total) if total > 0 else 0.0
    info["total"] = total
    info["minor_before"] = minor_before
    info["minor_after"] = minor_before
    info["minor_share_before"] = share_before
    info["minor_share_after"] = share_before

    if not minor:
        info["reason"] = "no_minor_option"
        return result, info
    if not none:
        info["reason"] = "no_none_option"
        return result, info
    if total <= 0:
        info["reason"] = "empty_distribution"
        return result, info
    if share_before <= float(cap) + EPS:
        info["reason"] = "under_cap"
        return result, info

    snapshot = dict(result)
    target = float(cap) * total
    excess = minor_before - target
    scale = target / minor_before
    for o in minor:
        result[o] = snapshot[o] * scale
    _distribute(result, none, excess, snapshot)

    info["capped"] = True
    info["reason"] = "capped"
    info["moved"] = excess
    info["minor_after"] = sum(result[o] for o in minor)
    info["minor_share_after"] = (info["minor_after"] / total) if total > 0 else 0.0
    return result, info


# ---------------------------------------------------------------------------
# 셀 누적 트래커 (온라인)
# ---------------------------------------------------------------------------
class PartyBalanceTracker:
    """한 정당 문항의 셀별 군소 비중을 누적하며 응답자별 상한을 적용한다.

    Args:
        options: 정당 문항 보기 목록
        cap:     셀 내 군소정당 합계 비중 상한 (기본 MINOR_PARTY_CAP)

    apply(probs, cell)는 그 응답자 분포를 돌려주고, 셀 누적(지금까지의
    응답자 + 이번 응답자)의 군소 비중이 cap을 넘으면 **이번 응답자 몫만**
    비율 보존으로 축소해 초과분을 무당으로 옮긴다. 지나간 응답자는 고치지
    않는다(온라인 단일 패스).
    """

    def __init__(self, options: list[str] | None = None,
                 cap: float = MINOR_PARTY_CAP) -> None:
        self.options = list(options or [])
        self.cap = float(cap)
        self.parts = party_question_parts(self.options)
        self.cells: dict = {}
        self.cell_stats: dict = {}
        self.total = 0        # 검토한 응답자 수
        self.capped = 0       # 상한이 걸린 응답자 수
        self.compressed = 0.0  # 군소에서 깎은 질량 합
        self.moved = 0.0      # 무당으로 옮긴 질량 합

    # -- 적용 -------------------------------------------------------------
    def apply(self, probs: dict[str, float],
              cell=None) -> tuple[dict[str, float], dict]:
        result = {o: max(0.0, float(probs.get(o, 0) or 0))
                  for o in self.options}
        minor, none = self.parts["minor"], self.parts["none"]
        total_new = sum(result.values())
        minor_new = sum(result[o] for o in minor)
        info = {
            "applied": False,
            "capped": False,
            "cell": cell,
            "cap": self.cap,
            "reason": "",
            "total": total_new,
            "minor_before": minor_new,
            "minor_after": minor_new,
            "minor_share_before": (minor_new / total_new) if total_new > 0 else 0.0,
            "minor_share_after": (minor_new / total_new) if total_new > 0 else 0.0,
            "cell_minor_share_before": 0.0,
            "cell_minor_share_after": 0.0,
            "moved": 0.0,
        }
        self.total += 1

        if not minor:
            info["reason"] = "no_minor_option"
            self._accumulate(cell, result, info)
            return result, info
        if not none:
            info["reason"] = "no_none_option"
            self._accumulate(cell, result, info)
            return result, info
        if total_new <= 0:
            info["reason"] = "empty_distribution"
            return result, info

        tally = self.cells.setdefault(
            cell, {o: 0.0 for o in self.options})
        before_mass = sum(tally[o] for o in minor)
        cell_total = sum(tally.values()) + total_new
        cell_share_before = ((before_mass + minor_new) / cell_total
                             if cell_total > 0 else 0.0)
        info["applied"] = True
        info["cell_minor_share_before"] = cell_share_before

        excess = (before_mass + minor_new) - self.cap * cell_total
        if excess <= EPS or minor_new <= 0:
            info["reason"] = "under_cap"
        else:
            cut = min(excess, minor_new)
            snapshot = dict(result)
            scale = (minor_new - cut) / minor_new
            for o in minor:
                result[o] = snapshot[o] * scale
            _distribute(result, none, cut, snapshot)
            info["capped"] = True
            info["reason"] = "capped"
            info["moved"] = cut
            info["minor_after"] = minor_new - cut
            info["minor_share_after"] = (info["minor_after"] / total_new
                                         if total_new > 0 else 0.0)
            self.capped += 1
            self.compressed += cut
            self.moved += cut

        self._accumulate(cell, result, info)
        return result, info

    def _accumulate(self, cell, result: dict, info: dict) -> None:
        tally = self.cells.setdefault(cell, {o: 0.0 for o in self.options})
        for o in self.options:
            tally[o] = tally.get(o, 0.0) + result[o]
        cell_sum = sum(tally.values())
        minor = sum(tally[o] for o in self.parts["minor"])
        info["cell_minor_share_after"] = (minor / cell_sum) if cell_sum > 0 else 0.0
        stats = self.cell_stats.setdefault(
            cell, {"n": 0, "before": 0.0, "after": 0.0})
        stats["n"] += 1
        if info.get("applied"):
            stats["before"] = info["cell_minor_share_before"]
        stats["after"] = info["cell_minor_share_after"]

    # -- 계측 -------------------------------------------------------------
    def summary(self) -> dict:
        cells = {}
        for cell, st in self.cell_stats.items():
            key = "전체(셀 없음)" if cell is None else "×".join(str(c) for c in cell)
            cells[key] = {"n": int(st["n"]),
                          "before": round(float(st["before"]), 6),
                          "after": round(float(st["after"]), 6)}
        return {
            "군소 상한 적용 건수": self.capped,
            "검토 건수": self.total,
            "압축 질량": round(self.compressed, 6),
            "무당 이동 질량": round(self.moved, 6),
            "셀별 군소 비중(전/후)": cells,
        }


def summarize_party_balance(source) -> dict:
    """트래커(또는 {qid: 트래커}) → `gen_estimation`에 넣을 요약 dict.

    여러 문항의 트래커를 합칠 때 셀별 값은 n 가중 평균으로 합친다.
    """
    if isinstance(source, dict):
        trackers = [t for t in source.values() if t is not None]
    elif source is None:
        trackers = []
    else:
        trackers = [source]

    capped = sum(int(getattr(t, "capped", 0)) for t in trackers)
    total = sum(int(getattr(t, "total", 0)) for t in trackers)
    compressed = sum(float(getattr(t, "compressed", 0.0)) for t in trackers)
    moved = sum(float(getattr(t, "moved", 0.0)) for t in trackers)

    cells: dict[str, dict] = {}
    for t in trackers:
        for name, st in t.summary()["셀별 군소 비중(전/후)"].items():
            agg = cells.setdefault(name, {"n": 0, "_b": 0.0, "_a": 0.0})
            n = int(st["n"])
            agg["n"] += n
            agg["_b"] += float(st["before"]) * n
            agg["_a"] += float(st["after"]) * n
    for agg in cells.values():
        n = agg.pop("n") or 1
        b = agg.pop("_b", 0.0)
        a = agg.pop("_a", 0.0)
        agg["before"] = round(b / n, 6)
        agg["after"] = round(a / n, 6)
        agg["n"] = n

    return {
        "군소 상한 적용 건수": capped,
        "검토 건수": total,
        "압축 질량": round(compressed, 6),
        "무당 이동 질량": round(moved, 6),
        "셀별 군소 비중(전/후)": cells,
    }


def format_party_balance(summary: dict | None) -> str:
    """5단계 표시용 한 줄 (표시 전용 순수 함수).

    예: "군소 상한 12건(검토 300건) · 무당 이동 1.234 · 셀 9개".
    Streamlit을 import하지 않으므로 단위 테스트에서 그대로 쓸 수 있다.
    """
    summary = summary or {}

    def _num(key, cast):
        try:
            return cast(summary.get(key) or 0)
        except (TypeError, ValueError):
            return cast(0)

    capped = int(_num("군소 상한 적용 건수", int))
    if capped <= 0:
        return "군소 상한 미발동"
    checked = int(_num("검토 건수", int))
    moved = _num("무당 이동 질량", float)
    cells = summary.get("셀별 군소 비중(전/후)") or {}
    n_cells = len(cells) if isinstance(cells, dict) else 0
    text = f"군소 상한 {capped}건"
    if checked:
        text += f"(검토 {checked}건)"
    text += f" · 무당 이동 {moved:.3f}"
    if n_cells:
        text += f" · 셀 {n_cells}개"
    return text

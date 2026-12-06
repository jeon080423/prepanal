"""거시·주택시장 맥락 스냅샷 빌더 — 4차 릴리스 ④-A (피주임).

680(2026-10-27~29) Q1·Q2의 오차는 개인 조건화 실패가 아니라 **전역 수준 이동**이었다:
    · 집값 '오를 것' 35.0 vs 실제 53 (-18.0%p), '내릴 것' 27.3 vs 14 (+13.3%p)
    · 임대료 '오를 것' 46.3 vs 66 (-19.7%p)
    · 이념·관심도·연령·지역 어느 하위집단을 봐도 31~40%에 뭉쳐 있었다.
모델은 "지금 한국 주택시장이 어떤 국면인가"에 대한 정보 없이 일반적 사전확률을
전 응답자에게 반복 투사한다. 이 모듈은 **확인된 공식 통계만** 담은 월별 스냅샷을
읽어 분포추출 프롬프트에 사실(fact) 블록 한 덩어리로 넣는다.

3계층 구조 (설계 문서 §4.2 ④-A)
1. 수집기 `core/macro_indicators.py` — KOSIS/ECOS 호출·파싱·검증 → 스냅샷 생성.
   **오프라인 CLI·배치 전용**(Streamlit 요청 경로에서 외부 호출 금지: 지연·한도·키
   노출면). 이 모듈과 별도 PR이다.
2. 빌더 `core/macro_context.py`(이 파일) — 스냅샷 JSON → 프롬프트 블록.
   순수 함수·네트워크 없음·결정적·단위 테스트 가능. 키를 직접 읽지 않는다.
3. 스냅샷 `data/macro_context/<YYYY-MM>.json` — 사람이 읽는 확정값
   (출처·기준일·공표월·확인 경로). **커밋 대상**(재현성·오프라인 실행).
   키가 없거나 API가 죽어도 스냅샷만 있으면 ④-A가 작동한다.

설계 원칙 (설계 문서 §4.2 ④-A (5))
1. 값은 공식 발표에서 **확인된 것만** 넣는다. 확인되지 않은 항목은 값을 만들지 않고
   항목 자체를 빼며 `skipped`에 사유를 남긴다(추정·보간·수기 채움 금지).
2. 각 항목은 `period`(관측 시점)와 `published_month`(공표 시점)를 함께 가지며,
   둘 다 `as_of` 이하여야 한다. 즉 **as_of 시점에 실제로 알 수 있었던 값만** 쓴다.
   사후 공표값을 끌어오면 680 재측정에 look-ahead가 섞인다.
3. 조사 기준월 선택: `as_of` ≤ 조사 기준월 중 **최신** 스냅샷. 그 스냅샷이 조사
   기준월보다 3개월 이상 낡으면 블록을 생략한다(낡은 값은 새 값처럼 쓰지 않는다).
4. 성공 항목이 2개 미만이면 블록 전체를 생략한다(부분 블록이 방향을 왜곡한다).
5. **지시문 금지** — 마지막 줄은 고정 문구, 어떤 보기를 고르라고 말하지 않는다.
   상한은 지표 6줄·블록 전체 400자. 초과 시 스냅샷 순서(=우선순위)대로 자른다.
   우선순위: 기준금리 > 전국 주택매매 YoY > 전국 전세 YoY > 서울 아파트 YoY > …
6. 주입 조건: 문항에 주거·부동산·경제·자산 키워드가 2개 이상 + 사용자 토글(기본 ON).
   정치·복지 설문에는 영향이 없다.

호출 (배선은 ①-B #19 머지 후, `strategies` 프롬프트 조립부에서 2줄)
    res = macro_context.build(questions, survey_month="2026-10")
    if res["block"]: prompt = res["block"] + "\\n\\n" + prompt
    # 5단계 표시: st.caption(macro_context.summarize_macro_context(res))

알려진 한계
- 스냅샷은 이 PR에서 사람이 대조해 커밋한 값이다. 자동 수집기(`macro_indicators`)가
  들어오면 같은 스키마로 생성하되 값 검증(기간·공표월·전년동월 존재·단위)은 수집기
  책임이다. 지표 스펙·표 ID 후보는 `data/macro_series.yaml`에 있다.
- 전략 배선·app 표시는 이 PR에 없다(①-B가 `strategies.py`·`services.py`를 수정 중).
  파일 충돌 방지를 위해 배선은 #19 머지 후 후속 커밋으로 붙인다.
- 수집기·키 없이도 동작하도록 설계했으므로, 이 모듈은 "값이 신선한가"만 판단하고
  "값이 맞는가"는 커밋 시점의 대조(스냅샷 `evidence_url`)에 의존한다.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from config import BASE_DIR

# ---------------------------------------------------------------------------
# 상수
# ---------------------------------------------------------------------------

# 스냅샷 위치(저장소 기준 상대 경로). 키·원응답 캐시는 커밋하지 않는다.
SNAPSHOT_DIR = Path("data") / "macro_context"

# 지표 스펙(수집기·사람이 함께 읽는 문서). 빌더는 이 파일을 파싱하지 않는다 —
# 라벨·우선순위는 스냅샷 순서가 단일 출처다(테스트가 둘의 일치를 확인한다).
SPEC_PATH = Path("data") / "macro_series.yaml"

# 수집기 환경변수 **이름** 계약 (비밀값은 여기에 두지 않는다).
MACRO_KEY_ENV = {"kosis": "KOSIS_API_KEY", "ecos": "ECOS_API_KEY"}

# 성공 항목이 이보다 적으면 블록 전체를 생략한다(부분 블록은 방향을 왜곡한다).
MIN_ITEMS = 2

# 상한: 지표 줄 6줄, 블록 전체 400자(헤더·고정 문구 포함).
MAX_LINES = 6
MAX_CHARS = 400

# 스냅샷이 조사 기준월보다 이만큼(개월) 이상 오래되면 생략한다.
STALE_MONTHS = 3

BLOCK_HEADER = "[참고: 최근 경제·주택시장 지표(사실)]"
BLOCK_FOOTER = (
    "이 지표를 참고해 현실적인 분포를 추정하세요. "
    "특정 보기를 고르라는 지시가 아닙니다."
)

# 주거·부동산·경제·자산 키워드. 문항 본문·보기에서 **서로 다른 키워드 2개 이상**이
# 잡힐 때만 주입한다(한 단어로 켜지면 일반 조사에 새어 들어간다).
HOUSING_KEYWORDS = (
    "주택", "집값", "부동산", "아파트", "전세", "월세", "임대", "매매", "분양",
    "재테크", "자산", "금리", "대출", "주거", "내 집", "집을 사", "주택시장",
)
HOUSING_KEYWORD_MIN = 2

# skipped 사유 코드 (수집기 MacroFetchError.reason과 같은 어휘를 쓴다).
SKIP_REASONS = (
    "no_value", "no_key", "auth", "quota", "http", "timeout",
    "schema", "stale", "period_mismatch", "limit",
)

MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")
DAY_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")


class MacroSnapshotError(ValueError):
    """스냅샷 스키마가 어긋났을 때. 값이 의심스러우면 조용히 쓰지 않고 멈춘다."""


# ---------------------------------------------------------------------------
# 월 계산 유틸 (문자열 "YYYY-MM"만 쓴다 — 날짜 계산 실수를 줄인다)
# ---------------------------------------------------------------------------

def parse_month(value: str) -> tuple[int, int]:
    """"YYYY-MM" → (연, 월). 형식이 틀리면 ValueError."""
    match = MONTH_RE.match(str(value or "").strip())
    if not match:
        raise ValueError(f"월 형식이 아님(YYYY-MM): {value!r}")
    year, month = int(match.group(1)), int(match.group(2))
    if not 1 <= month <= 12:
        raise ValueError(f"월 범위 오류: {value!r}")
    return year, month


def month_index(value: str) -> int:
    """비교용 절대 개월 인덱스."""
    year, month = parse_month(value)
    return year * 12 + (month - 1)


def month_diff(later: str, earlier: str) -> int:
    """later - earlier (개월). 음수면 later가 더 과거."""
    return month_index(later) - month_index(earlier)


def month_of(value: str) -> str:
    """"YYYY-MM" 또는 "YYYY-MM-DD" → "YYYY-MM". 수기 항목은 날짜까지 적는다."""
    text = str(value or "").strip()
    if DAY_RE.match(text):
        text = text[:7]
    parse_month(text)
    return text


def _root(root: str | Path | None) -> Path:
    return Path(root) if root is not None else Path(BASE_DIR)


# ---------------------------------------------------------------------------
# 스냅샷 로드·검증
# ---------------------------------------------------------------------------

def snapshot_path(as_of: str, root: str | Path | None = None) -> Path:
    parse_month(as_of)  # 형식 검증
    return _root(root) / SNAPSHOT_DIR / f"{as_of}.json"


def list_snapshots(root: str | Path | None = None) -> list[str]:
    """저장소에 커밋된 스냅샷의 as_of 목록(오름차순)."""
    directory = _root(root) / SNAPSHOT_DIR
    if not directory.is_dir():
        return []
    months = []
    for path in directory.glob("*.json"):
        if MONTH_RE.match(path.stem):
            months.append(path.stem)
    return sorted(months)


def _require_text(entry: dict, field: str, where: str) -> str:
    value = entry.get(field)
    if not isinstance(value, str) or not value.strip():
        raise MacroSnapshotError(f"{where}: '{field}' 누락 또는 빈 값")
    return value.strip()


def _require_http(entry: dict, field: str, where: str) -> str:
    value = _require_text(entry, field, where)
    if not value.startswith("http"):
        raise MacroSnapshotError(f"{where}: '{field}'가 URL이 아님 — {value!r}")
    return value


def validate_snapshot(data: dict) -> dict:
    """스냅샷 1건을 검증한다. 어긋나면 MacroSnapshotError(조용히 쓰지 않는다).

    검증 항목
    - `as_of`는 "YYYY-MM".
    - `items`의 각 항목은 key·label·value·period·source·source_url·published_month·
      short_source·evidence_url·verified_at을 갖고, period ≤ as_of,
      published_month ≤ as_of (미래값·사후 공표값 금지).
    - `manual`의 각 항목은 key·label·value·published·source_url을 갖고,
      published ≤ as_of.
    - `skipped`의 각 항목은 key·reason(허용 어휘)을 갖는다.
    """
    if not isinstance(data, dict):
        raise MacroSnapshotError("스냅샷이 객체가 아님")

    as_of = _require_text(data, "as_of", "snapshot")
    parse_month(as_of)

    items = data.get("items")
    if not isinstance(items, list):
        raise MacroSnapshotError("snapshot: 'items'는 목록이어야 함")

    seen: set[str] = set()
    for idx, item in enumerate(items):
        where = f"items[{idx}]"
        if not isinstance(item, dict):
            raise MacroSnapshotError(f"{where}: 객체가 아님")
        key = _require_text(item, "key", where)
        if key in seen:
            raise MacroSnapshotError(f"{where}: key 중복 — {key}")
        seen.add(key)
        _require_text(item, "label", where)
        _require_text(item, "short_label", where)
        _require_text(item, "value", where)
        _require_text(item, "source", where)
        _require_text(item, "short_source", where)
        _require_http(item, "source_url", where)
        _require_http(item, "evidence_url", where)
        _require_text(item, "verified_at", where)
        period = _require_text(item, "period", where)
        published = _require_text(item, "published_month", where)
        parse_month(period)
        parse_month(published)
        if month_index(period) > month_index(as_of):
            raise MacroSnapshotError(
                f"{where}: period({period})가 as_of({as_of})보다 미래")
        if month_index(published) > month_index(as_of):
            raise MacroSnapshotError(
                f"{where}: published_month({published})가 as_of({as_of})보다 미래")

    for idx, entry in enumerate(data.get("manual") or []):
        where = f"manual[{idx}]"
        if not isinstance(entry, dict):
            raise MacroSnapshotError(f"{where}: 객체가 아님")
        key = _require_text(entry, "key", where)
        if key in seen:
            raise MacroSnapshotError(f"{where}: key 중복 — {key}")
        seen.add(key)
        _require_text(entry, "label", where)
        _require_text(entry, "short_label", where)
        _require_text(entry, "value", where)
        _require_text(entry, "source", where)
        _require_text(entry, "short_source", where)
        _require_http(entry, "source_url", where)
        published = _require_text(entry, "published", where)
        if month_index(month_of(published)) > month_index(as_of):
            raise MacroSnapshotError(
                f"{where}: published({published})가 as_of({as_of})보다 미래")

    for idx, entry in enumerate(data.get("skipped") or []):
        where = f"skipped[{idx}]"
        if not isinstance(entry, dict):
            raise MacroSnapshotError(f"{where}: 객체가 아님")
        _require_text(entry, "key", where)
        reason = _require_text(entry, "reason", where)
        if reason not in SKIP_REASONS:
            raise MacroSnapshotError(f"{where}: 알 수 없는 reason — {reason}")

    return data


def load_snapshot(as_of: str, root: str | Path | None = None) -> dict:
    """`data/macro_context/<as_of>.json`을 읽어 검증까지 마친 dict를 돌려준다."""
    path = snapshot_path(as_of, root)
    if not path.is_file():
        raise FileNotFoundError(f"거시 맥락 스냅샷 없음: {path}")
    with path.open(encoding="utf-8") as fh:
        data = json.load(fh)
    if str(data.get("as_of")) != as_of:
        raise MacroSnapshotError(
            f"파일명({as_of})과 as_of({data.get('as_of')})가 다름: {path}")
    return validate_snapshot(data)


def select_snapshot(
    survey_month: str | None = None,
    root: str | Path | None = None,
) -> tuple[dict | None, str | None]:
    """조사 기준월에 쓸 스냅샷을 고른다.

    - survey_month 없음: 가장 최신 스냅샷.
    - 있음: `as_of` ≤ survey_month 중 최신.
    - 없으면 (None, "no_snapshot_for_month"), 3개월 이상 낡으면 (None, "stale_snapshot").
    """
    months = list_snapshots(root)
    if not months:
        return None, "no_snapshot"

    if survey_month is None:
        return load_snapshot(months[-1], root), None

    parse_month(survey_month)
    candidates = [m for m in months if month_index(m) <= month_index(survey_month)]
    if not candidates:
        return None, "no_snapshot_for_month"

    as_of = candidates[-1]
    if month_diff(survey_month, as_of) >= STALE_MONTHS:
        return None, "stale_snapshot"
    return load_snapshot(as_of, root), None


# ---------------------------------------------------------------------------
# 문항 판정
# ---------------------------------------------------------------------------

def _question_text(question) -> str:
    """dict·Question 어느 쪽이든 본문+보기를 한 문자열로 만든다."""
    if isinstance(question, dict):
        text = str(question.get("text") or "")
        options = question.get("options") or []
    else:
        text = str(getattr(question, "text", "") or "")
        options = getattr(question, "options", []) or []
    return " ".join([text, *(str(option) for option in options)])


def detect_housing_topic(questions) -> tuple[bool, list[str]]:
    """주거·부동산·경제·자산 문항인지 판정한다 → (해당 여부, 잡힌 키워드).

    서로 다른 키워드가 HOUSING_KEYWORD_MIN개 이상일 때만 True. 정치·복지 설문에
    새어 들어가지 않게 한 단어로는 켜지 않는다.
    """
    if not questions:
        return False, []
    blob = " ".join(_question_text(question) for question in questions)
    hits = [keyword for keyword in HOUSING_KEYWORDS if keyword in blob]
    return len(hits) >= HOUSING_KEYWORD_MIN, hits


# ---------------------------------------------------------------------------
# 렌더
# ---------------------------------------------------------------------------

def _entry_line(entry: dict, kind: str) -> str:
    if kind == "manual":
        when = entry["published"]
    else:
        when = entry["period"]
    return (f"- {entry['short_label']}: {entry['value']} "
            f"({when}, {entry['short_source']})")


def entry_key(entry: dict) -> str:
    return str(entry["key"])


def render_block(
    snapshot: dict,
    *,
    max_lines: int = MAX_LINES,
    max_chars: int = MAX_CHARS,
) -> tuple[str | None, list[str], list[dict]]:
    """스냅샷 → 프롬프트 블록. (block | None, 쓴 key 목록, 상한으로 뺀 항목).

    순서는 스냅샷의 `items` → `manual`(우선순위). 상한을 넘는 항목은 뒤에서부터
    잘라내고 사유 "limit"으로 남긴다. 남은 항목이 MIN_ITEMS개 미만이면 None.
    """
    entries = [(item, "observed") for item in snapshot.get("items") or []]
    entries += [(item, "manual") for item in snapshot.get("manual") or []]

    lines = [BLOCK_HEADER]
    used: list[str] = []
    dropped: list[dict] = []

    for entry, kind in entries:
        if len(used) >= max_lines:
            dropped.append({"key": entry_key(entry), "reason": "limit"})
            continue
        line = _entry_line(entry, kind)
        if len("\n".join([*lines, line, BLOCK_FOOTER])) > max_chars:
            dropped.append({"key": entry_key(entry), "reason": "limit"})
            continue
        lines.append(line)
        used.append(entry_key(entry))

    if len(used) < MIN_ITEMS:
        return None, used, dropped

    return "\n".join([*lines, BLOCK_FOOTER]), used, dropped


# ---------------------------------------------------------------------------
# 공개 API
# ---------------------------------------------------------------------------

def build(
    questions=None,
    survey_month: str | None = None,
    *,
    enabled: bool = True,
    root: str | Path | None = None,
    max_lines: int = MAX_LINES,
    max_chars: int = MAX_CHARS,
) -> dict:
    """분포추출 프롬프트에 넣을 거시 맥락 블록을 만든다.

    반환
        block          블록 문자열 또는 None(생략)
        as_of          쓴 스냅샷 기준월
        survey_month   넘겨받은 조사 기준월
        retrieved_at   스냅샷 수집 시각
        used_items     블록에 들어간 key 목록(우선순위 순)
        skipped_items  [{key, reason}] — 스냅샷 skipped + 상한으로 뺀 항목
        reason         생략 사유(disabled/no_questions/no_topic/no_snapshot/
                       no_snapshot_for_month/stale_snapshot/too_few_items)
        chars, lines   블록 크기(계측용)
    """
    result = {
        "block": None,
        "as_of": None,
        "survey_month": survey_month,
        "retrieved_at": None,
        "used_items": [],
        "skipped_items": [],
        "reason": None,
        "chars": 0,
        "lines": 0,
    }

    if not enabled:
        result["reason"] = "disabled"
        return result

    if not questions:
        result["reason"] = "no_questions"
        return result

    topic, hits = detect_housing_topic(questions)
    if not topic:
        result["reason"] = "no_topic"
        return result
    result["topic_hits"] = hits

    snapshot, reason = select_snapshot(survey_month, root)
    if snapshot is None:
        result["reason"] = reason or "no_snapshot"
        return result

    result["as_of"] = snapshot.get("as_of")
    result["retrieved_at"] = snapshot.get("retrieved_at")

    block, used, dropped = render_block(
        snapshot, max_lines=max_lines, max_chars=max_chars)

    snapshot_skipped = [
        {"key": entry.get("key"), "reason": entry.get("reason")}
        for entry in snapshot.get("skipped") or []
    ]
    result["skipped_items"] = snapshot_skipped + dropped
    result["used_items"] = used

    if block is None:
        result["reason"] = "too_few_items"
        return result

    result["block"] = block
    result["chars"] = len(block)
    result["lines"] = len(block.splitlines())
    return result


def summarize_macro_context(result: dict | None) -> str:
    """5단계·실행 메타에 남길 한 줄 요약."""
    if not result or not result.get("block"):
        reason = (result or {}).get("reason") or "unknown"
        label = {
            "disabled": "사용자 토글 OFF",
            "no_questions": "문항 정보 없음",
            "no_topic": "주거·자산 문항 아님",
            "no_snapshot": "스냅샷 없음",
            "no_snapshot_for_month": "해당 월 스냅샷 없음",
            "stale_snapshot": "스냅샷 3개월 이상 경과",
            "too_few_items": "확인 지표 2개 미만",
        }.get(reason, reason)
        return f"거시 맥락 생략 — {label}"

    used = len(result.get("used_items") or [])
    retrieved = str(result.get("retrieved_at") or "")
    retrieved_day = retrieved[:10] if retrieved else "확인 시각 미상"
    parts = [f"거시 맥락: {result.get('as_of')} 기준 {used}지표 사용"
             f"(수집 {retrieved_day})"]
    skipped = result.get("skipped_items") or []
    if skipped:
        detail = ", ".join(f"{entry['key']}: {entry['reason']}" for entry in skipped)
        parts.append(f"제외 {len(skipped)}({detail})")
    return " · ".join(parts)


def fingerprint_block(
    questions=None,
    survey_month: str | None = None,
    *,
    enabled: bool = True,
    respondent_mode: str = "adult",
    root: str | Path | None = None,
) -> str | None:
    """체크포인트 지문에 넣는 거시 맥락 블록 — 생성·재개 **공용 규칙**.

    13차에서 지문에 `macro_context_sha`(= 이 블록의 해시)를 넣으면서, 4단계
    재개 판정(`app.py`)은 블록 없이 지문을 계산해 거시지표 ON 체크포인트가
    **항상** "이전 생성 중단 기록이 현재 설정과 맞지 않아"로 판정됐다(680호
    1,000명 14차 — 3회 모두 5~10분에 세션이 끊기고 재개 불가).

    블록이 붙는 조건(청소년 모드 제외 · 토글 OFF · 주거·자산 키워드 2개 미만
    · 스냅샷 없음/낡음)을 생성 경로(`core.services`의 `build()` 호출)와 같은
    함수로 계산해, 두 경로가 같은 답을 내도록 한다.

    반환: 블록 문자열, 또는 None(블록이 붙지 않음 → 지문에 키가 들어가지 않음).
    """
    result = build(
        questions,
        survey_month=survey_month,
        enabled=bool(enabled) and str(respondent_mode) != "youth",
        root=root,
    )
    return (result or {}).get("block")

"""문항별 RAG 근거 라우팅 — 질문 1건당 top-k 문서 조각을 **그 문항 아래에만** 붙인다.

배경 (2026-12-29 보강실험 ①·②)
--------------------------------
① 갤럽 686호 홀드아웃: 외부 사실 통합 블록을 프롬프트 맨 앞(`macro_context` 경로)에
   넣으면 무관 문항(Q5 정년)까지 번져 MAE 9.50→11.63으로 **악화**했다. 문항별로
   Q3·Q4·Q6에만 붙이면 악화가 줄었다(10.60).
② 공개 공공조사 도메인 RAG(사회조사 2023→2025): 문항별 top-1 근거를 해당 문항
   본문 바로 아래에만 붙이자 평균 MAE 7.55→1.47%p, 1순위 4/7→7/7. 공용 블록
   (4.50%p)보다 6/7문항에서 우수했다. 다만 직전 회차 값 고정(anchoring)으로
   상승 문항(Q1 +5.1%p)이 오차 4.14로 남았다.

이 모듈의 원칙
--------------
1. **기본 OFF(opt-in)** — `retrieve_question_blocks(..., enabled=False)`가 기본값이다.
   호출부(`build_dist_prompt`)는 `question_rag_blocks=None`일 때 기존과 **바이트
   동일**한 프롬프트를 만든다(14·15차 경로 및 685·684·680호 출력 변화 0건).
2. **문항별 라우팅** — 공용 블록(`core.macro_context`)을 도메인 RAG 용도로 확장하지
   않는다. 검색된 근거는 해당 문항의 `id`에만 매핑해 그 문항 본문 바로 아래에 붙인다.
3. **look-ahead 가드** — `as_of_date`(조사 기준일)가 주어지면 `doc_date > as_of_date`
   문서는 제외하고, 날짜가 없는 문서도 제외한다. 제외 건수는 계측(`metrics`)에 남는다.
4. **시계열 추세 안내** — 근거 조각에 과거 2회 이상 시계열 수치/추세 메모가 있으면
   "직전 회차 값을 그대로 복사하지 말고 추세를 참고하라"는 안내를 함께 붙인다.
5. **의존성 없음** — 문자 2-gram TF-IDF 코사인 유사도(순수 파이썬)만 쓴다. 외부 API·
   임베딩·무거운 패키지 없이 결정적·오프라인으로 동작한다.

문서(doc) 스키마
----------------
    {
      "id": "table:36",                 # 필수(권장)
      "text": "...",                    # 근거 본문(필수)
      "title": "일과 가정생활 우선도",   # 선택
      "source": "2023년 사회조사",       # 선택
      "doc_date": "2023-11-08",         # 공표일 — YYYY-MM-DD / YYYY-MM / YYYY
      "series": [{"wave": "2021", ...}, {"wave": "2023", ...}],  # 선택(2회 이상)
      "trend_note": "2년 전보다 5.1%p 증가",                       # 선택
    }

날짜 해석 규칙(보수적)
--------------------
- `YYYY-MM-DD` → 그 날.
- `YYYY-MM` → 그 달의 **말일**. 월만 적힌 문서는 그 달 안 어느 날 공표였을 수
  있으므로, 조사 기준일이 그 달 안(`YYYY-MM-DD`)이면 자동으로 제외된다.
- `YYYY` → 그해 12월 31일.
같은 규칙을 `as_of_date`에도 적용한다(`YYYY-MM`이면 그 달 말일까지 허용).
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from typing import Any, Mapping, Sequence

# ---------------------------------------------------------------------------
# 기본값
# ---------------------------------------------------------------------------
DEFAULT_TOP_K = 2
DEFAULT_MIN_SCORE = 0.08          # 이 아래 코사인 유사도는 '무관 문항'으로 보고 주입하지 않는다
DEFAULT_MAX_CHARS_PER_DOC = 400   # 문서 1건 본문 발췌 상한(① 문항별 압축 블록 229~269자 참고)
DEFAULT_MAX_CHARS_PER_BLOCK = 900  # 문항 1개 블록 전체 상한(헤더·안내·고지 포함)
NGRAM_N = 2

BLOCK_HEADER = "[참고: 문항 관련 과거 실사·공개 자료 발췌 (사실)]"
BLOCK_FOOTER = (
    "이 참고 자료를 참고해 현실적인 분포를 추정하세요. "
    "특정 보기를 고르라는 지시가 아닙니다."
)
TREND_NOTE = (
    "이 자료에는 과거 2회 이상의 시계열 수치가 있습니다. "
    "직전 회차 값을 그대로 복사하지 말고, 추세를 참고해 조사 시점의 분포를 추정하세요."
)

_DAY_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")
_YEAR_RE = re.compile(r"^(\d{4})$")
_PCT_RE = re.compile(r"\d+(?:\.\d+)?\s*%")


# ---------------------------------------------------------------------------
# 날짜 유틸 (look-ahead 가드)
# ---------------------------------------------------------------------------
def _days_in_month(year: int, month: int) -> int:
    if month == 2:
        leap = (year % 4 == 0 and year % 100 != 0) or year % 400 == 0
        return 29 if leap else 28
    if month in (4, 6, 9, 11):
        return 30
    return 31


def parse_doc_date(value: Any) -> tuple[int, int, int] | None:
    """문서·기준일 문자열 → 비교용 (연, 월, 일). 해석 불가면 None.

    - `YYYY-MM-DD` → 그 날
    - `YYYY-MM` → 그 달 **말일**(보수적: 월만 적힌 문서는 조사 기준일이 그 달
      안이면 미래일 수 있으므로 제외된다)
    - `YYYY` → 그해 12월 31일
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    day_match = _DAY_RE.match(text)
    if day_match:
        year, month, day = (int(g) for g in day_match.groups())
        if not (1 <= month <= 12 and 1 <= day <= _days_in_month(year, month)):
            return None
        return year, month, day
    month_match = _MONTH_RE.match(text)
    if month_match:
        year, month = (int(g) for g in month_match.groups())
        if not 1 <= month <= 12:
            return None
        return year, month, _days_in_month(year, month)
    year_match = _YEAR_RE.match(text)
    if year_match:
        year = int(year_match.group(1))
        return year, 12, 31
    return None


# ---------------------------------------------------------------------------
# 문자 2-gram TF-IDF (순수 파이썬)
# ---------------------------------------------------------------------------
def normalize_text(text: Any) -> str:
    """NFKC + 소문자 + 영숫자(한글 포함)만 남긴다. 공백·기호는 버린다."""
    raw = unicodedata.normalize("NFKC", str(text or "")).lower()
    return "".join(ch for ch in raw if ch.isalnum())


def char_ngrams(text: Any, n: int = NGRAM_N) -> Counter:
    """문자 n-gram 빈도. 텍스트가 n보다 짧으면 통째로 1개 토큰."""
    norm = normalize_text(text)
    if not norm:
        return Counter()
    n = max(1, int(n))
    if len(norm) <= n:
        return Counter([norm])
    return Counter(norm[i:i + n] for i in range(len(norm) - n + 1))


def _doc_search_text(doc: Mapping[str, Any]) -> str:
    """검색 대상 문자열 — 제목·출처·본문·키워드를 합친다."""
    parts: list[str] = []
    for key in ("title", "source", "text"):
        val = doc.get(key)
        if val:
            parts.append(str(val))
    keywords = doc.get("keywords")
    if isinstance(keywords, (list, tuple)):
        parts.extend(str(k) for k in keywords)
    elif keywords:
        parts.append(str(keywords))
    return " ".join(parts)


def question_query_text(question: Any) -> str:
    """검색 질의 — 문항 문구 + 보기 라벨 (② 실험과 같은 방식)."""
    if isinstance(question, Mapping):
        text = str(question.get("text") or "")
        options = question.get("options") or []
    else:
        text = str(question or "")
        options = []
    return " ".join([text, *(str(o) for o in options)]).strip()


def _tfidf_vector(tf: Mapping[str, int], idf: Mapping[str, float]) -> tuple[dict[str, float], float]:
    vec = {term: (1.0 + math.log(count)) * idf.get(term, 0.0)
           for term, count in tf.items() if term in idf}
    norm = math.sqrt(sum(v * v for v in vec.values()))
    return vec, norm


class TfidfIndex:
    """문서 목록의 문자 n-gram TF-IDF 인덱스. `as_of_date`로 미래 문서를 먼저 거른다."""

    def __init__(self, documents: Sequence[Mapping[str, Any]] | None = None, *,
                 as_of_date: str | None = None, ngram: int = NGRAM_N):
        self.ngram = max(1, int(ngram))
        self.as_of_date = as_of_date if str(as_of_date or "").strip() else None
        cutoff = None
        if self.as_of_date is not None:
            cutoff = parse_doc_date(self.as_of_date)
            if cutoff is None:
                raise ValueError(
                    f"as_of_date 형식이 아님(YYYY-MM-DD/YYYY-MM/YYYY): {as_of_date!r}")

        docs = list(documents or [])
        self.documents: list[dict[str, Any]] = []
        excluded_future = 0
        excluded_undated = 0
        for idx, raw in enumerate(docs):
            if not isinstance(raw, Mapping):
                raise ValueError(f"documents[{idx}]가 객체가 아닙니다: {raw!r}")
            doc = dict(raw)
            if cutoff is not None:
                doc_dt = parse_doc_date(doc.get("doc_date"))
                if doc_dt is None:
                    excluded_undated += 1
                    continue
                if doc_dt > cutoff:
                    excluded_future += 1
                    continue
            text = _doc_search_text(doc)
            if not normalize_text(text):
                continue
            self.documents.append({
                "doc": doc,
                "tf": char_ngrams(text, self.ngram),
            })

        df: Counter = Counter()
        for item in self.documents:
            df.update(item["tf"].keys())
        n_docs = len(self.documents)
        # 평활 idf: log((N+1)/(df+1)) + 1
        self.idf: dict[str, float] = {
            term: math.log((n_docs + 1) / (count + 1)) + 1.0
            for term, count in df.items()
        }
        for item in self.documents:
            item["vec"], item["norm"] = _tfidf_vector(item["tf"], self.idf)

        self.metrics: dict[str, Any] = {
            "total_documents": len(docs),
            "indexed_documents": n_docs,
            "excluded_future": excluded_future,
            "excluded_undated": excluded_undated,
            "excluded_total": excluded_future + excluded_undated,
            "as_of_date": self.as_of_date,
            "ngram": self.ngram,
        }

    def search(self, query: str, *, top_k: int = DEFAULT_TOP_K,
               min_score: float = DEFAULT_MIN_SCORE) -> list[dict[str, Any]]:
        """질의와 가장 유사한 문서 top-k. `min_score` 미만은 돌려주지 않는다."""
        if not self.documents:
            return []
        qtf = char_ngrams(query, self.ngram)
        qvec, qnorm = _tfidf_vector(qtf, self.idf)
        if qnorm <= 0 or not qvec:
            return []
        scored: list[tuple[float, int]] = []
        for i, item in enumerate(self.documents):
            dnorm = item["norm"]
            if dnorm <= 0:
                continue
            dot = sum(v * item["vec"].get(term, 0.0) for term, v in qvec.items())
            if dot <= 0:
                continue
            score = dot / (qnorm * dnorm)
            if score >= float(min_score):
                scored.append((score, i))
        scored.sort(key=lambda pair: (-pair[0], pair[1]))
        out: list[dict[str, Any]] = []
        for score, i in scored[:max(1, int(top_k))]:
            doc = self.documents[i]["doc"]
            out.append({
                "id": str(doc.get("id") or f"doc{i}"),
                "score": round(float(score), 6),
                "document": doc,
            })
        return out


# ---------------------------------------------------------------------------
# 시계열 추세 감지·렌더
# ---------------------------------------------------------------------------
def has_time_series(doc: Mapping[str, Any]) -> bool:
    """근거 조각에 과거 2회 이상 시계열 수치/추세 메모가 있는지.

    - `series`가 2개 이상이면 시계열.
    - `trend_note`가 비어 있지 않으면 추세 메모 있음.
    - 본문에 서로 다른 연도(20XX)가 2개 이상이고 퍼센트 수치가 2개 이상이면 시계열.
    """
    series = doc.get("series")
    if isinstance(series, (list, tuple)) and len(series) >= 2:
        return True
    if str(doc.get("trend_note") or "").strip():
        return True
    text = str(doc.get("text") or "")
    years = set(re.findall(r"(?<!\d)(20\d{2})(?!\d)", text))
    return len(years) >= 2 and len(_PCT_RE.findall(text)) >= 2


def _series_line(doc: Mapping[str, Any]) -> str | None:
    """구조화된 `series`(2회 이상) → '연도 값 → 연도 값' 한 줄."""
    series = doc.get("series")
    if not isinstance(series, (list, tuple)) or len(series) < 2:
        return None
    parts: list[str] = []
    for point in series:
        if isinstance(point, Mapping):
            wave = point.get("wave") or point.get("year") or ""
            value = point.get("value")
            if isinstance(value, Mapping):
                value = ", ".join(f"{k} {v}" for k, v in value.items())
            parts.append(f"{wave} {value}".strip())
        else:
            parts.append(str(point))
    return " · 시계열: " + " → ".join(parts)


def _doc_meta(doc: Mapping[str, Any]) -> str:
    source = str(doc.get("source") or "").strip()
    title = str(doc.get("title") or "").strip()
    meta = " — ".join(x for x in (source, title) if x)
    if not meta:
        meta = str(doc.get("id") or "참고 자료")
    date_text = str(doc.get("doc_date") or "").strip()
    if date_text:
        meta += f" ({date_text} 공표)"
    return meta


def _truncate_body(text: str, max_chars: int) -> str:
    body = " ".join(str(text or "").split())
    if max_chars > 0 and len(body) > max_chars:
        return body[:max_chars - 1].rstrip() + "…"
    return body


# ---------------------------------------------------------------------------
# 블록 렌더
# ---------------------------------------------------------------------------
def format_evidence_block(doc: Mapping[str, Any], *,
                          max_chars: int = DEFAULT_MAX_CHARS_PER_DOC) -> str:
    """문서 1건 → 문항 아래에 붙일 근거 블록(헤더·본문·시계열 안내·고지)."""
    lines = [f"[참고: {_doc_meta(doc)}]"]
    body = _truncate_body(doc.get("text"), max_chars)
    if body:
        lines.append(body)
    series_line = _series_line(doc)
    if series_line:
        lines.append(series_line)
    trend = str(doc.get("trend_note") or "").strip()
    if trend:
        lines.append(f"· 추세 메모: {trend}")
    if has_time_series(doc):
        lines.append(TREND_NOTE)
    lines.append(BLOCK_FOOTER)
    return "\n".join(lines)


def _format_matches_block(matches: Sequence[Mapping[str, Any]], *,
                          max_chars_per_doc: int,
                          max_block_chars: int) -> str:
    """top-k 검색 결과 → 한 문항용 근거 블록(문서가 1건이면 단일 문서 포맷)."""
    docs = [m["document"] for m in matches if isinstance(m.get("document"), Mapping)]
    if not docs:
        return ""
    if len(docs) == 1:
        block = format_evidence_block(docs[0], max_chars=max_chars_per_doc)
        if max_block_chars > 0 and len(block) > max_block_chars:
            # 헤더·고지만 남기고 본문을 줄인다.
            doc = dict(docs[0])
            overhead = len(format_evidence_block(
                {**doc, "text": "", "series": [], "trend_note": ""},
                max_chars=0))
            room = max(20, max_block_chars - overhead)
            block = format_evidence_block(doc, max_chars=room)
        return block

    def compose(items: Sequence[Mapping[str, Any]]) -> str:
        lines = [BLOCK_HEADER]
        has_trend = False
        for doc in items:
            body = _truncate_body(doc.get("text"), max_chars_per_doc)
            line = f"- [{_doc_meta(doc)}] {body}".rstrip()
            lines.append(line)
            series_line = _series_line(doc)
            if series_line:
                lines.append(f"  {series_line}")
            trend = str(doc.get("trend_note") or "").strip()
            if trend:
                lines.append(f"  · 추세 메모: {trend}")
            has_trend = has_trend or has_time_series(doc)
        if has_trend:
            lines.append(f"- {TREND_NOTE}")
        lines.append(BLOCK_FOOTER)
        return "\n".join(lines)

    items = list(docs)
    block = compose(items)
    # 상한을 넘으면 꼬리 문서부터 빼서(순위 높은 문서 우선) 상한 안에 맞춘다.
    while len(items) > 1 and max_block_chars > 0 and len(block) > max_block_chars:
        items = items[:-1]
        block = compose(items)
    if max_block_chars > 0 and len(block) > max_block_chars:
        trimmed = dict(items[0])
        excess = len(block) - max_block_chars
        body_len = len(str(trimmed.get("text") or ""))
        room = max(20, min(max_chars_per_doc, body_len - excess - 4))
        trimmed["text"] = _truncate_body(trimmed.get("text"), room)
        items = [trimmed]
        block = compose(items)
    return block


# ---------------------------------------------------------------------------
# 공개 API — 문항별 검색·부착
# ---------------------------------------------------------------------------
def retrieve_question_blocks(
    questions: Sequence[Mapping[str, Any]] | None,
    documents: Sequence[Mapping[str, Any]] | None,
    *,
    as_of_date: str | None = None,
    top_k: int = DEFAULT_TOP_K,
    min_score: float = DEFAULT_MIN_SCORE,
    max_chars_per_doc: int = DEFAULT_MAX_CHARS_PER_DOC,
    max_block_chars: int = DEFAULT_MAX_CHARS_PER_BLOCK,
    enabled: bool = False,
    ngram: int = NGRAM_N,
) -> dict[str, Any]:
    """문항마다 검색한 top-k 근거를 그 문항 id에만 매핑해 돌려준다.

    **기본 `enabled=False`(opt-in)** — 꺼져 있으면 인덱스를 만들지 않고 빈
    `blocks`와 사유 `disabled`만 돌려준다. 켜져 있을 때는 `as_of_date` 기준
    look-ahead 필터를 적용하고 제외 건수를 `metrics`에 남긴다.

    반환:
        enabled            실제로 검색했는지
        reason             생략 사유(disabled/no_questions/no_documents/index_empty)
        blocks             {문항 id: 그 문항 아래에 붙일 근거 블록}
        matches            {문항 id: [{id, score, title, doc_date, source}, ...]}
        metrics            {questions, matched_questions, injected_documents,
                            top_k, min_score, as_of_date, excluded_future,
                            excluded_undated, excluded_total, ...}
    """
    question_list = [q for q in (questions or []) if isinstance(q, Mapping)]
    doc_list = list(documents or [])
    result: dict[str, Any] = {
        "enabled": bool(enabled),
        "reason": None,
        "blocks": {},
        "matches": {},
        "metrics": {
            "questions": len(question_list),
            "matched_questions": 0,
            "injected_documents": 0,
            "top_k": int(top_k),
            "min_score": float(min_score),
            "as_of_date": as_of_date,
            "total_documents": len(doc_list),
            "indexed_documents": 0,
            "excluded_future": 0,
            "excluded_undated": 0,
            "excluded_total": 0,
        },
    }
    if not enabled:
        result["reason"] = "disabled"
        return result
    if not question_list:
        result["reason"] = "no_questions"
        return result

    index = TfidfIndex(doc_list, as_of_date=as_of_date, ngram=ngram)
    metrics = result["metrics"]
    metrics.update({
        "indexed_documents": index.metrics["indexed_documents"],
        "excluded_future": index.metrics["excluded_future"],
        "excluded_undated": index.metrics["excluded_undated"],
        "excluded_total": index.metrics["excluded_total"],
    })
    if index.metrics["indexed_documents"] == 0:
        result["reason"] = "index_empty"
        return result

    for idx, question in enumerate(question_list):
        qid = str(question.get("id") or f"_q{idx}")
        query = question_query_text(question)
        if not query:
            continue
        found = index.search(query, top_k=top_k, min_score=min_score)
        if not found:
            continue
        block = _format_matches_block(
            found, max_chars_per_doc=max_chars_per_doc,
            max_block_chars=max_block_chars)
        if not block:
            continue
        result["blocks"][qid] = block
        result["matches"][qid] = [
            {
                "id": hit["id"],
                "score": hit["score"],
                "title": str(hit["document"].get("title") or ""),
                "source": str(hit["document"].get("source") or ""),
                "doc_date": str(hit["document"].get("doc_date") or ""),
                "time_series": has_time_series(hit["document"]),
            }
            for hit in found
        ]
        metrics["matched_questions"] += 1
        metrics["injected_documents"] += len(found)
    return result


__all__ = [
    "DEFAULT_TOP_K", "DEFAULT_MIN_SCORE", "DEFAULT_MAX_CHARS_PER_DOC",
    "DEFAULT_MAX_CHARS_PER_BLOCK", "NGRAM_N", "BLOCK_HEADER", "BLOCK_FOOTER",
    "TREND_NOTE", "parse_doc_date", "normalize_text", "char_ngrams",
    "question_query_text", "TfidfIndex", "has_time_series",
    "format_evidence_block", "retrieve_question_blocks",
]

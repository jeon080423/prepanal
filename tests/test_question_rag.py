"""문항별 RAG 근거 라우팅 테스트 (2026-12-29, 이슈 #164).

대상: core/question_rag.py + core/strategies.py의 `question_rag_blocks` 배선.

고정하는 계약:
    ① 검색 — 문자 2-gram TF-IDF 코사인(순수 파이썬)이 문항에 맞는 근거 조각을
       찾아 top-k로 돌려주고, 무관 문항에는 아무것도 주입하지 않는다(오염 차단).
    ② 라우팅 — 검색된 근거는 **해당 문항 본문 바로 아래에만** 붙는다. 프롬프트
       맨 앞(공용 블록 자리)에는 가지 않는다.
    ③ look-ahead 가드 — `as_of_date` 이후 문서(`doc_date > as_of_date`)와 날짜
       없는 문서는 제외하고, 제외 건수를 계측(metrics)에 남긴다.
    ④ 시계열 추세 — 과거 2회 이상 시계열 수치/추세 메모가 있으면 '직전 값 복사
       금지·추세 참고' 안내를 블록에 함께 붙인다.
    ⑤ 기본 OFF — `retrieve_question_blocks`의 기본값은 enabled=False, 그리고
       `build_dist_prompt`는 `question_rag_blocks=None`/빈 dict일 때 기존
       프롬프트와 **바이트 동일**하다(14·15차 경로 및 685·684·680호 출력 변화 0건).

실제 LLM 호출 없음. 문서 픽스처는 공개 조사 통계표 형식의 합성 문장이다.
"""

from __future__ import annotations

import pytest

from core.question_rag import (BLOCK_FOOTER, DEFAULT_MIN_SCORE, NGRAM_N,
                               TREND_NOTE, TfidfIndex, char_ngrams,
                               format_evidence_block, has_time_series,
                               parse_doc_date, question_query_text,
                               retrieve_question_blocks)
from core.strategies import (GenerationContext, _build_dist_prompt,
                             build_dist_prompt)

# ---------------------------------------------------------------------------
# 픽스처 — 서로 주제가 겹치지 않는 합성 문서 4건
# ---------------------------------------------------------------------------
DOCS = [
    {
        "id": "table:21-1",
        "title": "여가활동 만족도",
        "source": "공개 사회조사 통계표",
        "doc_date": "2023-11-08",
        "text": ("여가활동 만족도 — 만족 34.3%, 보통 47.1%, 불만족 18.6%. "
                 "연령대별로 13~19세 만족 50.3%, 60대 25.2%."),
    },
    {
        "id": "table:32",
        "title": "직업 선택 요인",
        "source": "공개 사회조사 통계표",
        "doc_date": "2023-11-08",
        "text": ("직업 선택 요인(주된 응답) — 수입 40.9%, 안정성 22.1%, "
                 "적성·흥미 13.9%, 근무환경 9.7%, 명예·명성 3.1%."),
    },
    {
        "id": "table:36",
        "title": "일과 가정생활 우선도",
        "source": "공개 사회조사 통계표",
        "doc_date": "2023-11-08",
        "text": ("일과 가정생활 우선도 — 일을 우선시한다 34.4%, 둘 다 비슷하다 47.4%, "
                 "가정생활을 우선시한다 18.2%."),
        "series": [
            {"wave": "2021", "value": "일 35.1% · 둘 다 46.7% · 가정 18.2%"},
            {"wave": "2023", "value": "일 34.4% · 둘 다 47.4% · 가정 18.2%"},
        ],
    },
    {
        "id": "press:2023-여가",
        "title": "여가 활용 만족도 보도자료 발췌",
        "source": "공개 보도자료",
        "doc_date": "2023-11-08",
        "text": ("여가활동 만족도는 2021년 27.0%에서 2023년 34.3%로 증가했다. "
                 "불만족은 2021년 21.4%에서 2023년 18.6%로 감소했다."),
    },
]

QM_LEISURE = {
    "id": "Q1", "type": "single",
    "text": "귀하는 현재 여가활동에 대해 얼마나 만족하십니까?",
    "options": ["만족", "보통", "불만족"],
}
QM_JOB = {
    "id": "Q2", "type": "single",
    "text": "귀하가 직업을 선택할 때 가장 중요하게 생각하는 요인은 무엇입니까?",
    "options": ["수입", "안정성", "적성·흥미", "근무환경", "기타"],
}
QM_IRRELEVANT = {
    "id": "Q3", "type": "single",
    "text": "오늘 점심 메뉴로 무엇을 드시겠습니까?",
    "options": ["김밥", "라면", "샐러드"],
}


# ---------------------------------------------------------------------------
# ① 검색·라우팅
# ---------------------------------------------------------------------------
class TestRetrieval:
    def test_char_ngrams_are_normalized(self):
        grams = char_ngrams("여가활동 만족도! A/B", n=2)
        assert "여가" in grams and "가활" in grams
        assert "a" in "".join(grams) or "ab" in grams

    def test_top1_matches_topic(self):
        result = retrieve_question_blocks(
            [QM_LEISURE, QM_JOB], DOCS, enabled=True, top_k=1)
        assert result["enabled"] is True
        assert set(result["blocks"]) == {"Q1", "Q2"}
        assert result["matches"]["Q1"][0]["id"].startswith(("table:21-1", "press:2023-여가"))
        assert result["matches"]["Q2"][0]["id"] == "table:32"
        assert "만족" in result["blocks"]["Q1"]
        assert "수입" in result["blocks"]["Q2"]
        assert "수입" not in result["blocks"]["Q1"]
        assert "만족" not in result["blocks"]["Q2"]

    def test_topk_returns_at_most_k_sorted_by_score(self):
        result = retrieve_question_blocks(
            [QM_LEISURE], DOCS, enabled=True, top_k=2, min_score=0.0)
        matches = result["matches"]["Q1"]
        assert len(matches) == 2
        assert matches[0]["score"] >= matches[1]["score"]
        assert result["metrics"]["injected_documents"] == 2

    def test_irrelevant_question_gets_no_block(self):
        result = retrieve_question_blocks(
            [QM_IRRELEVANT], DOCS, enabled=True)
        assert result["blocks"] == {}
        assert result["metrics"]["matched_questions"] == 0
        assert result["metrics"]["injected_documents"] == 0

    def test_question_query_includes_options(self):
        text = question_query_text(QM_JOB)
        assert QM_JOB["text"] in text and "적성·흥미" in text

    def test_retrieval_is_deterministic(self):
        first = retrieve_question_blocks([QM_LEISURE, QM_JOB], DOCS, enabled=True)
        second = retrieve_question_blocks([QM_LEISURE, QM_JOB], DOCS, enabled=True)
        assert first["blocks"] == second["blocks"]
        assert first["matches"] == second["matches"]

    def test_no_external_dependency_and_index_works(self):
        index = TfidfIndex(DOCS)
        hits = index.search(question_query_text(QM_JOB), top_k=1)
        assert hits and hits[0]["id"] == "table:32"
        assert index.metrics["indexed_documents"] == len(DOCS)


# ---------------------------------------------------------------------------
# ② 문항 아래에만 부착 — 프롬프트 배선
# ---------------------------------------------------------------------------
class TestPromptPlacement:
    def _ctx(self, **kwargs):
        return GenerationContext(provider_id="x", model="m", **kwargs)

    def test_block_attached_under_its_own_question_only(self):
        questions = [QM_LEISURE, QM_JOB, QM_IRRELEVANT]
        rag = retrieve_question_blocks(questions, DOCS, enabled=True, top_k=1)
        prompt = build_dist_prompt(self._ctx(), questions, ["30대 여성"],
                                   question_rag_blocks=rag["blocks"])
        # 프롬프트 맨 앞에는 붙지 않는다(공용 블록 자리 아님).
        assert prompt.startswith("당신은 설문조사 응답 분포 추정 전문가입니다.")
        # Q1 본문 바로 아래에 Q1 근거가 온다.
        q1_pos = prompt.index("Q1.")
        q2_pos = prompt.index("Q2.")
        q3_pos = prompt.index("Q3.")
        q1_section = prompt[q1_pos:q2_pos]
        q2_section = prompt[q2_pos:q3_pos]
        assert rag["blocks"]["Q1"] in q1_section
        assert rag["blocks"]["Q2"] in q2_section
        # 무관 문항 Q3에는 어떤 근거도 붙지 않는다.
        assert "[참고:" not in prompt[q3_pos:]
        # 다른 문항의 근거가 서로 새어 들어가지 않는다.
        assert rag["blocks"]["Q2"] not in q1_section
        assert rag["blocks"]["Q1"] not in q2_section

    def test_default_prompt_is_byte_identical(self):
        questions = [QM_LEISURE, QM_JOB]
        ctx = self._ctx()
        base = _build_dist_prompt(questions, ["30대 여성"])
        assert build_dist_prompt(ctx, questions, ["30대 여성"]) == base
        assert build_dist_prompt(ctx, questions, ["30대 여성"],
                                 question_rag_blocks=None) == base
        assert build_dist_prompt(ctx, questions, ["30대 여성"],
                                 question_rag_blocks={}) == base
        assert _build_dist_prompt(questions, ["30대 여성"],
                                  question_rag_blocks={}) == base

    def test_blocks_change_prompt_only_by_insertions(self):
        questions = [QM_LEISURE, QM_JOB]
        ctx = self._ctx()
        base = _build_dist_prompt(questions, ["30대 여성"])
        rag = retrieve_question_blocks(questions, DOCS, enabled=True, top_k=1)
        with_rag = build_dist_prompt(ctx, questions, ["30대 여성"],
                                     question_rag_blocks=rag["blocks"])
        stripped = with_rag.replace("\n" + rag["blocks"]["Q1"], "")
        stripped = stripped.replace("\n" + rag["blocks"]["Q2"], "")
        assert stripped == base

    def test_youth_mode_ignores_question_rag_blocks(self):
        questions = [QM_LEISURE, QM_JOB]
        rag = retrieve_question_blocks(questions, DOCS, enabled=True, top_k=1)
        ctx = self._ctx(respondent_mode="youth")
        plain = build_dist_prompt(ctx, questions, ["중학생"])
        with_rag = build_dist_prompt(ctx, questions, ["중학생"],
                                     question_rag_blocks=rag["blocks"])
        assert with_rag == plain
        assert "[참고:" not in with_rag


# ---------------------------------------------------------------------------
# ③ look-ahead 시점 필터
# ---------------------------------------------------------------------------
class TestLookAhead:
    def test_doc_date_parsing_rules(self):
        assert parse_doc_date("2026-12-08") == (2026, 12, 8)
        # 월만 적힌 문서는 그 달 말일로 본다(보수적).
        assert parse_doc_date("2026-12") == (2026, 12, 31)
        assert parse_doc_date("2026") == (2026, 12, 31)
        assert parse_doc_date("") is None
        assert parse_doc_date("2026-13") is None
        assert parse_doc_date("어제") is None

    def test_future_and_undated_documents_are_excluded(self):
        docs = [
            {"id": "before", "text": "여가활동 만족도 34.3%", "doc_date": "2026-12-07"},
            {"id": "same_day", "text": "여가활동 만족도 34.3%", "doc_date": "2026-12-08"},
            {"id": "after", "text": "여가활동 만족도 39.4%", "doc_date": "2026-12-09"},
            {"id": "month_only", "text": "여가활동 만족도 39.4%", "doc_date": "2026-12"},
            {"id": "undated", "text": "여가활동 만족도 39.4%"},
        ]
        result = retrieve_question_blocks(
            [QM_LEISURE], docs, enabled=True, as_of_date="2026-12-08", top_k=2,
            min_score=0.0)
        metrics = result["metrics"]
        assert metrics["excluded_future"] == 2      # after · month_only
        assert metrics["excluded_undated"] == 1     # undated
        assert metrics["excluded_total"] == 3
        assert metrics["indexed_documents"] == 2    # before · same_day
        injected_ids = {m["id"] for m in result["matches"]["Q1"]}
        assert injected_ids <= {"before", "same_day"}
        assert "after" not in injected_ids
        assert "39.4%" not in result["blocks"]["Q1"]

    def test_no_as_of_date_includes_everything(self):
        docs = [
            {"id": "old", "text": "여가활동 만족도 34.3%", "doc_date": "2023-11-08"},
            {"id": "new", "text": "여가활동 만족도 39.4%", "doc_date": "2025-11-11"},
        ]
        result = retrieve_question_blocks(
            [QM_LEISURE], docs, enabled=True, top_k=2, min_score=0.0)
        assert result["metrics"]["excluded_total"] == 0
        assert result["metrics"]["indexed_documents"] == 2

    def test_invalid_as_of_date_raises(self):
        with pytest.raises(ValueError):
            TfidfIndex(DOCS, as_of_date="2026/12/08")

    def test_metrics_carry_filter_counts(self):
        result = retrieve_question_blocks(
            [QM_LEISURE], DOCS, enabled=True, as_of_date="2024-01-01")
        assert result["metrics"]["excluded_future"] == 0
        assert result["metrics"]["excluded_undated"] == 0
        assert result["metrics"]["as_of_date"] == "2024-01-01"


# ---------------------------------------------------------------------------
# ④ 시계열 추세 안내
# ---------------------------------------------------------------------------
class TestTrendFormatting:
    def test_series_two_waves_adds_trend_note(self):
        doc = DOCS[2]  # series 2회
        assert has_time_series(doc) is True
        block = format_evidence_block(doc)
        assert "시계열" in block
        assert "2021" in block and "2023" in block
        assert TREND_NOTE in block
        assert "직전 회차 값을 그대로 복사하지 말고" in block
        assert block.endswith(BLOCK_FOOTER)

    def test_text_with_two_years_and_percentages_is_series(self):
        doc = DOCS[3]  # 본문에 2021·2023 + % 2개 이상
        assert has_time_series(doc) is True
        assert TREND_NOTE in format_evidence_block(doc)

    def test_single_wave_document_has_no_trend_note(self):
        doc = DOCS[1]  # 연도·퍼센트 여러 개지만 연도는 1개뿐... 본문에 연도 없음
        assert has_time_series(doc) is False
        block = format_evidence_block(doc)
        assert TREND_NOTE not in block
        assert "시계열" not in block

    def test_trend_note_field_is_used(self):
        doc = {"id": "d", "text": "만족도 34.3%", "doc_date": "2023-11-08",
               "trend_note": "2년 전보다 5.1%p 증가"}
        assert has_time_series(doc) is True
        block = format_evidence_block(doc)
        assert "추세 메모" in block and "5.1%p" in block
        assert TREND_NOTE in block

    def test_multi_doc_block_includes_one_shared_trend_note(self):
        result = retrieve_question_blocks(
            [QM_LEISURE], [DOCS[0], DOCS[3]], enabled=True, top_k=2, min_score=0.0)
        block = result["blocks"]["Q1"]
        # 두 문서 모두 여가활동 만족도 시계열 → 공통 안내 한 번만 붙는다.
        assert block.count(TREND_NOTE) == 1
        assert block.count(BLOCK_FOOTER) == 1


# ---------------------------------------------------------------------------
# ⑤ 기본 OFF(opt-in) 와 상한
# ---------------------------------------------------------------------------
class TestOptInAndLimits:
    def test_default_is_disabled(self):
        result = retrieve_question_blocks([QM_LEISURE, QM_JOB], DOCS)
        assert result["enabled"] is False
        assert result["reason"] == "disabled"
        assert result["blocks"] == {}
        assert result["matches"] == {}
        assert result["metrics"]["matched_questions"] == 0
        # 꺼져 있으면 인덱스를 만들지 않는다.
        assert result["metrics"]["indexed_documents"] == 0

    def test_empty_questions_or_documents(self):
        no_q = retrieve_question_blocks([], DOCS, enabled=True)
        assert no_q["reason"] == "no_questions" and no_q["blocks"] == {}
        no_doc = retrieve_question_blocks([QM_LEISURE], [], enabled=True)
        assert no_doc["reason"] == "index_empty" and no_doc["blocks"] == {}

    def test_block_char_cap(self):
        long_doc = {"id": "long", "title": "여가활동 만족도", "doc_date": "2023-11-08",
                    "text": "여가활동 만족도 " + ("가나다 " * 400)}
        result = retrieve_question_blocks(
            [QM_LEISURE], [long_doc], enabled=True, top_k=1, min_score=0.0,
            max_chars_per_doc=120, max_block_chars=500)
        block = result["blocks"]["Q1"]
        assert len(block) <= 500
        assert block.endswith(BLOCK_FOOTER)

    def test_min_score_default_blocks_weak_matches(self):
        # 공통 음절만 겹치는 무관 문항은 기본 min_score에서 걸러진다.
        assert 0.0 < DEFAULT_MIN_SCORE < 0.5
        weak = retrieve_question_blocks([QM_IRRELEVANT], DOCS, enabled=True)
        assert weak["blocks"] == {}

    def test_ngram_size_is_configurable(self):
        index = TfidfIndex(DOCS, ngram=3)
        assert index.ngram == 3
        hits = index.search(question_query_text(QM_JOB), top_k=1)
        assert hits and hits[0]["id"] == "table:32"
        assert NGRAM_N == 2

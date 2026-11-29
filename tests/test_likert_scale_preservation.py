"""4점·6점·7점 리커트 척도 보기 보존 회귀 테스트 (이슈 #28).

배경: 설문지 업로드 자동 인식에서 4점 척도 문항이 "5점 리커트"로 인식돼
원문 보기가 사라졌다. `LikertType.options_for()`가 `q["options"]`를 무시하고
고정 `LIKERT_OPTIONS`(5점)를 돌려준 것이 원인이다.

규칙: 보기 개수 = 척도 점수. 원문 보기가 4개면 4점, 7개면 7점 척도이며
5점 고정 보기로 덮어쓰지 않는다. 보기가 없는 리커트만 5점으로 폴백한다.
"""
import io
import json

import pytest

from config import LIKERT_OPTIONS
from core.providers import AIProvider  # noqa: F401  (레지스트리 로드 경로 확인)
from core.question_types import get_question_type
from core.services import PdfQuestionnaireService, QuestionnaireService

# 실제 결함이 난 문항과 같은 모양의 4점 척도 보기 (원문 표기)
FOUR_POINT = [
    "전혀 존중받지 못한다",
    "존중받지 못하는 편이다",
    "존중받는 편이다",
    "매우 존중 받는다",
]

# 5점 빈도 척도 (기존 5점 리커트와 문구가 다른 원문 보기)
FIVE_POINT_FREQ = [
    "한 번도 없음",
    "일 년에 1-2회 정도",
    "2-3개월에 1-2회 정도",
    "한 달에 1-2회 정도",
    "1주일에 1-2회 이상",
]


def _q(qid="Q1", options=None, text="문항입니다."):
    return {"id": qid, "text": text, "type": "likert", "options": options or []}


# ---------------------------------------------------------------------------
# 1. 원문 보기 보존
# ---------------------------------------------------------------------------
def test_four_point_likert_keeps_original_options():
    likert = get_question_type("likert")
    q = _q(options=list(FOUR_POINT))

    assert likert.options_for(q) == FOUR_POINT
    assert likert.options_for(q) != LIKERT_OPTIONS
    assert likert.scale_points(q) == 4
    assert likert.scale_label(q) == "4점 리커트"


@pytest.mark.parametrize("n", [3, 6, 7])
def test_non_five_point_scales_keep_their_points(n):
    likert = get_question_type("likert")
    options = [f"{i + 1}단계" for i in range(n)]
    q = _q(options=options)

    assert likert.options_for(q) == options
    assert likert.scale_points(q) == n
    assert likert.scale_label(q) == f"{n}점 리커트"


def test_five_point_original_wording_is_not_replaced():
    """5점이라도 원문 문구(빈도 척도 등)가 있으면 고정 보기로 바꾸지 않는다."""
    likert = get_question_type("likert")
    q = _q(options=list(FIVE_POINT_FREQ))

    assert likert.options_for(q) == FIVE_POINT_FREQ
    assert "보통이다" not in likert.options_for(q)


def test_likert_without_options_uses_fixed_five_point():
    """보기가 없는 리커트(직접 추가·구버전 데이터)만 5점 고정 보기로 폴백."""
    likert = get_question_type("likert")

    assert likert.options_for(_q(options=[])) == LIKERT_OPTIONS
    assert likert.options_for(
        {"id": "Q1", "text": "t", "type": "likert"}) == LIKERT_OPTIONS
    # 보기 1개는 척도가 아니므로 폴백(2개 이상일 때만 원문 보존)
    assert likert.options_for(_q(options=["하나뿐"])) == LIKERT_OPTIONS


def test_single_and_multi_options_unchanged():
    assert get_question_type("single").options_for(
        {"id": "Q1", "text": "t", "type": "single", "options": ["가", "나"]}) == ["가", "나"]
    assert get_question_type("multi").options_for(
        {"id": "Q2", "text": "t", "type": "multi", "options": ["가", "나", "다"]}) == ["가", "나", "다"]


# ---------------------------------------------------------------------------
# 2. 프롬프트·요약 표기
# ---------------------------------------------------------------------------
def test_prompt_fragment_states_actual_scale():
    likert = get_question_type("likert")
    fragment = likert.prompt_fragment(_q(options=list(FOUR_POINT)))

    assert "4점 리커트" in fragment
    assert "5점 리커트" not in fragment
    for opt in FOUR_POINT:
        assert opt in fragment
    # 원문에 없는 고정 5점 보기가 프롬프트에 섞이지 않는다
    assert "보통이다" not in fragment


def test_prompt_fragment_five_point_default_unchanged():
    """보기 없는 성인 5점 리커트의 프롬프트는 기존과 같아야 한다."""
    fragment = get_question_type("likert").prompt_fragment(_q(options=[]))

    assert "5점 리커트" in fragment
    for opt in LIKERT_OPTIONS:
        assert opt in fragment


def test_summary_note_shows_scale_points():
    summary = QuestionnaireService.question_summary(
        {"id": "Q1", "text": "문항입니다.", "type": "likert",
         "options": list(FOUR_POINT), "branching": ""})

    assert "리커트 척도 · 4점" in summary
    assert "5점" not in summary


def test_summary_single_unchanged():
    summary = QuestionnaireService.question_summary(
        {"id": "Q2", "text": "문항입니다.", "type": "single",
         "options": ["가", "나"], "branching": ""})

    assert "(단일선택)" in summary
    assert "가, 나" in summary


# ---------------------------------------------------------------------------
# 3. 응답 샘플링이 원문 척도 밖으로 나가지 않는지
# ---------------------------------------------------------------------------
def test_elicited_sampling_stays_on_original_scale():
    import random

    likert = get_question_type("likert")
    q = _q(options=list(FOUR_POINT))
    probs = {opt: 1.0 for opt in FOUR_POINT}
    probs["보통이다"] = 1.0  # 원문에 없는 보기가 섞여 들어와도

    rng = random.Random(7)
    for _ in range(200):
        assert likert.sample_from_elicited(q, probs, rng) in FOUR_POINT


# ---------------------------------------------------------------------------
# 4. 파서 프롬프트 규칙
# ---------------------------------------------------------------------------
def test_parse_prompt_declares_scale_equals_option_count():
    prompt = PdfQuestionnaireService._parse_prompt("문1. 예시 문항\n① 가\n② 나")

    assert "보기 개수가 곧 척도 점수" in prompt
    assert "4개면 4점" in prompt
    assert "보기 개수를 바꾸지 마세요" in prompt
    assert "원문에 없는 보기를 새로 만들지 마세요" in prompt
    # 기존 고정 5점 서술이 남아 있으면 4점 척도를 다시 5점으로 유도한다
    assert "likert: 5점 척도" not in prompt


# ---------------------------------------------------------------------------
# 5. AI 결과 정규화
# ---------------------------------------------------------------------------
def test_clean_questions_preserves_likert_options():
    cleaned = PdfQuestionnaireService._clean_questions([
        {"text": "문항입니다.", "type": "likert", "options": list(FOUR_POINT),
         "branching": ""},
        {"text": "문항2.", "type": "likert", "options": [],
         "branching": ""},
    ])

    assert cleaned[0]["type"] == "likert"
    assert cleaned[0]["options"] == FOUR_POINT
    assert cleaned[1]["options"] == []
    assert get_question_type("likert").options_for(cleaned[0]) == FOUR_POINT
    assert get_question_type("likert").options_for(cleaned[1]) == LIKERT_OPTIONS


def test_clean_questions_unknown_type_still_falls_back_to_single():
    cleaned = PdfQuestionnaireService._clean_questions([
        {"text": "문항입니다.", "type": "matrix", "options": ["가", "나"]},
    ])

    assert cleaned[0]["type"] == "single"


# ---------------------------------------------------------------------------
# 6. docx → 텍스트 추출 → 파싱 파이프라인 (LLM 응답 모킹)
# ---------------------------------------------------------------------------
DOCX_LINES = [
    "설문지 (합성응답 사전검증용)",
    "※ 각 문항은 하나만 선택합니다.",
    "문1. 학교에서 나의 인권이 얼마나 존중받고 있다고 생각합니까?",
    "① 전혀 존중받지 못한다",
    "② 존중받지 못하는 편이다",
    "③ 존중받는 편이다",
    "④ 매우 존중 받는다",
    "문2. 최근 1년 동안 정서적인 공격을 얼마나 자주 경험했습니까?",
    "① 한 번도 없음",
    "② 일 년에 1-2회 정도",
    "③ 2-3개월에 1-2회 정도",
    "④ 한 달에 1-2회 정도",
    "⑤ 1주일에 1-2회 이상",
    "문3. 하고 싶은 말을 자유롭게 적어 주십시오.",
]


def _build_docx(lines) -> bytes:
    from docx import Document

    doc = Document()
    for line in lines:
        doc.add_paragraph(line)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_docx_pipeline_keeps_four_point_scale(monkeypatch):
    model_reply = [
        {"text": "학교에서 나의 인권이 얼마나 존중받고 있다고 생각합니까?",
         "type": "likert", "options": list(FOUR_POINT), "branching": ""},
        {"text": "최근 1년 동안 정서적인 공격을 얼마나 자주 경험했습니까?",
         "type": "likert", "options": list(FIVE_POINT_FREQ), "branching": ""},
        {"text": "하고 싶은 말을 자유롭게 적어 주십시오.",
         "type": "open", "options": [], "branching": ""},
    ]
    captured = {}

    def fake_generate(provider_id, prompt, model=None, timeout=180,
                      temperature=0.7):
        captured["provider_id"] = provider_id
        captured["prompt"] = prompt
        return json.dumps(model_reply, ensure_ascii=False)

    monkeypatch.setattr("core.providers.generate", fake_generate)

    docx_bytes = _build_docx(DOCX_LINES)
    text = PdfQuestionnaireService.extract_text_auto(docx_bytes, "설문지.docx")
    assert "존중받는 편이다" in text
    assert "1주일에 1-2회 이상" in text

    parsed = PdfQuestionnaireService.parse_questions(text, "gemini")
    assert len(parsed) == 3
    assert PdfQuestionnaireService.last_parse_stats["likert_without_options"] == 0

    q1, q2, q3 = parsed
    likert = get_question_type("likert")

    # 4점 척도가 5점 리커트로 덮이지 않는다
    assert q1["type"] == "likert"
    assert q1["options"] == FOUR_POINT
    assert likert.options_for(q1) == FOUR_POINT
    assert "보통이다" not in likert.options_for(q1)

    # 원문이 다른 5점 척도도 고정 보기로 바뀌지 않는다
    assert q2["options"] == FIVE_POINT_FREQ
    assert likert.options_for(q2) == FIVE_POINT_FREQ

    # 척도가 아닌 문항은 그대로
    assert q3["type"] == "open"
    assert likert.scale_points(q1) == 4

    # 모델에 보내는 프롬프트가 원문 보기와 척도 규칙을 담고 있다
    prompt = captured["prompt"]
    assert "보기 개수가 곧 척도 점수" in prompt
    for opt in FOUR_POINT[:3]:
        assert opt in prompt


def test_docx_pipeline_likert_without_options_still_falls_back(monkeypatch):
    """구형 모델 응답(likert·보기 없음)은 기존 5점 고정 보기로 동작해야 한다."""
    model_reply = [
        {"text": "문항입니다.", "type": "likert", "options": [], "branching": ""},
    ]
    monkeypatch.setattr(
        "core.providers.generate",
        lambda *a, **kw: json.dumps(model_reply, ensure_ascii=False))

    parsed = PdfQuestionnaireService.parse_questions("문1. 문항입니다.", "gemini")

    assert parsed[0]["type"] == "likert"
    likert = get_question_type("likert")
    assert likert.options_for(parsed[0]) == LIKERT_OPTIONS
    assert likert.scale_points(parsed[0]) == 5
    # 원문 보기를 못 잡은 문항은 UI 안내용 카운트에 남는다
    assert PdfQuestionnaireService.last_parse_stats["likert_without_options"] == 1

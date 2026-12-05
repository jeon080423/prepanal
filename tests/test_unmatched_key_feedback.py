"""보기 키 불일치 재시도 — 교정 지시를 프롬프트에 넣는다 (2026-12-05 Q26).

서울대공원 33문항 생성이 `문항 Q26의 미매칭 질량 합이 1.000`으로 중단됐다.
Q26·Q27은 0~10 척도인데 보기가 `매우 불만족, 0, 1, …, 9, 매우 만족`으로
저장돼 있어, 모델이 다른 키(다른 문항의 보기·새로 만든 문자열)로 답하면
전 질량이 미매칭이 된다. 같은 프롬프트로 3회를 다시 물어도 같은 실수를
반복해 실행 전체가 멈췄다.

계약:
1. 미매칭 오류에는 문항 id·보기 목록·받은 키가 실린다(메시지 + 속성).
2. 재시도 프롬프트에는 그 문항의 보기 문자열을 그대로 나열한 교정 블록이 붙는다.
3. 교정 블록이 붙은 재시도에서 모델이 제대로 답하면 실행이 이어진다.
4. 교정으로도 안 되면 기존처럼 오류로 멈춘다(조용한 폴백 없음).
"""

import pandas as pd

from core.services import GenerationService
from core.strategies import UNMATCHED_MASS_THRESHOLD, _unmatched_feedback_note

Q26 = {
    "id": "Q26",
    "text": "전반적으로 얼마나 만족하십니까?",
    "type": "likert",
    "options": ["매우 불만족", "0", "1", "2", "3", "4", "5", "6", "7",
                "8", "9", "매우 만족"],
}
Q1 = {"id": "Q1", "text": "성별?", "type": "single", "options": ["남성", "여성"]}


class ScriptedProvider:
    """프롬프트에 교정 블록이 있는지에 따라 다른 JSON을 돌려주는 가짜 LLM."""

    def __init__(self, first: str, corrected: str):
        self.first = first
        self.corrected = corrected
        self.prompts: list[str] = []

    def __call__(self, provider_id: str, prompt: str, model: str) -> str:
        self.prompts.append(prompt)
        if "[이전 시도 수정" in prompt:
            return self.corrected
        return self.first


def _personas(n=2):
    return [{"성별": "남성", "연령대": "30대"}, {"성별": "여성", "연령대": "40대"}][:n]


def _run(provider_text):
    svc = GenerationService()
    return svc.generate_responses(
        questions=[Q1, Q26],
        persona_dims={"성별": {"남성": 0.5, "여성": 0.5}},
        n=2,
        provider_id="gemini",
        model="fake-model",
        persona_source="manual",
        generate_fn=provider_text,
        batch_size=5,
        seed=7,
    )


MISALIGNED = ('[{"Q1": {"남성": 0.5, "여성": 0.5}, '
              '"Q26": {"매표 직원의 발권 처리 및 응대는 친절하였다": 0.5, '
              '"정문 입구 직원의 진출입 시 도움은 신속하였다": 0.5}}, '
              '{"Q1": {"남성": 0.5, "여성": 0.5}, '
              '"Q26": {"접근성": 0.4, "이용 편리성": 0.6}}]')

ALIGNED = ('[{"Q1": {"남성": 0.5, "여성": 0.5}, '
           '"Q26": {"매우 불만족": 0.05, "0": 0.05, "1": 0.05, "2": 0.05, '
           '"3": 0.1, "4": 0.1, "5": 0.2, "6": 0.1, "7": 0.1, "8": 0.05, '
           '"9": 0.05, "매우 만족": 0.1}}, '
           '{"Q1": {"남성": 0.5, "여성": 0.5}, '
           '"Q26": {"매우 불만족": 0.1, "0": 0.1, "1": 0.05, "2": 0.05, '
           '"3": 0.05, "4": 0.1, "5": 0.1, "6": 0.1, "7": 0.1, "8": 0.05, '
           '"9": 0.05, "매우 만족": 0.15}}]')


def test_misaligned_keys_retry_with_option_list():
    provider = ScriptedProvider(MISALIGNED, ALIGNED)
    df = _run(provider)

    assert isinstance(df, pd.DataFrame) and len(df) == 2
    # 첫 시도 + 교정 블록이 붙은 재시도
    assert len(provider.prompts) == 2
    retry_prompt = provider.prompts[1]
    assert "[이전 시도 수정" in retry_prompt
    assert "매우 불만족" in retry_prompt and "매우 만족" in retry_prompt
    # 생성된 응답은 Q26 보기 안에서 나온다
    assert set(df["Q26"]).issubset(set(Q26["options"]))


def test_feedback_note_mentions_question_and_options():
    class Err(ValueError):
        question_id = "Q26"
        options = ["매우 불만족", "0", "매우 만족"]
        raw_keys = ["접근성", "이용 편리성"]

    note = _unmatched_feedback_note(Err("x"))
    assert "Q26" in note and "매우 불만족" in note
    assert "접근성" in note  # 받은 키를 보여 준다


def test_no_note_for_plain_parse_error():
    assert _unmatched_feedback_note(ValueError("JSON 배열을 찾을 수 없습니다.")) == ""


def test_still_fails_after_correction_if_model_insists():
    provider = ScriptedProvider(MISALIGNED, MISALIGNED)
    try:
        _run(provider)
    except ValueError as e:
        assert "Q26" in str(e)
        assert "받은 키 예" in str(e)
    else:  # pragma: no cover
        raise AssertionError("교정으로도 안 되면 오류로 멈춰야 한다")
    # 3회 시도 후 포기(그 뒤 응답자 분할 재시도가 이어진다)
    assert provider.prompts
    assert UNMATCHED_MASS_THRESHOLD < 1.0

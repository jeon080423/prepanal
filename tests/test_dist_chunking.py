"""분포추출 문항 분할 — 문항이 많은 설문(33문항 등) 생성 중단 결함 (2026-12-05).

증상: 서울대공원 33문항 설문에서 생성이
``LLM이 5건 요청에 1건을 반환했습니다``로 멈췄다. 한 호출에 모든 선택형
문항(보기별 확률)을 담아 응답 JSON이 모델 출력 한도를 넘으면 일부 응답자만
돌아오기 때문이다.

계약:
    ① 문항이 ``DIST_QUESTIONS_PER_CALL``개를 넘으면 나눠 호출하고 응답자별로
       합친다 — 모든 문항에 답이 채워진다.
    ② 문항이 적으면(≤ 6) 예전과 똑같이 한 번만 호출한다(프롬프트 동일).
    ③ 계측(batch_estimates)은 응답자당 한 행으로 합쳐진다.
"""

import json
import random
import re

from core.strategies import (DIST_QUESTIONS_PER_CALL, DistributionElicitationStrategy,
                             GenerationContext, elicit_distributions, elicit_rows)

OPTIONS = ["매우 만족", "만족한다", "보통이다", "불만족한다", "매우 불만족"]


def _questions(n: int) -> list[dict]:
    return [{"id": f"Q{i}", "text": f"문항 {i}", "type": "single",
             "options": list(OPTIONS)} for i in range(1, n + 1)]


def _personas(n: int) -> list[dict]:
    return [{"성별": "남성" if i % 2 == 0 else "여성", "연령대": "30대"}
            for i in range(n)]


class FakeLLM:
    """프롬프트에 실린 문항 id를 읽어 응답자 수만큼 확률분포 JSON을 돌려준다."""

    def __init__(self):
        self.prompts: list[str] = []

    def __call__(self, provider_id, prompt, model):
        self.prompts.append(prompt)
        qids = re.findall(r"^(Q\d+)\. ", prompt, flags=re.M)
        n_personas = len(re.findall(r"^\d+\. ", prompt, flags=re.M)) or 1
        share = 1.0 / len(OPTIONS)
        rows = [{qid: {opt: share for opt in OPTIONS} for qid in qids}
                for _ in range(n_personas)]
        return json.dumps(rows, ensure_ascii=False)


def _ctx(fake: FakeLLM) -> GenerationContext:
    return GenerationContext(generate_fn=fake, cache={}, provider_id="gemini",
                             model="test")


def test_large_survey_is_split_into_calls_and_covers_every_question():
    fake = FakeLLM()
    ctx = _ctx(fake)
    questions = _questions(20)
    answers = DistributionElicitationStrategy().generate(
        ctx, questions, _personas(3), random.Random(1))

    assert len(fake.prompts) == 4                       # ceil(20 / 6)
    assert len(answers) == 3
    for row in answers:
        assert set(row) == {q["id"] for q in questions}
        assert all(v in OPTIONS for v in row.values())

    # 계측은 응답자당 한 행으로 합쳐진다
    assert len(ctx.batch_estimates) == 3
    for est in ctx.batch_estimates:
        assert set(est) == {q["id"] for q in questions}
        for probs in est.values():
            assert abs(sum(probs.values()) - 1.0) < 1e-6


def test_small_survey_makes_a_single_call():
    fake = FakeLLM()
    ctx = _ctx(fake)
    questions = _questions(DIST_QUESTIONS_PER_CALL)
    DistributionElicitationStrategy().generate(
        ctx, questions, _personas(3), random.Random(1))
    assert len(fake.prompts) == 1
    # 한 호출 프롬프트에는 그 문항들이 모두 들어 있다
    for q in questions:
        assert f"{q['id']}. " in fake.prompts[0]


def test_chunk_boundary_splits_remainder():
    fake = FakeLLM()
    ctx = _ctx(fake)
    elicit_distributions(ctx, _questions(13), [f"페르소나{i}" for i in range(2)])
    assert len(fake.prompts) == 3                       # 6 + 6 + 1


def test_empty_question_list_makes_no_call():
    fake = FakeLLM()
    ctx = _ctx(fake)
    assert elicit_distributions(ctx, [], ["가", "나"]) == [{}, {}]
    assert fake.prompts == []


# ---------------------------------------------------------------------------
# 응답자 분할 재시도 — 행이 모자라게 돌아와도 생성이 멈추지 않는다
# ---------------------------------------------------------------------------
class TruncatingLLM:
    """한 호출에 2명을 넘겨 요청하면 1명만 돌려주는(출력 한도 초과) 가짜 LLM."""

    def __init__(self, limit: int = 2):
        self.limit = limit
        self.prompts: list[str] = []

    def __call__(self, provider_id, prompt, model):
        self.prompts.append(prompt)
        n_personas = len(re.findall(r"^\d+\. ", prompt, flags=re.M)) or 1
        share = 1.0 / len(OPTIONS)
        n_out = n_personas if n_personas <= self.limit else 1
        rows = []
        for _ in range(n_out):
            row = {}
            for qid, rest in re.findall(r"^(Q\d+)\. (.+)$", prompt, flags=re.M):
                row[qid] = ("답변" if "주관식" in rest
                            else {opt: share for opt in OPTIONS})
            rows.append(row)
        return json.dumps(rows, ensure_ascii=False)


def test_short_return_splits_respondents_and_finishes():
    fake = TruncatingLLM(limit=2)
    ctx = _ctx(fake)
    personas = [f"응답자{i}|30대 남성" for i in range(5)]
    rows = elicit_rows(ctx, personas, lambda ps: _prompt_for(ps))

    assert len(rows) == len(personas)                  # 다섯 명 모두 채워짐
    assert len(fake.prompts) > 1                       # 나눠 물었다


def _prompt_for(persona_texts):
    from core.strategies import _build_dist_prompt
    return _build_dist_prompt(_questions(2), persona_texts)


def test_single_respondent_still_fails_loudly():
    class Broken:
        def __call__(self, provider_id, prompt, model):
            return json.dumps([], ensure_ascii=False)   # 0행

    ctx = _ctx(Broken())
    import pytest
    with pytest.raises(ValueError):
        elicit_rows(ctx, ["혼자"], lambda ps: _prompt_for(ps))


def test_open_ended_strategy_finishes_with_truncating_model():
    from core.strategies import OpenEndedGenerationStrategy

    fake = TruncatingLLM(limit=2)
    ctx = _ctx(fake)
    open_qs = [{"id": f"Q{i}", "text": f"주관식 {i}", "type": "open"}
               for i in range(1, 4)]
    answers = OpenEndedGenerationStrategy().generate(
        ctx, open_qs, _personas(5), random.Random(2))
    assert len(answers) == 5
    assert all(set(a) == {q["id"] for q in open_qs} for a in answers)


def test_multi_select_distribution_counts_each_option():
    """다중선택 응답('가;나')은 보기 단위로 풀어 센다(조합 문자열 하나로 세지 않는다)."""
    import pandas as pd
    from core.services import option_summary_rows

    df = pd.DataFrame({"Q": ["가;나", "가;나", "나;다", "", "가"]})
    rows = option_summary_rows(df, "Q", {"id": "Q", "type": "multi",
                                         "options": ["가", "나", "다"]})
    assert rows == [("가", 3, 60.0), ("나", 3, 60.0), ("다", 1, 20.0),
                    ("해당 없음", 1, 20.0)]

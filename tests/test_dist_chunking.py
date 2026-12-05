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
                             GenerationContext, elicit_distributions)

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

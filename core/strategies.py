"""생성 전략 (core/strategies.py) — Strategy 패턴

4개 모드(분포학습/분포추출/고정밀/조건부 분포추출) + 주관식 생성이 Strategy 클래스다.
새 전략 추가 방법:
    1. GenerationStrategy를 상속한 클래스 1개 작성
       (supports / generate 구현, 필요하면 persona_texts 오버라이드)
    2. 하단 register_strategy(...) 한 줄 추가
    3. (선택) config.STRATEGY_ORDER에 우선순위 반영
끝. GenerationService가 자동으로 새 전략을 문항에 매칭한다.

공통 인터페이스:
    supports(q, ctx) -> bool
        이 전략이 문항 q + 컨텍스트에 적용되는지
    generate(ctx, questions, personas, rng) -> list[dict]
        응답자별 [{qid: 답변}, ...] 반환 (len == len(personas))
    persona_texts(ctx, personas, rng) -> list[str]  (오버라이드 가능)
"""

from __future__ import annotations

import hashlib
import json
import random
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Callable, Mapping

from config import STRATEGY_ORDER
from . import providers as providers_mod
from .party_balance import (MINOR_PARTY_CAP, PartyBalanceTracker,
                            is_party_question)
from .persona import build_persona_texts, persona_to_text
from .political_block import (BLOCK_MIN_RESPONDENTS, CELL_LABELS,
                              MARGIN_CALL_SAMPLES, ROLE_PARTY,
                              blend_undecided_margin, build_block_prompt,
                              build_margin_prompt, cell_weighted_party,
                              combine_margin_rows, detect_political_roles,
                              parse_block_table, parse_margin_row, persona_cell,
                              reconcile_party_margin, roles_are_usable,
                              sample_from_block)
from .question_profile import (RESERVE_PROFILE_POLICY_EVALUATION,
                               classify_reserve_profile)
from .question_types import UNMATCHED_MASS_THRESHOLD, get_question_type
from .reserve_cap import (NO_CAP, apply_reserve_cap, cap_for_level,
                          cap_with_target_floor, composite_cap_for_level,
                          composite_labels)
from .reserve_target import (RESERVE_TARGET_SAMPLES, build_reserve_target_prompt,
                             combine_reserve_targets, parse_reserve_targets,
                             target_questions)
from .youth_persona import youth_persona_to_text
from .youth_prompt import (build_scene_prompt, scene_friction_plan,
                           validate_scenes, youth_prompt_block)


class UnknownStrategyError(ValueError):
    """등록되지 않은 전략을 요청했을 때 발생."""


@dataclass
class GenerationContext:
    """전략들이 공유하는 생성 컨텍스트."""

    provider_id: str
    model: str
    learned: dict = field(default_factory=dict)        # {qid: LearnedDist dict}
    transcripts: list[dict] = field(default_factory=list)
    use_precision: bool = False
    batch_size: int = 5
    cache: dict = field(default_factory=dict)
    generate_fn: Callable[[str, str, str], object] | None = None  # DI (테스트용)
    # Nemotron 출처 (Phase 1): "manual"(기본) 또는 "nemotron".
    # nemotron_records는 현재 배치에 샘플링된 Nemotron 레코드 목록.
    persona_source: str = "manual"
    nemotron_records: list[dict] | None = None
    # 응답자 모드 (#15): "adult"(기본) 또는 "youth". persona_source="youth"에서
    # 파생되어 services가 채운다. "youth"일 때만 유보·복합 라벨 상한,
    # 군소정당 상한, 조건부(앵커) 전략이 꺼진다 — 기본값이 "adult"라
    # 기존 호출부·테스트는 수정 없이 성인 경로 그대로다.
    respondent_mode: str = "adult"
    # 청소년 프롬프트 변형 (#32): "off"(기본)·"A"·"B"·"C"·"SA".
    # 청소년 모드 + 비-off일 때만 `build_dist_prompt`가 블록을 덧붙인다.
    # 성인 경로는 이 값과 무관하게 문자열이 바이트 동일하다(기본값 off).
    youth_prompt_variant: str = "off"
    # 청소년 장면 생성 2단계 (#34): `SA` 변형에서만 True.
    # True이면 분포추출 전에 배치 1콜로 장면을 만들고 프로필에 붙인다.
    youth_scene_mode: bool = False
    # 마지막 배치의 {프로필 텍스트: 장면} — services가 '장면' 열을 채울 때
    # 응답자(행)와 장면을 잇는 데 쓴다(응답자 순서 의존 없이 매칭).
    batch_scene_map: dict[str, str] = field(default_factory=dict)
    # 장면 LLM 실제 호출 횟수(캐시 적중은 0) — 5단계 메타 1줄.
    scene_calls: int = 0
    # 생성된 장면 길이(자) 목록 — 메타 '평균 m자' 계측.
    scene_lengths: list[int] = field(default_factory=list)
    # 이번 묶음의 순서(0부터) — services가 배치 루프에서 채운다. 장면 1단계의
    # 묶음 마찰 배정(이슈 #42)에만 쓰고 rng·분포 프롬프트는 건드리지 않는다.
    batch_index: int = 0
    # 청소년 패널 전체(이슈 #50) — services가 채운다. 장면 1단계의 마찰 배정을
    # 묶음 순서가 아니라 학교급이 고르게 걸리도록 패널 전체 기준으로 한 번
    # 계산하기 위해서다(계산 결과는 `friction_slots`에 보관·재사용).
    youth_panel: list | None = None
    friction_slots: dict | None = None
    # Nemotron 측면 선택 (Phase 2): 프롬프트 조건으로 쓸 페르소나 측면.
    # None이면 기본값(요약+직업). 예: 식생활 조사면 family/culinary 추가.
    nemotron_facets: tuple[str, ...] | None = None
    # 미매칭 질량 재시도(C0+C1) 계측: 레코드별 {qid: {보기: 확률}} /
    # 레코드별 {qid: {raw키: 질량}}. services.py(워커 C)가 읽는다.
    batch_estimates: list = field(default_factory=list)
    batch_unmatched: list = field(default_factory=list)
    # 마지막 _call_with_retry 호출의 시도 횟수(1-based).
    last_call_attempts: int = 1
    # 거시·주택시장 맥락 (4차 ④-A 배선, 13차) — services가 한 번 계산해
    # 넣는다. 주거·자산 문항일 때만 block이 채워지고, 성인 모드의 분포추출
    # 프롬프트 맨 앞에 사실 블록으로 붙는다(청소년 모드는 쓰지 않는다).
    macro_result: dict | None = None

    def text_generate(self, prompt: str) -> str:
        fn = self.generate_fn or providers_mod.generate
        return str(fn(self.provider_id, prompt, self.model))


# ----------------------------------------------------------------------------
# LLM I/O 헬퍼
# ----------------------------------------------------------------------------
def _cache_key(provider_id: str, model: str, prompt: str) -> str:
    return hashlib.md5(f"{provider_id}|{model}|{prompt}".encode("utf-8")).hexdigest()


def cached_generate(ctx: GenerationContext, prompt: str) -> str:
    key = _cache_key(ctx.provider_id, ctx.model, prompt)
    if key not in ctx.cache:
        ctx.cache[key] = ctx.text_generate(prompt)
    return ctx.cache[key]


def parse_json_array(text: str) -> list:
    """LLM 출력에서 JSON 배열을 추출한다."""
    t = text.strip()
    for fence in ("```json", "```"):
        if t.startswith(fence):
            t = t[len(fence):].strip()
            if t.endswith("```"):
                t = t[: -3].strip()
    start, end = t.find("["), t.rfind("]")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("JSON 배열을 찾을 수 없습니다.")
    return json.loads(t[start: end + 1])


def _check_batch(parsed: list, expected: int) -> list:
    """배치 크기 검증. LLM이 더 많이 반환하면 앞에서 잘라내고, 적으면 에러."""
    if len(parsed) > expected:
        return parsed[:expected]
    if len(parsed) < expected:
        raise ValueError(
            f"LLM이 {expected}건 요청에 {len(parsed)}건을 반환했습니다. 다시 시도해 주세요."
        )
    return parsed


def _call_with_retry(ctx: GenerationContext, prompt: str,
                     expected: int,
                     check: Callable[[list], None] | None = None,
                     attempts: int = 3) -> list:
    """LLM 1회 호출 + JSON 파싱, 최대 `attempts`회 재시도(기본 3).

    JSON 파싱 실패(ValueError)도 재시도 대상이다 (파싱이 try 밖에 있어
    1회 실패로 실행 전체가 중단되던 결함 수정). 재시도 시 캐시를 우회해
    새로 생성한다. 모두 실패하면 마지막 오류를 던진다.

    check이 주어지면 파싱·배치 검증 후 check(parsed)를 호출한다.
    check이 ValueError를 던지면(예: 미매칭 질량 초과) 재시도한다.
    보기 키 불일치처럼 **어떤 키를 써야 하는지 알려줄 수 있는 오류**면
    (오류에 question_id·options가 붙어 있으면) 다음 시도 프롬프트에
    정확한 보기 목록을 덧붙인다 — 같은 프롬프트로만 다시 물으면 모델이
    같은 실수를 반복해 3회를 다 쓰는 경우가 있었다(2026-12-05
    서울대공원 Q26: 0~10 척도 문항에서 전 질량 미매칭).
    매 시도 후 ctx.last_call_attempts에 시도 횟수(1-based)를 기록한다.
    """
    last_err: ValueError | None = None
    prompt_now = prompt
    for attempt in range(max(1, int(attempts))):
        if attempt > 0:
            ctx.cache.pop(_cache_key(ctx.provider_id, ctx.model, prompt_now),
                          None)
        raw = cached_generate(ctx, prompt_now)
        try:
            parsed = _check_batch(parse_json_array(raw), expected)
            if check is not None:
                check(parsed)
            ctx.last_call_attempts = attempt + 1
            return parsed
        except ValueError as e:
            last_err = e
            ctx.last_call_attempts = attempt + 1
            note = _unmatched_feedback_note(e)
            if note:
                prompt_now = prompt + "\n\n" + note
            continue
    raise last_err if last_err is not None else ValueError("LLM 호출 실패")


def _unmatched_feedback_note(err: BaseException) -> str:
    """미매칭 질량 오류에 붙은 문항·보기 목록으로 교정 지시를 만든다.

    보기 키 불일치가 아닌 오류(파싱 실패 등)에는 빈 문자열을 돌려준다 —
    프롬프트를 바꾸지 않고 기존처럼 재시도한다.
    """
    qid = getattr(err, "question_id", None)
    options = getattr(err, "options", None)
    if not qid or not options:
        return ""
    listed = " | ".join(str(o) for o in list(options)[:40])
    raw_keys = getattr(err, "raw_keys", None) or []
    raw_txt = ", ".join(str(k) for k in raw_keys[:4])
    got = f" (이전 응답의 키 예: {raw_txt})" if raw_txt else ""
    return (
        "[이전 시도 수정 — 보기 키 불일치]\n"
        f"이전 응답에서 {qid}의 확률 키가 보기와 맞지 않았습니다{got}.\n"
        f"{qid}의 보기 문자열은 정확히 다음 {len(options)}개입니다:\n{listed}\n"
        "각 확률의 키에 위 보기 문자열을 글자 그대로 쓰세요. "
        "키를 새로 만들거나 다른 문항·다른 문항의 보기를 쓰지 마세요."
    )


def elicit_rows(ctx: GenerationContext, ptexts: list[str],
                build_prompt: Callable[[list[str]], str],
                check: Callable[[list], None] | None = None,
                attempts: int = 3) -> list[dict]:
    """응답자 무리를 한 번에 묻고, 돌아온 행이 모자라면 절반으로 나눠 다시 묻는다.

    모델 출력 한도를 넘기면 요청한 응답자 수보다 적은 행이 돌아와 생성이
    통째로 중단된다(문항이 많은 설문에서 반복). 나눠 물으면 각 호출의 출력이
    작아져 끝까지 갈 수 있고, 나눠도 같은 응답자 순서가 유지된다.
    한 명까지 졸여도 안 되면 그때는 오류를 그대로 올린다(조용한 폴백 없음).
    """
    if not ptexts:
        return []
    try:
        return _call_with_retry(ctx, build_prompt(ptexts), len(ptexts),
                                check=check, attempts=attempts)
    except ValueError:
        if len(ptexts) <= 1:
            raise
        mid = len(ptexts) // 2
        head = elicit_rows(ctx, ptexts[:mid], build_prompt, check, attempts=2)
        tail = elicit_rows(ctx, ptexts[mid:], build_prompt, check, attempts=2)
        return head + tail


def _make_unmatched_check(questions: list[dict]):
    """미매칭 질량 검증 클로저 생성.

    parsed의 각 레코드·각 문항마다 probs_from_elicited(새 튜플 계약)의
    unmatched 질량 합을 계산하고, 어느 문항이든 합이
    UNMATCHED_MASS_THRESHOLD를 초과하면 ValueError를 던진다.
    다중선택은 문항별 독립 확률이므로 문항 단위로 합산한다.
    """
    def check(parsed: list) -> None:
        for row in parsed:
            if not isinstance(row, dict):
                continue
            for q in questions:
                qtype = get_question_type(q["type"])
                praw = row.get(q["id"], {})
                if not isinstance(praw, dict):
                    continue
                _probs, unmatched = qtype.probs_from_elicited(q, praw)
                total = sum(float(v) for v in unmatched.values())
                if total > UNMATCHED_MASS_THRESHOLD:
                    err = ValueError(
                        f"문항 {q['id']}의 미매칭 질량 합이 {total:.3f}로 "
                        f"임계값 {UNMATCHED_MASS_THRESHOLD}을(를) 초과했습니다. "
                        "보기 키를 정확히 복사해 다시 시도해 주세요."
                        + (f" (받은 키 예: "
                           f"{', '.join(str(k) for k in list(unmatched)[:4])})"
                           if unmatched else "")
                    )
                    # 재시도 프롬프트에 정확한 보기 목록을 넣을 수 있게
                    # 문항 정보를 오류에 실어 둔다 (_unmatched_feedback_note).
                    err.question_id = q["id"]
                    err.options = qtype.options_for(q)
                    err.raw_keys = list(unmatched)[:6]
                    raise err
    return check


def _interest_level(persona: dict | None) -> str | None:
    """응답자 레코드에서 정치 관심도 수준을 읽는다.

    우선순위: "political_interest" 키 > "정치 관심도" 키
    (persona.py의 nemotron_persona_to_text와 같은 우선순위).
    둘 다 없으면 None (상한 없음).
    """
    if not isinstance(persona, dict):
        return None
    for key in ("political_interest", "정치 관심도"):
        val = persona.get(key)
        if val:
            return str(val)
    return None


def _ideology_level(persona: dict | None) -> str | None:
    """응답자 레코드에서 정치 성향 수준을 읽는다.

    우선순위: "political_ideology" 키 > "정치 성향" 키
    (_interest_level과 같은 우선순위). 둘 다 없으면 None.
    """
    if not isinstance(persona, dict):
        return None
    for key in ("political_ideology", "정치 성향"):
        val = persona.get(key)
        if val:
            return str(val)
    return None


def _party_cell(persona: dict | None):
    """군소정당 상한의 셀 키 = (정치 관심도, 정치 성향).

    둘 중 하나가 없으면 셀 정보가 없는 것으로 보고 None 하나로 묶는다
    (수동 페르소나 프로젝트 호환 — 전 응답자가 한 셀이 된다).
    """
    interest = _interest_level(persona)
    ideology = _ideology_level(persona)
    if interest and ideology:
        return (interest, ideology)
    return None


def _persona_cell_weights(personas: list[dict] | None) -> dict[str, int]:
    """응답자 목록 → {셀 라벨: 인원}. 정치 블록 표 마진 정합의 가중치다.

    셀 정보가 없는 응답자는 세지 않는다(그들은 표의 셀 평균 행을 쓴다).
    """
    weights: dict[str, int] = {}
    for persona in personas or []:
        cell = persona_cell(persona)
        if cell:
            weights[cell] = weights.get(cell, 0) + 1
    return weights


def _apply_party_balance(ctx: GenerationContext, q: dict, probs: dict,
                         persona: dict | None):
    """정당 지지 문항의 셀 단위 군소정당 상한 배선 (4차 ①-A).

    - 정당 지지 문항이 아니면 아무것도 하지 않는다 ((probs, None)).
    - 문항별 트래커를 ctx.party_balancers[qid]에 두고 셀 누적을 이어간다
      (배치는 5명 단위라 호출 사이에 누적이 유지되어야 셀 상한이 된다).
    - probs 원본은 수정하지 않는다 (트래커가 새 dict 반환).
    - 학습된 분포로 샘플링하는 경로는 LLM 추정이 없어 보정 대상이 아니다
      (이 함수를 부르지 않는다).
    """
    if getattr(ctx, "respondent_mode", "adult") == "youth":
        # 청소년 모드(#15): 정당 지지 축이 없어 셀 정보가 전부 None으로
        # 묶이고, 누적 상한이 성인 기준을 조용히 적용하게 된다 → 차단.
        return probs, None
    if not is_party_question(q):
        return probs, None
    qtype = get_question_type(q["type"])
    balancers = getattr(ctx, "party_balancers", None)
    if balancers is None:
        balancers = ctx.party_balancers = {}
    qid = q.get("id")
    tracker = balancers.get(qid)
    if tracker is None:
        tracker = PartyBalanceTracker(options=qtype.options_for(q),
                                      cap=MINOR_PARTY_CAP)
        balancers[qid] = tracker
    out, info = tracker.apply(probs, _party_cell(persona))
    log = getattr(ctx, "party_balance_log", None)
    if log is None:
        log = ctx.party_balance_log = []
    log.append(info)
    return out, info


def estimate_reserve_targets(ctx: GenerationContext,
                             questions: list[dict] | None
                             ) -> tuple[dict, dict]:
    """문항별 유보 목표를 무페르소나 별도 추출로 정한다 (9차).

    앱의 정치 블록 '마진 별도 추출'(이슈 #66)과 같은 설계다 — 표·페르소나와
    분리해 모집단 모수를 먼저 정하고, 그 목표를 개인 보정의 기준값으로 쓴다.
    `RESERVE_TARGET_SAMPLES`회 독립 추정해 문항별로 **큰 값**을 쓴다(유보는
    과소보다 과대가 안전 — `combine_reserve_targets` 참고).

    실패해도 실행을 죽이지 않는다. 빈 목표를 돌려주면 호출부는 기존 티어
    고정 상한으로 그대로 동작한다(동작 불변 폴백).

    Returns:
        (targets, info) — targets는 {qid: 비중}. info는 계측 dict.
    """
    info: dict = {"적용": False, "호출": 0, "오류": "",
                  "목표": {}, "불일치": {}}
    qs = target_questions(questions)
    if not qs:
        info["사유"] = "대상 문항 없음"
        return {}, info
    rows: list[dict] = []
    for i in range(max(1, RESERVE_TARGET_SAMPLES)):
        try:
            prompt = build_reserve_target_prompt(qs, variant=i)
            raw = cached_generate(ctx, prompt)
            rows.append(parse_reserve_targets(raw, qs))
            info["호출"] = int(info["호출"]) + 1
        except Exception as e:      # 한 회차 실패는 나머지 회차로 메꾼다
            info["오류"] = (str(e) or type(e).__name__)[:200]
    if not rows:
        info["사유"] = "별도 추출 전부 실패"
        return {}, info
    targets, combine = combine_reserve_targets(rows, qs)
    info.update(combine)
    info["적용"] = bool(targets)
    if not targets:
        info["사유"] = "유보 보기 질량을 읽지 못함"
    return targets, info


def _apply_cap_for_respondent(ctx: GenerationContext, q: dict,
                              probs: dict, level: str | None):
    """응답자별 유보 상한 배선 (C3 + 4차 ②).

    두 상한을 한 번에 적용한다(질량 보존·로그 1건):
      - **순수 유보**: 관심도 "낮음"만 (C3 현행). 다른 수준은 순수 유보 상한 없음.
      - **복합 라벨**(중도+유보 한 보기): **전 관심도** — COMPOSITE_CAP_BY_LEVEL
        (티어 값의 단일 출처는 reserve_cap.py). 보기 라벨이 683/684 Q1처럼
        '어느 쪽도 아니다 / 잘 모르겠다(의견 유보)'인 경우다.
      - **정당 지지 문항은 상한 경로에서 제외**(이슈 #68) — 무당은 실제 응답
        범주이고, 이 문항의 무당은 표/마진 목표와 군소정당 상한이 다룬다.
        호출부에 (probs, None)을 돌리고 로그도 남기지 않는다(예전에는 호출만
        하고 `only_nonopinion_substantive`로 거절돼, 그 로그가 "상한이 무당을
        눌렀다"로 오독됐다). 역할 판정은 party_balance.is_party_question.

    10차(이슈 #72)에서 바뀐 점: 9차는 문항별 목표를 이 함수의 상한 **수준**으로
    걸었는데, 유보를 확률 단계에서 깎으면 초과분이 그 응답자의 실질 비율대로
    재배분되어 문항의 의견 비율이 흔들렸다(저관여 층이 더 중도적). 그래서 이
    함수는 **8차 동작으로 되돌리고**, 문항별 목표는 생성 후 집계 단계의
    `core/reserve_alloc.allocate_reserve`(유보 비율 정규화)가 쓴다.

    상한 대상(순수·복합)이 없는 문항·수준은 (probs, None)을 반환하고 로그도
    남기지 않는다 — 기존 배선 계약(낮음만 로그)을 유지하기 위함이다.
    """
    qtype = get_question_type(q["type"])
    options = qtype.options_for(q)
    if getattr(ctx, "respondent_mode", "adult") == "youth":
        # 청소년 모드(#15): 관심도가 None이라 cap_for_level(None)이
        # 기본 유보 상한(reserve_cap.DEFAULT_RESERVE_CAP)을 조용히 걸게 된다.
        return probs, None
    if is_party_question(q):
        # 이슈 #68: 정당 지지 문항은 유보 상한 경로에서 **아예 빠진다**.
        # 무당·유보는 실제 응답 범주이고, 이 문항의 무당은 표/마진 목표와
        # 군소정당 상한이 다룬다. 예전에는 호출은 하되 `only_nonopinion_
        # substantive`로 거절되어 로그만 쌓았고(7차 133건), 그 줄이
        # "유보 상한이 무당을 눌렀다"로 오독됐다(6차·7차 기록). 동작은 같고
        # 계측만 정직해진다.
        return probs, None
    pure_cap = cap_for_level("낮음") if level == "낮음" else NO_CAP
    composite_cap = None
    target = None
    base_cap = None
    if composite_labels(options):
        base_cap = composite_cap_for_level(level)
        composite_cap = base_cap
        # 15차 — 정책 평가 문항(2점·재질문 없음)의 복합 라벨은 **실제 응답
        # 범주**다. 같은 실행에서 따로 추정한 문항별 유보 목표가 티어 상한보다
        # 크면, 상한이 목표 아래로 눌러 달성 가능한 실현 유보의 천장을 잠근다.
        # 그래서 이 유형만 상한을 목표 아래로 내리지 않는다(상한의 하한 = 목표).
        # 판별이 안 되거나(일반 문항) 목표가 없으면 기존 티어 상한 그대로다.
        try:
            if (classify_reserve_profile(q)
                    == RESERVE_PROFILE_POLICY_EVALUATION):
                target = (getattr(ctx, "reserve_targets", None) or {}).get(
                    str(q.get("id")))
        except Exception:      # 판별 실패는 기존 동작(티어 고정) 유지
            target = None
        composite_cap = cap_with_target_floor(composite_cap, target)
    if pure_cap >= NO_CAP and composite_cap is None:
        return probs, None
    capped, info = apply_reserve_cap(probs, options, pure_cap,
                                     composite_cap=composite_cap)
    if info is not None and target is not None and base_cap is not None \
            and composite_cap > base_cap + 1e-12:
        # 계상 — 목표 하한이 상한을 **실제로 올린** 경우만 남긴다. 목표가 티어
        # 상한보다 낮아 아무것도 바뀌지 않은 건은 세지 않는다(오해 방지).
        info["목표 하한"] = round(float(composite_cap), 6)
    log = getattr(ctx, "cap_log", None)
    if log is None:
        log = ctx.cap_log = []
    log.append(info)
    return capped, info


# 한 번의 분포추출 호출에 담을 문항 수.
# 문항이 많은 설문(예: 33문항)을 한 호출에 다 물으면 응답 JSON이 모델의 출력
# 한도를 넘어 일부 응답자만 돌아온다 — 실제로 서울대공원 33문항 설문에서
# "LLM이 5건 요청에 1건을 반환했습니다"로 생성이 중단됐다(2026-12-05).
# 문항을 나눠 호출하고 응답자별로 합치면 같은 분포 추출을 문항 수와 무관하게
# 끝낼 수 있다. 6문항 × 5명이면 한 호출 출력이 4~5천 토큰 수준이다.
DIST_QUESTIONS_PER_CALL = 6


def _build_dist_prompt(choice_questions: list[dict],
                       persona_texts: list[str],
                       anchor_conditional: bool = False,
                       question_rag_blocks: Mapping[str, str] | None = None) -> str:
    """Prolific 연구팀(Gordon et al., 2026) 방식: 강제 단일 응답이 아닌 보기별 선택 확률분포를 추출.

    `question_rag_blocks`(옵트인, 기본 None)는 `core.question_rag`가 문항별로
    검색한 근거 블록 `{문항 id: 블록 문자열}`이다. 주어지면 **해당 문항 본문
    바로 아래에만** 붙인다(공용 블록처럼 프롬프트 맨 앞에 두지 않는다 — 무관
    문항 오염 실증). None/빈 값이면 기존과 바이트 동일한 프롬프트를 만든다.
    """
    profiles = "\n".join(f"{i + 1}. {t}" for i, t in enumerate(persona_texts))
    lines = []
    for q in choice_questions:
        fragment = get_question_type(q["type"]).dist_prompt_fragment(q)
        rag_block = (question_rag_blocks or {}).get(str(q.get("id")))
        if rag_block:
            fragment = f"{fragment}\n{rag_block}"
        lines.append(fragment)
    qblock = "\n".join(lines)
    anchor_note = ""
    if anchor_conditional:
        anchor_note = """
[앵커 조건]
각 응답자 프로필에 표시된 앵커 답변(지지정당·이념 성향)을 조건으로 삼아,
각 문항의 보기별 선택 확률은 조건부 확률 P(보기 | 앵커 답변)로 추정하세요.
앵커 답변과 모순되는 보기에는 낮은 확률을 주고, 앵커 답변과 일관된
보기에는 높은 확률을 주세요. 앵커 답변이 없는 응답자는 이 조건을 무시하세요.
"""
    return f"""당신은 설문조사 응답 분포 추정 전문가입니다.
각 응답자 프로필을 보고, 각 문항의 보기별 선택 확률(0~1 사이 실수)을 추정하세요.
특정 보기를 하나로 찍지 말고 반드시 확률분포 형태로 답하세요.

[응답자 프로필]
{profiles}

[문항]
{qblock}
{anchor_note}
[출력 형식]
JSON 배열로만 출력하세요. 설명이나 코드펜스 없이 아래 형식 그대로:
[{{"Q1": {{"보기1": 0.5, "보기2": 0.3}}, "Q3": {{"전혀 그렇지 않다": 0.1, ...}}}}, ...]
- 키는 문항 번호를 그대로 사용하세요.
- 단일선택/리커트는 한 문항의 확률 합이 1이 되게 하세요.
- 다중선택은 보기마다 독립적인 선택 확률(합이 1이 아니어도 됨)을 주세요.
- 프로필(연령·직업·지역 등)에 따라 현실적인 차이를 반영하세요."""


def build_dist_prompt(ctx: GenerationContext,
                      choice_questions: list[dict],
                      persona_texts: list[str],
                      anchor_conditional: bool = False,
                      question_rag_blocks: Mapping[str, str] | None = None) -> str:
    """분포추출 프롬프트 + 청소년 모드 변형 블록 (#32) + 문항별 RAG 근거(옵트인).

    청소년 모드(`ctx.respondent_mode == "youth"`)이고 변형이 off가
    아닐 때만, `_build_dist_prompt` 결과 뒤에 **빈 줄 하나**를 두고
    블록을 붙인다. 그 외(성인·청소년 off)는 `_build_dist_prompt`와
    문자열이 **바이트 동일**하다 — 성인 경로 무변경을 테스트로 고정한다
    (ADULT_GOLDEN_SHA256은 fake LLM이 프롬프트를 무시해 프롬프트
    변경을 잡지 못한다).

    `question_rag_blocks`(기본 None)는 문항별 RAG 근거 블록으로, 성인
    경로에서만 각 문항 아래에 붙는다. 기본값 None/빈 dict이면 프롬프트는
    기존과 바이트 동일하다(14·15차 경로 및 685·684·680호 출력 변화 0건).

    변형은 `ctx.youth_prompt_variant`에서 읽는다. 등록되지 않은
    값이면 youth_prompt_block이 ValueError를 낸다(조용히 기준선으로
    돌지 않는다).
    """
    adult = getattr(ctx, "respondent_mode", "adult") != "youth"
    prompt = _build_dist_prompt(
        choice_questions, persona_texts, anchor_conditional,
        question_rag_blocks=question_rag_blocks if adult else None)
    macro = getattr(ctx, "macro_result", None) or {}
    macro_block = macro.get("block")
    if macro_block and getattr(ctx, "respondent_mode", "adult") != "youth":
        # 13차: 지표 사실 블록은 프롬프트 맨 앞에 둔다(지시문 아님 —
        # 마지막 줄이 "특정 보기를 고르라는 지시가 아닙니다"로 끝난다).
        prompt = f"{macro_block}\n\n{prompt}"
    if getattr(ctx, "respondent_mode", "adult") != "youth":
        return prompt
    block = youth_prompt_block(getattr(ctx, "youth_prompt_variant", "off"))
    if not block:
        return prompt
    return f"{prompt}\n\n{block}"


def _build_open_prompt(open_questions: list[dict],
                       persona_texts: list[str]) -> str:
    profiles = "\n".join(f"{i + 1}. {t}" for i, t in enumerate(persona_texts))
    lines = [get_question_type(q["type"]).prompt_fragment(q) for q in open_questions]
    qblock = "\n".join(lines)
    return f"""당신은 설문조사 가상 응답자 시뮬레이터입니다.
아래 {len(persona_texts)}명의 응답자가 주관식 문항에 답한 것처럼 응답을 생성하세요.

[응답자 프로필]
{profiles}

[주관식 문항]
{qblock}

[출력 형식]
JSON 배열로만 출력하세요. 설명이나 코드펜스 없이 아래 형식 그대로:
[{{"Q5": "..."}}, ...]
- 키는 문항 번호를 그대로 사용하세요.
- 구어체 1-2문장, 각 응답자의 프로필에 맞는 자연스러운 말투로 작성하세요.
- 모든 응답자가 비슷하게 답하지 마세요."""


# ----------------------------------------------------------------------------
# Strategy 베이스
# ----------------------------------------------------------------------------
class GenerationStrategy(ABC):
    name: str = ""
    label: str = ""
    description: str = ""

    @abstractmethod
    def supports(self, q: dict, ctx: GenerationContext) -> bool:
        ...

    @abstractmethod
    def generate(self, ctx: GenerationContext, questions: list[dict],
                 personas: list[dict], rng: random.Random) -> list[dict]:
        ...

    def persona_texts(self, ctx: GenerationContext, personas: list[dict],
                      rng: random.Random) -> list[str]:
        """기본: 인구통계 페르소나. 고정밀 컨텍스트면 인터뷰 기반.

        우선순위: transcripts(고정밀) → nemotron → youth(템플릿) → manual.
        Nemotron이면 personas(또는 ctx.nemotron_records)를 서술 기반
        프로필 텍스트로 합성한다.
        """
        use_t = ctx.use_precision and bool(ctx.transcripts)
        if use_t:
            return build_persona_texts(
                personas, rng, transcripts=ctx.transcripts)
        if ctx.persona_source == "nemotron":
            records = (ctx.nemotron_records if ctx.nemotron_records is not None
                       else personas)
            return build_persona_texts(
                records, rng, persona_source="nemotron",
                facets=ctx.nemotron_facets)
        if ctx.persona_source == "youth":
            # 청소년 모드(#15): 정치·직업 서술 없는 템플릿 프로필.
            return [youth_persona_to_text(p) for p in personas]
        return build_persona_texts(personas, rng)


def _make_scene_check(expected: int):
    """장면 응답 검증 클로저 — `_call_with_retry`가 형식 위반 시 재시도한다."""
    def check(parsed: list) -> None:
        validate_scenes(parsed, expected)
    return check


def _attach_youth_scenes(ctx: GenerationContext, personas: list[dict],
                         ptexts: list[str]) -> list[str]:
    """1단계 장면 생성 → 프로필 텍스트에 장면을 붙인다 (이슈 #34).

    - **배치 1콜**: personas(최대 5명)의 장면을 한 번에 만든다(개인별 호출은
      콜만 5배가 되고 정보 이득이 없다).
    - **cached_generate 경유**: 장면 호출도 `ctx.cache`에 쌓이고 배치 종료 시
      `_absorb_cache()`가 체크포인트 replay_cache에 실어, 세션이 끊겨
      재개해도 완료 배치는 장면 콜까지 캐시 적중(재호출 0)이다. 캐시 키는
      `md5(provider|model|prompt)`이고 장면 프롬프트는 personas만의 결정적
      함수라 재개 시 같은 키가 나온다.
    - **rng 미소비**: 재개 재생성의 난수 순서가 그대로 유지된다.
    - **묶음 마찰 배정**: 프롬프트에 묶음 순서(`ctx.batch_index`)를 넘겨
      정해진 한 학생에게만 가벼운 마찰을 배정한다(이슈 #42). 이슈 #50부터는
      패널 전체 기준 계획(`scene_friction_plan`)이 학교급을 돌려 정한 자리를
      넘겨 한 학교급에 몰리지 않게 한다. 묶음 순서·계획 모두 결정적이라
      재개 시 장면 캐시 키가 일치한다.
    - **조용한 폴백 없음**: 형식 위반은 ValueError → 3회 재시도, 3회 실패면
      예외로 실행을 멈춘다. 폴백으로 A와 같은 분포가 되면 조 라벨이 오염된다.
    """
    plan = getattr(ctx, "friction_slots", None)
    if plan is None:
        panel = getattr(ctx, "youth_panel", None)
        plan = scene_friction_plan(panel, getattr(ctx, "batch_size", 5)) if panel else {}
        ctx.friction_slots = plan
    slot = plan.get(int(getattr(ctx, "batch_index", 0)))
    prompt = build_scene_prompt(personas, ctx.youth_prompt_variant,
                                getattr(ctx, "batch_index", 0),
                                friction_slot=slot)
    key = _cache_key(ctx.provider_id, ctx.model, prompt)
    was_cached = key in ctx.cache
    parsed = _call_with_retry(ctx, prompt, len(personas),
                              check=_make_scene_check(len(personas)))
    scenes = validate_scenes(parsed, len(personas))
    if not was_cached:
        # 실제 LLM 호출 횟수 — 재시도까지 포함(캐시 적중은 0).
        attempts = getattr(ctx, "last_call_attempts", 1)
        ctx.scene_calls += int(attempts or 1)
    ctx.scene_lengths.extend(len(s) for s in scenes)
    ctx.batch_scene_map = {
        youth_persona_to_text(p): s for p, s in zip(personas, scenes)}
    return [f"{text}\n[하루 장면] {scene}" for text, scene in zip(ptexts, scenes)]


def _has_learned_dist(q: dict, ctx: GenerationContext) -> bool:
    info = ctx.learned.get(q["id"])
    return bool(info and info.get("dist"))


def elicit_distributions(ctx: GenerationContext, questions: list[dict],
                         ptexts: list[str], *, prompt_fn=None) -> list[dict]:
    """문항을 나눠 분포추출 호출을 돌리고, 응답자별 {문항id: 확률분포}로 합친다.

    한 호출에 문항을 모두 담으면(33문항 설문 등) 모델 출력 한도를 넘어 일부
    응답자만 돌아오고 생성이 중단된다. 문항을 ``DIST_QUESTIONS_PER_CALL``개씩
    나눠 호출하고(묶음 안에서도 모자라면 응답자를 반으로 나눠 다시 묻는다 —
    ``elicit_rows``) 응답자별로 합치면 문항 수와 무관하게 끝낼 수 있다.
    문항이 적으면 나누기 전과 똑같이 한 번만 호출한다(프롬프트도 같다).

    ``prompt_fn(questions, persona_texts)``로 프롬프트를 바꿀 수 있고(조건부
    추출 등), 없으면 표준 ``build_dist_prompt``를 쓴다. 반환값은 응답자 수와
    같은 길이다.
    """
    expected = len(ptexts)
    if not questions:
        return [{} for _ in ptexts]
    build = prompt_fn or (lambda qs, ps: build_dist_prompt(ctx, qs, ps))
    merged: list[dict] = [{} for _ in ptexts]
    for start in range(0, len(questions), DIST_QUESTIONS_PER_CALL):
        chunk = questions[start:start + DIST_QUESTIONS_PER_CALL]
        parsed = elicit_rows(ctx, ptexts,
                             lambda ps: build(chunk, ps),
                             check=_make_unmatched_check(chunk))
        for i in range(expected):
            prow = parsed[i] if isinstance(parsed[i], dict) else {}
            for q in chunk:
                if q.get("id") in prow:
                    merged[i][q["id"]] = prow[q["id"]]
    return merged


# ----------------------------------------------------------------------------
# 1) 분포학습 — 학습된 경험분포에서 직접 샘플링 (API 호출 없음)
# ----------------------------------------------------------------------------
class LearnedDistributionStrategy(GenerationStrategy):
    name = "learned"
    label = "분포학습"
    description = "업로드된 실측 데이터의 경험분포에서 직접 샘플링 (API 호출 없음)"

    def supports(self, q: dict, ctx: GenerationContext) -> bool:
        return get_question_type(q["type"]).is_choice and _has_learned_dist(q, ctx)

    def generate(self, ctx, questions, personas, rng) -> list[dict]:
        out = []
        for _ in personas:
            ans = {}
            for q in questions:
                qtype = get_question_type(q["type"])
                ans[q["id"]] = qtype.sample_from_learned(
                    q, ctx.learned[q["id"]]["dist"], rng)
            out.append(ans)
        return out


# ----------------------------------------------------------------------------
# 2) 분포추출 — Prolific 연구팀(Gordon et al., 2026) 방식 (LLM 확률분포 추출 후 샘플링)
# ----------------------------------------------------------------------------
class DistributionElicitationStrategy(GenerationStrategy):
    name = "elicitation"
    label = "분포추출"
    description = ("Prolific 연구팀(Gordon et al., 2026 pre-print) 방식: "
                   "LLM이 페르소나별 보기별 선택 확률분포를 "
                   "추정하면 샘플링 (분포 오차 35~48% 감소 보고)")

    def supports(self, q: dict, ctx: GenerationContext) -> bool:
        return get_question_type(q["type"]).is_choice and not _has_learned_dist(q, ctx)

    def generate(self, ctx, questions, personas, rng) -> list[dict]:
        ptexts = self.persona_texts(ctx, personas, rng)
        # 2단계 장면 생성(#34): `SA` 변형에서만 1단계 콜을 먼저 만들고
        # 프로필 뒤에 붙인다. 성인·다른 변형은 youth_scene_mode=False라
        # 프롬프트가 바이트 동일하다.
        if getattr(ctx, "youth_scene_mode", False):
            ptexts = _attach_youth_scenes(ctx, personas, ptexts)
        # LLM 호출 + JSON 파싱, 최대 3회 재시도 (파싱 실패도 재시도 대상)
        # 미매칭 질량 초과 시에도 check이 ValueError를 던져 재시도한다.
        # 문항이 많으면 나눠서 호출한다(DIST_QUESTIONS_PER_CALL).
        parsed = elicit_distributions(ctx, questions, ptexts)
        out = []
        for i in range(len(personas)):
            ans = {}
            prow = parsed[i] if isinstance(parsed[i], dict) else {}
            est_row: dict[str, dict[str, float]] = {}
            unm_row: dict[str, dict[str, float]] = {}
            for q in questions:
                qtype = get_question_type(q["type"])
                praw = prow.get(q["id"], {})
                probs, unmatched = qtype.probs_from_elicited(
                    q, praw if isinstance(praw, dict) else {})
                # C3 유보 상한: "낮음" 응답자에게만 적용한다.
                # probs는 응답자·문항별로 새로 계산된 dict라 공유본이
                # 없으며, est_row에는 상한 적용 후의 유효 분포를 남긴다.
                probs, _cap_info = _apply_cap_for_respondent(
                    ctx, q, probs, _interest_level(personas[i]))
                # 4차 ①-A: 정당 지지 문항이면 셀 단위 군소정당 상한을 이어서 건다.
                probs, _pb_info = _apply_party_balance(
                    ctx, q, probs, personas[i])
                est_row[q["id"]] = probs
                unm_row[q["id"]] = unmatched
                ans[q["id"]] = qtype.sample_from_elicited(q, probs, rng)
            ctx.batch_estimates.append(est_row)
            ctx.batch_unmatched.append(unm_row)
            out.append(ans)
        return out


# ----------------------------------------------------------------------------
# 3) 고정밀 — 인터뷰 트랜스크립트 기반 (스탠포드 Generative Agents 방식)
# ----------------------------------------------------------------------------
class PrecisionGenerationStrategy(DistributionElicitationStrategy):
    name = "precision"
    label = "고정밀 (인터뷰 기반)"
    description = ("스탠포드 Generative Agents 연구: 정규화 정확도 83%. "
                   "인터뷰 트랜스크립트를 페르소나 컨텍스트로 사용")

    def supports(self, q: dict, ctx: GenerationContext) -> bool:
        return (super().supports(q, ctx)
                and ctx.use_precision and bool(ctx.transcripts))

    def persona_texts(self, ctx, personas, rng) -> list[str]:
        # 고정밀 모드에서는 항상 인터뷰 발췌문 기반 (명시적 보장)
        return build_persona_texts(personas, rng, transcripts=ctx.transcripts)


# ----------------------------------------------------------------------------
# 3-2) 조건부 분포추출 — 앵커 연동 (b) 전략
# ----------------------------------------------------------------------------
# 앵커 문항(지지정당·이념 성향) 판별 키워드: 문항 내용 기준 + 문항 id 기준.
ANCHOR_TEXT_KEYWORDS = (
    "지지정당", "지지 정당", "정당",
    "이념 성향", "이념성향",
    "정치 성향", "정치성향", "정치적 성향",
)
ANCHOR_ID_KEYWORDS = ("party", "ideology", "pol_lean", "political")


def _is_anchor_question(q: dict) -> bool:
    """앵커 문항(지지정당·이념 성향) 판별: 문항 id/내용 기준."""
    qid = str(q.get("id") or "").lower()
    if any(kw in qid for kw in ANCHOR_ID_KEYWORDS):
        return True
    text = str(q.get("text") or "")
    return any(kw in text for kw in ANCHOR_TEXT_KEYWORDS)


def _render_anchor_answers(anchor_questions: list[dict],
                           answers: dict) -> str:
    """한 응답자의 앵커 답변을 'Q1(지지하는 정당은?)=더불어민주당; ...' 형태로."""
    parts = []
    for q in anchor_questions:
        parts.append(f"{q['id']}({q.get('text', '')})={answers.get(q['id'], '')}")
    return "; ".join(parts)


class ConditionalElicitationStrategy(DistributionElicitationStrategy):
    name = "conditional"
    label = "조건부 분포추출 (앵커 연동)"
    description = ("앵커 문항(지지정당·이념 성향)을 먼저 추출해 페르소나에 붙인 뒤 "
                   "나머지 문항의 앵커 조건부 확률을 2차 호출로 추정 "
                   "(문항 간 일관성 개선). 학습된 분포가 있는 문항은 "
                   "LLM 호출 없이 조건부 prior로 샘플링.")

    def supports(self, q: dict, ctx: GenerationContext) -> bool:
        # 선택형 문항 전부 (학습 분포 문항 포함 — 조건부 prior로 처리).
        # 앵커가 없는 설문이면 일반 분포추출과 동일하게 동작한다.
        # 청소년 모드(#15): 정치 앵커가 없으므로 2차 조건부 호출을 타지 않는다.
        if getattr(ctx, "respondent_mode", "adult") == "youth":
            return False
        return get_question_type(q["type"]).is_choice

    def generate(self, ctx, questions, personas, rng) -> list[dict]:
        anchors = [q for q in questions if _is_anchor_question(q)]
        rest = [q for q in questions if not _is_anchor_question(q)]
        if not anchors:
            # 앵커 없음 → 일반 분포추출과 동일
            return super().generate(ctx, questions, personas, rng)
        ptexts = self.persona_texts(ctx, personas, rng)
        # -- 1단계: 앵커 답변 추출 -----------------------------------------
        anchor_answers = self._sample_anchors(ctx, anchors, ptexts, rng,
                                              personas)
        out = [dict(a) for a in anchor_answers]
        if not rest:
            return out
        # -- 2단계: 나머지 문항 --------------------------------------------
        # 앵커 답변을 페르소나 텍스트에 부착한다. 2차 호출 프롬프트가
        # 앵커 답변을 포함하므로 캐시 키(_cache_key: provider|model|prompt)
        # 에도 앵커 답변이 포함된다.
        cond_ptexts = [
            f"{t}\n[이 응답자의 앵커 답변: "
            f"{_render_anchor_answers(anchors, anchor_answers[i])}]"
            for i, t in enumerate(ptexts)
        ]
        # 학습된 분포가 있는 문항: 조건부 prior로 샘플링 (LLM 호출 없음)
        for q in rest:
            if not _has_learned_dist(q, ctx):
                continue
            qtype = get_question_type(q["type"])
            dist = ctx.learned[q["id"]]["dist"]
            for i in range(len(personas)):
                out[i][q["id"]] = qtype.sample_from_learned(q, dist, rng)
        # 학습된 분포가 없는 문항: 2차 호출로 앵커 조건부 확률 추정
        llm_rest = [q for q in rest if not _has_learned_dist(q, ctx)]
        if llm_rest:
            try:
                parsed = elicit_distributions(
                    ctx, llm_rest, cond_ptexts,
                    prompt_fn=lambda qs, ps: _build_dist_prompt(qs, ps))
            except ValueError:
                # (a) 경량 폴백: 앵커 조건부 확률 요청을 명시한 확장
                # 프롬프트로 재시도 (2차 호출 전부 실패 시에만).
                parsed = elicit_distributions(
                    ctx, llm_rest, cond_ptexts,
                    prompt_fn=lambda qs, ps: _build_dist_prompt(
                        qs, ps, anchor_conditional=True))
            for i in range(len(personas)):
                prow = parsed[i] if isinstance(parsed[i], dict) else {}
                est_row: dict[str, dict[str, float]] = {}
                unm_row: dict[str, dict[str, float]] = {}
                for q in llm_rest:
                    qtype = get_question_type(q["type"])
                    praw = prow.get(q["id"], {})
                    probs, unmatched = qtype.probs_from_elicited(
                        q, praw if isinstance(praw, dict) else {})
                    # C3 유보 상한: "낮음" 응답자에게만 적용한다.
                    probs, _cap_info = _apply_cap_for_respondent(
                        ctx, q, probs, _interest_level(personas[i]))
                    # 4차 ①-A: 정당 지지 문항이면 셀 단위 군소정당 상한.
                    probs, _pb_info = _apply_party_balance(
                        ctx, q, probs, personas[i])
                    est_row[q["id"]] = probs
                    unm_row[q["id"]] = unmatched
                    out[i][q["id"]] = qtype.sample_from_elicited(q, probs, rng)
                ctx.batch_estimates.append(est_row)
                ctx.batch_unmatched.append(unm_row)
        return out

    def _sample_anchors(self, ctx, anchors, ptexts, rng,
                        personas: list[dict] | None = None) -> list[dict]:
        """앵커 답변 샘플링: 학습 분포가 있으면 prior로, 없으면 LLM 분포추출.

        personas를 받으면 응답자별 정치 관심도 수준을 읽어 C3 유보 상한을
        앵커 문항에도 적용한다. personas가 없으면 상한 없이 동작한다
        (기존 호출 호환용 기본값 None).
        """
        learned_anchors = [q for q in anchors if _has_learned_dist(q, ctx)]
        llm_anchors = [q for q in anchors if not _has_learned_dist(q, ctx)]
        out: list[dict] = [{} for _ in ptexts]
        for q in learned_anchors:
            qtype = get_question_type(q["type"])
            dist = ctx.learned[q["id"]]["dist"]
            for i in range(len(ptexts)):
                out[i][q["id"]] = qtype.sample_from_learned(q, dist, rng)
        if llm_anchors:
            parsed = _call_with_retry(
                ctx, _build_dist_prompt(llm_anchors, ptexts), len(ptexts),
                check=_make_unmatched_check(llm_anchors))
            for i in range(len(ptexts)):
                prow = parsed[i] if isinstance(parsed[i], dict) else {}
                est_row: dict[str, dict[str, float]] = {}
                unm_row: dict[str, dict[str, float]] = {}
                for q in llm_anchors:
                    qtype = get_question_type(q["type"])
                    praw = prow.get(q["id"], {})
                    probs, unmatched = qtype.probs_from_elicited(
                        q, praw if isinstance(praw, dict) else {})
                    # C3 유보 상한: "낮음" 응답자에게만 적용한다.
                    persona = (personas[i] if personas is not None
                               and i < len(personas) else None)
                    probs, _cap_info = _apply_cap_for_respondent(
                        ctx, q, probs, _interest_level(persona))
                    # 4차 ①-A: 정당 지지 문항이면 셀 단위 군소정당 상한.
                    probs, _pb_info = _apply_party_balance(
                        ctx, q, probs, persona)
                    est_row[q["id"]] = probs
                    unm_row[q["id"]] = unmatched
                    out[i][q["id"]] = qtype.sample_from_elicited(q, probs, rng)
                ctx.batch_estimates.append(est_row)
                ctx.batch_unmatched.append(unm_row)
        return out


# ----------------------------------------------------------------------------
# 3-3) 정치 블록 공동 추출 — 9셀 조건부 표 실행당 1회 추출 (4차 ①-B)
# ----------------------------------------------------------------------------
# 표가 아직 만들어지지 않았을 때와 만들기에 실패했을 때를 구분하기 위한 센티널.
_TABLE_UNSET = object()


def _estimate_overall_margin(ctx: GenerationContext, table: dict,
                             questions: list[dict],
                             weights: dict | None = None
                             ) -> tuple[dict | None, dict]:
    """표와 **분리해** 전체 응답자 정당 분포(마진)를 2회 추정한다 (이슈 #66).

    표 안의 "전체" 행은 9셀 표를 쓰는 같은 호출의 부산물이라 셀과의 일관성을
    맞추느라 눌린다. 그래서 마진만 별도 호출로 두 번 받고 보기별 중앙값을
    IPF 목표로 쓴다(표 행은 교차 확인용으로 계측에만 납긴다).

    이슈 #68: 무당·유보 보기만은 이 중앙값과 표 셀가중값의 산술평균으로
    보정한다(`blend_undecided_margin`) — 무조건부 회상은 무당을 잔여로
    계산해 과소, 셀 조건부 합은 과대 쪽으로 기울기 때문이다. 보정했을 때는
    계측의 `중앙값`이 **실제 적용 목표**가 되고 원값은 `별도 추출 중앙값`에
    남는다(5단계 표·캡션이 한 값을 가리키게 하기 위함).

    실패해도 실행을 죽이지 않는다 — (None, 계측)을 돌려주면 호출부가 표의
    "전체" 행으로 보정한다(이슈 #64 동작 유지).

    Args:
        weights: {셀: 인원} — 표 셀가중값 계산용(없으면 균등 가중).

    Returns:
        (target, info) — target이 비면 호출부가 표 행을 쓴다.
    """
    roles = (getattr(ctx, "political_roles", None)
             or detect_political_roles(questions))
    info: dict = {"적용": False, "호출": 0, "회차": [], "오류": ""}
    rows: list[dict] = []
    for i in range(max(1, MARGIN_CALL_SAMPLES)):
        try:
            prompt = build_margin_prompt(roles, questions, variant=i)
            raw = cached_generate(ctx, prompt)
            rows.append(parse_margin_row(raw, questions))
            info["호출"] = int(info["호출"]) + 1
        except Exception as e:      # 한 회차 실패는 나머지 회차로 메꿈다
            info["오류"] = (str(e) or type(e).__name__)[:200]
    if not rows:
        info["사유"] = "별도 마진 추출 2회 모두 실패"
        return None, info
    options = [str(o) for o in (table.get("party_options") or [])]
    target, combine = combine_margin_rows(rows, options)
    info.update(combine)
    info["적용"] = True
    # 이슈 #68: 무당·유보 목표 보정 — 별도 추출 중앙값과 표 셀가중의 평균.
    blended, und_info = blend_undecided_margin(
        target, cell_weighted_party(table, weights), options)
    info["무당 목표"] = und_info
    if und_info.get("적용됨"):
        info["별도 추출 중앙값"] = {o: round(float(v), 4)
                                   for o, v in target.items()}
        target = blended
        info["중앙값"] = {o: round(float(v), 4) for o, v in target.items()}
    table_row = {str(o): float(v or 0.0)
                 for o, v in (table.get("overall_party") or {}).items()}
    if table_row and target:
        total = sum(table_row.values()) or 1.0
        info["표 행 대비 최대편차"] = round(max(
            abs(float(table_row.get(o, 0.0)) / total - target.get(o, 0.0))
            for o in target), 4)
    return target, info


class BlockJointStrategy(GenerationStrategy):
    """정치 블록 공동 추출 — 관심도×이념 9셀 × (정당 → 직무·견제·전망) 표.

    정치 문항(Q2 정당 지지 + 직무·견제·전망)을 응답자별로 따로 추정하지 않고,
    실행당 1회 추출한 조건부 표에서 응답자별로 **정당을 먼저 뽑고 나머지
    정치 문항은 그 정당 블록 행에서** 뽑는다. 표는 `ctx.cache`를 거쳐 한 번만
    LLM에 요청하므로 배치(5명)마다 호출하지 않는다.

    지원 조건(`supports`) — 하나라도 어긋나면 기존 경로로 자동 폴백:
      · 정치 역할 2개 이상 + 정당 지지 역할 포함(표의 키가 정당이다)
      · 응답자 300명 이상(BLOCK_MIN_RESPONDENTS)
      · 관심도×성향 셀 정보가 부여되는 프로젝트(직접 분포 두 차원 또는 Nemotron)
      · 해당 문항이 단일선택·선택형이고, 정당 문항에 학습 분포가 없을 것

    폴백: 표 추출·검증이 3회 모두 실패하면 ConditionalElicitationStrategy로
    그 문항들을 넘긴다(예외를 밖으로 던지지 않는다 — 실행이 죽지 않는다).
    """

    name = "block_joint"
    label = "정치 블록 공동 추출"
    description = (
        "관심도×이념 9셀 × (정당 지지 → 직무·견제·전망) 조건부 표를 실행당 "
        "1회 추출해 셀마다 공유하고, 정당을 먼저 뽑아 나머지 정치 문항을 "
        "그 정당 블록 행에서 샘플링 (앵커 일관성·이념 조건화)"
    )

    TABLE_ATTEMPTS = 3

    # -- 지원 조건 ---------------------------------------------------------
    def supports(self, q: dict, ctx: GenerationContext) -> bool:
        # 청소년 모드(#16): 정치 축이 없으므로 정치 블록 공동 추출을 쓰지
        # 않는다. cells_ready·역할이 우연히 갖춰져도 표를 뽑지 않도록
        # 다른 조건보다 먼저 막는다 (성인 경로는 기본값 "adult"라 무변경).
        if getattr(ctx, "respondent_mode", "adult") == "youth":
            return False
        roles = getattr(ctx, "political_roles", None) or {}
        if not roles or not roles_are_usable(roles):
            return False
        qid = q.get("id")
        if qid not in roles:
            return False
        try:
            qtype = get_question_type(str(q.get("type") or "single"))
        except Exception:
            return False
        if not qtype.is_choice or str(q.get("type") or "single") != "single":
            return False
        try:
            n_resp = int(getattr(ctx, "n_resp", 0) or 0)
        except (TypeError, ValueError):
            n_resp = 0
        if n_resp < BLOCK_MIN_RESPONDENTS:
            return False
        if not getattr(ctx, "political_cells_ready", False):
            return False
        # 정당 문항에 학습 분포가 있으면 표를 만들 키가 없다.
        party_qids = [pq for pq, role in roles.items() if role == ROLE_PARTY]
        if any(_has_learned_dist({"id": pq}, ctx) for pq in party_qids):
            return False
        # 조건부로 쓸 문항이 하나도 남지 않으면(모두 학습 분포) 표가 무의미하다.
        cond_qids = [cq for cq, role in roles.items()
                     if role != ROLE_PARTY
                     and not _has_learned_dist({"id": cq}, ctx)]
        if not cond_qids:
            return False
        return True

    # -- 표 1회 추출 (ctx 캐시 + LLM 캐시) -----------------------------------
    def _table(self, ctx: GenerationContext, questions: list[dict]) -> dict:
        cached = getattr(ctx, "_political_block_table", _TABLE_UNSET)
        if cached is not _TABLE_UNSET:
            if cached is None:
                raise ValueError(getattr(ctx, "_political_block_error",
                                         "정치 블록 표 추출 실패"))
            return cached
        roles = (getattr(ctx, "political_roles", None)
                 or detect_political_roles(questions))
        try:
            prompt = build_block_prompt(roles, CELL_LABELS, questions)
        except Exception as e:  # 문항 구조가 이상해도 실행을 죽이지 않는다
            ctx._political_block_table = None
            ctx._political_block_error = f"프롬프트 생성 실패: {e}"
            raise ValueError(ctx._political_block_error) from None
        key = _cache_key(ctx.provider_id, ctx.model, prompt)
        last_err: ValueError | None = None
        for attempt in range(self.TABLE_ATTEMPTS):
            if attempt > 0:
                # 캐시된 잘린 응답을 그대로 다시 파싱하지 않도록 지운다.
                ctx.cache.pop(key, None)
            try:
                raw = cached_generate(ctx, prompt)
                table = parse_block_table(raw, CELL_LABELS, questions)
            except Exception as e:
                # 표 추출·검증·프로바이더 오류 — 재시도 후 기존 경로 폴백.
                last_err = ValueError(str(e) or type(e).__name__)
                ctx.last_call_attempts = attempt + 1
                continue
            ctx.last_call_attempts = attempt + 1
            table["attempts"] = attempt + 1
            ctx._political_block_table = table
            return table
        ctx._political_block_table = None
        ctx._political_block_error = str(last_err)
        ctx.last_call_attempts = self.TABLE_ATTEMPTS
        raise ValueError(str(last_err))

    # -- 계측 로그 ----------------------------------------------------------
    @staticmethod
    def _init_log(ctx: GenerationContext, table: dict) -> dict:
        log = getattr(ctx, "political_block_log", None)
        if isinstance(log, dict) and log.get("used"):
            return log
        log = {
            "used": True,
            "status": "사용",
            "attempts": int(table.get("attempts") or 0),
            "cells": len(table.get("cell_labels") or CELL_LABELS),
            "respondents": 0,
            "cell_fallback": 0,
            "block_counts": {},
            "party_dist": {cell: dict(row["party"])
                           for cell, row in table["cells"].items()},
            "direction": dict(table.get("direction") or {}),
            "margin": dict(table.get("margin_reconcile") or {}),
            "margin_estimation": dict(table.get("margin_estimation") or {}),
            "error": "",
            "table": table,
        }
        ctx.political_block_log = log
        return log

    def _record_fallback(self, ctx: GenerationContext, err) -> None:
        log = getattr(ctx, "political_block_log", None)
        if isinstance(log, dict) and log.get("used"):
            # 이미 표가 만들어진 실행 — 폴백 정보로 덮어쓰지 않는다.
            return
        ctx.political_block_log = {
            "used": False,
            "status": "추출 실패 → 기존 경로(conditional)",
            "attempts": self.TABLE_ATTEMPTS,
            "cells": len(CELL_LABELS),
            "respondents": 0,
            "cell_fallback": 0,
            "block_counts": {},
            "party_dist": {},
            "direction": {},
            "margin": {},
            "margin_estimation": {},
            "error": str(err),
            "table": None,
        }

    # -- 생성 ---------------------------------------------------------------
    def generate(self, ctx, questions, personas, rng) -> list[dict]:
        active = [q for q in questions if self.supports(q, ctx)]
        if not active:
            return [{} for _ in personas]
        try:
            table = self._table(ctx, active)
        except ValueError as e:
            # 자동 폴백: 앵커 연동 조건부 경로로 넘긴다(기존 동작).
            self._record_fallback(ctx, e)
            return ConditionalElicitationStrategy().generate(
                ctx, active, personas, rng)
        # 이슈 #64: 표의 셀별 정당 행을 실제 응답자 셀 비중으로 가중해
        # 전체(마진) 행에 맞춘다 — 총합이 검증되지 않은 표가 Q2를 결정해
        # 정당 방향이 뒤집히는 것을 막는다.
        # 이슈 #66: 목표 마진은 표 행이 아니라 **별도 추출 2회 중앙값**을 쓴다
        # (표 행은 셀과의 일관성에 눌린 값이다). 추출이 실패하면 표 행으로
        # 폴백해 #64 동작을 그대로 유지한다.
        margin_target, margin_est = _estimate_overall_margin(
            ctx, table, active, _persona_cell_weights(personas))
        table = dict(table)
        table["margin_estimation"] = margin_est
        try:
            table, _margin_info = reconcile_party_margin(
                table, _persona_cell_weights(personas), target=margin_target)
        except Exception as e:          # 보정 실패해도 실행은 죽이지 않는다
            table = dict(table)
            table["margin_reconcile"] = {"적용": False,
                                         "사유": f"보정 실패: {e}"}
        log = self._init_log(ctx, table)
        qmap = {q["id"]: q for q in active}
        out: list[dict] = [{} for _ in personas]
        for i, persona in enumerate(personas):
            level = _interest_level(persona)

            def adjust(qid, probs, _persona=persona, _level=level):
                """상한 배선 — ①-A(군소)·②(복합/순수 유보)를 표 위에 그대로 건다."""
                q = qmap.get(qid)
                if q is None:
                    return probs
                probs, _cap_info = _apply_cap_for_respondent(
                    ctx, q, probs, _level)
                probs, _pb_info = _apply_party_balance(
                    ctx, q, probs, _persona)
                return probs

            res = sample_from_block(table, persona_cell(persona), rng,
                                    adjust=adjust)
            est_row: dict[str, dict[str, float]] = {}
            unm_row: dict[str, dict[str, float]] = {}
            for qid, ans in res["answers"].items():
                out[i][qid] = ans
                est_row[qid] = res["probs"].get(qid, {})
                unm_row[qid] = {}
            ctx.batch_estimates.append(est_row)
            ctx.batch_unmatched.append(unm_row)
            log["respondents"] = int(log.get("respondents") or 0) + 1
            if res.get("cell_fallback"):
                log["cell_fallback"] = int(log.get("cell_fallback") or 0) + 1
            block_counts = log.setdefault("block_counts", {})
            block = str(res.get("block") or "")
            block_counts[block] = int(block_counts.get(block, 0)) + 1
        return out


# ----------------------------------------------------------------------------
# 4) 주관식 — LLM 배치 생성
# ----------------------------------------------------------------------------
class OpenEndedGenerationStrategy(GenerationStrategy):
    name = "open_ended"
    label = "주관식 생성"
    description = "LLM 배치 호출로 주관식 답변 생성"

    def supports(self, q: dict, ctx: GenerationContext) -> bool:
        return not get_question_type(q["type"]).is_choice

    def generate(self, ctx, questions, personas, rng) -> list[dict]:
        ptexts = self.persona_texts(ctx, personas, rng)
        # LLM 호출 + JSON 파싱, 최대 3회 재시도 (파싱 실패도 재시도 대상)
        # 주관식 값은 문자열이라 미매칭 check은 사실상 no-op이다.
        # 출력 한도로 행이 모자라면 응답자를 나눠 다시 묻는다(elicit_rows).
        parsed = elicit_rows(
            ctx, ptexts, lambda ps: _build_open_prompt(questions, ps),
            check=_make_unmatched_check(questions))
        out = []
        for i in range(len(personas)):
            ans = {}
            prow = parsed[i] if isinstance(parsed[i], dict) else {}
            for q in questions:
                qtype = get_question_type(q["type"])
                if q["id"] in prow:
                    ans[q["id"]] = qtype.parse_response(q, prow[q["id"]])
            out.append(ans)
        return out


# ----------------------------------------------------------------------------
# 레지스트리
# ----------------------------------------------------------------------------
STRATEGY_REGISTRY: dict[str, GenerationStrategy] = {}


def register_strategy(strategy: GenerationStrategy) -> GenerationStrategy:
    """새 생성 전략 등록. 사용법: register_strategy(MyStrategy())."""
    if not strategy.name:
        raise ValueError(f"{type(strategy).__name__}.name 이 비어 있습니다.")
    STRATEGY_REGISTRY[strategy.name] = strategy
    return strategy


def get_strategy(name: str) -> GenerationStrategy:
    try:
        return STRATEGY_REGISTRY[name]
    except KeyError:
        raise UnknownStrategyError(
            f"알 수 없는 생성 전략: '{name}'. "
            f"등록된 전략: {sorted(STRATEGY_REGISTRY)}"
        ) from None


def select_strategy(q: dict, ctx: GenerationContext,
                    order: list[str] | None = None) -> GenerationStrategy:
    """문항에 적용할 전략을 우선순위대로 선택."""
    for name in (order or STRATEGY_ORDER):
        strategy = STRATEGY_REGISTRY.get(name)
        if strategy is not None and strategy.supports(q, ctx):
            return strategy
    raise UnknownStrategyError(
        f"문항 {q.get('id')}에 적용 가능한 전략이 없습니다. "
        f"(유형: {q.get('type')})"
    )


register_strategy(LearnedDistributionStrategy())
register_strategy(PrecisionGenerationStrategy())
register_strategy(BlockJointStrategy())
register_strategy(ConditionalElicitationStrategy())
register_strategy(DistributionElicitationStrategy())
register_strategy(OpenEndedGenerationStrategy())

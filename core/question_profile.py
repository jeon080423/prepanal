"""문항 쟁점 유형 판별 — 14차 캘리브레이션 (피주임, 이슈 #109).

## 왜 필요한가

13차 갤럽 685호 300명 홀드아웃에서 유보 목표가 문항 유형에 따라 다르게
작동했다. 네 문항(Q1·Q3·Q4·Q5)의 보기 구조는 같다 — 긍정 평가 / 부정 평가 /
'어느 쪽도 아니다 / 잘 모르겠다(의견 유보)'. 그런데 실측 유보는 대통령
직무 평가가 10%인데 분야별 정책 평가(경제·부동산·복지)는 17~20%였다.

- **별도 추출은 네 문항 모두 낮았다**: 7 / 8 / 8 / 10%. 추출 프롬프트가
  "유보를 잔여로 계산하지 말라"고 지시해도, 모델은 2점 평가 문항에서
  중도·모름의 크기를 작게 본다.
- **생성 결과의 실현 유보(정규화 전)는 이 유형에서 수준이 맞았다**:
  10.3 / 13.0 / 22.7 / 19.7% vs 실측 10 / 17 / 19 / 20%. 문항별 오차는
  있으나 평균은 실측 평균과 거의 같다. 반대로 684호 대통령 직무 평가는
  실현 15.3% vs 실측 10%로 과대였다 — 실현을 그대로 믿을 수 있는 유형은
  정책 평가 쪽이다.
- **11·12차 보정이 실현을 과소 추출 쪽으로 끌어내렸다**: 보정은 추출·실현을
  0.5:0.5로 평균하고, 유보 정규화(`core/reserve_alloc.py`)가 그 목표까지
  유보를 깎는다. 실현이 실측에 가까웠던 Q4·Q5까지 목표 쪽으로 내려갔다.

그래서 이 유형에서는 적용 목표가 **생성 실현 유보 아래로 내려가지 않게**
하는 것이 손해를 줄인다(`core/reserve_target.blend_reserve_targets`의
`hold_realized_qids`). 판별이 이 모듈의 일이다.

## 판별 기준

텍스트와 보기만 본다. 벤치마크 수치를 넣지 않는다.

1. **2점 평가형**: 보기에 긍정 평가구와 부정 평가구가 함께 있다
   ('잘하고' ↔ '잘못하고').
2. **정책 수행 평가**: 문항 텍스트가 정책을 대상으로 삼는다('정책').
3. **재질문 신호가 있으면 제외**: '재질문'·'굳이 말씀하신다면'이 있는 문항은
   중도·모름을 긍정·부정으로 밀어 넣으므로 유보 구성이 다르다(직무 평가의
   표준 방식). 정책 평가로 보지 않는다.
4. **정당 지지 문항은 제외** — 무당은 실제 응답 범주이고 표·마진 목표가 다룬다.
5. 선택형이 아니거나 유보·중도 보기가 없는 문항은 판별 대상이 아니다.

판별 결과는 유보 목표·정규화 **정책의 입력으로만** 쓴다. 문항, 보기, 생성
프롬프트를 바꾸지 않는다.

## 원칙

- 순수 함수. LLM 호출·파일·전역 상태·난수 없음.
- 모르면 `general`을 돌려준다. 판별 실패가 기존 동작(11·12차)을 바꾸지
  않도록 기본값은 항상 일반이다.
"""

from __future__ import annotations

from .party_balance import is_party_question
from .question_types import get_question_type
from .reserve_cap import is_composite_label, is_reserve_option

# 유보 목표 정책 프로필
RESERVE_PROFILE_POLICY_EVALUATION = "policy_evaluation"
RESERVE_PROFILE_GENERAL = "general"

# 정책을 대상으로 삼는 문항인지 — 문항 텍스트에서만 본다.
POLICY_SUBJECT_MARKERS = ("정책",)

# 재질문 신호. 있으면 2점 척도라도 유보 구성이 다르므로 정책 평가가 아니다.
REASK_MARKERS = ("재질문", "굳이 말씀하신다면", "굳이 말씀하신다")

# 2점 평가 보기쌍. 긍정·부정이 한 보기 목록에 함께 있어야 평가형으로 본다.
POSITIVE_EVAL_MARKERS = ("잘하고", "잘한다", "잘함", "잘 수행")
NEGATIVE_EVAL_MARKERS = ("잘못하고", "잘못한다", "잘못함", "잘못 수행")


def _choice_options(q: dict) -> list[str] | None:
    """선택형 문항의 보기 목록. 선택형이 아니면 None."""
    try:
        qtype = get_question_type(str(q.get("type") or "single"))
    except Exception:
        return None
    if not getattr(qtype, "is_choice", False):
        return None
    try:
        return [str(o) for o in qtype.options_for(q)]
    except Exception:
        return None


def _has_eval_pair(options: list[str]) -> bool:
    """긍정·부정 평가구가 보기 목록에 함께 있는지."""
    positive = any(any(m in o for m in POSITIVE_EVAL_MARKERS) for o in options)
    negative = any(any(m in o for m in NEGATIVE_EVAL_MARKERS) for o in options)
    return positive and negative


def _has_reserve_option(options: list[str]) -> bool:
    """유보·중도 보기가 있는지(유보 목표가 의미를 갖는 문항인지)."""
    return any(is_reserve_option(o) or is_composite_label(o) for o in options)


def classify_reserve_profile(q: dict) -> str:
    """문항 → 유보 목표 정책 프로필.

    Args:
        q: 문항 dict(`id`, `text`, `type`, `options`).

    Returns:
        `RESERVE_PROFILE_POLICY_EVALUATION` 또는 `RESERVE_PROFILE_GENERAL`.

    정책 수행 평가(2점 척도, 재질문 없음)만 정책 평가로 본다. 판별에 필요한
    정보가 없거나 하나라도 조건을 벗어나면 일반으로 돌려준다 — 판별 실패가
    기존 동작을 바꾸지 않게 하기 위함이다.
    """
    if not isinstance(q, dict):
        return RESERVE_PROFILE_GENERAL
    text = str(q.get("text") or "")
    if any(m in text for m in REASK_MARKERS):
        return RESERVE_PROFILE_GENERAL
    if not any(m in text for m in POLICY_SUBJECT_MARKERS):
        return RESERVE_PROFILE_GENERAL
    try:
        if is_party_question(q):
            return RESERVE_PROFILE_GENERAL
    except Exception:
        return RESERVE_PROFILE_GENERAL
    options = _choice_options(q)
    if not options:
        return RESERVE_PROFILE_GENERAL
    if not _has_eval_pair(options):
        return RESERVE_PROFILE_GENERAL
    if not _has_reserve_option(options):
        return RESERVE_PROFILE_GENERAL
    return RESERVE_PROFILE_POLICY_EVALUATION


def reserve_profiles(questions: list[dict] | None) -> dict[str, str]:
    """문항 목록 → {문항 id: 프로필}. id가 없는 문항은 건너뛴다."""
    out: dict[str, str] = {}
    for q in questions or []:
        if not isinstance(q, dict):
            continue
        qid = str(q.get("id") or "")
        if not qid:
            continue
        out[qid] = classify_reserve_profile(q)
    return out


def policy_evaluation_qids(questions: list[dict] | None) -> list[str]:
    """문항 목록에서 정책 평가 프로필 문항의 id만 순서대로.

    `core/reserve_target.blend_reserve_targets(hold_realized_qids=…)`의
    인자로 그대로 넘길 수 있는 형태다.
    """
    profiles = reserve_profiles(questions)
    return [qid for qid, prof in profiles.items()
            if prof == RESERVE_PROFILE_POLICY_EVALUATION]

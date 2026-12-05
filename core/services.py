"""서비스 레이어 (core/services.py)


app.py(UI)는 이 서비스들만 호출한다. 비즈니스 로직은 전부 여기(와 core/*)에.

향후 REST API를 만들 때도 같은 서비스를 재사용하면 된다.

"""
from __future__ import annotations

import base64
import copy
import hashlib
import io
import json
import math
import random
import re
import unicodedata
import zlib

import pandas as pd
from config import (DEFAULT_BATCH_SIZE, METHODOLOGY_NOTE, MULTI_SEP,
                    NEMOTRON_EXTRACT_SIZE, NEMOTRON_EXTRACT_VERSION,
                    PERSONA_SOURCES, POLITICAL_IDEOLOGY_DIM,
                    POLITICAL_INTEREST_DIM, POLITICAL_INTEREST_SOURCE,
                    QUESTIONNAIRE_PARSE_CHUNK_CHARS,
                    QUESTIONNAIRE_PARSE_OVERLAP_CHARS, SAMPLE_Q_PATH,
                    STRATEGY_ORDER, YOUTH_MODE_LABEL, YOUTH_PROFILE_DIM_ORDER,
                    YOUTH_PROMPT_VARIANTS, YOUTH_SOURCE_NOTE)
from .cross_quota import (CROSS_QUOTA, IDEOLOGY_LEVELS, IDEOLOGY_SOURCE,
                          INTEREST_LEVELS, JOINT_SOURCE)
# 진단·표시 헬퍼 (PR 4차 ③의 format_execution_summary). 알파벳 순서를 지켜
# 다른 PR의 같은 구역 import 삽입과 충돌하지 않게 한다.
from .diagnostics import (format_execution_summary, format_political_block,
                          format_reserve_target)
from .macro_context import build as build_macro_context
from .macro_context import summarize_macro_context
from .persona import (attach_political_axes, load_nemotron_extract,
                      sample_nemotron_personas, sample_persona,
                      sample_political_axes_pair, sample_political_interest)
from .party_balance import (format_party_balance, summarize_party_balance)
from .political_block import (detect_political_roles, has_political_cells,
                              summarize_political_block)
from .question_profile import policy_evaluation_qids
from .question_types import get_question_type
from .reserve_cap import summarize_cap_log
from .reserve_alloc import allocate_reserve, format_reserve_alloc
from .reserve_target import blend_reserve_targets, realized_reserve_shares
from .strategies import (GenerationContext, estimate_reserve_targets,
                         get_strategy, select_strategy)
from .youth_persona import (sample_youth_personas, youth_persona_to_text,
                            youth_profile_columns)
from .youth_prompt import (is_scene_variant, normalize_youth_prompt_variant,
                           scene_friction_plan)

# ----------------------------------------------------------------------------
# 설문 문항 관리
# ----------------------------------------------------------------------------
class QuestionnaireService:
    @staticmethod
    def new_question_id(questions: list[dict]) -> str:
        nums = [int(q["id"][1:]) for q in questions
                if q["id"].startswith("Q") and q["id"][1:].isdigit()]
        return f"Q{(max(nums) + 1) if nums else 1}"

    @staticmethod
    def question_summary(q: dict) -> str:
        qtype = get_question_type(q["type"])
        note = qtype.summary_note(q)
        label = f"{qtype.label} · {note}" if note else qtype.label
        base = f"{q['id']}. {q['text']} ({label})"
        if qtype.needs_options and q.get("options"):
            base += " — " + ", ".join(qtype.options_for(q))
        if q.get("branching"):
            base += " ⤷분기"
        return base

    @staticmethod
    def validate_question(q: dict) -> list[str]:
        """문항 유효성 검사. 오류 메시지 목록 (빈 리스트 = 유효)."""
        return get_question_type(q["type"]).validate(q)

    @staticmethod
    def load_sample_questions() -> list[dict]:
        return json.loads(SAMPLE_Q_PATH.read_text(encoding="utf-8"))

# ----------------------------------------------------------------------------
# 분포 학습
# ----------------------------------------------------------------------------
class LearningService:
    @staticmethod
    def _match_column(df: pd.DataFrame, q: dict) -> str | None:
        """엑셀 컬럼을 문항에 매칭: 문항 텍스트 일치 → Q번호 일치 순."""
        cols = list(df.columns)
        if q["text"] in cols:
            return q["text"]
        if q["id"] in cols:
            return q["id"]
        qid_lower = q["id"].lower()
        for c in cols:
            if str(c).strip().lower() == qid_lower:
                return c
        return None

    def learn_distributions(self, df: pd.DataFrame,
                            questions: list[dict]) -> dict:
        """실제 응답 엑셀에서 문항별 응답 분포를 추출한다.


        Returns: {qid: {"matched_col": str, "type": str,
                         "dist": {option: prob}, "n": int}}

        주관식은 분포 없이 n만 기록한다.

        """
        learned: dict = {}
        for q in questions:
            qtype = get_question_type(q["type"])
            col = self._match_column(df, q)
            if col is None:
                continue
            series = df[col].dropna()
            n = len(series)
            if n == 0:
                continue
            dist = qtype.learn_distribution(q, series)
            if dist is None:
                continue
            learned[q["id"]] = {
                "matched_col": str(col),
                "type": q["type"],
                "dist": {str(k): float(v) for k, v in dist.items()},
                "n": n,
            }

        return learned


# ----------------------------------------------------------------------------

# 분기(branching) 적용 — 생성 단계 스킵 로직

# ----------------------------------------------------------------------------

# branching 필드는 자유 서술 문자열이다(예: "문3에서 ① 응답 시 문5로 이동",
# "문2의 ② 응답자만 응답"). 파싱·편집 단계에서는 표시만 되고 생성 단계에서는
# 전혀 쓰이지 않았다 — 그래서 Q12(동반인원)가 공란인데도 Q13(동반 유형)에
# 전원이 응답하는 오류가 실제 데이터로 확인됐다.
#
# 생성은 전략별 그룹으로 나뉘어 문항 단위로 독립 수행되므로(각 전략은 branching을
# 모른다), 분기는 모든 전략 결과가 합쳐지는 단일 지점인
# GenerationService.generate_responses()에서 생성 직후 적용한다. 전략 종류
# (학습/분포추출/고정밀/주관식)와 무관하게 동작하고, LLM 프롬프트는 건드리지
# 않는다. 해당 없음 문항은 공란("")으로 둔다 — 문항별 유효 n은 공란 제외 건수다.
#
# 지원하는 서술 패턴 (파싱이 안 되면 해당 문항은 건드리지 않는다 — 오적용
# 방지를 위해 모호한 조건은 무시하는 것이 원칙):
#   (A) 종속 조건 — "문12의 응답자만 응답", "문2의 ② 응답자만 응답",
#       "문3에서 ① 응답 시 응답": 해당 문항은 조건이 맞을 때만 답한다.
#       트리거가 없으면 "원문항에 답함(공란 아님)"이 조건이다.
#       부정 표현은 트리거 조건절 안에 있을 때만 극성을 뒤집는다
#       ("Q12가 없음이면 스킵" → Q12가 없음이 아닐 때만 답한다).
#       "…만 응답" 같은 긍정 한정이 있으면 뒤집지 않고
#       ("문12의 ② 응답자만 응답, 나머지는 스킵"의 "스킵"은 조건절이 아니다),
#       자기 문항 번호를 먼저 쓴 서술("Q13은 문12의 응답자만 응답")은
#       자기 언급을 건너뛰고 다음 언급을 원문항으로 본다.
#       파싱에 실패한 branching은 last_branch_meta["파싱 실패"]에 남긴다.
#   (B) 건너뛰기 — "문3에서 ① 응답 시 문5로 이동": 원문항의 답이 트리거와
#       맞으면 원문항과 목표 문항 사이의 문항들을 공란으로 둔다.
#       트리거가 없는 "문5로 이동"은 적용하지 않는다 (무조건 건너뛰기로
#       오독할 수 있어 무시한다).
# ----------------------------------------------------------------------------

_CIRCLED_DIGITS = {"①": 1, "②": 2, "③": 3, "④": 4, "⑤": 5,
                   "⑥": 6, "⑦": 7, "⑧": 8, "⑨": 9, "⑩": 10}

_BLANK_ANSWER_STRS = {"", "nan", "none", "null", "nat"}

# "없음" 계열 표현 — "없음/없다/없는/없어"는 같은 뜻으로 본다.
_NONE_WORDS = {"없음", "없다", "없는", "없어", "없으", "없습니다",
               "없어요", "해당없음", "해당 없음", "없"}

# 부정(스킵) 표현 — 종속 조건의 극성을 뒤집는다.
_NEGATIVE_MARKERS = ("스킵", "건너뛰", "제외", "생략", "응답하지 않",
                     "답하지 않", "넘어갑", "건너뜀")

# 긍정 한정 표현 — "…만 응답"은 조건절에 부정어가 붙어도 극성을 뒤집지 않는다.
# ("문12의 ② 응답자만 응답, 나머지는 스킵"의 "스킵"은 '나머지'를 설명할 뿐,
#  해당 문항이 답해야 할 조건 자체가 아니다.)
_POSITIVE_LIMIT_RE = re.compile(r"만\s*(?:응답|답|해당|적용)")

# 조건 연결어 — 부정어가 조건절 안에 있을 때만 극성을 뒤집는다.
# ("Q12가 없음이면 스킵"의 "이면"은 조건절, "문12의 응답자만 응답, 나머지는
#  스킵"의 "스킵" 앞에는 조건 연결어가 없어 뒤집지 않는다.)
_CONDITION_CONNECTORS = ("이면", "으면", "라면", "인 경우", "일 경우",
                         "응답 시", "응답하면", "인 때", "일 때")


def _is_negative_condition(text: str) -> bool:
    """종속 조건의 극성이 부정인지 (트리거 조건절 안의 부정 표현만 본다).

    "Q12가 없음이면 스킵" → "스킵" 앞 조건절에 "이면"이 있어 True.
    "문12의 ② 응답자만 응답, 나머지는 스킵" → "만 응답" 긍정 한정이
    있어 False (서술 전체를 검사하면 정반대로 뒤집히는 오적용).
    조건절과 무관한 위치의 부정어(연결어 없음)도 False.
    """
    if _POSITIVE_LIMIT_RE.search(text):
        return False
    for marker in _NEGATIVE_MARKERS:
        idx = text.find(marker)
        if idx < 0:
            continue
        clause = text[:idx]
        if any(conn in clause for conn in _CONDITION_CONNECTORS):
            return True
    return False


def _is_blank_answer(value) -> bool:
    """공란 판정: None·빈 문자열·공백만·'nan'/'None' 등 결측 표기."""
    if value is None:
        return True
    return str(value).strip().lower() in _BLANK_ANSWER_STRS


def _normalize_answer(value) -> str:
    """답변 비교용 정규화: NFKC + 공백 정리."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(value))).strip()


def _canonical_none(value: str) -> str:
    """'없음' 계열 표현을 '없음'으로 통일한다. 아니면 정규화한 값 그대로."""
    s = _normalize_answer(value)
    return "없음" if s in _NONE_WORDS else s


def _is_zero_number(value: str) -> bool:
    """'0'·'0명'처럼 0인 숫자·금액 응답인지 (동반인원 0명 = 없음)."""
    s = str(value).strip().replace(",", "").replace(" ", "")
    for unit in ("명", "원", "개", "회", "번", "일", "시간", "분", "초", "점", "건"):
        if s.endswith(unit) and len(s) > len(unit):
            s = s[: -len(unit)]
            break
    try:
        return float(s) == 0.0
    except ValueError:
        return False


def _answer_matches(answer, trigger: str, qtype: str | None = None) -> bool:
    """원문항 답변이 트리거와 맞는지.

    단일선택·리커트 문항은 완전일치만 쓴다 — "그렇다"가 "매우 그렇다"에,
    "그렇지 않다"가 "전혀 그렇지 않다"에 부분일치로 매칭되는 오판을 막는다.
    다중선택 문항(type == "multiple")만 구분자(, / ;) 단위 토큰 포함 검사를
    쓴다 ("A, B" 형태의 답에서 트리거 "A"가 토큰 하나와 완전히 일치하면 맞음).
    "없음" 계열은 "없음/없다/없는"과 "0명"을 같은 뜻으로 본다.
    """
    ans = _normalize_answer(answer)
    trg = _normalize_answer(trigger)
    if not ans or not trg:
        return False
    ans_none = _canonical_none(ans) == "없음" or _is_zero_number(ans)
    trg_none = _canonical_none(trg) == "없음" or _is_zero_number(trg)
    if ans_none and trg_none:
        return True
    if ans == trg:
        return True
    if qtype == "multiple":
        tokens = [t.strip() for t in re.split(r"[,;]", ans)]
        return trg in [_normalize_answer(t) for t in tokens if t]
    return False


def _extract_trigger(branching: str, source_q: dict | None) -> str | None:
    """branching 서술에서 트리거(원문항의 특정 보기/답)를 뽑는다.

    우선순위: 동그라미 숫자(①→원문항 보기 1번, 서술 등장 순서) → 따옴표 안 문구 →
    원문항 보기 문구가 서술에 그대로 등장 → "없음 응답 시"처럼
    '응답 시/인 경우/이면' 바로 앞 단어. 없으면 None
    (트리거 없음 = '원문항에 답함'이 조건).
    동그라미 숫자가 있는데 보기와 연결이 안 되면 None을 반환한다
    (호출부가 _has_unresolvable_trigger()로 규칙 전체를 무시한다).
    """
    text = _normalize_answer(branching)
    if source_q:
        options = [str(o) for o in source_q.get("options") or []]
        circled = [(text.index(ch), num)
                   for ch, num in _CIRCLED_DIGITS.items() if ch in text]
        if circled:
            _, num = min(circled)
            if 1 <= num <= len(options):
                return options[num - 1]
            return None
        quoted = re.search(r"[\"'「]([^\"'」]+)[\"'」]", text)
        if quoted:
            return quoted.group(1).strip()
        for opt in sorted(options, key=len, reverse=True):
            if opt and _normalize_answer(opt) in text:
                return opt
    word_m = re.search(
        r"([가-힣A-Za-z0-9]+)\s*(?:응답\s*시|응답\s*하면|인\s*경우|이면|일\s*경우)",
        text)
    if word_m:
        return word_m.group(1)
    return None


def _has_unresolvable_trigger(branching: str, source_q: dict | None) -> bool:
    """트리거를 언급했으나 보기와 연결할 수 없는지 (예: ①인데 보기 없음).

    이 경우 규칙 전체를 무시한다 — 트리거 없는 조건으로 격하하면
    '① 응답자만'이 '아무나 답함'이 되어 오적용된다.
    """
    text = _normalize_answer(branching)
    options = [str(o) for o in (source_q or {}).get("options") or []]
    for ch, num in _CIRCLED_DIGITS.items():
        if ch in text and not (1 <= num <= len(options)):
            return True
    return False


def _parse_branch_rule(q: dict,
                       questions_by_id: dict[str, dict]) -> dict | None:
    """한 문항의 branching 서술을 규칙 dict로 바꾼다. 파싱이 안 되면 None.

    {"kind": "requires" | "requires_not" | "skip_to",
     "source": 원문항 id, "trigger": 트리거 문자열 또는 None,
     "target": 목표 문항 id (skip_to만)}
    """
    branching = str(q.get("branching") or "").strip()
    if not branching:
        return None
    text = _normalize_answer(branching)
    qid = q.get("id", "")

    # (B) 건너뛰기: "문5로 이동" / "문5로 넘어감" / "문5로 건너뛰기"
    move_m = re.search(
        r"(?:문|Q)\s*(\d+)\s*(?:번\s*)?(?:으로|로)\s*(?:이동|넘어|건너뛰)", text)
    if move_m:
        target = f"Q{int(move_m.group(1))}"
        if target in questions_by_id and target != qid:
            if _has_unresolvable_trigger(text, q):
                return None
            trigger = _extract_trigger(text, q)
            if trigger is None:
                return None  # 트리거 없는 건너뛰기는 적용하지 않음
            return {"kind": "skip_to", "source": qid, "trigger": trigger,
                    "target": target, "source_type": q.get("type", "")}
        return None

    # (A) 종속 조건: 언급된 문항 중 자기 자신이 아닌 첫 번째가 원문항.
    # "Q13은 문12의 응답자만 응답"처럼 자기 번호를 먼저 쓰면 첫 매치가
    # 자기 자신이므로 건너뛰고 다음 언급을 찾는다 (첫 매치가 자기 자신이면
    # 규칙이 소실되던 오적용). 자기 자신이 아닌 첫 언급이 목록에 없으면
    # 규칙을 만들지 않는다.
    for ref_m in re.finditer(r"(?:문|Q)\s*(\d+)", text):
        source = f"Q{int(ref_m.group(1))}"
        if source == qid:
            continue
        if source not in questions_by_id:
            return None
        source_q = questions_by_id[source]
        if _has_unresolvable_trigger(text, source_q):
            return None
        trigger = _extract_trigger(text, source_q)
        kind = ("requires_not"
                if _is_negative_condition(text)
                else "requires")
        return {"kind": kind, "source": source, "trigger": trigger,
                "source_type": source_q.get("type", "")}
    return None


def _describe_branch_rule(qid: str, rule: dict) -> str:
    """규칙을 사람이 읽을 수 있는 한 줄 설명으로 바꾼다 (메타 표시용)."""
    if rule["kind"] == "skip_to":
        return (f"{rule['source']}='{rule.get('trigger')}'이면 "
                f"{rule['source']}→{rule['target']} 사이 문항 공란")
    cond = (f"{rule['source']}='{rule.get('trigger')}'"
            if rule.get("trigger") else f"{rule['source']}에 답함")
    if rule["kind"] == "requires_not":
        return f"{qid}는 {cond}가 아닐 때만 응답"
    return f"{qid}는 {cond}일 때만 응답"


def _compile_branch_rules(questions: list[dict]) -> dict:
    """문항 목록의 branching 서술을 생성 시 적용할 규칙으로 컴파일한다.

    Returns: {"requires": {qid: rule}, "skip_to": {source_qid: rule},
              "summaries": {qid: 설명},
              "unparsed": {qid: 파싱에 실패한 branching 원문}}
    — 파싱이 안 된 문항은 제외된다. "unparsed"는 적용 안 된 분기를
    last_branch_meta에 경고로 남기기 위한 것으로, 생성 후 확인용이다.
    """
    by_id = {q.get("id"): q for q in questions if q.get("id")}
    requires: dict[str, dict] = {}
    skip_to: dict[str, dict] = {}
    summaries: dict[str, str] = {}
    unparsed: dict[str, str] = {}
    for q in questions:
        rule = _parse_branch_rule(q, by_id)
        if rule is None:
            branching = str(q.get("branching") or "").strip()
            if branching:
                unparsed[q["id"]] = branching
            continue
        if rule["kind"] == "skip_to":
            skip_to[q["id"]] = rule
        else:
            requires[q["id"]] = rule
        summaries[q["id"]] = _describe_branch_rule(q["id"], rule)
    return {"requires": requires, "skip_to": skip_to, "summaries": summaries,
            "unparsed": unparsed}


def _branch_condition_holds(rule: dict, answers: dict) -> bool:
    """종속 조건이 맞는지: 원문항에 답했고, 트리거가 있으면 답이 트리거와 맞음."""
    src_ans = answers.get(rule["source"], "")
    if _is_blank_answer(src_ans):
        return False
    trigger = rule.get("trigger")
    if trigger is None:
        return True
    return _answer_matches(src_ans, trigger, rule.get("source_type"))


def _branch_rule_applies(rule: dict, answers: dict) -> bool:
    """해당 문항에 답해야 하는지 (requires_not은 조건의 반대)."""
    if rule["kind"] == "requires_not":
        return not _branch_condition_holds(rule, answers)
    return _branch_condition_holds(rule, answers)


def _skip_trigger_matches(rule: dict, answers: dict) -> bool:
    """skip_to 규칙: 원문항 답이 트리거와 맞아 건너뛰기가 발동하는지."""
    src_ans = answers.get(rule["source"], "")
    if _is_blank_answer(src_ans):
        return False
    trigger = rule.get("trigger")
    if trigger is None:
        return False  # 트리거 없는 건너뛰기는 발동하지 않음
    return _answer_matches(src_ans, trigger, rule.get("source_type"))


def _questions_between(order: list[str], source: str, target: str) -> list[str]:
    """문항 순서에서 source와 target 사이에 있는 문항 id 목록 (역방향이면 빈 목록)."""
    try:
        i, j = order.index(source), order.index(target)
    except ValueError:
        return []
    if i >= j:
        return []
    return order[i + 1:j]


# ----------------------------------------------------------------------------
# 배치 중간 저장 / 재개 (체크포인트) — 워커 D
#
# generate_responses()는 배치 단위(DEFAULT_BATCH_SIZE=5)로 돌다가 LLM 실패·
# 세션 중단 등으로 중간에 끊기면 처음부터 다시 돌아야 했다 (300명=60배치).
# 체크포인트는 배치 완료 시점마다 {완료 배치 수, 지금까지의 행, 지문}을
# 스냅샷으로 남기고, 같은 시드·같은 조건으로 재진입하면 완료 배치를
# 건너뛰어 마지막 완료 배치부터 이어간다.
#
# 재개 방식 — 재생성 스킵(replay-skip):
#   완료 배치는 같은 코드 경로로 다시 실행하되 행은 버리고 체크포인트 행을
#   그대로 쓴다. 재생성은 페르소나 샘플링·전략 generate()의 난수 소비를
#   원래 순서대로 재현하기 위해서만 필요하고, 그 소비량은 LLM 출력값과
#   무관하다 (가중 샘플링은 호출당 uniform 1회, 다중선택은 보기 수만큼
#   random() 1회씩, 고정밀은 페르소나당 choice 1회 — 값에 따라 횟수가
#   달라지는 경로는 없다). 그래서 실제 LLM이 같은 프롬프트에 다른 분포를
#   돌려줘도 (a) 완료 배치 행은 체크포인트 그대로 보존되고, (b) 그 뒤
#   배치의 난수 순서가 원래 실행과 일치해 최종 DataFrame이 중단 없이
#   한 번에 돌린 결과와 행 단위로 동일하다.
#   재생성 중 캐시에 프롬프트가 있으면 LLM 호출이 없고, 없으면 재호출이
#   발생한다. 재호출 건수는 cache_misses에 기록해 last_resume_info로
#   보고한다 (캐시 커버 여부 확인 — 최소 조건 (1)).
#   분기(branching) 적용은 난수를 쓰지 않으므로 재생성 시 생략하고,
#   체크포인트에 저장된 공란 건수를 그대로 이어받는다.
#
# 재개 캐시 적재 (2026-11-29, 이슈 #29 — 라이브 27/60배치 재개에서
# "캐시 미커버 27건 LLM 재호출"):
#   위 재생성은 캐시(coverage)에 의존하는데 LLM 캐시(gen_cache)는 세션
#   전용이라 앱 세션이 끊기면 비어 있다. 체크포인트만 durable(Sheets·로컬)
#   에 남으므로, 세션 중단 후 재개하면 완료 배치가 전부 캐시 미스가 되어
#   배치 수만큼(전략 그룹 수만큼) LLM을 다시 불렀다 — 27/60배치 재개에서
#   27건, 4차 홀드아웃 47/60배치 재개에서 94건(그룹 2개).
#   그래서 체크포인트 스냅샷에 이번 실행에서 만들어진 LLM 응답 캐시 항목
#   (프롬프트 해시 키 → 원문 응답)을 함께 싣고, 재개 시 세션 캐시에
#   선반영한다. 재생성은 캐시 적중으로 LLM 호출 0건이 된다.
#   프롬프트 원문은 싣지 않는다 — 재생성이 같은 프롬프트를 다시 만들면
#   키(_cache_key = md5(provider|model|prompt))가 같아 키만으로 적중한다.
#   응답 원문은 JSON 텍스트라 zlib 압축률이 높아, Sheets checkpoints 시트의
#   셀당 40,000자 청크와 배치당 1회 쓰기(429 회피) 부담을 늘리지 않는다.
#   구 체크포인트(replay_cache 없음)는 예전과 같이 세션 캐시에 의존한다.
#
# 저장소: 새 외부 저장소는 쓰지 않는다. 체크포인트는 세션 상태
# (app.py의 store "gen_checkpoint")와 durable 체크포인트 전용 경로에
# 두고, LLM 캐시는 기존 gen_cache dict를 그대로 쓴다(재개 캐시는 그
# 일부를 체크포인트에 함께 싣는 것). seed가 None이면 중단 전 난수 순서를
# 재현할 수 없어 재개가 불가하다 — ValueError를 낸다.
# ----------------------------------------------------------------------------
# C3: 버전 3으로 상향 — C3 이전 체크포인트는 지문이 동일해 diverged로
# 차단되지 않았으므로, 버전 불일치로 차단한다 (C2 C-1 교훈과 동일).
# 구 체크포인트 재개 시 ValueError.
_CHECKPOINT_VERSION = 3


def _stable_repr(obj) -> str:
    """지문용 안정적 문자열화: dict 키 순서·tuple 키에 무관하게 동일 출력."""
    if isinstance(obj, dict):
        items = sorted(obj.items(), key=lambda kv: repr(kv[0]))
        return "{" + ",".join(
            f"{_stable_repr(k)}:{_stable_repr(v)}" for k, v in items) + "}"
    if isinstance(obj, (list, tuple)):
        return "[" + ",".join(_stable_repr(v) for v in obj) + "]"
    return repr(obj)


def _sha_short(obj) -> str:
    return hashlib.sha256(_stable_repr(obj).encode("utf-8")).hexdigest()


def build_checkpoint_fingerprint(
    questions: list[dict],
    n: int,
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
    seed: int | None = None,
    provider_id: str = "",
    model: str = "",
    persona_source: str = "manual",
    persona_dims: dict | None = None,
    learned: dict | None = None,
    transcripts: list[dict] | None = None,
    use_precision: bool = False,
    nemotron_quotas: dict | None = None,
    nemotron_count_quotas: dict | None = None,
    nemotron_region_level: str = "region",
    nemotron_facets=None,
    respondent_mode: str = "adult",
    youth_prompt_variant: str = "off",
    macro_block: str | None = None,
) -> dict:
    """재개 가능 여부를 판정하는 생성 조건 지문.

    문항 정의(내용·유형·보기·분기), 응답자 수·배치 크기·seed·모델·
    페르소나 출처·페르소나 차원(전체)·학습 분포(문항별 분포 값 전체)·
    트랜스크립트(이름+본문 전체)·Nemotron 쿼터·facets가 하나라도
    다르면 다른 실행으로 보고 이어서 진행하지 않는다.
    (C-1 수정: persona_dims·학습 분포 값·트랜스크립트 본문·facets는
    이전 지문에서 빠져 있어, 조건이 바뀐 채로 이어서 진행하면 앞 배치는
    구 조건·뒷 배치는 신 조건으로 섞이는 조용한 오염이 생겼다.)

    청소년 프롬프트 변형(이슈 #32)은 **`youth` + 비-off일 때만** 키를
    넣는다. 기존 성인·청소년(off) 체크포인트의 지문 키 집합이 그대로라
    이전 진행을 이어받을 수 있다(off는 현행 프롬프트와 같다).
    """
    qsig = [{"id": q.get("id"), "text": q.get("text"), "type": q.get("type"),
             "options": list(q.get("options") or []),
             "branching": q.get("branching") or ""}
            for q in (questions or [])]
    n_int = int(n)
    bs_int = int(batch_size)
    total_batches = (n_int + bs_int - 1) // bs_int if n_int > 0 else 0
    fp = {
        "version": _CHECKPOINT_VERSION,
        "n": n_int,
        "batch_size": bs_int,
        "total_batches": total_batches,
        "seed": seed,
        "provider_id": str(provider_id),
        "model": str(model),
        "persona_source": str(persona_source),
        "use_precision": bool(use_precision),
        "learned_qids": sorted((learned or {}).keys()),
        "learned_sha": _sha_short(learned or {}),
        "persona_dims_sha": _sha_short(persona_dims or {}),
        "transcript_names": [str(t.get("name", ""))
                             for t in (transcripts or [])],
        "transcripts_sha": _sha_short(transcripts or []),
        "question_sha": _sha_short(qsig),
        # C3: 결합분포 자체를 지문에 포함한다. 버전 상향만으로는
        # 결합분포 변경을 감지할 수 없다 (설계 §5.1 지문 요건) —
        # CROSS_QUOTA가 바뀌면 이 해시가 바뀌어 구 체크포인트 재개가
        # 지문 불일치로 차단된다.
        "cross_quota_sha": _sha_short(CROSS_QUOTA),
        "nemotron_sha": _sha_short({
            "quotas": nemotron_quotas,
            "count_quotas": nemotron_count_quotas,
            "region_level": nemotron_region_level,
            "facets": sorted(nemotron_facets or []),
        }),
    }
    # #32: 청소년 프롬프트 변형 — **youth + 비-off일 때만** 키를 넣는다.
    # 기존 성인·청소년(off) 체크포인트는 키 집합이 그대로라 재개된다
    # (off는 현행 프롬프트와 문자열이 같아 조건 차이가 없다).
    if str(persona_source) == "youth" or str(respondent_mode) == "youth":
        variant = normalize_youth_prompt_variant(youth_prompt_variant)
        if variant != "off":
            fp["youth_prompt_variant"] = variant
    # 13차: 거시 맥락 블록도 프롬프트의 일부다 — 블록이 실제로 붙었을 때만
    # 키를 넣어, 주거·자산 문항이 아닌 기존 체크포인트의 지문은 그대로 둔다.
    if macro_block:
        fp["macro_context_sha"] = _sha_short(str(macro_block))
    return fp


def _checkpoint_problems(checkpoint, fingerprint: dict) -> list[str]:
    """체크포인트가 지문과 맞지 않는 이유 목록 (빈 목록 = 재개 가능)."""
    if not isinstance(checkpoint, dict):
        return ["체크포인트가 dict가 아닙니다"]
    problems: list[str] = []
    if checkpoint.get("version") != _CHECKPOINT_VERSION:
        problems.append(
            f"체크포인트 버전 불일치: {checkpoint.get('version')!r}")
    stored_fp = checkpoint.get("fingerprint")
    if not isinstance(stored_fp, dict):
        problems.append("체크포인트에 지문(fingerprint)이 없습니다")
    elif stored_fp != fingerprint:
        diff_keys = sorted(
            {*stored_fp.keys(), *fingerprint.keys()}
            - {k for k in stored_fp.keys() & fingerprint.keys()
               if stored_fp[k] == fingerprint[k]})
        problems.append(
            "생성 조건이 바뀌었습니다 (지문 불일치: "
            + ", ".join(diff_keys) + ")")
    completed = checkpoint.get("completed_batches")
    if (not isinstance(completed, int)) or isinstance(completed, bool) \
            or completed < 0:
        problems.append(
            f"완료 배치 수가 올바르지 않습니다: {completed!r}")
        return problems
    total = fingerprint.get("total_batches", 0)
    if completed > total:
        problems.append(
            f"완료 배치 수({completed})가 전체 배치 수({total})를 넘습니다")
    rows = checkpoint.get("rows")
    if not isinstance(rows, list) \
            or any(not isinstance(r, dict) for r in rows):
        problems.append("체크포인트 행(rows)이 dict 목록이 아닙니다")
    else:
        expected_rows = min(completed * fingerprint.get("batch_size", 0),
                            fingerprint.get("n", 0))
        if len(rows) != expected_rows:
            problems.append(
                f"체크포인트 행 수({len(rows)})가 완료 배치 수에 맞지 "
                f"않습니다 (예상 {expected_rows}건)")
    bb = checkpoint.get("branch_blanked")
    if bb is not None and not isinstance(bb, dict):
        problems.append("분기 공란 기록(branch_blanked)이 dict가 아닙니다")
    return problems


def checkpoint_matches(checkpoint, fingerprint: dict) -> bool:
    """체크포인트로 이어서 진행할 수 있는지 (app.py 표시용)."""
    try:
        return not _checkpoint_problems(checkpoint, fingerprint)
    except Exception:
        return False


def format_checkpoint_status(checkpoint) -> str:
    """앱 표시용 재개 상태 문구 — "N배치 완료, 이어서 진행" 형태."""
    try:
        completed = int(checkpoint.get("completed_batches", 0))
        total = int(checkpoint.get("total_batches", 0))
        n_rows = len(checkpoint.get("rows") or [])
        return (f"{completed}배치 완료, 이어서 진행 "
                f"(전체 {total}배치 중 {completed}배치 · {n_rows}건 저장됨)")
    except Exception:
        return "이어서 진행 가능한 중단 기록이 있습니다."


def _pack_replay_cache(cache: dict | None) -> str:
    """재개 캐시({프롬프트 해시 키: LLM 원문 응답})를 체크포인트용 문자열로 압축.

    프롬프트 원문은 싣지 않는다 — 재생성이 같은 프롬프트를 다시 만들면
    키가 같아 키만으로 적중한다. 응답 원문은 JSON 텍스트라 zlib 압축률이
    높고(보통 1/5~1/10), Sheets checkpoints 시트는 40,000자 청크로 나눠
    쓰므로 작을수록 배치당 쓰기 부담·429 위험이 적다.
    """
    if not cache:
        return ""
    payload = json.dumps({str(k): str(v) for k, v in cache.items()},
                         ensure_ascii=False)
    return base64.b64encode(zlib.compress(payload.encode("utf-8"))).decode("ascii")


def _unpack_replay_cache(blob) -> dict[str, str]:
    """_pack_replay_cache 역변환. 구 체크포인트·손상 값이면 빈 dict.

    재개 캐시는 재호출을 줄이는 최적화일 뿐이라, 읽지 못해도 재개를
    막지 않는다 (예전처럼 캐시 미스로 재호출될 뿐이다).
    """
    if not isinstance(blob, str) or not blob:
        return {}
    try:
        raw = zlib.decompress(base64.b64decode(blob.encode("ascii")))
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v) for k, v in data.items()}


def _make_checkpoint(fingerprint: dict, completed_batches: int,
                     rows: list[dict], branch_blanked: dict,
                     cache_misses: int,
                     replay_cache: dict | None = None) -> dict:
    """배치 완료 시점 스냅샷 (행은 복사해 이후 append에 오염되지 않게 한다).

    replay_cache는 이번 실행에서 만들어진 LLM 응답 캐시 항목이다. 재개 시
    세션 캐시에 선반영해 완료 배치 재생성이 LLM을 다시 부르지 않게 한다.
    """
    return {
        "version": _CHECKPOINT_VERSION,
        "fingerprint": dict(fingerprint),
        "completed_batches": int(completed_batches),
        "total_batches": int(fingerprint["total_batches"]),
        "rows": [dict(r) for r in rows],
        "branch_blanked": dict(branch_blanked),
        "cache_misses": int(cache_misses),
        # 재개 캐시 (압축·base64). 없으면 빈 문자열 — 구 체크포인트와 호환.
        "replay_cache": _pack_replay_cache(replay_cache),
        "status": "partial",
    }


# ----------------------------------------------------------------------------

# ----------------------------------------------------------------------------
# 추정 확률 계측 헬퍼 (2차 캘리브레이션 C0+C1, 워커 C)
#
# 워커 B가 GenerationContext에 추가하는 필드(batch_estimates·
# batch_unmatched·last_call_attempts)를 방어적으로 읽는다 — 베이스
# strategies.py에는 이 필드가 없어 getattr 기본값으로 동작한다.
# 필드 형태 가정 (NOTES.md 참조): batch_estimates는 응답자별
# {qid: {보기: 확률}} dict 목록, batch_unmatched는 {raw키: 질량} dict,
# last_call_attempts는 이번 호출의 시도 횟수(1 = 재시도 없음).
# ----------------------------------------------------------------------------
def _ctx_estimates_snapshot(ctx) -> tuple[int, dict | int]:
    """배치 전 ctx 추정 계측 스냅샷 (델타 계산용)."""
    est = getattr(ctx, "batch_estimates", None)
    n_est = len(est) if isinstance(est, list) else 0
    unm = getattr(ctx, "batch_unmatched", None)
    if isinstance(unm, dict):
        unm_snap: dict | int = {k: float(v) for k, v in unm.items()}
    elif isinstance(unm, list):
        unm_snap = len(unm)
    else:
        unm_snap = {}
    return n_est, unm_snap


def _ctx_estimates_delta(ctx, snapshot) -> tuple[list[dict], dict[str, float]]:
    """스냅샷 이후 ctx에 새로 쌓인 추정·미매칭 델타를 반환한다."""
    n_before, unm_before = snapshot
    est = getattr(ctx, "batch_estimates", None)
    new_est: list[dict] = []
    if isinstance(est, list):
        new_est = [e for e in est[n_before:] if isinstance(e, dict)]
    elif isinstance(est, dict):
        # 배치 단위 dict 1건으로 쌓는 형태면 통째로 1표본으로 본다.
        new_est = [est]
    unm = getattr(ctx, "batch_unmatched", None)
    delta: dict[str, float] = {}
    if isinstance(unm, dict) and isinstance(unm_before, dict):
        for k, v in unm.items():
            d = float(v) - float(unm_before.get(k, 0.0))
            if d:
                delta[str(k)] = d
    elif isinstance(unm, list) and isinstance(unm_before, int):
        for e in unm[unm_before:]:
            if isinstance(e, dict):
                for k, v in e.items():
                    # 워커 B 형태: {qid: {raw키: 질량}} (중첩). 평탄 {raw키: 질량}도 허용.
                    if isinstance(v, dict):
                        for rk, rv in v.items():
                            delta[str(rk)] = delta.get(str(rk), 0.0) + float(rv)
                    else:
                        delta[str(k)] = delta.get(str(k), 0.0) + float(v)
    return new_est, delta


def _merge_estimates(sums: dict[str, dict[str, float]],
                     counts: dict[str, int],
                     estimates: list[dict]) -> None:
    """응답자별 추정 dict 목록을 문항별 합/건수에 누적한다."""
    for row in estimates:
        for qid, probs in row.items():
            if not isinstance(probs, dict) or not probs:
                continue
            counts[str(qid)] = counts.get(str(qid), 0) + 1
            acc = sums.setdefault(str(qid), {})
            for opt, p in probs.items():
                try:
                    acc[str(opt)] = acc.get(str(opt), 0.0) + float(p)
                except (TypeError, ValueError):
                    continue


def _read_execution_info() -> dict:
    """providers.get_last_call_info() 방어적 읽기 (워커 D · 4차 릴리스 ③).

    함수가 아직 없으면(ImportError/AttributeError/예외) 기본값
    {"fallback_used": False, "key_start_index": None}을 반환한다 —
    여기서 False는 '폴백 미사용 확인'이 아니라 '보고 없음'과 같은
    뜻이다 (NOTES.md 참조).

    4차 ③: 폴백 사유(fallback_reason)·시도 내역(attempts)·키 정보를
    화이트리스트에 추가했다. 알려진 키만 골라 deepcopy해 넘기므로
    provider 전역 상태와 섞이지 않고, 구버전 호출부도 같은 키 shape을
    받는다(없는 키는 기본값).
    """
    empty = {"fallback_used": False, "key_start_index": None,
             "fallback_reason": None, "attempts": [],
             "key_count": 0, "keys_tried": 0, "used_model": ""}
    try:
        from . import providers as _providers
        info = _providers.get_last_call_info()
    except Exception:
        return dict(empty)
    if not isinstance(info, dict):
        return dict(empty)
    try:
        ksi = info.get("start_key_index")
        ksi = int(ksi) if ksi is not None else None
    except (TypeError, ValueError):
        ksi = None
    reason = info.get("fallback_reason")
    attempts = info.get("attempts")
    return {
        "fallback_used": bool(info.get("fallback_used", False)),
        "key_start_index": ksi,
        "fallback_reason": (copy.deepcopy(reason)
                            if isinstance(reason, dict) else None),
        "attempts": (copy.deepcopy(attempts)
                     if isinstance(attempts, list) else []),
        "key_count": _safe_int(info.get("key_count")),
        "keys_tried": _safe_int(info.get("keys_tried")),
        "used_model": str(info.get("used_model") or ""),
    }


def _safe_int(value) -> int:
    """int 변환 실패를 0으로 돌린다 (실행 로그용 방어)."""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _format_cell_guard(guard: dict | None) -> str:
    """교차쿼터 셀 가드 info (계약 C1의 apply_cell_guard 결과)를
    last_gen_meta 표시용 한 줄 문자열로 바꾼다."""
    if not isinstance(guard, dict) or not guard:
        return "기록 없음"
    before = guard.get("min_cell_before")
    after = guard.get("min_cell_after")
    target = guard.get("min_cell_target")
    if not guard.get("adjusted"):
        return f"미발동 (최소 셀 {before}명, 목표 {target}명)"
    return (f"발동 (t={guard.get('t')}, 최소 셀 {before}명"
            f"→{after}명, 목표 {target}명)")


def _format_cell_counts(counts: dict | None) -> str:
    """교차쿼터 셀 건수 (계약 C1의 cell_counts 결과)를
    last_gen_meta 표시용 한 줄 문자열로 바꾼다.
    고정 순서(INTEREST_LEVELS × IDEOLOGY_LEVELS)로 나열한다."""
    if not isinstance(counts, dict) or not counts:
        return "기록 없음"
    parts = []
    for interest in INTEREST_LEVELS:
        row = counts.get(interest) or {}
        for ideology in IDEOLOGY_LEVELS:
            try:
                parts.append(f"{interest}×{ideology} {int(row.get(ideology, 0))}명")
            except (TypeError, ValueError):
                continue
    return ", ".join(parts) if parts else "기록 없음"


# ----------------------------------------------------------------------------
# 가상 응답 생성 (전략 오케스트레이션)
# ----------------------------------------------------------------------------
class GenerationService:
    def __init__(self, strategy_order: list[str] | None = None) -> None:
        self.strategy_order = strategy_order or STRATEGY_ORDER
        # 마지막 생성의 페르소나 메타 (출처·쿼터 달성률·완화 기록).
        # generate_responses()는 DataFrame만 반환하고, 메타는 여기에 둔다.
        self.last_gen_meta: dict | None = None
        # Nemotron 모드의 원본 샘플링 메타 (쿼터 달성률 상세·완화 목록 포함)
        self.last_nemotron_meta: dict | None = None

        # 분기(branching) 적용 메타 (규칙·공란 처리 건수·문항별 유효 n).
        # generate_responses()가 채운다.
        self.last_branch_meta: dict | None = None

        # 배치 체크포인트 (워커 D): 마지막으로 완료된 배치의 스냅샷.
        # generate_responses()가 배치마다 갱신한다. 중간에 예외로 끊겨도
        # 마지막 완료 배치까지는 여기에 남아 app.py가 세션 상태에 옮길 수 있다.
        self.last_checkpoint: dict | None = None
        # 마지막 생성의 재개 정보: {"resumed_batches", "cache_misses",
        # "cache_covered", "status", "status_text"}.
        self.last_resume_info: dict | None = None
        # 추정 확률 계측 (2차 캘리브레이션 C0+C1, 워커 C):
        # generate_responses()가 채운다. {"mean_estimated_probs",
        # "unmatched": {"keys", "total_mass"}, "retry_counts"}.
        # 반환값이 DataFrame이라 dict로 바꿀 수 없어 (app.py 2634행·
        # _save_current_project·step5가 DataFrame을 기대함) 이 속성과
        # last_gen_meta 요약으로 노출한다.
        self.last_estimation: dict | None = None
        # 실행 로그 (워커 D의 providers.get_last_call_info() 방어적 읽기):
        # {"fallback_used": bool, "key_start_index": int | None}.
        self.last_execution: dict | None = None
        # C3: Nemotron 모드 축 부여 결과 (계약 C1의 attach_political_axes
        # info). 수동 모드에서는 None으로 남는다 (권고 1 — 매 생성 시
        # else 분기에서 초기화해 직전 실행 값이 잔류하지 않는다).
        self._last_axes_info: dict | None = None


    # Nemotron 모드의 프로필 컬럼 순서 (직접 모드의 persona_dims 대응)
    NEMOTRON_PROFILE_COLS = (
        "프로필_성별", "프로필_연령대", "프로필_지역", "프로필_세부지역",
        "프로필_직업", "프로필_학력", "프로필_결혼상태",
        "프로필_정치 관심도", "프로필_정치 성향",
    )

    def _select_strategy(self, q: dict, ctx: GenerationContext):
        return select_strategy(q, ctx, self.strategy_order)

    def generate_responses(
        self,
        questions: list[dict],
        persona_dims: dict[str, dict[str, float]],
        n: int,
        *,
        provider_id: str,
        model: str,
        learned: dict | None = None,
        batch_size: int = DEFAULT_BATCH_SIZE,
        progress_cb=None,
        cache: dict | None = None,
        seed: int | None = None,
        transcripts: list[dict] | None = None,
        use_precision: bool = False,
        generate_fn=None,
        persona_source: str = "manual",
        respondent_mode: str = "adult",
        youth_prompt_variant: str = "off",
        nemotron_quotas: dict | None = None,
        nemotron_count_quotas: dict | None = None,
        nemotron_region_level: str = "region",
        nemotron_facets: tuple[str, ...] | list[str] | None = None,
        checkpoint: dict | None = None,
        checkpoint_cb=None,
        macro_enabled: bool = True,
        macro_survey_month: str | None = None,
    ) -> pd.DataFrame:
        """가상 응답 n건을 생성해 DataFrame으로 반환.

        문항마다 레지스트리 우선순위대로 전략을 매칭한다:
        - 학습된 분포가 있는 선택형 → 분포학습 (API 호출 없음)
        - 고정밀 컨텍스트의 선택형 → 고정밀 (인터뷰 기반)
        - 나머지 선택형 → 분포추출 (Prolific Gordon et al. 2026 방식)
        - 주관식 → 주관식 생성 (LLM 배치)

        persona_source="nemotron"이면 Nemotron 발췌본에서 쿼터대로
        페르소나를 추출한다 (응답 생성 로직은 동일). 메타(출처·쿼터
        달성률·완화 기록)는 self.last_gen_meta에 남긴다.

        persona_source="youth"이면 청소년 축으로 만든 템플릿 프로필 패널을
        쓴다 (respondent_mode는 자동 "youth" — 정치 축 부여·유보/복합 상한·
        군소정당 상한·앵커 조건부 전략이 모두 꺼진다, #15).

        branching 필드가 있는 문항은 생성 직후 분기 조건을 적용한다:
        원문항에 답하지 않았거나(공란) 트리거와 맞지 않으면 해당 문항은
        공란("")으로 둔다. 적용 내역은 self.last_branch_meta와
        self.last_gen_meta["분기 스킵"]에 남긴다.

        배치 중간 저장 / 재개 (checkpoint, checkpoint_cb):
        배치 하나가 끝날 때마다 체크포인트 스냅샷을 만들고
        self.last_checkpoint에 남긴 뒤 checkpoint_cb(스냅샷)을 부른다.
        app.py는 이 콜백으로 스냅샷을 세션 상태에 저장한다. 중간에
        예외로 끊기면 같은 seed·같은 조건으로 checkpoint를 넘겨 다시
        부르면 완료 배치는 재생성 스킵(행은 체크포인트 그대로, 난수
        순서만 재현)하고 마지막 완료 배치부터 이어간다. 재개 정보는
        self.last_resume_info에, 상태 문구는
        format_checkpoint_status(checkpoint)로 확인한다.
        seed가 None이면 재개가 불가해 ValueError를 낸다. 지문이 맞지
        않는 체크포인트도 ValueError를 낸다 (조용히 처음부터 다시
        돌리지 않는다 — 행이 섞이는 것을 막기 위함).

        """

        rng = random.Random(seed)
        learned = learned or {}
        transcripts = transcripts or []
        # --- 청소년 모드 (#15): 응답자 모드 확정·불일치 차단 ---
        # 단일 진실 원천은 persona_source다 (respondent_mode는 파생).
        # persona_source="youth"면 respondent_mode를 자동으로 "youth"로
        # 맞추고(기본값 "adult"를 그대로 두고 부르는 기존 호출 호환),
        # 그 반대(성인 출처인데 youth 모드)는 잘못된 조합이라 거절한다.
        if respondent_mode not in ("adult", "youth"):
            raise ValueError(
                "respondent_mode는 'adult' 또는 'youth'여야 합니다 "
                f"(받은 값: {respondent_mode!r}).")
        is_youth = persona_source == "youth"
        if is_youth:
            respondent_mode = "youth"
        elif respondent_mode == "youth":
            raise ValueError(
                "respondent_mode='youth'는 persona_source='youth'에서만 "
                f"쓸 수 있습니다 (받은 persona_source: {persona_source!r}).")
        # --- 청소년 프롬프트 변형 (#32) ---
        # 등록되지 않은 값은 여기서 막는다(조용히 기준선으로 돌지 않는다).
        # 청소년 모드가 아니면 off 외 값은 누설이므로 ValueError (설계 §7.2-T2).
        youth_prompt_variant = normalize_youth_prompt_variant(
            youth_prompt_variant)
        if not is_youth and youth_prompt_variant != "off":
            raise ValueError(
                "youth_prompt_variant는 청소년 모드(persona_source='youth')"
                f"에서만 쓸 수 있습니다 (받은 값: {youth_prompt_variant!r}).")
        # --- 청소년 장면 생성 2단계 (#34) ---
        # `SA` 변형에서만 참 — 1단계 장면 호출·'장면' 열·2단계 메타가 켜진다.
        # 조 이름(SA)이 이미 지문(`youth_prompt_variant`)에 들어가므로
        # build_checkpoint_fingerprint는 건드리지 않는다(A 체크포인트 재개 차단).
        youth_scene_mode = bool(is_youth and is_scene_variant(youth_prompt_variant))
        # --- 거시·주택시장 맥락 (4차 ④-A 배선, 13차) ---
        # 주거·자산 키워드가 2개 이상인 문항 묶음에서만 블록이 만들어진다.
        # 청소년 모드는 쓰지 않는다(성인 프롬프트 전용).
        macro_result = build_macro_context(
            questions,
            survey_month=macro_survey_month,
            enabled=bool(macro_enabled) and not is_youth,
        )
        # --- 배치 체크포인트: 지문 계산·검증 (워커 D) ---
        total_batches = (n + batch_size - 1) // batch_size if n > 0 else 0
        fingerprint = build_checkpoint_fingerprint(
            questions, n, batch_size=batch_size, seed=seed,
            provider_id=provider_id, model=model,
            persona_source=persona_source, persona_dims=persona_dims,
            learned=learned,
            transcripts=transcripts, use_precision=use_precision,
            nemotron_quotas=nemotron_quotas,
            nemotron_count_quotas=nemotron_count_quotas,
            nemotron_region_level=nemotron_region_level,
            nemotron_facets=nemotron_facets,
            respondent_mode=respondent_mode,
            youth_prompt_variant=youth_prompt_variant,
            macro_block=(macro_result or {}).get("block"))
        resume_from = 0
        checkpoint_rows: list[dict] = []
        branch_blanked: dict[str, int] = {}
        cache_misses = 0
        if checkpoint is not None:
            if seed is None:
                raise ValueError(
                    "체크포인트 이어서 진행에는 seed가 필요합니다 "
                    "(seed가 없으면 중단 전과 같은 페르소나·난수 순서를 "
                    "재현할 수 없습니다).")
            problems = _checkpoint_problems(checkpoint, fingerprint)
            if problems:
                raise ValueError(
                    "체크포인트가 현재 생성 조건과 맞지 않아 이어서 "
                    "진행할 수 없습니다: " + "; ".join(problems))
            resume_from = int(checkpoint["completed_batches"])
            checkpoint_rows = [dict(r) for r in checkpoint["rows"]]
            branch_blanked = dict(checkpoint.get("branch_blanked") or {})
        ctx = GenerationContext(
            provider_id=provider_id,
            model=model,
            learned=learned,
            transcripts=transcripts,
            use_precision=bool(use_precision and transcripts),
            batch_size=batch_size,
            cache=cache if cache is not None else {},
            generate_fn=generate_fn,
            persona_source=persona_source,
            respondent_mode=respondent_mode,
            youth_prompt_variant=youth_prompt_variant,
            youth_scene_mode=youth_scene_mode,
            nemotron_facets=(tuple(nemotron_facets)
                             if nemotron_facets is not None else None),
            macro_result=macro_result,
        )

        # 재개 캐시(이슈 #29): 체크포인트에 함께 실린 이번 실행의 LLM 응답을
        # 세션 캐시에 선반영한다. 세션 캐시(gen_cache)는 앱 세션이 끊기면
        # 비지만 체크포인트는 durable로 남으므로, 이게 없으면 재개 재생성이
        # 완료 배치를 LLM으로 다시 부른다(27/60배치 → 27건 재호출).
        # 세션에 이미 있는 값은 덮어쓰지 않는다 (같은 프롬프트면 같은 응답).
        if checkpoint is not None:
            for _k, _v in _unpack_replay_cache(
                    checkpoint.get("replay_cache")).items():
                ctx.cache.setdefault(_k, _v)
        # 다음 스냅샷이 실을 캐시 항목 — 재개로 복원된 항목과 이번 실행에서
        # 새로 만들어진 항목을 모두 담는다(앞 배치 커버리지가 다음
        # 체크포인트에서 빠지면 재개 때 다시 재호출된다).
        replay_cache: dict[str, str] = dict(ctx.cache)

        def _absorb_cache() -> None:
            """이번 배치까지 생긴 캐시 항목을 재개 캐시에 반영한다."""
            for _k, _v in ctx.cache.items():
                if _k not in replay_cache:
                    replay_cache[_k] = _v

        # Nemotron 모드: 전체 패널을 한 번에 쿼터대로 추출한다
        # (배치별 추출보다 쿼터 달성률이 정확하다).
        nemotron_panel: list[dict] | None = None
        nemotron_meta: dict | None = None
        if persona_source == "nemotron":
            records = load_nemotron_extract()
            nemotron_panel, nemotron_meta = sample_nemotron_personas(
                records, nemotron_quotas, n, rng,
                count_quotas=nemotron_count_quotas,
                region_level=nemotron_region_level)
            # C3: 패널 추출 직후 응답자별 정치 관심도×성향을 동일 rng로
            # 1회 결합 부여한다 (배치 내부가 아니라 패널 생성 시점 —
            # 재개 재생성 시에도 같은 순서로 재현돼 rng 순서가 꼬이지
            # 않는다). 원본 레코드는 복사해 발췌본 캐시를 오염시키지
            # 않는다.
            nemotron_panel, axes_info = attach_political_axes(
                nemotron_panel, rng)
            self._last_axes_info = dict(axes_info or {})
            self.last_nemotron_meta = nemotron_meta
        else:
            self.last_nemotron_meta = None
            # 리뷰 권고 1: 수동 모드에서는 직전 Nemotron 실행의
            # _last_axes_info가 last_gen_meta에 잔류하지 않게 초기화한다
            # (gen_service는 모듈 레벨 싱글턴이라 인스턴스가 재사용됨).
            self._last_axes_info = None

        # 청소년 모드(#15): 패널을 배치 루프 전에 한 번에 샘플링한다
        # (Nemotron과 같은 방식 — 재개 재생성 시 같은 난수 순서가 재현된다).
        # 정치 관심도·성향 축은 여기서 부여하지 않는다 (요건 ③).
        youth_panel: list[dict] | None = None
        if is_youth:
            youth_panel = sample_youth_personas(persona_dims, n, rng)
            # 이슈 #50: 묶음 마찰 배정을 학교급에 고르게 — 패널 전체 기준으로
            # 계획을 한 번 계산해 두고 장면 1단계가 묶음 번호로 찾아 쓴다.
            ctx.youth_panel = youth_panel
            ctx.friction_slots = scene_friction_plan(youth_panel, batch_size)

        # 분기 규칙 컴파일 (문항 목록에서 한 번만 파싱 — 배치마다 반복하지 않음)
        questions_by_id = {q.get("id"): q for q in questions if q.get("id")}
        question_order = [q.get("id") for q in questions if q.get("id")]
        branch = _compile_branch_rules(questions)


        # 문항 → 전략 매칭 (전략별 그룹)
        # 4차 ①-B(정치 블록 공동 추출): 전략의 supports()는 문항 단위로
        # 불리므로, 실행 전체 정보(정치 역할·응답자 수·셀 정보)를 여기에
        # 한 번만 실어 준다. 세 필드가 없으면 BlockJointStrategy는
        # supports()=False로 기존 경로를 쓴다(하위 호환).
        ctx.political_roles = detect_political_roles(questions)
        try:
            ctx.n_resp = int(n)
        except (TypeError, ValueError):
            ctx.n_resp = 0
        ctx.political_cells_ready = has_political_cells(
            persona_dims, persona_source)

        groups: dict[str, list[dict]] = {}
        for q in questions:
            strategy = self._select_strategy(q, ctx)
            groups.setdefault(strategy.name, []).append(q)

        # 9차 — 문항별 유보 목표(무페르소나 별도 추출 2회).
        # 배치 루프 전에 한 번만 정하고 ctx에 실어 둔다: 상한 배선이 배치마다
        # 부르는 `_apply_cap_for_respondent`가 이 목표를 읽는다. 프롬프트가
        # 문항 목록만의 결정적 함수라 캐시 키도 고정 — 재개 재생성 시 재호출
        # 없이 replay_cache로 재현된다. 추출이 실패해도 실행은 계속된다
        # (빈 목표 → 기존 티어 고정 상한 그대로).
        _rt_targets: dict[str, float] = {}
        _rt_info: dict = {}
        if not is_youth:
            try:
                _rt_targets, _rt_info = estimate_reserve_targets(ctx, questions)
            except Exception as e:      # 목표 추출 실패로 실행을 죽이지 않는다
                _rt_targets, _rt_info = {}, {
                    "적용": False,
                    "사유": f"추출 예외: {str(e) or type(e).__name__}"[:200]}
        ctx.reserve_targets = _rt_targets
        ctx.reserve_target_info = _rt_info

        # 추정 확률 계측 누적기 (워커 C): fresh 배치의 델타만 합산한다.
        # 재개로 다시 실행되는 완료 배치는 행을 버리므로 추정치도
        # 합산하지 않는다 (이중 집계 방지). 재시도 횟수는 실행된
        # 모든 배치(재개 재생성 포함)에 대해 배치당 1개씩 기록한다.
        est_sums: dict[str, dict[str, float]] = {}
        est_counts: dict[str, int] = {}
        unmatched_keys: dict[str, float] = {}
        retry_counts: list[int] = []

        # rows는 체크포인트 행에서 이어받는다 (재개 시) — 새 배치를 뒤에 붙인다.
        rows: list[dict] = list(checkpoint_rows)
        if resume_from >= total_batches and total_batches > 0:
            # 이미 전부 완료된 체크포인트 — LLM 호출 없이 저장된 행 그대로 반환.
            if progress_cb:
                progress_cb(1.0)
            self.last_checkpoint = dict(checkpoint)
            resume_status = "already_complete"
        else:
            resume_status = "resumed" if resume_from else "fresh"
            for b in range(total_batches):
                bsize = min(batch_size, n - b * batch_size)
                # 장면 1단계의 묶음 마찰 배정(이슈 #42)이 묶음 순서를 읽는다.
                # 재개 재생성도 같은 값을 받아 장면 프롬프트·캐시 키가 같다.
                ctx.batch_index = b
                if persona_source == "nemotron":
                    personas = nemotron_panel[b * batch_size:(b + 1) * batch_size]
                    ctx.nemotron_records = personas
                elif is_youth:
                    # 사전 샘플링된 청소년 패널의 배치 슬라이스 (재샘플링 없음).
                    personas = youth_panel[b * batch_size:(b + 1) * batch_size]
                else:
                    personas = [sample_persona(persona_dims, rng)
                                for _ in range(bsize)]
                    if (POLITICAL_INTEREST_DIM in persona_dims
                            and POLITICAL_IDEOLOGY_DIM in persona_dims):
                        # C3: 두 차원이 모두 있으면 결합분포에서 한 쌍을
                        # 합동 샘플링해 두 차원을 함께 부여한다 (독립
                        # 샘플링으로 뽑힌 값은 덮어쓴다). 배치 루프는
                        # 사전 부여된 축을 그대로 쓴다. 재개 재생성도
                        # 같은 경로를 타므로 rng 순서가 유지된다.
                        for persona in personas:
                            _interest, _ideology = (
                                sample_political_axes_pair(CROSS_QUOTA, rng))
                            persona[POLITICAL_INTEREST_DIM] = _interest
                            persona[POLITICAL_IDEOLOGY_DIM] = _ideology
                    elif POLITICAL_INTEREST_DIM not in persona_dims:
                        # C2 기존 프로젝트 호환: 차원이 없는 프로젝트는
                        # 기본 분포로 폴백해 부여한다. 재개 재생성도 같은
                        # 경로를 타므로 rng 순서가 유지된다.
                        for persona in personas:
                            persona[POLITICAL_INTEREST_DIM] = (
                                sample_political_interest(rng))

                if b < resume_from:
                    # --- 이어서 진행: 완료 배치는 재생성 스킵 ---
                    # 같은 코드 경로로 다시 실행해 페르소나·전략의 난수 소비만
                    # 원래 순서대로 재현하고, 재생성된 행은 버린다.
                    # 캐시에 프롬프트가 있으면 LLM 호출이 없고, 없으면 재호출
                    # 건수를 cache_misses에 기록한다. 분기 적용은 난수를
                    # 쓰지 않으므로 생략하고 체크포인트의 공란 건수를 쓴다.
                    _keys_before = set(ctx.cache)
                    _est_snap = _ctx_estimates_snapshot(ctx)
                    _max_attempts = 0
                    for sname, qs in groups.items():
                        strategy = get_strategy(sname)
                        try:
                            ctx.last_call_attempts = None
                        except Exception:
                            pass
                        strategy.generate(ctx, qs, personas, rng)
                        _att = getattr(ctx, "last_call_attempts", None)
                        if (isinstance(_att, int)
                                and not isinstance(_att, bool)
                                and _att > _max_attempts):
                            _max_attempts = _att
                    # 재생성 배치는 행·추정치를 버리지만, 이번 실행에서
                    # 실제로 돌린 호출의 재시도 횟수는 기록한다.
                    retry_counts.append(max(0, _max_attempts - 1))
                    cache_misses += len(set(ctx.cache) - _keys_before)
                    # 이 배치에서 새로 생긴 응답(구 체크포인트 재생성 = 캐시
                    # 미스로 다시 부른 것)도 다음 스냅샷이 실어 둔다.
                    _absorb_cache()
                    if progress_cb:
                        progress_cb((b + 1) / total_batches)
                    continue

                sampled: list[dict] = [{} for _ in range(bsize)]
                _est_snap = _ctx_estimates_snapshot(ctx)
                _max_attempts = 0
                for sname, qs in groups.items():
                    strategy = get_strategy(sname)
                    try:
                        ctx.last_call_attempts = None
                    except Exception:
                        pass
                    results = strategy.generate(ctx, qs, personas, rng)
                    _att = getattr(ctx, "last_call_attempts", None)
                    if (isinstance(_att, int)
                            and not isinstance(_att, bool)
                            and _att > _max_attempts):
                        _max_attempts = _att
                    for i, ans in enumerate(results):
                        sampled[i].update(ans)
                # fresh 배치 델타만 계측에 합산한다.
                _new_est, _unm_delta = _ctx_estimates_delta(ctx, _est_snap)
                _merge_estimates(est_sums, est_counts, _new_est)
                for _k, _v in _unm_delta.items():
                    unmatched_keys[_k] = unmatched_keys.get(_k, 0.0) + _v
                retry_counts.append(max(0, _max_attempts - 1))


                # 분기 적용: 해당 없음 문항을 공란으로 둔다 (전략 무관 단일 지점).
                # 모든 전략 결과가 sampled에 합쳐진 뒤이므로 전략 종류와 무관하다.
                if branch["requires"] or branch["skip_to"]:

                    for i in range(bsize):

                        for qid, rule in branch["requires"].items():

                            if not _branch_rule_applies(rule, sampled[i]):

                                if not _is_blank_answer(sampled[i].get(qid, "")):

                                    sampled[i][qid] = ""
                                    branch_blanked[qid] = branch_blanked.get(qid, 0) + 1

                        for src_qid, rule in branch["skip_to"].items():

                            if _skip_trigger_matches(rule, sampled[i]):

                                for mid_qid in _questions_between(
                                        question_order, src_qid, rule["target"]):

                                    if not _is_blank_answer(sampled[i].get(mid_qid, "")):

                                        sampled[i][mid_qid] = ""
                                        branch_blanked[mid_qid] = branch_blanked.get(mid_qid, 0) + 1


                for i, persona in enumerate(personas):

                    if persona_source == "nemotron":
                        row = {
                            "프로필_성별": persona.get("sex", ""),
                            "프로필_연령대": persona.get("age_band", ""),
                            "프로필_지역": persona.get("region", ""),
                            "프로필_세부지역": persona.get("district", ""),
                            "프로필_직업": persona.get("occupation", ""),
                            "프로필_학력": persona.get("education_level", ""),
                            "프로필_결혼상태": persona.get("marital_status", ""),
                            "프로필_정치 관심도": (
                                persona.get("political_interest") or
                                persona.get(POLITICAL_INTEREST_DIM, "")),
                            # C3: 축 부여(attach_political_axes)가 남긴
                            # "political_ideology" 키를 읽는다. 계약 C1에
                            # 레코드 키 이름이 없어 관심도 키 패턴과 대칭
                            # 되는 이름을 가정한다 — 워커 A와 키 이름 대조
                            # 필요. 없으면 빈 값으로 둔다.
                            "프로필_정치 성향": (
                                persona.get("political_ideology") or
                                persona.get(POLITICAL_IDEOLOGY_DIM, "")),
                        }
                    elif is_youth:
                        # 청소년 모드(#15): 프로필 컬럼 순서·구성을 고정한다
                        # (학년은 항상, 고교유형은 초·중학생이 빈 값).
                        # 정치 관심도·성향 컬럼은 만들지 않는다 (요건 ③).
                        row = {f"프로필_{dim}": persona.get(dim, "")
                               for dim in YOUTH_PROFILE_DIM_ORDER}
                        if youth_scene_mode:
                            # 2단계(#34): 이 배치의 장면을 프로필 텍스트로 매칭해
                            # 싣는다. 장면 생성 실패는 여기까지 오지 않는다
                            # (예외로 중단 — 조용한 폴백 없음).
                            row["장면"] = ctx.batch_scene_map.get(
                                youth_persona_to_text(persona), "")
                    else:
                        row = {f"프로필_{dim}": val
                               for dim, val in persona.items()}
                    for q in questions:
                        row[q["id"]] = sampled[i].get(q["id"], "")
                    rows.append(row)

                # --- 배치 완료 즉시 체크포인트 저장 ---
                # 예외로 끊겨도 마지막 완료 배치까지는 남는다. app.py는
                # checkpoint_cb로 이 스냅샷을 세션 상태에 저장한다.
                # progress_cb보다 먼저 저장한다 — 진행률 표시에서 예외가
                # 나도 막 완료된 배치는 잃지 않기 위함.
                _absorb_cache()
                snap = _make_checkpoint(
                    fingerprint, b + 1, rows, branch_blanked, cache_misses,
                    replay_cache=replay_cache)
                self.last_checkpoint = snap
                if checkpoint_cb:
                    checkpoint_cb(snap)

                if progress_cb:
                    progress_cb((b + 1) / total_batches)

        self.last_resume_info = {
            "resumed_batches": resume_from,
            "cache_misses": cache_misses,
            "cache_covered": cache_misses == 0,
            "status": resume_status,
            "status_text": (format_checkpoint_status(self.last_checkpoint)
                            if self.last_checkpoint else ""),
        }

        # 10차 — 유보 비율 정규화(부동층 비례 배분).
        # 문항별 목표(`_rt_targets`)는 9차에서 확률 상한의 수준으로 썼는데,
        # 유보를 확률 단계에서 깎으면 초과분이 **그 응답자의** 실질 비율대로
        # 재배분되어 저관여 층의 중도적 의견이 문항 전체 의견 비율을 끌어당겼다
        # (Q3 '아니다' 과대). 그래서 배분은 집계 단계에서 **문항의 집계 의견
        # 비율**을 따라 한다 — 의견 비율은 보존되고 유보 수준만 목표가 된다.
        # 배치·난수와 무관한 결정론이라 재개·재실행에서 같은 결과가 나온다.
        # 11차 — 배분에 쓰는 목표를 보정한다. 추출 목표(9차)는 유보를 잔여로
        # 계산해 과소, 생성 결과의 실현 유보는 과대 쪽으로 기울어 편향 방향이
        # 반대다. 배분 **전** 응답에서 실현 유보 비중을 세어 두 값의 평균을
        # 적용 목표로 쓴다(`blend_reserve_targets`). 실현을 못 세면 추출 목표
        # 그대로다 — 보정 실패로 실행을 죽이지 않는다.
        _rt_applied = dict(_rt_targets)
        _rt_blend: dict = {}
        if _rt_targets and rows:
            try:
                # 14차 — 정책 평가 문항은 적용 목표를 생성 실현 아래로 내리지
                # 않는다(과소 추출된 목표로 유보를 깎지 않음). 판별 실패는
                # 빈 목록이라 기존 동작 그대로다.
                try:
                    _rt_hold = policy_evaluation_qids(questions)
                except Exception:
                    _rt_hold = []
                _blended, _rt_blend = blend_reserve_targets(
                    _rt_targets, realized_reserve_shares(rows, questions),
                    hold_realized_qids=_rt_hold)
                if _rt_blend.get("적용") and _blended:
                    _rt_applied = _blended
            except Exception as e:      # 보정 실패로 실행을 죽이지 않는다
                _rt_applied = dict(_rt_targets)
                _rt_blend = {"적용": False,
                             "사유": f"보정 예외: {str(e) or type(e).__name__}"[:200]}
            if isinstance(_rt_info, dict):
                _rt_info = dict(_rt_info)
                _rt_info["보정"] = _rt_blend
                ctx.reserve_target_info = _rt_info
        _alloc_info: dict = {}
        if _rt_applied and rows:
            try:
                rows, _alloc_info = allocate_reserve(rows, questions, _rt_applied)
            except Exception as e:      # 배분 실패로 실행을 죽이지 않는다
                _alloc_info = {"적용": False,
                               "사유": f"배분 예외: {str(e) or type(e).__name__}"[:200]}
        self._last_reserve_alloc = _alloc_info

        if persona_source == "nemotron":
            profile_cols = list(self.NEMOTRON_PROFILE_COLS)
        elif is_youth:
            # 청소년 모드(#15): 축 순서 고정, 정치 관심도 컬럼 없음.
            profile_cols = youth_profile_columns(persona_dims)
        else:
            profile_cols = [f"프로필_{dim}" for dim in persona_dims]
            if POLITICAL_INTEREST_DIM not in persona_dims:
                # C2 폴백으로 부여한 차원도 컬럼에 남긴다 (없으면 행에는
                # 있어도 col_order에서 잘려 나간다).
                profile_cols.append(f"프로필_{POLITICAL_INTEREST_DIM}")
        col_order = profile_cols + [q["id"] for q in questions]
        if youth_scene_mode and "장면" not in col_order:
            # 2단계 실행에서만 '장면' 열을 프로필 바로 뒤에 둔다
            # (A·off·성인 열 집합 불변 — T-S8).
            col_order = profile_cols + ["장면"] + [q["id"] for q in questions]
        df = pd.DataFrame(rows)
        df = df[[c for c in col_order if c in df.columns]]

        # 추정 확률 계측 확정 (워커 C) — fresh 배치 델타 합산 결과.
        mean_estimated_probs = {
            qid: {opt: total / est_counts[qid]
                  for opt, total in opts.items()}
            for qid, opts in est_sums.items()
            if est_counts.get(qid, 0) > 0
        }
        unmatched_total = float(sum(unmatched_keys.values()))
        self.last_estimation = {
            "mean_estimated_probs": mean_estimated_probs,
            "unmatched": {"keys": dict(unmatched_keys),
                          "total_mass": unmatched_total},
            "retry_counts": list(retry_counts),
        }
        # C3: 유보 상한 적용 요약 (계약 C3 — 워커 C가 ctx.cap_log에 쌓은
        # apply_reserve_cap info 목록). cap_log에는 "낮음" 응답자의
        # 평가 info가 전부 쌓인다 (상한이 걸린 것뿐 아니라 안 걸린 것도
        # 포함 — 그래야 summarize_cap_log의 "상한 적용 비율" 분모가
        # 전체 평가 건수가 된다). capped만으로 필터링하지 않고
        # getattr 결과를 그대로 summarize_cap_log에 넘긴다.
        # cap_log가 비어 있으면 키를 넣지 않는다. GenerationContext
        # 정의 파일을 건드리지 않기 위해 getattr 방어 코드로 읽는다.
        _cap_log = getattr(ctx, "cap_log", None) or []
        if _cap_log:
            self.last_estimation["상한 적용"] = summarize_cap_log(_cap_log)
        # 9차: 문항별 유보 목표 + 실현 유보 비중 (목표 대비 얼마나 눌렸는지
        # 화면·엑셀 메타에서 바로 보게 한다). 실현은 응답 행 집계다 —
        # 응답을 고치거나 버리지 않는다.
        _rt_info = getattr(ctx, "reserve_target_info", None)
        if isinstance(_rt_info, dict) and _rt_info.get("적용"):
            _rt_log = dict(_rt_info)
            try:
                _rt_log["실현"] = realized_reserve_shares(rows, questions)
            except Exception:
                _rt_log["실현"] = {}
            self.last_estimation["유보 목표"] = _rt_log
        # 10차: 유보 비율 정규화(집계 배분) 계측 — 배분 전→후와 이동 건수.
        _alloc = getattr(self, "_last_reserve_alloc", None)
        if isinstance(_alloc, dict) and _alloc:
            self.last_estimation["유보 정규화"] = _alloc
        # 4차 ①-A: 정당 지지 문항의 셀 단위 군소정당 상한 계측.
        # 정당 문항이 없는 프로젝트(680·일반 조사)는 트래커가 없어 키를 넣지 않는다.
        _party_balancers = getattr(ctx, "party_balancers", None) or {}
        if _party_balancers:
            self.last_estimation["군소 상한"] = summarize_party_balance(
                _party_balancers)
        # 4차 ①-B: 정치 블록 표 계측 (사용/폴백 여부·셀별 정당 분포·블록별
        # 응답자·블록×견제방향·표 원본). 정치 문항이 없어 전략이 선택되지
        # 않은 프로젝트(680·일반 조사)는 로그가 없어 키를 넣지 않는다.
        _block_log = getattr(ctx, "political_block_log", None)
        if isinstance(_block_log, dict) and _block_log:
            self.last_estimation["정치 블록 표"] = summarize_political_block(
                _block_log)
        self.last_execution = _read_execution_info()

        self.last_gen_meta = self._build_gen_meta(
            persona_source, nemotron_meta)
        # #32: 청소년 프롬프트 변형 — A/B 조 라벨링을 5단계 메타에서
        # 교차 확인할 수 있게 한 줄 남긴다(off도 남긴다 — 기준선 조도
        # 실행됐다는 사실을 확인해야 한다). 성인 모드에는 넣지 않는다.
        if is_youth:
            _variant_label = YOUTH_PROMPT_VARIANTS.get(youth_prompt_variant)
            self.last_gen_meta["청소년 프롬프트 변형"] = (
                f"{youth_prompt_variant} · {_variant_label}"
                if _variant_label else youth_prompt_variant)
        # #34: 장면 생성 2단계 실행 표시 — 조 라벨과 함께 장면 호출 규모를
        # 남긴다(재개 시에는 캐시 적중이라 호출 0회로 보인다 — 정상).
        if youth_scene_mode:
            _scene_lengths = list(getattr(ctx, "scene_lengths", None) or [])
            _avg_len = (sum(_scene_lengths) / len(_scene_lengths)
                        if _scene_lengths else 0.0)
            self.last_gen_meta["2단계 장면"] = "사용"
            self.last_gen_meta["장면 호출"] = (
                f"{int(getattr(ctx, 'scene_calls', 0) or 0)}회 · "
                f"평균 {_avg_len:.1f}자")
        # 4차 ①-A: 군소 상한 계측을 생성 기록에도 한 줄로 남긴다
        # (app.py metric은 문대리 3줄 — format_party_balance를 metric으로 표시).
        if _party_balancers:
            self.last_gen_meta["군소 상한"] = format_party_balance(
                self.last_estimation.get("군소 상한"))
        # 9차: 문항별 유보 목표/실현을 생성 기록에도 한 줄로 남긴다.
        _rt_meta = self.last_estimation.get("유보 목표")
        if isinstance(_rt_meta, dict) and _rt_meta.get("적용"):
            self.last_gen_meta["유보 목표"] = format_reserve_target(_rt_meta)
        # 13차: 거시·주택시장 맥락 블록 사용 여부 한 줄 (주거·자산 문항만).
        _macro_meta = summarize_macro_context(macro_result)
        if macro_result and (macro_result.get("block")
                             or macro_result.get("reason") not in
                             ("no_topic", "disabled")):
            self.last_gen_meta["거시 맥락"] = _macro_meta
        # 10차: 유보 비율 정규화 결과 한 줄.
        _alloc_meta = self.last_estimation.get("유보 정규화")
        if isinstance(_alloc_meta, dict) and _alloc_meta:
            self.last_gen_meta["유보 정규화"] = format_reserve_alloc(_alloc_meta)        # 4차 ①-B: 정치 블록 표 사용/폴백을 생성 기록에 한 줄로 남긴다
        # (5단계 metric은 문대리 1~3줄 — format_political_block).
        if isinstance(_block_log, dict) and _block_log:
            self.last_gen_meta["정치 블록 표"] = format_political_block(
                self.last_estimation.get("정치 블록 표"))
        # C2 (T3-4): 정치 관심도 축의 근거 출처를 결과 메타에 남긴다.
        # 청소년 모드는 정치 축을 쓰지 않으므로 이 줄을 넣지 않는다 (#15).
        if not is_youth:
            self.last_gen_meta["정치 관심도 근거"] = POLITICAL_INTEREST_SOURCE
        # C3: 교차쿼터 축 부여 결과 (계약 C1의 axes_info). 수동 모드에서는
        # axes_info가 없어 키를 넣지 않는다.
        _axes_info = getattr(self, "_last_axes_info", None)
        if isinstance(_axes_info, dict) and _axes_info:
            self.last_gen_meta["정치 성향 근거"] = IDEOLOGY_SOURCE
            self.last_gen_meta["교차쿼터 출처"] = (
                _axes_info.get("joint_source") or JOINT_SOURCE)
            self.last_gen_meta["교차쿼터 가드"] = _format_cell_guard(
                _axes_info.get("guard"))
            self.last_gen_meta["교차쿼터 셀 건수"] = _format_cell_counts(
                _axes_info.get("counts"))
        # 추정 계측 요약 (화면·엑셀 메타에 그대로 뜬다 — app.py 수정 없이
        # gen_meta → 프로젝트 저장 → 엑셀 메타 경로를 탄다).
        if (mean_estimated_probs or unmatched_total > 0
                or sum(retry_counts) > 0):
            _top_unm = sorted(unmatched_keys.items(),
                              key=lambda kv: -kv[1])[:3]
            _unm_txt = "; ".join(f"'{k}' {v:.3f}" for k, v in _top_unm)
            self.last_gen_meta["추정 계측"] = (
                f"평균 추정확률 문항 {len(mean_estimated_probs)}개; "
                f"미매칭 질량 총 {unmatched_total:.3f}"
                + (f" ({_unm_txt})" if _unm_txt else "")
                + f"; 재시도 총 {sum(retry_counts)}회 / {len(retry_counts)}배치"
            )
        _exec = self.last_execution or {}
        if _exec.get("fallback_used") or _exec.get("fallback_reason"):
            # 4차 ③: 사유(429/400/404)·시도 횟수·키 수까지 한 줄로 남긴다.
            # 사유가 없으면(구버전 기록·CLI) 기존 문구를 유지한다.
            # fallback_used는 '다음 키로 넘어감'≠지만, 모델만 바뀌는 폴백은
            # fallback_reason으로만 드러나므로 둘 다 트리거로 본다.
            self.last_gen_meta["실행"] = format_execution_summary(_exec)
        if resume_from:
            # 이어서 진행 표시를 메타에도 남긴다 (화면·엑셀 메타에 그대로 뜬다).
            self.last_gen_meta = dict(self.last_gen_meta or {})
            self.last_gen_meta["이어서 진행"] = (
                f"{resume_from}배치 완료 상태에서 이어서 진행"
                + ("" if cache_misses == 0
                   else f" (캐시 미커버 {cache_misses}건 LLM 재호출)"))

        # 분기 적용 메타: 적용된 규칙·공란 처리 건수·분기 문항별 유효 n.
        # "분기 스킵"은 app.py가 last_gen_meta를 그대로 화면·엑셀 메타에 합치므로
        # 별도 UI 수정 없이 표시된다.
        branched_qids = sorted(
            set(branch["requires"]) |
            {mid for rule in branch["skip_to"].values()
             for mid in _questions_between(question_order, rule["source"],
                                           rule["target"])})
        effective_n = {}
        for qid in branched_qids:
            if qid in df.columns:
                effective_n[qid] = int(
                    df[qid].map(lambda v: not _is_blank_answer(v)).sum())
        self.last_branch_meta = {
            "규칙": dict(branch["summaries"]),
            "공란 처리": dict(branch_blanked),
            "문항별 유효 n": effective_n,
            # 파싱에 실패한 branching 원문 — 적용 안 된 분기가 있으면
            # 여기서 확인한다 (무시이지 오류가 아니므로 경고로만 남긴다).
            "파싱 실패": dict(branch["unparsed"]),
        }
        if branch_blanked:
            self.last_gen_meta = dict(self.last_gen_meta or {})
            self.last_gen_meta["분기 스킵"] = "; ".join(
                f"{qid} {c}건 공란" for qid, c in sorted(branch_blanked.items()))

        return df


    @staticmethod
    def _build_gen_meta(persona_source: str,
                        nemotron_meta: dict | None) -> dict:
        """결과 화면·엑셀에 표시할 페르소나 출처 메타 (표시용 문자열 위주)."""
        if persona_source == "youth":
            # 청소년 모드(#15): 구조화 축·인구구성 쿼터 근거와 내부 검증 전용
            # 고지를 남긴다. 성인 앵커·정치 축 근거 문구는 붙이지 않는다.
            return {
                "페르소나 출처": YOUTH_MODE_LABEL,
                "쿼터 근거": YOUTH_SOURCE_NOTE,
                "청소년 모드 고지": (
                    "합성 응답입니다 — 실제 아동·청소년의 응답이 아니며 "
                    "내부 검증 전용입니다."),
            }
        if persona_source != "nemotron" or not nemotron_meta:
            return {
                "페르소나 출처": PERSONA_SOURCES["manual"],
            }
        relaxations = nemotron_meta.get("relaxations") or []
        relaxed = nemotron_meta.get("relaxed_count", 0)
        if relaxed == 0:
            quota_line = "100% (완화 없음)"
            relax_line = "없음"
        else:
            by_level: dict[str, int] = {}
            for r in relaxations:
                by_level[r["level"]] = by_level.get(r["level"], 0) + r["shortfall"]
            quota_line = (
                f"완화 {relaxed}건 "
                f"({', '.join(f'{lv} {c}건' for lv, c in sorted(by_level.items()))})"
            )
            relax_line = "; ".join(
                f"{r['cell'][0]} {r['cell'][1]} {r['cell'][2]} "
                f"{r['shortfall']}건 ({r['level']})"
                for r in relaxations[:5]
            )
            if len(relaxations) > 5:
                relax_line += f" 외 {len(relaxations) - 5}건"
        # 차원별 최대 편차 (목표 대비 실제)
        max_devs = []
        for dim, vals in (nemotron_meta.get("quota_achievement") or {}).items():
            dev = max((abs(v["actual_pct"] - v["target_pct"])
                       for v in vals.values()), default=0.0)
            max_devs.append(f"{dim} 최대 {dev:.1f}%p")
        meta = {
            "페르소나 출처": PERSONA_SOURCES["nemotron"],
            "Nemotron 발췌본": (
                f"{NEMOTRON_EXTRACT_VERSION} · "
                f"{NEMOTRON_EXTRACT_SIZE:,}건"
            ),
            "쿼터 달성": quota_line,
            "쿼터 편차": " · ".join(max_devs) if max_devs else "-",
            "완화 기록": relax_line,
            "쿼터 정규화": "예" if nemotron_meta.get("normalized") else "아니오",
            "쿼터 방식": ("건수 쿼터" if nemotron_meta.get("quota_mode") == "count"
                         else "비율 쿼터"),
            "지역 단위": ("시도 (17개)" if nemotron_meta.get("region_level") == "province"
                         else "권역 (5개)"),
        }
        warning = nemotron_meta.get("count_quota_warning")
        if warning:
            meta["건수 쿼터 경고"] = warning
            if nemotron_meta.get("count_quota_fill"):
                meta["건수 쿼터 채움"] = (
                    f"부족분 {nemotron_meta['count_quota_fill']}건을 "
                    "발췌본 분포대로 채움")
            truncated = nemotron_meta.get("count_quota_truncated") or []
            if truncated:
                meta["건수 쿼터 절단"] = "; ".join(
                    f"{'|'.join(map(str, t['cell']))} "
                    f"{t['from']}건→{t['to']}건" for t in truncated[:5])
        return meta

# ----------------------------------------------------------------------------
# 합성 표기 표준화 (Phase 2)
# ----------------------------------------------------------------------------
# 다운로드 산출물(xlsx/docx)과 수정 설문지 초안은 합성 응답 기반 사전 테스트
# 결과임을 표지에 명시한다. 표기는 추가만 하고 기존 시트·컬럼·표 구조는
# 그대로 둔다.
_SYNTHETIC_LABEL = "[합성 응답 · Pre-test]"

_SYNTHETIC_NOTE = (
    "본 산출물은 합성 응답(가상 응답) 기반 사전 테스트(Pre-test) 결과입니다. "
    "실제 조사 전 실측으로 확정해야 합니다."
)


def _normalize_finding_text(value) -> str:
    """finding/문항 텍스트 비교용 정규화: NFKC + 공백 정리."""
    return re.sub(r"\s+", " ",
                  unicodedata.normalize("NFKC", str(value or ""))).strip()


def _finding_matches_question(finding: dict, question: dict) -> bool:
    """진단 finding이 해당 문항에 대한 것인지 느슨하게 매칭한다.

    diagnose()는 '문항' 값으로 문항 텍스트(qtext)를 넣지만, 다른 호출부는
    문항 ID(Q12 등)를 넣을 수 있다. 그래서 ID가 일치하면 ID로, 아니면
    텍스트 포함 여부로 매칭한다. "(전체)"·"(패널 구성)" 같은 문항 무관
    finding은 어떤 문항과도 매칭하지 않는다 (요약에만 들어간다).
    """
    if not isinstance(finding, dict) or not isinstance(question, dict):
        return False
    f_q = _normalize_finding_text(finding.get("문항", ""))
    if not f_q:
        return False
    qid = _normalize_finding_text(question.get("id", ""))
    qtext = _normalize_finding_text(question.get("text", ""))
    if qid:
        # ID 정확 일치 또는 "Q12. ..."처럼 ID로 시작하는 표기
        if f_q == qid:
            return True
        if re.match(rf"{re.escape(qid)}(?![0-9])", f_q):
            return True
    if qtext and f_q:
        # 텍스트 정확 일치 또는 한쪽이 다른 쪽을 포함 (짧은 문자열의
        # 우연한 부분일치는 제외 — 8자 이상일 때만 포함 매칭).
        if f_q == qtext:
            return True
        if len(f_q) >= 8 and (f_q in qtext or qtext in f_q):
            return True
    return False


def _findings_for_question(question: dict,
                           findings: list[dict]) -> list[dict]:
    """한 문항에 매칭되는 findings만 골라낸다 (원본 순서 유지)."""
    return [f for f in (findings or [])
            if _finding_matches_question(f, question)]


def _improvement_rows(findings: list[dict]) -> list[dict]:
    """'개선 제안' 섹션용으로 findings를 정규화한다 (.get() 안전 접근)."""
    rows = []
    for f in (findings or []):
        if not isinstance(f, dict):
            continue
        rows.append({
            "문항": str(f.get("문항", "") or ""),
            "문제": str(f.get("문제", "") or ""),
            "근거": str(f.get("근거", "") or ""),
            "해결책": str(f.get("해결책", "") or ""),
            "심각도": str(f.get("심각도", "") or ""),
        })
    return rows


# 교차분석에 쓸 프로필 축 — 앞에 있는 것부터 쓴다 (있을 때만).
CROSSTAB_DIMENSIONS = ("프로필_연령대", "프로필_성별", "프로필_지역")
# 교차표에 넣을 보기 수 상한. 넘는 보기는 '기타'로 묶는다.
CROSSTAB_MAX_OPTIONS = 5
# '모르겠다'류 보기를 찾는 조각 — 유보 비중 소견에만 쓴다.
_UNDECIDED_FRAGMENTS = ("모르겠", "유보", "해당 없음")


def pick_crosstab_dimension(df: pd.DataFrame) -> str | None:
    """교차분석에 쓸 프로필 축 하나를 고른다. 없으면 None."""
    if df is None or df.empty:
        return None
    for col in CROSSTAB_DIMENSIONS:
        if col in df.columns and df[col].notna().any():
            return col
    return None


def crosstab_dimensions(df: pd.DataFrame,
                        configured=None) -> list[str]:
    """보고서에 넣을 교차분석 축 목록 — 데이터에 있고 값이 2개 이상인 축.

    기본은 연령대·성별·지역(권역) 전부다(이슈 #122). ``configured``로 순서나
    부분집합을 지정할 수 있고, 없으면 예전처럼 연령대만 쓰려면
    ``[pick_crosstab_dimension(df)]``를 넘기면 된다.
    """
    if df is None or getattr(df, "empty", True):
        return []
    dims: list[str] = []
    for dim in (configured or CROSSTAB_DIMENSIONS):
        if dim not in df.columns:
            continue
        values = df[dim].dropna().astype(str)
        if values.nunique() >= 2:
            dims.append(dim)
    return dims


def _question_heading(question: dict) -> str:
    """문항 소제목 — 'Q1. 문항 문구'처럼 문항 번호를 함께 적는다."""
    question = question or {}
    qid = str(question.get("id") or "").strip()
    text = str(question.get("text") or "").strip()
    if qid and text:
        return f"{qid}. {text}"
    return text or qid


def crosstab_by_dimension(df: pd.DataFrame, qid: str, dimension: str,
                          max_options: int = CROSSTAB_MAX_OPTIONS,
                          question: dict | None = None
                          ) -> tuple[list[str], list[dict]]:
    """문항 × 프로필 축 교차표 (행 백분율) — (보기 목록, 행 목록).

    각 행은 ``{"구분": 값, "n": 건수, "비율": {보기: %}}`` 이고, 행 안의
    비율 합은 100이다(공란·결측은 분모에서 빼지 않고 '해당 없음'으로 센다).
    결측(NaN) 비율은 화면·보고서에서 '해당 없음' 하나로 합친다.
    보기가 max_options를 넘으면 남는 보기를 '기타'로 묶는다.
    ``question``을 주면 척도형 문항의 보기 원순서를 지킨다.
    """
    if df is None or df.empty or qid not in df.columns or dimension not in df.columns:
        return [], []
    frame = df[[dimension, qid]].copy()
    frame[dimension] = frame[dimension].fillna("(미상)").astype(str)
    answers = frame[qid].astype(object)
    answers = answers.where(~answers.isna(), "")
    answers = answers.astype(str).map(
        lambda v: "해당 없음" if _is_blank_answer(v) else v)
    frame["_answer"] = answers

    counts = frame.groupby([dimension, "_answer"]).size().unstack(fill_value=0)
    if counts.empty:
        return [], []
    totals = counts.sum(axis=1)
    stacked = counts.div(totals, axis=0) * 100.0

    order = counts.sum(axis=0).sort_values(ascending=False).index.tolist()
    order = ordered_options(question, order)     # 척도형이면 원순서 유지
    options = order[:max_options]
    rest = order[max_options:]
    rows = []
    for label in totals.index:
        share = {opt: float(stacked.loc[label, opt]) for opt in options}
        if rest:
            share["기타"] = float(stacked.loc[label, rest].sum())
        rows.append({"구분": str(label), "n": int(totals.loc[label]),
                     "비율": share})
    return list(options) + (["기타"] if rest else []), rows


def report_highlights(df: pd.DataFrame, questions: list[dict] | None,
                      findings: list[dict] | None,
                      dimension: str | None) -> list[str]:
    """리포트 '핵심 소견' 문장 목록 — 데이터에서 계산한 값만 쓴다.

    LLM을 부르지 않고, 임계값을 넘지 않은 문제를 만들어 내지 않는다.
    계산할 수 없는 항목은 그 문장을 아예 넣지 않는다.
    """
    if df is None or df.empty:
        return []
    questions = [q for q in (questions or []) if isinstance(q, dict)]
    out = [f"합성 응답 {len(df):,}건 · 문항 {len(questions)}개"
           + (f" · 교차분석 축 {dimension.replace('프로필_', '')}"
              if dimension else "")]

    # 1) 가장 쏠린 문항 — 최다 보기 비중이 가장 큰 문항
    top = None
    for q in questions:
        qid = q.get("id")
        if not qid or qid not in df.columns:
            continue
        series = df[qid].astype(object).where(~df[qid].isna(), "").astype(str)
        series = series[~series.map(_is_blank_answer)]
        if series.empty:
            continue
        share = series.value_counts(normalize=True)
        label = str(share.index[0])
        value = float(share.iloc[0]) * 100.0
        if top is None or value > top[2]:
            top = (qid, label, value)
    if top:
        out.append(f"가장 쏠린 문항은 {top[0]} — '{top[1]}' {top[2]:.1f}%입니다.")

    # 2) 프로필 축에 따라 가장 갈리는 문항 — 최다 보기 비중의 최대−최소
    spread = None
    if dimension:
        for q in questions:
            qid = q.get("id")
            options, rows = crosstab_by_dimension(df, qid, dimension)
            if not rows or not options:
                continue
            main = options[0]
            values = [r["비율"].get(main, 0.0) for r in rows if r["n"] >= 5]
            if len(values) < 2:
                continue
            gap = max(values) - min(values)
            if spread is None or gap > spread[3]:
                spread = (qid, main, (min(values), max(values)), gap)
    if spread:
        low, high = spread[2]
        out.append(
            f"{spread[0]}의 '{spread[1]}' 응답은 "
            f"{dimension.replace('프로필_', '')}별 {low:.1f}~{high:.1f}% "
            f"(격차 {spread[3]:.1f}%p)로 가장 크게 갈립니다.")

    # 3) '모르겠다'류 응답이 가장 많은 문항
    undecided = None
    for q in questions:
        qid = q.get("id")
        if not qid or qid not in df.columns:
            continue
        series = df[qid].astype(object).where(~df[qid].isna(), "").astype(str)
        hit = series.map(
            lambda v: any(frag in v for frag in _UNDECIDED_FRAGMENTS))
        if not hit.any():
            continue
        value = float(hit.mean()) * 100.0
        if undecided is None or value > undecided[1]:
            undecided = (qid, value)
    if undecided:
        out.append(f"'모르겠다·유보' 응답은 {undecided[0]}에서 "
                   f"{undecided[1]:.1f}%로 가장 많습니다.")

    # 4) 진단 findings 요약 (없으면 '없음'을 사실대로)
    high = sum(1 for f in (findings or [])
               if isinstance(f, dict) and f.get("심각도") == "높음")
    mid = sum(1 for f in (findings or [])
              if isinstance(f, dict) and f.get("심각도") not in ("높음",))
    if findings:
        out.append(f"진단에서 {len(findings)}건(높음 {high}건, 중간 {mid}건)이 "
                   "보고되었습니다. 항목별 근거와 해결책은 프리테스트 보고서에 "
                   "정리했습니다.")
    else:
        out.append("진단에서 임계값을 넘은 문제는 보고되지 않았습니다.")
    return out


def _question_type_label(qtype: str) -> str:
    """문항 유형 코드를 표시용 라벨로 바꾼다 (미등록 유형은 코드 그대로)."""
    try:
        return get_question_type(qtype).label
    except Exception:
        return str(qtype or "")


_REPORT_FONT = "Pretendard"     # 보고서·차트 공통 폰트 (assets/fonts 번들)


def _set_rfonts(rpr, font_name: str = _REPORT_FONT) -> None:
    """``w:rPr`` 하나의 폰트를 Pretendard로 바꾼다.

    Word의 제목·표 스타일은 ``w:asciiTheme`` 같은 *테마* 폰트를 쓰기 때문에
    ``w:ascii``만 바꿔서는 화면에 적용되지 않는다. 테마 속성을 지우고
    ascii·hAnsi·eastAsia·cs 네 자리를 모두 같은 이름으로 채운다(한글 포함).
    """
    from docx.oxml.ns import qn

    try:
        rfonts = rpr.get_or_add_rFonts()
    except AttributeError:               # 일반 lxml 요소로 읽힌 경우
        rfonts = rpr.find(qn("w:rFonts"))
        if rfonts is None:
            from docx.oxml import OxmlElement
            rfonts = OxmlElement("w:rFonts")
            rpr.insert(0, rfonts)
    for attr in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
        if rfonts.get(qn(attr)) is not None:
            del rfonts.attrib[qn(attr)]
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        rfonts.set(qn(attr), font_name)


def _apply_docx_fonts(doc, font_name: str = _REPORT_FONT) -> None:
    """문서 전체(스타일·본문·표·머리글/바닥글)의 폰트를 Pretendard로 통일한다.

    스타일 정의(docDefaults 포함)와 실제 run에 모두 적용해야 Word가 테마
    폰트로 되돌리지 않는다. 문서를 저장하기 직전에 한 번 호출한다.
    """
    from docx.oxml.ns import qn

    for rpr in doc.styles.element.iter(qn("w:rPr")):
        _set_rfonts(rpr, font_name)
    for style in doc.styles:
        try:
            if style.font is not None:
                style.font.name = font_name
        except Exception:            # 폰트가 없는 스타일은 건너뛴다
            continue

    paragraphs = list(doc.paragraphs)
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                paragraphs.extend(cell.paragraphs)
    for section in doc.sections:
        for part in (section.header, section.footer,
                     section.first_page_header, section.first_page_footer,
                     section.even_page_header, section.even_page_footer):
            try:
                paragraphs.extend(part.paragraphs)
            except Exception:
                continue
    for par in paragraphs:
        for run in par.runs:
            _set_rfonts(run._element.get_or_add_rPr(), font_name)


# ---------------------------------------------------------------------------
# 페이지 나눔 — 문항 소제목·표·차트를 한 묶음으로 (이슈 #122)
# ---------------------------------------------------------------------------
# Word의 keep_with_next만으로는 렌더러(Word·Google Docs)에 따라 표와 그림이
# 갈라진다. 묶음 높이를 미리 어림해 들어갈 자리가 없으면 **명시적 페이지
# 나눔**을 먼저 넣는다. 어림값은 조금 넉넉하게(여백 포함) 잡는다.
_PAGE_USABLE_CM = 23.0          # A4 29.7cm - 여백 2.5cm씩 - 여유분 1.7cm
_TABLE_HEADER_CM = 0.9
_TABLE_ROW_CM = 0.58
_HEADING_L2_CM = 1.4
_CAPTION_CM = 0.9               # 그림 캐션 + 그림 아래 여백
_GROUP_PAD_CM = 0.3             # 묶음 사이 여유(어림 오차 흡수)
_BULLET_CM = 0.55
_FIGURE_WIDTH_IN = 6.6          # report_charts.FIGURE_WIDTH_IN와 같아야 한다
_CHART_PRINT_CM = 15.5          # 보고서에 넣는 그림 폭(_CHART_WIDTH_CM와 같다)


def _chart_height_cm(row_count: int, option_count: int = 0,
                     stacked: bool = False) -> float:
    """차트 인쇄 높이(cm) 근사 — report_charts의 높이 공식과 같게 유지한다."""
    scale = _CHART_PRINT_CM / (_FIGURE_WIDTH_IN * 2.54)
    if stacked:
        ncol = 2 if option_count > 4 else min(option_count, 3) or 1
        legend_rows = math.ceil(option_count / ncol)
        inches = max(1.8, 0.42 * row_count + 0.65 + 0.26 * legend_rows)
    else:
        inches = max(1.4, 0.36 * row_count + 0.45)
    return inches * 2.54 * scale


class _PageTracker:
    """지금까지 쓴 페이지 높이를 어림해, 묶음이 안 들어가면 페이지를 나눈다.

    나눔은 별도 빈 문단이 아니라 다음 제목의 ``page_break_before``로 걷는다 —
    빈 문단이 페이지를 하나 더 먹어 빈 페이지가 생기는 것을 막는다.
    """

    def __init__(self, used_cm: float = 0.0):
        self.used = used_cm

    def add(self, height_cm: float) -> None:
        self.used += height_cm

    def must_break(self, height_cm: float) -> bool:
        """다음 묶음이 지금 페이지에 안 들어가면 True."""
        return bool(self.used) and self.used + height_cm > _PAGE_USABLE_CM

    def advance(self, height_cm: float, broke: bool) -> None:
        self.used = height_cm if broke else self.used + height_cm

    def table_cm(self, row_count: int) -> float:
        return _TABLE_HEADER_CM + _TABLE_ROW_CM * max(1, row_count)


def _table_height_cm(headers, rows, widths_cm=None) -> float:
    """표 인쇄 높이(cm) — 긴 보기 라벨이 여러 줄로 접히는 것을 반영한다.

    행 수만으로 어림하면(예: 30자 보기가 세 줄로 접히는 서울대공원 다중선택
    문항) 실제 표가 더 높아져, 그림+표 묶음이 페이지에서 갈라진다.
    """
    headers = [str(h) for h in headers]
    widths = list(widths_cm) if widths_cm else _auto_column_widths(headers, rows)
    chars_per_cm = 3.6                      # 10pt Pretendard 기준(한글 1자≈2단위)
    # 머리글
    head_lines = max([math.ceil(_display_width(h) / max(1.0, w * chars_per_cm))
                      for h, w in zip(headers, widths)] or [1])
    total = _TABLE_HEADER_CM + max(0, head_lines - 1) * 0.42
    for values in rows:
        lines = 1
        for value, w in zip(values, widths):
            lines = max(lines, math.ceil(_display_width(str(value))
                                         / max(1.0, w * chars_per_cm)))
        total += max(_TABLE_ROW_CM, 0.42 * lines + 0.16)
    return total


def _setup_docx_document():
    """보고서용 DOCX 문서 뼈대 (Pretendard 기본 폰트 · 10pt)."""
    from docx import Document
    from docx.shared import Pt

    doc = Document()
    doc.styles["Normal"].font.size = Pt(10)
    _apply_docx_fonts(doc)
    _apply_report_heading_style(doc)
    return doc


def _apply_report_heading_style(doc) -> None:
    """표지·제목을 논문식으로 단순하게 — 기본 템플릿의 파란 밑줄과 네이비를 지운다."""
    from docx.oxml.ns import qn
    from docx.shared import RGBColor

    title = doc.styles["Title"]
    p_pr = title.element.pPr
    if p_pr is not None:                 # 표지 제목 아래 파란 가로선 제거
        for borders in p_pr.findall(qn("w:pBdr")):
            p_pr.remove(borders)
    for name in ("Title", "Heading 1", "Heading 2", "Heading 3"):
        try:
            doc.styles[name].font.color.rgb = RGBColor.from_string(
                _APA_CHARCOAL)
        except (KeyError, AttributeError):
            continue


# ---------------------------------------------------------------------------
# Word 보고서 (결과 보고서 · 프리테스트 보고서) — 이슈 #113
# ---------------------------------------------------------------------------
# 보고서는 두 가지로 나뉜다.
#   · 결과 보고서  : 조사 결과(문항별 분포·연령대별 교차분석 + 차트) 중심
#   · 프리테스트 보고서: 설문지 사전 진단(이슈 목록·해결책·재테스트 안내) 전용
# 두 보고서는 같은 표·같은 수치를 쓰고, 차트는 표 값을 그대로 그린다.
_RESULT_REPORT_TITLE = "조사 결과 보고서"
_PRETEST_REPORT_TITLE = "설문지 프리테스트 진단 보고서"
_CHART_WIDTH_CM = 15.5          # A4 본문 폭에 맞춘 그림 폭
_SEVERITY_ORDER = ("높음", "중간", "참고", "낮음")

# 진단 문제 문구 → 보고서용 진단 유형 (앞에서부터 먼저 맞는 것)
_FINDING_TYPES = (
    ("천장/바닥", "천장/바닥 효과 (응답 쏠림)"),
    ("저분산", "저분산 (보기 미활용)"),
    ("부실 주관식", "부실 주관식 응답"),
    ("구조적 0", "보기 미출현 (구조적 0)"),
    ("동일 응답 패턴", "동일 응답 패턴"),
    ("앵커 불일치", "앵커 불일치"),
    ("패널-모집단", "패널-모집단 분포 차이"),
    ("교차쿼터", "교차쿼터 셀 편차"),
    ("무응답", "무응답 과다"),
)


def finding_type_label(finding: dict) -> str:
    """진단 결과 하나의 '진단 유형' 라벨 — 문제 문구에서 규칙으로 분류한다."""
    problem = str((finding or {}).get("문제", "") or "")
    for key, label in _FINDING_TYPES:
        if key in problem:
            return label
    return problem.split("—")[0].strip() or "기타"


def severity_counts(findings: list[dict]) -> list[tuple[str, int]]:
    """심각도별 건수 — 알려진 순서(높음·중간·참고·낮음) 뒤에 나머지."""
    counts: dict[str, int] = {}
    for f in findings or []:
        if not isinstance(f, dict):
            continue
        sev = str(f.get("심각도", "") or "미지정")
        counts[sev] = counts.get(sev, 0) + 1
    ordered = [(s, counts.pop(s)) for s in _SEVERITY_ORDER if s in counts]
    ordered += sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return ordered


def type_counts(findings: list[dict]) -> list[tuple[str, int]]:
    """진단 유형별 건수 — 많은 유형부터."""
    counts: dict[str, int] = {}
    for f in findings or []:
        if not isinstance(f, dict):
            continue
        label = finding_type_label(f)
        counts[label] = counts.get(label, 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))


def option_summary_rows(df: pd.DataFrame, qid: str,
                        question: dict | None = None
                        ) -> list[tuple[str, int, float]]:
    """문항 분포의 ``(보기, 건수, 비율%)`` — 표와 차트가 같은 값을 쓰게 한다.

    공란·결측은 '해당 없음' 하나로 합치고, 비율의 분모는 전체 응답자 수다.
    순서: 척도형(리커트·순서형) 문항은 **보기 원순서(척도순)**를 지키고,
    명목형 문항만 빈도 내림차순이다(이슈 #122, 피투 의견).
    """
    if df is None or getattr(df, "empty", True) or qid not in df.columns:
        return []
    total = len(df)
    if not total:
        return []
    if str((question or {}).get("type")) == "multi":
        # 다중선택: 응답 문자열("보기A;보기B")을 보기 단위로 풀어 센다.
        # (조합 문자열을 그대로 세면 'A;B' 같은 조합이 하나의 보기가 돼
        #  분포가 읽히지 않는다 — 2026-12-05 서울대공원 보고서에서 확인)
        counter: dict[str, int] = {}
        blank = 0
        for raw in df[qid].astype(str):
            parts = [p.strip() for p in str(raw).split(MULTI_SEP) if p.strip()]
            if not parts:
                blank += 1
                continue
            for part in parts:
                counter[part] = counter.get(part, 0) + 1
        rows = [(opt, counter[opt], counter[opt] / total * 100.0)
                for opt in ordered_options(question, list(counter))]
        if blank:
            rows.append(("해당 없음", blank, blank / total * 100.0))
        return rows
    counts = df[qid].astype(str).value_counts()
    present = [str(v) for v in counts.index if not _is_blank_answer(v)]
    lookup = {str(v): int(c) for v, c in counts.items()}
    rows = [(value, lookup.get(value, 0),
             lookup.get(value, 0) / total * 100.0)
            for value in ordered_options(question, present)]
    blank = int(sum(c for v, c in counts.items() if _is_blank_answer(v)))
    if blank:
        rows.append(("해당 없음", blank, blank / total * 100.0))
    return rows


# 척도형 문항 유형 코드 — 보기 원순서(척도순)를 지킨다.
_ORDINAL_TYPES = ("likert", "scale", "ordinal", "rank", "ordering")
# 극성 쌍 — 유형이 '단일선택'이어도 이 쌍이 보기에 있으면 척도로 본다.
_POLAR_PAIRS = (("오를", "내릴"), ("상승", "하락"), ("증가", "감소"),
                ("늘", "줄"), ("찬성", "반대"), ("좋아", "나빠"),
                ("만족", "불만족"), ("매우", "전혀"), ("긍정", "부정"),
                ("높", "낮"))


def is_ordinal_question(question: dict | None) -> bool:
    """척도형 문항인지 — 유형이 리커트·순서형이거나, 보기가 극성 쌍을 이룰 때.

    앱이 척도 문항을 '단일선택'으로 저장해도 보기(오를/변화 없을/내릴 등)가
    극성 쌍을 이루면 척도로 보고 원순서를 지킨다. 명목형(보기 나열)은
    빈도순 그대로다.
    """
    question = question or {}
    if str(question.get("type", "")).strip().lower() in _ORDINAL_TYPES:
        return True
    options = [str(o) for o in (question.get("options") or []) if str(o).strip()]
    if len(options) < 3:
        return False
    core = [o for o in options
            if not any(fragment in o for fragment in _UNDECIDED_FRAGMENTS)]
    text = " ".join(core)
    return any(first in text and second in text
               for first, second in _POLAR_PAIRS)


def ordered_options(question: dict | None, present_values) -> list[str]:
    """표·차트에 쓸 보기 순서 — 척도형이면 보기 원순서, 명목형이면 빈도순.

    ``present_values``는 데이터에 있는 보기를 빈도 내림차순으로 넘긴다.
    원순서에 있는 보기를 먼저 세우고, 원순서에 없는 값은 뒤에 붙인다.
    """
    present = [str(v) for v in (present_values or [])]
    if not is_ordinal_question(question):
        return present
    declared = [str(o) for o in ((question or {}).get("options") or [])]
    ordered = [value for value in declared if value in present]
    ordered += [value for value in present if value not in ordered]
    return ordered


def profile_composition_rows(df: pd.DataFrame,
                             max_values: int = 8) -> list[dict]:
    """응답자 구성 — 프로필 축별 값·인원·비율(%). 축마다 상위 max_values개."""
    if df is None or getattr(df, "empty", True):
        return []
    total = len(df)
    rows: list[dict] = []
    for dim in CROSSTAB_DIMENSIONS:
        if dim not in df.columns or not df[dim].notna().any():
            continue
        vc = df[dim].fillna("(미상)").astype(str).value_counts()
        name = dim.replace("프로필_", "")
        for value, cnt in list(vc.items())[:max_values]:
            rows.append({"축": name, "값": str(value), "건수": int(cnt),
                         "비율": int(cnt) / total * 100.0})
        rest = int(vc.iloc[max_values:].sum())
        if rest:
            rows.append({"축": name, "값": "기타", "건수": rest,
                         "비율": rest / total * 100.0})
    return rows


def pretest_summary(df: pd.DataFrame, findings: list[dict],
                    questions: list[dict]) -> dict:
    """프리테스트 보고서 개요 — 총평 문장과 심각도·유형별 표."""
    findings = [f for f in (findings or []) if isinstance(f, dict)]
    questions = [q for q in (questions or []) if isinstance(q, dict)]
    severity = severity_counts(findings)
    types = type_counts(findings)
    affected = [q for q in questions
                if _findings_for_question(q, findings)]
    if not findings:
        verdict = ("전 문항 양호 — 진단 임계값을 넘는 문제가 발견되지 않았습니다. "
                   "이 설문지는 본조사로 진행할 수 있습니다.")
    else:
        sev_text = "·".join(f"{s} {c}건" for s, c in severity)
        verdict = (f"이슈 {len(findings)}건({sev_text})이 문항 {len(questions)}개 중 "
                   f"{len(affected)}개에서 보고되었습니다. 아래 해결책을 반영한 뒤 "
                   "2회차 프리테스트로 개선 여부를 확인하십시오.")
    return {"총평": verdict, "심각도": severity, "유형": types,
            "이슈 문항 수": len(affected)}


def _now_kst():
    """현재 시각(KST) — 서버(UTC)와 무관하게 앱과 같은 기준을 쓴다 (B-2)."""
    from datetime import datetime, timedelta, timezone
    return datetime.now(timezone(timedelta(hours=9)))


def _docx_cover(doc, title_text: str, df: pd.DataFrame, meta: dict | None,
                subtitle: str | None = None) -> None:
    """표지 — 제목·생성일시·합성 표기·근거(문항/응답).

    생성일시는 앱과 같은 KST 기준이다. 서버(UTC) 시각을 그대로 적으면
    '기본 정보'의 생성일시와 9시간 어긋난다.
    """
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt, RGBColor


    title = doc.add_heading(title_text, level=0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    if subtitle:
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(subtitle)
        run.font.size = Pt(10)
        run.font.color.rgb = RGBColor(0x5A, 0x6E, 0x6B)

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run(f"생성일시: {_now_kst().strftime('%Y-%m-%d %H:%M')} KST")
    run.font.size = Pt(9)
    run.font.color.rgb = RGBColor(0x66, 0x66, 0x66)

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run(_SYNTHETIC_LABEL)
    run.bold = True
    run.font.size = Pt(11)

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run(_SYNTHETIC_NOTE)
    run.font.size = Pt(9)
    run.font.color.rgb = RGBColor(0x66, 0x66, 0x66)

    if df is not None and not getattr(df, "empty", True):
        qids = [str(c) for c in df.columns if not str(c).startswith("프로필_")]
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(f"근거 — 문항 {len(qids)}개"
                        + (f" ({', '.join(qids)})" if qids else "")
                        + f", 응답 {len(df):,}건")
        run.font.size = Pt(9)
        run.font.color.rgb = RGBColor(0x66, 0x66, 0x66)
    doc.add_paragraph()


# ---------------------------------------------------------------------------
# APA(booktabs) 표 스타일 — 미국 학술 논문 표 모양 (이슈 #115)
# ---------------------------------------------------------------------------
# 세로선·줄무늬 없이 가로 3선만 쓴다.
#   표 위·아래 = 굵은 실선(1.5pt) · 머리글 아래 = 중간선(0.75pt)
#   데이터 행 사이 = 선 없음(셀 상하 여백으로 구분)
_APA_CHARCOAL = "17242C"      # 머리글·본문 글자색 (다크 차콜)
_APA_RULE_SZ = 12             # 1.5pt — 표 위·아래 굵은 선 (w:sz 단위 1/8pt)
_APA_HEADER_RULE_SZ = 6       # 0.75pt — 머리글 아래 중간선
_APA_CELL_MARGIN_TB = 80      # 셀 위·아래 여백 (dxa = 1/20pt, 약 0.14cm)
_APA_CELL_MARGIN_LR = 110     # 셀 좌·우 여백
_APA_TABLE_FONT_PT = 9.0      # 표 본문 글자 크기
_APA_TABLE_WIDTH_CM = 15.5    # A4 본문 폭 — 표가 넘치지 않게
_NUMERIC_HINTS = ("건수", "비율", "인원", "n", "N", "%", "명", "%p")


def _looks_numeric(value) -> bool:
    """표 값이 숫자(건수·비율·인원)인지 — 쉼표·단위(%, 건, 명)·†(소표본) 허용."""
    text = str("" if value is None else value).strip().replace(",", "")
    text = text.replace("†", "").strip()
    if not text:
        return False
    return bool(re.fullmatch(r"-?\d+(?:\.\d+)?\s*(?:%|%p|건|명|개|점)?", text))


def _is_numeric_header(header) -> bool:
    text = str(header or "").strip()
    return any(text == hint or hint in text for hint in _NUMERIC_HINTS)


def _table_alignments(headers, rows, align=None) -> list[str]:
    """열별 정렬 — 숫자 열은 오른쪽, 나머지는 왼쪽.

    ``align``을 주면 그 값을 쓴다("left"/"right"/"center", 또는 l/r/c).
    없으면 값의 과반이 숫자 모양인 열을 오른쪽 정렬로 본다.
    """
    if align:
        mapping = {"l": "left", "r": "right", "c": "center"}
        return [mapping.get(str(a).lower(), str(a).lower()) for a in align]
    result: list[str] = []
    for index, header in enumerate(headers):
        values = [row[index] for row in rows
                  if index < len(row) and str(row[index]).strip()]
        numeric = bool(values) and \
            sum(1 for v in values if _looks_numeric(v)) * 2 >= len(values)
        if not values:
            numeric = _is_numeric_header(header)
        result.append("right" if numeric else "left")
    return result


def _set_border_attrs(element, size: int | None) -> None:
    """테두리 요소 하나에 실선/없음 속성을 넣는다."""
    from docx.oxml.ns import qn

    if not size:
        element.set(qn("w:val"), "nil")
        element.set(qn("w:sz"), "0")
        element.set(qn("w:space"), "0")
        element.set(qn("w:color"), "auto")
        return
    element.set(qn("w:val"), "single")
    element.set(qn("w:sz"), str(size))
    element.set(qn("w:space"), "0")
    element.set(qn("w:color"), _APA_CHARCOAL)


def _set_table_rules(table) -> None:
    """표 테두리 — 위·아래 굵은 선만 남기고 세로선·행 사이 선은 없앤다."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tbl_pr = table._tbl.tblPr
    borders = tbl_pr.find(qn("w:tblBorders"))
    if borders is None:
        borders = OxmlElement("w:tblBorders")
        tbl_pr.insert_element_before(
            borders, "w:shd", "w:tblLayout", "w:tblCellMar", "w:tblLook",
            "w:tblCaption", "w:tblDescription")
    for edge, size in (("top", _APA_RULE_SZ), ("left", None),
                       ("bottom", _APA_RULE_SZ), ("right", None),
                       ("insideH", None), ("insideV", None)):
        element = borders.find(qn(f"w:{edge}"))
        if element is None:
            element = OxmlElement(f"w:{edge}")
            borders.append(element)
        _set_border_attrs(element, size)

    # 줄무늬(밴딩) 음영이 생길 자리를 맊는다 — 표 스타일이 없어도 방지.
    look = tbl_pr.find(qn("w:tblLook"))
    if look is None:
        look = OxmlElement("w:tblLook")
        tbl_pr.append(look)
    for attr, value in (("w:firstRow", "1"), ("w:lastRow", "1"),
                        ("w:firstColumn", "0"), ("w:lastColumn", "0"),
                        ("w:noHBand", "1"), ("w:noVBand", "1")):
        look.set(qn(attr), value)


def _set_table_cell_margins(table) -> None:
    """셀 상하 패딩 — 행 사이 선이 없어도 답답하지 않게."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tbl_pr = table._tbl.tblPr
    margins = tbl_pr.find(qn("w:tblCellMar"))
    if margins is None:
        margins = OxmlElement("w:tblCellMar")
        tbl_pr.insert_element_before(
            margins, "w:tblLook", "w:tblCaption", "w:tblDescription")
    for edge, dxa in (("top", _APA_CELL_MARGIN_TB),
                      ("left", _APA_CELL_MARGIN_LR),
                      ("bottom", _APA_CELL_MARGIN_TB),
                      ("right", _APA_CELL_MARGIN_LR)):
        element = margins.find(qn(f"w:{edge}"))
        if element is None:
            element = OxmlElement(f"w:{edge}")
            margins.append(element)
        element.set(qn("w:w"), str(dxa))
        element.set(qn("w:type"), "dxa")


def _set_cell_bottom_rule(cell, size: int) -> None:
    """셀 아래 테두리 — 머리글 아래 중간선, 표 마지막 행 굵은 선."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tc_pr = cell._tc.get_or_add_tcPr()
    borders = tc_pr.find(qn("w:tcBorders"))
    if borders is None:
        borders = OxmlElement("w:tcBorders")
        tc_pr.insert_element_before(
            borders, "w:shd", "w:noWrap", "w:tcMar", "w:textDirection",
            "w:tcFitText", "w:vAlign", "w:hideMark")
    bottom = borders.find(qn("w:bottom"))
    if bottom is None:
        bottom = OxmlElement("w:bottom")
        borders.append(bottom)
    _set_border_attrs(bottom, size)


def _clear_cell_shading(cell) -> None:
    """셀 배경 음영 제거 — APA 표는 흰 배경."""
    from docx.oxml.ns import qn

    tc_pr = cell._tc.get_or_add_tcPr()
    for shading in tc_pr.findall(qn("w:shd")):
        tc_pr.remove(shading)


def _write_table_cell(cell, value, *, bold: bool = False,
                      align: str = "left") -> None:
    """표 셀 하나에 글자를 넣는다 — 정렬·여백·글자색은 APA 규칙."""
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt, RGBColor

    cell.text = ""
    par = cell.paragraphs[0]
    for stale in list(par.runs):        # 빈 run이 머리글을 굵기 없이 남기지 않게
        stale._element.getparent().remove(stale._element)
    par.alignment = {"right": WD_ALIGN_PARAGRAPH.RIGHT,
                     "center": WD_ALIGN_PARAGRAPH.CENTER
                     }.get(align, WD_ALIGN_PARAGRAPH.LEFT)
    fmt = par.paragraph_format
    fmt.space_before = Pt(0)
    fmt.space_after = Pt(0)
    fmt.line_spacing = 1.15
    run = par.add_run("" if value is None else str(value))
    run.bold = bold
    run.font.size = Pt(_APA_TABLE_FONT_PT)
    run.font.color.rgb = RGBColor.from_string(_APA_CHARCOAL)


def _display_width(text: str) -> int:
    """표시 폭 추정 — 한글·전각 문자는 두 칸으로 센다(열 폭 배분용)."""
    return sum(2 if ord(char) > 0x2E80 else 1 for char in str(text))


def _auto_column_widths(headers, rows,
                        total_cm: float = _APA_TABLE_WIDTH_CM) -> list[float]:
    """열 폭 자동 배분 — 긴 글자 열은 넓게, 짧은 숫자 열은 좌게.

    보기를 8개까지 늘어놓는 교차분석 표에서 머리글이 '아파트/주\n택'처럼
    좁게 꺾이는 것을 막는다(본문 폭을 넘지 않게, 최소 1.3cm).
    """
    ncols = len(headers)
    if ncols <= 1:
        return [total_cm] * ncols
    weights: list[float] = []
    for index, header in enumerate(headers):
        texts = [str(header)] + [str(row[index]) for row in rows
                                 if index < len(row) and row[index] is not None]
        longest = max((_display_width(text.strip()) for text in texts), default=1)
        weights.append(min(max(longest, 3), 26))
    scale = total_cm / sum(weights)
    widths = [weight * scale for weight in weights]
    for _ in range(3):                     # 최소폭을 보장하고 남은 폭을 다시 나눔
        short = [i for i, width in enumerate(widths) if width < 1.3]
        if not short:
            break
        deficit = sum(1.3 - widths[i] for i in short)
        for index in short:
            widths[index] = 1.3
        others = [i for i in range(ncols) if i not in short]
        pool = sum(widths[i] for i in others)
        if not others or pool <= deficit:
            break
        for index in others:
            widths[index] -= deficit * widths[index] / pool
    if ncols > 2 and widths[0] < 2.0:        # 첫 열(축 이름)은 한 줄에 들어가게
        need = 2.0 - widths[0]
        widths[0] = 2.0
        widest = max(range(1, ncols), key=lambda i: widths[i])
        widths[widest] = max(1.3, widths[widest] - need)
    return [round(width, 2) for width in widths]


def _docx_table(doc, headers, rows, widths_cm=None, align=None,
                keep_with_next: bool = False):
    """APA(booktabs) 스타일 표 — 세로선·줄무늬 없이 가로 3선만.

    · 표 위·아래는 굵은 실선(1.5pt), 머리글 아래는 중간선(0.75pt),
      데이터 행 사이에는 선을 긋지 않는다(셀 상하 여백으로 구분).
    · 머리글은 굵게·다크 차콜(#17242C), 텍스트 열은 왼쪽, 숫자 열
      (건수·비율·n·인원·%)은 오른쪽 정렬.
    · 머리글 행은 쪽이 넘어가도 반복되고(tblHeader), 각 행은 쪽 경계에서
      쪼개지지 않는다(cantSplit).
    · ``keep_with_next``면 마지막 행을 다음 문단(차트·캐션)과 같은 쪽에
      묶는다 — 문항 소제목·표·차트가 페이지에서 찢어지지 않는다.
    """
    from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm

    headers = [str(h) for h in headers]
    rows = [list(r) for r in rows]
    aligns = _table_alignments(headers, rows, align)

    table = doc.add_table(rows=1, cols=len(headers))
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    _set_table_rules(table)
    _set_table_cell_margins(table)

    for i, heading in enumerate(headers):
        cell = table.rows[0].cells[i]
        _clear_cell_shading(cell)
        _write_table_cell(cell, heading, bold=True, align=aligns[i])
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        _set_cell_bottom_rule(cell, _APA_HEADER_RULE_SZ)
    header = table.rows[0]._tr.get_or_add_trPr()
    if header.find(qn("w:tblHeader")) is None:
        header.append(OxmlElement("w:tblHeader"))

    for values in rows:
        cells = table.add_row().cells
        for i, value in enumerate(values):
            if i < len(cells):
                _clear_cell_shading(cells[i])
                _write_table_cell(cells[i], value,
                                  align=aligns[i] if i < len(aligns) else "left")
                cells[i].vertical_alignment = WD_ALIGN_VERTICAL.TOP
    if rows:                                     # 표 최하단 굵은 선
        for cell in table.rows[-1].cells:
            _set_cell_bottom_rule(cell, _APA_RULE_SZ)

    for row in table.rows:                       # 행이 쪽 경계에서 쪼개지지 않게
        tr_pr = row._tr.get_or_add_trPr()
        if tr_pr.find(qn("w:cantSplit")) is None:
            tr_pr.append(OxmlElement("w:cantSplit"))
    if keep_with_next and table.rows:            # 마지막 행을 다음 문단과 묶는다
        for cell in table.rows[-1].cells:
            for paragraph in cell.paragraphs:
                paragraph.paragraph_format.keep_with_next = True
    widths_cm = widths_cm or _auto_column_widths(headers, rows)
    if widths_cm:
        for index, width in enumerate(widths_cm):     # 표 그리드(tblGrid)까지 맞춘다
            if index < len(table.columns):
                table.columns[index].width = Cm(width)
        for row in table.rows:
            for i, width in enumerate(widths_cm):
                if i < len(row.cells):
                    row.cells[i].width = Cm(width)
    return table


def _docx_add_picture(doc, png: bytes | None, caption: str,
                      follow_table: bool = False) -> bool:
    """차트 PNG를 가운데 정렬로 넣고 작은 캡션을 붙인다. 실패하면 False.

    ``follow_table``이면 캡션 뒤 빈 문단을 넣지 않고 캡션을 다음 표와
    묶는다(keep_with_next) — 배치가 '소제목 → 그래프 → 통계표'일 때
    그림·캡션·표가 한 묶음으로 붙어 나오게 한다(피투 의견 ID 1013).
    """
    if not png:
        return False
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Cm, Pt, RGBColor

    try:
        par = doc.add_paragraph()
        par.alignment = WD_ALIGN_PARAGRAPH.CENTER
        par.paragraph_format.keep_with_next = True   # 그림과 캡션은 같은 쪽에
        par.add_run().add_picture(io.BytesIO(png), width=Cm(_CHART_WIDTH_CM))
        cap = doc.add_paragraph()
        cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = cap.add_run(caption)
        run.font.size = Pt(8)
        run.font.color.rgb = RGBColor(0x5A, 0x6E, 0x6B)
        if follow_table:
            cap.paragraph_format.keep_with_next = True   # 캡션 → 통계표
            cap.paragraph_format.space_after = Pt(4)
        else:
            doc.add_paragraph()
        return True
    except Exception:           # 그림 삽입 실패가 보고서 생성을 막지 않는다
        return False


def clean_methodology_text(text: str) -> str:
    """Word에 그대로 내보낼 때 지워야 하는 마크다운 기호를 없앤다.

    ``**굵게**``·`` `코드` `` 같은 표기가 Word 본문에 그대로 보이던 문제를
    없앤다(이슈 #122, 피투 의견). 마크다운 렌더러 없이 문단으로 넣기 때문에
    기호만 지우고 내용은 그대로 남긴다.
    """
    cleaned = re.sub(r"\*\*|__|`", "", str(text or ""))
    return " ".join(cleaned.split())


def methodology_items(note: str | None = None) -> list[str]:
    """방법론 안내 문구를 항목 단위 문단으로 묶는다.

    config.METHODOLOGY_NOTE는 한 항목 안에서도 줄바꿈이 들어 있어 그대로
    나누면 문장 중간이 불릿으로 끊긴다. 번호(1.·2. …)와 대괄호 제목에서
    새 항목을 시작하고, 이어지는 줄은 앞 항목에 붙인다. 마크다운 기호는
    지운다.
    """
    lines = [ln.strip() for ln in str(note if note is not None
                                      else METHODOLOGY_NOTE).split("\n")]
    items: list[str] = []
    for line in lines:
        if not line:
            continue
        starts_new = bool(re.match(r"^\[?\d+\.", line)) or line.startswith("[")
        if starts_new or not items:
            items.append(line)
        else:
            items[-1] = f"{items[-1]} {line}"
    return [clean_methodology_text(item) for item in items]


def methodology_sections(note: str | None = None
                         ) -> tuple[list[str], list[str]]:
    """방법론 안내를 (본문 1~5번, 부록 6번 이후)으로 나눈다.

    본문에는 핵심 요약만 남기고, 6번 이후의 상세 기술 스펙은 문서 말미
    부록으로 보낸다(이슈 #122).
    """
    body: list[str] = []
    appendix: list[str] = []
    for item in methodology_items(note):
        if item.startswith("[방법론 안내]"):
            continue
        match = re.match(r"^(\d+)\.", item)
        if match and int(match.group(1)) >= 6:
            appendix.append(item)
        else:
            body.append(item)
    return body, appendix


def _docx_methodology(doc) -> None:
    """방법론 안내 — 본문 1~5번, 상세 스펙은 문서 말미 '[부록]'으로."""
    body, appendix = methodology_sections()
    doc.add_heading("방법론 안내", level=1)
    for item in body:
        doc.add_paragraph(item, style="List Bullet")
    if appendix:
        heading = doc.add_heading("[부록] 방법론 상세", level=1)
        heading.paragraph_format.page_break_before = True
        for item in appendix:
            doc.add_paragraph(item, style="List Bullet")


def _docx_severity_table(doc, findings) -> None:
    """심각도별 건수 표 (결과 보고서 요약용)."""
    counts = severity_counts(findings)
    _docx_table(doc, ["심각도", "건수"],
                [[sev, f"{cnt}건"] for sev, cnt in counts],
                widths_cm=[6, 6])


# ---------------------------------------------------------------------------
# 엑셀 출력
# ---------------------------------------------------------------------------
class ExportService:
    @staticmethod
    def to_excel_bytes(df: pd.DataFrame, sheet_name: str = "가상응답",
                       meta: dict | None = None,
                       diagnostics: list[dict] | None = None) -> bytes:
        from core.diagnostics import findings_to_dataframe
        buf = io.BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as writer:
            # 표지 (첫 시트) — 합성 표기 + 근거(문항/응답 ID 연결).
            # 기존 데이터 시트·컬럼은 건드리지 않고 표지 시트만 앞에 추가한다.
            qids = [str(c) for c in df.columns
                    if not str(c).startswith("프로필_")]
            cover_rows = [
                [_SYNTHETIC_LABEL],
                [_SYNTHETIC_NOTE],
                [""],
                ["근거 — 문항 ID", ", ".join(qids) if qids else "-"],
                ["근거 — 응답 건수", str(len(df))],
            ]
            pd.DataFrame(cover_rows).to_excel(
                writer, index=False, header=False, sheet_name="표지"
            )
            df.to_excel(writer, index=False, sheet_name=sheet_name)
            info_rows = [["항목", "내용"]]
            for line in METHODOLOGY_NOTE.strip().split("\n"):
                info_rows.append([line])
            if meta:
                info_rows.append([""])
                for k, v in meta.items():
                    info_rows.append([k, str(v)])
            pd.DataFrame(info_rows).to_excel(
                writer, index=False, header=False, sheet_name="방법론_안내"
            )
            # 파일럿 진단 리포트 시트 (규칙 기반, 환각 없음)
            findings_to_dataframe(diagnostics or []).to_excel(
                writer, index=False, sheet_name="진단_리포트"
            )
            # 개선 제안 섹션 — findings가 있을 때만 별도 시트로 추가한다.
            if diagnostics:
                findings_to_dataframe(diagnostics).to_excel(
                    writer, index=False, sheet_name="개선_제안"
                )
        return buf.getvalue()

    @staticmethod
    def to_result_report_bytes(df: pd.DataFrame,
                               meta: dict | None = None,
                               diagnostics: list[dict] | None = None,
                               questions: list[dict] | None = None,
                               crosstab_dims: list[str] | None = None) -> bytes:
        """조사 결과 보고서를 Word(.docx)로 생성한다 (이슈 #113 · #122).

        구성: 표지 → 기본 정보(프로젝트 개요 통합) → **핵심 소견** →
        **문항별 응답 분포**(문항 소제목 → 가로 막대 차트 → 통계표) →
        **교차분석 — 연령대·성별·지역별 응답**(소제목 → 누적 막대 차트 → 통계표)
        → 방법론 안내 → [부록] 방법론 상세.

        문항 묶음의 배치 순서는 '소제목 → 그래프 → 통계표'다(피투 의견
        ID 1013, 2026-12-05). 그림이 위로 올라가도 묶음이 페이지에서
        찢어지지 않도록 소제목·그림·캡션·표를 keep_with_next로 잇고,
        자리가 없으면 소제목에 페이지 나눔을 건다.

        차트는 표와 같은 값(건수·비율)만 그린다. 진단 이슈는 이 보고서에
        넣지 않고 '프리테스트 보고서'(`to_pretest_report_bytes`)로 분리했다.
        ``crosstab_dims``로 교차분석 축을 골라 넣을 수 있고(기본: 데이터에
        있는 축 전부), 연령대만 쓰려면 ``["프로필_연령대"]``를 넘긴다.
        """
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.shared import Cm, Pt, RGBColor

        # 차트 라이브러리(matplotlib)는 보고서를 만들 때만 불러온다.
        try:
            from .report_charts import (crosstab_stacked_png,
                                        distribution_bar_png)
        except Exception:       # 라이브러리가 없어도 표만으로 보고서를 낸다
            distribution_bar_png = None
            crosstab_stacked_png = None

        doc = _setup_docx_document()          # Pretendard 10pt

        _docx_cover(doc, _RESULT_REPORT_TITLE, df, meta,
                    subtitle="합성 응답 기반 사전 테스트 결과 정리")
        layout = _PageTracker(used_cm=12.0)    # 표지가 차지하는 높이

        # 기본 정보 (생성 조건) — 위에서 프로젝트 개요와 합쳐 한 번만 넣는다.

        questions = [q for q in (questions or []) if isinstance(q, dict)]
        _dims = crosstab_dimensions(df, crosstab_dims) if df is not None else []
        _crosstab_dim = _dims[0] if _dims else None
        _answered = ([q for q in questions if q.get("id") in df.columns]
                     if df is not None and not getattr(df, "empty", True)
                     else [])

        # 기본 정보 — 생성 조건(meta)과 프로젝트 개요를 한 표로 합친다.
        # (같은 값이 두 표에 반복되던 1쪽 중복을 없앤다 — 이슈 #122)
        type_labels: dict[str, int] = {}
        for q in questions:
            label = _question_type_label(q.get("type"))
            type_labels[label] = type_labels.get(label, 0) + 1
        info_rows = [[str(k), str(v)] for k, v in (meta or {}).items()]
        seen_labels = {row[0] for row in info_rows}
        has_respondent_row = any("응답자 수" in label or "응답 건수" in label
                                for label in seen_labels)
        if not has_respondent_row:
            info_rows.insert(0, ["응답 건수", f"{0 if df is None else len(df):,}건"])
        extra_rows = [["설문 문항 수", f"{len(questions)}개"
                       + (f" (응답 데이터에 포함 {len(_answered)}개)"
                          if questions else "")]]
        if type_labels:
            extra_rows.append(["문항 유형",
                               ", ".join(f"{k} {v}개"
                                         for k, v in type_labels.items())])
        extra_rows.append(["교차분석 축",
                           " · ".join(dim.replace("프로필_", "") for dim in _dims)
                           if _dims else "없음 (프로필 항목 미포함)"])
        extra_rows.append(["차트", "문항별 분포 가로 막대 · 교차분석 누적 막대"
                           if distribution_bar_png else "표만 제공"])
        if diagnostics:
            extra_rows.append(["진단 이슈",
                               f"{len(diagnostics)}건 — 프리테스트 보고서 참조"])
        info_rows += [row for row in extra_rows if row[0] not in seen_labels]
        if info_rows:
            layout.add(_HEADING_L2_CM + layout.table_cm(len(info_rows)))
            doc.add_heading("기본 정보", level=1)
            _docx_table(doc, ["항목", "내용"], info_rows, widths_cm=[4, 12])
            doc.add_paragraph()

        # 핵심 소견 (규칙 기반 — 데이터에서 계산한 값만) — 이슈 #97
        _highlights = report_highlights(df, questions, diagnostics, _crosstab_dim)
        if _highlights:
            layout.add(_HEADING_L2_CM + _BULLET_CM * len(_highlights))
            doc.add_heading("핵심 소견", level=1)
            for line in _highlights:
                doc.add_paragraph(line, style="List Bullet")
            doc.add_paragraph()

        figure_no = 0

        # 문항별 응답 분포 — 표 + 가로 막대 차트
        dist_groups: list[tuple[dict, list, float]] = []
        for q in _answered:
            rows = option_summary_rows(df, q.get("id"), question=q)
            if not rows:
                continue
            group_cm = (_HEADING_L2_CM
                        + _table_height_cm(["응답", "건수", "비율"],
                                           [[l, f"{c:,}", f"{p}%"]
                                            for l, c, p in rows],
                                           widths_cm=[9, 3, 3])
                        + (_chart_height_cm(len(rows)) + _CAPTION_CM
                           if distribution_bar_png else 0) + _GROUP_PAD_CM)
            dist_groups.append((q, rows, group_cm))
        if dist_groups:
            head_cm = _HEADING_L2_CM + 2 * _BULLET_CM
            broke = layout.must_break(head_cm + dist_groups[0][2])
            section_heading = doc.add_heading("문항별 응답 분포", level=1)
            if broke:
                section_heading.paragraph_format.page_break_before = True
            layout.advance(head_cm + dist_groups[0][2], broke)
            p = doc.add_paragraph()
            run = p.add_run("표의 건수·비율과 각 차트의 값은 같은 집계입니다. "
                            "비율의 분모는 전체 응답자 수이며, 답하지 않은 "
                            "응답은 '해당 없음'으로 묶었습니다.")
            run.font.size = Pt(9)
            run.font.color.rgb = RGBColor(0x5A, 0x6E, 0x6B)
            for index, (q, rows, group_cm) in enumerate(dist_groups):
                qid = q.get("id")
                broke = index > 0 and layout.must_break(group_cm)
                if index:
                    layout.advance(group_cm, broke)
                _heading = doc.add_heading(_question_heading(q), level=2)
                _heading.paragraph_format.keep_with_next = True
                if broke:
                    _heading.paragraph_format.page_break_before = True
                if distribution_bar_png is not None:      # 소제목 → 그래프 → 표
                    png = distribution_bar_png(rows)
                    if _docx_add_picture(
                            doc, png,
                            f"그림 {figure_no + 1}. {qid} 응답 분포 "
                            f"(n={len(df):,}, 단위 %)",
                            follow_table=True):
                        figure_no += 1
                else:
                    doc.add_paragraph()
                _docx_table(doc, ["응답", "건수", "비율"],
                            [[label, f"{cnt:,}", f"{pct:.1f}%"]
                             for label, cnt, pct in rows],
                            widths_cm=[9, 3, 3])

        # 교차분석 — 데이터에 있는 프로필 축(연령대·성별·지역) 전부
        # (행 백분율) + 누적 막대 차트. 소표본(n<10) 행에는 † 표시.
        for dim in _dims:
            dim_label = dim.replace("프로필_", "")
            cross_groups: list[tuple[dict, list, list, float]] = []
            for q in _answered:
                options, rows = crosstab_by_dimension(df, q.get("id"), dim,
                                                      question=q)
                if not rows:
                    continue
                group_cm = (_HEADING_L2_CM
                            + _table_height_cm([dim_label, "n"] + list(options),
                                               [[r["구분"], int(r["n"])]
                                                + [r["비율"].get(o, 0.0) for o in options]
                                                for r in rows])
                            + (_chart_height_cm(len(rows), len(options),
                                                stacked=True) + _CAPTION_CM
                               if crosstab_stacked_png else 0) + _GROUP_PAD_CM)
                cross_groups.append((q, options, rows, group_cm))
            if not cross_groups:
                continue
            head_cm = _HEADING_L2_CM + 2 * _BULLET_CM
            broke = layout.must_break(head_cm + cross_groups[0][3])
            section_heading = doc.add_heading(f"교차분석 — {dim_label}별 응답",
                                              level=1)
            if broke:
                section_heading.paragraph_format.page_break_before = True
            layout.advance(head_cm + cross_groups[0][3], broke)
            p = doc.add_paragraph()
            run = p.add_run(
                "각 칸은 그 집단 안에서의 비율(%)입니다. 행의 합은 100이며, "
                "n<10인 집단(†)은 해석에 주의해야 합니다. 차트는 같은 "
                "비율을 100% 누적 막대로 그린 것입니다.")
            run.font.size = Pt(9)
            run.font.color.rgb = RGBColor(0x5A, 0x6E, 0x6B)
            for index, (q, options, rows, group_cm) in enumerate(cross_groups):
                qid = q.get("id")
                broke = index > 0 and layout.must_break(group_cm)
                if index:
                    layout.advance(group_cm, broke)
                _heading = doc.add_heading(_question_heading(q), level=2)
                _heading.paragraph_format.keep_with_next = True
                if broke:
                    _heading.paragraph_format.page_break_before = True
                if crosstab_stacked_png is not None:      # 소제목 → 그래프 → 표
                    png = crosstab_stacked_png(options, rows,
                                               dimension_label=dim_label)
                    if _docx_add_picture(
                            doc, png,
                            f"그림 {figure_no + 1}. {qid} — {dim_label}별 응답 "
                            "비율 (집단 내 100%)",
                            follow_table=True):
                        figure_no += 1
                else:
                    doc.add_paragraph()
                _docx_table(
                    doc, [dim_label, "n"] + list(options),
                    [[r["구분"],
                      f"{int(r['n'])}{'†' if int(r['n']) < 10 else ''}"]
                     + [f"{r['비율'].get(opt, 0.0):.1f}%" for opt in options]
                     for r in rows])

        # 방법론 안내
        _docx_methodology(doc)
        _apply_docx_fonts(doc)               # 모든 run을 Pretendard로 (테마 폰트 덮어쓰기)
        buf = io.BytesIO()
        doc.save(buf)
        return buf.getvalue()

    @staticmethod
    def to_word_bytes(df: pd.DataFrame,
                      meta: dict | None = None,
                      diagnostics: list[dict] | None = None,
                      questions: list[dict] | None = None) -> bytes:
        """(호환용) ``to_result_report_bytes``와 같은 조사 결과 보고서.

        이전 이름이며 호출부·테스트 호환을 위해 남긴다. 새 코드는
        ``to_result_report_bytes`` 또는 ``to_pretest_report_bytes``를 쓴다.
        """
        return ExportService.to_result_report_bytes(
            df, meta=meta, diagnostics=diagnostics, questions=questions)

    @staticmethod
    def to_pretest_report_bytes(df: pd.DataFrame,
                                meta: dict | None = None,
                                diagnostics: list[dict] | None = None,
                                questions: list[dict] | None = None) -> bytes:
        """설문지 프리테스트(사전 진단) 보고서를 Word(.docx)로 생성한다.

        구성: 표지 → 1. 프리테스트 개요(문항 수·응답 규모·응답자 구성·총평)
        → 2. 진단 결과 요약(심각도별·유형별 건수) → 3. 문항별 상세 진단
        (문제·유형·근거(원인)·해결책) → 4. 문제 없는 문항·재테스트 안내
        → 방법론 안내.

        진단 이슈가 0건이어도 '전 문항 양호' 리포트를 정상 생성한다.
        """
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.shared import Cm, Pt, RGBColor

        doc = _setup_docx_document()          # Pretendard 10pt

        _docx_cover(doc, _PRETEST_REPORT_TITLE, df, meta,
                    subtitle="설문지 사전 진단(프리테스트) 결과 · 규칙 기반 진단")
        questions = [q for q in (questions or []) if isinstance(q, dict)]
        findings = [f for f in (diagnostics or []) if isinstance(f, dict)]
        summary = pretest_summary(df, findings, questions)

        # 1. 프리테스트 개요
        doc.add_heading("1. 프리테스트 개요", level=1)
        type_labels: dict[str, int] = {}
        for q in questions:
            label = _question_type_label(q.get("type"))
            type_labels[label] = type_labels.get(label, 0) + 1
        intro = [["설문 문항 수", f"{len(questions)}개"]]
        if type_labels:
            intro.append(["문항 유형",
                          ", ".join(f"{k} {v}개" for k, v in type_labels.items())])
        intro.append(["응답 건수",
                      f"{0 if df is None else len(df):,}건 (합성 응답 기반 사전 테스트)"])
        profile_rows = profile_composition_rows(df)
        if profile_rows:
            axes = list(dict.fromkeys(row["축"] for row in profile_rows))
            intro.append(["응답자 구성", " · ".join(axes) + " (아래 표)"])
        intro.append(["진단 방식",
                      "규칙 기반 임계값 진단 — 데이터 통계만 사용(LLM 미사용, "
                      "임계값을 넘지 않은 문제는 보고하지 않음)"])
        intro.append(["진단 이슈", f"{len(findings)}건"
                      + (f" (이슈 문항 {summary['이슈 문항 수']}개)"
                         if findings else "")])
        _docx_table(doc, ["항목", "내용"], intro, widths_cm=[4, 12])
        doc.add_paragraph()

        if profile_rows:
            doc.add_heading("응답자 구성", level=2)
            _docx_table(doc, ["구분", "값", "인원", "비율"],
                        [[r["축"], r["값"], f"{r['건수']:,}", f"{r['비율']:.1f}%"]
                         for r in profile_rows],
                        widths_cm=[3, 7, 3, 3])
            doc.add_paragraph()

        doc.add_heading("진단 총평", level=2)
        p = doc.add_paragraph()
        run = p.add_run(summary["총평"])
        run.bold = not findings
        if not findings:
            run.font.color.rgb = RGBColor(0x1B, 0x7A, 0x34)
        doc.add_paragraph()

        # 2. 진단 결과 요약
        doc.add_heading("2. 진단 결과 요약", level=1)
        if not findings:
            p = doc.add_paragraph()
            run = p.add_run("이슈 0건 — 모든 문항이 진단 임계값 안에 있습니다.")
            run.font.color.rgb = RGBColor(0x1B, 0x7A, 0x34)
            doc.add_paragraph()
        else:
            doc.add_heading("심각도별", level=2)
            _docx_table(doc, ["심각도", "건수"],
                        [[sev, f"{cnt}건"] for sev, cnt in summary["심각도"]]
                        + [["합계", f"{len(findings)}건"]],
                        widths_cm=[6, 6])
            doc.add_paragraph()
            doc.add_heading("유형별", level=2)
            _docx_table(doc, ["진단 유형", "건수"],
                        [[label, f"{cnt}건"] for label, cnt in summary["유형"]],
                        widths_cm=[9, 3])
            doc.add_paragraph()

        # 3. 문항별 상세 진단
        doc.add_heading("3. 문항별 상세 진단", level=1)
        if not findings:
            doc.add_paragraph("발견된 문제가 없어 상세 진단 항목이 없습니다.")
            doc.add_paragraph()
        else:
            matched: list[dict] = []
            for q in questions:
                related = _findings_for_question(q, findings)
                if not related:
                    continue
                matched += related
                heading = q.get("text", q.get("id", ""))
                _heading = doc.add_heading(
                    f"{q.get('id', '')} · {heading}".strip(" ·"), level=2)
                _heading.paragraph_format.keep_with_next = True
                _docx_table(
                    doc, ["진단 유형", "문제", "근거(원인)", "해결책", "심각도"],
                    [[finding_type_label(f), str(f.get("문제", "")),
                      str(f.get("근거", "")), str(f.get("해결책", "")),
                      str(f.get("심각도", ""))] for f in related],
                    widths_cm=[3, 3.6, 4.2, 4.2, 1.8])
                for row, f in zip(doc.tables[-1].rows[1:], related):
                    color = (RGBColor(0xCC, 0x00, 0x00)
                             if str(f.get("심각도")) == "높음"
                             else RGBColor(0xCC, 0x7A, 0x00))
                    for par in row.cells[-1].paragraphs:
                        for r in par.runs:
                            r.bold = True
                            r.font.color.rgb = color
                doc.add_paragraph()

            # 어떤 문항에도 매칭되지 않는 진단(전체·패널 구성 등)
            rest = [f for f in findings if f not in matched]
            if rest:
                doc.add_heading("문항 공통 진단", level=2)
                _docx_table(
                    doc, ["진단 유형", "문제", "근거(원인)", "해결책", "심각도"],
                    [[finding_type_label(f), str(f.get("문제", "")),
                      str(f.get("근거", "")), str(f.get("해결책", "")),
                      str(f.get("심각도", ""))] for f in rest],
                    widths_cm=[3, 3.6, 4.2, 4.2, 1.8])
                doc.add_paragraph()

        # 4. 문제 없는 문항 + 재테스트 안내
        doc.add_heading("4. 문제 없는 문항", level=1)
        clean = [q for q in questions if not _findings_for_question(q, findings)]
        if not questions:
            doc.add_paragraph("문항 목록이 없어 판정할 수 없습니다.")
        elif not clean:
            doc.add_paragraph("없음 — 모든 문항에서 최소 1건의 이슈가 보고되었습니다.")
        else:
            for q in clean:
                doc.add_paragraph(
                    f"{q.get('id', '')} · {q.get('text', '')}".strip(" ·"),
                    style="List Bullet")
        doc.add_paragraph()

        doc.add_heading("재테스트 안내", level=2)
        for line in (
            "1회차 결과는 문제 탐지용입니다. 아래 순서로 고친 뒤 2회차를 돌려 "
            "개선 여부를 비교하십시오.",
            "1) 1단계에서 문제가 보고된 문항의 보기 구조(보기 수·균형·'모르겠다' "
            "류 포함 여부)와 문항 문구를 수정합니다.",
            "2) 같은 응답자 구성·같은 문항 수 조건으로 다시 생성해 2회차 진단을 "
            "받습니다 (조건이 달라지면 1·2회차 비교가 성립하지 않습니다).",
            "3) 같은 문제가 반복되면 보기 구조를 근본적으로 바꾸거나 문항을 "
            "분리하는 것을 검토하십시오.",
            "4) 이슈가 0건이면 본조사로 진행하고, 결과 보고서로 분포·교차분석을 "
            "확인하십시오.",
        ):
            doc.add_paragraph(line, style="List Bullet")
        doc.add_paragraph()

        _docx_methodology(doc)
        _apply_docx_fonts(doc)               # 모든 run을 Pretendard로 (테마 폰트 덮어쓰기)
        buf = io.BytesIO()
        doc.save(buf)
        return buf.getvalue()

    def to_improved_questionnaire_docx(self, questions: list[dict],
                                       findings: list[dict]) -> bytes:
        """진단 findings를 반영한 수정 설문지 초안 DOCX를 바이트로 반환.

        questions: 문항 dict 목록 (id, text, type, options, branching).
        findings: diagnose() 결과 dict 목록 (키: 문항, 문제, 근거, 해결책, 심각도).

        구성: ① 제목 + 합성 표기 ② 개선 제안 요약 ③ 수정 설문지 초안
        (원본 문항 그대로 + 해당 finding의 해결책을 '개선 제안:' 주석으로
        부착) ④ '실측으로 확정' 안내. LLM을 호출하지 않고 findings의
        해결책 텍스트를 그대로 활용하는 결정적 생성이다. findings가
        비어 있으면 문항 목록만 담은 DOCX를 반환한다.
        """
        from docx.shared import Pt, RGBColor
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from datetime import datetime

        questions = list(questions or [])
        rows = _improvement_rows(findings)

        doc = _setup_docx_document()

        # ① 제목 + 합성 표기
        title = doc.add_heading("수정 설문지 초안", level=0)
        title.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(_SYNTHETIC_LABEL)
        run.bold = True
        run.font.size = Pt(11)
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(f"생성일시: {_now_kst().strftime('%Y-%m-%d %H:%M')} KST")
        run.font.size = Pt(9)
        run.font.color.rgb = RGBColor(0x66, 0x66, 0x66)
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(_SYNTHETIC_NOTE)
        run.font.size = Pt(9)
        run.font.color.rgb = RGBColor(0x66, 0x66, 0x66)
        doc.add_paragraph()  # 여백

        # ② 개선 제안 요약 — findings가 있을 때만.
        if rows:
            doc.add_heading("개선 제안 요약", level=1)
            high = sum(1 for f in rows if f.get("심각도") == "높음")
            p = doc.add_paragraph()
            p.add_run(f"총 {len(rows)}건 (높음 {high}건, "
                      f"기타 {len(rows) - high}건)")
            _docx_table(doc, ["문항", "문제", "해결책", "심각도"],
                        [[f.get("문항", ""), f.get("문제", ""),
                          f.get("해결책", ""), f.get("심각도", "")]
                         for f in rows],
                        widths_cm=[3.6, 4.6, 5.2, 1.9])
            for row, f in zip(doc.tables[-1].rows[1:], rows):
                sev = f.get("심각도", "")
                for par in row.cells[-1].paragraphs:
                    for r in par.runs:
                        r.bold = True
                        r.font.color.rgb = (RGBColor(0xCC, 0x00, 0x00)
                                            if sev == "높음"
                                            else RGBColor(0xCC, 0x7A, 0x00))
            doc.add_paragraph()

        # ③ 수정 설문지 초안 — 원본 문항을 그대로 싣고, 해당 finding이
        # 있는 문항 아래에 해결책을 '개선 제안:' 주석으로 붙인다.
        # 매칭이 안 된 finding은 요약(②)에만 있고 주석은 생략한다.
        doc.add_heading("수정 설문지 초안", level=1)
        if not questions:
            doc.add_paragraph("문항이 없습니다.")
        for q in questions:
            if not isinstance(q, dict):
                continue
            qid = str(q.get("id", "") or "")
            qtext = str(q.get("text", "") or "")
            doc.add_heading(_question_heading(q) or "(문항 없음)", level=2)
            qtype = str(q.get("type", "") or "")
            label = _question_type_label(qtype)
            p = doc.add_paragraph()
            run = p.add_run(f"유형: {label}" if label else f"유형: {qtype}")
            run.font.size = Pt(9)
            run.font.color.rgb = RGBColor(0x66, 0x66, 0x66)

            # '기존 문항·보기 → 제안 수정안' 한 표로 — 그대로 비교·복붙한다.
            options = q.get("options")
            compare_rows: list[list[str]] = [["문항 (기존)", qtext]]
            if isinstance(options, list) and options:
                numbered = "   ".join(f"{i + 1}) {opt}"
                                     for i, opt in enumerate(options))
                compare_rows.append(["보기 (기존)", numbered])
            branching = str(q.get("branching", "") or "").strip()
            if branching:
                compare_rows.append(["분기", branching])
            for finding in _findings_for_question(q, rows):
                problem = str(finding.get("문제", "") or "").strip()
                solution = str(finding.get("해결책", "") or "").strip()
                evidence = str(finding.get("근거", "") or "").strip()
                if problem:
                    compare_rows.append(["문제", problem])
                if solution:
                    compare_rows.append(["제안 수정안", solution])
                if evidence:
                    compare_rows.append(["근거", evidence])
            _docx_table(doc, ["구분", "내용"], compare_rows,
                        widths_cm=[3.2, 12.3])
            doc.add_paragraph()

        # ④ 실측으로 확정 안내
        doc.add_heading("실측으로 확정", level=1)
        doc.add_paragraph(
            "이 초안은 합성 응답(가상 응답) 기반 사전 테스트(Pre-test) 결과를 "
            "바탕으로 만든 것입니다. 합성 응답은 실제 응답자를 대신할 수 "
            "없으므로, 실제 조사 전에 반드시 실측 파일럿으로 문항을 확정하세요.",
            style="List Bullet")
        doc.add_paragraph(
            "개선 제안은 진단 규칙이 실제 합성 응답 데이터에서 계산한 통계에만 "
            "근거합니다. 제안대로 고친 문항도 실측에서 다시 검증해야 합니다.",
            style="List Bullet")
        doc.add_paragraph(
            "이 문서를 실제 조사용 설문지로 쓰기 전에는 문항 순서·분기 조건·"
            "보기 문구를 실측 응답으로 최종 확인하세요.",
            style="List Bullet")

        _apply_docx_fonts(doc)               # 모든 run을 Pretendard로 (테마 폰트 덮어쓰기)
        buf = io.BytesIO()
        doc.save(buf)
        return buf.getvalue()

# ----------------------------------------------------------------------------
# PDF 설문지 자동 인식
# ----------------------------------------------------------------------------
class PdfQuestionnaireService:
    """PDF 설문지를 업로드하면 AI가 문항을 자동 파싱합니다.

    분기문항(스킵 로직)도 인식하여 branching 필드에 저장합니다.

    """

    # 마지막 자동 인식의 상태를 UI가 간단히 안내할 수 있도록 보관한다.
    last_parse_stats: dict = {}

    @staticmethod
    def extract_text(pdf_bytes: bytes) -> str:
        """PDF에서 텍스트를 추출합니다."""
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(pdf_bytes))
        parts = []
        for page in reader.pages:
            text = page.extract_text() or ""
            if text.strip():
                parts.append(text.strip())
        return "\n\n".join(parts)

    @staticmethod
    def extract_hwpx_text(hwpx_bytes: bytes) -> str:
        """HWPX(한글 문서)에서 텍스트를 추출합니다. (표준 라이브러리만 사용)"""
        import zipfile
        import xml.etree.ElementTree as ET
        texts = []
        with zipfile.ZipFile(io.BytesIO(hwpx_bytes)) as z:
            section_files = sorted(
                n for n in z.namelist()
                if n.startswith("Contents/section") and n.endswith(".xml")
            )
            if not section_files:
                raise ValueError("HWPX 섹션 파일을 찾을 수 없습니다.")
            for name in section_files:
                root = ET.fromstring(z.read(name))
                for elem in root.iter():
                    # hp:p = 문단, hp:t = 텍스트 런 (네임스페이스 무관)
                    if elem.tag.endswith("}p"):
                        para = "".join(
                            t.text for t in elem.iter()
                            if t.tag.endswith("}t") and t.text
                        )
                        if para.strip():
                            texts.append(para.strip())
        result = "\n".join(texts)
        if not result.strip():
            raise ValueError("HWPX에서 텍스트를 추출하지 못했습니다.")
        return result

    @staticmethod
    def extract_doc_text(doc_bytes: bytes) -> str:
        """구형 Word(.doc) 바이너리에서 텍스트를 추출합니다."""
        import re
        import struct
        import olefile
        def _scan_text_runs(data: bytes) -> list[str]:
            """UTF-16LE 한글/영문 텍스트 런 스캔 (fallback용)."""
            text = data.decode("utf-16-le", errors="ignore")
            # 원문자(①②③), 한글, 영문, 숫자, 기본 구두점 포함
            pattern = re.compile(
                r"[가-힣ㄱ-ㅎㅏ-ㅣA-Za-z0-9\u2460-\u24ff\u3200-\u32ff"
                r"\s.,!?;:()\[\]\"'·…—–\-]{2,}"
            )
            runs = []
            for m in pattern.finditer(text):
                s = m.group(0).strip()
                if len(s) >= 2 and re.search(r"[가-힣A-Za-z0-9①-⑳]", s):
                    runs.append(s)
            return runs

        def _fc_to_byte_offset(fc_val: int) -> tuple[int, bool]:
            is_unicode = bool(fc_val & 0x40000000)
            fc = fc_val & 0x3FFFFFFF
            return (fc * 2 if is_unicode else fc), is_unicode

        def _parse_structured(data: bytes) -> str:
            """FIB/피스테이블 기반 구조적 파싱. 실패 시 예외."""
            u16 = lambda o: struct.unpack("<H", data[o:o + 2])[0]
            u32 = lambda o: struct.unpack("<I", data[o:o + 4])[0]
            is_complex = bool(u16(0x0A) & 0x0004)
            ccp_text = u32(0x4C)
            if ccp_text <= 0 or ccp_text > 10_000_000:
                raise ValueError("ccpText 비정상")
            out_parts: list[str] = []
            if is_complex:
                # fcClx/lcbClx: FibRgFcLcb97 시작(0x94) + 35번째 쌍
                fc_clx, lcb_clx = u32(0x1AC), u32(0x1B0)
                if lcb_clx <= 0 or fc_clx + lcb_clx > len(data):
                    raise ValueError("CLX 범위 비정상")
                clx = data[fc_clx:fc_clx + lcb_clx]
                # CLX에서 Pcdt(0x02) 찾기
                pos, pcdt = 0, None
                while pos < len(clx):
                    clxt = clx[pos]
                    if clxt == 0x02:
                        lcb = struct.unpack("<I", clx[pos + 1:pos + 5])[0]
                        pcdt = clx[pos + 5:pos + 5 + lcb]
                        break
                    elif clxt == 0x01:
                        lcb = struct.unpack("<I", clx[pos + 1:pos + 5])[0]
                        pos += 5 + lcb
                    else:
                        raise ValueError("CLX 파싱 실패")
                if not pcdt or len(pcdt) < 8:
                    raise ValueError("Pcdt 없음")
                # 각 Pcd(8바이트)의 bytes 2-5 = FcCompressed
                fcs = []
                for i in range(len(pcdt) // 8):
                    fc_val = struct.unpack(
                        "<I", pcdt[i * 8 + 2:i * 8 + 6])[0]
                    fcs.append(_fc_to_byte_offset(fc_val))
                # piece 구간별로 텍스트 추출
                for i, (byte_off, is_unicode) in enumerate(fcs):
                    end_off = (fcs[i + 1][0] if i + 1 < len(fcs)
                               else len(data))
                    if byte_off >= len(data) or end_off <= byte_off:
                        continue
                    raw = data[byte_off:min(end_off, len(data))]
                    if is_unicode:
                        # 2바이트 경계 맞추기
                        if len(raw) % 2:
                            raw = raw[:-1]
                        out_parts.append(
                            raw.decode("utf-16-le", errors="ignore"))
                    else:
                        for enc in ("cp949", "cp1252"):
                            try:
                                out_parts.append(raw.decode(enc))
                                break
                            except Exception:
                                continue
            else:
                # 단순 문서: fallback 스캔에 맡김
                raise ValueError("단순 문서 — 스캔 방식 사용")
            text = "".join(out_parts)
            # 제어문자 정리
            text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
            if len(text.strip()) < 10:
                raise ValueError("구조적 파싱 결과 부족")
            return text

        ole = olefile.OleFileIO(io.BytesIO(doc_bytes))
        try:
            if not ole.exists("WordDocument"):
                raise ValueError("WordDocument 스트림이 없습니다.")
            data = ole.openstream("WordDocument").read()
        finally:
            ole.close()

        if len(data) < 512 or data[:2] != b"\xEC\xA5":
            raise ValueError("올바른 Word 97-2003 문서(.doc)가 아닙니다.")

        # 1차: 구조적 파싱 시도
        try:
            return _parse_structured(data)
        except Exception:
            pass

        # 2차: 텍스트 런 스캔 fallback
        seen: set[str] = set()
        uniq: list[str] = []
        for r in _scan_text_runs(data):
            if r not in seen:
                seen.add(r)
                uniq.append(r)
        result = "\n".join(uniq).replace("\r\n", "\n").replace("\r", "\n")
        # 의미 없는 짧은 노이즈 줄 제거
        lines = []
        for ln in result.split("\n"):
            s = ln.strip()
            if len(s) < 2:
                continue
            # 한글이 있으면 유지, 없으면 4자 이상만 유지
            if re.search(r"[가-힣]", s) or len(s) >= 4:
                lines.append(ln)
        result = "\n".join(lines)
        if not result.strip():
            raise ValueError("DOC에서 텍스트를 추출하지 못했습니다.")
        return result

    @staticmethod
    def extract_docx_text(docx_bytes: bytes) -> str:
        """Word(.docx)에서 텍스트를 추출합니다."""
        from docx import Document
        doc = Document(io.BytesIO(docx_bytes))
        parts = []
        for para in doc.paragraphs:
            text = para.text.strip()
            if text:
                parts.append(text)
        # 표 안의 텍스트도 추출
        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    text = cell.text.strip()
                    if text:
                        parts.append(text)
        result = "\n".join(parts)
        if not result.strip():
            raise ValueError("DOCX에서 텍스트를 추출하지 못했습니다.")
        return result

    @staticmethod
    def extract_text_auto(file_bytes: bytes, filename: str) -> str:
        """파일 확장자에 따라 텍스트를 자동 추출합니다. (pdf/hwpx/doc/docx)"""
        from pathlib import Path
        ext = Path(filename).suffix.lower()
        if ext == ".pdf":
            return PdfQuestionnaireService.extract_text(file_bytes)
        if ext == ".hwpx":
            return PdfQuestionnaireService.extract_hwpx_text(file_bytes)
        if ext == ".doc":
            return PdfQuestionnaireService.extract_doc_text(file_bytes)
        if ext == ".docx":
            return PdfQuestionnaireService.extract_docx_text(file_bytes)
        raise ValueError(f"지원하지 않는 파일 형식입니다: {ext} "
                         "(pdf, hwpx, doc, docx만 지원)")

    @staticmethod
    def _split_text(text: str, max_chars: int,
                    overlap_chars: int) -> list[str]:
        """긴 설문 텍스트를 줄 경계를 우선해 겹치는 구간으로 나눈다.

        문항과 보기 목록이 경계에서 분리되는 것을 줄이기 위해 overlap을
        둔다. 입력이 짧으면 원문을 그대로 한 구간으로 반환한다.

        """
        normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n")
        normalized = normalized.replace("\f", "\n").strip()
        if not normalized:
            return []
        if max_chars <= 0:
            raise ValueError("QUESTIONNAIRE_PARSE_CHUNK_CHARS는 1 이상이어야 합니다.")
        if len(normalized) <= max_chars:
            return [normalized]
        overlap = max(0, min(overlap_chars, max_chars - 1))
        chunks: list[str] = []
        start = 0
        text_len = len(normalized)
        while start < text_len:
            target_end = min(start + max_chars, text_len)
            end = target_end
            if target_end < text_len:
                # 절반 이후의 마지막 줄바꿈에서 끊어 문항 중간 절단을 줄인다.
                boundary_start = start + max_chars // 2
                boundary = normalized.rfind("\n", boundary_start, target_end)
                if boundary > start:
                    end = boundary
            chunk = normalized[start:end].strip()
            if chunk:
                chunks.append(chunk)
            if end >= text_len:
                break
            next_start = max(end - overlap, start + 1)
            if next_start <= start:
                next_start = end
            start = next_start
        return chunks

    @staticmethod
    def _parse_prompt(text: str, chunk_index: int = 1,
                      chunk_total: int = 1) -> str:
        segment_note = ""
        if chunk_total > 1:
            segment_note = f"""

이 텍스트는 전체 설문 중 {chunk_index}/{chunk_total}번째 구간입니다.
구간 경계에서 잘린 문항은 추측해서 만들지 말고 제외하세요. 겹치는 다음 구간에
완전한 문항이 다시 나타날 수 있습니다. 이 구간에서 완전히 확인되는 문항만 반환하세요."""
        return f"""다음은 설문지에서 추출한 텍스트입니다. 설문 문항을 JSON 배열로 파싱하세요.
규칙:
1. 각 문항은 {{"text": "문항 내용", "type": "single|multi|likert|open", "options": ["보기1", "보기2", ...], "branching": "분기 설명 또는 빈 문자열"}} 형태입니다.
2. type 판단 기준:
   - single: 보기 중 하나만 선택 (단일선택, 명목형)
   - multi: 복수 선택 가능 (다중선택, "모두 선택" 등)
   - likert: 척도형 (리커트, 빈도, 정도 등). 보기 개수가 곧 척도 점수입니다 — 보기가 4개면 4점, 5개면 5점, 7개면 7점 척도입니다.
   - open: 주관식 서술형
3. likert(척도형) 문항의 options에는 원문 보기를 위에서 아래 순서 그대로 넣으세요.
   - 보기 개수를 바꾸지 마세요. 4점 척도를 5점 보기로 늘리거나 5점을 4점으로 줄이지 마세요.
   - 원문에 없는 보기를 새로 만들지 마세요(예: 4점 척도에 '보통이다'를 추가하지 마세요).
   - 보기 문구를 요약·의역하지 말고 원문 표기 그대로 넣으세요.
4. 분기문항(스킵 로직)이 있으면 branching에 설명을 적으세요. 예: "문3에서 ① 응답 시 문5로 이동", "문2의 ② 응답자만 응답"
   분기가 없으면 빈 문자열("")을 넣으세요.
5. 보기 번호(①②③, 1. 2. 3. 등)는 제거하고 보기 내용만 추출하세요.
6. 설문 안내문, 표지, 인구통계 안내 등은 문항에서 제외하세요.
7. JSON 배열만 출력하고 다른 설명은 붙이지 마세요.{segment_note}
--- 설문지 텍스트 ---
{text}
--- 끝 ---"""

    @staticmethod
    def _clean_questions(questions) -> list[dict]:
        """AI 결과를 앱이 사용하는 문항 구조로 정규화한다."""
        if not isinstance(questions, list):
            return []
        valid_types = {"single", "multi", "likert", "open"}
        cleaned = []
        for q in questions:
            if not isinstance(q, dict) or not str(q.get("text", "")).strip():
                continue
            qtype = q.get("type", "single")
            if qtype not in valid_types:
                qtype = "single"
            options = q.get("options", [])
            if not isinstance(options, list):
                options = []
            options = [str(o).strip() for o in options if str(o).strip()]
            cleaned.append({
                "text": str(q["text"]).strip(),
                "type": qtype,
                "options": options,
                "branching": str(q.get("branching", "")).strip(),
            })
        return cleaned

    @staticmethod
    def _question_key(question: dict) -> str:
        """겹치는 구간에서 반복 인식된 같은 문항을 식별할 키."""
        text = unicodedata.normalize("NFKC", str(question.get("text", "")))
        text = re.sub(r"^\s*(?:문항\s*)?[0-9０-９]+\s*[.)、:：-]?\s*", "", text)
        return re.sub(r"\s+", " ", text).strip().casefold()

    @classmethod
    def _parse_chunk(cls, chunk_text: str, provider_id: str,
                     chunk_index: int, chunk_total: int) -> list[dict]:
        from .providers import generate
        result = generate(
            provider_id,
            cls._parse_prompt(chunk_text, chunk_index, chunk_total),
        ).strip()
        # JSON 코드블록을 허용하되, 최종 출력은 배열만 처리한다.
        if result.startswith("```"):
            lines = result.split("\n")
            result = "\n".join(
                lines[1:-1] if lines[-1].strip() == "```" else lines[1:]
            )
        try:
            questions = json.loads(result)
        except json.JSONDecodeError:
            return []
        return cls._clean_questions(questions)

    @classmethod
    def parse_questions(cls, pdf_text: str,
                        provider_id: str = "gemini") -> list[dict]:
        """AI를 이용해 설문 텍스트 전체에서 문항을 파싱합니다.

        Returns:
            [{"text": ..., "type": "single|multi|likert|open",
              "options": [...], "branching": "..."}, ...]
            branching은 분기 로직 설명 문자열 (없으면 "")
        """
        chunks = cls._split_text(
            pdf_text,
            QUESTIONNAIRE_PARSE_CHUNK_CHARS,
            QUESTIONNAIRE_PARSE_OVERLAP_CHARS,
        )
        cls.last_parse_stats = {
            "total_chunks": len(chunks),
            "successful_chunks": 0,
            "failed_chunks": 0,
            "parsed_questions": 0,
            "unique_questions": 0,
            "duplicates_removed": 0,
            "likert_without_options": 0,
        }
        if not chunks:
            return []
        parsed: list[dict] = []
        last_error: Exception | None = None
        for index, chunk in enumerate(chunks, start=1):
            try:
                chunk_questions = cls._parse_chunk(
                    chunk, provider_id, index, len(chunks)
                )
                cls.last_parse_stats["successful_chunks"] += 1
                cls.last_parse_stats["parsed_questions"] += len(chunk_questions)
                parsed.extend(chunk_questions)
            except Exception as exc:
                # 한 구간의 일시적 실패가 전체 설문 인식을 막지 않게 한다.
                cls.last_parse_stats["failed_chunks"] += 1
                last_error = exc
        if not parsed and last_error is not None:
            raise last_error
        # 겹치는 구간에서 중복 인식된 문항 제거. 최초 등장 순서는 유지한다.
        unique: list[dict] = []
        seen: set[str] = set()
        for question in parsed:
            key = cls._question_key(question)
            if not key or key in seen:
                continue
            seen.add(key)
            unique.append(question)
        cls.last_parse_stats["unique_questions"] = len(unique)
        cls.last_parse_stats["duplicates_removed"] = len(parsed) - len(unique)
        # 원문 보기를 못 잡은 척도형 문항 수를 남긴다. 이 문항은 고정 5점
        # 보기로 폴백하므로, UI가 원문과 다를 수 있음을 안내할 수 있다.
        cls.last_parse_stats["likert_without_options"] = sum(
            1 for q in unique
            if q.get("type") == "likert" and len(q.get("options") or []) < 2)
        return unique

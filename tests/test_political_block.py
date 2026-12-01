"""정치 블록 공동 추출(4차 ①-B) 테스트.

검증 축:
    1) 문항 역할 판정 — 정치 문항만, 역할별 첫 문항만, 단일선택만
    2) 셀·블록 구성 — 관심도×성향 9셀, 주요/군소/무당 블록
    3) 프롬프트 — 9셀·블록·문항·보기가 들어가고 벤치마크 수치·보기 지시는 없음
    4) 표 파싱·검증 — 정상/누락/라벨 불일치/합 불일치/퍼센트 표기/코드펜스
    5) 샘플링 — 정당 먼저 → 그 블록 행에서 조건부, 결정성, 셀 없음 폴백, 상한 훅
    6) 전략 게이트 — supports 5조건, STRATEGY_ORDER 위치
    7) GenerationService 배선 — 표 1회 추출, 앵커 일관성(구조), 폴백, 무영향, 계측
    8) 표시 — format_political_block

실제 LLM 호출·네트워크 없음. 비밀값 없음. 벤치마크 목표 수치 없음.
"""

from __future__ import annotations

import json
import random
import re

import pytest

from config import STRATEGY_ORDER
from core import political_block as pb
from core.diagnostics import (format_political_block,
                              margin_detail_tables)
from core.political_block import (BLOCK_MINOR, BLOCK_NONE, BLOCK_MIN_RESPONDENTS,
                                  CELL_LABELS, build_block_prompt, build_margin_prompt,
                                  detect_political_roles, has_political_cells,
                                  parse_block_table, party_blocks, persona_cell,
                                  reconcile_party_margin, roles_are_usable,
                                  sample_from_block, summarize_political_block)
from core.services import GenerationService
from core.strategies import (BlockJointStrategy, GenerationContext,
                             get_strategy, select_strategy)

# ---------------------------------------------------------------------------
# 픽스처 — 683 계열 정치 설문 (실제 수치는 쓰지 않는다)
# ---------------------------------------------------------------------------
PARTY_OPTIONS = [
    "더불어민주당", "국민의힘", "조국혁신당", "진보당", "개혁신당",
    "이외 정당/단체", "지지하는 정당 없다 / 잘 모르겠다",
]
JOB_OPTIONS = ["잘하고 있다", "잘못하고 있다",
               "어느 쪽도 아니다 / 잘 모르겠다(의견 유보)"]
CONTEST_OPTIONS = [
    "현 정부를 지원하기 위해 여당 후보가 많이 당선돼야 한다",
    "현 정부를 견제하기 위해 야당 후보가 많이 당선돼야 한다",
    "잘 모르겠다(의견 유보)",
]
OUTLOOK_OPTIONS = ["좋아질 것이다", "나빠질 것이다", "비슷할 것이다",
                   "잘 모르겠다(의견 유보)"]
RECHETECH_OPTIONS = ["아파트/주택", "주식", "적금·예금", "잘 모르겠다(의견 유보)"]

JOB_Q = {"id": "Q1", "text": "대통령으로서의 직무를 잘 수행하고 있다고 보십니까?",
         "type": "single", "options": JOB_OPTIONS}
PARTY_Q = {"id": "Q2", "text": "현재 어느 정당을 지지하십니까?",
           "type": "single", "options": PARTY_OPTIONS}
CONTEST_Q = {"id": "Q3", "text": "현 정부를 견제하기 위해 야당 후보가 많이 당선돼야 한다",
             "type": "single", "options": CONTEST_OPTIONS}
OUTLOOK_Q = {"id": "Q4", "text": "향후 1년간 우리 경제가 좋아질 것인가 나빠질 것인가",
             "type": "single", "options": OUTLOOK_OPTIONS}
RECHETECH_Q = {"id": "Q5", "text": "가장 선호하는 재테크 수단은?",
               "type": "single", "options": RECHETECH_OPTIONS}
HOUSING_Q = {"id": "Q1", "text": "향후 1년간 집값이 오를 것인가 내릴 것인가",
             "type": "single",
             "options": ["오를 것이다", "내릴 것이다", "비슷할 것이다",
                         "잘 모르겠다(의견 유보)"]}
POLITICAL_QS = [JOB_Q, PARTY_Q, CONTEST_Q, OUTLOOK_Q]


def _party_row(**over):
    row = {o: 0.0 for o in PARTY_OPTIONS}
    row.update(over)
    return row


def _block_rows(cell: str) -> dict:
    """블록마다 조건부 행을 다르게 준다(구조 검증용)."""
    major = "더불어민주당" if "진보" in cell else "국민의힘"
    rows = {}
    for label in party_blocks(PARTY_OPTIONS):
        if label == "더불어민주당":
            job = {"잘하고 있다": 1.0, "잘못하고 있다": 0.0,
                   "어느 쪽도 아니다 / 잘 모르겠다(의견 유보)": 0.0}
            contest = {CONTEST_OPTIONS[1]: 1.0, CONTEST_OPTIONS[0]: 0.0,
                       CONTEST_OPTIONS[2]: 0.0}
        elif label == "국민의힘":
            job = {"잘하고 있다": 0.0, "잘못하고 있다": 1.0,
                   "어느 쪽도 아니다 / 잘 모르겠다(의견 유보)": 0.0}
            contest = {CONTEST_OPTIONS[0]: 1.0, CONTEST_OPTIONS[1]: 0.0,
                       CONTEST_OPTIONS[2]: 0.0}
        else:
            job = {"잘하고 있다": 0.0, "잘못하고 있다": 0.0,
                   "어느 쪽도 아니다 / 잘 모르겠다(의견 유보)": 1.0}
            contest = {CONTEST_OPTIONS[0]: 0.0, CONTEST_OPTIONS[1]: 0.0,
                       CONTEST_OPTIONS[2]: 1.0}
        rows[label] = {
            "Q1": job,
            "Q3": contest,
            # 전망은 블록과 무관하게 같은 행(구조 검증 대상이 아니다)
            "Q4": {"좋아질 것이다": 0.5, "나빠질 것이다": 0.3,
                   "비슷할 것이다": 0.2, "잘 모르겠다(의견 유보)": 0.0},
        }
    return rows


def _fixed_party(cell: str) -> dict:
    if "진보" in cell:
        return _party_row(더불어민주당=1.0)
    if "보수" in cell:
        return _party_row(국민의힘=1.0)
    return _party_row(더불어민주당=0.5, 국민의힘=0.5)


def make_table_obj() -> dict:
    # "전체" = 무조건부 마진 행(이슈 #64). 셀 가중합이 이 행과 같아야 한다.
    obj = {"전체": {"party": _party_row(더불어민주당=0.5, 국민의힘=0.5)}}
    obj.update({cell: {"party": _fixed_party(cell), "blocks": _block_rows(cell)}
                for cell in CELL_LABELS})
    return obj


def make_raw(obj=None) -> str:
    return json.dumps(obj if obj is not None else make_table_obj(),
                      ensure_ascii=False)


def make_table() -> dict:
    return parse_block_table(make_raw(), CELL_LABELS, POLITICAL_QS)


# ---------------------------------------------------------------------------
# 1) 문항 역할 판정
# ---------------------------------------------------------------------------
class TestDetectRoles:
    def test_detects_four_roles(self):
        roles = detect_political_roles(POLITICAL_QS + [RECHETECH_Q])
        assert roles == {"Q1": "job", "Q2": "party",
                         "Q3": "contest", "Q4": "outlook"}

    def test_housing_outlook_is_not_political(self):
        """집값 전망은 '전망' 계열이지만 정치·경제 영역 표지가 없어 제외한다."""
        assert detect_political_roles([HOUSING_Q]) == {}

    def test_welfare_support_is_not_contest(self):
        welfare = {"id": "Q1", "text": "정부가 저소득층 지원을 늘려야 한다",
                   "type": "single", "options": ["찬성", "반대"]}
        assert detect_political_roles([welfare]) == {}

    def test_only_first_question_per_role(self):
        job2 = {"id": "Q9", "text": "대통령의 국정 운영을 어떻게 평가합니까?",
                "type": "single", "options": JOB_OPTIONS}
        roles = detect_political_roles(POLITICAL_QS + [job2])
        assert roles["Q1"] == "job" and "Q9" not in roles

    def test_multi_choice_ignored(self):
        multi = dict(PARTY_Q)
        multi["type"] = "multi"
        assert detect_political_roles([multi]) == {}

    def test_roles_usable_requires_party(self):
        assert roles_are_usable({"Q1": "job", "Q2": "party"}) is True
        assert roles_are_usable({"Q1": "job", "Q3": "contest"}) is False
        assert roles_are_usable({"Q2": "party"}) is False
        assert roles_are_usable({}) is False


# ---------------------------------------------------------------------------
# 2) 셀·블록
# ---------------------------------------------------------------------------
class TestCellsAndBlocks:
    def test_persona_cell_both_key_styles(self):
        assert persona_cell({"political_interest": "높음",
                             "political_ideology": "진보"}) == "높음×진보"
        assert persona_cell({"정치 관심도": "낮음",
                             "정치 성향": "보수"}) == "낮음×보수"

    def test_persona_cell_missing_or_invalid(self):
        assert persona_cell({}) is None
        assert persona_cell({"political_interest": "높음"}) is None
        assert persona_cell({"political_interest": "매우 높음",
                             "political_ideology": "진보"}) is None
        assert persona_cell(None) is None

    def test_has_political_cells(self):
        both = {"성별": {"남성": 1.0}, "정치 관심도": {"높음": 1.0},
                "정치 성향": {"진보": 1.0}}
        assert has_political_cells(both) is True
        assert has_political_cells({"성별": {"남성": 1.0}}) is False
        assert has_political_cells({"정치 관심도": {"높음": 1.0}}) is False
        assert has_political_cells({}, "nemotron") is True

    def test_party_blocks_three_kinds(self):
        blocks = party_blocks(PARTY_OPTIONS)
        assert blocks["더불어민주당"] == ["더불어민주당"]
        assert blocks["국민의힘"] == ["국민의힘"]
        assert "조국혁신당" in blocks[BLOCK_MINOR]
        assert blocks[BLOCK_NONE] == ["지지하는 정당 없다 / 잘 모르겠다"]


# ---------------------------------------------------------------------------
# 3) 프롬프트
# ---------------------------------------------------------------------------
class TestPrompt:
    def test_prompt_has_cells_blocks_questions(self):
        roles = detect_political_roles(POLITICAL_QS)
        prompt = build_block_prompt(roles, CELL_LABELS, POLITICAL_QS)
        for cell in CELL_LABELS:
            assert cell in prompt
        for label in ("더불어민주당", "국민의힘", BLOCK_MINOR, BLOCK_NONE):
            assert label in prompt
        for q in POLITICAL_QS:
            assert f"{q['id']}." in prompt
        assert "합 1" in prompt
        assert "9개" in prompt

    def test_prompt_has_no_target_numbers_or_answer_directive(self):
        """프롬프트에는 목표 수치·특정 보기 지시가 없어야 한다(누설·과적합 방지)."""
        roles = detect_political_roles(POLITICAL_QS)
        prompt = build_block_prompt(roles, CELL_LABELS, POLITICAL_QS)
        assert "%" not in prompt
        for directive in ("반드시 ", "우선하세요", "높게 주세요"):
            assert directive not in prompt


# ---------------------------------------------------------------------------
# 4) 표 파싱·검증
# ---------------------------------------------------------------------------
class TestParse:
    def test_valid_table(self):
        table = make_table()
        assert len(table["cells"]) == len(CELL_LABELS)
        assert table["questions"] == {"party": "Q2",
                                      "conditional": ["Q1", "Q3", "Q4"]}
        for row in table["cells"].values():
            assert sum(row["party"].values()) == pytest.approx(1.0)
            for block_rows in row["blocks"].values():
                for probs in block_rows.values():
                    assert sum(probs.values()) == pytest.approx(1.0)
        assert table["block_of_option"]["조국혁신당"] == BLOCK_MINOR
        assert table["block_of_option"]["지지하는 정당 없다 / 잘 모르겠다"] == BLOCK_NONE

    def test_code_fence_and_prose(self):
        raw = "설명입니다.\n```json\n" + make_raw() + "\n```\n끝."
        table = parse_block_table(raw, CELL_LABELS, POLITICAL_QS)
        assert len(table["cells"]) == len(CELL_LABELS)

    def test_missing_cell_raises(self):
        obj = make_table_obj()
        obj.pop("낮음×보수")
        with pytest.raises(ValueError, match="셀 누락"):
            parse_block_table(json.dumps(obj, ensure_ascii=False),
                              CELL_LABELS, POLITICAL_QS)

    def test_missing_block_raises(self):
        obj = make_table_obj()
        obj["높음×진보"]["blocks"].pop(BLOCK_MINOR)
        with pytest.raises(ValueError, match="블록"):
            parse_block_table(json.dumps(obj, ensure_ascii=False),
                              CELL_LABELS, POLITICAL_QS)

    def test_missing_conditional_question_raises(self):
        obj = make_table_obj()
        obj["보통×중도"]["blocks"]["더불어민주당"].pop("Q3")
        with pytest.raises(ValueError, match="Q3"):
            parse_block_table(json.dumps(obj, ensure_ascii=False),
                              CELL_LABELS, POLITICAL_QS)

    def test_unknown_option_label_raises(self):
        obj = make_table_obj()
        # 부분일치로도 어떤 보기에 붙지 않는 라벨이면 미매칭 질량으로 잡는다.
        obj["높음×진보"]["party"] = {"알 수 없는 정당": 1.0}
        with pytest.raises(ValueError, match="미매칭"):
            parse_block_table(json.dumps(obj, ensure_ascii=False),
                              CELL_LABELS, POLITICAL_QS)

    def test_row_sum_off_raises(self):
        obj = make_table_obj()
        obj["높음×진보"]["party"] = _party_row(더불어민주당=0.9, 국민의힘=0.9)
        with pytest.raises(ValueError, match="확률 합"):
            parse_block_table(json.dumps(obj, ensure_ascii=False),
                              CELL_LABELS, POLITICAL_QS)

    def test_percent_scale_is_normalized(self):
        obj = make_table_obj()
        obj["높음×진보"]["party"] = {opt: 0.0 for opt in PARTY_OPTIONS}
        obj["높음×진보"]["party"].update({"더불어민주당": 60, "국민의힘": 30,
                                          "지지하는 정당 없다 / 잘 모르겠다": 10})
        table = parse_block_table(json.dumps(obj, ensure_ascii=False),
                                  CELL_LABELS, POLITICAL_QS)
        party = table["cells"]["높음×진보"]["party"]
        assert party["더불어민주당"] == pytest.approx(0.6)
        assert sum(party.values()) == pytest.approx(1.0)

    def test_block_key_given_as_party_option(self):
        obj = make_table_obj()
        rows = obj["높음×진보"]["blocks"]
        rows["조국혁신당"] = rows.pop(BLOCK_MINOR)
        table = parse_block_table(json.dumps(obj, ensure_ascii=False),
                                  CELL_LABELS, POLITICAL_QS)
        assert "조국혁신당" in table["cells"]["높음×진보"]["blocks"][BLOCK_MINOR] or \
            BLOCK_MINOR in table["cells"]["높음×진보"]["blocks"]

    def test_cell_key_variants(self):
        """모델이 '높음X진보'·'높음 진보'처럼 곱셈기호·공백을 달리 써도 같은 셀이다."""
        obj = make_table_obj()
        for old in ("높음×진보", "보통×중도"):
            new = old.replace("×", "X") if "높음" in old else old.replace("×", " ")
            obj[new] = obj.pop(old)
        table = parse_block_table(json.dumps(obj, ensure_ascii=False),
                                  CELL_LABELS, POLITICAL_QS)
        assert len(table["cells"]) == len(CELL_LABELS)
        assert table["cells"]["높음×진보"]["party"]["더불어민주당"] == pytest.approx(1.0)

    def test_question_key_by_text(self):
        """문항 id 대신 문항 문장을 키로 써도 매칭된다."""
        obj = make_table_obj()
        rows = obj["높음×진보"]["blocks"]["더불어민주당"]
        rows[JOB_Q["text"]] = rows.pop("Q1")
        table = parse_block_table(json.dumps(obj, ensure_ascii=False),
                                  CELL_LABELS, POLITICAL_QS)
        assert table["cells"]["높음×진보"]["blocks"]["더불어민주당"]["Q1"]["잘하고 있다"] == 1.0

    def test_unusable_roles_raise(self):
        with pytest.raises(ValueError, match="역할"):
            parse_block_table(make_raw(), CELL_LABELS, [JOB_Q, CONTEST_Q])

    def test_not_json_raises(self):
        with pytest.raises(ValueError):
            parse_block_table("표를 만들 수 없습니다", CELL_LABELS, POLITICAL_QS)

    def test_direction_summary(self):
        table = make_table()
        direction = table["direction"]
        assert direction["국민의힘"]["여당"] == pytest.approx(1.0)
        assert direction["더불어민주당"]["야당"] == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# 5) 샘플링
# ---------------------------------------------------------------------------
class TestSampling:
    def test_party_then_conditional_same_block(self):
        """정당 → 조건부가 같은 블록 행에서 나온다(앵커 일관성의 구조 보장)."""
        table = make_table()
        rng = random.Random(11)
        for _ in range(200):
            res = sample_from_block(table, "높음×진보", rng)
            assert res["answers"]["Q2"] == "더불어민주당"
            assert res["block"] == "더불어민주당"
            assert res["answers"]["Q1"] == "잘하고 있다"
            assert res["answers"]["Q3"] == CONTEST_OPTIONS[1]

    def test_conservative_cell_is_opposite(self):
        table = make_table()
        rng = random.Random(5)
        for _ in range(100):
            res = sample_from_block(table, "낮음×보수", rng)
            assert res["answers"]["Q2"] == "국민의힘"
            assert res["answers"]["Q1"] == "잘못하고 있다"
            assert res["answers"]["Q3"] == CONTEST_OPTIONS[0]

    def test_deterministic_with_same_seed(self):
        table = make_table()
        a = [sample_from_block(table, "보통×중도", random.Random(4))
             for _ in range(1)]
        b = [sample_from_block(table, "보통×중도", random.Random(4))]
        assert a[0]["answers"] == b[0]["answers"]

    def test_cell_fallback_uses_average(self):
        table = make_table()
        res = sample_from_block(table, None, random.Random(2))
        assert res["cell_fallback"] is True
        # 셀 평균 정당 분포 = 민주·국힘 각 1/3 … (진보 3셀 1.0, 보수 3셀 0, 중도 0.5)
        assert res["answers"]["Q2"] in PARTY_OPTIONS

    def test_adjust_hook_moves_party_choice(self):
        table = make_table()

        def force_none(qid, probs):
            if qid != "Q2":
                return probs
            out = {o: 0.0 for o in PARTY_OPTIONS}
            out["지지하는 정당 없다 / 잘 모르겠다"] = 1.0
            return out

        res = sample_from_block(table, "높음×진보", random.Random(1),
                                adjust=force_none)
        assert res["block"] == BLOCK_NONE
        assert res["answers"]["Q1"].startswith("어느 쪽도 아니다")

    def test_answers_cover_all_political_questions(self):
        table = make_table()
        res = sample_from_block(table, "보통×진보", random.Random(0))
        assert set(res["answers"]) == {"Q1", "Q2", "Q3", "Q4"}


# ---------------------------------------------------------------------------
# 6) 전략 게이트
# ---------------------------------------------------------------------------
def _ctx(n=300, cells=True, learned=None, fn=None) -> GenerationContext:
    ctx = GenerationContext(provider_id="gemini", model="dummy",
                            generate_fn=fn, learned=learned or {})
    ctx.political_roles = detect_political_roles(POLITICAL_QS + [RECHETECH_Q])
    ctx.n_resp = n
    ctx.political_cells_ready = cells
    return ctx


class TestStrategyGate:
    def test_order_places_block_before_conditional(self):
        assert STRATEGY_ORDER.index("block_joint") < STRATEGY_ORDER.index("conditional")
        assert STRATEGY_ORDER[0] == "learned"

    def test_supports_political_questions(self):
        strat = BlockJointStrategy()
        ctx = _ctx()
        for q in POLITICAL_QS:
            assert strat.supports(q, ctx) is True
        assert strat.supports(RECHETECH_Q, ctx) is False

    def test_supports_requires_300(self):
        strat = BlockJointStrategy()
        assert strat.supports(PARTY_Q, _ctx(n=BLOCK_MIN_RESPONDENTS)) is True
        assert strat.supports(PARTY_Q, _ctx(n=BLOCK_MIN_RESPONDENTS - 1)) is False

    def test_supports_requires_cells(self):
        assert BlockJointStrategy().supports(PARTY_Q, _ctx(cells=False)) is False

    def test_supports_requires_two_roles_and_party(self):
        strat = BlockJointStrategy()
        ctx = GenerationContext(provider_id="gemini", model="dummy")
        ctx.political_roles = {"Q2": "party"}
        ctx.n_resp, ctx.political_cells_ready = 300, True
        assert strat.supports(PARTY_Q, ctx) is False
        ctx.political_roles = {"Q1": "job", "Q3": "contest"}
        assert strat.supports(JOB_Q, ctx) is False

    def test_supports_false_when_party_is_learned(self):
        learned = {"Q2": {"dist": {"더불어민주당": 1.0}}}
        assert BlockJointStrategy().supports(
            PARTY_Q, _ctx(learned=learned)) is False

    def test_select_strategy_prefers_block_joint(self):
        ctx = _ctx()
        assert select_strategy(PARTY_Q, ctx).name == "block_joint"
        assert select_strategy(RECHETECH_Q, ctx).name == "conditional"

    def test_registered(self):
        assert isinstance(get_strategy("block_joint"), BlockJointStrategy)


# ---------------------------------------------------------------------------
# 7) GenerationService 배선
# ---------------------------------------------------------------------------
PERSONA_DIMS = {
    "성별": {"남성": 50.0, "여성": 50.0},
    "정치 관심도": {"높음": 34.0, "보통": 33.0, "낮음": 33.0},
    "정치 성향": {"진보": 34.0, "중도": 33.0, "보수": 33.0},
}


def _first_option_rows(prompt: str) -> list[dict]:
    """배치 프롬프트에 나온 문항마다 첫 보기 1.0인 응답 행 목록."""
    n = len(re.findall(r"(?m)^\d+\. ", prompt.split("[문항]")[0]))
    qids = re.findall(r"(?m)^(Q\d+)\. ", prompt)
    row = {}
    for qid in qids:
        # 프롬프트의 보기 목록 첫 항목을 그대로 고른다.
        block = prompt.split(f"{qid}. ", 1)[1]
        match = re.search(r"^\s+1\) (.+)$", block, re.M)
        if match and qid not in row:
            row[qid] = {match.group(1).strip(): 1.0}
    return [dict(row) for _ in range(max(n, 1))]


class _Stub:
    def __init__(self, table=None, bad_table=False):
        self.table = table if table is not None else make_table_obj()
        self.bad_table = bad_table
        self.block_calls = 0
        self.dist_calls = 0

    def __call__(self, provider_id, prompt, model):
        if "결합 분포 표" in prompt:
            self.block_calls += 1
            if self.bad_table:
                return "표를 만들 수 없습니다"
            return json.dumps(self.table, ensure_ascii=False)
        self.dist_calls += 1
        return json.dumps(_first_option_rows(prompt), ensure_ascii=False)


def _run_service(questions, stub, n=300):
    svc = GenerationService()
    df = svc.generate_responses(
        questions, PERSONA_DIMS, n, provider_id="gemini", model="dummy",
        generate_fn=stub, seed=7)
    return svc, df


class TestServiceWiring:
    def test_block_table_extracted_once_per_run(self):
        stub = _Stub()
        svc, df = _run_service(POLITICAL_QS + [RECHETECH_Q], stub)
        # 60배치 × 배치마다 1회가 아니라 실행 전체 1회여야 한다.
        assert stub.block_calls == 1
        assert len(df) == 300

    def test_responses_are_anchor_coherent(self):
        stub = _Stub()
        svc, df = _run_service(POLITICAL_QS, stub)
        for _, row in df.iterrows():
            party = row["Q2"]
            if party == "더불어민주당":
                assert row["Q1"] == "잘하고 있다"
                assert row["Q3"] == CONTEST_OPTIONS[1]
            elif party == "국민의힘":
                assert row["Q1"] == "잘못하고 있다"
                assert row["Q3"] == CONTEST_OPTIONS[0]
            else:
                assert row["Q1"].startswith("어느 쪽도 아니다")
                assert row["Q3"] == CONTEST_OPTIONS[2]

    def test_estimation_and_meta_carry_block_summary(self):
        stub = _Stub()
        svc, _df = _run_service(POLITICAL_QS + [RECHETECH_Q], stub)
        summary = (svc.last_estimation or {}).get("정치 블록 표")
        assert summary and summary["사용"] is True
        assert summary["셀 수"] == len(CELL_LABELS)
        assert summary["응답자"] == 300
        assert summary["블록별 응답자"]
        assert summary["셀별 정당 분포"]["높음×진보"]["더불어민주당"] > 0.9
        assert svc.last_gen_meta["정치 블록 표"].startswith("정치 블록 표 사용")

    def test_non_political_project_has_no_block_keys(self):
        stub = _Stub()
        dims = {"성별": {"남성": 50.0, "여성": 50.0}}
        svc = GenerationService()
        df = svc.generate_responses(
            [RECHETECH_Q, HOUSING_Q], dims, 20, provider_id="gemini",
            model="dummy", generate_fn=stub, seed=3)
        assert len(df) == 20
        assert stub.block_calls == 0
        assert "정치 블록 표" not in (svc.last_estimation or {})
        assert "정치 블록 표" not in (svc.last_gen_meta or {})

    def test_small_political_run_uses_existing_path(self):
        stub = _Stub()
        svc, df = _run_service(POLITICAL_QS, stub, n=20)
        assert stub.block_calls == 0          # 300명 미만 → 표 미추출
        assert len(df) == 20
        assert "정치 블록 표" not in (svc.last_estimation or {})

    def test_table_failure_falls_back_and_reports(self):
        stub = _Stub(bad_table=True)
        svc, df = _run_service(POLITICAL_QS, stub)
        assert stub.block_calls == 3          # 재시도 3회
        assert len(df) == 300                 # 실행은 끝난다
        summary = (svc.last_estimation or {}).get("정치 블록 표")
        assert summary and summary["사용"] is False
        assert "기존 경로" in summary["상태"]
        assert summary["오류"]
        assert "실패" in svc.last_gen_meta["정치 블록 표"]
        # 폴백 경로에서도 모든 문항이 채워진다.
        assert df["Q2"].notna().all() and df["Q3"].notna().all()


# ---------------------------------------------------------------------------
# 8) 계측 요약·표시
# ---------------------------------------------------------------------------
class TestSummaryAndDisplay:
    def test_format_used(self):
        text = format_political_block({
            "사용": True, "셀 수": 9, "시도": 1, "응답자": 300,
            "블록별 응답자": {"더불어민주당": 118, "국민의힘": 96},
            "셀 없음 폴백": 0})
        assert text.startswith("정치 블록 표 사용(9셀, 시도 1회)")
        assert "응답자 300명" in text
        assert "더불어민주당 118" in text

    def test_format_fallback(self):
        text = format_political_block(
            {"사용": False, "상태": "추출 실패 → 기존 경로(conditional)"})
        assert text == "정치 블록 표 추출 실패 → 기존 경로(conditional)"

    def test_summary_without_table(self):
        assert summarize_political_block(None)["사용"] is False
        summary = summarize_political_block({"used": False, "error": "x" * 500})
        assert summary["오류"] and len(summary["오류"]) <= 200
        assert summary["표"] is None

    def test_summary_table_roundtrip_and_size(self):
        table = make_table()
        log = {"used": True, "status": "사용", "attempts": 1, "cells": 9,
               "respondents": 5, "cell_fallback": 0,
               "block_counts": {"더불어민주당": 5},
               "party_dist": {c: r["party"] for c, r in table["cells"].items()},
               "direction": table["direction"], "error": "", "table": table}
        summary = summarize_political_block(log)
        assert summary["표"] is not None
        assert len(json.dumps(summary["표"], ensure_ascii=False)) <= pb.TABLE_JSON_MAX_CHARS
        # 0인 보기는 저장하지 않는다.
        assert "국민의힘" not in summary["표"]["cells"]["높음×진보"]["party"]


# ---------------------------------------------------------------------------
# 9) 전체(마진) 행 + 마진 정합 — 정당 방향 뒤집힘 방지 (이슈 #64)
# ---------------------------------------------------------------------------
NONE_OPT = "지지하는 정당 없다 / 잘 모르겠다"

# 셀별 응답자 인원(합 100). 진보보다 보수 쪽 셀이 큰 구성 — 가중합 방향이
# 셀 안쪽 우열과 반대로 뒤집히는 조건을 만든다(결함 재현용 합성값).
CELL_WEIGHTS = {
    "높음×진보": 9, "보통×진보": 9, "낮음×진보": 9,
    "높음×중도": 14, "보통×중도": 15, "낮음×중도": 14,
    "높음×보수": 10, "보통×보수": 10, "낮음×보수": 10,
}

MARGIN_ROW = {
    "더불어민주당": 0.45, "국민의힘": 0.35, "조국혁신당": 0.05,
    "진보당": 0.02, "개혁신당": 0.04, "이외 정당/단체": 0.02, NONE_OPT: 0.07,
}


def _skewed_obj(margin: dict | None = None) -> dict:
    """셀 안쪽 방향은 옳지만 가중합이 뒤집히는 표(합성 픽스처)."""
    obj = {"전체": {"party": dict(margin if margin is not None else MARGIN_ROW)}}
    for cell in CELL_LABELS:
        if "진보" in cell:
            party = _party_row(더불어민주당=0.60, 국민의힘=0.10, 조국혁신당=0.05,
                               진보당=0.03, 개혁신당=0.02, **{NONE_OPT: 0.20})
        elif "보수" in cell:
            party = _party_row(더불어민주당=0.05, 국민의힘=0.70, 조국혁신당=0.01,
                               개혁신당=0.02, **{"이외 정당/단체": 0.02,
                                                NONE_OPT: 0.20})
        else:
            party = _party_row(더불어민주당=0.35, 국민의힘=0.30, 조국혁신당=0.04,
                               진보당=0.01, 개혁신당=0.03,
                               **{"이외 정당/단체": 0.02, NONE_OPT: 0.25})
        obj[cell] = {"party": party, "blocks": _block_rows(cell)}
    return obj


def _raw(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)


def _weighted(table: dict, weights: dict) -> dict:
    total = float(sum(weights.values()))
    return {o: sum(weights[c] * table["cells"][c]["party"].get(o, 0.0)
                   for c in weights) / total
            for o in table["party_options"]}


class TestMarginRow:
    def test_margin_row_parsed(self):
        table = parse_block_table(make_raw(), CELL_LABELS, POLITICAL_QS)
        assert table["overall_party"]["더불어민주당"] == pytest.approx(0.5)
        assert sum(table["overall_party"].values()) == pytest.approx(1.0)

    def test_margin_key_variants(self):
        for key in ("전체 분포", "전체(성인)", "overall", "total"):
            obj = make_table_obj()
            obj[key] = obj.pop("전체")
            table = parse_block_table(_raw(obj), CELL_LABELS, POLITICAL_QS)
            assert table["overall_party"]["국민의힘"] == pytest.approx(0.5)

    def test_margin_without_party_wrapper(self):
        obj = make_table_obj()
        obj["전체"] = dict(obj["전체"]["party"])
        table = parse_block_table(_raw(obj), CELL_LABELS, POLITICAL_QS)
        assert table["overall_party"]["더불어민주당"] == pytest.approx(0.5)

    def test_margin_outside_cells_wrapper(self):
        """셀 묶음이 래퍼 안에 있고 마진 행은 바깥에 있어도 읽는다."""
        obj = make_table_obj()
        wrapped = {"표": {k: v for k, v in obj.items() if k != "전체"},
                   "전체": obj["전체"]}
        table = parse_block_table(_raw(wrapped), CELL_LABELS, POLITICAL_QS)
        assert table["overall_party"]["더불어민주당"] == pytest.approx(0.5)

    def test_missing_margin_raises(self):
        obj = make_table_obj()
        obj.pop("전체")
        with pytest.raises(ValueError, match="마진"):
            parse_block_table(_raw(obj), CELL_LABELS, POLITICAL_QS)

    def test_prompt_requires_margin(self):
        prompt = build_block_prompt(detect_political_roles(POLITICAL_QS),
                                    CELL_LABELS, POLITICAL_QS)
        assert "\"전체\"" in prompt
        assert "전체 응답자" in prompt
        assert "가중" in prompt          # 셀 가중합 == 전체 행 조건


class TestReconcileMargin:
    def _table(self, margin=None) -> dict:
        return parse_block_table(_raw(_skewed_obj(margin)), CELL_LABELS,
                                 POLITICAL_QS)

    def test_fixture_reproduces_reversed_direction(self):
        """보정 전: 셀 안쪽은 옳은데 가중합은 국힘이 앞선다(결함 재현)."""
        table = self._table()
        before = _weighted(table, CELL_WEIGHTS)
        assert before["국민의힘"] > before["더불어민주당"]
        assert table["cells"]["높음×진보"]["party"]["더불어민주당"] > \
            table["cells"]["높음×진보"]["party"]["국민의힘"]

    def test_reconcile_follows_margin(self):
        table = self._table()
        new, info = reconcile_party_margin(table, CELL_WEIGHTS)
        after = _weighted(new, CELL_WEIGHTS)
        assert info["적용"] is True and info["수렴"] is True
        assert after["더불어민주당"] == pytest.approx(MARGIN_ROW["더불어민주당"],
                                                      abs=2e-3)
        assert after["국민의힘"] == pytest.approx(MARGIN_ROW["국민의힘"], abs=2e-3)
        assert after["더불어민주당"] > after["국민의힘"]

    def test_rows_stay_normalized_and_structure_kept(self):
        table = self._table()
        new, _info = reconcile_party_margin(table, CELL_WEIGHTS)
        for cell, row in new["cells"].items():
            assert sum(row["party"].values()) == pytest.approx(1.0)
            assert min(row["party"].values()) >= 0.0
        prog = new["cells"]["높음×진보"]["party"]
        cons = new["cells"]["높음×보수"]["party"]
        assert prog["더불어민주당"] > prog["국민의힘"]      # 셀 내부 우열 보존
        assert cons["국민의힘"] > cons["더불어민주당"]
        # 조건부 행은 손대지 않는다.
        assert new["cells"]["높음×진보"]["blocks"] == \
            table["cells"]["높음×진보"]["blocks"]
        # 입력 표는 바뀌지 않는다(순수 함수).
        assert table["cells"]["높음×진보"]["party"]["더불어민주당"] == pytest.approx(0.60)

    def test_zero_target_option_disappears(self):
        margin = dict(MARGIN_ROW)
        margin["조국혁신당"] = 0.0
        margin[NONE_OPT] = MARGIN_ROW[NONE_OPT] + MARGIN_ROW["조국혁신당"]
        table = self._table(margin)
        new, info = reconcile_party_margin(table, CELL_WEIGHTS)
        after = _weighted(new, CELL_WEIGHTS)
        assert after["조국혁신당"] == pytest.approx(0.0, abs=1e-6)
        assert info["수렴"] is True

    def test_equal_weights_without_counts(self):
        table = self._table()
        new, info = reconcile_party_margin(table, None)
        even = {c: 1 for c in CELL_LABELS}
        after = _weighted(new, even)
        assert info["적용"] is True
        assert after["더불어민주당"] == pytest.approx(MARGIN_ROW["더불어민주당"],
                                                      abs=2e-3)

    def test_options_without_cell_mass_are_reported(self):
        """마진에만 있고 셀에는 없는 보기는 만들지 않고 계측에 사유를 남긴다."""
        table = self._table()
        for cell in table["cells"]:
            table["cells"][cell]["party"]["진보당"] = 0.0
        new, info = reconcile_party_margin(table, CELL_WEIGHTS)
        assert "진보당" in info["질량없는 보기"]
        assert _weighted(new, CELL_WEIGHTS)["진보당"] == pytest.approx(0.0, abs=1e-9)

    def test_table_without_margin_is_untouched(self):
        table = self._table()
        table.pop("overall_party")
        out, info = reconcile_party_margin(table, CELL_WEIGHTS)
        assert out is table
        assert info["적용"] is False

    def test_none_table(self):
        out, info = reconcile_party_margin(None)
        assert out is None and info["적용"] is False


class TestServiceMarginWiring:
    def test_q2_direction_follows_margin(self):
        stub = _Stub(table=_skewed_obj())
        svc, df = _run_service(POLITICAL_QS, stub)
        counts = df["Q2"].value_counts()
        assert counts.get("더불어민주당", 0) > counts.get("국민의힘", 0)
        summary = (svc.last_estimation or {}).get("정치 블록 표")
        assert summary["마진 보정"]["적용"] is True
        assert summary["마진 보정"]["수렴"] is True
        assert "마진 보정" in svc.last_gen_meta["정치 블록 표"]

    def test_cell_dist_in_summary_is_reconciled(self):
        stub = _Stub(table=_skewed_obj())
        svc, _df = _run_service(POLITICAL_QS, stub)
        summary = (svc.last_estimation or {})["정치 블록 표"]
        prog = summary["셀별 정당 분포"]["높음×진보"]
        assert prog["더불어민주당"] > prog["국민의힘"]
        assert summary["표"]["overall"]["더불어민주당"] == \
            pytest.approx(MARGIN_ROW["더불어민주당"], abs=1e-3)

    def test_missing_margin_falls_back(self):
        obj = _skewed_obj()
        obj.pop("전체")
        stub = _Stub(table=obj)
        svc, df = _run_service(POLITICAL_QS, stub)
        assert stub.block_calls == 3          # 마진 없는 표는 쓰지 않는다
        summary = (svc.last_estimation or {})["정치 블록 표"]
        assert summary["사용"] is False
        assert df["Q2"].notna().all()


# ---------------------------------------------------------------------------
# 10) 마진 별도 추출 — 표와 분리한 2회 중앙값 + 5단계 계측 (이슈 #66)
# ---------------------------------------------------------------------------
# 표의 "전체" 행은 국힘이 앞서고(눌린 파생값), 별도 추출은 민주가 앞서는
# 구성 — 목표 마진이 표 행이 아니라 별도 추출을 따르는지 확인한다.
NUDGED_MARGIN = {
    "더불어민주당": 0.40, "국민의힘": 0.30, "조국혁신당": 0.04,
    "진보당": 0.01, "개혁신당": 0.02, "이외 정당/단체": 0.01, NONE_OPT: 0.22,
}
NUDGED_MARGIN_2 = {
    "더불어민주당": 0.36, "국민의힘": 0.31, "조국혁신당": 0.05,
    "진보당": 0.01, "개혁신당": 0.02, "이외 정당/단체": 0.01, NONE_OPT: 0.24,
}
SQUEEZED_TABLE_MARGIN = {
    "더불어민주당": 0.35, "국민의힘": 0.37, "조국혁신당": 0.05,
    "진보당": 0.01, "개혁신당": 0.02, "이외 정당/단체": 0.02, NONE_OPT: 0.18,
}


class _MarginStub(_Stub):
    """표 호출과 마진 호출을 구분해 응답하는 스텁."""

    def __init__(self, table=None, margin_rows=None, margin_raw=None):
        super().__init__(table=table)
        self.margin_rows = margin_rows
        self.margin_raw = margin_raw
        self.margin_calls = 0

    def __call__(self, provider_id, prompt, model):
        if pb.MARGIN_PROMPT_MARKER in prompt:
            self.margin_calls += 1
            if self.margin_raw is not None:
                return self.margin_raw
            rows = self.margin_rows or [NUDGED_MARGIN]
            row = rows[min(self.margin_calls - 1, len(rows) - 1)]
            return json.dumps({"전체": {"party": dict(row)}}, ensure_ascii=False)
        return super().__call__(provider_id, prompt, model)


class TestMarginPromptAndParse:
    def test_prompt_asks_overall_respondents_only(self):
        prompt = build_margin_prompt(detect_political_roles(POLITICAL_QS),
                                     POLITICAL_QS)
        assert pb.MARGIN_PROMPT_MARKER in prompt
        assert "전체 응답자" in prompt
        assert "공개 정당 지지도 조사" in prompt      # 공표 조사 근거 지시
        assert PARTY_Q["text"] in prompt
        for opt in PARTY_OPTIONS:
            assert opt in prompt
        assert "셀(관심도·성향) 키는 넣지 마세요" in prompt
        assert "결합 분포 표" not in prompt            # 표 프롬프트와 분리
        assert "높음×진보" not in prompt               # 셀을 나누지 않는다

    def test_prompt_has_no_benchmark_numbers(self):
        prompt = build_margin_prompt(detect_political_roles(POLITICAL_QS),
                                     POLITICAL_QS)
        for token in ("37", "30%", "26%", "갤럽", "갤럽 684"):
            assert token not in prompt

    def test_second_variant_differs_for_independent_sample(self):
        roles = detect_political_roles(POLITICAL_QS)
        first = build_margin_prompt(roles, POLITICAL_QS, variant=0)
        second = build_margin_prompt(roles, POLITICAL_QS, variant=1)
        assert first != second
        assert "2회차" in second

    def test_prompt_without_party_question_raises(self):
        with pytest.raises(ValueError, match="정당"):
            build_margin_prompt({}, [RECHETECH_Q])

    def test_parse_wrapped_percent_and_bare(self):
        wrapped = _raw({"전체": {"party": dict(NUDGED_MARGIN)}})
        row = pb.parse_margin_row(wrapped, POLITICAL_QS)
        assert row["더불어민주당"] == pytest.approx(0.40)
        assert sum(row.values()) == pytest.approx(1.0)
        pct = _raw({"전체": {"party": {k: v * 100 for k, v in NUDGED_MARGIN.items()}}})
        assert pb.parse_margin_row(pct, POLITICAL_QS)["국민의힘"] == \
            pytest.approx(0.30)
        bare = _raw(dict(NUDGED_MARGIN))
        assert pb.parse_margin_row(bare, POLITICAL_QS)["더불어민주당"] == \
            pytest.approx(0.40)

    def test_parse_rejects_broken_row(self):
        with pytest.raises(ValueError):
            pb.parse_margin_row(_raw({"전체": {"party": {"더불어민주당": 0.5}}}),
                                POLITICAL_QS)
        with pytest.raises(ValueError):
            pb.parse_margin_row("분포를 만들 수 없습니다", POLITICAL_QS)


class TestCombineMarginRows:
    def test_two_samples_use_mean(self):
        target, info = pb.combine_margin_rows([NUDGED_MARGIN, NUDGED_MARGIN_2])
        assert info["표본 수"] == 2
        assert target["더불어민주당"] == pytest.approx((0.40 + 0.36) / 2)
        assert target["국민의힘"] == pytest.approx((0.30 + 0.31) / 2)
        assert sum(target.values()) == pytest.approx(1.0)

    def test_three_samples_take_median(self):
        target, info = pb.combine_margin_rows(
            [{"가": 0.10, "나": 0.90}, {"가": 0.30, "나": 0.70},
             {"가": 0.80, "나": 0.20}])
        assert target["가"] == pytest.approx(0.30)     # 평균(0.4)이 아니라 중앙값
        assert info["산포"]["가"] == pytest.approx(0.70)

    def test_empty_rows(self):
        target, info = pb.combine_margin_rows([])
        assert target == {} and info["사용"] == "없음"


class TestReconcileWithTarget:
    def _table(self) -> dict:
        return parse_block_table(_raw(_skewed_obj(SQUEEZED_TABLE_MARGIN)),
                                 CELL_LABELS, POLITICAL_QS)

    def test_target_overrides_table_row(self):
        table = self._table()
        new, info = reconcile_party_margin(table, CELL_WEIGHTS,
                                           target=NUDGED_MARGIN)
        after = _weighted(new, CELL_WEIGHTS)
        assert info["목표 출처"] == "별도 추출"
        assert after["더불어민주당"] > after["국민의힘"]
        assert after["더불어민주당"] == pytest.approx(0.40, abs=2e-3)
        # 표 행은 교차 확인용으로 남는다.
        assert info["표 행"]["국민의힘"] == pytest.approx(0.37, abs=1e-3)
        assert info["표 행 최대편차"] > 0

    def test_zero_target_falls_back_to_table_row(self):
        table = self._table()
        zero = {o: 0.0 for o in PARTY_OPTIONS}
        _new, info = reconcile_party_margin(table, CELL_WEIGHTS, target=zero)
        assert info["목표 출처"] == "표 행"
        assert "표 행" not in info

    def test_table_row_is_still_required(self):
        table = self._table()
        table.pop("overall_party")
        out, info = reconcile_party_margin(table, CELL_WEIGHTS,
                                           target=NUDGED_MARGIN)
        assert out is table and info["적용"] is False


class TestMarginServiceWiring:
    def test_two_margin_calls_and_target_from_median(self):
        stub = _MarginStub(table=_skewed_obj(SQUEEZED_TABLE_MARGIN),
                           margin_rows=[NUDGED_MARGIN, NUDGED_MARGIN_2])
        svc, df = _run_service(POLITICAL_QS, stub)
        assert stub.block_calls == 1
        assert stub.margin_calls == 2                 # 실행당 2회(표와 별개)
        summary = (svc.last_estimation or {})["정치 블록 표"]
        assert summary["마진 추정"]["표본 수"] == 2
        assert summary["마진 추정"]["적용"] is True
        assert summary["마진 보정"]["목표 출처"] == "별도 추출"
        # 표 행은 국힘이 앞서는데도 최종 방향은 별도 추출(민주)을 따른다.
        assert summary["마진 추정"]["중앙값"]["더불어민주당"] > \
            summary["마진 추정"]["중앙값"]["국민의힘"]
        counts = df["Q2"].value_counts()
        assert counts.get("더불어민주당", 0) > counts.get("국민의힘", 0)
        assert "목표: 별도 추출 2회 중앙값" in svc.last_gen_meta["정치 블록 표"]

    def test_margin_failure_falls_back_to_table_row(self):
        stub = _MarginStub(table=_skewed_obj(SQUEEZED_TABLE_MARGIN),
                           margin_raw="추정할 수 없습니다")
        svc, df = _run_service(POLITICAL_QS, stub)
        summary = (svc.last_estimation or {})["정치 블록 표"]
        assert len(df) == 300                         # 실행은 끝난다
        assert summary["마진 추정"]["적용"] is False
        assert summary["마진 보정"]["목표 출처"] == "표 행"
        assert summary["마진 보정"]["적용"] is True
        assert df["Q2"].notna().all()


class TestMarginDetailDisplay:
    def _summary(self) -> dict:
        return {
            "사용": True, "셀 수": 9, "시도": 1, "응답자": 300,
            "블록별 응답자": {"더불어민주당": 105},
            "마진 추정": {"적용": True, "표본 수": 2,
                          "회차": [dict(NUDGED_MARGIN), dict(NUDGED_MARGIN)],
                          "중앙값": dict(NUDGED_MARGIN),
                          "산포": {"더불어민주당": 0.04}},
            "마진 보정": {"적용": True, "목표 출처": "별도 추출",
                          "보정 전": {"더불어민주당": 0.35, "국민의힘": 0.37},
                          "목표": {"더불어민주당": 0.40, "국민의힘": 0.30},
                          "보정 후": {"더불어민주당": 0.40, "국민의힘": 0.30},
                          "최대편차": 0.001, "반복": 4, "수렴": True,
                          "질량없는 보기": [], "셀 가중": {"높음×진보": 0.1},
                          "표 행": {"더불어민주당": 0.35, "국민의힘": 0.37}},
        }

    def test_tables_have_expected_columns(self):
        margin_rows, rec_rows = margin_detail_tables(self._summary())
        assert margin_rows and rec_rows
        first = margin_rows[0]
        assert {"보기", "추정 1회차(%)", "추정 2회차(%)", "중앙값·목표(%)",
                "표 행(%)", "표 행 대비(%p)"} <= set(first)
        assert first["중앙값·목표(%)"] == pytest.approx(40.0)
        assert rec_rows[0]["보정 전(%)"] == pytest.approx(35.0)
        assert rec_rows[0]["보정 후−목표(%p)"] == pytest.approx(0.0)

    def test_empty_when_no_margin_info(self):
        assert margin_detail_tables({}) == ([], [])
        assert margin_detail_tables({"사용": True}) == ([], [])

    def test_format_line_mentions_target_source(self):
        text = format_political_block(self._summary())
        assert "마진 보정(목표: 별도 추출 2회 중앙값)" in text

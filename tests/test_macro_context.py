"""거시·주택시장 맥락 블록 빌더 테스트 — 4차 릴리스 ④-A (이슈 #20).

핵심 명제:
  1. 스냅샷에 들어가는 값은 **확인된 공식 수치**뿐이고, 모든 항목이 출처 URL·
     확인 경로·확인일을 갖는다(값을 지어내지 않는다 — 없는 항목은 skipped).
  2. as_of 시점에 알 수 없던 값(period 미래·공표월 미래)은 스냅샷 검증에서 거부된다.
  3. 조사 기준월에 맞는 스냅샷을 고르고, 3개월 이상 낡으면 블록을 만들지 않는다.
  4. 지표 2개 미만이면 블록 전체를 생략한다.
  5. 블록은 지시문이 아니며(고정 문구·금지 어휘 없음) 6지표 줄·400자 상한을 지킨다.
  6. 빌더는 네트워크를 타지 않는다(키·API 없이 동작).

실제 LLM 호출·네트워크 없음. 벤치마크 목표 수치는 어디에도 쓰지 않는다.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from config import BASE_DIR
from core import macro_context as mc
from core.macro_context import (
    BLOCK_FOOTER,
    BLOCK_HEADER,
    MAX_CHARS,
    MAX_LINES,
    MIN_ITEMS,
    STALE_MONTHS,
    MacroSnapshotError,
    build,
    detect_housing_topic,
    list_snapshots,
    load_snapshot,
    render_block,
    select_snapshot,
    summarize_macro_context,
)

SPEC_PATH = Path(BASE_DIR) / "data" / "macro_series.yaml"

# ---------------------------------------------------------------------------
# 실측 설문 라벨 (680 주거·자산 배터리 / 정치 배터리)
# ---------------------------------------------------------------------------
HOUSING_QUESTIONS = [
    {"id": "Q1", "type": "single",
     "text": "귀하께서는 향후 1년간 우리나라 집값이 현재보다 오를 것이라고 보십니까, 내릴 것이라고 보십니까?",
     "options": ["오를 것", "내릴 것", "변화 없을 것", "잘 모르겠다(의견 유보)"]},
    {"id": "Q2", "type": "single",
     "text": "귀하께서는 향후 1년간 전월세 보증금과 임대료 수준이 어떻게 변할 것이라고 보십니까?",
     "options": ["오를 것", "내릴 것", "변화 없을 것", "잘 모르겠다(의견 유보)"]},
    {"id": "Q4", "type": "single",
     "text": "귀하 또는 배우자 명의의 주택을 보유하고 계십니까?",
     "options": ["유주택", "무주택"]},
    {"id": "Q5", "type": "single",
     "text": "현재 가장 수익이 좋다고 생각하는 재테크 방법은 무엇입니까?",
     "options": ["아파트/주택", "주식", "적금·예금", "가상자산", "잘 모르겠다"]},
]

POLITICS_QUESTIONS = [
    {"id": "Q1", "type": "single",
     "text": "귀하께서는 다음 중 어느 정당을 지지하십니까?",
     "options": ["더불어민주당", "국민의힘", "지지하는 정당 없다 / 잘 모르겠다"]},
    {"id": "Q2", "type": "single",
     "text": "대통령의 국정 운영을 어떻게 평가하십니까?",
     "options": ["잘하고 있다", "잘못하고 있다", "잘 모르겠다(의견 유보)"]},
]


def _snapshot(as_of="2026-10", items=None, manual=None, skipped=None) -> dict:
    """검증을 통과하는 최소 스냅샷(합성). 값 자체는 테스트용 상수다."""
    return {
        "as_of": as_of,
        "retrieved_at": f"{as_of}-15T09:00:00+09:00",
        "items": items if items is not None else [_item("base_rate", "3.00%")],
        "manual": manual or [],
        "skipped": skipped or [],
    }


def _item(key="base_rate", value="3.00%", period="2026-10", published="2026-10") -> dict:
    return {
        "key": key,
        "label": f"라벨-{key}",
        "short_label": f"짧은라벨-{key}",
        "value": value,
        "period": period,
        "published_month": published,
        "unit": "%",
        "source": "테스트 출처",
        "short_source": "테스트",
        "source_url": "https://example.org/source",
        "evidence_url": "https://example.org/evidence",
        "verified_at": "2026-11-29",
        "kind": "observed",
    }


def _write(root: Path, snapshot: dict) -> Path:
    directory = root / mc.SNAPSHOT_DIR
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{snapshot['as_of']}.json"
    path.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# 1. 커밋된 스냅샷의 사실성
# ---------------------------------------------------------------------------

def test_committed_snapshots_load_and_validate():
    assert list_snapshots() == ["2026-10", "2026-11"]
    for as_of in list_snapshots():
        snapshot = load_snapshot(as_of)
        assert snapshot["as_of"] == as_of
        assert snapshot["items"], "지표가 하나도 없으면 블록을 만들 수 없다"


def test_committed_snapshots_only_use_data_available_at_as_of():
    for as_of in list_snapshots():
        as_of_index = mc.month_index(as_of)
        for item in load_snapshot(as_of)["items"]:
            assert mc.month_index(item["period"]) <= as_of_index
            assert mc.month_index(item["published_month"]) <= as_of_index
        for entry in load_snapshot(as_of)["manual"]:
            assert mc.month_index(mc.month_of(entry["published"])) <= as_of_index


def test_every_value_has_provenance():
    """값마다 출처·확인 경로·확인일·짧은 출처가 있어야 한다(창작 금지의 최소 조건)."""
    for as_of in list_snapshots():
        snapshot = load_snapshot(as_of)
        for entry in [*snapshot["items"], *snapshot["manual"]]:
            assert entry["value"].strip()
            assert entry["source"].strip()
            assert entry["short_source"].strip()
            assert entry["source_url"].startswith("http")
            assert entry["verified_at"] == "2026-11-29"


def test_observed_items_have_evidence_url_and_period():
    for as_of in list_snapshots():
        for item in load_snapshot(as_of)["items"]:
            assert item["evidence_url"].startswith("http")
            assert re.fullmatch(r"\d{4}-\d{2}", item["period"])
            assert re.fullmatch(r"\d{4}-\d{2}", item["published_month"])


def test_skipped_items_keep_a_reason_and_no_value():
    """확인하지 못한 항목은 값을 만들지 않고 사유만 남긴다."""
    for as_of in list_snapshots():
        skipped = load_snapshot(as_of)["skipped"]
        assert skipped, "이번 스냅샷에는 확인 불가 항목이 있어야 한다(창작 금지 기록)"
        for entry in skipped:
            assert entry["reason"] in mc.SKIP_REASONS
            assert "value" not in entry
            assert entry["detail"].strip()


def test_block_never_contains_placeholder_or_unverified_figure():
    snapshot = load_snapshot("2026-11")
    block, used, _ = render_block(snapshot)
    assert block
    assert "X.X" not in block and "…" not in block.replace(
        BLOCK_FOOTER, "")  # 자리표시자가 남아 있으면 창작 위험
    skipped_keys = {entry["key"] for entry in snapshot["skipped"]}
    assert not (set(used) & skipped_keys)
    for item in snapshot["items"]:
        if item["key"] in used:
            assert item["value"] in block


# ---------------------------------------------------------------------------
# 2. 렌더 상한·우선순위
# ---------------------------------------------------------------------------

def test_render_respects_char_and_line_limits():
    for as_of in list_snapshots():
        block, used, _ = render_block(load_snapshot(as_of))
        assert len(block) <= MAX_CHARS
        content = [line for line in block.splitlines()
                   if line.startswith("- ")]
        assert len(content) <= MAX_LINES
        assert block.splitlines()[0] == BLOCK_HEADER
        assert block.splitlines()[-1] == BLOCK_FOOTER


def test_render_trims_from_the_end_by_priority():
    snapshot = load_snapshot("2026-11")
    block, used, dropped = render_block(snapshot, max_lines=2)
    assert used == ["base_rate", "house_price_yoy"]
    assert [entry["key"] for entry in dropped] == [
        "jeonse_yoy", "apt_price_yoy_seoul", "loan_regulation"]
    assert "전세가격" not in block


def test_render_trims_when_chars_are_tight():
    snapshot = load_snapshot("2026-11")
    block, used, dropped = render_block(snapshot, max_chars=200)
    assert block is None or len(block) <= 200
    assert dropped, "글자 상한이 걸리면 뒤쪽 항목이 잘려야 한다"


def test_render_keeps_manual_entry_last():
    snapshot = load_snapshot("2026-11")
    block, used, _ = render_block(snapshot)
    assert used[-1] == "loan_regulation"
    assert block.splitlines()[-2].startswith("- 가계대출·DSR 규제")


def test_too_few_items_skips_whole_block():
    snapshot = _snapshot(items=[_item()])
    block, used, _ = render_block(snapshot)
    assert block is None
    assert used == ["base_rate"]


def test_min_items_boundary_builds_block():
    snapshot = _snapshot(items=[_item(), _item("jeonse_yoy", "+3.8%")])
    block, used, _ = render_block(snapshot)
    assert block is not None
    assert len(used) == MIN_ITEMS


# ---------------------------------------------------------------------------
# 3. 스냅샷 선택·신선도
# ---------------------------------------------------------------------------

def test_select_snapshot_respects_survey_month():
    assert select_snapshot("2026-10")[0]["as_of"] == "2026-10"
    assert select_snapshot("2026-11")[0]["as_of"] == "2026-11"
    assert select_snapshot("2026-12")[0]["as_of"] == "2026-11"
    assert select_snapshot(None)[0]["as_of"] == "2026-11"


def test_select_snapshot_before_first_release():
    snapshot, reason = select_snapshot("2026-09")
    assert snapshot is None and reason == "no_snapshot_for_month"


def test_stale_snapshot_is_skipped():
    """2026-11 스냅샷 + 2027-02 조사 = 정확히 3개월 → 생략 (설계 §4.2 (5))."""
    assert STALE_MONTHS == 3
    assert select_snapshot("2027-01")[0]["as_of"] == "2026-11"
    snapshot, reason = select_snapshot("2027-02")
    assert snapshot is None and reason == "stale_snapshot"


def test_no_snapshot_directory(tmp_path):
    snapshot, reason = select_snapshot("2026-11", root=tmp_path)
    assert snapshot is None and reason == "no_snapshot"


# ---------------------------------------------------------------------------
# 4. 문항 판정
# ---------------------------------------------------------------------------

def test_housing_battery_triggers_context():
    hit, keywords = detect_housing_topic(HOUSING_QUESTIONS)
    assert hit is True
    assert len(keywords) >= mc.HOUSING_KEYWORD_MIN


def test_politics_battery_does_not_trigger():
    hit, keywords = detect_housing_topic(POLITICS_QUESTIONS)
    assert hit is False
    assert keywords == []


def test_single_keyword_is_not_enough():
    questions = [{"text": "귀하의 주택 보유 형태는?", "options": ["자가", "무주택"]}]
    hit, keywords = detect_housing_topic(questions)
    assert hit is False, "한 단어로 켜지면 일반 조사에 새어 들어간다"
    assert keywords == ["주택"]


def test_detect_housing_topic_accepts_question_objects():
    from core.models import Question

    objects = [Question.from_dict(question) for question in HOUSING_QUESTIONS]
    assert detect_housing_topic(objects)[0] is True


# ---------------------------------------------------------------------------
# 5. build() 결과 계약
# ---------------------------------------------------------------------------

def test_build_full_result_contract():
    result = build(HOUSING_QUESTIONS, survey_month="2026-10")
    assert result["block"]
    assert result["as_of"] == "2026-10"
    assert result["retrieved_at"].startswith("2026-11-29")
    assert result["reason"] is None
    assert result["used_items"][0] == "base_rate"
    assert {entry["key"] for entry in result["skipped_items"]} == {
        "apt_price_yoy_capital", "move_in_12m"}
    assert result["chars"] == len(result["block"])
    assert result["lines"] == len(result["block"].splitlines())


def test_build_returns_reasons_instead_of_raising():
    assert build(HOUSING_QUESTIONS, "2026-10", enabled=False)["reason"] == "disabled"
    assert build(None, "2026-10")["reason"] == "no_questions"
    assert build(POLITICS_QUESTIONS, "2026-10")["reason"] == "no_topic"
    assert build(HOUSING_QUESTIONS, "2026-09")["reason"] == "no_snapshot_for_month"
    assert build(HOUSING_QUESTIONS, "2027-02")["reason"] == "stale_snapshot"


def test_build_too_few_items_reason(tmp_path):
    _write(tmp_path, _snapshot(items=[_item()]))
    result = build(HOUSING_QUESTIONS, "2026-10", root=tmp_path)
    assert result["block"] is None
    assert result["reason"] == "too_few_items"


def test_block_has_no_directive_language():
    result = build(HOUSING_QUESTIONS, "2026-11")
    block = result["block"]
    for banned in ("반드시", "권장", "추천", "우선적으로", "정답", "골라",
                   "선택하세요", "예측하세요", "확률을 높"):
        assert banned not in block
    assert block.endswith(BLOCK_FOOTER)


def test_summary_line_for_display():
    used = summarize_macro_context(build(HOUSING_QUESTIONS, "2026-11"))
    assert used.startswith("거시 맥락: 2026-11 기준 5지표 사용")
    assert "제외 2" in used
    assert summarize_macro_context(build(HOUSING_QUESTIONS, "2027-02")) == (
        "거시 맥락 생략 — 스냅샷 3개월 이상 경과")
    assert summarize_macro_context(None) == "거시 맥락 생략 — unknown"
    assert summarize_macro_context({"block": None, "reason": "disabled"}) == (
        "거시 맥락 생략 — 사용자 토글 OFF")


# ---------------------------------------------------------------------------
# 6. 스냅샷 검증 (창작·미래값 방지)
# ---------------------------------------------------------------------------

def test_future_period_is_rejected():
    with pytest.raises(MacroSnapshotError):
        mc.validate_snapshot(_snapshot(items=[_item(period="2026-11")]))


def test_future_published_month_is_rejected():
    with pytest.raises(MacroSnapshotError):
        mc.validate_snapshot(_snapshot(items=[_item(published="2026-11")]))


def test_future_manual_published_date_is_rejected():
    manual = [{"key": "loan_regulation", "label": "l", "short_label": "s",
               "value": "v", "published": "2026-11-30", "source": "금융위원회",
               "short_source": "금융위원회",
               "source_url": "https://example.org/m", "verified_at": "2026-11-29"}]
    with pytest.raises(MacroSnapshotError):
        mc.validate_snapshot(_snapshot(manual=manual))


def test_item_without_source_url_is_rejected():
    item = _item()
    item.pop("source_url")
    with pytest.raises(MacroSnapshotError):
        mc.validate_snapshot(_snapshot(items=[item]))


def test_item_with_placeholder_value_is_rejected():
    with pytest.raises(MacroSnapshotError):
        mc.validate_snapshot(_snapshot(items=[_item(value="")]))


def test_unknown_skip_reason_is_rejected():
    with pytest.raises(MacroSnapshotError):
        mc.validate_snapshot(
            _snapshot(skipped=[{"key": "move_in_12m", "reason": "몰라"}]))


def test_duplicate_key_is_rejected():
    with pytest.raises(MacroSnapshotError):
        mc.validate_snapshot(_snapshot(items=[_item(), _item()]))


def test_snapshot_json_roundtrip(tmp_path):
    snapshot = _snapshot(items=[_item(), _item("jeonse_yoy", "+3.8%")])
    _write(tmp_path, snapshot)
    loaded = load_snapshot("2026-10", root=tmp_path)
    assert loaded == snapshot


def test_filename_as_of_mismatch_is_rejected(tmp_path):
    path = _write(tmp_path, _snapshot(as_of="2026-10"))
    path.write_text(json.dumps(_snapshot(as_of="2026-11")), encoding="utf-8")
    with pytest.raises(MacroSnapshotError):
        load_snapshot("2026-10", root=tmp_path)


# ---------------------------------------------------------------------------
# 7. 구조 가드 (네트워크·스펙 문서 정합)
# ---------------------------------------------------------------------------

def test_builder_does_not_touch_the_network():
    source = Path(mc.__file__).read_text(encoding="utf-8")
    for module in ("requests", "urllib", "httpx", "socket", "aiohttp"):
        assert f"import {module}" not in source
        assert f"from {module}" not in source


def test_spec_priority_matches_snapshot_order():
    """스펙(YAML)의 우선순위와 스냅샷 items 순서가 어긋나면 자르는 순서가 뒤집힌다."""
    spec = SPEC_PATH.read_text(encoding="utf-8")
    priority_block = spec.split("priority:", 1)[1].split("footer:", 1)[0]
    priority = re.findall(r"^\s+-\s+([a-z0-9_]+)", priority_block, flags=re.M)
    snapshot_keys = [item["key"] for item in load_snapshot("2026-11")["items"]]
    manual_keys = [entry["key"] for entry in load_snapshot("2026-11")["manual"]]
    # 스냅샷 순서는 우선순위 목록의 **부분수열**이어야 한다(확인 못 한 항목은 빠진다).
    position = {key: index for index, key in enumerate(priority)}
    ordered = [position[key] for key in [*snapshot_keys, *manual_keys]]
    assert ordered == sorted(ordered), f"우선순위 위반: {ordered}"
    assert manual_keys[-1] == priority[-1]


def test_spec_declares_unverified_series():
    spec = SPEC_PATH.read_text(encoding="utf-8")
    for key in ("apt_price_yoy_capital", "move_in_12m"):
        assert key in spec
    assert spec.count("status: unverified") >= 2

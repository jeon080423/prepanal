"""청소년 모드 기본 보정 모드 `SA` (이슈 #62) — 판정부 단위 테스트.

v8(SA 2단계) 300명 비교에서 v8이 가장 좋은 조로 확정돼(#56), `?ypv=` 없이
청소년 모드로 들어가면 기준선(off)이 아니라 SA가 기본으로 잡힌다.
명시적 `?ypv=` 오버라이드와 성인 모드 경로는 그대로여야 한다.

v8 복원 가드도 여기서 함께 잡는다 — `core/youth_prompt.py`·`config.py`의
SA 라벨·조립이 v8(`8be93fe`) 상태로 돌아갔는지 확인한다(테스트 본문은
`tests/test_youth_prompt.py`가 v8 그대로라 이 파일에서 따로 잡는다).
"""

import pytest

from config import YOUTH_PROMPT_VARIANT_YOUTH_DEFAULT, YOUTH_PROMPT_VARIANTS
from core.youth_prompt import (YOUTH_PROMPT_BLOCKS,
                               YOUTH_PROMPT_SCENE_USE, is_scene_variant,
                               youth_prompt_block)


# ---------------------------------------------------------------------------
# 1) 판정부 — `?ypv=` 없는 청소년 모드는 SA, 성인 모드는 off
# ---------------------------------------------------------------------------
def test_youth_without_param_defaults_to_sa():
    from app import _resolve_variant_value

    assert _resolve_variant_value(None, "youth") == ("SA", "", True)
    # 빈 문자열(?ypv=)도 파라미터 없음으로 본다.
    assert _resolve_variant_value("", "youth") == ("SA", "", True)
    assert _resolve_variant_value("   ", "youth") == ("SA", "", True)


def test_adult_without_param_stays_off():
    from app import _resolve_variant_value

    assert _resolve_variant_value(None, "adult") == ("off", "", False)
    assert _resolve_variant_value("", "adult") == ("off", "", False)


@pytest.mark.parametrize("raw,expected", [
    ("off", "off"),
    ("A", "A"),
    ("B", "B"),
    ("C", "C"),
    ("SA", "SA"),
    ("S", "S"),
    ("sa", "SA"),          # 대소문자 무시(정규화 유지)
])
def test_explicit_param_overrides_youth_default(raw, expected):
    from app import _resolve_variant_value

    variant, warning, defaulted = _resolve_variant_value(raw, "youth")
    assert variant == expected
    assert warning == ""
    assert defaulted is False


def test_explicit_sa_in_adult_mode_is_ignored_with_warning():
    from app import _resolve_variant_value

    variant, warning, defaulted = _resolve_variant_value("SA", "adult")
    assert variant == "off"
    assert warning and "청소년 모드에서만" in warning
    assert defaulted is False


def test_unknown_value_falls_back_to_off_with_warning():
    from app import _resolve_variant_value

    variant, warning, defaulted = _resolve_variant_value("ZZ", "youth")
    assert variant == "off"
    assert warning and "알 수 없어" in warning
    assert defaulted is False


def test_resolve_wrapper_reads_query_params(monkeypatch):
    import app

    monkeypatch.setattr(app.st, "query_params", {}, raising=False)
    assert app.resolve_youth_prompt_variant("youth") == ("SA", "", True)
    assert app.resolve_youth_prompt_variant("adult")[0] == "off"

    monkeypatch.setattr(app.st, "query_params", {"ypv": "off"}, raising=False)
    assert app.resolve_youth_prompt_variant("youth") == ("off", "", False)

    monkeypatch.setattr(app.st, "query_params", {"ypv": "A"}, raising=False)
    assert app.resolve_youth_prompt_variant("youth") == ("A", "", False)


# ---------------------------------------------------------------------------
# 2) 기본값 상수·라벨
# ---------------------------------------------------------------------------
def test_youth_default_constant_is_sa_and_registered():
    assert YOUTH_PROMPT_VARIANT_YOUTH_DEFAULT == "SA"
    assert YOUTH_PROMPT_VARIANT_YOUTH_DEFAULT in YOUTH_PROMPT_VARIANTS


def test_sa_label_is_v8_label():
    # 4단계 캡션·5단계 메타가 읽는 라벨 — v8(#56) 표기로 복원됐다.
    assert YOUTH_PROMPT_VARIANTS["SA"] == (
        "A + 학년별 장면(v8)·마찰 10% 보정 2단계")


# ---------------------------------------------------------------------------
# 3) v8 복원 가드 — v11·v12가 더한 2단계 가정 블록이 없다
# ---------------------------------------------------------------------------
def test_scene_use_home_block_is_gone():
    import core.youth_prompt as yp

    assert not hasattr(yp, "YOUTH_PROMPT_SCENE_USE_HOME")
    sa = YOUTH_PROMPT_BLOCKS["SA"]
    # v8 조립: A 조 + 장면 근거 블록만(v11·v12처럼 뒤에 붙는 블록이 없다).
    assert sa == f"{youth_prompt_block('A')}\n\n{YOUTH_PROMPT_SCENE_USE}"
    assert "가정의 인정 경험" not in sa


def test_default_sa_uses_scene_two_stage():
    # 기본값 SA는 장면 생성 2단계 조다 — 1단계 호출·'장면' 열이 켜진다.
    assert is_scene_variant(YOUTH_PROMPT_VARIANT_YOUTH_DEFAULT)


def test_youth_prompt_for_default_matches_sa_block():
    assert youth_prompt_block(YOUTH_PROMPT_VARIANT_YOUTH_DEFAULT) == (
        YOUTH_PROMPT_BLOCKS["SA"])


# ---------------------------------------------------------------------------
# 4) 표준 경로 문구 (이슈 #95) — 기본값일 때 실험 용어를 노출하지 않는다
# ---------------------------------------------------------------------------
def test_standard_label_is_defined_and_distinct():
    from config import YOUTH_PROMPT_STANDARD_LABEL

    assert YOUTH_PROMPT_STANDARD_LABEL.strip()
    # 실험 조 라벨(기술 이름)과 섞이지 않는다.
    assert YOUTH_PROMPT_STANDARD_LABEL != YOUTH_PROMPT_VARIANTS["SA"]
    assert "A/B" not in YOUTH_PROMPT_STANDARD_LABEL


def test_step4_caption_uses_standard_label_for_default():
    """기본값이면 '청소년 표준 보정', 명시 조면 '실험 — A/B 실행 전용'."""
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "app.py").read_text(
        encoding="utf-8")
    assert "YOUTH_PROMPT_STANDARD_LABEL" in src
    assert "청소년 표준 보정: " in src
    assert "(실험 — A/B 실행 전용)" in src

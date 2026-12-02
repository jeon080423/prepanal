"""상단 메뉴의 랜딩 섹션 링크 (#86).

대표성 페이지에서 '기능·요금제·문의'를 누르면 랜딩의 그 구역으로 가야 한다.
랜딩 안에서는 문서 내 앵커(`#pp-how`)로 바로 스크롤되고(실측 확인),
대표성 페이지에서는 앵커 대상이 없어 `?section=`으로 랜딩을 다시 띄운 뒤
본문이 그려진 다음 스크롤한다. 여기서 고정하는 계약:

    ① 랜딩 → `#섹션id`, 대표성 → `?section=섹션id`
    ② 아는 구역 3개만 인정하고, 모르는 값·빈 값은 무시한다(랜딩이 엉뚱하게 열리지 않게)
    ③ 두 페이지 제목이 메뉴명 '대표성'과 같다
"""

from pathlib import Path

import pytest

from app import (LANDING_SECTIONS, _nav_section_href, _resolve_landing_section)

APP_PATH = Path(__file__).resolve().parents[1] / "app.py"


def test_sections_are_the_three_nav_items():
    assert LANDING_SECTIONS == ("pp-how", "pp-pricing", "pp-contact")


@pytest.mark.parametrize("section", ["pp-how", "pp-pricing", "pp-contact"])
def test_landing_uses_in_page_anchor(section):
    assert _nav_section_href(section, on_product=False) == f"#{section}"


@pytest.mark.parametrize("section", ["pp-how", "pp-pricing", "pp-contact"])
def test_product_page_uses_section_param(section):
    assert _nav_section_href(section, on_product=True) == f"?section={section}"


def test_resolve_accepts_known_sections():
    assert _resolve_landing_section("pp-how") == "pp-how"
    assert _resolve_landing_section(" pp-pricing ") == "pp-pricing"
    assert _resolve_landing_section(["pp-contact"]) == "pp-contact"
    assert _resolve_landing_section(["pp-how", "pp-pricing"]) == "pp-how"


@pytest.mark.parametrize("raw", [None, "", "   ", "pp-faq", "#pp-how", ["pp-faq"]])
def test_resolve_ignores_unknown_or_empty(raw):
    assert _resolve_landing_section(raw) is None


def test_section_ids_exist_in_landing():
    """스크롤 대상 id가 실제로 랜딩 본문에 그려져야 한다."""
    src = APP_PATH.read_text(encoding="utf-8")
    for section in LANDING_SECTIONS:
        assert f'id="{section}"' in src


def test_page_titles_follow_menu_name():
    """상세 페이지 제목·뒤로 버튼이 메뉴명 '대표성'과 같다 (#86)."""
    src = APP_PATH.read_text(encoding="utf-8")
    assert '"대표성</div>"' in src
    assert "PrePanel 모델 대표성</div>" not in src
    assert '"← 대표성"' in src
    assert '"← 모델 대표성"' not in src


def test_product_nav_links_carry_binding_marker():
    """대표성 페이지 앵커는 클릭 바인딩 표식(data-pp-section)을 달고,
    페이지 끝에서 바인딩 컴포넌트가 호출된다 (#86 후속)."""
    src = APP_PATH.read_text(encoding="utf-8")
    assert 'data-pp-section="{section}"' in src
    assert "_bind_landing_section_links()" in src
    # 바인딩 호출은 대표성 페이지 함수 안에 있어야 한다.
    product_body = src.split("def _render_product_page():", 1)[1]
    assert "_bind_landing_section_links()" in product_body.split(
        "def _render_benchmark_page(", 1)[0]

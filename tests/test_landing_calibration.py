"""랜딩·대표성 페이지의 캘리브레이션 기록 — 최신 회차와 두 페이지 일치 (이슈 #84).

배경: 같은 표가 `_render_landing`과 `_render_product_page`에 복사돼 있어
5차에서 멈춘 채로 남았다. 표를 한 곳으로 모으지는 않고(페이지별 문맥 문구가
다르다), 대신 **최신 회차 행과 표의 의미 설명이 두 페이지에 모두 있는지**를
테스트로 고정한다. 수치를 더한 회차가 한쪽에만 들어가면 여기서 걸린다.

수치는 저장소 밖 검증 기록(`work/gallup-benchmark-2026-11-28/`)의 회차별
run-log에서 옮긴 값이다. 검증을 더 돌려 표를 갱신할 때 이 목록도 함께 고친다.
"""

from pathlib import Path

APP_PATH = Path(__file__).resolve().parents[1] / "app.py"

# 두 페이지(랜딩·대표성)에 모두 있어야 하는 최신 회차 행.
LATEST_ROWS = (
    "| 2026-11-27 조사 10차 · 300명 | 3.18%p | 2.8%p | 5/5 | 3/3 PASS |",
    "| 2026-11-27 조사 10차 · 1,000명 | 3.59%p | 5.6%p | 5/5 | MAE 미달 (0.19%p) |",
    "| 2026-11-27 조사 11차 · 300명 | 3.34%p | 5.5%p | 4/5 | 3/3 PASS |",
    "| 2026-11-27 조사 11차 · 1,000명 | 2.19%p | 3.4%p | 5/5 | 3/3 PASS (최고) |",
    "| 2026-11-27 조사 12차 · 300명 | 2.97%p | 6.8%p | 4/5 | 3/3 PASS |",
    "| 2026-11-27 조사 13차 · 300명 | 2.70%p | 4.5%p | 4/5 | 3/3 PASS (300명 최고) |",
    "| 2026-11-27 조사 14차 · 300명 | 3.19%p | 10.0%p | 5/5 | 3/3 PASS |",
    "| 2026-11-27 조사 14차 · 1,000명 | 2.34%p | 3.7%p | 5/5 | 3/3 PASS (685호 최고) |",
    "| 2026-10-30 조사 비정치 · 11차 300명 | 4.78%p | — | 4/5 | 참고 (판정선 없음) |",
    "| 2026-10-30 조사 비정치 · 12차 300명 | 5.44%p | — | 4/5 | 참고 (판정선 없음) |",
    "| 2026-10-30 조사 비정치 · 13차 300명 | 3.42%p | — | 4/5 | 3/5 PASS (선언 5개 기준) · Q2 0.3%p·Q4 미달 |",
)


def _source() -> str:
    return APP_PATH.read_text(encoding="utf-8")


def test_latest_rounds_are_on_both_pages():
    src = _source()
    for row in LATEST_ROWS:
        assert src.count(row) == 2, row


def test_failed_rounds_are_kept():
    """통과한 수치만 보여주지 않는다 — 미달 회차도 표에 남는다."""
    src = _source()
    for row in ("| 2026-11-27 조사 8차 재실행 | 3.41%p | 4.5%p | 4/5 | MAE 미달 (0.01%p) |",
                "| 2026-11-27 조사 9차 | 4.68%p | 4.2%p | 5/5 | MAE 미달 |"):
        assert src.count(row) == 2, row


def test_nonpolitical_table_note_is_explained():
    """비정치 회차의 Q2 TVD '—'와 판정선 없음이 두 페이지에서 설명된다."""
    src = _source()
    assert src.count("비정치 조사(2026-10-30)는 Q2가 정당 지지도가") == 2


def test_stale_five_round_claim_is_gone():
    """5차 이후 표 추출 문제가 남아 있다는 옛 문구는 7차에서 해소돼 지웠다."""
    src = _source()
    assert "5차 이후에도 정당 지지도 방향이 뒤집히는 표 추출 문제" not in src
    assert "5차에서는 Q2가 정치 블록 표를 그대로 따릅니다" not in src


def test_methodology_note_mentions_downgrade_guard():
    from config import METHODOLOGY_NOTE

    assert "하향 보정 금지 안전장치" in METHODOLOGY_NOTE
    assert "추출 목표를 유지" in METHODOLOGY_NOTE


def test_methodology_note_mentions_macro_context():
    """13차 거시·주택시장 지표 참고도 방법론 안내에 고지된다."""
    from config import METHODOLOGY_NOTE

    assert "거시·주택시장 지표" in METHODOLOGY_NOTE
    assert "특정 보기를 고르라는 지시가 아니" in METHODOLOGY_NOTE
    assert "청소년 모드에는 적용하지" in METHODOLOGY_NOTE


def test_nonpolitical_13th_round_keeps_its_declared_verdict():
    """13차 비정치 회차는 판정선을 선언했으므로 미달 2건이 표에 남는다."""
    src = _source()
    assert src.count("3/5 PASS (선언 5개 기준) · Q2 0.3%p·Q4 미달") == 2
    assert src.count("13차는 측정 전에 판정선") == 2


def test_14th_1000_round_is_the_685_outlier_record():
    """14차 685호 1,000명(2.34%p)은 685호 최고이지 역대 최고가 아니다.

    역대 최저는 11차 684호 1,000명 2.19%p이므로 그 행의 `(최고)` 표기는 남는다.
    """
    src = _source()
    assert src.count("| 3/3 PASS (685호 최고) |") == 2
    assert src.count("| 2026-11-27 조사 11차 · 1,000명 | 2.19%p | 3.4%p | 5/5 | 3/3 PASS (최고) |") == 2


def test_14th_round_narrative_is_on_both_pages():
    """14차 1,000명 결과와 남은 한계(Q4 부동산 정책 '잘 모르겠다' 과소)가 두 페이지 모두에 적힌다."""
    src = _source()
    assert src.count("1,000명 기준 685호 최저") == 2
    assert src.count("Q4 부동산 정책") == 2
    assert src.count("3.19%p") >= 2 and src.count("2.34%p") >= 2

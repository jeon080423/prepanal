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
    "| 2026-11-27 조사 15차 · 300명 | 3.51%p | 11.7%p | 4/5 | 3/3 PASS (Q4 17.3) |",
    "| 2026-10-30 조사 비정치 · 11차 300명 | 4.78%p | — | 4/5 | 참고 (판정선 없음) |",
    "| 2026-10-30 조사 비정치 · 12차 300명 | 5.44%p | — | 4/5 | 참고 (판정선 없음) |",
    "| 2026-10-30 조사 비정치 · 13차 300명 | 3.42%p | — | 4/5 | 3/5 PASS (선언 5개 기준) · Q2 0.3%p·Q4 미달 |",
    "| 2026-10-30 조사 비정치 · 15차 300명 | 2.77%p | — | 4/5 | 5/5 PASS (Q1 51.7 · Q2 57.3) |",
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


# 청소년 모드 표 — 장면 2단계(v8) 표준 확정 이후 회차 (2026-12-05 추가).
YOUTH_ROWS = (
    "| 1차 300명 | 9.2%p | 18.8%p | 4/5 | MAE·TVD 미달 (중앙값 압착) |",
    "| A/B A안 60명 | 7.0%p | — | — | A안 선택 (최상위 질량 31.7%) |",
    "| A300 300명 | 6.5%p | 13.3%p | 4/5 | MAE·TVD 미달 |",
    "| 3.8-flash 60명 | 9.2%p | 19.1%p | 4/5 | MAE·TVD 미달 |",
    "| 장면 2단계(v12) 300명 | 5.05%p | 10.5%p | 5/5 | 탈락 (MAE·안전선·질서선) |",
    "| 장면 2단계(v8) 300명 | 4.23%p | 8.78%p | 5/5 | 탈락 (MAE 0.23%p·효과선 경계) |",
    "| 장면 2단계(v8) 1,000명 | 4.21%p | 8.73%p | 5/5 | 탈락 (MAE 0.21%p·효과선·질서선 2/3) |",
    "| 2026 청소년건강행태 300명 | 5.06%p | — | — | 참고 (별도 조사 5문항 · 4%p 내 2/5) |",
)


def test_youth_rounds_are_on_both_pages():
    """청소년 표도 최신 회차(v12·v8 300/1,000명)와 타 조사 대조까지 두 페이지에 같이 있다."""
    src = _source()
    for row in YOUTH_ROWS:
        assert src.count(row) == 2, row


def test_youth_standard_variant_is_named():
    """v8이 파라미터 없이 잡히는 표준 조(?ypv=SA)임이 두 페이지에 적힌다."""
    src = _source()
    assert src.count("표준 조는 장면 생성 2단계(v8·`?ypv=SA`, 파라미터 없이 기본)입니다.") == 2
    assert src.count("청소년건강행태조사 5문항으로 다른 조사·문항 유형에도 대조") == 2


def test_youth_verdict_is_not_dressed_up():
    """v8이 4%p 선에 0.21~0.23%p 못 미쳐 공식 판정은 탈락임을 숨기지 않는다."""
    src = _source()
    assert src.count("0.21%p 못 미쳐") == 1
    assert src.count("0.21~0.23%p 못 미치고") == 1
    assert src.count("공식 판정은 탈락입니다(1순위 5/5·평균 TVD 8.73%p는 통과)") == 1
    assert src.count("공식 판정은 여전히 탈락입니다") == 1
    assert src.count("평균 MAE 5.06%p") == 1
    assert src.count("5.06%p") >= 2


def test_stale_youth_median_compression_verdict_is_gone():
    """장면 2단계 이전에 쓰던 '아직 미달·다음 지렛대는 장면 생성 2단계' 문구는 지웠다."""
    src = _source()
    assert "청소년은 아직 미달입니다" not in src
    assert "다음 지렛대는 장면 생성 2단계입니다" not in src


def test_real_survey_case_is_on_both_pages():
    """대형 실전 사례(서울대공원 33문항 60명)가 두 페이지에 같은 수치로 적힌다."""
    src = _source()
    assert src.count("2026-12-06 서울대공원 만족도 조사 33문항") == 2
    assert src.count("12배치 모두 재시도 0회·미매칭 질량 0.000·유효 응답 100%") == 2
    assert src.count("Q31 '있음' 88.3%·Q39 '동의함' 85.0%") == 2


def test_tilde_pair_is_escaped_so_paragraph_is_not_struck_out():
    """'30~50%'와 '4~5%p'가 한 문단에 있으면 '~~' 취소선으로 파싱돼 문단이 그어진다.

    라이브 대표성 페이지에서 실제로 문단 절반이 취소선으로 렌더링됐다(2026-12-06 확인).
    '~' 앞에 백슬래시를 넣어 쌍을 끊는다 — 화면에는 '~' 그대로 나온다.
    """
    src = _source()
    assert "30~50%에 머물러" not in src
    assert "4~5%p 적습니다" not in src
    assert src.count("30\\\\~50%에 머물러") == 1
    # 15차에 Q4 문장을 바꾸면서 '4~~5%p' 문단은 사라졌다 — 다시 들어오면 걸린다.
    assert src.count("4\\\\~5%p") == 0

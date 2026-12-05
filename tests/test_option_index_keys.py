"""번호 접두가 붙은 보기 키 매칭 (2026-12-05 서울대공원 Q26).

프롬프트는 보기를 `1) 매우 불만족 / 2) 0 / …` 번호 목록으로 보여 준다.
모델이 그 번호를 키에 붙여 돌려주면(`"1) 매우 불만족"`), 숫자 보기("0"~"9")와
부분일치가 두 개 이상 걸려 **모호**해지고 전 질량이 미매칭이 된다.
33문항 서울대공원 생성이 `문항 Q26의 미매칭 질량 합이 1.000`으로 멈춘 원인이다.

계약: 번호 접두(`1) `, `1. `, `1: `)를 떼고 매칭한다. 번호 뒤에 내용이
남지 않으면(`"2)"`) 원래 키를 그대로 쓴다.
"""

from core.question_types import (_strip_option_index, get_question_type)

Q26 = {
    "id": "Q26",
    "text": "전반적으로 얼마나 만족하십니까?",
    "type": "likert",
    "options": ["매우 불만족", "0", "1", "2", "3", "4", "5", "6", "7",
                "8", "9", "매우 만족"],
}


def _q26_probs(raw):
    return get_question_type("likert").probs_from_elicited(Q26, raw)


def test_numbered_option_keys_match_exactly():
    raw = {
        "1) 매우 불만족": 0.05, "2) 0": 0.05, "3) 1": 0.05, "4) 2": 0.05,
        "5) 3": 0.05, "6) 4": 0.05, "7) 5": 0.20, "8) 6": 0.10,
        "9) 7": 0.10, "10) 8": 0.10, "11) 9": 0.10, "12) 매우 만족": 0.10,
    }
    probs, unmatched = _q26_probs(raw)

    assert sum(unmatched.values()) == 0.0
    assert probs["5"] == 0.20
    assert probs["8"] == 0.10          # "10) 8"이 "10"이 아니라 "8"로 간다
    assert probs["매우 만족"] == 0.10
    assert abs(sum(probs.values()) - 1.0) < 1e-9


def test_other_index_forms_work():
    probs, unmatched = _q26_probs({"1. 매우 불만족": 0.4, "12: 매우 만족": 0.6})
    assert sum(unmatched.values()) == 0.0
    assert probs["매우 불만족"] == 0.4 and probs["매우 만족"] == 0.6


def test_plain_option_keys_still_match():
    probs, unmatched = _q26_probs({"매우 불만족": 0.3, "7": 0.7})
    assert sum(unmatched.values()) == 0.0
    assert probs["7"] == 0.7


def test_strip_keeps_key_when_nothing_follows():
    assert _strip_option_index("2)") == "2)"
    assert _strip_option_index("2") == "2"
    assert _strip_option_index("매우 만족") == "매우 만족"
    assert _strip_option_index("3) 2") == "2"

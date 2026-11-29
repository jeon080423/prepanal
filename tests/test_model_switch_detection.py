"""모델 전환 판정 — 키 전환 오탐 경고 회귀 테스트 (이슈 #14).

4차 검증에서 확인된 결함: 폴백이 없던 실행에도
`요청 모델 gemini-3.5-flash-lite 대신 gemini-3.5-flash-lite(으)로 생성했습니다`
경고가 떴다. 원인은 app.py가 `used_model != current_model()`로 비교한 것.
`providers.GeminiProvider.generate()`는 성공 시 `last_used_model`에
`" (키 n/7)"` 접미사를 붙이므로, 같은 모델이 다른 문자열이 되어 전환으로
오판됐다(키 라운드로빈은 매 호출 정상 동작).

이 파일은 두 가지를 고정한다.
1) `normalize_model_id()`가 실행 상태 접미사만 떼고 모델 ID는 그대로 둔다.
2) `model_switched()`가 "키만 바뀐 같은 모델"을 전환으로 보지 않는다.

실제 API 호출 없음 — urlopen은 mock이고 키는 가짜다.
실행: python3 -m pytest tests/test_model_switch_detection.py -v
"""

import io
import json

import pytest

from config import PROVIDER_SPECS
from core.diagnostics import model_switched, normalize_model_id
from core.providers import GeminiProvider


# ---------------------------------------------------------------------------
# 1. normalize_model_id — 접미사 제거
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("raw, expected", [
    ("gemini-3.5-flash-lite (키 2/7)", "gemini-3.5-flash-lite"),
    ("gemini-3.5-flash-lite (키 10/12)", "gemini-3.5-flash-lite"),
    ("gemini-3.5-flash-lite (키  2 / 7)", "gemini-3.5-flash-lite"),
    ("gemini-3.5-flash-lite(키 2/7)", "gemini-3.5-flash-lite"),
    ("  gemini-3.5-flash-lite (키 2/7)  ", "gemini-3.5-flash-lite"),
    ("gemini-3.8-flash [자동 전환]", "gemini-3.8-flash"),
    ("gemini-3.8-flash (키 1/7) [자동 전환]", "gemini-3.8-flash"),
    ("gemini-3.8-flash [자동 전환] (키 3/7)", "gemini-3.8-flash"),
    ("gemma-3-12b-it", "gemma-3-12b-it"),
    ("models/gemini-3.5-flash-lite", "models/gemini-3.5-flash-lite"),
    ("", ""),
    (None, ""),
])
def test_normalize_model_id_strips_only_status_suffix(raw, expected):
    assert normalize_model_id(raw) == expected


def test_normalize_keeps_model_id_case_and_prefix():
    """모델 ID 자체는 변형하지 않는다 — 접미사만 뗀다."""
    assert normalize_model_id("GEMMA-3-12B-IT (키 1/7)") == "GEMMA-3-12B-IT"
    assert normalize_model_id("google/gemma-4-31b-it [자동 전환]") == (
        "google/gemma-4-31b-it")


def test_normalize_is_idempotent():
    once = normalize_model_id("gemini-3.8-flash (키 1/7) [자동 전환]")
    assert normalize_model_id(once) == once


# ---------------------------------------------------------------------------
# 2. model_switched — 같은 모델·다른 키는 전환이 아니다
# ---------------------------------------------------------------------------
def test_same_model_with_key_suffix_is_not_a_switch():
    assert model_switched("gemini-3.5-flash-lite",
                          "gemini-3.5-flash-lite (키 2/7)") is False


def test_same_model_without_suffix_is_not_a_switch():
    assert model_switched("gemini-3.5-flash-lite",
                          "gemini-3.5-flash-lite") is False


def test_model_id_case_difference_is_not_a_switch():
    assert model_switched("gemini-3.5-flash-lite",
                          "Gemini-3.5-Flash-Lite (키 1/7)") is False


@pytest.mark.parametrize("requested, used", [
    ("gemma-3-12b-it", "gemini-3.5-flash-lite (키 2/7)"),   # 404 모델 폴백
    ("gemini-3.5-flash-lite", "gemini-3.8-flash (키 1/7)"),  # 모델 폴백
    ("gemini-3.5-flash-lite",
     "Groq (openai/gpt-oss-120b (키 1/7)) [자동 전환]"),      # provider 폴백
])
def test_different_model_is_a_switch(requested, used):
    assert model_switched(requested, used) is True


@pytest.mark.parametrize("requested, used", [
    ("gemini-3.5-flash-lite", ""),
    ("", "gemini-3.5-flash-lite"),
    ("", ""),
    (None, None),
    ("gemini-3.5-flash-lite", None),
])
def test_missing_value_is_not_judged(requested, used):
    """값이 없을 때 경고를 띄우면 구버전 프로젝트·CLI 경로에서 오탐이 된다."""
    assert model_switched(requested, used) is False


# ---------------------------------------------------------------------------
# 3. 실제 provider가 붙이는 접미사와의 정합
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "model_id", [m["id"] for m in PROVIDER_SPECS["gemini"]["models"]])
def test_every_listed_gemini_model_is_not_switched_by_key_suffix(model_id):
    assert model_switched(model_id, f"{model_id} (키 3/7)") is False


class _FakeResp:
    def __init__(self, text='{"a": 1}'):
        self._body = json.dumps({
            "candidates": [{"content": {"parts": [{"text": text}]},
                            "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 1},
        }).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_provider_key_rotation_suffix_is_not_read_as_switch(monkeypatch):
    """키가 2개 이상이면 provider가 ' (키 i/n)'을 붙인다 — 그래도 전환 아님."""
    prov = GeminiProvider(
        provider_id="gemini-test", label="Gemini(test)",
        default_model="gemini-3.5-flash-lite",
        fallback_model="gemini-3.8-flash", cli="",
        secret_name="GEMINI_API_KEY",
        models=[{"id": "gemini-3.5-flash-lite"},
                {"id": "gemini-3.8-flash"}],
    )
    prov._effective_keys = lambda: ["fake-key-1", "fake-key-2"]

    def fake_urlopen(req, timeout=None):
        return _FakeResp()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    out = prov.generate("PROMPT", "gemini-3.5-flash-lite")
    assert out == '{"a": 1}'
    assert prov.last_used_model.startswith("gemini-3.5-flash-lite (키 ")
    # 경고 게이트: 같은 모델·다른 키 → 전환 아님
    assert model_switched("gemini-3.5-flash-lite", prov.last_used_model) is False


def test_provider_model_fallback_is_read_as_switch(monkeypatch):
    """요청 모델이 재시도 불가가 아닌 오류로 실패해 다른 모델로 가면 전환이다."""
    prov = GeminiProvider(
        provider_id="gemini-test", label="Gemini(test)",
        default_model="gemini-3.5-flash-lite",
        fallback_model="gemini-3.8-flash", cli="",
        secret_name="GEMINI_API_KEY",
        models=[{"id": "gemini-3.5-flash-lite"},
                {"id": "gemini-3.8-flash"}],
    )
    prov._effective_keys = lambda: ["fake-key-1"]

    def fake_urlopen(req, timeout=None):
        body = json.loads(req.data.decode("utf-8"))
        # 모델 URL에 따라: 요청 모델은 404, 폴백 모델은 성공
        if "gemini-3.5-flash-lite" in req.full_url:
            import urllib.error
            payload = json.dumps({"error": {
                "code": 404, "status": "NOT_FOUND",
                "message": "models/gemini-3.5-flash-lite is not found"}})
            raise urllib.error.HTTPError(
                req.full_url, 404, "Not Found", {},
                io.BytesIO(payload.encode("utf-8")))
        return _FakeResp()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    prov.generate("PROMPT", "gemini-3.5-flash-lite")
    assert prov.last_used_model == "gemini-3.8-flash"
    assert model_switched("gemini-3.5-flash-lite", prov.last_used_model) is True

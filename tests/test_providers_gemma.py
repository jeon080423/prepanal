"""Gemma 3 12B(gemma-3-12b-it) 연동 검증 테스트 (이슈 #6).

핵심 명제: 모델 목록에 Gemma를 넣어도, 호출 본문이 Gemma 역량에 맞지 않으면
첫 호출이 400으로 죽는다. 그래서 (1) gemma-* 요청에는 thinkingConfig를 싣지
않고, (2) 시스템 지시는 첫 user 턴에 병합하며, (3) 그래도 역량 400이 나면
다음 모델로 폴백해 실행이 끊기지 않아야 한다.

실제 API 호출 없음 — urllib.request.urlopen을 mock하고, API 키는 전부 가짜다.
실행: python3 -m pytest tests/test_providers_gemma.py -v
"""

import io
import json
import urllib.error

import pytest

from config import PROVIDER_SPECS
from core.providers import (
    GeminiProvider,
    _is_retryable_error,
    get_provider,
)


FAKE_KEYS = ["fake-key-1"]


def make_gemini(models=None):
    """REST 경로를 타는 GeminiProvider (cli 없음 → CLI 분기 우회)."""
    p = GeminiProvider(
        provider_id="gemini-test",
        label="Gemini(test)",
        default_model="gemini-3.5-flash-lite",
        fallback_model="gemini-3.8-flash",
        cli="",
        secret_name="GEMINI_API_KEY",
        models=models or [
            {"id": "gemini-3.5-flash-lite"},
            {"id": "gemini-3.6-flash"},
            {"id": "gemini-3.8-flash"},
            {"id": "gemma-3-12b-it"},
        ],
    )
    p._effective_keys = lambda: list(FAKE_KEYS)
    return p


class FakeResp:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def ok_payload(text='{"a": 1}', finish="STOP"):
    return {
        "candidates": [
            {"content": {"parts": [{"text": text}]}, "finishReason": finish}
        ],
        "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 20},
    }


def http_400(message):
    body = json.dumps({
        "error": {"code": 400, "message": message, "status": "INVALID_ARGUMENT"}
    }).encode("utf-8")
    return urllib.error.HTTPError(
        "https://example.invalid", 400, "Bad Request", {}, io.BytesIO(body))


# ---------------------------------------------------------------------------
# 1. _is_gemma 판별
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("model", [
    "gemma-3-12b-it",
    "gemma-3-27b-it",
    "gemma-3n-e4b-it",
    "google/gemma-4-31b-it",
    "models/gemma-3-12b-it",
    "GEMMA-3-12B-IT",
    "  gemma-3-12b-it  ",
])
def test_is_gemma_true(model):
    assert GeminiProvider._is_gemma(model) is True


@pytest.mark.parametrize("model", [
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
    "gemini-3.1-flash-lite",
    "gemini-4-hydrogen",
    "",
])
def test_is_gemma_false(model):
    assert GeminiProvider._is_gemma(model) is False


# ---------------------------------------------------------------------------
# 2. 요청 본문: Gemma는 thinking 제외 / Gemini 3.x는 유지
# ---------------------------------------------------------------------------
def test_gemma_body_has_no_thinking_config():
    body = make_gemini()._build_body("PROMPT", "gemma-3-12b-it", 0.7)

    gen = body["generationConfig"]
    assert "thinkingConfig" not in gen
    assert gen["temperature"] == 0.7
    assert gen["maxOutputTokens"] == GeminiProvider.GEMINI_MAX_OUTPUT_TOKENS
    assert body["contents"] == [{"parts": [{"text": "PROMPT"}]}]
    assert "systemInstruction" not in body


def test_gemini_body_keeps_thinking_level_low():
    body = make_gemini()._build_body("PROMPT", "gemini-3.5-flash-lite", 0.3)

    gen = body["generationConfig"]
    assert gen["thinkingConfig"] == {"thinkingLevel": "LOW"}
    assert gen["temperature"] == 0.3
    assert body["contents"] == [{"parts": [{"text": "PROMPT"}]}]


def test_gemma_body_merges_system_instruction_into_first_user_turn():
    body = make_gemini()._build_body(
        "PROMPT", "gemma-3-12b-it", 0.7, system_instruction="SYS")

    assert "systemInstruction" not in body
    assert len(body["contents"]) == 1
    text = body["contents"][0]["parts"][0]["text"]
    assert text.startswith("SYS")
    assert text.endswith("PROMPT")
    assert "thinkingConfig" not in body["generationConfig"]


def test_gemini_body_keeps_system_instruction_separate():
    body = make_gemini()._build_body(
        "PROMPT", "gemini-3.5-flash-lite", 0.7, system_instruction="SYS")

    assert body["systemInstruction"] == {"parts": [{"text": "SYS"}]}
    assert body["contents"] == [{"parts": [{"text": "PROMPT"}]}]
    assert body["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "LOW"}


# ---------------------------------------------------------------------------
# 3. 실제 전송 본문 (urlopen mock)
# ---------------------------------------------------------------------------
def test_call_rest_sends_gemma_body_without_thinking(monkeypatch):
    captured = {}

    def fake_urlopen(req, timeout=None):
        captured["url"] = req.full_url
        captured["body"] = json.loads(req.data.decode("utf-8"))
        captured["headers"] = dict(req.headers)
        return FakeResp(ok_payload("gemma-ok"))

    monkeypatch.setattr("core.providers.urllib.request.urlopen", fake_urlopen)

    out = make_gemini()._call_rest(FAKE_KEYS[0], "PROMPT", "gemma-3-12b-it")

    assert out == "gemma-ok"
    assert captured["url"].endswith("/models/gemma-3-12b-it:generateContent")
    assert "thinkingConfig" not in captured["body"]["generationConfig"]
    # 키는 헤더로만 나가고 본문에는 남지 않는다
    assert FAKE_KEYS[0] not in json.dumps(captured["body"])


def test_call_rest_keeps_thinking_for_gemini(monkeypatch):
    captured = {}

    def fake_urlopen(req, timeout=None):
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return FakeResp(ok_payload("gemini-ok"))

    monkeypatch.setattr("core.providers.urllib.request.urlopen", fake_urlopen)

    out = make_gemini()._call_rest(
        FAKE_KEYS[0], "PROMPT", "gemini-3.8-flash")

    assert out == "gemini-ok"
    assert captured["body"]["generationConfig"]["thinkingConfig"] == {
        "thinkingLevel": "LOW"}


# ---------------------------------------------------------------------------
# 4. generate() 경로: Gemma 선택 시 실제 사용 모델 기록
# ---------------------------------------------------------------------------
def test_generate_records_gemma_as_used_model(monkeypatch):
    urls = []

    def fake_urlopen(req, timeout=None):
        urls.append(req.full_url)
        return FakeResp(ok_payload('{"x": 1}'))

    monkeypatch.setattr("core.providers.urllib.request.urlopen", fake_urlopen)

    p = make_gemini()
    out = p.generate("PROMPT", model="gemma-3-12b-it")

    assert out == '{"x": 1}'
    assert p.last_used_model == "gemma-3-12b-it"
    assert len(urls) == 1
    assert "gemma-3-12b-it" in urls[0]


def test_generate_reports_key_suffix_when_multiple_keys(monkeypatch):
    monkeypatch.setattr(
        "core.providers.urllib.request.urlopen",
        lambda req, timeout=None: FakeResp(ok_payload("ok-2")))

    p = make_gemini()
    p._effective_keys = lambda: ["fake-key-1", "fake-key-2"]
    assert p.generate("PROMPT", model="gemma-3-12b-it") == "ok-2"
    assert p.last_used_model == "gemma-3-12b-it (키 1/2)"


# ---------------------------------------------------------------------------
# 5. 역량 400 → 다음 모델 폴백 (실행 중단 방지)
# ---------------------------------------------------------------------------
def test_gemma_capability_400_is_retryable():
    for message in (
        "Developer instruction is not enabled for models/gemma-3-12b-it",
        "Thinking budget is not supported for this model.",
        "Thinking is not supported by this model",
    ):
        assert _is_retryable_error(message.lower()) is True


def test_generate_falls_back_to_next_model_on_gemma_400(monkeypatch):
    seen = []

    def fake_urlopen(req, timeout=None):
        seen.append(req.full_url)
        if "gemma-3-12b-it" in req.full_url:
            raise http_400(
                "Developer instruction is not enabled for models/gemma-3-12b-it")
        return FakeResp(ok_payload("fallback-ok"))

    monkeypatch.setattr("core.providers.urllib.request.urlopen", fake_urlopen)

    p = make_gemini()
    out = p.generate("PROMPT", model="gemma-3-12b-it")

    assert out == "fallback-ok"
    assert len(seen) == 2
    assert "gemma-3-12b-it" in seen[0]
    assert p.last_used_model == "gemini-3.5-flash-lite"
    assert p._last_fallback_used is False  # 같은 키 안에서의 모델 전환


# ---------------------------------------------------------------------------
# 6. config·레지스트리: 404로 확인된 12B는 목록에 없다 (이슈 #14)
#    — 본문 분기(_is_gemma·_build_body)는 27B 검증을 위해 남긴다.
# ---------------------------------------------------------------------------
def test_config_gemini_models_exclude_gemma_3_12b():
    spec = PROVIDER_SPECS["gemini"]
    ids = [m["id"] for m in spec["models"]]

    assert "gemma-3-12b-it" not in ids
    assert not [i for i in ids if i.startswith("gemma")], ids
    assert len(ids) == len(set(ids))  # 중복 없음


def test_config_gemini_default_and_fallback_unchanged():
    spec = PROVIDER_SPECS["gemini"]
    assert spec["default_model"] == "gemini-3.5-flash-lite"
    assert spec["fallback_model"] == "gemini-3.8-flash"


def test_registry_gemini_exposes_no_gemma_and_keeps_order():
    prov = get_provider("gemini")
    ids = [m["id"] for m in prov.models if isinstance(m, dict)]

    assert "gemma-3-12b-it" not in ids
    assert prov.default_model == "gemini-3.5-flash-lite"
    assert ids[0] == "gemini-3.5-flash-lite"
    assert ids[-1] == "gemini-3.8-flash"


def test_candidate_models_put_requested_first_and_keep_others():
    prov = get_provider("gemini")

    cand = prov._candidate_models("gemini-3.6-flash")
    assert cand[0] == "gemini-3.6-flash"
    assert set(cand) == {"gemini-3.5-flash-lite", "gemini-3.6-flash",
                         "gemini-3.8-flash"}

    default_cand = prov._candidate_models(prov.default_model)
    assert default_cand[0] == "gemini-3.5-flash-lite"
    assert "gemma-3-12b-it" not in default_cand


def test_candidate_models_still_accept_unlisted_gemma_request():
    """목록에서 빠져도 요청 문자열은 1순위 후보로 살아남는다(수동 입력·스모크).

    목록 삭제는 '선택지에서 감춤'이지 호출 경로 차단이 아니다 — 27B 스모크는
    목록 추가 전에도 이 경로로 확인할 수 있어야 한다.
    """
    prov = get_provider("gemini")
    cand = prov._candidate_models("gemma-3-27b-it")
    assert cand[0] == "gemma-3-27b-it"
    assert "gemma-3-12b-it" not in cand

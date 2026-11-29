"""Gemma 폴백 사유(429/400/404) 저장·표시 테스트 (4차 릴리스 ③, 이슈 #8).

핵심 명제: 폴백이 일어났을 때 **왜** 폴백했는지(status·code·kind)를 잃지 않고
저장·전달·표시해야 한다. 그래야 다음 Gemma 스모크에서 "할당량 소진(429)"과
"역량 미지원(400)"을 화면만으로 구분해 "Gemma가 200으로 응답하는지"를 판정할
수 있다.

검증 계층:
  1) providers — 구조화 예외(ProviderCallError)·kind 매핑·attempts·fallback_reason
  2) 기존 마커 호환 — _is_retryable_error 동작 불변
  3) services — _read_execution_info 화이트리스트 통과 후 필드 보존(deepcopy)
  4) diagnostics — format_fallback_warning 6종 문구 + format_execution_summary
  5) 하위 호환 — 필드 없는 구버전 기록

실제 API 호출 없음 — urllib.request.urlopen을 mock하고 API 키는 전부 가짜다.
"""

from __future__ import annotations

import io
import json
import os
import sys
import urllib.error

import pytest

import core.providers as providers_mod
from core.diagnostics import format_execution_summary, format_fallback_warning
from core.providers import (
    GeminiProvider,
    ProviderCallError,
    _is_retryable_error,
    fallback_kind,
    get_last_call_info,
)
from core.services import _read_execution_info

FAKE_KEYS = ["fake-key-1", "fake-key-2"]

# 요청 모델은 Gemma, 폴백 후보는 Gemini (실제 스모크와 같은 순서).
MODELS = [{"id": "gemma-3-12b-it"}, {"id": "gemini-3.5-flash-lite"}]


def make_gemini(keys=None):
    """REST 경로를 타는 GeminiProvider (cli 없음 → CLI 분기 우회)."""
    p = GeminiProvider(
        provider_id="gemini-fb-test",
        label="Gemini(test)",
        default_model="gemini-3.5-flash-lite",
        fallback_model="",
        cli="",
        secret_name="GEMINI_API_KEY",
        models=MODELS,
    )
    p._effective_keys = lambda: list(keys if keys is not None else FAKE_KEYS[:1])
    # 실행 정보(LAST_CALL_INFO)는 모듈 진입점(providers.generate)이 남긴다.
    providers_mod.register_provider(p.provider_id, p)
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


def ok_payload(text='{"a": 1}', finish="STOP", candidates_tokens=20):
    return {
        "candidates": [
            {"content": {"parts": [{"text": text}]}, "finishReason": finish}
        ],
        "usageMetadata": {"promptTokenCount": 10,
                          "candidatesTokenCount": candidates_tokens},
    }


def http_error(status, message, google_status=None):
    body = json.dumps({
        "error": {"code": status, "message": message,
                  "status": google_status or "UNKNOWN"}
    }).encode("utf-8")
    return urllib.error.HTTPError(
        "https://example.invalid", status, "err", {}, io.BytesIO(body))


def patch_urlopen(monkeypatch, handler):
    """handler(model, call_no) -> FakeResp | HTTPError | Exception."""
    state = {"n": 0}

    def fake_urlopen(req, timeout=None):
        state["n"] += 1
        model = req.full_url.split("/models/")[-1].split(":generateContent")[0]
        out = handler(model, state["n"])
        if isinstance(out, BaseException):
            raise out
        return out

    monkeypatch.setattr(providers_mod.urllib.request, "urlopen", fake_urlopen)
    return state


def isolate_registry(monkeypatch, *provs):
    """모듈 진입점의 provider-간 폴백이 실제 provider(CLI 포함)로 새지 않게 한다."""
    monkeypatch.setattr(providers_mod, "PROVIDER_REGISTRY",
                        {p.provider_id: p for p in provs})


def reset_last_call_info():
    providers_mod.LAST_CALL_INFO.update({
        "start_key_index": None, "fallback_used": False, "attempts": [],
        "fallback_reason": None, "key_count": 0, "keys_tried": 0,
        "used_model": "",
    })


# ---------------------------------------------------------------------------
# 1. kind 매핑 — 사유 분류표
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("status,code,short,kind", [
    (429, "RESOURCE_EXHAUSTED", "", "quota"),
    (400, "INVALID_ARGUMENT", "Developer instruction is not enabled for models/gemma-3-12b-it", "capability"),
    (400, "INVALID_ARGUMENT", "Thinking budget is not supported for this model", "capability"),
    (400, "INVALID_ARGUMENT", "Invalid JSON payload received", "bad_request"),
    (404, "NOT_FOUND", "models/gemma-9 does not exist", "model_not_found"),
    (503, "UNAVAILABLE", "The model is overloaded", "overload"),
    (403, "PERMISSION_DENIED", "", "auth"),
    (None, "TIMEOUT", "", "timeout"),
    (None, "EMPTY", "", "empty"),
    (None, "MAX_TOKENS", "", "truncated"),
    (None, "CLI", "", "cli"),
    (None, None, "", "other"),
])
def test_fallback_kind_table(status, code, short, kind):
    assert fallback_kind(status, code, short) == kind


def test_fallback_kind_quota_from_status_only():
    # code가 없어도 429면 quota (구형 오류 문자열 경로)
    assert fallback_kind(429, None, "") == "quota"


# ---------------------------------------------------------------------------
# 2. Gemini _call_rest — 구조화 예외에 status·code·short가 담긴다
# ---------------------------------------------------------------------------
def test_call_rest_http_429_raises_structured_error(monkeypatch):
    patch_urlopen(monkeypatch, lambda m, n: http_error(
        429, "You exceeded your current quota", "RESOURCE_EXHAUSTED"))
    with pytest.raises(ProviderCallError) as ei:
        make_gemini()._call_rest(FAKE_KEYS[0], "P", "gemini-3.5-flash-lite")
    err = ei.value
    assert err.status == 429
    assert err.code == "RESOURCE_EXHAUSTED"
    assert "429" in str(err)          # 기존 마커 유지
    assert len(err.short) <= 200
    assert "quota" in err.short.lower() or "exceeded" in err.short.lower()


def test_call_rest_error_body_does_not_carry_api_key(monkeypatch):
    patch_urlopen(monkeypatch, lambda m, n: http_error(
        400, "Developer instruction is not enabled", "INVALID_ARGUMENT"))
    with pytest.raises(ProviderCallError) as ei:
        make_gemini()._call_rest(FAKE_KEYS[0], "P", "gemma-3-12b-it")
    assert FAKE_KEYS[0] not in str(ei.value)
    assert FAKE_KEYS[0] not in ei.value.short


def test_call_rest_timeout_is_structured(monkeypatch):
    patch_urlopen(monkeypatch, lambda m, n: TimeoutError("timed out"))
    with pytest.raises(ProviderCallError) as ei:
        make_gemini()._call_rest(FAKE_KEYS[0], "P", "gemini-3.5-flash-lite")
    assert ei.value.status is None
    assert ei.value.code == "TIMEOUT"
    assert _is_retryable_error(str(ei.value).lower()) is True


def test_call_rest_empty_response_is_structured(monkeypatch):
    patch_urlopen(monkeypatch, lambda m, n: FakeResp({"candidates": []}))
    with pytest.raises(ProviderCallError) as ei:
        make_gemini()._call_rest(FAKE_KEYS[0], "P", "gemini-3.5-flash-lite")
    assert ei.value.code == "EMPTY"


def test_call_rest_max_tokens_is_structured(monkeypatch):
    patch_urlopen(monkeypatch, lambda m, n: FakeResp(
        ok_payload(finish="MAX_TOKENS")))
    with pytest.raises(ProviderCallError) as ei:
        make_gemini()._call_rest(FAKE_KEYS[0], "P", "gemini-3.5-flash-lite")
    assert ei.value.code == "MAX_TOKENS"
    assert "max_tokens" in str(ei.value).lower()


# ---------------------------------------------------------------------------
# 3. 기존 마커 호환 — _is_retryable_error 동작 불변
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("message", [
    "Gemini API 오류 (HTTP 429): quota",
    "Gemini API 오류 (HTTP 503): overloaded",
    "Gemini API 오류 (HTTP 404): models/x does not exist",
    "The read operation timed out: x",
    "Gemini output truncated: finishReason=MAX_TOKENS (max_tokens …)",
    "Gemini empty response: … (empty response …)",
    "Developer instruction is not enabled for models/gemma-3-12b-it",
    "Thinking budget is not supported for this model",
])
def test_retryable_markers_unchanged(message):
    assert _is_retryable_error(message.lower()) is True


def test_auth_error_is_not_retryable():
    assert _is_retryable_error("HTTP 401 unauthorized") is False


# ---------------------------------------------------------------------------
# 4. generate() — attempts·fallback_reason이 남는다
# ---------------------------------------------------------------------------
def test_generate_429_records_quota_reason_and_attempts(monkeypatch):
    reset_last_call_info()

    def handler(model, n):
        if model == "gemma-3-12b-it":
            return http_error(429, "quota exceeded", "RESOURCE_EXHAUSTED")
        return FakeResp(ok_payload("ok"))

    patch_urlopen(monkeypatch, handler)
    prov = make_gemini()
    out = providers_mod.generate(prov.provider_id, "P", "gemma-3-12b-it")

    assert out == "ok"
    info = get_last_call_info()
    reason = info["fallback_reason"]
    assert reason["kind"] == "quota"
    assert reason["status"] == 429
    assert reason["code"] == "RESOURCE_EXHAUSTED"
    assert reason["requested_model"] == "gemma-3-12b-it"
    assert reason["failed_model"] == "gemma-3-12b-it"
    assert info["attempts"][0]["model"] == "gemma-3-12b-it"
    assert info["attempts"][0]["retryable"] is True
    # 실제 생성은 폴백 모델이 했다
    assert prov.last_used_model.startswith("gemini-3.5-flash-lite")
    assert info["used_model"].startswith("gemini-3.5-flash-lite")


def test_generate_400_capability_is_distinguished_from_quota(monkeypatch):
    reset_last_call_info()

    def handler(model, n):
        if model == "gemma-3-12b-it":
            return http_error(400, "Developer instruction is not enabled",
                              "INVALID_ARGUMENT")
        return FakeResp(ok_payload("ok"))

    patch_urlopen(monkeypatch, handler)
    p = make_gemini()
    providers_mod.generate(p.provider_id, "P", "gemma-3-12b-it")

    reason = get_last_call_info()["fallback_reason"]
    assert reason["kind"] == "capability"   # 429의 quota와 다른 값
    assert reason["status"] == 400


def test_generate_404_model_not_found(monkeypatch):
    reset_last_call_info()

    def handler(model, n):
        if model == "gemma-3-12b-it":
            return http_error(404, "model not found", "NOT_FOUND")
        return FakeResp(ok_payload("ok"))

    patch_urlopen(monkeypatch, handler)
    p = make_gemini()
    providers_mod.generate(p.provider_id, "P", "gemma-3-12b-it")

    reason = get_last_call_info()["fallback_reason"]
    assert reason["kind"] == "model_not_found"
    assert reason["status"] == 404


def test_generate_prefers_requested_model_failure_over_later_ones(monkeypatch):
    """첫 실패(요청 모델)가 대표 사유다 — 폴백 중 실패한 다른 모델이 덮지 않는다."""
    reset_last_call_info()

    def handler(model, n):
        if model == "gemma-3-12b-it":
            return http_error(429, "quota", "RESOURCE_EXHAUSTED")
        return http_error(503, "overloaded", "UNAVAILABLE")

    patch_urlopen(monkeypatch, handler)
    p = make_gemini()
    isolate_registry(monkeypatch, p)
    with pytest.raises(RuntimeError):
        providers_mod.generate(p.provider_id, "P", "gemma-3-12b-it")

    info = get_last_call_info()
    assert info["fallback_reason"]["kind"] == "quota"
    assert [a["model"] for a in info["attempts"]][0] == "gemma-3-12b-it"
    assert len(info["attempts"]) >= 2


def test_generate_key_switch_keeps_fallback_used_and_key_counts(monkeypatch):
    reset_last_call_info()
    state = {"n": 0}

    def handler(model, n):
        state["n"] += 1
        if state["n"] <= 2:      # 첫 키의 후보 모델 2개가 모두 429 → 다음 키
            return http_error(429, "quota", "RESOURCE_EXHAUSTED")
        return FakeResp(ok_payload("ok"))

    patch_urlopen(monkeypatch, handler)
    prov = make_gemini(keys=FAKE_KEYS[:2])
    isolate_registry(monkeypatch, prov)
    prov._key_cursor = 0
    providers_mod.generate(prov.provider_id, "P", "gemini-3.5-flash-lite")

    info = get_last_call_info()
    assert info["key_count"] == 2
    assert info["keys_tried"] >= 2
    assert info["fallback_used"] is True


def test_generate_observation_resets_between_calls(monkeypatch):
    """직전 호출의 사유가 다음 호출에 남지 않는다 (오탐 방지)."""
    reset_last_call_info()

    def fail_then_ok(model, n):
        if model == "gemma-3-12b-it":
            return http_error(429, "quota", "RESOURCE_EXHAUSTED")
        return FakeResp(ok_payload("ok"))

    patch_urlopen(monkeypatch, fail_then_ok)
    prov = make_gemini()
    isolate_registry(monkeypatch, prov)
    providers_mod.generate(prov.provider_id, "P", "gemma-3-12b-it")
    assert get_last_call_info()["fallback_reason"] is not None

    patch_urlopen(monkeypatch, lambda m, n: FakeResp(ok_payload("ok")))
    providers_mod.generate(prov.provider_id, "P", "gemini-3.5-flash-lite")
    info = get_last_call_info()
    assert info["fallback_reason"] is None
    assert info["attempts"] == []
    assert info["fallback_used"] is False


def test_cli_path_records_cli_code(tmp_path, monkeypatch):
    reset_last_call_info()
    script = tmp_path / "fake_cli.sh"
    script.write_text("#!/bin/sh\necho 'cli exploded' >&2\nexit 2\n", encoding="utf-8")
    os.chmod(script, 0o755)

    prov = GeminiProvider(
        provider_id="gemini-cli-test", label="Gemini(cli)",
        default_model="gemini-3.5-flash-lite", fallback_model="",
        cli=str(script), secret_name="GEMINI_API_KEY", models=[])
    isolate_registry(monkeypatch, prov)
    providers_mod.register_provider(prov.provider_id, prov)
    with pytest.raises(RuntimeError):
        providers_mod.generate(prov.provider_id, "P", "gemini-3.5-flash-lite")

    info = get_last_call_info()
    assert info["attempts"][0]["code"] == "CLI"
    assert info["attempts"][0]["status"] is None
    assert info["fallback_reason"]["kind"] == "cli"


# ---------------------------------------------------------------------------
# 5. services — 화이트리스트 통과 후 필드 보존 (deepcopy)
# ---------------------------------------------------------------------------
def test_read_execution_info_keeps_new_fields_and_deepcopies():
    reset_last_call_info()
    reason = {"requested_model": "gemma-3-12b-it",
              "failed_model": "gemma-3-12b-it", "status": 429,
              "code": "RESOURCE_EXHAUSTED", "short": "quota",
              "kind": "quota"}
    providers_mod.LAST_CALL_INFO.update({
        "start_key_index": 1, "fallback_used": True,
        "attempts": [{"model": "gemma-3-12b-it", "key_index": 1,
                      "status": 429, "code": "RESOURCE_EXHAUSTED",
                      "short": "quota", "retryable": True}],
        "fallback_reason": reason, "key_count": 7, "keys_tried": 2,
        "used_model": "gemini-3.5-flash-lite (키 2/7)",
    })

    out = _read_execution_info()
    assert out["fallback_reason"]["kind"] == "quota"
    assert out["attempts"][0]["code"] == "RESOURCE_EXHAUSTED"
    assert out["key_count"] == 7 and out["keys_tried"] == 2
    assert out["used_model"].startswith("gemini-3.5-flash-lite")
    assert out["key_start_index"] == 1

    # deepcopy: 반환값을 고쳐도 provider 전역 상태가 변하지 않는다
    out["attempts"][0]["code"] = "MUTATED"
    out["fallback_reason"]["kind"] = "MUTATED"
    assert providers_mod.LAST_CALL_INFO["attempts"][0]["code"] == "RESOURCE_EXHAUSTED"
    assert providers_mod.LAST_CALL_INFO["fallback_reason"]["kind"] == "quota"
    reset_last_call_info()


def test_read_execution_info_defaults_when_provider_has_no_info(monkeypatch):
    monkeypatch.setattr(providers_mod, "get_last_call_info",
                        lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    out = _read_execution_info()
    assert out["fallback_used"] is False
    assert out["fallback_reason"] is None
    assert out["attempts"] == []
    assert out["key_count"] == 0


# ---------------------------------------------------------------------------
# 6. 표시 — format_fallback_warning 문구
# ---------------------------------------------------------------------------
def _reason(kind, status=None, code=None, failed="gemma-3-12b-it"):
    return {"requested_model": "gemma-3-12b-it", "failed_model": failed,
            "status": status, "code": code, "kind": kind, "short": ""}


@pytest.mark.parametrize("kind,status,fragment", [
    ("quota", 429, "할당량이 소진되어(429)"),
    ("capability", 400, "이 요청 형식을 지원하지 않아서(400)"),
    ("bad_request", 400, "요청 형식이 맞지 않아서(400)"),
    ("model_not_found", 404, "없거나 지원이 종료되어(404)"),
    ("overload", 503, "과부하 상태여서(503)"),
    ("timeout", None, "응답 시간이 초과되어"),
    ("empty", None, "빈 응답을 보내서"),
    ("truncated", None, "출력 토큰 한도로 잘려서"),
])
def test_format_fallback_warning_per_kind(kind, status, fragment):
    text = format_fallback_warning("gemma-3-12b-it", "gemini-3.5-flash-lite",
                                   _reason(kind, status))
    assert fragment in text
    assert "gemini-3.5-flash-lite" in text
    assert text.startswith("⚠️")


def test_capability_message_is_visibly_different_from_quota():
    """이 축의 목적 — 429와 역량 400을 화면만으로 구분."""
    quota = format_fallback_warning("gemma-3-12b-it", "gemini-3.5-flash-lite",
                                    _reason("quota", 429))
    cap = format_fallback_warning("gemma-3-12b-it", "gemini-3.5-flash-lite",
                                  _reason("capability", 400))
    assert quota != cap
    assert "할당량" in quota and "할당량" not in cap
    assert "지원하지 않아서" in cap


def test_format_fallback_warning_legacy_wording_without_reason():
    """reason이 없으면(구버전 프로젝트·CLI) 기존 문구를 유지한다."""
    text = format_fallback_warning("gemma-3-12b-it", "gemini-3.5-flash-lite",
                                   None)
    assert text == ("⚠️ gemma-3-12b-it의 할당량이 소진되어 "
                    "gemini-3.5-flash-lite(으)로 자동 전환되었습니다.")


def test_format_fallback_warning_strips_key_suffix():
    text = format_fallback_warning("gemma-3-12b-it",
                                   "gemini-3.5-flash-lite (키 2/7)",
                                   _reason("quota", 429))
    assert "(키 2/7)" not in text
    assert "gemini-3.5-flash-lite(으)로" in text


def test_format_fallback_warning_same_model_other_key():
    text = format_fallback_warning(
        "gemma-3-12b-it", "gemma-3-12b-it (키 2/7)",
        _reason("quota", 429, failed="gemma-3-12b-it"))
    assert "같은 모델의 다른 키" in text


def test_format_fallback_warning_with_attempt_detail():
    text = format_fallback_warning(
        "gemma-3-12b-it", "gemini-3.5-flash-lite", _reason("quota", 429),
        attempts=[{}, {}, {}], key_count=2, keys_tried=1)
    assert "시도 3회" in text
    assert "키 2개" in text


# ---------------------------------------------------------------------------
# 7. 5단계 '실행' 메타 한 줄
# ---------------------------------------------------------------------------
def test_format_execution_summary_includes_reason_and_keys():
    execution = {
        "fallback_used": True, "key_start_index": 1,
        "fallback_reason": _reason("quota", 429, "RESOURCE_EXHAUSTED"),
        "attempts": [{"model": "gemma-3-12b-it", "key_index": 1},
                     {"model": "gemini-3.5-flash-lite", "key_index": 1}],
        "key_count": 2, "keys_tried": 1,
        "used_model": "gemini-3.5-flash-lite (키 2/7)",
    }
    line = format_execution_summary(execution)
    assert "요청 gemma-3-12b-it 실패(429 RESOURCE_EXHAUSTED)" in line
    assert "gemini-3.5-flash-lite 폴백" in line
    assert "시도 2회" in line
    assert "키 2개" in line


def test_format_execution_summary_legacy_when_no_reason():
    line = format_execution_summary({"fallback_used": True,
                                     "key_start_index": 3})
    assert line == "폴백 키 사용 (시작 키 인덱스 3)"


def test_format_execution_summary_none_is_safe():
    assert "폴백 키 사용" in format_execution_summary(None)


# ---------------------------------------------------------------------------
# 8. 모듈 계약 — services가 format_execution_summary로 메타를 만든다
# ---------------------------------------------------------------------------
def test_services_uses_execution_summary_helper():
    import inspect
    import core.services as services_mod
    src = inspect.getsource(services_mod.GenerationService)
    assert "format_execution_summary" in src
    # 기존 하드코딩 문구가 남아 있지 않다
    assert "폴백 키 사용 \"" not in src


def test_provider_module_exports_structured_error():
    assert issubclass(ProviderCallError, RuntimeError)
    err = ProviderCallError("m", 400, "INVALID_ARGUMENT", "x" * 1000)
    assert err.status == 400
    assert err.code == "INVALID_ARGUMENT"
    assert len(err.short) == 200
    assert "fake-key" not in json.dumps(err.short)


# ---------------------------------------------------------------------------
# 9. 서비스 통합 — 5단계 '실행' 메타가 사유를 반영한다
# ---------------------------------------------------------------------------
def _simple_run_meta(monkeypatch, execution):
    """최소 생성 1건을 돌려 last_gen_meta를 돌려준다 (LLM 호출은 스텁)."""
    import json

    import core.services as services_mod

    def fake_generate(provider_id, prompt, model):
        return json.dumps([{"Q1": {"A": 0.7, "B": 0.3}}], ensure_ascii=False)

    svc = services_mod.GenerationService()
    monkeypatch.setattr(services_mod, "_read_execution_info",
                        lambda: dict(execution))
    questions = [{"id": "Q1", "text": "선호는?", "type": "single",
                  "options": ["A", "B"]}]
    dims = {"성별": {"남성": 50.0, "여성": 50.0}}
    svc.generate_responses(questions, dims, 1, provider_id="gemini",
                           model="dummy", batch_size=1, seed=3,
                           generate_fn=fake_generate)
    return svc.last_gen_meta or {}


def test_last_gen_meta_execution_line_has_reason(monkeypatch):
    execution = {
        "fallback_used": True, "key_start_index": 1,
        "fallback_reason": _reason("quota", 429, "RESOURCE_EXHAUSTED"),
        "attempts": [{"model": "gemma-3-12b-it", "key_index": 1,
                      "status": 429, "code": "RESOURCE_EXHAUSTED"}],
        "key_count": 1, "keys_tried": 1,
        "used_model": "gemini-3.5-flash-lite",
    }
    meta = _simple_run_meta(monkeypatch, execution)
    line = meta.get("실행", "")
    assert "요청 gemma-3-12b-it 실패(429 RESOURCE_EXHAUSTED)" in line
    assert "gemini-3.5-flash-lite 폴백" in line


def test_last_gen_meta_execution_line_legacy_without_reason(monkeypatch):
    execution = {"fallback_used": True, "key_start_index": 2,
                 "fallback_reason": None, "attempts": [],
                 "key_count": 0, "keys_tried": 0, "used_model": ""}
    meta = _simple_run_meta(monkeypatch, execution)
    assert meta.get("실행") == "폴백 키 사용 (시작 키 인덱스 2)"


def test_last_gen_meta_has_no_execution_line_without_fallback(monkeypatch):
    execution = {"fallback_used": False, "key_start_index": None,
                 "fallback_reason": None, "attempts": [],
                 "key_count": 0, "keys_tried": 0, "used_model": ""}
    meta = _simple_run_meta(monkeypatch, execution)
    assert "실행" not in meta


def test_last_gen_meta_execution_line_without_key_fallback(monkeypatch):
    """같은 키에서 모델만 바뀐 폴백도 '실행' 줄을 남긴다 (fallback_used=False)."""
    execution = {
        "fallback_used": False, "key_start_index": 0,
        "fallback_reason": _reason("capability", 400, "INVALID_ARGUMENT"),
        "attempts": [{"model": "gemma-3-12b-it", "key_index": 0,
                      "status": 400, "code": "INVALID_ARGUMENT"}],
        "key_count": 1, "keys_tried": 1,
        "used_model": "gemini-3.5-flash-lite",
    }
    meta = _simple_run_meta(monkeypatch, execution)
    assert "실패(400 INVALID_ARGUMENT)" in meta.get("실행", "")


# ---------------------------------------------------------------------------
# 10. provider 간 폴백 — 요청 provider의 사유를 보존한다
# ---------------------------------------------------------------------------
class _StubProvider(providers_mod.AIProvider):
    """요청 provider 실패 → 다른 provider 성공 경로 검증용 스텁."""

    def __init__(self, pid, behaviour):
        super().__init__(provider_id=pid, label=pid, default_model="m",
                         fallback_model="", cli="", secret_name="", models=[])
        self._behaviour = behaviour

    def _call_rest(self, api_key, prompt, model, timeout, temperature=0.7):
        raise NotImplementedError  # generate()를 직접 오버라이드한다

    def generate(self, prompt, model=None, timeout=180, temperature=0.7):
        self._reset_call_observation()
        self._last_requested_model = model or self.default_model
        if self._behaviour == "fail":
            err = ProviderCallError(
                "Gemini API 오류 (HTTP 429): quota", status=429,
                code="RESOURCE_EXHAUSTED", short="quota exceeded")
            self._record_attempt(self._last_requested_model, 0, err)
            raise err
        self.last_used_model = "backup-model"
        return "backup ok"


def test_cross_provider_fallback_keeps_requested_reason(monkeypatch):
    reset_last_call_info()
    first = _StubProvider("stub-first", "fail")
    second = _StubProvider("stub-second", "ok")
    monkeypatch.setattr(providers_mod, "PROVIDER_REGISTRY",
                        {"stub-first": first, "stub-second": second})
    monkeypatch.setattr(providers_mod, "get_provider",
                        lambda pid: providers_mod.PROVIDER_REGISTRY[pid])

    out = providers_mod.generate("stub-first", "P", "gemma-3-12b-it")
    assert out == "backup ok"

    info = get_last_call_info()
    # 성공한 provider 정보로 덮이더라도, 왜 폴백했는지는 남아야 한다.
    assert info["fallback_reason"]["kind"] == "quota"
    assert info["fallback_reason"]["requested_model"] == "gemma-3-12b-it"
    assert info["attempts"][0]["model"] == "gemma-3-12b-it"
    assert info["used_model"] == "backup-model"
    reset_last_call_info()

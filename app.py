"""프리서베이 스튜디오 (AI 합성응답자 기반 사전테스트)

설문 설계 → 응답자 구성 → 실측 응답 학습(선택) → 가상 응답 생성 → 결과·진단
5단계 마법사형 Streamlit 앱.

아키텍처: 이 파일은 렌더링만 담당한다. 비즈니스 로직은 core/ 패키지의
서비스(QuestionnaireService·LearningService·GenerationService·ExportService)가
처리하고, 상태 접근은 Store 인터페이스(SessionStore)를 통한다.
"""

from datetime import datetime, timezone, timedelta
from pathlib import Path

import hashlib
import json
import math

import pandas as pd
import plotly.express as px
import streamlit as st
import streamlit.components.v1 as components

from config import (AGE_BANDS, APP_TITLE, DEFAULT_PERSONA, DISCLAIMER,
                    MAX_RESPONDENTS, METHODOLOGY_NOTE, NEMOTRON_ALL_FACETS,
                    YOUTH_PROMPT_STANDARD_LABEL,
                    NEMOTRON_ATTRIBUTION,
                    NEMOTRON_EXTRACT_RELEASE_DATE, NEMOTRON_EXTRACT_SIZE,
                    NEMOTRON_EXTRACT_VERSION, NEMOTRON_FACETS,
                    NEMOTRON_FACET_LABELS, NEMOTRON_PROVINCES, PERSONA_SOURCES,
                    PROVIDER_SPECS, REGION_MAP, SAMPLE_XLSX_PATH,
                    YOUTH_PROMPT_VARIANT_YOUTH_DEFAULT,
                    YOUTH_PROMPT_VARIANTS, YOUTH_SOURCE_NOTE)
from core.youth_prompt import (YOUTH_PROMPT_VARIANT_NAMES,
                               normalize_youth_prompt_variant)
# ----------------------------------------------------------------------------
# 시간 기준: 앱에서 만드는 모든 시각은 KST (B-2)
# Streamlit Cloud 서버는 UTC라 datetime.now()를 그대로 쓰면 저장 시각이
# 9시간 어긋나게 보인다. 시트 created_at/updated_at는 core 저장소가 찍으므로
# (core/sheets_projects.py, core/projects.py의 datetime.now()) 그쪽 수정이
# 별도로 필요하다. 기존 시트에 이미 UTC로 찍힌 값은 바꾸지 않는다.
# ----------------------------------------------------------------------------
KST = timezone(timedelta(hours=9))


def _now_kst() -> datetime:
    """현재 시각을 KST로 반환."""
    return datetime.now(KST)


def _fmt_kst_now() -> str:
    """현재 시각을 KST 'YYYY-MM-DD HH:MM' 문자열로 반환."""
    return _now_kst().strftime("%Y-%m-%d %H:%M")


# 합성 표기 표준화 (Phase 2 워커 A): 모든 결과 화면에 공통으로 붙는 표기.
SYNTH_LABEL = "[합성 응답 · Pre-test]"


def _fmt_saved_at_display(raw: str, is_kst: bool) -> str:
    """저장 시각 표시용 문자열을 KST 'YYYY-MM-DD HH:MM'으로 반환한다 (B-2 표시만).

    is_kst=True면 앱이 KST로 직접 찍은 값이라 그대로 둔다 (이중 변환 금지).
    is_kst=False면 시트 updated_at이다. core 저장소가 서버 시각(UTC, naive
    '%Y-%m-%d %H:%M')으로 기록하므로 표시할 때만 +9시간을 더한다.
    형식을 알 수 없으면 원문을 그대로 돌려줘 표시가 깨지지 않게 한다.
    core/sheets_projects.py·core/projects.py는 건드리지 않는다.
    """
    if not raw:
        return ""
    if is_kst:
        return raw
    text = str(raw).strip()
    parsed = None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M",
                "%Y-%m-%dT%H:%M:%S"):
        try:
            parsed = datetime.strptime(text, fmt)
            break
        except ValueError:
            continue
    if parsed is None:
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return text
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(KST).strftime("%Y-%m-%d %H:%M")


def _format_duration_secs(seconds: float) -> str:
    """초 단위 소요 시간을 'N초' 또는 'M분'으로 짧게 표기한다."""
    if seconds < 90:
        return f"{seconds:.0f}초"
    return f"{seconds / 60:.1f}분"


def _estimate_generation_time(n: int, use_precision: bool,
                              provider_label: str) -> tuple[str, str]:
    """4단계 생성 예상 소요 시간(범위)과 근거 문구를 반환한다. 시간만 표시한다.

    실측 계수가 없어 단위 시간은 대략적인 가정이다. 일반 모드 응답자 1명당
    약 1~3초, 고정밀(인터뷰 기반) 모드 약 3~8초로 두고, 응답자 수를 곱해
    범위로만 표시한다. 제공자는 수치 계수에 반영하지 않고 문구에 밝혀
    속도가 달라질 수 있음을 알린다.
    """
    if use_precision:
        low, high = 3.0, 8.0
        mode_label = "고정밀 모드"
    else:
        low, high = 1.0, 3.0
        mode_label = "일반 모드"
    low_s = max(1.0, n * low)
    high_s = max(low_s, n * high)
    label = f"약 {_format_duration_secs(low_s)}~{_format_duration_secs(high_s)}"
    tip = (
        f"예상 기준: 응답자 {n}명 × {mode_label} 단위 시간 "
        f"약 {low:.0f}~{high:.0f}초/명. 제공자({provider_label})·문항 수·"
        "네트워크 상태에 따라 달라질 수 있으며, 실측 계수가 없어 "
        "범위로만 표시합니다."
    )
    return label, tip


def _escape_markdown_label(text: str) -> str:
    """마크다운으로 렌더링되는 라벨·문구에서 '~'를 이스케이프한다.

    st.expander 라벨과 st.write는 마크다운으로 렌더링되므로, 보기 안에 '~'가
    두 번 들어간 문항("2~3개월에 한 번, 4~5개월에 한 번")은 '~~...~~' 취소선
    쌍으로 파싱돼 중간 텍스트에 취소선이 생긴다 (Q10·Q18 확인). '~' 앞에
    백슬래시를 넣어 쌍을 깨뜨리면 화면에는 '~' 그대로 보인다.
    question_summary() 자체는 건드리지 않는다 — 엑셀·파일 등 비마크다운
    용도에서는 백슬래시가 그대로 남기 때문이다.
    """
    return str(text).replace("~", "\\~")


# 이론 다이얼로그의 제공자별 모델 안내를 config.PROVIDER_SPECS에서 동적 생성한다
# (리뷰 필수 조치 1: B-7(b)가 하드코딩한 구 모델 ID가 워커 A의 새 모델 목록과
# 충돌해 존재하지 않는 모델을 기본값이라 안내하는 거짓 안내가 됐던 교훈).
# 모델 ID·기본값·설명·출처·키 이름은 전부 PROVIDER_SPECS에서 읽으므로, 모델 목록이
# 바뀌면 이 안내도 함께 바뀐다. "제공:" 표시명만 여기에 둔다 (config에 없는 문구).
_THEORY_PROVIDER_LABELS = {
    "gemini": "Google AI",
    "groq": "Groq",
    "cloudflare": "Cloudflare",
    "sambanova": "SambaNova",
}

_THEORY_CIRCLED = ("①", "②", "③", "④", "⑤", "⑥", "⑦", "⑧")


def _theory_models_markdown() -> str:
    """제공자별 사용 모델 안내를 PROVIDER_SPECS에서 동적 생성한다.

    반환값은 st.markdown에 넣을 마크다운 조각이다. 제공자가 늘어나면
    PROVIDER_SPECS 순서대로 ①②③… 번호가 붙고, (기본값) 표기는
    spec["default_model"]과 일치하는 모델에만 붙는다.
    """
    lines: list[str] = []
    for idx, (pid, spec) in enumerate(PROVIDER_SPECS.items()):
        num = (_THEORY_CIRCLED[idx] if idx < len(_THEORY_CIRCLED)
               else f"{idx + 1}.")
        provider = _THEORY_PROVIDER_LABELS.get(pid, spec.get("label", pid))
        lines.append(f"**{num} {spec.get('label', pid)} 모델 (제공: {provider})**")
        for model in spec.get("models", []):
            mid = model.get("id", "")
            default = " (기본값)" if mid == spec.get("default_model") else ""
            lines.append(f"- `{mid}`{default}: {model.get('description', '')}")
        models = spec.get("models", [])
        if models:
            lines.append(f"- 출처: {models[0].get('source', '')}")
        secret = spec.get("secret_name", "")
        if secret:
            lines.append(
                f"- API 키: Streamlit Secrets의 `{secret}` 사용 "
                "(또는 사용자 직접 입력)")
        account_secret = spec.get("account_id_secret", "")
        if account_secret:
            lines.append(
                f"- 계정 ID: Streamlit Secrets의 `{account_secret}` 사용")
        lines.append("")
    return "\n".join(lines)


try:
    from hero_illustration_b64 import HERO_ILLUSTRATION_B64
except Exception:
    HERO_ILLUSTRATION_B64 = ""

from core import (QUESTION_TYPE_REGISTRY, PROVIDER_REGISTRY, ExportService, GenerationService,
                  LearningService, PdfQuestionnaireService, QuestionnaireService, SessionStore,
                  auth_status, get_provider, get_question_type,
                  ProjectStore, PROJECT_STATE_KEYS, SheetsProjectStore,
                  HybridProjectStore, StaleWriteError,
                  load_nemotron_extract, nemotron_default_quotas)
from core.diagnostics import format_fallback_warning, model_switched
from core import (assess_application_scope, estimate_table,
                  format_estimate_summary, format_scope_advice,
                  format_vulnerability_summary, parse_distribution,
                  pilot_allocation, ppi_estimate,
                  score_question_vulnerability)
from core.macro_context import build as build_macro_context
from core.macro_context import fingerprint_block as macro_fingerprint_block
from core.macro_context import summarize_macro_context
from core.party_balance import format_party_balance
from core.youth_anchor import format_youth_direction, youth_direction_report
from core.youth_persona import default_youth_dims, validate_youth_dims

STEPS = ["설문 설계", "응답자 구성", "실측 응답 학습(선택)", "가상 응답 생성", "결과·진단"]

# ----------------------------------------------------------------------------
# 서비스 · 저장소 (UI는 이 진입점만 쓴다)
# ----------------------------------------------------------------------------
store = SessionStore()
q_service = QuestionnaireService()
learn_service = LearningService()
gen_service = GenerationService()
export_service = ExportService()

st.set_page_config(
    page_title=APP_TITLE,
    page_icon=str(Path(__file__).parent / "assets" / "favicon.png"),
    layout="wide",
    initial_sidebar_state="collapsed",  # 사이드바 제거됨 — 기본 접힘
)

st.markdown(
    """
    <style>
    [data-testid="stMain"] .block-container {
        max-width: none;
        padding: 0.5rem clamp(1rem, 2.5vw, 3rem) 2rem;
    }
    div[data-testid="stExpander"] { background: #ffffff; border-radius: 8px; }
    h1, h2, h3 { letter-spacing: -0.02em; }
    </style>
    """,
    unsafe_allow_html=True,
)


# ----------------------------------------------------------------------------
# 상태 초기화 (Store 경유 — 향후 DB 저장소로 교체 가능)
# ----------------------------------------------------------------------------
def init_state():
    store.set_default("step", 1)
    store.set_default("page", "step1")
    store.set_default("questions", [])
    store.set_default("persona_dims",
                      {k: dict(v) for k, v in DEFAULT_PERSONA.items()})
    store.set_default("persona_source", "nemotron")
    store.set_default("nemotron_quotas", None)
    store.set_default("nemotron_quota_mode", "ratio")
    store.set_default("nemotron_count_quotas", None)
    store.set_default("nemotron_region_level", "region")
    store.set_default("nemotron_facets", None)
    # 청소년 모드(#16): 축 쿼터. 2단계를 열면 기본값으로 채워진다.
    store.set_default("youth_dims", None)
    store.set_default("transcripts", [])
    store.set_default("use_precision", False)
    store.set_default("learned", None)
    store.set_default("learned_file", None)
    store.set_default("results_df", None)
    store.set_default("gen_meta", None)
    store.set_default("gen_estimation", None)  # 워커 C: 추정 확률 계측
    store.set_default("gen_execution", None)  # 워커 C: 실행 로그
    store.set_default("provider", "gemini")
    store.set_default("model_override", "")
    store.set_default("gen_cache", {})
    store.set_default("gen_checkpoint", None)  # 배치 재개용 체크포인트 (워커 D)
    store.set_default("gen_seed", None)  # 재개 시 같은 난수 순서를 위한 seed (워커 D)
    # PPI 하이브리드 보정 결과 — 프로젝트에 저장돼 새 세션에서 복원된다.
    store.set_default("ppi_results", {})
    store.set_default("project_id", None)


init_state()


# ----------------------------------------------------------------------------
# 액세스 코드 (사이드바 입력, 미입력 시 화면은 보이지만 생성 기능 제한)
# 코드는 Streamlit Secrets의 ACCESS_CODE에 설정 (레포에 하드코딩 금지)
# ----------------------------------------------------------------------------
def is_code_verified() -> bool:
    """액세스 코드가 확인됐는지 반환."""
    return bool(st.session_state.get("access_granted"))


def verify_access_code(code: str) -> tuple[bool, str]:
    """코드 검증. (성공 여부, 메시지) 반환."""
    expected = ""
    try:
        expected = st.secrets.get("ACCESS_CODE", "")
    except Exception:
        expected = ""
    if not expected:
        return False, "서버에 액세스 코드가 설정되지 않았습니다."
    if code == expected:
        st.session_state["access_granted"] = True
        # 코드 입력 직후에는 _fresh_after_verify 플래그를 세운다.
        # 기존 '새 프로젝트' 행이 있으면 내용을 불러오고, 없을 때만 빈 상태로 시작한다 (B-1).
        st.session_state["_fresh_after_verify"] = True
        return True, "코드가 확인되었습니다."
    return False, "코드가 올바르지 않습니다."


def goto(step: int):
    _autosave_current_project()
    store.set("step", step)
    store.set("page", f"step{step}")
    st.rerun()


def goto_page(page: str):
    """상단 메뉴별 페이지 이동 (페이지 상태 방식, 네이티브 멀티페이지 미사용).
    단계 페이지면 step도 함께 맞춘다.
    """
    _autosave_current_project()
    store.set("page", page)
    if page.startswith("step"):
        try:
            store.set("step", int(page[4:]))
        except ValueError:
            pass
    st.rerun()


# ----------------------------------------------------------------------------
# 저장 상태 추적 (UX 개선 ②·④: 저장 상태 지속 표시 + 미저장 소실 방지)
# ----------------------------------------------------------------------------
def _current_state_snapshot() -> dict:
    """현재 프로젝트 상태를 직렬화 가능한 스냅샷으로 반환."""
    state = {k: store.get(k) for k in PROJECT_STATE_KEYS}
    prov_id = store.get("provider")
    state["model_select"] = store.get(f"model_select_{prov_id}")
    return state


def _state_fingerprint(state: dict) -> str:
    """상태 스냅샷의 지문 (dirty 판정용). DataFrame은 내용 해시로 변환."""
    def _norm(v):
        if v is None:
            return None
        if isinstance(v, pd.DataFrame):
            try:
                digest = hashlib.md5(
                    v.to_csv(index=False).encode("utf-8")
                ).hexdigest()[:12]
            except Exception:
                digest = str(len(v))
            return {"__df__": [len(v), list(v.columns), digest]}
        try:
            return json.loads(json.dumps(v, default=str, ensure_ascii=False))
        except Exception:
            return str(v)
    normed = {k: _norm(v) for k, v in state.items()}
    raw = json.dumps(normed, default=str, ensure_ascii=False, sort_keys=True)
    return hashlib.md5(raw.encode("utf-8")).hexdigest()[:12]


def _autosave_current_project():
    """단계 이동 시 자동 저장. 저장 실패는 무시하고 이동을 계속한다.

    이미 저장된 상태면 쓰지 않는다. 이동만으로 시트를 다시 쓰면
    updated_at·저장 시각이 편집 없이도 바뀌고(B-4 flicker), 빈 상태로
    덮어쓸 여지도 남는다.
    """
    try:
        if _is_current_state_saved():
            return
        save_fn = globals().get("_save_current_project")
        if save_fn is not None and is_code_verified() and store.get("project_id"):
            save_fn()
    except Exception:
        pass


def _is_current_state_saved() -> bool:
    """현재 상태가 마지막 저장(또는 불러오기)과 동일한지 반환."""
    pid = store.get("project_id")
    if not pid:
        return False
    if st.session_state.get("_last_saved_pid") != pid:
        return False
    saved_fp = st.session_state.get("_last_saved_fp")
    if not saved_fp:
        return False
    try:
        return _state_fingerprint(_current_state_snapshot()) == saved_fp
    except Exception:
        return False


def _checkpoint_fingerprint(store, n, *, provider: str, model: str,
                            persona_dims, respondent_mode: str,
                            youth_variant: str,
                            macro_enabled: bool = True,
                            macro_survey_month: str | None = None) -> dict:
    """4단계 재개 판정용 생성 조건 지문.

    13차: 체크포인트 지문에 거시 맥락 블록 해시(`macro_context_sha`)가 들어간다.
    생성 경로(`GenerationService.generate_responses`)와 **같은 규칙**으로 블록을
    만들어 넘겨야 재개가 성립한다 — 이 블록이 빠지면 거시지표 ON 체크포인트는
    조건이 그대로여도 지문이 어긋나 재개가 항상 막힌다(680호 1,000명 14차).
    조건이 실제로 바뀌면(월 변경·토글 OFF) 종전대로 불일치로 판정한다.
    """
    from core.services import build_checkpoint_fingerprint
    from config import DEFAULT_BATCH_SIZE
    macro_block = macro_fingerprint_block(
        store.get("questions"),
        survey_month=macro_survey_month,
        enabled=macro_enabled,
        respondent_mode=respondent_mode,
    )
    return build_checkpoint_fingerprint(
        store.get("questions"), int(n),
        batch_size=DEFAULT_BATCH_SIZE, seed=store.get("gen_seed"),
        provider_id=provider, model=model,
        persona_source=store.get("persona_source") or "nemotron",
        persona_dims=persona_dims,
        learned=store.get("learned"),
        transcripts=store.get("transcripts")
        if store.get("use_precision") else None,
        use_precision=store.get("use_precision"),
        nemotron_quotas=store.get("nemotron_quotas"),
        nemotron_count_quotas=(store.get("nemotron_count_quotas")
                               if store.get("nemotron_quota_mode") == "count"
                               else None),
        nemotron_region_level=store.get("nemotron_region_level") or "region",
        nemotron_facets=store.get("nemotron_facets"),
        respondent_mode=respondent_mode,
        youth_prompt_variant=youth_variant,
        macro_block=macro_block,
    )


def _generation_inputs() -> tuple[str, str, dict | None]:
    """4단계 생성에 쓸 (persona_source, respondent_mode, persona_dims) 확정 (#16).

    단일 진실 원천은 persona_source다 — respondent_mode는 저장하지 않고
    파생한다. 청소년 모드는 성인 persona_dims 대신 youth_dims를 쓴다
    (별도 상태 키, 구 프로젝트에는 None).
    """
    source = store.get("persona_source") or "nemotron"
    respondent_mode = "youth" if source == "youth" else "adult"
    if source == "youth":
        dims = store.get("youth_dims") or default_youth_dims()
    else:
        dims = store.get("persona_dims")
    return source, respondent_mode, dims


# ---------------------------------------------------------------------------
# 청소년 프롬프트 변형 (이슈 #32) — 라이브 A/B 실행 경로
# ---------------------------------------------------------------------------
def _resolve_variant_value(raw, respondent_mode: str) -> tuple[str, str, bool]:
    """`?ypv=` 값과 응답자 모드로 (variant, 경고문, 기본값여부)을 정한다 (#62).

    청소년 모드에서 파라미터가 없으면 `SA`(v8 2단계)가 기본이다 — v8 300명
    비교에서 가장 좋은 조로 확정됐다(#56). 성인 모드의 기본은 여전히 `off`이고,
    `?ypv=` 명시 값은 기존과 똑같이 그 값을 쓴다(오버라이드 유지).
    """
    defaulted = raw is None or str(raw).strip() == ""
    try:
        variant = normalize_youth_prompt_variant(raw)
    except ValueError:
        return "off", (
            f"?ypv= 값 {raw!r}을(를) 알 수 없어 기준선(off)으로 실행합니다 "
            f"(허용: {', '.join(YOUTH_PROMPT_VARIANT_NAMES)})."), False
    if respondent_mode != "youth" and variant != "off":
        return "off", (
            f"?ypv={variant}는 청소년 모드에서만 적용됩니다 — "
            "이 실행은 성인 모드이므로 기준선(off)으로 실행합니다."), False
    if respondent_mode == "youth" and defaulted:
        return YOUTH_PROMPT_VARIANT_YOUTH_DEFAULT, "", True
    return variant, "", False


def resolve_youth_prompt_variant(respondent_mode: str) -> tuple[str, str, bool]:
    """`?ypv=` 쿼리 파라미터로 청소년 프롬프트 변형을 고른다 (이슈 #32·#62).

    Returns:
        (variant, 경고문, 기본값여부) — variant는 'off'·'A'·'B'·'C'·'SA'·'S'.
        경고문은 모르는 값이 왔거나 성인 모드에서 값이 왔을 때만 비어있지 않다
        (조용히 다른 조로 도는 것을 막는다). 기본값여부는 `?ypv=` 없이 청소년
        모드 기본값(SA)으로 잡혔을 때 True다(4단계 캡션의 '(표준)' 표기).

    청소년 모드에서 파라미터가 없으면 SA(v8 2단계)가 기본이고, 성인 모드는
    off 그대로다. 청소년 모드 밖에서 값이 왔으면 무시하고 off를 쓰며 이때도
    경고를 남긴다(적용되지 않았다고 알린다).
    """
    raw = st.query_params.get("ypv")
    if isinstance(raw, (list, tuple)):
        raw = raw[0] if raw else None
    return _resolve_variant_value(raw, respondent_mode)


def _persona_configured() -> bool:
    """응답자 구성(2단계)이 유효한 분포로 채워져 있는지 반환 (B-3 완료 판정용).

    Nemotron: 쿼터가 있고, 비율 모드면 차원별 합계가 100%, 건수 모드면
    셀 1개 이상. 직접 설정: 모든 차원의 합계가 100%. 쿼터는 2단계
    화면이 처음 렌더링될 때 기본값(발췌본 분포)으로 채워지므로, 2단계를
    한 번이라도 연 프로젝트는 Nemotron 기본값으로 유효 판정이 된다.
    """
    source = store.get("persona_source") or "nemotron"
    if source == "youth":
        # 청소년(#16): 축 쿼터가 채워져 있고 합계가 100%여야 한다.
        dims = store.get("youth_dims")
        if not dims:
            return False
        return not validate_youth_dims(dims)
    if source == "manual":
        dims = store.get("persona_dims") or {}
        if not dims:
            return False
        for cats in dims.values():
            if not isinstance(cats, dict) or not cats:
                return False
            if abs(sum(cats.values()) - 100.0) > 0.01:
                return False
        return True
    quotas = store.get("nemotron_quotas")
    if not quotas:
        return False
    if (store.get("nemotron_quota_mode") or "ratio") == "count":
        return bool(store.get("nemotron_count_quotas"))
    for cats in quotas.values():
        if isinstance(cats, dict) and cats:
            if abs(sum(cats.values()) - 100.0) > 0.01:
                return False
    return True


def _step_completion() -> dict[int, bool]:
    """단계별 실제 완료 여부 (B-3). 위치(step)가 아니라 산출물 기준으로 판정한다.

    1 설문 설계: 문항 1개 이상. 2 응답자 구성: 유효한 분포
    (_persona_configured). 3 실측 응답 학습(선택): 학습된 분포 존재(선택 단계라
    비워 두면 미완료로 남는다). 4 가상 응답 생성·5 결과·진단: 생성된 결과 존재.
    스테퍼·작업 순서 가이드가 이 하나를 공용으로 써서 표기가
    어긋나지 않는다.
    """
    has_results = store.get("results_df") is not None
    return {
        1: len(store.get("questions") or []) > 0,
        2: _persona_configured(),
        3: store.get("learned") is not None,
        4: has_results,
        5: has_results,
    }

# ----------------------------------------------------------------------------
# 이론적 배경 (팝업 다이얼로그)
# ----------------------------------------------------------------------------
def _render_theory_content():
    """모델 상세 설명 + 대표성 — 이론적 배경 본문 (다이얼로그·모델 대표성 페이지 공용)."""
    st.caption("합성응답자(Synthetic Respondents) 방법론의 이론적 기초")

    st.subheader("1. 합성응답자란?")
    st.write(
        "합성응답자(Synthetic Respondents)는 대규모 언어모델(LLM)을 이용해 "
        "특정 인구통계학적·심리적 프로필을 가진 가상 인물을 시뮬레이션하고, "
        "이들이 설문 문항에 어떻게 응답할지를 생성하는 방법론입니다. "
        "실제 사람을 대상으로 조사하기 전에 설문지의 품질을 검증하거나, "
        "연구 방향성을 탐색하는 **파일럿 테스트** 용도로 활용됩니다."
    )

    st.subheader("2. 이론적 기반")
    st.markdown(
        """
**① LLM as Human Simulators**

LLM은 방대한 인간 생성 텍스트로 학습되면서 인간의 응답 패턴, 편향, 맥락적 뉘앙스를
내재화합니다. 적절한 페르소나 프롬프팅을 통해 특정 집단의 응답 성향을 모사할 수 있다는 것이
최근 연구들의 공통된 발견입니다.

**② 분포 기반 샘플링 (Prolific 2026)**

본 도구는 Prolific 연구팀(Gordon et al., 2026 pre-print)의 방식을 따릅니다.
페르소나에게 강제 단일 응답을 요구하는 대신, 보기별 선택 **확률분포**를
LLM으로부터 추출한 뒤 샘플링합니다.
이 방식은 단일 응답 방식 대비 분포 오차를 35~48% 감소시키는 것으로 보고되었습니다.

**③ 고정밀 모드 (Stanford Generative Agents)**

인터뷰 트랜스크립트를 활용하는 고정밀 모드는 스탠포드 Generative Agents 연구에 기반합니다.
2시간 분량의 심층 인터뷰를 바탕으로 생성된 에이전트는
정규화 정확도 83%로 가장 높은 fidelity를 보였습니다.
"""
    )

    st.subheader("3. 본 도구의 방법론")
    st.markdown(
        """
본 도구는 **GPU 파인튜닝(모델 가중치 학습)을 하지 않습니다.** 대신 3단계 파이프라인으로 동작합니다.

**Step A. 분포 학습**
업로드된 실제 응답 데이터(Excel)에서 문항별 경험분포를 추출합니다.
이는 모집단의 응답 경향성에 대한 empirical prior 역할을 합니다.

**Step B. 페르소나 설계**
연령, 성별, 직업 등 인구통계 차원별 분포를 설정합니다.
각 가상 응답자는 이 분포에서 샘플링된 프로필을 부여받습니다.

**Step C. 확률분포 샘플링**
각 페르소나에 대해 LLM으로부터 보기별 선택 확률을 추출한 뒤,
이 분포에서 실제 응답을 샘플링합니다.
주관식 문항은 페르소나 프로필을 조건으로 직접 생성합니다.
"""
    )

    st.subheader("4. 사용 중인 합성 모델 (상세)")
    st.markdown(
        """
본 도구는 외부 상용 LLM API를 호출하여 합성 응답을 생성합니다.
모델 가중치를 직접 학습(파인튜닝)하지 않으며, 프롬프트 엔지니어링 + 확률분포 샘플링 방식입니다.
사용자는 4단계 'AI 선택'에서 제공자(Gemini/Groq/Cloudflare/SambaNova)와 모델을 직접 고를 수 있으며,
선택한 모델이 실제 생성에 사용됩니다.

"""
        + _theory_models_markdown()
        + """
**⑤ 생성 전략 (4종)**

| 전략 | 조건 | 동작 방식 |
|------|------|-----------|
| 학습분포 전략 | 실제 응답 Excel 업로드됨 | 업로드된 데이터의 문항별 경험분포에서 직접 샘플링 (LLM 미사용) |
| 분포추출 전략 | 업로드 없음 (기본) | LLM에 페르소나 프로필을 주고 보기별 선택 확률분포를 추출 → 샘플링 (Prolific Gordon et al., 2026 방식) |
| 정밀생성 전략 | 인터뷰 모드 | 분포추출 전략을 상속, 인터뷰 트랜스크립트 기반 정교한 페르소나 컨텍스트 사용 |
| 주관식 생성 | 주관식 문항 | LLM 배치 호출로 자유 텍스트 직접 생성 |

**⑥ 페르소나 시뮬레이션 원리**
1. 2단계에서 설정한 인구통계 분포(성별/연령대/지역/직업)에서 각 가상 응답자의 프로필을 샘플링
2. 4단계에서 각 프로필을 LLM 프롬프트에 포함 ("당신은 30대 여성 서울 거주 직장인입니다...")
3. 선택형 문항: LLM이 각 보기의 선택 확률을 반환 → 확률에 따라 샘플링
4. 주관식 문항: 프로필을 조건으로 자유 텍스트 직접 생성

**⑦ 토큰 소모 (참고)**
- 응답자 1명당 약 950 토큰 (입력 750 + 출력 200)
- 1,000명 생성 시 약 95만 토큰
- Gemini 무료 등급 일일 한도: 150만 토큰
"""
    )

    st.subheader("5. Nemotron 페르소나 출처 (Phase 1)")
    st.markdown(
        """
본 도구의 페르소나 출처 중 하나는 **Nemotron-Personas-Korea v1.0 (NVIDIA, CC BY 4.0)**입니다.
KOSIS·대법원·국민건강보험공단·농촌경제연구원·네이버 클라우드의 실제 통계를 씨앗으로 합성한
한국인 페르소나 100만 건 중, 계층추출한 **10,000건 발췌본**을 사용합니다.

- **분포 오차**: 셀 기준 최대 0.44%p (통과 기준 ±1%p 이내)
- **대표성의 근거**: 손으로 정한 가중치가 아니라 실측 분포 기반 샘플링(계층추출)이므로,
  패널 구성이 모집단을 닮았다는 근거를 제시할 수 있습니다.
- **주의**: 대표성이 좋아졌다고 응답 정확도가 좋아졌다는 뜻은 아닙니다.
  패널 구성이 모집단을 닮았다는 것과, 그 패널이 실제 사람처럼 응답한다는 것은 별개의 문제입니다.
"""
    )

    st.subheader("6. 응답 동질화·분산 붕괴 문제와 대응 방향")
    st.markdown(
        """
LLM 합성응답자의 가장 큰 약점은 **응답 동질화**입니다. 실제 사람들은 같은 질문에도
다양하게 응답하지만, LLM은 다수 의견(Modal Response) 하나로 과도하게 쏠리고
응답 분산이 붕괴되는 경향이 있습니다.

**근거 — Li 등 (2025, arXiv:2507.02919)**
ANES 실측과 비교한 극단적 동질화 비율(VR < 0.05)은 낙태 이슈에서 실제 40% 대
GPT-4·Llama 405B 80%, 이민 이슈에서 실제 30% 대 LLM 100%에 육박했습니다.
즉, LLM은 실제보다 훨씬 더 한쪽 의견으로 몰립니다.

**대응 방향 (분산 복원 고도화 진행 중)**
- **확률분포 샘플링**: 강제 단일 응답을 금지하고 보기별 선택 확률분포에서 샘플링
- **temperature 조절**: 생성 온도를 조정해 응답 다양성을 확보
- **반최빈값 보정**: 최빈값으로의 쏠림을 완화하는 보정
- **혼합 샘플링**: 여러 샘플링 방식을 혼합해 분산을 복원
"""
    )

    st.subheader("7. 검증 방식")
    st.markdown(
        """
**통계청 자료를 벤치마크**로 사용해 합성응답자의 품질을 재는 검증 체계를 구축 중입니다.
측정 지표는 다음과 같습니다.

- **평균 오차**: 합성 분포와 실측 분포의 문항별 평균 차이
- **SD 비율**: 합성 응답 표준편차 / 실측 표준편차 (1에 가까울수록 분산 복원 양호)
- **변이율(VR, Variation Ratio)**: 최빈값 외 응답 비율 — 동질화 정도를 재는 핵심 지표
- **JSD (Jensen-Shannon Divergence)**: 합성 분포와 실측 분포 사이의 거리
- **소수 의견 재현율**: 실측에 존재하는 소수 의견이 합성 응답에서도 나타나는지 여부
"""
    )

    st.subheader("8. 한계점")
    st.warning(
        "합성응답자는 탐색적·방향성 리서치용이며 인간 실측을 대체할 수 없습니다. "
        "(Pew Research: 평균 12%p 오차)"
    )
    st.markdown(
        """
- **생태학적 타당도 한계**: LLM의 학습 데이터에 없는 새로운 현상이나 급변하는 여론은 정확히 모사하기 어렵습니다.
- **편향 증폭 위험**: 학습 데이터의 편향이 합성 응답에 그대로 반영될 수 있습니다.
- **과적합 주의**: 소수 실제 데이터에 과도하게 맞추면 일반화 성능이 떨어집니다.
- **용도 제한**: 본조사 대체가 아닌, 본조사 **전** 파일럿 검증용으로만 사용해야 합니다.
- **성인만 포함**: 페르소나 발췌본은 19세 이상 성인만 포함하므로, 미성년 대상 조사의 파일럿에는 쓸 수 없습니다.
- **교차 특성 주의**: 직업 배정 시 성별·소득·학력을 독립으로 가정하므로, 교차 특성(예: 특정 성별·학력 조합의 직업 분포)이 실제와 다를 수 있습니다.
"""
    )

    st.subheader("9. 참고 문헌")
    st.markdown(
        """
- Gordon, A. et al. (Prolific, 2026). 합성응답자(synthetic respondents) 분포 추정 연구 (pre-print). 페르소나별 확률분포 추출 방식이 강제 단일 응답 대비 분포 오차 35~48% 감소. (Research Live, 2026-08-24 보도)
- Park et al. Stanford Generative Agents 연구 (정규화 정확도 83%).
- Pew Research Center. 합성응답자와 인간 실측 비교 (평균 12%p 오차).
- Gemini Pro: 1,000개 설문 공개 벤치마크에서 표준 LLM 중 최고 성능 (67%).
- Li, X. et al. (2025). LLM 합성응답자의 응답 동질화 연구 (arXiv:2507.02919). ANES 실측 대비 극단적 동질화 비율(VR < 0.05) — 낙태 이슈 실제 40% vs GPT-4·Llama 405B 80%, 이민 이슈 실제 30% vs LLM 100%에 육박.
"""
    )



@st.dialog("📖 이론적 배경", width="large")
def theory_dialog():
    _render_theory_content()

def _render_product_page():
    """대표성 페이지 — 모델 상세 설명 + 대표성.

    랜딩 네비 '대표성'과 앱 주 메뉴에서 들어온다. 로그인 여부와 무관하게 보인다.
    2026-12-02 지시: 상단을 랜딩페이지 상단(로고 + 메뉴 + 로그인)과 같게 통일하고,
    '← 랜딩으로' 버튼은 없앤다. 상단은 랜딩과 같은 `_render_site_nav('product')`가
    그리고, 현재 페이지인 '대표성' 메뉴만 활성 표시된다.
    """
    _render_site_nav("product")
    # 타이틀 — 랜딩 히어로와 같은 타이포그래피(HTML)
    st.markdown(
        '<div style="padding: 0.4rem 0 0.2rem 0;">'
        '<div style="font-size:2rem; font-weight:800; line-height:1.3; letter-spacing:-0.02em; color:#17242C;">'
        "대표성</div>"
        '<div style="font-size:1.02rem; line-height:1.65; color:#5A6E6B; margin-top:0.6rem;">'
        "모델과 대표성 — 합성응답자가 어떻게 만들어지고, 얼마나 모집단을 닮았는지</div>"
        "</div>",
        unsafe_allow_html=True,
    )
    st.divider()
    # 대표성 요약 — 랜딩 카드와 같은 스타일의 HTML 카드 4개 (폰트·줄 맞춤)
    st.markdown(
        '<div style="font-size:1.35rem; font-weight:800; letter-spacing:-0.02em; color:#17242C; margin:0.4rem 0 0.8rem 0;">'
        "대표성 — 한눈에 보기</div>"
        '<div style="font-size:1rem; line-height:1.65; color:#17242C;">'
        "합성응답자는 <b>본조사 전 파일럿 검증용</b>입니다. 실측을 대체하지 않습니다. "
        "아래 수치는 패널 구성이 모집단을 얼마나 닮았는지, 그리고 응답 분산이 얼마나 복원됐는지를 보여줍니다.</div>",
        unsafe_allow_html=True,
    )
    st.markdown(
        '<div style="display:flex; gap:16px; margin-top:1.1rem;">'
        '<div style="flex:1; background:#FFFFFF; border:1px solid #D8E6DF; border-radius:14px; padding:18px 20px;">'
        '<div style="font-size:13px; font-weight:600; color:#5A6E6B;">페르소나</div>'
        '<div style="font-size:1.7rem; font-weight:800; color:#17242C; margin-top:6px; letter-spacing:-0.02em; white-space:nowrap;">10,000건</div>'
        '<div style="font-size:12px; font-weight:600; color:#176F68; margin-top:8px;">↑ Nemotron 발췌본</div></div>'
        '<div style="flex:1; background:#FFFFFF; border:1px solid #D8E6DF; border-radius:14px; padding:18px 20px;">'
        '<div style="font-size:13px; font-weight:600; color:#5A6E6B;">분포 오차</div>'
        '<div style="font-size:1.7rem; font-weight:800; color:#17242C; margin-top:6px; letter-spacing:-0.02em; white-space:nowrap;">최대 0.44%p</div>'
        '<div style="font-size:12px; font-weight:600; color:#176F68; margin-top:8px;">↑ 셀 기준</div></div>'
        '<div style="flex:1; background:#FFFFFF; border:1px solid #D8E6DF; border-radius:14px; padding:18px 20px;">'
        '<div style="font-size:13px; font-weight:600; color:#5A6E6B;">지역 쿼터</div>'
        '<div style="font-size:1.7rem; font-weight:800; color:#17242C; margin-top:6px; letter-spacing:-0.02em; white-space:nowrap;">17개 시도</div>'
        '<div style="font-size:12px; font-weight:600; color:#176F68; margin-top:8px;">↑ 권역 완화 포함</div></div>'
        '<div style="flex:1; background:#FFFFFF; border:1px solid #D8E6DF; border-radius:14px; padding:18px 20px;">'
        '<div style="font-size:13px; font-weight:600; color:#5A6E6B;">벤치마크</div>'
        '<div style="font-size:1.7rem; font-weight:800; color:#17242C; margin-top:6px; letter-spacing:-0.02em; white-space:nowrap;">KOSIS</div>'
        '<div style="font-size:12px; font-weight:600; color:#176F68; margin-top:8px;">↑ 집계표 기준</div></div>'
        "</div>",
        unsafe_allow_html=True,
    )
    st.markdown(
        "**분산복원 베이스라인** (임시 벤치마크, n=200) — 평균 오차 0.102 · SD 비율 1.018 · "
        "JSD 0.0151 · 소수 의견 재현율 1.00 · 극단 동질화 문항 비율 0.00. "
        "이 벤치마크에서는 분산 붕괴가 관측되지 않았습니다. "
        "단, **대표성이 좋아졌다고 응답 정확도가 좋아졌다는 뜻은 아닙니다.** "
        "패널 구성이 모집단을 닮았다는 것과, 그 패널이 실제 사람처럼 응답한다는 것은 별개의 문제입니다. "
        "(Pew Research: 합성응답자 평균 12%p 오차)"
    )
    st.divider()
    # 캘리브레이션 — 실제 조사와 대조한 검증 기록 (원본: prepanel-docs/calibration-journey.md)
    st.markdown(
        '<div style="font-size:1.35rem; font-weight:800; letter-spacing:-0.02em; color:#17242C; margin:0.4rem 0 0.8rem 0;">'
        "캘리브레이션 — 실제 조사와 대조한 기록</div>"
        '<div style="font-size:1rem; line-height:1.65; color:#17242C;">'
        "합성 응답이 실제 사람 응답과 얼마나 가까운지, 공개된 주간 여론조사 실측과 직접 대조해 측정하고 있습니다. "
        "통과한 수치만 보여주지 않습니다. 틀렸던 기록까지 있는 그대로 공개합니다.</div>",
        unsafe_allow_html=True,
    )
    st.markdown(
        "**검증 방법** — 생성 모델 gemini-3.5-flash-lite 고정 · 회차당 합성 300명(최종 검증은 1,000명) vs 실제 n=1,000~1,001 · "
        "판정선을 측정 전에 먼저 정하고 통과/미달로만 말한다 · 개발셋(2026-11-20 조사)에서 기준을 세우고 "
        "홀드아웃(2026-11-27 조사)에서 검증한다. 한 회차에서만 좋아지는 개선은 과적합으로 본다. "
        "30명 파일럿에서는 평균 MAE 14.7%p였고, 300명으로 늘리자 7.0%p로 줄었다."
    )
    st.markdown(
        "| 검증 회차 | 평균 MAE | Q2 TVD | 1순위 일치 | 판정 |\n"
        "|---|---|---|---|---|\n"
        "| 2026-11-27 조사 베이스라인 | 7.0%p | 25.8%p | 3/5 | 기준 없음 |\n"
        "| 2026-11-27 조사 C2 | 3.4%p | 9.5%p | 4/5 | 통과 |\n"
        "| 2026-11-20 조사 C3 | 3.88%p | 11.8%p | 3/4 | 4/4 통과 |\n"
        "| 2026-11-27 조사 C3 | 5.1%p | 16.5%p | 3/5 | 종합 FAIL |\n"
        "| 2026-11-20 조사 4차 | 3.46%p | 7.83%p | 2/4 | MAE·TVD 통과 |\n"
        "| 2026-11-27 조사 4차 | 4.51%p | 5.83%p | 3/5 | MAE·1순위 미달 |\n"
        "| 2026-11-20 조사 5차 | 2.65%p | 10.5%p | 3/4 | 3개 판정선 PASS |\n"
        "| 2026-11-27 조사 5차 | 3.92%p | 6.8%p | 3/5 | MAE·1순위 미달 |\n"
        "| 2026-11-27 조사 6차 | 3.74%p | 10.2%p | 3/5 | MAE·1순위 미달 |\n"
        "| 2026-11-27 조사 7차 | 2.86%p | 11.2%p | 4/5 | 3/3 PASS |\n"
        "| 2026-11-27 조사 8차 | 3.97%p | 7.2%p | 4/5 | MAE 미달 |\n"
        "| 2026-11-27 조사 8차 재실행 | 3.41%p | 4.5%p | 4/5 | MAE 미달 (0.01%p) |\n"
        "| 2026-11-27 조사 9차 | 4.68%p | 4.2%p | 5/5 | MAE 미달 |\n"
        "| 2026-11-27 조사 10차 · 300명 | 3.18%p | 2.8%p | 5/5 | 3/3 PASS |\n"
        "| 2026-11-27 조사 10차 · 1,000명 | 3.59%p | 5.6%p | 5/5 | MAE 미달 (0.19%p) |\n"
        "| 2026-11-27 조사 11차 · 300명 | 3.34%p | 5.5%p | 4/5 | 3/3 PASS |\n"
        "| 2026-11-27 조사 11차 · 1,000명 | 2.19%p | 3.4%p | 5/5 | 3/3 PASS (최고) |\n"
        "| 2026-11-27 조사 12차 · 300명 | 2.97%p | 6.8%p | 4/5 | 3/3 PASS |\n"
        "| 2026-11-27 조사 13차 · 300명 | 2.70%p | 4.5%p | 4/5 | 3/3 PASS (300명 최고) |\n"
        "| 2026-11-27 조사 14차 · 300명 | 3.19%p | 10.0%p | 5/5 | 3/3 PASS |\n"
        "| 2026-11-27 조사 14차 · 1,000명 | 2.34%p | 3.7%p | 5/5 | 3/3 PASS (685호 최고) |\n"
        "| 2026-11-27 조사 15차 · 300명 | 3.51%p | 11.7%p | 4/5 | 3/3 PASS (Q4 17.3) |\n"
        "| 2026-10-30 조사 비정치 · 11차 300명 | 4.78%p | — | 4/5 | 참고 (판정선 없음) |\n"
        "| 2026-10-30 조사 비정치 · 12차 300명 | 5.44%p | — | 4/5 | 참고 (판정선 없음) |\n"
        "| 2026-10-30 조사 비정치 · 13차 300명 | 3.42%p | — | 4/5 | 3/5 PASS (선언 5개 기준) · Q2 0.3%p·Q4 미달 |\n"
        "| 2026-10-30 조사 비정치 · 15차 300명 | 2.77%p | — | 4/5 | 5/5 PASS (Q1 51.7 · Q2 57.3) |"
    )
    st.markdown(
        "평균 MAE는 문항별 합성 분포와 실제 분포의 차이(절댓값) 평균(%p), Q2 TVD는 정당 지지도 분포 거리, "
        "1순위 일치는 합성 1위 답과 실제 1위 답이 같은 문항 수입니다. 낮을수록 실제와 가깝습니다. "
        "비정치 조사(2026-10-30)는 Q2가 정당 지지도가 아니어서 Q2 TVD를 적지 않았습니다. "
        "11·12차는 판정선을 미리 정하지 않은 참고 회차로 남겼고, 13차는 측정 전에 판정선 5개"
        "(평균 MAE ≤4.5%p · Q1 '오를 것' ≥45% · Q2 ≥55% · 1순위 ≥4/5 · Q3~Q5 악화 없음)를 선언해 3개를 통과했습니다."
    )
    st.markdown(
        "**청소년 조사** — 기준 조사 2024 아동·청소년 인권실태조사 5문항, 학교급 쿼터 적용. "
        "판정선은 평균 MAE ≤ 4.0%p · 1순위 ≥ 4/5 · 평균 TVD ≤ 12.0%p입니다. "
        "표준 조는 장면 생성 2단계(v8·`?ypv=SA`, 파라미터 없이 기본)입니다. "
        "2026년에는 질병관리청 청소년건강행태조사 5문항으로 다른 조사·문항 유형에도 대조했습니다(판정선 미적용). "
        "합성 응답은 실제 아동·청소년의 응답이 아니며, 내부 검증용입니다."
    )
    st.markdown(
        "| 검증 회차 | 평균 MAE | 평균 TVD | 1순위 일치 | 판정 |\n"
        "|---|---|---|---|---|\n"
        "| 1차 300명 | 9.2%p | 18.8%p | 4/5 | MAE·TVD 미달 (중앙값 압착) |\n"
        "| A/B A안 60명 | 7.0%p | — | — | A안 선택 (최상위 질량 31.7%) |\n"
        "| A300 300명 | 6.5%p | 13.3%p | 4/5 | MAE·TVD 미달 |\n"
        "| 3.8-flash 60명 | 9.2%p | 19.1%p | 4/5 | MAE·TVD 미달 |\n"
        "| 장면 2단계(v12) 300명 | 5.05%p | 10.5%p | 5/5 | 탈락 (MAE·안전선·질서선) |\n"
        "| 장면 2단계(v8) 300명 | 4.23%p | 8.78%p | 5/5 | 탈락 (MAE 0.23%p·효과선 경계) |\n"
        "| 장면 2단계(v8) 1,000명 | 4.21%p | 8.73%p | 5/5 | 탈락 (MAE 0.21%p·효과선·질서선 2/3) |\n"
        "| 2026 청소년건강행태 300명 | 5.06%p | — | — | 참고 (별도 조사 5문항 · 4%p 내 2/5) |"
    )
    st.markdown(
        "청소년은 1차 300명에서 극단('매우') 응답을 밀어올리지 못하는 중앙값 압착으로 평균 MAE 9.2%p였고, "
        "A안 300명 6.5%p, 상위 모델 교체(3.8-flash, 60명) 9.2%p로도 판정선에 닿지 못했습니다. "
        "학생 하루의 장면을 먼저 만들고 그 장면을 근거로 분포를 뽑는 '장면 생성 2단계'를 붙인 v8 조에서 "
        "300명 4.23%p·1,000명 4.21%p까지 내려와 1순위 5/5와 평균 TVD 8.73%p를 통과했습니다. "
        "다만 평균 MAE가 판정선(≤4.0%p)에 0.21~0.23%p 못 미치고 효과선(ΔT ≥ +8.0%p)과 질서선(1,000명 2/3)도 "
        "미달해 공식 판정은 여전히 탈락입니다. 남은 손실은 Q1·Q2의 최상위 '매우' 보기 쪽입니다"
        "(1,000명 Q1 '매우' 46.5% vs 실측 59.6%). "
        "다른 조사로 넓히면 오차가 커집니다 — 2026 청소년건강행태조사 5문항 300명은 평균 MAE 5.06%p로 "
        "4%p 안에 든 문항이 2/5였고, 아침식사 결식이 -12.6%p, 우울감은 여학생 격차가 뒤집혔습니다"
        "(여학생 16.8%가 남학생 20.9%보다 낮게). "
        "건강행태처럼 서사 의존도가 높은 문항은 보정이 더 필요합니다."
    )
    st.markdown(
        "**실패와 한계** — 2026-11-27 조사 C3는 종합 FAIL이었습니다. 개발셋(2026-11-20 조사)에서 좋아진 것이 홀드아웃(2026-11-27 조사)에서는 "
        "나빠졌습니다(평균 MAE 3.88 → 5.1%p). 한 회차에만 맞춘 개선은 과적합입니다. "
        "2026-11-20 조사 C3 수정은 Q2 TVD 12.5%p로 판정선(12.0%p)을 0.5%p 넘겨 미달했습니다. "
        "찬반 2개 보기 문항에서는 합성 분포가 50:50 근처로 몰리는 경향이 있습니다. "
        "5차의 Q2 방향 오류(민주 26.0 vs 국힘 30.7, 실제 36 vs 28)는 7차 마진 별도 추출로 풀렸고, "
        "8차·9차는 '잘 모르겠다' 비율이 실제보다 높아 평균 MAE에서 다시 미달했다가 10차 비율 정규화에서 3/3으로 돌아왔습니다. "
        "10차 300명(3.18%p)의 통과는 판정선 여유 0.22%p였고, 같은 코드로 1,000명을 돌리자 3.59%p로 선을 넘었습니다 — "
        "표본을 키우자 문항별 '잘 모르겠다' 목표가 실측보다 낮게 추출되는 편향이 드러났습니다. 11차가 그 목표를 실측 쪽으로 옮겨 "
        "1,000명에서 2.19%p로 통과했고, 12차는 300명에서 2.97%p였습니다. "
        "남은 약점은 비정치 주거 문항이었습니다: 2026-10-30 조사(680호)에서 집값 '오를 것이다'가 11차 38.7%·12차 36.7%(실제 53), "
        "임대료가 48.3·44.7%(실제 66)로 낮았고, 가구·지역·이념 어느 하위집단에서도 30\\~50%에 머물러 "
        "개인 조건화가 아니라 전역 사전확률의 문제로 판정했습니다. "
        "13차는 공표된 거시·주택시장 지표(기준금리·주택매매·전세가격)를 분포추출 프롬프트의 사실 정보로 넣었고, "
        "680호 300명에서 집값 50.7%·임대료 54.7%까지 올라 평균 MAE가 3.42%p로 떨어졌습니다(11차 4.78 · 12차 5.44). "
        "다만 측정 전에 선언한 판정선 5개 중 3개만 통과했습니다 — 평균 MAE·Q1·1순위는 통과, Q2는 목표 55%에 0.3%p 못 미쳤고, "
        "집 소유 문항(Q4)은 11차보다 2.4%p 나빠졌습니다(300명에서 60% 범주의 95% 신뢰구간 ±5.6%p 안). "
        "같은 회차 684호 회귀 300명은 평균 MAE 2.70%p·Q2 TVD 4.5%p·1순위 4/5로 3/3을 지켜 정치 설문 쪽 부작용은 없었습니다. "
        "남은 과제는 임대료의 11.3%p 격차와, 지표 블록이 재테크·자산 문항(Q5)의 1순위를 부동산 쪽으로 끌어당긴 가능성입니다. "
        "685호 14차는 정책 평가 문항(2점 척도)에서 '잘 모르겠다' 비중을 생성 결과 쪽에 맞춰, 300명 3.19%p(13차 3.47) · 1,000명 2.34%p로 3/3을 통과했습니다"
        "(1,000명 기준 685호 최저). 문항별로는 Q3 경제 정책 0.53%p · Q2 정당 지지 1.06%p까지 내려갔습니다. "
        "남은 한계였던 Q4 부동산 정책 문항은 15차에서 정책 수행 평가 유형의 관심도 티어 상한이 제 목표치 아래로 눌리지 않게 고쳐, "
        "같은 300명 생성에서 17.3%p까지 올라 실측에 가까워졌습니다(13차 15.3 → 14차 1,000명 13.9). "
        "14차 300명에서 Q2 무당 비중이 33.3%까지 올라 MAE 2.86%p로 나빠졌던 것은 규칙 변경이 아니라 표 셀가중 추출의 회차 변동이었고, "
        "1,000명에서 적용 24.6%·MAE 1.06%p로 정상 범위에 돌아왔습니다."
    )
    st.markdown(
        "**실전 실행 사례** — 2026-12-06 서울대공원 만족도 조사 33문항(다중선택 10·주관식 5·단일선택 9·리커트 9)을 "
        "60명으로 끝까지 돌렸습니다. 12배치 모두 재시도 0회·미매칭 질량 0.000·유효 응답 100%였고, "
        "프리테스트 진단은 천장효과 2건(Q31 '있음' 88.3%·Q39 '동의함' 85.0%, 임계 85%)만 짚었습니다. "
        "합성 응답이므로 실제 조사 전 문항 점검용입니다."
    )
    st.markdown(
        "**다음 검증** — 다음 주간 조사(685호 다음 호)를 발표 후 홀드아웃으로 검증합니다. "
        "부동산 정책 문항에서 '잘 모르겠다'를 더 남기는 보정은 다음 회차에 확인하고, "
        "13차 거시·주택시장 지표 블록을 전망 문항으로 좁히는지도 함께 봅니다. "
        "새 검증 결과가 나오면 이 페이지의 수치도 함께 갱신합니다."
    )
    # 서브 메뉴: 기존 조사와 결과 비교 페이지로 이동
    if st.button("기존 조사와 결과 비교 보기 →", key="btn_product_to_benchmark", use_container_width=True):
        st.session_state["show_product"] = False
        st.session_state["show_benchmark"] = True
        st.query_params.clear()
        st.rerun()
    st.divider()
    # 모델 상세 설명 (이론적 배경 본문 재사용)
    _render_theory_content()


def _render_benchmark_page():
    """기존 조사와 결과 비교 페이지 — 합성 응답 vs 공개 주간 여론조사 실측 문항별 대조.

    모델 대표성 페이지의 서브 메뉴로 들어온다. 로그인 여부와 무관하게 보인다.
    비교 대상 조사의 수행 기관명은 페이지에 노출하지 않는다.
    수치는 5차 검증 비교표(문항별 시트)에서 가져온 값이다.
    """
    # 상단: 뒤로(모델 대표성으로) + 앱으로/로그인 — 양쪽 버튼을 같은 너비·같은 높이로 맞춤
    c_back, c_spacer, c_go = st.columns([1, 4, 1], vertical_alignment="center")
    with c_back:
        if st.button("← 대표성", key="btn_benchmark_back_product", use_container_width=True):
            st.session_state["show_benchmark"] = False
            st.session_state["show_product"] = True
            st.query_params.clear()
            st.rerun()
    with c_go:
        if is_code_verified():
            if st.button("앱으로 →", key="btn_benchmark_go_app", use_container_width=True):
                st.session_state["show_benchmark"] = False
                st.query_params.clear()
                st.rerun()
        else:
            if st.button("로그인", key="btn_benchmark_login", use_container_width=True):
                _enter_app()
    # 타이틀 — 모델 대표성 페이지와 같은 타이포그래피(HTML)
    st.markdown(
        '<div style="padding: 0.4rem 0 0.2rem 0;">'
        '<div style="font-size:2rem; font-weight:800; line-height:1.3; letter-spacing:-0.02em; color:#17242C;">'
        "기존 조사와 결과 비교</div>"
        '<div style="font-size:1.02rem; line-height:1.65; color:#5A6E6B; margin-top:0.6rem;">'
        "합성 응답 300명과 공개 주간 여론조사 실측을 문항별로 대조한 결과</div>"
        "</div>",
        unsafe_allow_html=True,
    )
    st.divider()
    st.markdown(
        "비교 대상은 공개된 주간 여론조사의 실측 결과입니다. 조사 수행 기관명은 공개하지 않습니다. "
        "합성 응답은 5차 검증 빌드 기준 300명, 실측은 조사별 n=1,000~1,001명입니다. "
        "차이는 합성 응답에서 실측을 뺀 값(%p)입니다. 1순위 일치는 합성 1위 답과 실제 1위 답이 같은지 여부입니다."
    )
    # 2026-11-20 조사 (4문항)
    st.markdown(
        '<div style="font-size:1.35rem; font-weight:800; letter-spacing:-0.02em; color:#17242C; margin:0.4rem 0 0.8rem 0;">'
        "2026-11-20 조사 — 4문항</div>"
        '<div style="font-size:1rem; line-height:1.65; color:#17242C;">'
        "평균 MAE 2.65%p · Q2 TVD 10.5%p · 1순위 일치 3/4</div>",
        unsafe_allow_html=True,
    )
    st.markdown("**Q1 · 직무 평가** — MAE 2.6 / TVD 3.8 · 1순위 일치 ✓")
    st.markdown(
        "| 보기 | 기존 조사(%) | 합성 응답(%) | 차이(%p) |\n"
        "|---|---|---|---|\n"
        "| 잘못하고 있다 | 49 | 47.7 | -1.3 |\n"
        "| 잘하고 있다 | 40 | 38.0 | -2.0 |\n"
        "| 어느 쪽도 아니다 / 잘 모르겠다(의견 유보) | 10 | 14.3 | +4.3 |"
    )
    st.markdown("**Q2 · 정당 지지도** — MAE 3.0 / TVD 10.5 · 1순위 불일치 ✗ (합성 1위 국민의힘, 실제 1위 더불어민주당)")
    st.markdown(
        "| 보기 | 기존 조사(%) | 합성 응답(%) | 차이(%p) |\n"
        "|---|---|---|---|\n"
        "| 더불어민주당 | 36 | 26.0 | -10.0 |\n"
        "| 국민의힘 | 28 | 30.7 | +2.7 |\n"
        "| 지지하는 정당 없다 / 잘 모르겠다 | 28 | 32.7 | +4.7 |\n"
        "| 조국혁신당 | 3 | 4.0 | +1.0 |\n"
        "| 개혁신당 | 2 | 3.3 | +1.3 |\n"
        "| 진보당 | 1 | 1.7 | +0.7 |\n"
        "| 이외 정당/단체 | 1 | 1.7 | +0.7 |"
    )
    st.markdown("**Q3 · 선거 기대(견제/지원)** — MAE 2.2 / TVD 3.3 · 1순위 일치 ✓")
    st.markdown(
        "| 보기 | 기존 조사(%) | 합성 응답(%) | 차이(%p) |\n"
        "|---|---|---|---|\n"
        "| 현 정부를 견제하기 위해 야당 후보가 많이 당선돼야 한다 | 47 | 43.7 | -3.3 |\n"
        "| 현 정부를 지원하기 위해 여당 후보가 많이 당선돼야 한다 | 37 | 39.0 | +2.0 |\n"
        "| 잘 모르겠다(의견 유보) | 16 | 17.3 | +1.3 |"
    )
    st.markdown("**Q4 · 경기 전망** — MAE 2.8 / TVD 5.5 · 1순위 일치 ✓")
    st.markdown(
        "| 보기 | 기존 조사(%) | 합성 응답(%) | 차이(%p) |\n"
        "|---|---|---|---|\n"
        "| 나빠질 것 | 38 | 37.0 | -1.0 |\n"
        "| 비슷할 것 | 30 | 29.0 | -1.0 |\n"
        "| 좋아질 것 | 26 | 23.0 | -3.0 |\n"
        "| 잘 모르겠다(의견 유보) | 5 | 11.0 | +6.0 |"
    )
    st.divider()
    # 2026-11-27 조사 (5문항)
    st.markdown(
        '<div style="font-size:1.35rem; font-weight:800; letter-spacing:-0.02em; color:#17242C; margin:0.4rem 0 0.8rem 0;">'
        "2026-11-27 조사 — 5문항</div>"
        '<div style="font-size:1rem; line-height:1.65; color:#17242C;">'
        "평균 MAE 3.92%p · Q2 TVD 6.8%p · 1순위 일치 3/5</div>",
        unsafe_allow_html=True,
    )
    st.markdown("**Q1 · 직무 평가** — MAE 1.6 / TVD 2.3 · 1순위 일치 ✓")
    st.markdown(
        "| 보기 | 기존 조사(%) | 합성 응답(%) | 차이(%p) |\n"
        "|---|---|---|---|\n"
        "| 잘못하고 있다 | 50 | 49.0 | -1.0 |\n"
        "| 잘하고 있다 | 41 | 39.7 | -1.3 |\n"
        "| 어느 쪽도 아니다 / 잘 모르겠다(의견 유보) | 9 | 11.3 | +2.3 |"
    )
    st.markdown("**Q2 · 정당 지지도** — MAE 2.0 / TVD 6.8 · 1순위 불일치 ✗ (합성 1위 국민의힘, 실제 1위 더불어민주당)")
    st.markdown(
        "| 보기 | 기존 조사(%) | 합성 응답(%) | 차이(%p) |\n"
        "|---|---|---|---|\n"
        "| 더불어민주당 | 37 | 30.7 | -6.3 |\n"
        "| 국민의힘 | 30 | 34.7 | +4.7 |\n"
        "| 지지하는 정당 없다 / 잘 모르겠다 | 26 | 26.0 | 0.0 |\n"
        "| 조국혁신당 | 4 | 4.3 | +0.3 |\n"
        "| 개혁신당 | 2 | 3.0 | +1.0 |\n"
        "| 이외 정당/단체 | 1 | 1.3 | +0.3 |\n"
        "| 진보당 | 1 | 0.0 | -1.0 |"
    )
    st.markdown("**Q3 · 계엄 관련 인식** — MAE 8.9 / TVD 13.3 · 1순위 일치 ✓")
    st.markdown(
        "| 보기 | 기존 조사(%) | 합성 응답(%) | 차이(%p) |\n"
        "|---|---|---|---|\n"
        "| 내란이다 | 57 | 43.7 | -13.3 |\n"
        "| 내란이 아니다 | 31 | 32.0 | +1.0 |\n"
        "| 잘 모르겠다(의견 유보) | 12 | 24.3 | +12.3 |"
    )
    st.markdown("**Q4 · 판결 평가** — MAE 4.0 / TVD 6.0 · 1순위 일치 ✓")
    st.markdown(
        "| 보기 | 기존 조사(%) | 합성 응답(%) | 차이(%p) |\n"
        "|---|---|---|---|\n"
        "| 잘못된 판결이다 | 46 | 40.0 | -6.0 |\n"
        "| 잘된 판결이다 | 31 | 35.0 | +4.0 |\n"
        "| 잘 모르겠다(의견 유보) | 23 | 25.0 | +2.0 |"
    )
    st.markdown("**Q5 · 찬반 문항** — MAE 3.1 / TVD 4.7 · 1순위 불일치 ✗ (합성 1위 찬성한다, 실제 1위 반대한다)")
    st.markdown(
        "| 보기 | 기존 조사(%) | 합성 응답(%) | 차이(%p) |\n"
        "|---|---|---|---|\n"
        "| 반대한다 | 42 | 38.0 | -4.0 |\n"
        "| 찬성한다 | 35 | 39.7 | +4.7 |\n"
        "| 잘 모르겠다(의견 유보) | 23 | 22.3 | -0.7 |"
    )
    st.divider()
    st.markdown(
        "이 페이지는 합성응답자의 검증 기록입니다. 합성 응답은 본조사 전 파일럿 검증용이며 실측을 대체하지 않습니다. "
        "새 검증 결과가 나오면 이 페이지의 수치도 함께 갱신합니다."
    )


def _render_update_log_page():
    """업데이트 기록 페이지 — UPDATE_LOG.md 내용을 별도 페이지로 보여준다.

    Streamlit Cloud 배포 환경에서도 레포 파일이 함께 배포되므로
    app.py와 같은 디렉터리의 UPDATE_LOG.md를 직접 읽는다.
    """
    st.header("업데이트 기록")
    st.caption("PrePanel 변경 이력")
    log_path = Path(__file__).parent / "UPDATE_LOG.md"
    try:
        text = log_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        st.info("업데이트 기록이 없습니다.")
        return
    except OSError:
        st.info("업데이트 기록을 불러오지 못했습니다.")
        return
    st.markdown(text)


def current_model() -> str:
    override = (store.get("model_override") or "").strip()
    if override:
        return override
    provider = store.get("provider")
    selected = (store.get(f"model_select_{provider}") or "").strip()
    if selected:
        return selected
    return get_provider(provider).default_model


# ----------------------------------------------------------------------------
# 사이드바
# ----------------------------------------------------------------------------
def _metrix_ci_b64() -> str:
    """메트릭스 CI PNG를 base64로 인코딩 (사이드바 표시용)."""
    import base64
    from pathlib import Path
    p = Path(__file__).parent / "assets" / "metrix_ci.png"
    if p.exists():
        return base64.b64encode(p.read_bytes()).decode("ascii")
    return ""


# 사이드바 밝은 회색 배경(#E4F2ED, 테마 secondary 배경색) + 어두운 텍스트
st.markdown(
    """
    <style>
    [data-testid="stSidebar"] {
        background: #E4F2ED;
    }
    [data-testid="stSidebar"] * {
        color: #17242C !important;
    }
    /* 사이드바 알림 박스(success/warning/info/error)는 밝은 배경이라 글씨를 검정으로 */
    [data-testid="stSidebar"] [data-testid="stAlert"] [data-testid="stMarkdownContainer"] *,
    [data-testid="stSidebar"] [data-testid="stAlert"] p {
        color: #1e293b !important;
    }
    [data-testid="stSidebar"] .stCaption {
        color: #6B7280 !important;
    }
    [data-testid="stSidebar"] input {
        background-color: #FFFFFF !important;
        color: #17242C !important;
        border: 1px solid #D1D1D6 !important;
    }
    [data-testid="stSidebar"] button {
        background-color: #FFFFFF !important;
        color: #17242C !important;
        border: 1px solid #D1D1D6 !important;
    }
    [data-testid="stSidebar"] button:hover {
        background-color: #D2E8E0 !important;
        border-color: #9CA3AF !important;
    }
    /* 현재 프로젝트 버튼(primary): 차콜 배경 + 흰 텍스트 */
    [data-testid="stSidebar"] [data-testid="stBaseButton-primary"] {
        background-color: #176F68 !important;
        color: #FFFFFF !important;
        border-color: #176F68 !important;
    }
    [data-testid="stSidebar"] [data-testid="stBaseButton-primary"] * {
        color: #FFFFFF !important;
    }
    [data-testid="stSidebar"] [data-testid="stBaseButton-primary"]:hover {
        background-color: #115750 !important;
        border-color: #115750 !important;
    }
    [data-testid="stSidebar"] [data-baseweb="radio"] div {
        color: #17242C !important;
    }
    /* 선택된 라디오 버튼 강조색: 밝은 파랑 */
    [data-testid="stSidebar"] [data-baseweb="radio"] [aria-checked="true"] > div:first-child {
        border-color: #176F68 !important;
        background-color: #176F68 !important;
    }
    [data-testid="stSidebar"] [data-baseweb="radio"] [aria-checked="true"] > div:first-child > div {
        background-color: #FFFFFF !important;
    }
    /* 포커스 강조색: 차콜 */
    [data-testid="stSidebar"] input:focus {
        border-color: #176F68 !important;
        box-shadow: 0 0 0 1px #176F68 !important;
    }
    [data-testid="stSidebar"] .stExpander {
        background-color: #FFFFFF !important;
        border: 1px solid #D1D1D6 !important;
    }
    [data-testid="stSidebar"] details {
        background-color: #FFFFFF !important;
    }
    [data-testid="stSidebar"] details summary {
        background-color: transparent !important;
        color: #17242C !important;
    }
    [data-testid="stSidebar"] details summary:hover {
        background-color: #D2E8E0 !important;
    }
    [data-testid="stSidebar"] hr {
        border-color: #D1D1D6 !important;
    }
    [data-testid="stSidebar"] details summary svg {
        fill: #17242C !important;
        color: #17242C !important;
    }
    [data-testid="stSidebar"] input::placeholder {
        color: #888888 !important;
        opacity: 1 !important;
    }
    /* 사이드바 비밀번호 입력칸: 전체 흰색 (React Aria 구조 기준) */
    [data-testid="stSidebar"] [data-testid="stTextInputRootElement"],
    [data-testid="stSidebar"] [data-testid="stTextInputRootElement"] > div,
    [data-testid="stSidebar"] [data-testid="stTextInputRootElement"] div {
        background-color: #FFFFFF !important;
        background: #FFFFFF !important;
    }
    [data-testid="stSidebar"] [data-testid="stTextInputField"] {
        background-color: #FFFFFF !important;
        background: #FFFFFF !important;
        color: #000000 !important;
        border: none !important;
        box-shadow: none !important;
    }
    [data-testid="stSidebar"] [data-testid="stTextInputField"]::placeholder {
        color: #999999 !important;
        opacity: 1 !important;
    }
    [data-testid="stSidebar"] [data-testid="stTextInputField"]:focus {
        outline: none !important;
        box-shadow: none !important;
    }
    /* 눈 아이콘 버튼: 흰 배경 + 검정 테두리 + 검정 아이콘 */
    [data-testid="stSidebar"] [data-testid="stTextInputRootElement"] button {
        background-color: #FFFFFF !important;
        background: #FFFFFF !important;
        border: 1px solid #000000 !important;
        border-radius: 4px !important;
    }
    [data-testid="stSidebar"] [data-testid="stTextInputRootElement"] button:hover {
        background-color: #F0F0F0 !important;
        background: #F0F0F0 !important;
    }
    [data-testid="stSidebar"] [data-testid="stTextInputRootElement"] button svg,
    [data-testid="stSidebar"] [data-testid="stTextInputRootElement"] button span,
    [data-testid="stSidebar"] [data-testid="stTextInputRootElement"] button div {
        fill: #000000 !important;
        color: #000000 !important;
        background-color: transparent !important;
        background: transparent !important;
    }
    [data-testid="stSidebar"] [data-testid="stWidgetLabel"] p,
    [data-testid="stSidebar"] label {
        color: #17242C !important;
    }
    [data-testid="stSidebar"] [data-baseweb="select"] > div {
        background-color: #FFFFFF !important;
        color: #17242C !important;
        border-color: #D1D1D6 !important;
    }
    [data-testid="stSidebar"] [data-baseweb="select"] span {
        color: #17242C !important;
    }
    /* AI 제공자 선택칸과 화살표: 흰 배경 + 검정 표시 */
    [data-testid="stSidebar"] .st-key-provider_select [data-baseweb="select"] > div,
    [data-testid="stSidebar"] .st-key-provider_select [role="combobox"],
    [data-testid="stSidebar"] .st-key-provider_select [role="combobox"] > div,
    [data-testid="stSidebar"] .st-key-provider_select button,
    [data-testid="stSidebar"] .st-key-provider_select button:hover,
    [data-testid="stSidebar"] .st-key-provider_select input {
        background: #FFFFFF !important;
        color: #000000 !important;
        border-color: #D1D1D6 !important;
    }
    [data-testid="stSidebar"] .st-key-provider_select [data-baseweb="select"] *,
    [data-testid="stSidebar"] .st-key-provider_select [role="combobox"] *,
    [data-testid="stSidebar"] .st-key-provider_select button * {
        color: #000000 !important;
    }
    [data-testid="stSidebar"] .st-key-provider_select svg {
        color: #000000 !important;
        fill: #000000 !important;
    }
    /* 프로젝트 선택칸: 흰 배경 + 검정 텍스트/아이콘 */
    .st-key-project_selector [data-baseweb="select"] > div,
    .st-key-project_selector [role="combobox"] {
        background-color: #FFFFFF !important;
        color: #000000 !important;
        border-color: #D1D1D6 !important;
    }
    .st-key-project_selector [data-baseweb="select"] *,
    .st-key-project_selector [role="combobox"] * {
        color: #000000 !important;
    }
    .st-key-project_selector input {
        background-color: #FFFFFF !important;
        border: none !important;
    }
    .st-key-project_selector button {
        background-color: #FFFFFF !important;
        border-left: 1px solid #D1D1D6 !important;
        color: #000000 !important;
    }
    .st-key-project_selector button:hover {
        background-color: #F0F0F0 !important;
    }
    .st-key-project_selector svg {
        color: #000000 !important;
        fill: #000000 !important;
    }
    /* 카드 내부 접이식 메뉴는 별도 카드 테두리 없이 표시 */
    .st-key-ai_settings_card [data-testid="stExpander"] details,
    .st-key-project_management_card [data-testid="stExpander"] details {
        border: none !important;
        background: transparent !important;
        box-shadow: none !important;
    }
    .st-key-ai_settings_card [data-testid="stExpander"] details summary,
    .st-key-project_management_card [data-testid="stExpander"] details summary {
        padding-left: 0.25rem;
        padding-right: 0.25rem;
    }
    /* 단계 진행 메뉴: 완료(초록), 현재(파랑), 예정(회색) 삼각형 */
    [data-testid="stSidebar"] [class*="st-key-step_nav_"] button {
        background: transparent !important;
        border: none !important;
        border-radius: 6px !important;
        justify-content: flex-start !important;
        min-height: 32px;
        padding: 4px 8px !important;
        gap: 10px;
        box-shadow: none !important;
    }
    [data-testid="stSidebar"] [class*="st-key-step_nav_"] button::before {
        content: "▼";
        font-size: 22px;
        line-height: 1;
        flex-shrink: 0;
    }
    [data-testid="stSidebar"] [class*="st-key-step_nav_"] button > div {
        flex: 0 1 auto !important;
        width: auto !important;
        text-align: left !important;
        justify-content: flex-start !important;
        margin: 0 !important;
    }
    [data-testid="stSidebar"] [class*="st-key-step_nav_"] button p {
        text-align: left !important;
        font-size: 15px !important;
        font-weight: 600 !important;
        color: #17242C !important;
    }
    [data-testid="stSidebar"] [class*="st-key-step_nav_complete_"] button::before {
        color: #39BCA7 !important;
    }
    [data-testid="stSidebar"] [class*="st-key-step_nav_current_"] button::before {
        color: #176F68 !important;
    }
    [data-testid="stSidebar"] [class*="st-key-step_nav_upcoming_"] button::before {
        color: #6B7280 !important;
    }
    [data-testid="stSidebar"] [class*="st-key-step_nav_current_"] button {
        background: rgba(57, 188, 167, 0.15) !important;
    }
    [data-testid="stSidebar"] [class*="st-key-step_nav_"] button:hover {
        background: rgba(0, 0, 0, 0.06) !important;
    }
    /* 결과 요약: 긴 날짜와 모델 이름도 생략 없이 표시 */
    .st-key-results_summary [data-testid="stMarkdownContainer"] p {
        font-size: 18px !important;
        line-height: 1.5 !important;
        white-space: normal !important;
        overflow: hidden !important;
        text-overflow: clip !important;
        overflow-wrap: anywhere;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

# ----------------------------------------------------------------------------
# 레이아웃 개편 (2026-11-23, 이사님 결정)
# - 사이드바 제거 → 상단 헤더 + 1~5단계 진행 표시 + 5개 섹션을 한 페이지에 쌓기 (A안)
# - 첫 화면은 인덱스 랜딩페이지, 로그인하면 앱이 나오는 Qualtrics 방식
# - 색상: 딥틸·민트 톤 (primary #176F68, accent #39BCA7, 배경 #F8F9F6, 본문 #17242C, 테마는 .streamlit/config.toml 참조)
# 이 파일은 app.py에 합치는 조각(splice)용이다. 직접 실행하지 않는다.
# ----------------------------------------------------------------------------
# 프로젝트 저장소 설정 (기존 사이드바에서 이동)
# ----------------------------------------------------------------------------
_storage_label = "💻 로컬 (리부트 시 삭제됨)"
_project_store = ProjectStore()

# 목록·메타 조회 캐시 (2026-12-05): Streamlit은 위젯 조작·재연결마다
# 스크립트를 다시 실행한다. 그때마다 시트를 읽으면 분당 읽기 한도(429)를
# 순식간에 소모해 앱이 로컬 폴백으로 떨어지고, 그 상태에서 생성하면
# 결과가 시트에 저장되지 않는다. 몇 초캐시로 읽기 횟수를 크게 줄인다.
PROJECTS_CACHE_TTL = 20.0
_PROJECTS_CACHE_KEY = "_projects_list_cache_v1"


def _cached_list_projects(force: bool = False) -> list[dict]:
    """프로젝트 목록을 세션에 잠시 캐시한다(기본 20초).

    force=True면 즉시 다시 읽고 캐시를 갱신한다(생성·삭제·이름변경·저장 뒤).
    """
    import time as _time
    now = _time.time()
    if not force:
        hit = st.session_state.get(_PROJECTS_CACHE_KEY)
        if (isinstance(hit, tuple) and len(hit) == 2
                and now - hit[0] < PROJECTS_CACHE_TTL):
            return hit[1]
    try:
        data = _project_store.list_projects()
    except Exception:
        data = st.session_state.get(_PROJECTS_CACHE_KEY, (0, []))[1]
    st.session_state[_PROJECTS_CACHE_KEY] = (now, data)
    return data


def _invalidate_projects_cache() -> None:
    st.session_state.pop(_PROJECTS_CACHE_KEY, None)


if SheetsProjectStore.is_configured():
    try:
        # 연결 테스트는 새 세션에서 한 번만 한다. 매 rerun마다 하면
        # 읽기 한도를 그 테스트만으로도 소모한다.
        if not st.session_state.get("_sheets_probe_ok"):
            _sheets_store = SheetsProjectStore()
            _sheets_store.list_projects()
            st.session_state["_sheets_probe_ok"] = True
        _storage_label = "☁️ Google Sheets"
    except Exception as e:
        # Sheets 연결 실패 시 로컬로 폴백하고 경고 표시
        # 로그인 전 랜딩에서는 경고를 숨기고, 로그인 후에만 표시한다.
        if is_code_verified():
            st.warning(
                f"⚠️ Google Sheets 연결 실패로 로컬 저장소를 사용합니다. "
                f"({str(e)[:100]})"
            )
    # C-1 저장소 플립 수정: 백엔드를 매 rerun마다 통째로 갈아끼우지 않는다.
    # HybridProjectStore는 Sheets·로컬 목록을 합집합으로 보여주므로, 429로
    # Sheets가 잠시 끊긴 동안 로컬에 만든 프로젝트가 복구 후 목록에서
    # 사라지지 않는다. Sheets 미복구 시에도 로컬 목록은 계속 보인다.
    # (상세: MECHANISM_C.md, core/hybrid_projects.py)
    _project_store = HybridProjectStore(
        primary_factory=SheetsProjectStore, fallback=ProjectStore())


def _is_project_list_degraded() -> bool:
    """마지막 프로젝트 목록 조회가 불완전했는지(429 등 주 저장소 장애) 반환.
    HybridProjectStore가 아니면 목록은 완전한 것으로 본다.

    주의: test_save_429의 선택 블록 샌드박스가 이 함수 소스만 따로
    exec하므로, 본문은 다른 모듈 전역 이름에 의존하지 않게 둔다.
    인자 버전이 필요하면 _create_first_project() 안의 인라인 판정을 쓸 것.
    """
    fn = getattr(_project_store, "is_list_degraded", None)
    try:
        return bool(fn()) if callable(fn) else False
    except Exception:
        return False


def _is_state_effectively_empty(state: dict) -> bool:
    """저장하려는 상태에 사용자 작업 내용이 전혀 없는지 반환.
    페르소나 기본값만으로는 내용이 있다고 보지 않는다 — 문항·쿼터·
    학습 결과·생성 결과 중 하나라도 있으면 비어 있지 않다."""
    if not isinstance(state, dict):
        return True
    if state.get("questions"):
        return False
    if state.get("transcripts"):
        return False
    if state.get("learned"):
        return False
    if state.get("results_df") is not None:
        return False
    if state.get("gen_meta"):
        return False
    if state.get("nemotron_quotas"):
        return False
    return True


def _save_current_project() -> str:
    """현재 프로젝트를 저장한다. 저장 결과를 상태 문자열로 반환한다.

    - "ok": 저장 성공 (저장 지점 _last_saved_fp/_last_saved_at 갱신)
    - "degraded": Sheets 저장 실패(429 등) 후 로컬 폴백에 임시 저장됨.
      다음 저장 때 HybridProjectStore가 Sheets 행으로 되돌린다(동기화).
      저장 지점을 갱신하지 않으므로 자동 저장이 복구 후 다시 시도한다.
    - "failed": 주·로컬 모두 실패. 저장 지점 미갱신 + 에러 표시.
    - "conflict": 다른 세션이 더 최근에 저장한 프로젝트라 덮어쓰지 않음.
      (시트 데이터는 그대로, 새로고침 후 다시 저장해야 한다.)
    - "blocked": 빈 상태로 기존 행을 덮어쓰지 않도록 저장 중단.
    - "no-project": 저장할 프로젝트가 없음.
    """
    pid = store.get("project_id")
    if not pid:
        return "no-project"
    state = {k: store.get(k) for k in PROJECT_STATE_KEYS}
    # 모델 선택도 저장
    prov_id = store.get("provider")
    state["model_select"] = store.get(f"model_select_{prov_id}")
    # 빈 상태 덮어쓰기 방지: 저장하려는 상태가 비어 있고 마지막으로
    # 저장된(또는 불러온) 상태가 비어 있지 않았다면, stale한 빈 상태로
    # 기존 행을 지우지 않고 저장을 중단한다.
    if _is_state_effectively_empty(state):
        saved_fp = st.session_state.get("_last_saved_fp")
        if saved_fp and saved_fp != _state_fingerprint(state):
            st.warning(
                "저장을 중단했습니다: 현재 상태가 비어 있어 기존 프로젝트 "
                "내용을 덮어쓰지 않았습니다. 페이지를 새로고침해 저장된 "
                "내용을 다시 불러온 뒤 저장해 주세요."
            )
            return "blocked"
        if not saved_fp:
            # 저장 지점 기록이 없으면 저장본을 직접 확인한다.
            # (조회 실패 시에는 확인할 방법이 없으므로 저장을 막지 않는다.)
            try:
                existing = _project_store.load_project(pid)
            except Exception:
                existing = None
            if existing and not _is_state_effectively_empty(existing):
                st.warning(
                    "저장을 중단했습니다: 현재 상태가 비어 있어 기존 프로젝트 "
                    "내용을 덮어쓰지 않았습니다. 페이지를 새로고침해 저장된 "
                    "내용을 다시 불러온 뒤 저장해 주세요."
                )
                return "blocked"
    try:
        _base_at = st.session_state.get("_base_updated_at")
        _project_store.save_project(pid, state, base_updated_at=_base_at)
    except StaleWriteError as e:
        # 다른 세션이 더 최근에 저장한 프로젝트를 낡은 상태로 덮어쓰려는
        # 경우 — 데이터를 건드리지 않고 중단한다. 로컬 임시 저장으로
        # 숨기면 두 세션의 결과가 섞이므로 그대로 알린다.
        msg = (f"저장을 중단했습니다: 다른 세션이 더 최근({e.saved_at})에 "
               f"저장했습니다. 이 탭의 내용은 {e.base_at} 시점입니다. "
               "페이지를 새로고침해 최신 내용을 불러온 뒤 다시 저장해 주세요.")
        st.session_state["_save_error"] = msg
        st.session_state.pop("_save_degraded", None)
        st.session_state.pop("_save_degraded_msg", None)
        st.error(msg)
        return "conflict"
    except Exception as e:
        # 주·로컬 모두 실패 — 저장된 것처럼 보이면 안 된다.
        msg = (f"저장 실패 — 다시 시도해 주세요. "
               f"({type(e).__name__}: {str(e)[:100]})")
        st.session_state["_save_error"] = msg
        st.session_state.pop("_save_degraded", None)
        st.session_state.pop("_save_degraded_msg", None)
        st.error(msg)
        return "failed"
    if getattr(_project_store, "last_save_degraded", False):
        # Sheets 실패 → 로컬 임시 저장. 복구 후 자동 동기화되지만,
        # Sheets에 아직 안 올라갔으므로 저장 완료로 표시하지 않는다.
        msg = ("Sheets 저장 실패(429) — 로컬에 임시 저장했습니다. "
               "연결이 복구되면 다음 저장 때 자동으로 동기화됩니다.")
        st.session_state["_save_degraded"] = True
        st.session_state["_save_degraded_msg"] = msg
        st.session_state.pop("_save_error", None)
        st.warning(msg)
        return "degraded"
    # 성공 시에만 저장 지점을 갱신한다.
    st.session_state.pop("_save_error", None)
    st.session_state.pop("_save_degraded", None)
    st.session_state.pop("_save_degraded_msg", None)
    st.session_state["_last_saved_pid"] = pid
    st.session_state["_last_saved_at"] = _fmt_kst_now()
    # 이 시각은 앱이 KST로 찍은 값이다. 시트에서 읽어온 updated_at과는
    # 출처가 다르므로 표시 시 'KST'를 붙인다 (B-2).
    st.session_state["_last_saved_at_kst"] = True
    st.session_state["_last_saved_fp"] = _state_fingerprint(state)
    st.session_state["_saved_this_session"] = True
    # 다음 저장의 덮어쓰기 감지 기준: 방금 시트에 쓴 updated_at.
    # 저장소가 알려주지 않으면 시트 메타를 한 번 읽어 확인한다.
    _saved_at = getattr(_project_store, "last_saved_at", None)
    if not _saved_at:
        try:
            _saved_at = (_project_store.get_meta(pid) or {}).get("updated_at")
        except Exception:
            _saved_at = None
    if _saved_at:
        st.session_state["_base_updated_at"] = _saved_at
    return "ok"


def _load_project_to_store(pid: str):
    state = _project_store.load_project(pid)
    # 기존 상태 초기화 후 불러오기 (없는 키는 기본값)
    defaults = {
        "questions": [],
        "persona_dims": {k: dict(v) for k, v in DEFAULT_PERSONA.items()},
        "persona_source": "nemotron",
        "nemotron_quotas": None,
        "nemotron_quota_mode": "ratio",
        "nemotron_count_quotas": None,
        "nemotron_region_level": "region",
        "nemotron_facets": None,
        "youth_dims": None,
        "transcripts": [],
        "use_precision": False,
        "learned": None,
        "learned_file": None,
        "results_df": None,
        "gen_meta": None,
        "gen_estimation": None,
        "gen_execution": None,
        # C3 워커 D: 저장된 n이 없으면 None으로 둔다. 2단계 교차쿼터 표는
        # 그 경우 기준 인원 300명으로 표시하고, 4단계 입력 기본값은 30이다.
        "n": None,
        "provider": "gemini",
        # PPI 보정 결과(5단계) — 저장된 것이 없으면 빈 dict로 복원해
        # 다른 프로젝트의 보정 수치가 남지 않게 한다.
        "ppi_results": {},
    }
    for k in PROJECT_STATE_KEYS:
        v = state.get(k)
        store.set(k, v if v is not None else defaults.get(k))
    # 모델 선택 복원
    prov_id = state.get("provider", "gemini")
    store.set("provider", prov_id)
    if state.get("model_select"):
        store.set(f"model_select_{prov_id}", state["model_select"])
    store.set("project_id", pid)
    store.set("step", 1)
    store.set("page", "step1")
    # 결과 관련 캐시 초기화
    store.set("gen_cache", {})
    # 결함 1 (워커 A): durable 체크포인트 복원 — 새로고침·재로그인 후에도
    # 4단계에 "N배치 완료, 이어서 진행"이 뜨게 한다. 지문 검증은 4단계
    # 표시부(checkpoint_matches)가 담당하므로 여기서는 저장된 기록을
    # 그대로 세션으로 복원만 한다. 기록이 없으면 세션 값도 비워 다른
    # 프로젝트의 중단 기록이 남지 않게 한다. 읽기 실패가 프로젝트
    # 불러오기를 막지 않는다 (최선 노력).
    try:
        _durable = _project_store.load_checkpoint(pid)
        if isinstance(_durable, dict) and _durable.get("checkpoint"):
            store.set("gen_checkpoint", _durable["checkpoint"])
            store.set("gen_seed", _durable.get("gen_seed"))
        else:
            store.set("gen_checkpoint", None)
            store.set("gen_seed", None)
    except Exception:
        store.set("gen_checkpoint", None)
        store.set("gen_seed", None)
    # 불러온 상태는 저장된 상태와 동일하므로 저장 지점을 기록
    st.session_state["_last_saved_pid"] = pid
    try:
        st.session_state["_last_saved_fp"] = _state_fingerprint(
            _current_state_snapshot()
        )
    except Exception:
        st.session_state["_last_saved_fp"] = ""
    try:
        st.session_state["_last_saved_at"] = (
            _project_store.get_meta(pid).get("updated_at", "")
        )
        # 시트에 찍힌 updated_at은 core 저장소가 서버 시각(UTC)으로 기록한
        # 값이다. 표시할 때 _render_save_status()가 _fmt_saved_at_display()로
        # +9시간(KST) 변환하므로 여기서는 원문 그대로 두고 KST 플래그를
        # False로 둔다 (B-2 표시만 수정, 이중 변환 금지).
        st.session_state["_last_saved_at_kst"] = False
        # 덮어쓰기 감지 기준: 이 세션이 불러온 시점의 시트 updated_at.
        st.session_state["_base_updated_at"] = (
            st.session_state["_last_saved_at"] or None)
        # 불러오기만 한 상태 — 이 세션에서 저장한 것으로 표시하지 않는다
        # (다른 세션의 저장이 '저장되었습니다'처럼 보이던 오해 방지).
        st.session_state["_saved_this_session"] = False
    except Exception:
        st.session_state["_last_saved_at"] = ""
        st.session_state["_last_saved_at_kst"] = False
        st.session_state["_base_updated_at"] = None
        st.session_state["_saved_this_session"] = False


def _resolve_project_after_login(project_store, session_project_id):
    """로그인/새로고침 후 열 프로젝트를 정한다. 빈 프로젝트를 자동 생성하지 않는다.

    (a) 세션의 project_id가 목록에 있으면 그대로 유지한다.
    (b) 없으면 가장 최근에 수정된 기존 프로젝트를 불러온다
        (list_projects()는 updated_at 내림차순 정렬).
    (c) 프로젝트가 하나도 없을 때만 (None, True)를 돌려주고, 호출부가
        빈 프로젝트 1개를 만든다.

    결함 3 (피주임 [554]) 수정: 예전 코드는 코드 입력 때마다 무조건
    create_project("새 프로젝트")를 먼저 시도했다.

    주의: (None, True)는 "목록이 비어 보였다"는 뜻이지 "프로젝트가
    정말 0개"라는 확정은 아니다. 목록이 불완전하면(429 중) 비어 보일
    수 있으므로, 호출부는 생성 전에 degraded 가드(M-1)를 적용해야 한다.
    _handle_fresh_after_verify()가 그 가드를 둔다.
    """
    projects = project_store.list_projects()
    ids = {p["id"] for p in projects}
    if session_project_id and session_project_id in ids:
        return session_project_id, False
    if projects:
        return projects[0]["id"], False
    return None, True


def _create_first_project(project_store):
    """프로젝트 0개일 때만 쓰는 최초 1개 생성. (pid, is_new) 튜플을 반환한다.

    - is_new=True: 새로 만든 빈 프로젝트 — 호출부는
      _init_blank_project_state()로 빈 초기 상태를 세팅한다.
    - is_new=False: 경합으로 이미 있던 "새 프로젝트" 행을 재사용 —
      호출부는 빈 초기화를 절대 하지 않고 _load_project_to_store()로
      저장된 내용을 불러온다 (C-1: 재사용 행에 빈 초기화를 하면 후속
      저장 때 해당 프로젝트의 저장 내용이 통째로 덮어씌워진다).
    - (None, False): 목록이 여전히 불완전해(429 중) 재사용 대상을
      확정할 수 없고 새 이름 생성도 믿을 수 없을 때 — 호출부는
      생성·선택을 보류한다.

    "새 프로젝트"를 만들고, 목록 조회와 생성 사이에 다른 세션이 먼저
    만들었을 때의 ValueError(경합)는 다시 조회해 이름이 "새 프로젝트"인
    행만 재사용한다 (strip + casefold — create_project의 중복 판정과
    같은 기준). 재조회 첫 항목을 이름과 무관하게 반환하지 않는다 (C-1:
    가장 최근에 수정된 다른 프로젝트를 골라 그 내용을 빈 상태로 덮을
    수 있다). 이름이 맞는 행이 없으면 타임스탬프 고유 이름으로 1개만
    만든다 — 명시적 생성 시의 기존 고유 이름 동작 유지.
    """
    try:
        return project_store.create_project("새 프로젝트"), True
    except ValueError:
        again = project_store.list_projects()
        for _p in again:
            if _p.get("name", "").strip().casefold() == "새 프로젝트":
                return _p["id"], False
        _degraded_fn = getattr(project_store, "is_list_degraded", None)
        try:
            _still_degraded = (bool(_degraded_fn())
                               if callable(_degraded_fn) else False)
        except Exception:
            _still_degraded = False
        if _still_degraded:
            # 재조회 목록이 여전히 불완전하면(429 중) "이름 맞는 행이
            # 없다"는 것을 단정할 수 없다 — 타임스탬프 생성을 보류한다.
            return None, False
        return project_store.create_project(
            f"새 프로젝트 {_now_kst().strftime('%m%d-%H%M')}"
        ), True


def _init_blank_project_state(new_pid):
    """새로 만든 빈 프로젝트의 초기 상태 세팅 (신규 생성 직후에만 사용).

    기존 행 재사용 경로에서는 절대 호출하지 않는다 — 빈 상태를 세팅한 뒤
    자동 저장이 돌면 저장된 데이터가 사라진다 (B-1).
    배경: SheetsProjectStore.save_project()는 기존 행의 E:Z를 지우고
    현재 상태를 통째로 쓰므로, 기존 행을 재사용하면서 빈 상태를 세팅한 뒤
    goto()/goto_page()의 자동 저장이 돌면 저장된 데이터가 사라진다.
    """
    store.set("project_id", new_pid)
    store.set("questions", [])
    store.set("persona_dims", {k: dict(v) for k, v in DEFAULT_PERSONA.items()})
    store.set("persona_source", "nemotron")
    store.set("nemotron_quotas", None)
    store.set("nemotron_quota_mode", "ratio")
    store.set("nemotron_count_quotas", None)
    store.set("nemotron_region_level", "region")
    store.set("nemotron_facets", None)
    store.set("youth_dims", None)
    store.set("transcripts", [])
    store.set("use_precision", False)
    store.set("learned", None)
    store.set("learned_file", None)
    store.set("results_df", None)
    store.set("gen_meta", None)
    store.set("gen_estimation", None)
    store.set("gen_execution", None)
    store.set("gen_cache", {})
    store.set("step", 1)
    store.set("page", "step1")
    # 새로 만든 빈 프로젝트는 빈 상태가 곧 저장된 상태다. 저장 지점을
    # 지금 기록해 두면 직후 자동 저장이 빈 상태로 시트를 다시 쓰는
    # 일을 하지 않고, dirty 판정도 바로 안정된다 (B-4 flicker 방지).
    st.session_state["_last_saved_pid"] = new_pid
    st.session_state["_last_saved_at"] = _fmt_kst_now()
    st.session_state["_last_saved_at_kst"] = True
    try:
        st.session_state["_last_saved_fp"] = _state_fingerprint(
            _current_state_snapshot()
        )
    except Exception:
        st.session_state["_last_saved_fp"] = ""


def _handle_fresh_after_verify():
    """코드 입력 직후 1회 실행되는 프로젝트 선택. 현재 project_id 반환.

    결함 3 수정: 로그인/새로고침 때마다 빈 '새 프로젝트'를 만들지 않는다.
    (a) 세션 project_id 유효 → 그대로 유지 (메모리 상태·저장 지점을
    건드리지 않고 다시 불러오지도 않는다).
    (b) 없으면 가장 최근에 수정된 기존 프로젝트를 불러온다.
    (c) 프로젝트가 하나도 없을 때만 빈 프로젝트 1개를 만든다.
    (c-신규) 새로 만든 경우에만 _init_blank_project_state()로 빈 초기
    상태를 세팅하고, (c-재사용) 경합으로 기존 "새 프로젝트" 행을
    재사용한 경우에는 _load_project_to_store()로 저장된 내용을 불러오고
    빈 값 세팅을 하지 않는다 (B-1, C-1). _load_project_to_store()가
    저장 지점(_last_saved_pid/_last_saved_fp)도 함께 기록하므로, 직후
    자동 저장은 불러온 내용과 동일한 상태를 쓴다.

    M-1 degraded 가드: 세션 project_id가 없을 때 목록이 불완전하면
    (429 중) "0개"로 단정해 최초 생성을 시도하지 않는다. 일시 장애가
    회복됐는지 목록을 한 번 더 확인하고, 여전히 불완전하면 생성·선택을
    보류하고 None을 반환한다 (경고 표시). 회복된 경우에는 아래
    _create_first_project()가 중복 검사로 재확인하므로, 회복 확인용
    목록 조회 결과 자체는 선택에 쓰지 않는다 — 가장 최근 항목을
    고르면 C-1의 다른 프로젝트를 고를 수 있다.

    통합 가드 (결함 2×3): 목록 조회가 불완전하면(429 등) 세션의 project_id가
    목록에 안 보여도 그대로 유지하고, 다른 프로젝트를 불러오거나 빈
    프로젝트를 만들지 않는다. 불완전한 목록에서 고른 '최근 프로젝트'는
    실제 최근이 아닐 수 있다.
    """
    _session_pid = store.get("project_id")
    if _session_pid and _is_project_list_degraded():
        return _session_pid
    pid, create_first = _resolve_project_after_login(
        _project_store, store.get("project_id"))
    if create_first:
        if _is_project_list_degraded():
            # M-1: "0개" 단정을 보류하고 회복 여부를 한 번 더 확인한다.
            try:
                _project_store.list_projects()
            except Exception:
                pass
            if _is_project_list_degraded():
                st.warning(
                    "프로젝트 목록을 불러오지 못했습니다(Google Sheets 연결 "
                    "일시 끊김). 목록이 복구될 때까지 프로젝트 생성·선택을 "
                    "보류합니다. 잠시 뒤 새로고침해 주세요."
                )
                return None
        new_pid, is_new = _create_first_project(_project_store)
        if new_pid is None:
            # _create_first_project()가 목록 불완전을 이유로 보류함.
            st.warning(
                "프로젝트 목록을 불러오지 못했습니다(Google Sheets 연결 "
                "일시 끊김). 목록이 복구될 때까지 프로젝트 생성·선택을 "
                "보류합니다. 잠시 뒤 새로고침해 주세요."
            )
            return None
        if is_new:
            _init_blank_project_state(new_pid)
        else:
            _load_project_to_store(new_pid)
        return new_pid
    if pid is None:
        return None
    if pid == store.get("project_id"):
        return pid
    _load_project_to_store(pid)
    return pid


# 기존 프로젝트 재사용: 접속마다 빈 프로젝트를 자동으로 추가하지 않는다.
# 코드 입력 직후에는 _handle_fresh_after_verify()가 (a) 세션 유지 /
# (b) 최근 프로젝트 불러오기 / (c) 0개일 때만 최초 1개 생성을 정한다.
# 빈 상태로 기존 행을 덮어쓰지 않는다 (B-1).
projects = _cached_list_projects()
current_pid = store.get("project_id")
project_ids = [p["id"] for p in projects]
if st.session_state.pop("_fresh_after_verify", False):
    # 코드 입력 직후: 새로고침·재로그인 때 빈 프로젝트를 자동 생성하지
    # 않는다 (결함 3). 선택은 _handle_fresh_after_verify()가 정한다.
    current_pid = _handle_fresh_after_verify()
    projects = _cached_list_projects(force=True)
    project_ids = [p["id"] for p in projects]
elif not is_code_verified():
    # 코드 입력 전: 기존 작업을 불러오지 않음
    current_pid = None
    store.set("project_id", None)
elif projects and current_pid not in project_ids:
    if _is_project_list_degraded():
        # B-2: 429 등으로 목록이 불완전하면 세션의 현재 프로젝트를 유지한다.
        # 목록에 없는 것이 삭제가 아니라 조회 실패일 수 있고, 다른
        # 프로젝트 데이터를 로드하면 그 프로젝트를 덮어쓸 위험이 있다.
        st.warning(
            "프로젝트 목록을 불러오지 못했습니다(Google Sheets 연결 일시 "
            "끊김). 현재 프로젝트를 유지합니다."
        )
    else:
        current_pid = projects[0]["id"]
        _load_project_to_store(current_pid)
elif not projects:
    if current_pid and _is_project_list_degraded():
        # B-2: 429로 목록이 비어 보여도 세션의 현재 프로젝트를 유지한다.
        st.warning(
            "프로젝트 목록을 불러오지 못했습니다(Google Sheets 연결 일시 "
            "끊김). 현재 프로젝트를 유지합니다."
        )
    else:
        current_pid = None
        store.set("project_id", None)


# 목록 조회가 불완전했는지(429 등) — 아래 '프로젝트가 없습니다' UI도 같은
# 신호로 가드한다. 선택 블록 이후·헤더 렌더링 이전에 확정한다.
_projects_list_degraded = _is_project_list_degraded()


# 액세스 코드 입력란이 흰 배경에 묻히지 않도록 검정색을 명시한다.
st.markdown(
    """
    <style>
    div[data-testid="stTextInput"] input[type="password"] {
        background-color: white !important;
    }
    input[type="password"][placeholder="액세스 코드"] {
        color: #000000 !important;
        -webkit-text-fill-color: #000000 !important;
        caret-color: #000000 !important;
        opacity: 1 !important;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


@st.dialog("PrePanel에 로그인")
def login_dialog():
    st.caption("액세스 코드를 입력하면 앱으로 이동합니다.")
    code_input = st.text_input(
        "액세스 코드", type="password", key="login_code_input",
        label_visibility="collapsed", placeholder="액세스 코드",
    )
    if st.button("로그인", type="primary", use_container_width=True, key="login_btn"):
        ok, msg = verify_access_code(code_input)
        if ok:
            st.rerun()
        else:
            st.error(msg)
    st.caption("액세스 코드는 관리자에게 문의하세요.")


def _enter_app():
    """랜딩에서 앱으로 들어간다. 이미 로그인했으면 코드 재입력 없이 바로 앱으로,
    아니면 로그인 다이얼로그를 연다."""
    if is_code_verified():
        st.session_state["show_landing"] = False
        st.rerun()
    else:
        login_dialog()


def _report_mockup_html():
    """히어로 우측 파일럿 진단 리포트 화면 목업 — 순수 HTML (이미지 파일 아님).

    다크 틸 사이드바(실제 앱 5단계) + 리포트 카드 형태. Streamlit의
    st.markdown(unsafe_allow_html=True)에 그대로 넣는 것을 전제로 한다.
    검증되지 않은 수치·진단 문구는 일절 쓰지 않고, 예시로 보이는 부분에는
    '예시' 표시를 단다.
    """
    steps = [
        ("1", "설문 설계", "문항·보기 인식", True),
        ("2", "응답자 구성", "분포 설정", True),
        ("3", "실측 응답 학습(선택)", "분포 반영", True),
        ("4", "가상 응답 생성", "최대 1,000건 생성", True),
        ("5", "결과·진단", "진단 리포트", False),  # 현재 화면
    ]
    step_rows = []
    for num, name, sub, done in steps:
        if done:
            circle = (
                '<span style="flex-shrink:0; width:20px; height:20px; border-radius:50%; '
                'background:#39BCA7; color:#FFFFFF; font-size:11px; font-weight:800; '
                'display:inline-flex; align-items:center; justify-content:center;">✓</span>'
            )
            row_style = "display:flex; gap:8px; align-items:flex-start; padding:7px 8px; border-radius:8px;"
        else:
            circle = (
                '<span style="flex-shrink:0; width:20px; height:20px; border-radius:50%; '
                'background:#FFFFFF; color:#176F68; font-size:11px; font-weight:800; '
                'display:inline-flex; align-items:center; justify-content:center;">5</span>'
            )
            row_style = (
                "display:flex; gap:8px; align-items:flex-start; padding:7px 8px; "
                "border-radius:8px; background:rgba(255,255,255,0.14);"
            )
        step_rows.append(
            f'<div style="{row_style}">{circle}'
            f'<span><span style="display:block; font-size:11.5px; font-weight:700; color:#FFFFFF; '
            f'word-break:keep-all;">'
            f"{num}&nbsp; {name}</span>"
            f'<span class="pp-mockup-step-sub" style="display:block; font-size:10px; '
            f'color:#BFE3DA; margin-top:1px;">{sub}</span></span></div>'
        )
    sidebar = (
        '<div class="pp-mockup-side" style="width:158px; flex-shrink:0; background:#176F68; '
        'color:#FFFFFF; padding:10px 12px;">'
        '<div style="font-size:14px; font-weight:800;">PrePanel</div>'
        '<div style="font-size:10px; color:#BFE3DA; margin-top:1px;">by MetriX</div>'
        '<div style="font-size:10px; letter-spacing:0.08em; color:#BFE3DA; margin:14px 0 5px;">프로젝트</div>'
        '<div style="font-size:11.5px; font-weight:700; line-height:1.4;">신제품 만족도 조사 (v1) '
        '<span style="display:inline-block; font-size:9px; font-weight:700; '
        'border:1px solid rgba(255,255,255,0.6); border-radius:999px; padding:1px 6px; '
        'margin-left:2px; vertical-align:1px;">예시</span></div>'
        '<div style="margin-top:12px;">' + "".join(step_rows) + "</div></div>"
    )
    # 문항별 응답 분포 막대 — 숫자 없는 모양만 (예시 분포임을 표시)
    bar_heights = [11, 17, 28, 41, 52]
    bar_opacities = ["0.35", "0.5", "0.65", "0.85", "1"]
    bars = "".join(
        f'<div style="flex:1; height:{h}px; background:#39BCA7; opacity:{o}; '
        f'border-radius:4px 4px 0 0;"></div>'
        for h, o in zip(bar_heights, bar_opacities)
    )
    bar_labels = "".join(
        f'<div style="flex:1; text-align:center;">{i}점</div>' for i in range(1, 6)
    )
    main = (
        '<div class="pp-mockup-main" style="flex:1; min-width:0; background:#F8F9F6; padding:10px 14px;">'
        '<div style="display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:8px;">'
        '<span style="font-size:13px; font-weight:800; color:#17242C;">← 파일럿 진단 리포트</span>'
        '<span style="display:flex; gap:6px; align-items:center; flex-shrink:0;">'
        '<span style="font-size:10px; font-weight:700; color:#176F68; background:#E4F2ED; '
        'border-radius:999px; padding:3px 8px;">예시 화면</span>'
        '<span style="font-size:11px; font-weight:700; color:#17242C; background:#FFFFFF; '
        'border:1px solid #D8E6DF; border-radius:8px; padding:5px 9px;">↓ 리포트 다운로드</span>'
        "</span></div>"
        '<div style="font-size:16px; font-weight:800; color:#17242C; margin-top:8px;">파일럿 진단 리포트</div>'
        '<div style="font-size:11.5px; color:#5A6E6B; margin-top:2px;">'
        "가상 응답 최대 1,000건을 기반으로 설문 품질을 진단했습니다.</div>"
        '<div class="pp-mockup-cards" style="display:flex; gap:10px; margin-top:8px;">'
        '<div style="flex:1; background:#FFFFFF; border:1px solid #D8E6DF; border-radius:10px; padding:10px 12px;">'
        '<div style="font-size:11px; color:#5A6E6B;">가상 응답</div>'
        '<div style="font-size:19px; font-weight:800; color:#176F68; margin-top:2px; white-space:nowrap;">최대 1,000건</div></div>'
        '<div style="flex:1; background:#FFFFFF; border:1px solid #D8E6DF; border-radius:10px; padding:10px 12px;">'
        '<div style="font-size:11px; color:#5A6E6B;">진단 단계</div>'
        '<div style="font-size:19px; font-weight:800; color:#176F68; margin-top:2px; white-space:nowrap;">5단계</div></div>'
        "</div>"
        '<div class="pp-mockup-tabs" style="display:flex; gap:14px; margin-top:10px; border-bottom:1px solid #D8E6DF; '
        'padding-bottom:7px; font-size:11.5px; white-space:nowrap; overflow:hidden;">'
        '<span style="font-weight:800; color:#176F68; border-bottom:2px solid #176F68; '
        'padding-bottom:6px; margin-bottom:-8px;">주요 진단 결과</span>'
        '<span style="color:#5A6E6B;">문항별 상세 분석</span>'
        '<span style="color:#5A6E6B;">응답자 프로필</span>'
        '<span style="color:#5A6E6B;">개선 제안</span></div>'
        '<div style="background:#FFFFFF; border:1px solid #D8E6DF; border-radius:10px; '
        'padding:10px 12px; margin-top:8px;">'
        '<div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap;">'
        '<span style="font-size:10px; font-weight:800; color:#C62828; background:#FDECEC; '
        'border-radius:6px; padding:2px 6px;">Q07</span>'
        '<span style="font-size:11.5px; font-weight:700; color:#17242C;">응답 편향 가능성</span>'
        '<span style="font-size:9px; color:#176F68; background:#E4F2ED; border-radius:999px; '
        'padding:2px 6px;">예시</span></div>'
        '<div style="font-size:11px; color:#5A6E6B; line-height:1.6; margin-top:6px;">'
        "Q07. '해당 제품을 다른 사람에게 추천할 의향이 있다.' — "
        "긍정 응답(4~5점)으로 치우친 분포입니다. 유사 문항과 중복될 가능성이 있습니다.</div>"
        "</div>"
        '<div class="pp-mockup-panels" style="display:flex; flex-direction:column; gap:8px; margin-top:8px;">'
        '<div style="flex:1.15; min-width:0; background:#FFFFFF; border:1px solid #D8E6DF; '
        'border-radius:10px; padding:10px 12px;">'
        '<div style="font-size:11.5px; font-weight:700; color:#17242C;">Q07 응답 분포 '
        '<span style="font-size:9px; color:#176F68; background:#E4F2ED; border-radius:999px; '
        'padding:2px 6px;">예시</span></div>'
        f'<div style="display:flex; align-items:flex-end; gap:8px; height:52px; margin-top:6px;">{bars}</div>'
        f'<div style="display:flex; gap:8px; font-size:10px; color:#5A6E6B; margin-top:4px; white-space:nowrap;">{bar_labels}</div>'
        "</div>"
        '<div style="flex:1; min-width:0; background:#FFFFFF; border:1px solid #D8E6DF; '
        'border-radius:10px; padding:10px 12px;">'
        '<div style="font-size:11.5px; font-weight:700; color:#17242C;">응답자 프로필</div>'
        '<div style="font-size:11px; color:#17242C; line-height:1.9; margin-top:6px;">'
        "✓ 가상 페르소나 10,000명<br>✓ 17개 시도 지역 분포 반영<br>"
        "✓ Nemotron-Personas-Korea 기반</div></div>"
        "</div></div>"
    )
    return (
        '<div style="display:flex; border:1px solid #D8E6DF; border-radius:16px; overflow:hidden; '
        'background:#FFFFFF; box-shadow:0 14px 34px rgba(23,36,44,0.12); text-align:left;">'
        + sidebar + main + "</div>"
    )


# 랜딩의 섹션 앵커 id — 상단 메뉴 '기능·요금제·문의'가 가리키는 구역 (#86).
LANDING_SECTIONS = ("pp-how", "pp-pricing", "pp-contact")


def _nav_section_href(section_id: str, on_product: bool) -> str:
    """상단 메뉴의 랜딩 섹션 링크 (#86).

    랜딩 안에서는 문서 내 앵커(``#pp-how``)로 바로 스크롤한다(실측 확인).
    대표성 페이지에서는 앵커 대상이 없어 같은 문서 이동이 되지 않으므로,
    앱을 랜딩으로 다시 띄우는 ``?section=`` 링크를 쓴다. 진입 뒤 스크롤은
    `_scroll_to_landing_section`이 맡는다.
    """
    if on_product:
        return f"?section={section_id}"
    return f"#{section_id}"


def _resolve_landing_section(raw) -> str | None:
    """`?section=` 값 → 랜딩 섹션 id. 목록 밖 값·빈 값은 무시한다 (#86).

    오타나 옛 링크로 엉뚱한 페이지가 열리지 않게, 아는 구역일 때만 인정한다.
    리스트로 오는 경우(같은 파라미터 중복)는 첫 값만 본다.
    """
    if isinstance(raw, (list, tuple)):
        raw = raw[0] if raw else None
    value = str(raw or "").strip()
    return value if value in LANDING_SECTIONS else None


def _render_site_nav(active_page: str = "landing"):
    """랜딩·대표성 페이지가 함께 쓰는 상단 네비게이션 (로고 + 메뉴 + 로그인/내 계정).

    두 페이지의 상단이 똑같이 보이도록 이 함수 하나로만 그린다. 네비 4개 항목을
    하나의 HTML 블록으로 묶어 줄·폰트를 맞추고, 오른쪽은 로그인 전에는 '로그인',
    로그인 후에는 '👤 내 계정'(누르면 앱으로 복귀) 버튼이다 (B-6).

    active_page: 현재 페이지 이름('landing' 또는 'product'). 해당 메뉴 항목을
    딥틸(#176F68)·굵게로 활성 표시하고, 그 항목은 자기 자신으로 가는 링크 대신
    같은 서체의 <span>으로 그려 불필요한 새로고침을 만들지 않는다.
    기능·요금제·문의는 랜딩 안의 섹션 구역을 가리킨다 — 랜딩에서는 문서 내
    앵커로 바로 스크롤하고, 대표성 페이지에서는 `?section=`으로 랜딩을 띄운 뒤
    그 구역으로 스크롤한다(#86).
    """
    on_product = active_page == "product"

    def _nav_item(label: str, href: str, active: bool = False, last: bool = False,
                  section: str | None = None, page: str | None = None) -> str:
        style = (
            f"color:{'#176F68' if active else '#5A6E6B'};"
            f" font-weight:{'700' if active else '400'}; text-decoration:none;"
            + ("" if last else " margin-right:18px;")
        )
        tag = "span" if active else "a"
        # data-pp-section — 대표성 페이지에서 클릭을 컴포넌트가 잡아 랜딩 구역으로
        # 이동시키는 표식(#86). 랜딩의 `#hash` 링크는 표식 없이 브라우저가 처리한다.
        data = f' data-pp-section="{section}"' if section else ""
        if page:
            data += f' data-pp-page="{page}"'

        attr = "" if active else f' href="{href}"{data}'
        return f'<{tag}{attr} style="{style}">{label}</{tag}>'

    nav_logo, nav_login = st.columns([6, 1], vertical_alignment="center")
    with nav_logo:
        st.markdown(
            '<div style="display:flex; align-items:baseline; gap:14px;">'
            '<span style="font-size:22px; font-weight:800; color:#176F68; letter-spacing:-0.02em;">MetriX</span>'
            '<span style="font-size:18px; font-weight:800; color:#176F68;">PrePanel</span>'
            '<span style="font-size:14px;">'
            + _nav_item("대표성", "?page=product", active=on_product,
                        page="product")
            + _nav_item("기능", _nav_section_href("pp-how", on_product),
                        section="pp-how" if on_product else None)
            + _nav_item("요금제", _nav_section_href("pp-pricing", on_product),
                        section="pp-pricing" if on_product else None)
            + _nav_item("문의", _nav_section_href("pp-contact", on_product), last=True,
                        section="pp-contact" if on_product else None)
            + "</span>"
            "</div>",
            unsafe_allow_html=True,
        )
    with nav_login:
        if is_code_verified():
            # 로그인 상태에서 랜딩으로 돌아와도 '로그인' 버튼이 그대로 보이면
            # 혼란스럽다. 로그인 상태 표시로 바꾸고, 누르면 앱으로 복귀한다 (B-6).
            if st.button("👤 내 계정", key=f"site_nav_account_{active_page}", use_container_width=True):
                st.session_state["show_product"] = False
                st.session_state["show_benchmark"] = False
                st.session_state["show_landing"] = False
                if on_product:
                    # ?page=product가 남아 있으면 다시 이 페이지로 돌아온다.
                    st.query_params.clear()
                st.rerun()
        elif st.button("로그인", key=f"site_nav_login_{active_page}", use_container_width=True):
            _enter_app()
    # 메뉴 링크 클릭을 받는 숨김 버튼과 배선 (#86) — 두 페이지 모두에 둔다
    # (대표성 링크·섹션 링크가 양쪽에 다 있으므로).
    _nav_triggers()
    _bind_landing_section_links()


# 상단 메뉴 항목 → 숨김 트리거 위젯 key. 링크 클릭을 Streamlit 이벤트로 잇는다 (#86).
NAV_TRIGGER_KEYS = {
    "product": "navtrig_product",
    **{section: f"navtrig_{section.replace('-', '_')}" for section in LANDING_SECTIONS},
}


def _nav_triggers() -> None:
    """상단 메뉴 앵커의 클릭을 받는 숨김 버튼과 그 배선 (#86).

    왜 필요한가: Streamlit 앱은 sandbox iframe 안에서 돌고, 마크다운 앵커의
    `?section=`·`?page=` 이동이 실행되지 않는다(실측: 클릭해도 주소·화면
    무변화 — 해시 `#`는 같은 문서라 정상). 그렇다고 메뉴를 버튼으로 바꾸면
    랜딩과 대표성 페이지의 상단 모양이 달라진다. 그래서 보이는 것은 지금의
    HTML 링크 그대로 두고, 화면 밖(1px)에 Streamlit 버튼을 하나씩 두어
    컴포넌트가 링크 클릭을 그 버튼의 클릭으로 넘긴다. 버튼이 세션 상태를
    바꾸고 rerun하므로 이후는 앱의 정상 경로다.
    """
    st.markdown(
        "<style>"
        + "".join(
            f".st-key-{key} {{ position:absolute; left:-9999px; top:auto;"
            " width:1px; height:1px; overflow:hidden; }"
            for key in NAV_TRIGGER_KEYS.values()
        )
        + "</style>",
        unsafe_allow_html=True,
    )
    for target, key in NAV_TRIGGER_KEYS.items():
        with st.container(key=key):
            if st.button("menu", key=f"{key}_btn"):
                # 주소에 남은 ?page=·?section= 이 이 이동을 덮지 않게 지운다.
                st.query_params.clear()
                if target == "product":
                    st.session_state["show_landing"] = False
                    st.session_state["show_benchmark"] = False
                    st.session_state["show_product"] = True
                else:
                    st.session_state["show_product"] = False
                    st.session_state["show_benchmark"] = False
                    st.session_state["show_landing"] = True
                    st.session_state["landing_scroll_target"] = target
                st.rerun()


def _bind_landing_section_links() -> None:
    """상단 메뉴 링크 클릭을 숨김 트리거 버튼 클릭으로 넘긴다 (#86).

    `data-pp-section`(기능·요금제·문의)·`data-pp-page`(대표성) 표식이 붙은
    링크를 찾아, 클릭 시 기본 이동을 막고 해당 트리거 버튼을 대신 누른다.
    """
    mapping = {"page:product": NAV_TRIGGER_KEYS["product"]}
    for section in LANDING_SECTIONS:
        mapping[f"section:{section}"] = NAV_TRIGGER_KEYS[section]
    components.html(
        "<script>\n"
        "(function() {\n"
        f"  var mapping = {json.dumps(mapping)};\n"
        "  var doc = window.parent.document;\n"
        "  // 화면 밖 트리거 버튼은 키보드·스크린리더 대상에서 뺀다.\n"
        "  var trig = doc.querySelectorAll('[class*=\"st-key-navtrig_\"] button');\n"
        "  for (var t = 0; t < trig.length; t++) {\n"
        "    trig[t].setAttribute('tabindex', '-1');\n"
        "    trig[t].setAttribute('aria-hidden', 'true');\n"
        "  }\n"
        "  var links = doc.querySelectorAll('a[data-pp-section],a[data-pp-page]');\n"
        "  for (var i = 0; i < links.length; i++) {\n"
        "    var a = links[i];\n"
        "    if (a.dataset.ppBound) { continue; }\n"
        "    a.dataset.ppBound = '1';\n"
        "    a.addEventListener('click', function(ev) {\n"
        "      ev.preventDefault();\n"
        "      // 대상은 이 앵커에서 다시 읽는다 — 반복문의 var를 그대로 쓰면\n"
        "      // 모든 핸들러가 마지막 항목(문의)을 가리킨다.\n"
        "      var key = this.dataset.ppSection ? ('section:' + this.dataset.ppSection)\n"
        "                                      : ('page:' + this.dataset.ppPage);\n"
        "      var btn = doc.querySelector('.st-key-' + mapping[key] + ' button');\n"
        "      if (btn) { btn.click(); }\n"
        "    });\n"
        "  }\n"
        "})();\n"
        "</script>",
        height=0,
    )


def _scroll_to_landing_section(section_id: str | None) -> None:
    """`?section=`·숨김 트리거로 들어온 랜딩 요청을 그 구역으로 스크롤한다 (#86).

    Streamlit은 본문을 비동기로 그리므로 URL 해시만으로는 로드 직후 스크롤이
    걸리지 않는다(실측: `/#pp-how`로 열어도 히어로가 맨 위). 이 함수는 랜딩
    본문이 다 그려진 뒤(본문 끝에서 호출) 컴포넌트 iframe에서 부모 문서의
    요소를 찾아 `scrollIntoView`를 부른다.

    화면 전환 직후에는 아래쪽 블록이 아직 붙는 중이라, 한 번 스크롤하고 끝내면
    문서 높이가 늘어나 목표 구역이 화면 위로 밀린다(실측: 요금제 부근에 멈춤).
    그래서 약 3초 동안 125ms 간격으로 계속 그 구역을 다시 맞춘다(본문 렌더가
    끝난 뒤의 마지막 위치가 남는다).

    스크롤한 뒤 주소에서 `section`을 지운다 — 남겨 두면 새로고침·재실행마다
    다시 그 구역으로 튀어 사용자가 위로 올라갈 수 없다.
    """
    if not section_id:
        return
    script = """
<script>
(function() {
  var id = __ID__;
  var doc = window.parent.document;
  var tries = 0;

  function strip(win) {
    try {
      var u = new URL(win.location.href);
      if (u.searchParams.has('section')) {
        u.searchParams.delete('section');
        win.history.replaceState(null, '', u.pathname + u.search + u.hash);
      }
    } catch (e) {}
  }

  function step() {
    var el = doc.getElementById(id);
    if (el) {
      el.scrollIntoView({behavior: 'auto', block: 'start'});
    }
    tries += 1;
    if (tries > 24) {          // 125ms * 24 = 약 3초
      strip(window.parent);
      strip(window.top);
      return;
    }
    setTimeout(step, 125);
  }

  setTimeout(step, 60);
})();
</script>
"""
    components.html(script.replace("__ID__", repr(section_id)), height=0)


def _render_landing():
    """첫 화면 — 인덱스 랜딩페이지 (Qualtrics 방식). 로그인 전에는 앱 대신 이 화면을 보여준다.

    2026-11-24 지서방 1차 시안 방향: 밝은 배경(#F8F9F6)·딥틸(#176F68)·민트(#39BCA7).
    상단 '무료로 시작하기' 버튼 없음(로그인만). 히어로는 좌 텍스트 + 우 파일럿 진단
    리포트 HTML 목업. 수치(92%·3분·54%)는 검증되지 않아 쓰지 않는다.
    """
    # 모바일(≤768px)에서는 가로 컬럼을 세로로 쌓는다 — 랜딩에만 적용되는 스타일
    # (_render_landing이 실행될 때만 페이지에 있으므로 로그인 후 앱에는 영향 없음)
    st.markdown(
        """<style>
        @media (max-width: 768px) {
          [data-testid="stHorizontalBlock"] { flex-direction: column !important; align-items: stretch !important; }
          [data-testid="stHorizontalBlock"] > [data-testid="stColumn"] { width: 100% !important; flex: 1 1 100% !important; min-width: 0 !important; }
          .pp-stats { flex-wrap: wrap !important; }
          .pp-stats > div { flex: 1 1 45% !important; padding: 0.5rem 0 !important; }
        }
        @media (max-width: 560px) {
          .pp-mockup-side { width: 118px !important; padding: 10px 8px !important; }
          .pp-mockup-step-sub { display: none !important; }
          .pp-mockup-main { padding: 10px 12px !important; }
          .pp-mockup-cards { flex-direction: column !important; }
          .pp-mockup-panels { flex-direction: column !important; }
          .pp-mockup-tabs { flex-wrap: wrap !important; }
        }
        </style>""",
        unsafe_allow_html=True,
    )
    # 상단 네비: 로고 + 메뉴 + 로그인만 ('무료로 시작하기' 버튼 삭제)
    # 대표성 페이지와 같은 함수로 그린다 — 두 페이지 상단이 똑같이 보이게 한다.
    _render_site_nav("landing")
    st.divider()
    # 히어로: 좌 텍스트 + 우 리포트 목업
    st.markdown('<div id="pp-product"></div>', unsafe_allow_html=True)
    _hero_l, _hero_r = st.columns([1, 1.08], vertical_alignment="center")
    with _hero_l:
        st.markdown(
            '<div style="padding: 0.2rem 0;">'
            '<span style="display:inline-block; background:#E4F2ED; color:#176F68; font-size:12px; '
            'font-weight:700; letter-spacing:0.08em; padding:6px 12px; border-radius:999px;">'
            "PREPANEL · AI 설문 사전테스트</span>"
            '<div style="font-size:1.85rem; font-weight:800; line-height:1.3; letter-spacing:-0.02em; '
            'color:#17242C; margin-top:0.7rem;">'
            "설문을 배포하기 전,<br>"
            '<span style="background:linear-gradient(transparent 62%, #9ADCD0 62%);">응답을 먼저</span> '
            "만나보세요.</div>"
            '<div style="font-size:1.02rem; line-height:1.65; color:#5A6E6B; margin-top:0.6rem;">'
            "10,000명의 가상 페르소나 풀에서 최대 1,000명이 설문에 응답합니다.</div>"
            "</div>",
            unsafe_allow_html=True,
        )
        if st.button("첫 프로젝트 시작하기 ›", type="primary", key="landing_hero_btn"):
            _enter_app()
        # 히어로 일러스트 — 배경이 랜딩색(#F8F9F6)과 같아 경계가 안 보임.
        # 화면 하단이 잘리지 않도록 너비를 72%로 줄여 세로 높이를 낮춤(가운데 정렬).
        if HERO_ILLUSTRATION_B64:
            st.markdown(
                f'<img src="data:image/webp;base64,{HERO_ILLUSTRATION_B64}" '
                'alt="가상 페르소나가 설문에 답하는 일러스트" '
                'style="width:72%; margin:0.6rem auto 0; display:block;">',
                unsafe_allow_html=True,
            )
    with _hero_r:
        st.markdown(_report_mockup_html(), unsafe_allow_html=True)
    # 수치 스트립 (검증된 내용만: 페르소나 풀 10,000명·5단계·17개 시도·CC BY 4.0 — 생성은 최대 1,000건)
    st.markdown(
        '<div class="pp-stats" style="display:flex; background:#E4F2ED; border-radius:14px; '
        'margin-top:0.8rem; padding:0.9rem 0.4rem;">'
        '<div style="flex:1; text-align:center;">'
        '<div style="font-size:1.35rem; font-weight:800; color:#176F68; white-space:nowrap;">10,000명</div>'
        '<div style="font-size:12px; color:#5A6E6B;">가상 페르소나 풀</div></div>'
        '<div style="flex:1; text-align:center;">'
        '<div style="font-size:1.35rem; font-weight:800; color:#176F68; white-space:nowrap;">5단계</div>'
        '<div style="font-size:12px; color:#5A6E6B;">설계부터 결과까지</div></div>'
        '<div style="flex:1; text-align:center;">'
        '<div style="font-size:1.35rem; font-weight:800; color:#176F68; white-space:nowrap;">17개 시도</div>'
        '<div style="font-size:12px; color:#5A6E6B;">지역 분포 쿼터</div></div>'
        '<div style="flex:1; text-align:center;">'
        '<div style="font-size:1.35rem; font-weight:800; color:#176F68; white-space:nowrap;">CC BY 4.0</div>'
        '<div style="font-size:12px; color:#5A6E6B;">Nemotron-Personas-Korea</div></div>'
        "</div>",
        unsafe_allow_html=True,
    )
    # 기능 3단 (시안: 01 설문 가져오기 · 02 가상 응답 생성 · 03 문제 문항 찾기)
    st.markdown(
        '<div id="pp-how" style="font-size:13px; font-weight:700; letter-spacing:0.08em; color:#176F68; '
        'margin:0.8rem 0 0.7rem;">어떻게 동작하나요?</div>',
        unsafe_allow_html=True,
    )
    _f1, _f2, _f3 = st.columns(3)
    with _f1:
        with st.container(border=True):
            st.markdown(
                '<span style="display:inline-block; background:#176F68; color:#FFFFFF; font-size:12px; '
                'font-weight:800; border-radius:999px; padding:3px 10px;">01</span>'
                ' <span style="font-size:1.05rem; font-weight:800; color:#17242C;">설문 가져오기</span>',
                unsafe_allow_html=True,
            )
            st.caption("이미 만든 설문을 그대로 업로드해 간편하게 불러올 수 있습니다. (PDF·HWPX·DOC·DOCX)")
            st.markdown(
                '<div style="display:flex; gap:8px; align-items:center; margin-top:10px;">'
                '<div style="flex:1; background:#FFFFFF; border:1.5px dashed #BFE3DA; border-radius:10px; '
                'padding:10px 10px;">'
                '<div style="height:6px; background:#E4F2ED; border-radius:3px;"></div>'
                '<div style="height:6px; background:#E4F2ED; border-radius:3px; margin-top:6px; width:80%;"></div>'
                '<div style="display:flex; gap:6px; margin-top:8px; align-items:center;">'
                '<span style="width:14px; height:14px; border-radius:50%; background:#39BCA7; color:#FFFFFF; '
                'font-size:9px; font-weight:800; display:inline-flex; align-items:center; justify-content:center;">✓</span>'
                '<span style="width:14px; height:14px; border-radius:50%; background:#39BCA7; color:#FFFFFF; '
                'font-size:9px; font-weight:800; display:inline-flex; align-items:center; justify-content:center;">✓</span>'
                '<span style="font-size:10px; color:#5A6E6B;">문항 인식 완료</span></div></div>'
                '<div style="display:flex; flex-direction:column; gap:6px;">'
                '<span style="background:#6A1B9A; color:#FFFFFF; font-size:10px; font-weight:800; '
                'border-radius:6px; padding:4px 8px; text-align:center;">HWPX</span>'
                '<span style="background:#1565C0; color:#FFFFFF; font-size:10px; font-weight:800; '
                'border-radius:6px; padding:4px 8px; text-align:center;">DOCX</span>'
                '<span style="background:#C62828; color:#FFFFFF; font-size:10px; font-weight:800; '
                'border-radius:6px; padding:4px 8px; text-align:center;">PDF</span>'
                "</div></div>",
                unsafe_allow_html=True,
            )
    with _f2:
        with st.container(border=True):
            st.markdown(
                '<span style="display:inline-block; background:#176F68; color:#FFFFFF; font-size:12px; '
                'font-weight:800; border-radius:999px; padding:3px 10px;">02</span>'
                ' <span style="font-size:1.05rem; font-weight:800; color:#17242C;">가상 응답 생성</span>',
                unsafe_allow_html=True,
            )
            st.caption("다양한 인구통계와 행동 특성을 가진 AI 가상 페르소나 풀(10,000명)에서 최대 1,000명이 설문에 응답합니다.")
            st.markdown(
                '<div style="display:flex; justify-content:center; gap:10px; margin-top:12px;">'
                '<div style="width:52px; height:52px; border-radius:50%; background:#E4F2ED; '
                'position:relative; overflow:hidden; flex-shrink:0;">'
                '<div style="position:absolute; left:50%; top:11px; width:20px; height:20px; border-radius:50%; '
                'background:#F6CBB8; transform:translateX(-50%);"></div>'
                '<div style="position:absolute; left:50%; top:33px; width:32px; height:20px; '
                'border-radius:12px 12px 0 0; background:#7B8FB8; transform:translateX(-50%);"></div></div>'
                '<div style="width:62px; height:62px; border-radius:50%; background:#E4F2ED; '
                'position:relative; overflow:hidden; flex-shrink:0; margin-top:-6px; '
                'border:2px solid #39BCA7;">'
                '<div style="position:absolute; left:50%; top:8px; width:24px; height:24px; border-radius:50%; '
                'background:#F6CBB8; transform:translateX(-50%);"></div>'
                '<div style="position:absolute; left:50%; top:2px; width:26px; height:14px; '
                'border-radius:13px 13px 0 0; background:#2A3663; transform:translateX(-50%);"></div>'
                '<div style="position:absolute; left:50%; top:38px; width:38px; height:24px; '
                'border-radius:14px 14px 0 0; background:#39BCA7; transform:translateX(-50%);"></div></div>'
                '<div style="width:52px; height:52px; border-radius:50%; background:#E4F2ED; '
                'position:relative; overflow:hidden; flex-shrink:0;">'
                '<div style="position:absolute; left:50%; top:11px; width:20px; height:20px; border-radius:50%; '
                'background:#F6CBB8; transform:translateX(-50%);"></div>'
                '<div style="position:absolute; left:50%; top:33px; width:32px; height:20px; '
                'border-radius:12px 12px 0 0; background:#5A6E6B; transform:translateX(-50%);"></div></div>'
                "</div>"
                '<div style="text-align:center; margin-top:10px;">'
                '<span style="font-size:11px; font-weight:700; color:#176F68; background:#E4F2ED; '
                'border-radius:999px; padding:3px 10px;">가상 응답 최대 1,000건 ✓</span></div>',
                unsafe_allow_html=True,
            )
    with _f3:
        with st.container(border=True):
            st.markdown(
                '<span style="display:inline-block; background:#176F68; color:#FFFFFF; font-size:12px; '
                'font-weight:800; border-radius:999px; padding:3px 10px;">03</span>'
                ' <span style="font-size:1.05rem; font-weight:800; color:#17242C;">문제 문항 찾기</span>',
                unsafe_allow_html=True,
            )
            st.caption("응답 편향, 낮은 변별력, 문항 중복 등 개선이 필요한 문항을 AI가 정확히 짚어줍니다.")
            st.markdown(
                '<div style="position:relative; background:#FFFFFF; border:1px solid #D8E6DF; '
                'border-radius:10px; padding:10px 12px; margin-top:10px;">'
                '<div style="display:flex; align-items:center; gap:8px; padding:5px 0; '
                'border-bottom:1px solid #E4F2ED;">'
                '<span style="width:16px; height:16px; border-radius:50%; border:1.5px solid #BFE3DA; '
                'flex-shrink:0;"></span>'
                '<span style="font-size:11px; font-weight:700; color:#17242C;">Q06</span>'
                '<span style="font-size:11px; color:#5A6E6B;">문항 중복 가능성</span>'
                '<span style="margin-left:auto; width:15px; height:15px; border-radius:50%; background:#E4F2ED; '
                'color:#176F68; font-size:10px; font-weight:800; display:inline-flex; align-items:center; '
                'justify-content:center; flex-shrink:0;">i</span></div>'
                '<div style="display:flex; align-items:center; gap:8px; padding:5px 0; '
                'background:#FDECEC; border-radius:6px; margin:4px -4px; padding-left:8px; padding-right:8px;">'
                '<span style="width:16px; height:16px; border-radius:50%; border:1.5px solid #E57373; '
                'flex-shrink:0;"></span>'
                '<span style="font-size:11px; font-weight:700; color:#17242C;">Q07</span>'
                '<span style="font-size:11px; color:#5A6E6B; white-space:nowrap;">응답 편향 가능성</span>'
                '<span style="margin-left:auto; width:15px; height:15px; border-radius:50%; background:#E57373; '
                'color:#FFFFFF; font-size:10px; font-weight:800; display:inline-flex; align-items:center; '
                'justify-content:center; flex-shrink:0;">!</span></div>'
                '<div style="display:flex; align-items:center; gap:8px; padding:5px 0;">'
                '<span style="width:16px; height:16px; border-radius:50%; border:1.5px solid #BFE3DA; '
                'flex-shrink:0;"></span>'
                '<span style="font-size:11px; font-weight:700; color:#17242C;">Q11</span>'
                '<span style="font-size:11px; color:#5A6E6B;">변별력 낮음</span>'
                '<span style="margin-left:auto; width:15px; height:15px; border-radius:50%; background:#E4F2ED; '
                'color:#176F68; font-size:10px; font-weight:800; display:inline-flex; align-items:center; '
                'justify-content:center; flex-shrink:0;">i</span></div>'
                '<div style="position:absolute; right:8px; bottom:-14px; width:34px; height:34px; '
                'border:3px solid #176F68; border-radius:50%; background:rgba(255,255,255,0.65);"></div>'
                '<div style="position:absolute; right:2px; bottom:-22px; width:14px; height:4px; '
                'background:#176F68; border-radius:2px; transform:rotate(45deg);"></div>'
                "</div>",
                unsafe_allow_html=True,
            )
    # 문제 제기 섹션
    st.markdown(
        '<div style="text-align:center; background:#E4F2ED; border-radius:12px; padding:1.6rem 1rem; margin-top:1.2rem;">'
        '<div style="font-size:1.25rem; font-weight:800; letter-spacing:-0.01em; color:#17242C;">'
        "가장 비싼 실수는 현장에서 터진다.</div>"
        '<div style="font-size:0.95rem; line-height:1.65; color:#5A6E6B; max-width:520px; margin:0.6rem auto 0;">'
        "잘못된 문항 하나가 현장 나가서야 드러나면, 다시 돌릴 수 없는 비용이 됩니다. "
        "사전테스트는 그 비용을 배포 전에 치릅니다.</div></div>",
        unsafe_allow_html=True,
    )
    # 모델 캘리브레이션 섹션 (랜딩) — 원본: prepanel-docs/calibration-journey.md
    st.markdown(
        '<div style="margin-top:1.8rem;">'
        '<div style="font-size:13px; font-weight:700; letter-spacing:0.08em; color:#176F68; '
        'margin-bottom:0.9rem;">모델 캘리브레이션 — 실제 조사와 대조한 기록</div>'
        '<div style="font-size:1rem; line-height:1.65; color:#17242C;">'
        "합성 응답 300명을 공개된 주간 여론조사 실측(n=1,000)과 대조해 측정합니다. "
        "생성 모델을 고정하고, 판정선을 측정 전에 먼저 정해 통과/미달로만 말합니다. "
        "한 조사에서 기준을 세우고 다른 조사에서 검증합니다. "
        "한 조사에서만 좋아지는 개선은 과적합으로 봅니다.</div></div>",
        unsafe_allow_html=True,
    )
    st.markdown(
        "| 검증 회차 | 평균 MAE | Q2 TVD | 1순위 일치 | 판정 |\n"
        "|---|---|---|---|---|\n"
        "| 2026-11-27 조사 베이스라인 | 7.0%p | 25.8%p | 3/5 | 기준 없음 |\n"
        "| 2026-11-27 조사 C2 | 3.4%p | 9.5%p | 4/5 | 통과 |\n"
        "| 2026-11-20 조사 C3 | 3.88%p | 11.8%p | 3/4 | 4/4 통과 |\n"
        "| 2026-11-27 조사 C3 | 5.1%p | 16.5%p | 3/5 | 종합 FAIL |\n"
        "| 2026-11-20 조사 4차 | 3.46%p | 7.83%p | 2/4 | MAE·TVD 통과 |\n"
        "| 2026-11-27 조사 4차 | 4.51%p | 5.83%p | 3/5 | MAE·1순위 미달 |\n"
        "| 2026-11-20 조사 5차 | 2.65%p | 10.5%p | 3/4 | 3개 판정선 PASS |\n"
        "| 2026-11-27 조사 5차 | 3.92%p | 6.8%p | 3/5 | MAE·1순위 미달 |\n"
        "| 2026-11-27 조사 6차 | 3.74%p | 10.2%p | 3/5 | MAE·1순위 미달 |\n"
        "| 2026-11-27 조사 7차 | 2.86%p | 11.2%p | 4/5 | 3/3 PASS |\n"
        "| 2026-11-27 조사 8차 | 3.97%p | 7.2%p | 4/5 | MAE 미달 |\n"
        "| 2026-11-27 조사 8차 재실행 | 3.41%p | 4.5%p | 4/5 | MAE 미달 (0.01%p) |\n"
        "| 2026-11-27 조사 9차 | 4.68%p | 4.2%p | 5/5 | MAE 미달 |\n"
        "| 2026-11-27 조사 10차 · 300명 | 3.18%p | 2.8%p | 5/5 | 3/3 PASS |\n"
        "| 2026-11-27 조사 10차 · 1,000명 | 3.59%p | 5.6%p | 5/5 | MAE 미달 (0.19%p) |\n"
        "| 2026-11-27 조사 11차 · 300명 | 3.34%p | 5.5%p | 4/5 | 3/3 PASS |\n"
        "| 2026-11-27 조사 11차 · 1,000명 | 2.19%p | 3.4%p | 5/5 | 3/3 PASS (최고) |\n"
        "| 2026-11-27 조사 12차 · 300명 | 2.97%p | 6.8%p | 4/5 | 3/3 PASS |\n"
        "| 2026-11-27 조사 13차 · 300명 | 2.70%p | 4.5%p | 4/5 | 3/3 PASS (300명 최고) |\n"
        "| 2026-11-27 조사 14차 · 300명 | 3.19%p | 10.0%p | 5/5 | 3/3 PASS |\n"
        "| 2026-11-27 조사 14차 · 1,000명 | 2.34%p | 3.7%p | 5/5 | 3/3 PASS (685호 최고) |\n"
        "| 2026-11-27 조사 15차 · 300명 | 3.51%p | 11.7%p | 4/5 | 3/3 PASS (Q4 17.3) |\n"
        "| 2026-10-30 조사 비정치 · 11차 300명 | 4.78%p | — | 4/5 | 참고 (판정선 없음) |\n"
        "| 2026-10-30 조사 비정치 · 12차 300명 | 5.44%p | — | 4/5 | 참고 (판정선 없음) |\n"
        "| 2026-10-30 조사 비정치 · 13차 300명 | 3.42%p | — | 4/5 | 3/5 PASS (선언 5개 기준) · Q2 0.3%p·Q4 미달 |\n"
        "| 2026-10-30 조사 비정치 · 15차 300명 | 2.77%p | — | 4/5 | 5/5 PASS (Q1 51.7 · Q2 57.3) |"
    )
    st.markdown(
        "평균 MAE는 합성 분포와 실제 분포 차이의 평균(%p)으로, 낮을수록 실제와 가깝습니다. "
        "비정치 조사(2026-10-30)는 Q2가 정당 지지도가 아니라 Q2 TVD를 적지 않았습니다. "
        "11·12차는 판정선 없이 참고로만 남겼고, 13차는 측정 전에 판정선 5개를 선언해 3개를 통과했습니다(Q2 0.3%p·Q4 미달)."
    )
    st.markdown(
        "**청소년 조사** — 기준 조사 2024 아동·청소년 인권실태조사 5문항, 학교급 쿼터 적용. "
        "판정선은 평균 MAE ≤ 4.0%p · 1순위 ≥ 4/5 · 평균 TVD ≤ 12.0%p입니다. "
        "표준 조는 장면 생성 2단계(v8·`?ypv=SA`, 파라미터 없이 기본)입니다. "
        "2026년에는 질병관리청 청소년건강행태조사 5문항으로 다른 조사·문항 유형에도 대조했습니다(판정선 미적용). "
        "합성 응답은 실제 아동·청소년의 응답이 아니며, 내부 검증용입니다."
    )
    st.markdown(
        "| 검증 회차 | 평균 MAE | 평균 TVD | 1순위 일치 | 판정 |\n"
        "|---|---|---|---|---|\n"
        "| 1차 300명 | 9.2%p | 18.8%p | 4/5 | MAE·TVD 미달 (중앙값 압착) |\n"
        "| A/B A안 60명 | 7.0%p | — | — | A안 선택 (최상위 질량 31.7%) |\n"
        "| A300 300명 | 6.5%p | 13.3%p | 4/5 | MAE·TVD 미달 |\n"
        "| 3.8-flash 60명 | 9.2%p | 19.1%p | 4/5 | MAE·TVD 미달 |\n"
        "| 장면 2단계(v12) 300명 | 5.05%p | 10.5%p | 5/5 | 탈락 (MAE·안전선·질서선) |\n"
        "| 장면 2단계(v8) 300명 | 4.23%p | 8.78%p | 5/5 | 탈락 (MAE 0.23%p·효과선 경계) |\n"
        "| 장면 2단계(v8) 1,000명 | 4.21%p | 8.73%p | 5/5 | 탈락 (MAE 0.21%p·효과선·질서선 2/3) |\n"
        "| 2026 청소년건강행태 300명 | 5.06%p | — | — | 참고 (별도 조사 5문항 · 4%p 내 2/5) |"
    )
    st.markdown(
        "장면 2단계 회차의 '안전선·효과선·질서선'은 표준 확정 전 A/B 비교에 쓴 보조 판정선(분포 분화·학교급 질서·안전 하한)입니다. "
        "300명·1,000명 모두 공식 판정선 3개 중 1순위와 평균 TVD는 통과했고 평균 MAE만 0.21~0.23%p 못 미쳤습니다."
    )
    st.markdown(
        "**실패와 한계** — C3는 한 조사에서는 통과했지만 다른 조사에서는 종합 FAIL이었습니다. "
        "한 회차에만 맞춘 개선은 과적합입니다. 5차의 정당 지지도 방향 오류는 7차 마진 별도 추출로 풀렸고, "
        "8·9차의 '잘 모르겠다' 과다는 10차 비율 정규화로 3/3이 됐습니다. 10차 300명(3.18%p)은 판정선 여유 0.22%p였고 "
        "1,000명에서 3.59%p로 미달했으며, 11차가 1,000명 2.19%p로 통과했습니다. "
        "비정치 주거 문항에서 집값·임대료 '오를 것이다'를 실제(53·66%)보다 낮게(38.7·48.3%) 내던 편향은 "
        "13차 거시·주택시장 지표 보정으로 50.7·54.7%까지 올랐고 평균 MAE는 3.42%p가 됐지만, "
        "선언한 판정선 5개 중 3개만 통과했습니다(Q2 0.3%p·집 소유 문항 미달). "
        "685호 14차는 정책 평가 문항에서 '잘 모르겠다' 비중을 생성 결과 쪽에 맞춰 300명 3.19%p · 1,000명 2.34%p로 3/3을 통과했습니다"
        "(1,000명 기준 685호 최저). Q4 부동산 정책 문항의 '잘 모르겠다' 과소는 "
        "15차에서는 이 문항이 속한 유형(정책 수행 평가)의 관심도 티어 상한이 제 목표치 아래로 눌리지 않게 고쳐, 같은 300명 생성에서 17.3%까지 좁혔습니다. "
        "청소년은 장면 2단계(v8)로 평균 MAE 4.23 → 4.21%p까지 내렸지만 판정선(≤4.0%p)에 0.21%p 못 미쳐 "
        "공식 판정은 탈락입니다(1순위 5/5·평균 TVD 8.73%p는 통과)."
    )
    st.markdown(
        "**실전 실행 사례** — 2026-12-06 서울대공원 만족도 조사 33문항(다중선택 10·주관식 5·단일선택 9·리커트 9)을 "
        "60명으로 끝까지 돌렸습니다. 12배치 모두 재시도 0회·미매칭 질량 0.000·유효 응답 100%였고, "
        "프리테스트 진단은 천장효과 2건(Q31 '있음' 88.3%·Q39 '동의함' 85.0%, 임계 85%)만 짚었습니다. "
        "합성 응답이므로 실제 조사 전 문항 점검용입니다."
    )
    st.markdown(
        '<div style="text-align:center; margin-top:0.9rem;">'
        '<a href="?page=product" style="color:#176F68; font-weight:700; text-decoration:none;">'
        "자세한 검증 기록 보기 →</a></div>",
        unsafe_allow_html=True,
    )
    # 요금제 섹션 (네비 '요금제' 앵커 대상)
    # 정식 요금제는 아직 정해지지 않았다 — 파일럿 기간 첫 프로젝트 무료만 안내한다.
    st.markdown(
        '<div id="pp-pricing" style="margin-top:1.8rem;">'
        '<div style="font-size:13px; font-weight:700; letter-spacing:0.08em; color:#176F68; '
        'margin-bottom:0.9rem;">요금제</div>'
        '<div style="background:#FFFFFF; border:1px solid #D8E6DF; border-radius:14px; '
        'padding:1.4rem 1.2rem; text-align:center;">'
        '<div style="font-size:1.15rem; font-weight:800; color:#17242C;">파일럿 기간</div>'
        '<div style="font-size:1.6rem; font-weight:800; color:#176F68; margin-top:0.4rem;">'
        "첫 프로젝트 무료</div>"
        '<div style="font-size:0.95rem; line-height:1.65; color:#5A6E6B; margin-top:0.5rem;">'
        "신용카드가 필요 없습니다. 첫 프로젝트를 무료로 시작해 보세요.<br>"
        "정식 요금제는 준비 중입니다. 출시 시 안내해 드립니다.</div>"
        "</div></div>",
        unsafe_allow_html=True,
    )
    _p_l, _p_c, _p_r = st.columns([1, 1, 1])
    with _p_c:
        if st.button(
            "첫 프로젝트 무료로 시작하기", type="primary", key="landing_pricing_btn",
            use_container_width=True,
        ):
            _enter_app()
    # 문의 섹션 (네비 '문의' 앵커 대상)
    st.markdown(
        '<div id="pp-contact" style="background:#E4F2ED; border-radius:12px; '
        'padding:1.4rem 1.2rem; margin-top:1.8rem; text-align:center;">'
        '<div style="font-size:1.15rem; font-weight:800; color:#17242C;">문의</div>'
        '<div style="font-size:0.95rem; line-height:1.65; color:#5A6E6B; margin-top:0.5rem;">'
        "PrePanel에 대해 궁금한 점이 있으시면 메트릭스로 문의해 주세요.<br>"
        "액세스 코드는 관리자에게 문의하세요.</div>"
        '<div style="margin-top:0.9rem;">'
        '<a href="https://www.metrix.co.kr" target="_blank" '
        'style="display:inline-block; background:#176F68; color:#FFFFFF; font-size:14px; '
        'font-weight:700; text-decoration:none; border-radius:8px; padding:10px 18px;">'
        "메트릭스 홈페이지 바로가기</a></div></div>",
        unsafe_allow_html=True,
    )
    # 마지막 CTA
    st.markdown(
        '<div style="text-align:center; font-size:1.25rem; font-weight:800; color:#17242C; margin:1.6rem 0 0.9rem;">'
        "설문 배포 전에, 먼저 테스트하세요.</div>",
        unsafe_allow_html=True,
    )
    _b_l, _b_c, _b_r = st.columns([1, 1, 1])
    with _b_c:
        if st.button(
            "첫 프로젝트 시작하기", type="primary", key="landing_final_btn",
            use_container_width=True,
        ):
            _enter_app()
    # 대표성 페이지의 '기능·요금제·문의'로 들어온 경우 그 구역으로 스크롤 (#86).
    # 숨김 트리거 버튼이 세션에 남긴 목표(같은 세션 이동)와 ?section= 주소
    # 진입(새 탭·새로고침)을 모두 받는다.
    _scroll_target = st.session_state.pop("landing_scroll_target", None)
    if _scroll_target not in LANDING_SECTIONS:
        _scroll_target = _resolve_landing_section(st.query_params.get("section"))
    _scroll_to_landing_section(_scroll_target)
    st.divider()
    st.caption("© 2026 MetriX · 페르소나: Nemotron-Personas-Korea (NVIDIA, CC BY 4.0)")
    st.caption(
        "합성응답자는 실측을 대체할 수 없으며, 파일럿·사전 검증 용도로만 사용합니다."
    )
def _render_projects_page():
    """프로젝트 관리 페이지 — 프로젝트명 텍스트 목록 + 프로젝트별 삭제, 생성·이름 변경.

    상단 메뉴 '프로젝트 관리'에서 들어오는 별도 페이지. 프로젝트명은
    드롭다운이 아니라 텍스트 목록으로 제시하고, 각 프로젝트마다 삭제 버튼을 둔다.
    삭제는 core/projects.py의 delete_project()를 재사용하고, 마지막 프로젝트는
    삭제할 수 없다. 삭제 후에는 남은 첫 프로젝트로 이동한다.
    """
    st.header("프로젝트 관리")
    st.caption("프로젝트 목록 · 새 프로젝트 만들기 · 이름 변경")
    if not SheetsProjectStore.is_configured():
        with st.expander("Google Sheets 연동 설정", expanded=False):
            st.markdown(SheetsProjectStore.setup_guide())
    # 프로젝트 목록 (텍스트 + 프로젝트별 열기/삭제)
    st.subheader("프로젝트 목록")
    _all_projects = _cached_list_projects()
    if not _all_projects:
        st.caption("프로젝트가 없습니다.")
    for _p in _all_projects:
        _is_current = _p["id"] == current_pid
        _label = ("● " if _is_current else "") + _p["name"]
        if _is_current:
            _label += " (현재)"
        _c_name, _c_open, _c_del = st.columns([5.0, 1.0, 1.0])
        with _c_name:
            st.markdown(_label)
        with _c_open:
            if not _is_current:
                if st.button("열기", key=f"btn_proj_open_{_p['id']}", use_container_width=True):
                    _save_current_project()
                    _load_project_to_store(_p["id"])
                    st.rerun()
        with _c_del:
            if st.button("🗑️ 삭제", key=f"btn_proj_del_{_p['id']}", use_container_width=True):
                if len(_all_projects) <= 1:
                    st.error("마지막 프로젝트는 삭제할 수 없습니다.")
                else:
                    _autosave_current_project()
                    _project_store.delete_project(_p["id"])
                    _invalidate_projects_cache()
                    _remaining = _cached_list_projects(force=True)
                    _load_project_to_store(_remaining[0]["id"])
                    store.set("page", "projects")
                    st.rerun()
    st.divider()
    # 새 프로젝트 추가
    with st.expander("➕ 새 프로젝트 추가", expanded=False):
        with st.form("new_project_form", border=False):
            new_project_name = st.text_input("프로젝트 이름")
            create_submitted = st.form_submit_button(
                "프로젝트 만들기", use_container_width=True
            )
        if create_submitted:
            try:
                new_pid = _project_store.create_project(new_project_name)
            except ValueError as e:
                st.error(str(e))
            else:
                _invalidate_projects_cache()
                _save_current_project()
                _load_project_to_store(new_pid)
                st.rerun()
    # 이름 변경 (현재 프로젝트)
    with st.expander("이름 변경", expanded=False):
        cur_meta = _project_store.get_meta(current_pid)
        new_name = st.text_input(
            "프로젝트 이름",
            value=cur_meta.get("name", ""),
            key=f"project_rename_input_{current_pid}",
        )
        if st.button("이름 변경", key="btn_rename_project"):
            try:
                _project_store.rename_project(current_pid, new_name)
            except ValueError as e:
                st.error(str(e))
            else:
                st.rerun()


def _render_ai_settings():
    """AI 설정 팝오버 — 제공자 선택, 내 API 키, 인증 상태, 작업 요약."""
    from core.providers import PROVIDER_REGISTRY
    provider_ids = list(PROVIDER_REGISTRY.keys())
    provider_labels = {pid: PROVIDER_REGISTRY[pid].label for pid in provider_ids}
    selected_pid = st.selectbox(
        "AI 제공자",
        options=provider_ids,
        format_func=lambda pid: provider_labels[pid],
        index=provider_ids.index(store.get("provider")) if store.get("provider") in provider_ids else 0,
        key="provider_select",
    )
    if selected_pid != store.get("provider"):
        store.set("provider", selected_pid)
        st.rerun()
    provider = get_provider(store.get("provider"))
    # 사용자 API 키 직접 입력 (기본: 미사용)
    use_custom = st.checkbox(
        "🔑 내 API 키 사용", value=False, key=f"use_custom_{store.get('provider')}"
    )
    user_key = ""
    if use_custom:
        user_key = st.text_input(
            "API 키 직접 입력",
            type="password",
            placeholder=f"{provider.label} API 키를 입력하세요",
            key=f"custom_key_{store.get('provider')}",
            help="입력한 키는 브라우저 세션 메모리에만 보관되며, 서버에 저장되지 않습니다. 페이지를 새로고침하면 사라집니다.",
        )
        st.caption("⚠️ 입력한 API 키는 저장되지 않습니다. 브라우저를 닫거나 새로고침하면 다시 입력해야 합니다.")
    # 체크 해제 시 커스텀 키 제거 (secrets 키로 복귀)
    if not use_custom and provider.has_custom_key():
        provider.clear_custom_key()
    if use_custom:
        col_test, col_clear = st.columns(2)
        with col_test:
            if st.button("키 테스트", use_container_width=True):
                if not user_key.strip():
                    st.warning("먼저 API 키를 입력하세요.")
                else:
                    with st.spinner("키 유효성 확인 중..."):
                        ok_test, msg_test = provider.test_key(user_key)
                    if ok_test:
                        provider.set_custom_key(user_key)
                        st.success(msg_test)
                        st.rerun()
                    else:
                        st.error(msg_test)
        with col_clear:
            if provider.has_custom_key():
                if st.button("키 지우기", use_container_width=True):
                    provider.clear_custom_key()
                    st.rerun()
    ok, msg = auth_status(store.get("provider"))
    st.write(f"선택: **{provider.label}**")
    st.caption(f"모델: {current_model()}")
    if ok:
        st.success(msg)
    else:
        st.error(msg)
    n_q = len(store.get("questions"))
    n_t = len(store.get("transcripts"))
    st.divider()
    st.caption(f"문항 {n_q}개 · 페르소나 차원 {len(store.get('persona_dims'))}개")
    if store.get("learned"):
        st.caption(f"분포 학습됨 ({store.get('learned_file')})")
    if n_t:
        st.caption(f"인터뷰 트랜스크립트 {n_t}건")


@st.dialog("⚙️ AI 설정", width="large")
def ai_settings_dialog():
    """AI 설정 다이얼로그 — _render_ai_settings() 본문 재사용."""
    _render_ai_settings()


def _render_header():
    """상단 헤더 (Qualtrics 카피) — 로고 + 더보기 팝오버 + 저장 + 도움말 + 내 계정.

    더보기 메뉴는 3개만 둔다: 대표성 + 프로젝트 관리·업데이트 기록
    (별도 페이지로 이동). 단계 이동은 스테퍼가 유일한 수단이다 (A안).
    내 계정: AI 설정 다이얼로그 + 로그아웃 + 액세스 코드 확인 표시.
    알림 종·전환기는 해당 기능이 없어 넣지 않는다.
    """
    # 모바일(≤768px) 헤더 2줄 (A안): 로고 줄 + 버튼 줄. _render_header()는
    # 앱에서만 실행되므로 랜딩 전용 CSS와 겹치지 않는다. :has()로 헤더
    # 블록만 골라 적용한다 (실행 환경에서 확인 필요 — VERIFICATION.md 참조).
    st.markdown(
        """
        <style>
        @media (max-width: 768px) {
          div[data-testid="stHorizontalBlock"]:has([class*="st-key-main_menu_"]) {
            flex-wrap: wrap !important;
            gap: 0.25rem !important;
          }
          div[data-testid="stHorizontalBlock"]:has([class*="st-key-main_menu_"]) > [data-testid="stColumn"] {
            flex: 1 1 auto !important;
            min-width: 0 !important;
          }
          div[data-testid="stHorizontalBlock"]:has([class*="st-key-main_menu_"]) > [data-testid="stColumn"]:first-child {
            flex: 1 1 100% !important;
          }
        }
        </style>
        """,
        unsafe_allow_html=True,
    )
    c_logo, c_menu, c_home, c_save, c_help, c_account = st.columns(
        [4.6, 1.0, 0.9, 0.7, 0.4, 1.3], vertical_alignment="center"
    )
    with c_logo:
        _proj_name = ""
        try:
            _pid = store.get("project_id")
            if _pid:
                # 헤더 프로젝트명도 매 rerun마다 시트를 읽지 않게 캐시한다.
                _name_key = f"_proj_name_cache_{_pid}"
                _cached_name = st.session_state.get(_name_key)
                if _cached_name is None:
                    _meta = _project_store.get_meta(_pid)
                    _cached_name = (_meta or {}).get("name", "")
                    st.session_state[_name_key] = _cached_name
                _proj_name = _cached_name
        except Exception:
            _proj_name = ""
        _proj_line = (
            f'<div style="font-size:12px; color:#176F68; font-weight:700; margin-top:2px; line-height:1.4;">'
            f"📁 {_proj_name}</div>"
            if _proj_name
            else ""
        )
        st.markdown(
            # 부제 겹침 수정 (B-8): 제목·부제·프로젝트명을 세로 flex 컬럼으로
            # 나누고 음수 마진(margin-top:-2px)을 없앴다. 제목 줄이 좁은
            # 헤더 컬럼에서 줄바꿈돼도 부제가 위로 당겨지지 않는다.
            '<div style="display:flex; flex-direction:column; line-height:1.4;">'
            '<div style="display:flex; align-items:baseline; gap:10px; flex-wrap:wrap;">'
            '<span style="font-size:20px; font-weight:800; color:#176F68; white-space:nowrap;">MetriX</span>'
            '<span style="font-size:15px; font-weight:700; white-space:nowrap;">AI 합성응답자 기반 Pre-test</span>'
            "</div>"
            '<div style="font-size:12px; color:#5A6E6B; margin-top:2px; line-height:1.4;">'
            "Synthetic Respondent Pre-Test</div>" + _proj_line,
            unsafe_allow_html=True,
        )
    with c_menu:
        # 페이지 이동 시 드롭다운이 닫히게 키를 페이지·단계에 묶는다 (B-5).
        # 키가 바뀌면 팝오버가 새로 마운트돼 닫힌 상태로 시작한다.
        # (requirements.txt의 streamlit은 버전 고정이 없어 최신 버전이
        # 설치되므로 popover의 key 인자를 쓸 수 있다.)
        with st.popover(
            "⋯ 더보기",
            key=f"main_menu_{store.get('page')}_{store.get('step')}",
            use_container_width=True,
        ):
            # 단계 이동 항목은 두지 않는다 — 단계 이동은 스테퍼가 유일한 수단이다 (A안).
            if st.button("대표성", key="btn_mainmenu_product", use_container_width=True):
                st.session_state["show_product"] = True
                st.query_params["page"] = "product"
                st.rerun()
            if st.button("프로젝트 관리", key="btn_mainmenu_project_mgmt", use_container_width=True):
                goto_page("projects")
            if st.button("업데이트 기록", key="btn_mainmenu_update_log", use_container_width=True):
                goto_page("updates")
    with c_home:
        if st.button("🏠 랜딩", key="btn_go_landing", use_container_width=True, help="랜딩페이지로 돌아가기"):
            st.session_state["show_landing"] = True
            st.rerun()
    with c_save:
        if st.button("💾 저장", key="btn_save_project", use_container_width=True):
            # 성공 시에만 저장 완료를 표시한다. 실패·임시 저장은
            # _save_current_project()가 직접 경고/에러로 알린다.
            if _save_current_project() == "ok":
                st.success("저장되었습니다.")
    with c_help:
        if st.button("?", key="btn_help_theory", use_container_width=True, help="이론적 배경"):
            theory_dialog()
    with c_account:
        with st.popover("👤 내 계정", use_container_width=True):
            st.caption("🔓 액세스 코드 확인됨")
            if st.button("⚙️ AI 설정", key="btn_account_ai_settings", use_container_width=True):
                ai_settings_dialog()
            if st.button("로그아웃", key="btn_account_logout", use_container_width=True):
                st.session_state["access_granted"] = False
                store.set("project_id", None)
                st.rerun()
    # 2행: 작업 순서 가이드 + 저장 상태
    _render_workflow_guide()
    _render_save_status()


def _render_stepper():
    """1~5단계 진행 표시 (완료 ✓ · 현재 · 예정). 버튼을 누르면 해당 단계로 이동한다.

    완료 여부는 현재 단계보다 앞에 있느냐가 아니라 _step_completion()의
    실제 완료 기준이다 (B-3). 현재 단계는 완료됐어도 '현재'로 표시한다.
    """
    # 모바일(≤768px) 스테퍼: 가로 스크롤·압축 + 상단 고정 (A안). :has()로
    # 스테퍼 블록만 골라 적용하므로 다른 가로 컬럼에는 영향을 주지 않는다.
    # sticky는 Streamlit 메인 스크롤 구조에 따라 동작하지 않을 수 있어
    # 실행 환경에서 확인이 필요하다 (VERIFICATION.md 참조).
    st.markdown(
        """
        <style>
        @media (max-width: 768px) {
          div[data-testid="stHorizontalBlock"]:has([class*="st-key-stepper_"]) {
            position: sticky !important;
            top: 0 !important;
            z-index: 100 !important;
            background: #F8F9F6 !important;
            padding-bottom: 0.35rem !important;
            flex-wrap: nowrap !important;
            overflow-x: auto !important;
          }
          div[data-testid="stHorizontalBlock"]:has([class*="st-key-stepper_"]) > [data-testid="stColumn"] {
            flex: 0 0 auto !important;
            min-width: max-content !important;
          }
          [class*="st-key-stepper_"] button {
            white-space: nowrap !important;
          }
          [class*="st-key-stepper_"] button p {
            font-size: 13px !important;
          }
        }
        </style>
        """,
        unsafe_allow_html=True,
    )
    current_step = store.get("step")
    done = _step_completion()
    cols = st.columns(5)
    for step_number, step_name in enumerate(STEPS, start=1):
        status = (
            "current" if step_number == current_step
            else "complete" if done.get(step_number)
            else "upcoming"
        )
        mark = "✓ " if status == "complete" else ""
        with cols[step_number - 1]:
            if st.button(
                f"{mark}{step_number}. {step_name}",
                key=f"stepper_{status}_{step_number}",
                use_container_width=True,
                type="primary" if status == "current" else "secondary",
                help="현재 단계" if status == "current" else f"{step_name} 단계로 이동",
            ):
                goto(step_number)
step = store.get("step")


# ----------------------------------------------------------------------------
# Step 1: 설문 설계
# ----------------------------------------------------------------------------
def _replace_questionnaire(questions):
    store.set("questions", questions)
    st.session_state["questionnaire_revision"] = st.session_state.get("questionnaire_revision", 0) + 1
    for state_key in ("learned", "learned_file", "results_df", "gen_meta",
                      "gen_estimation", "gen_execution", "ppi_results"):
        store.set(state_key, None)

def step1():



    parse_notice = st.session_state.pop("questionnaire_parse_notice", None)
    if parse_notice:
        st.success(parse_notice["success"])
        if parse_notice.get("info"):
            st.info(parse_notice["info"])
        if parse_notice.get("warning"):
            st.warning(parse_notice["warning"])

    questions = store.get("questions")
    sample_texts = {q["text"] for q in q_service.load_sample_questions()}
    custom_questions = [q for q in questions if q["text"] not in sample_texts]
    if custom_questions and len(custom_questions) < len(questions):
        _replace_questionnaire(custom_questions)
        _save_current_project()
        st.rerun()
    question_namespace = f"{store.get('project_id')}_{st.session_state.get('questionnaire_revision', 0)}"

    if not questions:
        with st.container(border=True):
            st.write("아직 문항이 없습니다. 샘플 설문으로 시작하거나 직접 추가하세요.")
            if st.button("샘플 설문 불러오기", type="primary"):
                _replace_questionnaire(q_service.load_sample_questions())
                st.rerun()

    # 설문지 파일 자동 인식 (PDF/HWPX/DOC/DOCX)
    with st.expander("📄 설문지 파일에서 자동 인식 (PDF/HWPX/DOC/DOCX)", expanded=False):
        st.caption("설문지 파일을 업로드하면 AI가 문항·보기·분기 로직을 자동 파싱합니다.")
        doc_file = st.file_uploader(
            "파일 선택 (PDF, HWPX, DOC, DOCX)", type=["pdf", "hwpx", "doc", "docx"], key="pdf_upload")
        if doc_file is not None:
            if st.button("문항 자동 인식 시작", type="primary", key="pdf_parse"):
                with st.spinner("파일을 분석하고 있습니다..."):
                    try:
                        doc_text = PdfQuestionnaireService.extract_text_auto(
                            doc_file.read(), doc_file.name)
                        if not doc_text.strip():
                            st.error("파일에서 텍스트를 추출하지 못했습니다. 스캔 이미지 PDF는 지원하지 않습니다.")
                        else:
                            parsed = PdfQuestionnaireService.parse_questions(
                                doc_text, store.get("provider"))
                            if not parsed:
                                st.error("문항 파싱에 실패했습니다. 파일 내용을 확인해주세요.")
                            else:
                                # PDF 인식 결과로 기존 문항을 대체 (기본 문항 제거)
                                new_questions = []
                                for pq in parsed:
                                    pq["id"] = q_service.new_question_id(new_questions)
                                    new_questions.append(pq)
                                _replace_questionnaire(new_questions)
                                n_branch = sum(1 for q in parsed if q.get("branching"))
                                stats = PdfQuestionnaireService.last_parse_stats
                                chunk_note = ""
                                if stats.get("total_chunks", 1) > 1:
                                    chunk_note = (
                                        f" {stats['total_chunks']}개 구간으로 나누어 분석했습니다."
                                    )
                                st.session_state["questionnaire_parse_notice"] = {
                                    "success": (
                                        f"{len(parsed)}개 문항을 인식했습니다.{chunk_note} "
                                        f"기존 문항은 제거되었습니다. "
                                        f"(분기 로직 {n_branch}건 포함)"
                                    ),
                                    "info": "",
                                    "warning": "",
                                }
                                if stats.get("duplicates_removed", 0):
                                    st.session_state["questionnaire_parse_notice"]["info"] = (
                                        f"겹치는 구간에서 중복 인식된 "
                                        f"{stats['duplicates_removed']}개 문항을 정리했습니다."
                                    )
                                if stats.get("failed_chunks", 0):
                                    st.session_state["questionnaire_parse_notice"]["warning"] = (
                                        f"{stats['failed_chunks']}개 구간은 AI 응답을 받지 못해 "
                                        "해당 구간의 문항이 일부 누락될 수 있습니다."
                                    )
                                if stats.get("likert_without_options", 0):
                                    _prev_warning = st.session_state[
                                        "questionnaire_parse_notice"].get("warning") or ""
                                    st.session_state["questionnaire_parse_notice"]["warning"] = (
                                        (_prev_warning + " " if _prev_warning else "")
                                        + f"척도형(리커트) 문항 {stats['likert_without_options']}개의 "
                                        "원문 보기를 인식하지 못해 기본 5점 보기로 처리했습니다. "
                                        "원문 척도(4점·7점 등)와 다르면 문항을 확인해 주세요."
                                    )
                                st.rerun()
                    except Exception as e:
                        st.error(f"처리 중 오류: {e}")

    for idx, q in enumerate(questions):
        with st.expander(_escape_markdown_label(q_service.question_summary(q)), expanded=False):
            new_text = st.text_input("문항 내용", value=q["text"], key=f"qtext_{question_namespace}_{q['id']}")
            if new_text != q["text"]:
                q["text"] = new_text
                store.set("questions", questions)
            qtype = get_question_type(q["type"])
            if qtype.needs_options:
                opts_raw = st.text_area(
                    "보기 (한 줄에 하나씩)",
                    value="\n".join(q.get("options", [])),
                    key=f"qopts_{question_namespace}_{q['id']}",
                )
                q["options"] = [o.strip() for o in opts_raw.split("\n") if o.strip()]
                store.set("questions", questions)
            elif qtype.name == "likert":
                # 리커트(척도)는 원문 보기를 그대로 보존한다. 4점·7점처럼
                # 5점이 아닌 척도가 5점으로 바뀌지 않았는지 여기서 확인한다.
                st.caption(
                    f"척도 보기(원문 보존 · {qtype.scale_points(q)}점): "
                    + " / ".join(qtype.options_for(q)))
            # 분기 로직 표시/편집
            branching = st.text_input(
                "분기 로직 (예: 문3에서 ① 응답 시 문5로 이동)",
                value=q.get("branching", ""),
                key=f"qbranch_{question_namespace}_{q['id']}",
            )
            if branching != q.get("branching", ""):
                q["branching"] = branching
                store.set("questions", questions)
            c1, c2, c3 = st.columns(3)
            with c1:
                if st.button("위로", key=f"qup_{q['id']}", disabled=idx == 0):
                    questions[idx - 1], questions[idx] = questions[idx], questions[idx - 1]
                    store.set("questions", questions)
                    st.rerun()
            with c2:
                if st.button("아래로", key=f"qdown_{q['id']}", disabled=idx == len(questions) - 1):
                    questions[idx + 1], questions[idx] = questions[idx], questions[idx + 1]
                    store.set("questions", questions)
                    st.rerun()
            with c3:
                if st.button("삭제", key=f"qdel_{q['id']}"):
                    questions.pop(idx)
                    store.set("questions", questions)
                    st.rerun()

    st.subheader("문항 추가")
    # 문항 유형 선택을 폼 바깥에 두어 변경 시 즉시 리런되도록 함
    # (폼 안에서는 selectbox 변경이 리런을 유발하지 않아 보기 입력란이 갱신되지 않는 버그)
    qtype_name = st.selectbox(
        "문항 유형",
        options=list(QUESTION_TYPE_REGISTRY.keys()),
        format_func=lambda k: QUESTION_TYPE_REGISTRY[k].label,
        key="add_qtype",
    )
    with st.container(border=True):
        with st.form("add_question", border=False):
            qtext = st.text_input("문항 내용")
            qopts = ""
            if get_question_type(qtype_name).needs_options:
                qopts = st.text_area("보기 (한 줄에 하나씩 입력)")
            qbranch = st.text_input("분기 로직 (선택사항)")
            submitted = st.form_submit_button("추가", type="primary")
        if submitted:
            opts = [o.strip() for o in qopts.split("\n") if o.strip()]
            qdict = {
                "id": q_service.new_question_id(questions),
                "text": qtext.strip(),
                "type": qtype_name,
                "options": opts,
                "branching": qbranch.strip(),
            }
            errs = q_service.validate_question(qdict)
            if errs:
                for e in errs:
                    st.error(e)
            else:
                if questions and all(q["text"] in sample_texts for q in questions):
                    questions = []
                    qdict["id"] = q_service.new_question_id(questions)
                questions.append(qdict)
                _replace_questionnaire(questions)
                st.rerun()

    st.divider()
    st.button(
        "다음: 응답자 구성 →",
        type="primary",
        disabled=not questions,
        on_click=lambda: goto(2),
    )
    if not questions:
        st.caption("문항을 1개 이상 추가해야 다음 단계로 이동할 수 있습니다.")


# ----------------------------------------------------------------------------
# Step 2: 응답자 구성 — Nemotron 쿼터 UI
# ----------------------------------------------------------------------------
_NEMOTRON_QUOTA_DIMS = {
    "연령대": [label for label, _, _ in AGE_BANDS],
    "성별": ["여성", "남성"],
    "지역": list(REGION_MAP.keys()),
}


def _render_nemotron_quota_ui() -> bool:
    """Nemotron 쿼터 입력 UI. 발췌본 로드 상태와 합계 검증을 함께 보여준다.

    Phase 2: 비율/건수 쿼터 방식 선택, 지역 단위(권역/시도) 선택,
    조사 주제별 페르소나 측면 선택을 지원한다.

    Returns:
        쿼터가 유효한지 (비율 모드: 모든 차원 합계 100% + 발췌본 로드 성공,
        건수 모드: 셀 1개 이상 등록 + 발췌본 로드 성공).
    """
    try:
        records = load_nemotron_extract()
    except ValueError as exc:
        st.error(str(exc))
        st.info("Nemotron 출처를 쓸 수 없습니다. "
                "발췌본 파일(data/nemotron_personas_10k.parquet)을 확인해 주세요.")
        return False
    st.success(
        f"Nemotron 발췌본 {len(records):,}건 로드됨 "
        f"({NEMOTRON_EXTRACT_VERSION}, {NEMOTRON_EXTRACT_RELEASE_DATE})"
    )

    # (c) 지역 단위 선택 (비율·건수 공통)
    level = st.radio(
        "지역 단위", options=["region", "province"],
        format_func=lambda k: {"region": "권역 (5개)",
                               "province": "시도 (17개)"}[k],
        index=0 if store.get("nemotron_region_level") != "province" else 1,
        horizontal=True, key="nemotron_region_level_radio",
    )
    if level != store.get("nemotron_region_level"):
        store.set("nemotron_region_level", level)
        store.set("nemotron_quotas",
                  nemotron_default_quotas(records, region_level=level))
        # 지역 키 체계가 바뀌므로 건수 쿼터는 초기화한다.
        store.set("nemotron_count_quotas", None)
        st.rerun()
    region_cats = (list(NEMOTRON_PROVINCES) if level == "province"
                   else list(REGION_MAP.keys()))

    # (a) 쿼터 방식 선택
    mode = st.radio(
        "쿼터 방식", options=["ratio", "count"],
        format_func=lambda k: {"ratio": "비율 쿼터 (%)",
                               "count": "건수 쿼터 (셀별 목표 건수)"}[k],
        index=0 if store.get("nemotron_quota_mode") != "count" else 1,
        horizontal=True, key="nemotron_quota_mode_radio",
    )
    store.set("nemotron_quota_mode", mode)

    quotas = store.get("nemotron_quotas")
    if (not quotas
            or set(quotas.get("지역", {}).keys()) != set(region_cats)):
        quotas = nemotron_default_quotas(records, region_level=level)
        store.set("nemotron_quotas", quotas)

    valid = True
    if mode == "count":
        # (b) 건수 쿼터 입력 UI
        st.caption("건수 쿼터가 비율 쿼터보다 우선합니다. 비율 쿼터는 무시됩니다.")
        counts = store.get("nemotron_count_quotas") or {}
        c1, c2, c3, c4 = st.columns(4)
        age = c1.selectbox("연령대", [label for label, _, _ in AGE_BANDS],
                           key="count_age")
        sex = c2.selectbox("성별", ["여성", "남성"], key="count_sex")
        region_key = c3.selectbox("지역", region_cats, key="count_region")
        n_cell = c4.number_input("건수", min_value=1, max_value=MAX_RESPONDENTS, value=10,
                                 step=1, key="count_n")
        if st.button("셀 추가", key="count_add"):
            counts[f"{age}|{sex}|{region_key}"] = int(n_cell)
            store.set("nemotron_count_quotas", counts)
            st.rerun()
        for key in sorted(counts):
            col_l, col_r = st.columns([5, 1])
            with col_l:
                st.write(f"{key.replace('|', ' · ')} — {counts[key]}건")
            with col_r:
                if st.button("삭제", key=f"count_del_{key}"):
                    del counts[key]
                    store.set("nemotron_count_quotas", counts)
                    st.rerun()
        total = sum(counts.values())
        st.write(f"건수 쿼터 합계: {total}건")
        if total <= 0:
            st.error("건수 쿼터 셀을 1개 이상 추가해 주세요.")
            valid = False
        st.caption("합계가 생성 인원과 다르면 생성 시 경고가 기록되고, 부족분은 "
                   "발췌본 분포대로 채우거나 가장 큰 셀부터 줄여 맞춥니다. "
                   "생성 인원은 생성 단계에서 정합니다.")
        if level == "province":
            st.caption("시도 단위 셀 부족 시 권역으로 완화합니다. 예: 제주 70대 "
                       "여성은 발췌본에 11건뿐이라 강원·제주 권역에서 채우고 "
                       "완화 기록을 남깁니다.")
    else:
        dims = {"연령대": [label for label, _, _ in AGE_BANDS],
                "성별": ["여성", "남성"],
                "지역": region_cats}
        for dim, cats in dims.items():
            with st.container(border=True):
                st.subheader(dim)
                dim_quota = quotas.setdefault(dim, {})
                cols = st.columns(max(1, len(cats)))
                for i, cat in enumerate(cats):
                    with cols[i % len(cols)]:
                        v = st.number_input(
                            cat, min_value=0.0, max_value=100.0,
                            value=float(dim_quota.get(cat, 0.0)),
                            step=1.0, key=f"nemotron_pct_{dim}_{cat}",
                        )
                        dim_quota[cat] = v
                store.set("nemotron_quotas", quotas)
                total = sum(dim_quota.get(c, 0.0) for c in cats)
                if abs(total - 100.0) > 0.01:
                    st.error(f"합계가 100%가 아닙니다 (현재 {total:.1f}%).")
                    valid = False
                else:
                    st.success("합계 100% 확인")
    if st.button("쿼터 초기화 (발췌본 분포대로)"):
        store.set("nemotron_quotas",
                  nemotron_default_quotas(records, region_level=level))
        store.set("nemotron_count_quotas", None)
        st.rerun()

    # (d) 측면 선택 (조사 주제별)
    facets = st.multiselect(
        "프롬프트에 쓸 페르소나 측면 (조사 주제별 선택)",
        options=list(NEMOTRON_ALL_FACETS),
        format_func=lambda f: NEMOTRON_FACET_LABELS[f],
        default=list(store.get("nemotron_facets") or NEMOTRON_FACETS),
        key="nemotron_facets_select",
    )
    store.set("nemotron_facets", facets or None)
    st.caption("기본값은 요약+직업입니다. 예: 식생활 조사는 식생활·가족을 "
               "추가하세요. 여행·스포츠·예술은 10,000건 발췌본에 없어 "
               "지금은 반영되지 않습니다.")
    st.caption(
        "초기값은 발췌본 분포 그대로입니다. 비율 쿼터는 합계가 100%가 아니면 "
        "다음 단계로 이동할 수 없습니다. 좁은 셀(예: 제주 70대 이상 여성)은 "
        "발췌본에 부족할 수 있으며, 이 경우 완화 규칙에 따라 채우고 완화 "
        "기록을 결과에 남깁니다."
    )
    return valid


# ----------------------------------------------------------------------------
# 청소년 모드 쿼터 UI (#16)
# ----------------------------------------------------------------------------
# 화면에서 편집하는 축 (학년·고교유형은 조건부 자동 배분이라 편집하지 않는다).
YOUTH_QUOTA_EDITABLE_DIMS = ("성별", "학교급", "지역", "가족유형", "학업성적",
                             "경제수준")


def _youth_quota_defaults() -> dict:
    """청소년 쿼터 기본값 (core/youth_persona의 깊은 복사)."""
    return default_youth_dims()


def _render_youth_quota_ui() -> bool:
    """청소년 모드 쿼터 입력 UI (#16).

    편집: 성별·학교급·지역·가족유형·학업성적·경제수준 (기본값 = 인구구성 분포).
    자동: 학년(학교급 안에서 조건부)·고교유형(고등학교만).

    Returns:
        쿼터가 유효한지 (필수 축이 모두 있고 축별 합계 100%).
    """
    st.markdown(
        '<div style="font-size:0.95rem; line-height:1.65; color:#334155;">'
        "청소년 모드: 만 10~18세 재학생 패널을 <b>구조화 축만으로</b> "
        "구성합니다(자유서술·정치 축 없음). 초기값은 2024 아동·청소년 "
        "인권실태조사 인구구성 분포이고, 학교급만 최대잔여법으로 정확히 "
        "배분합니다. 이 모드는 <b>내부 검증 전용</b>입니다.</div>",
        unsafe_allow_html=True,
    )
    st.caption(f"쿼터 근거: {YOUTH_SOURCE_NOTE}")

    dims = store.get("youth_dims")
    if not dims:
        dims = _youth_quota_defaults()
    else:
        dims = {k: dict(v) for k, v in dims.items()}
    # 필수 축이 빠진 옛 상태도 기본값으로 메운다 (화면이 빈 축을 보여주지 않게).
    defaults = _youth_quota_defaults()
    for dim, dist in defaults.items():
        dims.setdefault(dim, dict(dist))

    for dim in YOUTH_QUOTA_EDITABLE_DIMS:
        cats = list(dims.get(dim, {}).keys())
        if not cats:
            continue
        with st.container(border=True):
            st.subheader(dim)
            cols = st.columns(max(1, min(len(cats), 4)))
            for i, cat in enumerate(cats):
                with cols[i % len(cols)]:
                    dims[dim][cat] = st.number_input(
                        cat, min_value=0.0, max_value=100.0,
                        value=float(dims[dim].get(cat, 0.0)),
                        step=1.0, key=f"youth_pct_{dim}_{cat}",
                    )
            total = sum(float(v) for v in dims[dim].values())
            if abs(total - 100.0) > 0.01:
                st.error(f"합계가 100%가 아닙니다 (현재 {total:.1f}%).")
            else:
                st.success("합계 100% 확인")

    store.set("youth_dims", dims)

    st.caption(
        "학년은 학교급 안에서 조건부로, 고교유형은 고등학교에서만 자동 "
        "배분됩니다 (화면에서 편집하지 않습니다). n=300이면 조손·기타 "
        "가족유형은 3~4명 수준이라 방향 판정은 양부모 vs 한부모만 봅니다."
    )
    if st.button("청소년 쿼터 초기화 (기본값)"):
        # 위젯 세션 값이 남아 있으면 초기화가 화면에 반영되지 않는다.
        for key in [k for k in list(st.session_state)
                    if str(k).startswith("youth_pct_")]:
            del st.session_state[key]
        store.set("youth_dims", _youth_quota_defaults())
        st.rerun()

    return not validate_youth_dims(dims)


# ----------------------------------------------------------------------------
# C3 교차쿼터 표시 (워커 D, 표시 전용 — 편집 기능 없음)
# ----------------------------------------------------------------------------
def _cross_quota_display_data(n_ref: int) -> dict:
    """관심도×성향 3×3 교차쿼터 표시용 데이터 (순수 함수).

    core/cross_quota.py의 CROSS_QUOTA(결합분포)와 cell_counts(정수 셀 인원)
    에서만 계산한다. 분포 수치는 여기에 두지 않는다 (단일 출처).

    Args:
        n_ref: 셀 인원의 기준 인원 (양수).

    Returns:
        {"n": int, "cells": [{"관심도","성향","비중","인원"} ... 9개],
         "row_totals": {관심도: {"비중","인원"}},
         "col_totals": {성향: {"비중","인원"}}}
        비중은 비율(합 1), 인원은 정수(합 n_ref).
    """
    from core.cross_quota import (CROSS_QUOTA, IDEOLOGY_LEVELS,
                                  INTEREST_LEVELS, cell_counts)
    n = int(n_ref)
    if n <= 0:
        raise ValueError("기준 인원은 양수여야 합니다.")
    counts = cell_counts(CROSS_QUOTA, n)
    cells = []
    for interest in INTEREST_LEVELS:
        for ideology in IDEOLOGY_LEVELS:
            cells.append({
                "관심도": interest,
                "성향": ideology,
                "비중": float(CROSS_QUOTA[interest][ideology]),
                "인원": int(counts[interest][ideology]),
            })
    row_totals = {
        interest: {
            "비중": sum(CROSS_QUOTA[interest].values()),
            "인원": sum(counts[interest].values()),
        }
        for interest in INTEREST_LEVELS
    }
    col_totals = {
        ideology: {
            "비중": sum(CROSS_QUOTA[i][ideology] for i in INTEREST_LEVELS),
            "인원": sum(counts[i][ideology] for i in INTEREST_LEVELS),
        }
        for ideology in IDEOLOGY_LEVELS
    }
    return {"n": n, "cells": cells,
            "row_totals": row_totals, "col_totals": col_totals}


def _render_cross_quota_table() -> None:
    """2단계에 관심도×성향 3×3 표를 표시한다 (표시 전용).

    셀 인원의 기준 인원은 저장된 생성 인원(store "n")이 있으면 그 값,
    없으면 300명이다 (2단계는 4단계 n 입력 전이라 n이 아직 없을 수 있다).
    편집 위젯은 넣지 않는다.
    """
    try:
        _n_ref = int(store.get("n") or 300)
    except (TypeError, ValueError):
        _n_ref = 300
    if _n_ref <= 0:
        _n_ref = 300
    data = _cross_quota_display_data(_n_ref)
    st.subheader("관심도 × 성향 교차쿼터 (참고용)")
    st.caption(
        f"기준 인원 {_n_ref}명 — 저장된 생성 인원이 있으면 그 값, "
        "없으면 300명 기준입니다. 표시 전용이며 편집할 수 없습니다."
    )
    _rows = []
    for _interest in ("높음", "보통", "낮음"):
        _row = {"관심도": _interest}
        for _cell in data["cells"]:
            if _cell["관심도"] == _interest:
                _row[_cell["성향"]] = (
                    f"{_cell['인원']}명 ({_cell['비중'] * 100:.1f}%)")
        _rt = data["row_totals"][_interest]
        _row["합계"] = f"{_rt['인원']}명 ({_rt['비중'] * 100:.1f}%)"
        _rows.append(_row)
    _total_row = {"관심도": "합계"}
    for _ideology in ("진보", "중도", "보수"):
        _ct = data["col_totals"][_ideology]
        _total_row[_ideology] = f"{_ct['인원']}명 ({_ct['비중'] * 100:.1f}%)"
    _total_row["합계"] = f"{data['n']}명 (100.0%)"
    _rows.append(_total_row)
    st.dataframe(pd.DataFrame(_rows), use_container_width=True, hide_index=True)
    st.caption(
        "출처: 한국행정연구원 2025 사회통합실태조사 주변분포 + "
        "한국복지패널 2024 관심도 주변분포, IPF 결합"
        "(보도 경유 확인, 원표 대조 후속)."
    )


# ----------------------------------------------------------------------------
# Step 2: 응답자 구성
# ----------------------------------------------------------------------------
def step2():



    source = store.get("persona_source") or "nemotron"
    source = st.radio(
        "페르소나 출처",
        options=list(PERSONA_SOURCES.keys()),
        format_func=lambda k: PERSONA_SOURCES[k],
        index=list(PERSONA_SOURCES.keys()).index(source)
        if source in PERSONA_SOURCES else 0,
        horizontal=True,
        key="persona_source_radio",
    )
    if source != store.get("persona_source"):
        store.set("persona_source", source)
        st.rerun()
    if source == "nemotron":
        # 긴 설명 캡션은 흐린 회색 st.caption 대신 진한 슬레이트 색으로 (B-8).
        st.markdown(
            '<div style="font-size:0.95rem; line-height:1.65; color:#334155;">'
            "실측 분포 기반: NVIDIA Nemotron-Personas-Korea(v1.0)의 한국인 "
            "페르소나 100만 건에서 계층추출한 10,000건 발췌본에서 쿼터대로 추출합니다. "
            "손으로 정한 가중치가 아니라 실측 분포에서 샘플링하므로 패널 구성이 "
            "모집단을 닮았다는 근거를 제시할 수 있습니다.</div>",
            unsafe_allow_html=True,
        )
    elif source == "youth":
        # 청소년 모드(#16): 내부 검증 전용임을 2단계에서부터 알린다.
        st.markdown(
            '<div style="font-size:0.95rem; line-height:1.65; color:#334155;">'
            "청소년 모드: 초·중·고 재학생을 구조화 축(성별·학교급·학년·지역·"
            "가족유형·학업성적·경제수준·고교유형)으로 구성합니다. 정치 축과 "
            "자유서술 프로필은 쓰지 않습니다. 이 모드는 <b>내부 검증 전용</b>이며, "
            "결과는 실제 아동·청소년 응답이 아닙니다.</div>",
            unsafe_allow_html=True,
        )

    dims = store.get("persona_dims")
    valid = True

    manual_dims = list(dims.keys()) if source == "manual" else []
    for dim in manual_dims:
        with st.container(border=True):
            h1, h2 = st.columns([5, 1])
            with h1:
                st.subheader(dim)
            with h2:
                if st.button("차원 삭제", key=f"dimdel_{dim}"):
                    del dims[dim]
                    store.set("persona_dims", dims)
                    st.rerun()
            cats = dims[dim]
            cols = st.columns(max(1, len(cats)))
            for i, cat in enumerate(list(cats.keys())):
                with cols[i % len(cols)]:
                    v = st.number_input(
                        cat, min_value=0.0, max_value=100.0, value=float(cats[cat]),
                        step=1.0, key=f"pct_{dim}_{cat}",
                    )
                    cats[cat] = v
            store.set("persona_dims", dims)
            total = sum(cats.values())
            if abs(total - 100.0) > 0.01:
                st.error(f"합계가 100%가 아닙니다 (현재 {total:.1f}%).")
                valid = False
            else:
                st.success("합계 100% 확인")
            c1, c2 = st.columns(2)
            with c1:
                new_cat = st.text_input("구분 추가", key=f"newcat_{dim}", placeholder="예: 70대")
            with c2:
                st.write("")
                if st.button("구분 추가 실행", key=f"addcat_{dim}") and new_cat.strip():
                    cats[new_cat.strip()] = 0.0
                    store.set("persona_dims", dims)
                    st.rerun()
            for cat in list(cats.keys()):
                if st.button(f"'{cat}' 삭제", key=f"catdel_{dim}_{cat}"):
                    del cats[cat]
                    store.set("persona_dims", dims)
                    st.rerun()

    if source == "manual":
        with st.expander("새 인구통계 차원 추가"):
            new_dim = st.text_input("차원 이름", placeholder="예: 소득대")
            if st.button("차원 추가") and new_dim.strip():
                dims[new_dim.strip()] = {"구분1": 50.0, "구분2": 50.0}
                store.set("persona_dims", dims)
                st.rerun()

    if source == "nemotron":
        valid = _render_nemotron_quota_ui()
    elif source == "youth":
        valid = _render_youth_quota_ui()

    # C3 교차쿼터 표시 (워커 D, 표시 전용).
    # 청소년 모드(#16)는 정치 축을 부여하지 않으므로 관심도×성향 표를 쓰지 않는다.
    if source != "youth":
        _render_cross_quota_table()

    st.subheader("고정밀 모드 (인터뷰 기반)")
    with st.container(border=True):
        st.markdown(
            '<div style="font-size:0.95rem; line-height:1.65; color:#334155;">'
            "스탠포드 Generative Agents 연구에서 정규화 정확도 83%로 가장 높았던 방식입니다. "
            "1인당 약 2시간의 인터뷰 트랜스크립트가 필요합니다. "
            "트랜스크립트를 업로드하면 생성 단계에서 고정밀 모드를 켤 수 있습니다.</div>",
            unsafe_allow_html=True,
        )
        if store.get("persona_source") == "nemotron":
            st.info(
                "Nemotron 출처와는 함께 쓸 수 없습니다 — 고정밀 모드는 인터뷰 기반 "
                "조건을 쓰기 때문에, Nemotron 선택 시 생성 단계에서 고정밀 모드가 "
                "자동으로 꺼집니다."
            )
        elif store.get("persona_source") == "youth":
            st.info(
                "청소년 모드는 구조화 축 프로필만 쓰므로 고정밀 모드(인터뷰 "
                "기반)와 함께 쓸 수 없습니다 — 생성 단계에서 자동으로 꺼집니다."
            )
        files = st.file_uploader(
            "인터뷰 트랜스크립트 업로드 (.txt, .md)",
            type=["txt", "md"],
            accept_multiple_files=True,
            key="transcript_uploader",
        )
        if files:
            loaded = []
            for f in files:
                try:
                    text = f.read().decode("utf-8", errors="replace")
                except Exception:
                    text = ""
                loaded.append({"name": f.name, "text": text})
            store.set("transcripts", loaded)
            st.success(f"{len(loaded)}건 로드됨")
        elif store.get("transcripts"):
            st.info(f"{len(store.get('transcripts'))}건 로드됨")

    st.divider()
    c1, c2 = st.columns(2)
    with c1:
        st.button("← 이전: 설문 설계", on_click=lambda: goto(1))
    with c2:
        st.button("다음: 실측 응답 학습(선택) →", type="primary", disabled=not valid, on_click=lambda: goto(3))


# ----------------------------------------------------------------------------
# Step 3: 실측 응답 학습(선택)
# ----------------------------------------------------------------------------
def step3():



    with st.expander("방법론 안내", expanded=True):
        st.markdown(METHODOLOGY_NOTE.replace("\n", "  \n"))

    uploaded = st.file_uploader("실제 응답 엑셀 업로드 (.xlsx)", type=["xlsx"])
    c1, c2 = st.columns(2)
    with c1:
        if st.button("샘플 데이터로 체험"):
            df = pd.read_excel(SAMPLE_XLSX_PATH)
            store.set("learned",
                      learn_service.learn_distributions(df, store.get("questions")))
            store.set("learned_file", "sample_real_data.xlsx (샘플)")
            st.rerun()
    with c2:
        if st.button("분포 학습 초기화"):
            store.set("learned", None)
            store.set("learned_file", None)
            st.rerun()

    if uploaded is not None:
        try:
            df = pd.read_excel(uploaded)
        except Exception as e:
            st.error(f"엑셀 읽기 실패: {e}")
            df = None
        if df is not None:
            with st.spinner("분포 학습 중..."):
                learned = learn_service.learn_distributions(df, store.get("questions"))
            store.set("learned", learned)
            store.set("learned_file", uploaded.name)
            st.success(f"{len(learned)}개 문항 매칭됨")

    learned = store.get("learned")
    if learned:
        st.subheader(f"학습된 분포 ({store.get('learned_file')})")
        for q in store.get("questions"):
            info = learned.get(q["id"])
            with st.container(border=True):
                if not info:
                    st.write(f"{_escape_markdown_label(q_service.question_summary(q))} — 매칭된 컬럼 없음")
                    continue
                st.write(f"**{_escape_markdown_label(q_service.question_summary(q))}**  ·  n={info['n']}")
                if info["dist"]:
                    ddf = pd.DataFrame(
                        {"보기": list(info["dist"].keys()), "비율": list(info["dist"].values())}
                    )
                    fig = px.bar(ddf, x="보기", y="비율", text_auto=".1%")
                    fig.update_layout(height=280, margin=dict(t=10, b=10))
                    st.plotly_chart(fig, use_container_width=True)
                else:
                    st.caption("주관식 문항 — 분포 학습 대상 아님")
    else:
        st.info("학습된 분포가 없습니다. 생성 단계에서는 페르소나 + LLM 분포 추정 방식으로 생성합니다.")

    st.divider()
    c1, c2 = st.columns(2)
    with c1:
        st.button("← 이전: 응답자 구성", on_click=lambda: goto(2))
    with c2:
        st.button("다음: 가상 응답 생성 →", type="primary", on_click=lambda: goto(4))


# ----------------------------------------------------------------------------
# Step 4: 가상 응답 생성
# ----------------------------------------------------------------------------
def step4():



    with st.container(border=True, key="ai_settings_card"):
        st.subheader("AI 선택")
        provider = st.radio(
            "사용할 AI",
            options=list(PROVIDER_REGISTRY.keys()),
            format_func=lambda k: get_provider(k).label,
            horizontal=True,
            key="provider",
        )
        ok, msg = auth_status(provider)
        if ok:
            st.success(msg)
        else:
            st.error(msg)

        # 모델 선택 (옵션)
        prov = get_provider(provider)
        model_options = prov.models or [
            {"id": prov.default_model, "label": prov.default_model,
             "description": "", "source": ""}
        ]
        model_ids = [m["id"] for m in model_options]
        # 기본값 인덱스
        try:
            default_idx = model_ids.index(prov.default_model)
        except ValueError:
            default_idx = 0
        selected_model_id = st.selectbox(
            "모델 선택",
            options=model_ids,
            format_func=lambda mid: next(
                (m["label"] for m in model_options if m["id"] == mid), mid),
            index=default_idx,
            key=f"model_select_{provider}",
        )
        # 선택된 모델의 설명·출처 표시
        selected_info = next(
            (m for m in model_options if m["id"] == selected_model_id), {})
        if selected_info.get("description"):
            st.info(f"📝 {selected_info['description']}")
        if selected_info.get("source"):
            st.caption(f"출처: {selected_info['source']}")
        # 직접 입력 (목록에 없는 모델용)
        with st.expander("모델 직접 입력", expanded=False):
            st.text_input(
                "모델 ID 직접 입력 (비워두면 위 선택 사용)",
                placeholder=prov.default_model,
                key="model_override",
            )

    with st.container(border=True):
        st.subheader("생성 방식")
        has_learned = bool(store.get("learned"))
        st.write(
            "- 학습된 분포가 있는 선택형 문항: 경험분포에서 직접 샘플링 (API 호출 없음)"
            if has_learned
            else "- 선택형 문항: Prolific 연구팀(Gordon et al., 2026) 방식 — LLM이 페르소나별 보기별 선택 확률분포를 추정하면 샘플링 (분포 오차 35~48% 감소 보고)"
        )
        st.write("- 주관식 문항: LLM 배치 생성")
        source_label = PERSONA_SOURCES.get(
            store.get("persona_source") or "nemotron", "")
        st.write(f"- 페르소나 출처: {source_label}")
        n_trans = len(store.get("transcripts"))
        nemotron_on = store.get("persona_source") == "nemotron"
        youth_on = store.get("persona_source") == "youth"
        use_precision = st.checkbox(
            "고정밀 모드 (인터뷰 기반)",
            value=(store.get("use_precision") and n_trans > 0
                   and not nemotron_on and not youth_on),
            disabled=n_trans == 0 or nemotron_on or youth_on,
            help="스탠포드 Generative Agents 연구: 정규화 정확도 83%. 트랜스크립트 업로드 시 활성화.",
        )
        store.set("use_precision", use_precision and n_trans > 0
                  and not nemotron_on and not youth_on)
        if nemotron_on:
            st.caption("Nemotron 출처와는 함께 쓸 수 없습니다 (인터뷰 기반 고정밀 모드와 중복됩니다).")
        elif youth_on:
            st.caption("청소년 모드는 구조화 축 프로필만 쓰므로 고정밀 모드(인터뷰 기반)와 함께 쓸 수 없습니다.")
        elif n_trans == 0:
            st.caption("인터뷰 트랜스크립트를 업로드하면 활성화됩니다 (2단계에서 업로드).")

    # 청소년 모드(#16): 생성에 쓸 축과 응답자 모드를 여기서 확정한다.
    # 단일 진실 원천은 persona_source이고 respondent_mode는 파생값이다.
    _persona_source, _respondent_mode, _run_persona_dims = _generation_inputs()
    if _respondent_mode == "youth":
        st.info(
            "청소년 모드로 생성합니다 — 정치 축·유보 상한·앵커 조건부 추출 "
            "없이 구조화 프로필만 씁니다. 내부 검증 전용입니다."
        )
    # 거시·주택시장 맥락 (13차) — 주거·자산 키워드가 2개 이상인 문항에서만
    # 분포추출 프롬프트 앞에 사실 블록이 붙는다. 조사 기준월을 비우면 이번 달
    # 기준 최신 스냅샷을 쓴다(과거 조사를 재현할 때는 그 조사 월을 적는다).
    _macro_enabled, _macro_month = True, None
    if _respondent_mode != "youth":
        with st.container(border=True):
            st.markdown("**거시·주택시장 지표 참고**")
            _macro_on = st.checkbox(
                "주거·자산 문항에 공표 지표(기준금리·주택매매·전세)를 참고합니다",
                value=bool(store.get("macro_enabled") is not False),
                key="macro_enabled_cb",
            )
            _macro_month_raw = st.text_input(
                "조사 기준월 (YYYY-MM, 비우면 이번 달)",
                value=str(store.get("macro_survey_month") or ""),
                key="macro_month_input",
            )
            _macro_month = (_macro_month_raw or "").strip() or None
            store.set("macro_enabled", bool(_macro_on))
            store.set("macro_survey_month", _macro_month)
            _macro_enabled = bool(_macro_on)
            _macro_preview = build_macro_context(
                store.get("questions"),
                survey_month=_macro_month,
                enabled=_macro_enabled,
            )
            st.caption(summarize_macro_context(_macro_preview))

    # 청소년 프롬프트 변형 (#32·#62): 라이브 A/B는 ?ypv=off|A|B|C|SA|S 쿼리
    # 파라미터로 조를 고른다. 파라미터가 없으면 청소년 모드는 SA(v8 2단계),
    # 성인 모드는 off다.
    _youth_variant, _variant_warning, _variant_is_default = (
        resolve_youth_prompt_variant(_respondent_mode))
    if _variant_warning:
        st.warning(_variant_warning)
    if _youth_variant != "off":
        if _variant_is_default:
            # 기본 경로는 확정된 표준으로 안내한다 (이슈 #95) — 조 이름(SA)과
            # 실험 라벨은 쿼리로 조를 고른 실행에서만 보인다.
            st.caption(
                f"청소년 표준 보정: {YOUTH_PROMPT_STANDARD_LABEL} — "
                "검증된 기본 경로로 생성합니다."
            )
        else:
            st.caption(
                "청소년 프롬프트 변형: "
                f"{_youth_variant} · {YOUTH_PROMPT_VARIANTS.get(_youth_variant, '')}"
                " (실험 — A/B 실행 전용)"
            )

    n = st.number_input(
        f"생성할 응답자 수 (최대 {MAX_RESPONDENTS}명)",
        min_value=1, max_value=MAX_RESPONDENTS,
        value=int(store.get("n") or 30), step=1,
    )
    # C3 워커 D: n을 세션 상태에 저장한다. PROJECT_STATE_KEYS에 "n"이
    # 있어 _save_current_project()가 저장·불러오기를 그대로 처리한다
    # (use_precision과 같은 기존 방식, 새 저장 메커니즘 없음).
    store.set("n", int(n))

    can_run = ok and len(store.get("questions")) > 0
    code_ok = is_code_verified()
    # 예상 소요 시간 (시간만 표시한다 — Phase 2 워커 A).
    _est_label, _est_tip = _estimate_generation_time(
        int(n), bool(store.get("use_precision")), get_provider(provider).label
    )
    st.info(f"예상 소요 시간 {_est_label}")
    st.caption(_est_tip)
    # 배치 재개 상태 (워커 D + 결함 1 워커 A): 중단된 생성 기록이 있으면 표시한다.
    # 체크포인트는 세션 상태가 아니라 durable 저장소(HybridProjectStore의
    # 체크포인트 전용 경로)에 남는다 — 새로고침 후에도 복원된다.
    # 세션의 gen_cache(LLM 캐시)는 세션 전용이지만, 이제 체크포인트가
    # 완료 배치의 응답 캐시를 함께 실으므로(이슈 #29) 세션이 끊겨
    # 재개해도 완료 배치를 LLM으로 다시 부르지 않는다. 캐시를 읽지
    # 못한 구 체크포인트만 cache_misses로 재호출이 기록된다.
    from core.services import (checkpoint_matches,
                               format_checkpoint_status)
    from config import DEFAULT_BATCH_SIZE
    _resume_cp = store.get("gen_checkpoint")
    if _resume_cp is None and store.get("project_id"):
        # 세션에 없으면 durable 저장소에서 복원한다 (새로고침 직후).
        # _load_project_to_store()가 이미 복원하는 것이 정상 경로지만,
        # 여기도 한 번 더 확인해 재개 UI가 뜨지 않는 경우를 없앤다.
        # 실패해도 생성 화면을 막지 않는다 (최선 노력).
        try:
            _durable = _project_store.load_checkpoint(
                store.get("project_id"))
            if isinstance(_durable, dict) and _durable.get("checkpoint"):
                _resume_cp = _durable["checkpoint"]
                store.set("gen_checkpoint", _resume_cp)
                store.set("gen_seed", _durable.get("gen_seed"))
        except Exception:
            pass
    _resume_ok = False
    if _resume_cp:
        _resume_fp = _checkpoint_fingerprint(
            store, int(n),
            provider=provider, model=current_model(),
            persona_dims=_run_persona_dims,
            respondent_mode=_respondent_mode,
            youth_variant=_youth_variant,
            macro_enabled=_macro_enabled,
            macro_survey_month=_macro_month)
        _resume_ok = checkpoint_matches(_resume_cp, _resume_fp)
        if _resume_ok:
            st.info("⏸️ " + format_checkpoint_status(_resume_cp))
        else:
            st.warning(
                "이전 생성 중단 기록이 현재 설정과 맞지 않아 이어서 진행할 "
                "수 없습니다. '처음부터 다시 생성'을 누르면 중단 기록을 "
                "버리고 새로 시작합니다.")
        if st.button("처음부터 다시 생성", disabled=not can_run):
            store.set("gen_checkpoint", None)
            store.set("gen_seed", None)
            # durable 체크포인트도 함께 버린다 (안 버리면 새로고침 후
            # 낡은 중단 기록이 다시 뜬다). 실패해도 버튼 동작은 계속된다.
            try:
                if store.get("project_id"):
                    _project_store.delete_checkpoint(
                        store.get("project_id"))
            except Exception:
                pass
            st.rerun()
    # 생성 버튼: 중단 기록이 있으면 무엇을 하는지 버튼에 그대로 말한다
    # (이어서 = 완료 배치는 LLM 호출 없이 재현하고 남은 배치만 생성).
    _run_label = "생성 시작"
    if _resume_ok and isinstance(_resume_cp, dict):
        try:
            _done_b = int(_resume_cp.get("completed_batches") or 0)
        except (TypeError, ValueError):
            _done_b = 0
        _total_b = ((int(n) + DEFAULT_BATCH_SIZE - 1) // DEFAULT_BATCH_SIZE
                    if int(n) > 0 else 0)
        if _total_b and _done_b >= _total_b:
            _run_label = "저장만 다시 시도 (완료된 결과)"
            st.caption(
                f"{_done_b}/{_total_b}배치가 이미 완료됐습니다. 다시 생성하지 "
                "않고 같은 결과를 프로젝트에 저장합니다.")
        else:
            _run_label = f"이어서 생성 ({_done_b}/{_total_b}배치 완료)"
    if st.button(_run_label, type="primary", disabled=not can_run):
        if not code_ok:
            st.error("🔒 액세스 코드를 입력해야 생성을 시작할 수 있습니다. (좌측 사이드바에서 입력)")
        elif not ok:
            st.error("AI 인증이 필요합니다.")
        else:
            progress = st.progress(0.0, text="생성 중...")
            # 배치 재개 (워커 D): 중단 기록이 현재 조건과 맞으면 같은 seed로
            # 이어서 진행하고, 아니면 새 seed로 처음부터 생성한다.
            if _resume_ok:
                _seed = store.get("gen_seed")
            else:
                import random as _random
                _seed = _random.randint(0, 2**31 - 1)
                store.set("gen_seed", _seed)
            # 결함 1 (워커 A): 배치 완료 콜백은 세션뿐 아니라 durable
            # 저장소에도 체크포인트를 남긴다. durable 저장이 실패해도
            # 생성 자체는 멈추지 않는다 (세션 체크포인트는 유지됨).
            # 저장 경로가 통째로 프로젝트 상태를 쓰는 save_project()가
            # 아니라 체크포인트 전용 가벼운 경로라 배치당 1회 쓰기가
            # 429를 유발하지 않는다.
            def _save_checkpoint_durable(cp):
                store.set("gen_checkpoint", cp)
                try:
                    _pid = store.get("project_id")
                    if _pid:
                        _project_store.save_checkpoint(
                            _pid, cp, gen_seed=_seed)
                except Exception:
                    pass

            # M-2: 새 실행 시작 시 이전 실행의 체크포인트 스냅샷을 비운다.
            # gen_service는 모듈 레벨 싱글턴이라 last_checkpoint이 성공한
            # 이전 실행의 최종 스냅샷을 계속 들고 있다. 새 실행이 배치 0
            # 완료 전에 실패하면 예외 핸들러가 그 낡은 스냅샷을 세션에
            # 저장해 "이어서 진행" 표시를 오해하게 만든다. 재개 경로는
            # 세션의 gen_checkpoint(_resume_cp)를 쓰므로 이 초기화는
            # 재개 동작에 영향을 주지 않는다.
            gen_service.last_checkpoint = None
            try:
                df = gen_service.generate_responses(
                    questions=store.get("questions"),
                    persona_dims=_run_persona_dims,
                    n=int(n),
                    provider_id=provider,
                    model=current_model(),
                    learned=store.get("learned"),
                    progress_cb=lambda f: progress.progress(f, text=f"생성 중... {int(f * 100)}%"),
                    cache=store.get("gen_cache"),
                    transcripts=store.get("transcripts") if store.get("use_precision") else None,
                    use_precision=store.get("use_precision"),
                    persona_source=store.get("persona_source") or "nemotron",
                    respondent_mode=_respondent_mode,
                    youth_prompt_variant=_youth_variant,
                    nemotron_quotas=store.get("nemotron_quotas"),
                    nemotron_count_quotas=(store.get("nemotron_count_quotas")
                                           if store.get("nemotron_quota_mode") == "count"
                                           else None),
                    nemotron_region_level=store.get("nemotron_region_level") or "region",
                    nemotron_facets=store.get("nemotron_facets"),
                    seed=_seed,
                    checkpoint=_resume_cp if _resume_ok else None,
                    checkpoint_cb=_save_checkpoint_durable,
                    macro_enabled=_macro_enabled,
                    macro_survey_month=_macro_month,
                )
                store.set("results_df", df)
                prov = get_provider(provider)
                used_model = prov.last_used_model or current_model()
                auto_switched = model_switched(current_model(), used_model)
                gen_meta = {
                    "생성일시": _fmt_kst_now() + " KST",
                    "AI": prov.label,
                    "모델": used_model,
                    "응답자 수": int(n),
                    "분포 학습": "사용" if has_learned else "미사용",
                    "고정밀 모드": "사용" if store.get("use_precision") else "미사용",
                }
                if gen_service.last_gen_meta:
                    gen_meta.update(gen_service.last_gen_meta)
                store.set("gen_meta", gen_meta)
                # 워커 C: 추정 계측·실행 로그를 프로젝트 상태로 저장
                # (step5 diagnose estimated 배선 + 재로드 후에도 유지).
                store.set("gen_estimation", gen_service.last_estimation)
                store.set("gen_execution", gen_service.last_execution)
                # 체크포인트는 **저장이 확인된 뒤에** 지운다. 예전에는
                # 생성이 끝나자마자 체크포인트를 지우고 나서 저장했기 때문에,
                # 저장이 실패하거나 세션이 그 순간 끊기면 방금 만든 결과를
                # 되살릴 방법이 없었다(2026-12-05 서울대공원 60명).
                if (gen_service.last_resume_info
                        and gen_service.last_resume_info.get("resumed_batches")):
                    _ri = gen_service.last_resume_info
                    _resume_msg = (
                        "이어서 진행 완료: "
                        f"{_ri['resumed_batches']}배치 완료 상태에서 재개했습니다.")
                    if not _ri.get("cache_covered"):
                        _resume_msg += (
                            f" (캐시 미커버 {_ri.get('cache_misses', 0)}건 "
                            "LLM 재호출)")
                    st.info(_resume_msg)
                progress.progress(1.0, text="완료")
                # 생성 완료 후 프로젝트 자동 저장 — 저장 결과를 본다.
                _save_status = _save_current_project()
                if _save_status == "ok":
                    st.success(f"{len(df)}건 생성 완료 · 저장 확인됨")
                    # 저장이 확인된 뒤에만 체크포인트·seed를 지운다.
                    store.set("gen_checkpoint", None)
                    store.set("gen_seed", None)
                    try:
                        if store.get("project_id"):
                            _project_store.delete_checkpoint(
                                store.get("project_id"))
                    except Exception:
                        pass
                else:
                    # 저장이 확인되지 않았다 — 완료된 배치를 체크포인트에
                    # 그대로 남겨, '생성 시작'을 다시 누르면 LLM 호출 없이
                    # 같은 결과를 다시 만들어 저장만 재시도할 수 있게 한다.
                    st.warning(
                        "생성은 끝났지만 결과가 저장되지 않았습니다 "
                        f"(저장 상태: {_save_status}). 완료된 {len(df)}건은 "
                        "중단 기록에 보관되어 있습니다 — '생성 시작'을 다시 "
                        "누르면 새로 만들지 않고 저장만 다시 시도합니다.")
                _reason = (gen_service.last_execution or {}).get("fallback_reason") or {}
                if auto_switched:
                    st.warning(format_fallback_warning(current_model(), used_model, _reason))
            except Exception as e:
                st.error(f"생성 실패: {e}")
                # C3 워커 D (과제 5): 체크포인트 버전 불일치 ValueError의
                # 1차 안내는 4단계 표시부(_resume_ok=False → 경고 +
                # '처음부터 다시 생성' 버튼)가 이미 담당한다. 생성 호출
                # 안에서 버전 불일치가 터진 경우에도 같은 안내를 보여준다.
                if "버전 불일치" in str(e):
                    st.warning(
                        "저장된 생성 중단 기록이 현재 앱 버전과 맞지 않습니다. "
                        "'처음부터 다시 생성'을 눌러 중단 기록을 버리고 "
                        "새로 시작하세요.")
                if gen_service.last_checkpoint:
                    store.set("gen_checkpoint", gen_service.last_checkpoint)
                    # 중단 시점 체크포인트를 durable 저장소에도 남긴다
                    # (배치 콜백이 이미 저장했겠지만, 콜백이 닿지 않은
                    # 경우의 보험 — 실패해도 화면 표시는 계속된다).
                    try:
                        _pid = store.get("project_id")
                        if _pid:
                            _project_store.save_checkpoint(
                                _pid, gen_service.last_checkpoint,
                                gen_seed=_seed)
                    except Exception:
                        pass
                    st.info("⏸️ "
                            + format_checkpoint_status(
                                gen_service.last_checkpoint))

    st.divider()
    c1, c2 = st.columns(2)
    with c1:
        st.button("← 이전: 실측 응답 학습(선택)", on_click=lambda: goto(3))
    with c2:
        st.button(
            "다음: 결과 확인 →",
            type="primary",
            disabled=store.get("results_df") is None,
            on_click=lambda: goto(5),
        )


# ----------------------------------------------------------------------------
# Step 5: 결과·진단
# ----------------------------------------------------------------------------
def _render_results_kpi(df, findings, questions) -> None:
    """5단계 최상단 핵심 지표 카드 행 (Phase 2 워커 A).

    이미 화면에 있는 데이터(df·findings·questions)에서만 계산한다.
    새 데이터 소스를 만들지 않는다.
    """
    from core.diagnostics import _is_missing_answer as _diag_is_missing

    n_total = len(df)
    n_warnings = len(findings or [])
    open_qs = [q for q in (questions or [])
               if q.get("type") in ("open", "text") and q.get("id") in df.columns]
    lengths: list[int] = []
    for q in open_qs:
        series = df[q["id"]].astype(str)
        answered = series[~series.map(_diag_is_missing)]
        lengths.extend(len(v) for v in answered)
    avg_len = (sum(lengths) / len(lengths)) if lengths else None
    # R-1 수정 (코디네이터, 리뷰 지적 반영): 유효 응답률 분모를 문항 컬럼으로 한정.
    # df에는 프로필_성별 등 프로필 컬럼이 들어 있어 df.size를 쓰면 프로필 셀까지
    # 유효율에 들어가 diagnose()(문항 컬럼만 순회)와 정의가 어긋난다.
    # questions의 id가 df.columns에 있는 문항 컬럼만 세어 문항 기준 유효율로 맞춘다.
    qcols = [q.get("id") for q in (questions or [])
             if q.get("id") in df.columns]
    total_cells = int(len(df) * len(qcols)) if qcols else 0
    missing_cells = 0
    for col in qcols:
        missing_cells += int(df[col].astype(str).map(_diag_is_missing).sum())
    valid_rate = ((total_cells - missing_cells) / total_cells * 100.0) if total_cells else None

    st.caption(SYNTH_LABEL + " 아래 지표는 합성 응답 데이터에서 계산한 값입니다.")
    k1, k2, k3, k4 = st.columns(4)
    with k1:
        st.metric("총 응답 수", f"{n_total}건")
    with k2:
        st.metric("진단 경고 건수", f"{n_warnings}건")
    with k3:
        st.metric("평균 응답 길이", f"{avg_len:.1f}자" if avg_len is not None else "—")
    with k4:
        st.metric("유효 응답률", f"{valid_rate:.1f}%" if valid_rate is not None else "—")
    st.caption(
        "평균 응답 길이: 주관식 응답의 평균 문자 수(무응답 제외). "
        "유효 응답률: 문항 응답 셀 중 무응답이 아닌 셀의 비율(프로필 컬럼 제외). "
        "진단 경고 건수: 파일럿 진단 리포트가 보고한 finding 수(심각도 참고 포함)."
    )


# ----------------------------------------------------------------------------
# PPI 하이브리드 보정 (2단계 UI — core/ppi_calibration.py 배선)
#
# 무엇을 하는 화면인가: 합성 분포만으로 보고서를 내던 흐름에 소표본 인간
# 파일럿(50~200명) 분포를 문항 하나씩 붙여 (1) 보기별 보정항·보정 후 추정치·
# 95% CI·유효 표본을 표로 내고, (2) 파일럿을 붙이기 전에 문항별 LLM 취약도와
# 배분 권고를 보여 주고, (3) 전체 마진 보정과 교차 분석의 적용선을 분리해
# 경고한다. 계산은 모두 core/ppi_calibration.py의 순수 함수가 하고, 이
# 파일은 입력을 모아 넘기고 결과를 그리는 역할만 한다.
#
# 보고서 생성 구역(core/services.py)은 다른 작업이 만지는 중이라 건드리지
# 않는다. 결과 표·문단은 화면에서만 쓰고 보고서 연결은 그 작업 뒤에 한다.
# ----------------------------------------------------------------------------
PPI_SECTION_TITLE = "PPI 하이브리드 보정 (인간 파일럿 대조)"
# PPI가 다루는 분포는 '응답자 1명이 한 보기를 고르는' 단일 응답 분포다.
# 다중선택(multi)은 1인 다응답이라 보기 비율의 합이 1이 되지 않아 뺀다.
PPI_DISTRIBUTION_TYPES = ("single", "likert")
PPI_LEVEL_LABELS = {"ok": "적용 가능", "caution": "주의",
                    "blocked": "적용 불가", "unknown": "미판정"}
PPI_LEVEL_ICONS = {"ok": "✅", "caution": "⚠️",
                   "blocked": "⛔", "unknown": "❔"}


def _ppi_question_options(question: dict) -> list[str]:
    """선택형 문항의 보기 목록(표시용). 보기를 얻지 못하면 빈 목록."""
    try:
        qtype = get_question_type(str(question.get("type") or "single"))
    except Exception:
        return []
    if not getattr(qtype, "is_choice", False):
        return []
    try:
        return [str(opt) for opt in qtype.options_for(question)]
    except Exception:
        raw = question.get("options")
        return [str(opt) for opt in raw] if isinstance(raw, (list, tuple)) else []


def _ppi_synthetic_distribution(df, qid: str) -> dict[str, int]:
    """결과 DataFrame의 한 문항 응답 → 합성 분포({보기: 건수}).

    무응답(빈 값·결측 표기)은 뺀다 — 합성 분포의 분모는 실제로 답한
    응답자 수여야 파일럿 분포와 같은 축에서 비교된다.
    """
    from core.diagnostics import _is_missing_answer as _diag_is_missing

    series = df[qid].astype(str)
    answered = series[~series.map(_diag_is_missing)]
    counts = answered.value_counts()
    return {str(label): int(count) for label, count in counts.items()
            if int(count) > 0}


def _ppi_eligible_questions(questions, df) -> list[dict]:
    """PPI 보정에 쓸 수 있는 문항 — 단일선택·척도이고 결과에 응답이 있는 문항.

    다중선택·주관식은 1인 1보기 분포가 아니라 제외하고, 응답이 전부
    무응답인 문항도 분포를 만들 수 없어 뺀다.
    """
    out: list[dict] = []
    for question in questions or []:
        if not isinstance(question, dict):
            continue
        qid = str(question.get("id") or "")
        if not qid or qid not in df.columns:
            continue
        if str(question.get("type") or "") not in PPI_DISTRIBUTION_TYPES:
            continue
        if not _ppi_synthetic_distribution(df, qid):
            continue
        out.append(question)
    return out


def _ppi_cell_sizes(df, question: dict) -> dict | None:
    """교차표 셀 크기 — 인구특성 축 × 보기 건수 (적용선 판정 입력).

    보고서 교차분석과 같은 축(연령대·성별·지역)을 쓴다. 0건 셀도 넣는다 —
    0건 셀은 '보고할 수 없는 셀'이라 판정에서 빠지면 안 된다.
    """
    from core.diagnostics import _is_missing_answer as _diag_is_missing
    from core.services import crosstab_dimensions

    qid = str(question.get("id") or "")
    if qid not in df.columns:
        return None
    series = df[qid].astype(str)
    answered = series[~series.map(_diag_is_missing)]
    options = _ppi_question_options(question)
    for label in answered.unique():
        if str(label) not in options:
            options.append(str(label))
    if not options:
        return None
    cells: dict[str, dict[str, dict[str, int]]] = {}
    for dim in crosstab_dimensions(df):
        groups: dict[str, dict[str, int]] = {}
        for group, sub in df.groupby(dim, dropna=False):
            label = "(미상)" if pd.isna(group) else str(group)
            values = series.loc[sub.index]
            groups[label] = {opt: int((values == opt).sum()) for opt in options}
        if groups:
            cells[dim] = groups
    return cells or None


def _ppi_estimate_for_question(question: dict, synthetic, pilot_source, *,
                               n_human: float | None = None,
                               lam: float = 1.0,
                               drop_labels=(),
                               cell_sizes: dict | None = None,
                               ci_level: float = 0.95) -> dict:
    """파일럿 분포 입력 1건 → 보정 추정·표·적용선 판정 묶음 (순수 함수).

    화면(Streamlit)을 모르는 순수 함수라 테스트가 그대로 부를 수 있다.
    입력 해석 실패는 core가 `ValueError`로 알리므로 호출부가 화면에 옮긴다.
    """
    qid = str(question.get("id") or "")
    human = parse_distribution(pilot_source, n=n_human,
                               drop_labels=list(drop_labels),
                               label=f"{qid} 인간 파일럿")
    estimate = ppi_estimate(human, synthetic, lam=lam,
                            drop_labels=list(drop_labels),
                            ci_level=ci_level, question_id=qid)
    scope = assess_application_scope(estimate, cell_sizes=cell_sizes)
    return {"question_id": qid, "estimate": estimate,
            "table": estimate_table(estimate), "scope": scope}


def _ppi_result_key(project_id, qid: str, synthetic) -> str:
    """보정 결과 캐시 키 — 프로젝트·문항·합성 분포 지문.

    문항 id만으로 캐시하면 프로젝트를 옮겨도(Q1 등 id가 겹친다) 옛 보정
    결과가 그대로 보인다. 숫자를 다루는 화면에서 조용한 오표시는 오판이
    되므로, 프로젝트 id와 합성 분포 지문을 함께 키로 쓴다. 같은
    프로젝트라도 결과를 다시 생성해 합성 분포가 바뀌면 지문이 달라져
    옛 결과가 자동으로 무효가 된다.
    """
    payload = json.dumps(synthetic or {}, sort_keys=True, ensure_ascii=False)
    digest = hashlib.md5(payload.encode("utf-8")).hexdigest()[:8]
    return f"{project_id or '-'}|{qid}|{digest}"


def _ppi_report_payloads(questions, df, project_id=None, stored=None):
    """5단계에서 계산한 PPI 보정 결과 중 이 프로젝트·이 합성 분포의 것만.

    결과 보고서에 넘길 묶음이다. 캐시 키가 프로젝트·문항·합성 분포 지문이라
    다른 프로젝트나 다시 생성한 결과의 옛 수치가 보고서에 섞이지 않는다.
    계산된 것이 없으면 None — 보고서는 PPI 부록 없이 종전과 같이 나온다.
    """
    if stored is None:
        stored = st.session_state.get("ppi_results") or {}
    if not stored or df is None:
        return None
    payloads = []
    for question in _ppi_eligible_questions(questions, df):
        qid = str(question.get("id") or "")
        synthetic = _ppi_synthetic_distribution(df, qid)
        payload = stored.get(_ppi_result_key(project_id, qid, synthetic))
        if not payload:
            continue
        item = dict(payload)
        item["question"] = question
        item["synthetic_n"] = sum(synthetic.values())
        payloads.append(item)
    return payloads or None


def _ppi_jsonable(value):
    """PPI 보정 결과를 저장 가능한 순수 JSON 값으로 바꾼다.

    `ppi_estimate`는 유효 표본(`n_eff`)이 무한대인 경우가 있다. `json.dumps`는
    `Infinity`를 쓰지만 그 값을 시트 문자열로 넣었다가 다른 도구가 읽으면 깨지기
    쉽다. 무한대·NaN은 None으로 바꿔 둔다 — 화면은 None을 "—"로 그린다.
    """
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(k): _ppi_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_ppi_jsonable(v) for v in value]
    return value


def _persist_ppi_results() -> tuple[bool, str]:
    """5단계 PPI 보정 결과를 프로젝트에 영구 저장한다.

    결과가 `st.session_state`에만 있으면 새로고침·재접속·프로젝트 재선택 뒤
    5단계 표와 결과 보고서 [부록]이 사라진다. 계산 직후 프로젝트 저장 경로로
    한 번 쏯아 두면, 다음 세션이 프로젝트를 열 때 자동 복원된다.

    Returns:
        (저장됨, 안내 문구). 저장하지 못해도 예외를 던지지 않는다 — 화면은
        계산 결과를 그대로 보여 주고 안내만 남긴다.
    """
    if not store.get("project_id"):
        return False, ("프로젝트에 연결되지 않아 이번 세션에만 남습니다. "
                       "프로젝트를 저장한 뒤 다시 계산해 주세요.")
    try:
        _autosave_current_project()
    except Exception:      # 저장 실패로 계산 결과를 잃지 않는다
        pass
    try:
        if _is_current_state_saved():
            return True, ("보정 결과를 프로젝트에 저장했습니다 — 새 세션에서도 "
                          "그대로 복원됩니다.")
    except Exception:
        pass
    return False, ("보정 결과를 프로젝트에 저장하지 못했습니다 — 위 '저장' "
                   "버튼으로 다시 저장해 주세요(이번 세션에는 남아 있습니다).")


def _render_ppi_calibration(questions, df, project_id=None):
    """5단계 — PPI 하이브리드 보정 섹션.

    (1) 문항별 취약도·파일럿 배분 → (2) 문항 하나를 골라 인간 파일럿 분포를
    붙여 보정 → (3) 적용선 판정(전체 마진 vs 교차 분석) 순서로 보여 준다.
    """
    st.subheader(PPI_SECTION_TITLE)
    st.caption(
        SYNTH_LABEL + " 합성 분포와 소표본 인간 파일럿 분포를 대조해 보기별 "
        "보정항을 차감한 추정치를 냅니다. 짝지어진 예측(같은 응답자에게 모델도 "
        "돌린 자료)이 없으면 정확도(편향 제거)만 보정되고, 구간의 정밀도"
        "(유효 표본)는 파일럿 표본 수를 넘지 않습니다."
    )
    eligible = _ppi_eligible_questions(questions, df)
    if not eligible:
        st.info(
            "PPI 보정에 쓸 수 있는 문항이 없습니다. 단일선택·척도 문항으로 "
            "가상 응답을 생성한 뒤 다시 보세요(다중선택·주관식은 1인 1보기 "
            "분포가 아니라 대상에서 뺍니다)."
        )
        return
    synthetic_by_qid = {str(q["id"]): _ppi_synthetic_distribution(df, str(q["id"]))
                        for q in eligible}

    # ① 취약도 진단 · 파일럿 배분 ---------------------------------------
    with st.expander("① 문항별 LLM 취약도 진단 · 파일럿 배분 권고"):
        st.caption(
            "파일럿을 붙이기 전에 문항 구조만으로 LLM이 약할 문항을 점수화하고, "
            "취약한 문항에 인간 표본을 더 배분합니다. 기준값은 벤치마크 수치가 "
            "아니라 구조적 가정에서 정한 시작값입니다."
        )
        total_n = st.number_input(
            "배분할 전체 파일럿 표본 수(명)", min_value=10, max_value=2000,
            value=100, step=10, key="ppi_pilot_total_n",
            help="설문 전체에 쓸 인간 파일럿 총원. 문항당 10~60명 범위로 나눕니다.",
        )
        try:
            plan = pilot_allocation(eligible, distributions=synthetic_by_qid,
                                    total_n=int(total_n))
        except ValueError as exc:
            st.error(f"배분 계산 실패: {exc}")
            plan = None
        if plan:
            rows = []
            for question in eligible:
                _qid = str(question["id"])
                diag = score_question_vulnerability(
                    question, synthetic_by_qid.get(_qid))
                summary_line = format_vulnerability_summary(diag)
                top = (summary_line.split(" — ", 1)[1]
                       if " — " in summary_line else "")
                rows.append({
                    "문항": f"{_qid}. {question.get('text', '')}",
                    "취약도(0~100)": round(float(diag.get("score", 0.0)), 1),
                    "등급": diag.get("level", ""),
                    "배분(명)": int((plan.get("allocation") or {}).get(_qid, 0)),
                    "주된 신호": top,
                })
            rows.sort(key=lambda r: r["취약도(0~100)"], reverse=True)
            st.dataframe(pd.DataFrame(rows), use_container_width=True,
                         hide_index=True)
            st.caption(
                f"배분 합계 {plan.get('allocated_n')}명 / 요청 {plan.get('total_n')}명 "
                "· 취약도가 높을수록 많이 배분하고, 문항마다 최소 인원을 보장합니다."
            )
            for note in plan.get("notes") or []:
                st.caption("· " + str(note))

    # ② 인간 파일럿 분포 입력 → 보정 계산 --------------------------------
    st.markdown("**② 인간 파일럿 분포로 보정 계산**")
    labels = {f"{q['id']}. {q.get('text', '')}": str(q["id"]) for q in eligible}
    # 새 세션에서는 저장된 결과가 있는 문항을 먼저 보여 준다 — 복원된 보정
    # 결과가 Q1 기본 선택 뒤에 가려져 "사라졌다"로 보이지 않게 한다.
    _default_idx = 0
    if not st.session_state.get("ppi_question_select"):
        _stored = st.session_state.get("ppi_results") or {}
        for _i, (_label, _label_qid) in enumerate(labels.items()):
            if _ppi_result_key(project_id, _label_qid,
                               synthetic_by_qid.get(_label_qid) or {}) in _stored:
                _default_idx = _i
                break
    selected_label = st.selectbox("보정할 문항", list(labels),
                                  index=_default_idx,
                                  key="ppi_question_select")
    qid = labels[selected_label]
    question = next(q for q in eligible if str(q["id"]) == qid)
    st.caption(
        "형식: `보기,건수` 또는 `보기,비율(%)` — 머리글이 있어도 없어도 됩니다. "
        "엑셀 표를 그대로 붙여넣어도 됩니다(탭 구분)."
    )
    method = st.radio("인간 파일럿 분포 입력 방식",
                      ["CSV·표 붙여넣기", "파일 업로드"],
                      horizontal=True, key="ppi_input_method")
    with st.form("ppi_calibration_form"):
        pasted = ""
        uploaded = None
        if method == "CSV·표 붙여넣기":
            pasted = st.text_area(
                "파일럿 분포", height=160, key="ppi_pilot_text",
                placeholder="보기,건수\n잘하고 있다,12\n잘못하고 있다,30\n모름,8",
            )
        else:
            uploaded = st.file_uploader(
                "파일럿 분포 파일 (.csv, .tsv, .txt)",
                type=["csv", "tsv", "txt"], key="ppi_pilot_file",
            )
        col_n, col_lam = st.columns(2)
        with col_n:
            n_human = st.number_input(
                "파일럿 표본 수 (비율 % 입력일 때만)", min_value=0,
                max_value=100000, value=0, step=10, key="ppi_n_human",
                help="건수로 입력하면 비워 두세요(합계를 씁니다).",
            )
        with col_lam:
            lam = st.slider(
                "보정 강도 λ", min_value=0.0, max_value=1.0, value=1.0,
                step=0.05, key="ppi_lambda",
                help="1.0=파일럿과의 차이를 그대로 차감, 0=합성 분포 유지.",
            )
        drop_raw = st.text_input(
            "분석에서 뺄 보기 (쉼표 구분)", value="", key="ppi_drop_labels",
            placeholder="예: 무응답, 모름",
        )
        submitted = st.form_submit_button("PPI 보정 계산", type="primary")

    if submitted:
        source = pasted
        source_name = "붙여넣은 표"
        if method != "CSV·표 붙여넣기":
            source = uploaded.read() if uploaded is not None else b""
            source_name = getattr(uploaded, "name", "업로드 파일")
        drop_labels = tuple(x.strip() for x in drop_raw.split(",") if x.strip())
        if not source:
            st.error("파일럿 분포를 붙여넣거나 파일을 올려 주세요.")
        else:
            try:
                payload = _ppi_estimate_for_question(
                    question, synthetic_by_qid[qid], source,
                    n_human=(float(n_human) if n_human else None),
                    lam=float(lam), drop_labels=drop_labels,
                    cell_sizes=_ppi_cell_sizes(df, question),
                )
            except ValueError as exc:
                st.error(f"보정 계산 실패: {exc}")
            else:
                # 계산 결과를 화면 상태에 넣고, 프로젝트 저장 경로에도 바로
                # 쏯는다 — 새 세션에서도 5단계 표와 보고서 [부록]이 복원된다.
                payload = _ppi_jsonable(payload)
                payload["source_name"] = source_name
                payload["label"] = selected_label
                _results = dict(st.session_state.get("ppi_results") or {})
                _results[_ppi_result_key(project_id, qid, synthetic_by_qid[qid])] = payload
                st.session_state["ppi_results"] = _results
                _saved, _saved_note = _persist_ppi_results()
                if _saved:
                    st.success(_saved_note)
                else:
                    st.warning(_saved_note)

    payload = (st.session_state.get("ppi_results") or {}).get(
        _ppi_result_key(project_id, qid, synthetic_by_qid[qid]))
    if not payload:
        st.caption("파일럿 분포를 넣고 'PPI 보정 계산'을 누르면 표가 나타납니다.")
        return

    estimate = payload.get("estimate") or {}
    summary = estimate.get("summary") or {}
    st.caption(f"입력: {payload.get('source_name', '')} · 문항 {payload.get('question_id')}")
    m1, m2, m3, m4 = st.columns(4)
    with m1:
        st.metric("평균 오차(보정항)", f"{summary.get('mae_pp', 0.0):.1f}%p")
    with m2:
        st.metric(
            "최대 보정항", f"{summary.get('max_abs_bias_pp', 0.0):+.1f}%p",
            help=f"가장 크게 어긋난 보기: {summary.get('max_abs_bias_option') or '—'}",
        )
    with m3:
        st.metric("95% CI 반폭(평균)", f"{summary.get('mean_ci_half_pp', 0.0):.1f}%p")
    with m4:
        _n_eff = summary.get("n_eff")
        st.metric("유효 표본",
                  "—" if _n_eff is None or _n_eff == float("inf")
                  else f"{float(_n_eff):.0f}명")
    st.dataframe(pd.DataFrame(payload.get("table") or []),
                 use_container_width=True, hide_index=True)
    st.caption(
        "보정항은 '파일럿 − 합성'입니다. 신뢰구간은 보기별 좌표별 구간이라 "
        "보기 구간을 더해도 100%가 되지 않습니다."
    )
    chart_rows = []
    for row in estimate.get("rows") or []:
        option = row["option"]
        chart_rows.append({"보기": option, "구분": "합성", "비율": row["synthetic"]})
        chart_rows.append({"보기": option, "구분": "파일럿", "비율": row["human"]})
        chart_rows.append({
            "보기": option, "구분": "보정 후",
            "비율": (estimate.get("corrected") or {}).get(option, row["corrected"]),
        })
    fig = px.bar(pd.DataFrame(chart_rows), x="보기", y="비율", color="구분",
                 barmode="group", text_auto=".1%",
                 category_orders={"구분": ["합성", "파일럿", "보정 후"]})
    fig.update_layout(height=320, margin=dict(t=10, b=10))
    st.plotly_chart(fig, use_container_width=True)
    if summary.get("advice"):
        st.caption(str(summary["advice"]))
    if estimate.get("warnings"):
        st.warning("해석 주의 — " + " / ".join(str(w) for w in estimate["warnings"]))

    # ③ 적용선 판정 — 전체 마진과 교차 분석의 분리 ------------------------
    scope = payload.get("scope") or {}
    st.markdown("**③ 적용선 판정 — 전체 마진과 교차 분석을 분리합니다**")
    margin = scope.get("margin") or {}
    crosstab = scope.get("crosstab") or {}
    sc1, sc2 = st.columns(2)
    with sc1:
        st.write(
            f"{PPI_LEVEL_ICONS.get(margin.get('level'), '')} 전체 분포: "
            f"{PPI_LEVEL_LABELS.get(margin.get('level'), margin.get('level'))}"
        )
        for reason in margin.get("reasons") or []:
            st.caption("· " + str(reason))
    with sc2:
        st.write(
            f"{PPI_LEVEL_ICONS.get(crosstab.get('level'), '')} 교차 분석: "
            f"{PPI_LEVEL_LABELS.get(crosstab.get('level'), crosstab.get('level'))}"
        )
        for reason in crosstab.get("reasons") or []:
            st.caption("· " + str(reason))
    st.caption(
        "셀 크기는 현재 합성 결과의 인구특성×보기 건수로 계산했습니다"
        "(인간 파일럿의 셀 크기를 알면 그 값으로 판정해야 합니다)."
    )
    if scope.get("recommendation"):
        _recommend = "교차 분석: " + str(scope["recommendation"])
        if crosstab.get("level") == "blocked":
            st.error(_recommend)
        elif crosstab.get("level") == "caution":
            st.warning(_recommend)
        else:
            st.info(_recommend)
    if not (scope.get("flags") or {}).get("apply_ipf_crosstab", True):
        st.warning(
            "전체 마진 보정값은 교차표 셀에 물려주지 않습니다 — "
            "셀 값은 원자료 기준으로 보고하세요."
        )
    with st.expander("적용선 판정 문단 (보고서용)"):
        st.text(format_scope_advice(scope))


def step5():


    # 정직한 한계 고지 — 결과 탭 상단 고정 표시
    st.warning(DISCLAIMER)
    st.caption(SYNTH_LABEL + " 이 화면의 모든 결과는 합성응답자 기반 사전테스트 결과입니다. 실제 응답이 아닙니다.")

    df = store.get("results_df")
    if df is None:
        st.info("아직 생성된 데이터가 없습니다. 4단계에서 가상 응답을 생성하세요.")
        if st.button("← 생성 단계로 이동", on_click=lambda: goto(4)):
            pass
        return

    # 청소년 모드(#16): 내부 검증 전용 고지 — 결과 탭 상단 고정 표시.
    _youth_on = (store.get("persona_source") == "youth")
    if _youth_on:
        st.warning(
            "청소년 모드 — 내부 검증 전용: 이 결과는 실제 아동·청소년 응답이 "
            "아닌 합성 응답입니다. 외부에 제공할 때는 합성응답자 방법론 고지를 "
            "반드시 붙여야 합니다."
        )

    # 진단 findings를 먼저 계산한다 — 최상단 KPI(진단 경고 건수)가 쓰므로
    # 미리보기보다 앞에서 한 번만 계산하고 아래에서 재사용한다.
    from core.diagnostics import (diagnose, format_cap_summary, format_political_block,
                                  format_reserve_target,
                                  margin_detail_tables,
                                  reference_distribution_from_records)
    from core.reserve_alloc import format_reserve_alloc
    panel_ref = None
    if store.get("persona_source") == "nemotron":
        try:
            panel_ref = reference_distribution_from_records(load_nemotron_extract())
        except ValueError:
            panel_ref = None  # 발췌본 로드 실패 시 패널 진단은 생략
    _estimated = (store.get("gen_estimation") or {}).get("mean_estimated_probs")
    findings = diagnose(df, store.get("questions") or [],
                        panel_reference=panel_ref, estimated=_estimated)
    # 진단 결과를 스토어에 저장 (엑셀 다운로드에서 사용)
    store.set("diagnostics", findings)

    # C3 앵커 표시 (워커 D, 계약 C4): diagnose() 직후 앵커 불일치율을
    # 계측해 저장된 gen_estimation에 합친다. compute_anchor_mismatch는
    # 워커 B가 diagnostics.py에 만드는 함수라, 아직 없으면 건너뛴다
    # (getattr 방어 — 함수가 없어도 5단계 표시가 깨지지 않는다).
    # diagnose()의 findings 표시는 범용 루프(아래 파일럿 진단 리포트)라
    # 앵커 finding이 생기면 자동으로 표시된다.
    # cap-scope-fix 표시 3건 (c): 불일치율과 함께 "앵커 규칙 수"도
    # gen_estimation에 저장한다. 구버전 gen_estimation에는 규칙 수가
    # 없어 None이면 개수 표시 없이 비율만 표시한다 (하위 호환).
    _anchor_rate = None
    _anchor_rule_count = None
    if not _youth_on:
        _anchor_rate = (store.get("gen_estimation") or {}).get("앵커 불일치율")
        _anchor_rule_count = (store.get("gen_estimation") or {}).get("앵커 규칙 수")
    # 청소년 모드(#16)는 정치 앵커(지지정당)가 없어 이 블록을 아예 건너뛴다
    # — 캡션도 성인 전제라 청소년 모드에 보이면 안 된다.
    if _anchor_rate is None and not _youth_on:
        try:
            from core import diagnostics as _diagnostics_mod
            _compute_anchor = getattr(
                _diagnostics_mod, "compute_anchor_mismatch", None)
            if callable(_compute_anchor):
                _anchor_result = _compute_anchor(
                    df, store.get("questions") or [])
                if (isinstance(_anchor_result, dict)
                        and _anchor_result.get("불일치율") is not None):
                    _anchor_rate = _anchor_result["불일치율"]
                    _anchor_rule_count = _anchor_result.get("규칙 수")
                    _gen_est = dict(store.get("gen_estimation") or {})
                    _gen_est["앵커 불일치율"] = _anchor_rate
                    if _anchor_rule_count is not None:
                        _gen_est["앵커 규칙 수"] = _anchor_rule_count
                    store.set("gen_estimation", _gen_est)
        except Exception:
            _anchor_rate = None

    # 핵심 지표 KPI (최상단)
    _render_results_kpi(df, findings, store.get("questions") or [])

    # 앵커 불일치율이 있으면 최소 표시 (gen_estimation에는 위에서 합쳐짐).
    # 값이 없으면(계측 함수 미구현·규칙 없음) 표시하지 않는다.
    # 규칙 수가 있으면 캡션에 "(N개 규칙 기준)"을 붙인다.
    if _anchor_rate is not None:
        try:
            st.metric("앵커 불일치율", f"{float(_anchor_rate):.1f}%")
            _anchor_caption = (
                "앵커(지지정당) 답변과 다른 정치 문항 답이 어긋난 응답자 비율"
                "(계측만 — 판정 기준 없음)."
            )
            if _anchor_rule_count is not None:
                try:
                    _anchor_caption = (
                        "앵커(지지정당) 답변과 다른 정치 문항 답이 어긋난 "
                        f"응답자 비율({int(_anchor_rule_count)}개 규칙 기준). "
                        "계측만 — 판정 기준 없음."
                    )
                except (TypeError, ValueError):
                    pass
            st.caption(_anchor_caption)
        except (TypeError, ValueError):
            pass

    # 청소년 방향 진단 (#16, 계측 전용) — 성인 앵커 지표 대신 이 표를 보여준다.
    # 규칙은 방향(부등호)만 쓰고, 응답을 고치거나 버리지 않는다.
    if _youth_on:
        _youth_report = youth_direction_report(
            df, store.get("questions") or [])
        st.subheader("청소년 방향 진단 (계측 전용)")
        st.caption(
            "실제 조사에서 확인된 방향과 비교하는 계측입니다 — 판정 기준이 "
            "아니며 응답을 고치지 않습니다. "
            + format_youth_direction(_youth_report)
        )
        if _youth_report:
            _rows = []
            for _r in _youth_report["규칙"]:
                _obs_text = ", ".join(
                    (f"{_group} {_v['비율']:.1f}% (n={_v['표본']})"
                     if _v["비율"] is not None
                     else f"{_group} — (n={_v['표본']})")
                    for _group, _v in _r["관측"].items())
                _rows.append({
                    "규칙": _r["id"],
                    "기대 방향": _r["기대"],
                    "관측": _obs_text,
                    "판정": ({True: "일치", False: "불일치"}
                             .get(_r["일치"], "확인 불가")),
                })
            st.dataframe(pd.DataFrame(_rows), use_container_width=True,
                         hide_index=True)
            for _p in (_youth_report.get("P1"), _youth_report.get("P2")):
                if not _p:
                    continue
                _detail = ""
                if _p.get("관측"):
                    _detail = " · " + ", ".join(
                        f"{_k} {_v:.1f}%" if isinstance(_v, (int, float))
                        else f"{_k} {_v['비율']:.1f}% (n={_v['표본']})"
                        if isinstance(_v, dict) and _v.get("비율") is not None
                        else f"{_k} —"
                        for _k, _v in _p["관측"].items())
                st.caption(f"{_p['라벨']} — {_p['상태']}{_detail}")
            st.caption(
                "개인 수준 규칙(P1·P2)은 실측 교차표가 없어 판정선에서 "
                "제외하고 표시만 합니다."
            )

    # C3 상한 적용 표시 (cap-scope-fix 표시 3건 (b)): services.py가
    # gen_estimation에 저장한 "상한 적용" 요약을 표시한다. 값이 없으면
    # (상한 평가가 없는 생성) 표시하지 않는다.
    _cap_summary = (store.get("gen_estimation") or {}).get("상한 적용")
    if isinstance(_cap_summary, dict) and _cap_summary:
        try:
            st.metric("유보 상한 적용", format_cap_summary(_cap_summary))
            st.caption(
                "유보 확률 상한이 걸린 평가 건수와 이동한 질량 합계"
                "(계측만 — 생성 결과는 바꾸지 않는다). 정책 수행 평가 문항"
                "(2점 척도·재질문 없음)의 중도·유보 보기는 실제 응답 범주라,"
                "상한을 그 문항의 유보 목표 아래로는 누르지 않습니다"
                "(위 `목표 하한`은 그 경우 걸린 상한의 최대값)."
            )
        except (TypeError, ValueError):
            pass

    # 9차 문항별 유보 목표 표시: 목표(무페르소나 별도 추출)와 실현 유보
    # 비중을 나란히 보여 준다. 값이 없으면(대상 문항 없음·추출 실패) 표시하지
    # 않는다 — 그때는 상한이 기존 티어 고정값으로 동작한다.
    _rt_summary = (store.get("gen_estimation") or {}).get("유보 목표")
    if isinstance(_rt_summary, dict) and _rt_summary.get("적용"):
        try:
            st.metric("유보 목표", format_reserve_target(_rt_summary))
            st.caption(
                "문항별 유보 비중 목표(응답자 없이 별도 추정 2회, 문항마다 큰 값)"
                "를 생성 결과의 실현 유보 비중과 평균해 **적용 목표**로 보정합니다"
                "(보정 값 · 추출은 유보를 잔여로 계산해 과소, 실현은 확신 없는 "
                "응답을 유보로 적어 과대인 반대 방향 편향의 산술평균)."
                "평균이 추출 목표보다 낮아지는 문항은 끌어내리지 않고 추출 목표를 "
                "유지합니다(방향 안전장치 — 유지 값). "
                "관심도 티어는 상한의 모양만 담당합니다."
            )
        except (TypeError, ValueError):
            pass

    # 10차 유보 비율 정규화 표시: 문항별 목표를 집계 단계에서 맞춘 결과
    # (배분 전→후, 이동 건수). 이 처리는 **개별 응답의 답을 재배정**하므로
    # 화면에서 명시한다 — 값이 없으면(목표·대상 없음) 표시하지 않는다.
    _alloc_summary = (store.get("gen_estimation") or {}).get("유보 정규화")
    if isinstance(_alloc_summary, dict) and _alloc_summary:
        try:
            st.metric("유보 정규화", format_reserve_alloc(_alloc_summary))
            st.caption(
                "문항별 유보 비중 목표를 넘는 유보 응답을, 그 문항의 집계 의견 "
                "비율대로 실질 보기에 재배정했습니다(유보 비율 정규화·부동층 "
                "비례 배분, 난수 없이 결정론적). 의견 비율은 보존되고 유보 "
                "수준만 목표에 맞춰집니다."
            )
        except (TypeError, ValueError):
            pass

    # 4차 ①-A 군소 상한 표시: services.py가 gen_estimation에 저장한
    # "군소 상한" 요약을 표시한다. 값이 없으면 (정당 문항 없는 생성)
    # 표시하지 않는다.
    _pb = (store.get("gen_estimation") or {}).get("군소 상한")
    if _pb:
        try:
            st.metric("정당 분포 보정", format_party_balance(_pb))
        except (TypeError, ValueError):
            pass

    # ①-B 정치 블록 표 표시: services.py가 gen_estimation에 저장한
    # "정치 블록 표" 요약을 표시한다. 값이 없으면 표시하지 않는다.
    _pb_block = (store.get("gen_estimation") or {}).get("정치 블록 표")
    if isinstance(_pb_block, dict) and _pb_block:
        st.metric("정치 블록 표", format_political_block(_pb_block))
        # 이슈 #66 계측 노출: 마진 상세(별도 추출 회차·중앙값·표 행 대비,
        # 보정 전/목표/보정 후·최대편차)를 실행 직후 화면에서 바로 본다.
        _margin_rows, _reconcile_rows = margin_detail_tables(_pb_block)
        if _margin_rows or _reconcile_rows:
            with st.expander("마진 보정 상세 (정치 블록 표)", expanded=True):
                if _margin_rows:
                    st.caption("전체(마진) 별도 추출 — 회차별 값과 표 행 비교 (%)")
                    st.dataframe(pd.DataFrame(_margin_rows),
                                 use_container_width=True, hide_index=True)
                if _reconcile_rows:
                    st.caption("셀 가중 마진 정합(IPF) — 보정 전 / 목표 / 보정 후 (%)")
                    st.dataframe(pd.DataFrame(_reconcile_rows),
                                 use_container_width=True, hide_index=True)
                _m = _pb_block.get("마진 보정") or {}
                _m_est = _pb_block.get("마진 추정") or {}
                _bits = []
                _und = _m_est.get("무당 목표") or {}
                if isinstance(_und, dict) and _und.get("적용됨"):
                    _bits.append(
                        "무당·유보 목표 보정: 별도 추출 "
                        f"{float(_und.get('별도 추출') or 0) * 100:.1f}% · "
                        "표 셀가중 "
                        f"{float(_und.get('표 셀가중') or 0) * 100:.1f}% → 적용 "
                        f"{float(_und.get('적용') or 0) * 100:.1f}%")
                if _m.get("목표 출처"):
                    _bits.append(f"목표 출처 {_m.get('목표 출처')}")
                if _m_est.get("표본 수"):
                    _bits.append(f"별도 추출 {_m_est.get('표본 수')}회")
                if _m.get("최대편차") is not None:
                    _bits.append(f"최대편차 {float(_m.get('최대편차')) * 100:.1f}%p")
                if _m.get("반복"):
                    _bits.append(f"반복 {_m.get('반복')}회")
                if _m:
                    _bits.append("수렴 " + ("O" if _m.get("수렴") else "X"))
                if _m.get("질량없는 보기"):
                    _bits.append("질량없는 보기 " + ", ".join(_m["질량없는 보기"]))
                if _bits:
                    st.caption(" · ".join(_bits))
                if _m_est and not _m_est.get("적용", True):
                    st.caption("별도 마진 추출 실패 → 표의 전체 행으로 보정했습니다."
                               f" ({_m_est.get('사유') or _m_est.get('오류') or '-'})")

    meta = store.get("gen_meta") or {}
    st.caption(SYNTH_LABEL + " 생성 정보는 합성 응답 생성 기록입니다.")
    with st.container(border=True, key="results_summary"):
        cols = st.columns([3 if k == "모델" else 2 if k == "생성일시" else 1 for k in meta] or [1])
        for i, (k, v) in enumerate(meta.items()):
            with cols[i]:
                st.caption(k)
                st.write(str(v))

    st.subheader("데이터 미리보기")
    st.caption(SYNTH_LABEL + " 아래 표는 합성 응답 데이터입니다.")
    preview_df = df.copy()
    preview_df.index = pd.RangeIndex(start=1, stop=len(preview_df) + 1)
    st.dataframe(preview_df, use_container_width=True, height=400)

    # 파일럿 진단 리포트 (규칙 기반 — 실제 데이터 통계만 사용, 환각 없음)
    # findings는 위에서 이미 계산해 두었고, 여기서는 표시만 한다.
    st.subheader("파일럿 진단 리포트")
    st.caption(SYNTH_LABEL + " 실제 응답 데이터에서 계산된 통계에만 근거합니다. 임계값을 넘지 않은 문제는 보고하지 않습니다.")
    if not findings:
        st.success("진단 결과: 문제가 발견되지 않았습니다. 설문지가 정상적으로 작동합니다.")
    else:
        # 근거 연결: finding의 '문항'(문항 텍스트)에서 문항 ID를 역조회해 함께 표시한다.
        # findings는 문항 단위 집계라 응답자별 ID는 존재하지 않으므로, 응답 ID는 표시하지 않는다.
        _qid_by_text = {q.get("text"): q.get("id") for q in (store.get("questions") or [])}
        for f in findings:
            with st.container(border=True):
                st.caption(SYNTH_LABEL)
                st.write(f"**[{f['심각도']}] {f['문제']}**")
                _qid = _qid_by_text.get(f["문항"])
                if _qid:
                    st.write(f"문항: {f['문항']} (문항 ID: {_qid})")
                else:
                    st.write(f"문항: {f['문항']}")
                st.write(f"근거: {f['근거']}")
                if _qid:
                    st.info(f"이 문항은 이렇게 고치세요: {f['해결책']}")
                else:
                    st.info(f"이렇게 고치세요: {f['해결책']}")

    # 프리테스트(사전 진단) 보고서 — 진단만 담은 별도 Word 보고서 (이슈 #113).
    # 이슈가 0건이어도 '전 문항 양호' 리포트를 만든다.
    st.subheader("프리테스트 보고서")
    st.caption(
        SYNTH_LABEL + " 설문지 사전 진단 전용 보고서입니다. 개요·심각도/유형별 요약·"
        "문항별 상세 진단(문제·원인·해결책)·문제 없는 문항·재테스트 안내가 담깁니다."
    )
    try:
        _pretest_docx = export_service.to_pretest_report_bytes(
            df,
            meta=meta,
            diagnostics=findings,
            questions=store.get("questions") or [],
        )
    except Exception as _pretest_exc:
        _pretest_docx = None
        st.error(f"프리테스트 보고서 생성 실패: {_pretest_exc}")
    if _pretest_docx:
        st.download_button(
            "프리테스트 보고서 (.docx)",
            data=_pretest_docx,
            file_name="pretest_diagnostic_report.docx",
            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            type="secondary",
            key="download_pretest_report",
        )

    # 개선된 설문지 초안 DOCX 다운로드 (Phase 2 워커 A·B 인터페이스).
    # 생성 버튼과 분리된 별도 동작이다. ExportService.to_improved_questionnaire_docx
    # (워커 B가 services.py에 추가)가 없으면 안내만 표시하고 넘어간다.
    st.subheader("개선된 설문지 초안")
    st.caption(SYNTH_LABEL + " 진단 결과를 반영해 고친 설문지 초안입니다.")
    st.caption(
        "재테스트 안내: 수정 후 1단계로 돌아가 문항을 고치고 다시 생성하면 "
        "2회차 결과를 비교할 수 있습니다."
    )
    if not findings:
        st.info("진단에서 발견된 문제가 없어 개선 초안을 만들지 않았습니다.")
    elif not hasattr(export_service, "to_improved_questionnaire_docx"):
        st.info("개선된 설문지 초안 다운로드는 준비 중입니다. (서비스 업데이트 후 제공됩니다.)")
    else:
        try:
            _improved_docx = export_service.to_improved_questionnaire_docx(
                store.get("questions") or [], findings
            )
            st.download_button(
                "개선된 설문지 초안 DOCX 다운로드",
                data=_improved_docx,
                file_name="개선된_설문지_초안.docx",
                mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        except Exception as _docx_exc:
            st.error(f"개선 초안 생성 실패: {_docx_exc}")

    # 생성 분포 vs 학습 분포 비교
    learned = store.get("learned") or {}
    comp_qs = [
        q for q in store.get("questions")
        if q["type"] in ("single", "likert") and q["id"] in learned and learned[q["id"]].get("dist")
    ]
    if comp_qs:
        st.subheader("분포 비교 (생성 vs 학습)")
        st.caption(SYNTH_LABEL + " 생성 분포와 학습 분포를 합성 응답 데이터로 비교합니다.")
        for q in comp_qs:
            with st.container(border=True):
                st.write(f"**{_escape_markdown_label(q_service.question_summary(q))}**")
                gen_counts = df[q["id"]].astype(str).value_counts(normalize=True)
                cats = list(learned[q["id"]]["dist"].keys())
                cdf = pd.DataFrame({
                    "보기": cats,
                    "학습 분포": [learned[q["id"]]["dist"][c] for c in cats],
                    "생성 분포": [float(gen_counts.get(c, 0)) for c in cats],
                })
                mdf = cdf.melt(id_vars="보기", var_name="구분", value_name="비율")
                fig = px.bar(mdf, x="보기", y="비율", color="구분", barmode="group", text_auto=".1%")
                fig.update_layout(height=300, margin=dict(t=10, b=10))
                st.plotly_chart(fig, use_container_width=True)

    # PPI 하이브리드 보정 (2단계) — 합성 분포와 인간 파일럿을 대조한다.
    _render_ppi_calibration(store.get("questions") or [], df,
                            project_id=store.get("project_id"))

    st.subheader("다운로드")
    st.caption(SYNTH_LABEL + " 다운로드되는 파일은 합성 응답 데이터입니다. 실제 응답이 아닙니다.")
    c1, c2, c3 = st.columns(3)
    with c1:
        xlsx = export_service.to_excel_bytes(
            df, meta=meta, diagnostics=store.get("diagnostics") or []
        )
        st.download_button(
            "엑셀 다운로드 (.xlsx)",
            data=xlsx,
            file_name="synthetic_responses.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            type="primary",
        )
        st.caption("방법론_안내 시트(한계 고지 포함)가 함께 저장됩니다.")
    with c2:
        st.download_button(
            "CSV 다운로드 (.csv)",
            data=df.to_csv(index=False).encode("utf-8-sig"),
            file_name="synthetic_responses.csv",
            mime="text/csv",
        )
    with c3:
        result_bytes = export_service.to_result_report_bytes(
            df,
            meta=meta,
            diagnostics=store.get("diagnostics") or [],
            questions=store.get("questions") or [],
            ppi_results=_ppi_report_payloads(
                store.get("questions") or [], df, store.get("project_id")),
        )
        st.download_button(
            "결과 보고서 (.docx)",
            data=result_bytes,
            file_name="survey_result_report.docx",
            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            type="secondary",
            key="download_result_report",
        )
        st.caption(
            "조사 개요 · 핵심 요약 · 문항별 응답 분포(표·차트) · 교차분석(표·차트) "
            "· 해석 시 유의사항이 담깁니다. 인간 파일럿 대조 보정(PPI)을 계산한 "
            "문항은 [부록]에 함께 실립니다. 진단 결과는 위 '프리테스트 보고서'에서 "
            "따로 받으세요."
        )

    st.divider()
    if st.button("← 이전: 가상 응답 생성", on_click=lambda: goto(4)):
        pass


# ----------------------------------------------------------------------------
def _render_workflow_guide():
    """작업 순서 가이드 (UX 개선 ③). 실제 완료 기준으로 체크 표시를 보여준다.

    항목은 스테퍼와 같은 _step_completion() 판정을 써서 표기가
    어긋나지 않는다 (B-3). '프로젝트를 먼저 만들어야…' 문구는 프로젝트가
    없을 때만, 프로젝트가 있는데 미저장이면 미저장 안내를 보여준다 (B-4).
    """
    has_project = bool(store.get("project_id"))
    done = _step_completion()
    saved = _is_current_state_saved()
    items = [
        ("1. 프로젝트 만들기", has_project),
        ("2. 설문 설계", done.get(1, False)),
        ("3. 응답자 구성", done.get(2, False)),
        ("4. 실측 응답 학습(선택)", done.get(3, False)),
        ("5. 가상 응답 생성", done.get(4, False)),
        ("6. 저장", saved),
    ]
    line = " → ".join(f"{'✓' if d else '○'} {label}" for label, d in items)
    st.caption(f"작업 순서: {line}")
    if not has_project:
        st.caption("프로젝트를 먼저 만들어야 작업 내용이 저장됩니다. 탭을 닫기 전에 저장 버튼을 눌러주세요.")
    elif not saved:
        st.caption("저장되지 않은 변경이 있습니다. 탭을 닫기 전에 저장 버튼을 눌러주세요.")


def _render_save_status():
    """저장 상태·마지막 저장 시각을 지속 표시 (UX 개선 ②).

    저장 실패·임시 저장 상태면 '저장됨'으로 보이지 않게 실패 내용을
    먼저 보여준다 (B-2: 조용한 실패 금지).
    """
    pid = store.get("project_id")
    if not pid:
        return
    if st.session_state.get("_save_degraded"):
        msg = st.session_state.get("_save_degraded_msg") or (
            "⚠️ Sheets 저장 실패 — 로컬에 임시 저장됨.")
        st.caption(msg)
        return
    if st.session_state.get("_save_error"):
        st.caption(f"❌ {st.session_state.get('_save_error')}")
        return
    if _is_current_state_saved():
        at = st.session_state.get("_last_saved_at") or ""
        storage = globals().get("_storage_label", "")
        # B-2: 시트에서 읽어온 UTC 시각은 표시할 때만 +9시간(KST) 변환한다.
        # 현재 세션에서 KST로 찍은 값(_last_saved_at_kst=True)은 그대로 둔다.
        display_at = _fmt_saved_at_display(
            at, bool(st.session_state.get("_last_saved_at_kst"))
        )
        suffix = f" · {display_at} KST" if display_at else ""
        suffix += f" · {storage}" if storage else ""
        # 이 세션에서 저장한 것이 아니면 '저장되었습니다'라고 말하지 않는다.
        # 불러온 저장본과 화면이 같을 뿐이다 (다른 세션의 저장 시각이
        # 이 세션의 저장처럼 보이던 오해 방지).
        if st.session_state.get("_saved_this_session"):
            st.caption(f"✅ 저장됨{suffix}")
        else:
            st.caption(f"✅ 저장본과 같은 내용{suffix} (이 세션에서 저장한 기록 없음)")
    else:
        st.caption("● 저장되지 않은 변경 있음 — 저장 버튼을 눌러주세요.")


def _render_leave_guard():
    """미저장 변경이 있을 때 탭 닫기·새로고침 전 경고 (UX 개선 ④, 보조 수단).
    1차 방어선은 단계 이동·생성 완료 시 자동 저장이다."""
    if not is_code_verified() or not store.get("project_id"):
        return
    if _is_current_state_saved():
        return
    components.html(
        """<script>
        window.parent.addEventListener('beforeunload', function (e) {
            e.preventDefault();
            e.returnValue = '';
        });
        </script>""",
        height=0,
    )



# 라우팅 — Qualtrics 방식: 로그인 전에는 랜딩, 로그인 후에는 상단 메뉴별 페이지 앱
# ----------------------------------------------------------------------------
page_titles = {
    1: ("1. 설문 설계", "가상 응답을 생성할 설문 문항을 입력하세요."),
    2: ("2. 응답자 구성", "가상 응답자의 인구통계 분포를 설정합니다. 항목별 비율의 합은 100%여야 합니다."),
    3: ("3. 실측 응답 학습(선택)", "실제 응답 엑셀을 올리면 문항별 응답 분포를 학습합니다. 건너뛰면 페르소나 기반 생성만 합니다."),
    4: ("4. 가상 응답 생성", "AI로 가상 응답자를 생성합니다."),
    5: ("5. 결과·진단", ""),
}

# 섹션 앵커 진입 (?section=pp-how|pp-pricing|pp-contact) — 대표성 페이지의
# '기능·요금제·문의'가 랜딩의 그 구역을 열게 한다 (#86). 랜딩 구역이므로
# 대표성·벤치마크 상태를 끄고 랜딩을 그린다.
_landing_section = _resolve_landing_section(st.query_params.get("section"))
if _landing_section:
    st.session_state["show_product"] = False
    st.session_state["show_benchmark"] = False
    st.session_state["show_landing"] = True

# 쿼리파라미터 ?page=product 와 show_product 세션 상태를 동기화
if st.query_params.get("page") == "product" and not _landing_section:
    st.session_state["show_product"] = True
if st.session_state.get("show_product", False):
    _render_product_page()
    st.stop()
# 쿼리파라미터 ?page=benchmark 와 show_benchmark 세션 상태를 동기화
if st.query_params.get("page") == "benchmark":
    st.session_state["show_benchmark"] = True
if st.session_state.get("show_benchmark", False):
    _render_benchmark_page()
    st.stop()
if st.session_state.get("show_landing", False) or not is_code_verified():
    _render_landing()
    st.stop()

_render_header()  # 사이드바 제거됨 — 프로젝트 관리는 주 메뉴 '프로젝트 관리' 페이지로 통합
_render_stepper()
_render_leave_guard()

if not projects:
    if current_pid and _projects_list_degraded:
        # B-2: 429로 목록이 비어 보여도 세션 프로젝트가 있으면 앱을 멈추지
        # 않고 로컬 내용으로 계속 작업한다.
        st.warning(
            "Google Sheets 연결이 일시적으로 끊겨 프로젝트 목록을 불러오지 "
            "못했습니다. 현재 프로젝트의 내용으로 계속 작업할 수 있습니다."
        )
    else:
        st.info("프로젝트가 없습니다. 이름을 입력해 첫 프로젝트를 만들어 주세요.")
        with st.form("first_project_form", border=False):
            first_project_name = st.text_input("프로젝트 이름")
            first_create_submitted = st.form_submit_button("첫 프로젝트 만들기")
        if first_create_submitted:
            try:
                first_pid = _project_store.create_project(first_project_name)
            except ValueError as e:
                st.error(str(e))
            else:
                _load_project_to_store(first_pid)
                st.rerun()
        st.stop()

# 상단 메뉴별 페이지 분할 (페이지 상태 방식) — 현재 페이지만 본문에 렌더링한다.
# 5개 단계 + 모델 대표성 + 프로젝트 관리 + 업데이트 기록 = 8개 페이지. 스테퍼는 상단에 유지된다.
_step_fns = {"step1": step1, "step2": step2, "step3": step3, "step4": step4, "step5": step5}
_current_page = store.get("page") or "step1"
if _current_page == "projects":
    _render_projects_page()
elif _current_page == "updates":
    _render_update_log_page()
else:
    _step_no = store.get("step") or 1
    if _current_page.startswith("step"):
        try:
            _step_no = int(_current_page[4:])
        except ValueError:
            pass
    if _step_no not in page_titles:
        _step_no = 1
    st.divider()
    _page_title, _page_caption = page_titles[_step_no]
    st.header(_page_title)
    if _page_caption:
        st.caption(_page_caption)
    _step_fns[f"step{_step_no}"]()

# ----------------------------------------------------------------------------
# 푸터 — 데이터 출처 표기 (CC BY 4.0) + 정직한 한계 고지
# ----------------------------------------------------------------------------
st.divider()
st.caption(NEMOTRON_ATTRIBUTION)
st.caption(DISCLAIMER)

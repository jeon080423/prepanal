"""파일럿 테스트 진단 리포트 — 규칙 기반 (환각 방지)


모든 진단은 실제 데이터에서 계산된 통계에만 근거합니다.

LLM이 문제를 '추측'하지 않으며, 임계값을 넘은 경우에만 보고합니다.

각 진단 결과는 (문제, 근거_수치, 해결책) 튜플로 반환됩니다.

"""

from __future__ import annotations


import re

import pandas as pd

from config import PANEL_POPULATION_DIFF_THRESHOLD_PP

from .anchor_consistency import build_rules, violation_summary
from .cross_quota import (CROSS_QUOTA, IDEOLOGY_LEVELS, INTEREST_LEVELS,
                          apply_cell_guard, cell_counts, ideology_marginal,
                          interest_marginal)


# 임계값 (조정 가능)
CEILING_THRESHOLD = 0.85      # 한 보기가 85% 이상이면 천장/바닥 효과
LOW_VARIANCE_UNIQUE_RATIO = 0.1  # 고유 응답 비율 10% 미만이면 저분산
IDENTICAL_THRESHOLD = 0.3     # 30% 이상이 완전 동일 응답이면 의심
SHORT_ANSWER_LEN = 5          # 서술형 주관식 5자 미만은 부실 응답 (숫자·금액 응답 제외)

SHORT_ANSWER_RATIO = 0.3      # 부실 응답 30% 이상이면 문제

# 구조적 0 판정 임계값 — 추정확률이 이 값 이상인데 출현 0건이면 플래그.
# question_types.UNMATCHED_MASS_THRESHOLD(= 0.02, 워커 A)와 동일 값.
STRUCTURAL_ZERO_THRESHOLD = 0.02

# 교차쿼터 셀 진단 임계값 (설계 §5.5 초안 — 최종값).
# 셀 비중 편차 3%p 이상 또는 건수 편차 10명 이상이면 심각도 "참고"로
# 보고한다. 구조적 0(셀 관측 0건)은 별도 문제명으로 표기한다.
CROSS_QUOTA_CELL_PP_THRESHOLD = 3.0
CROSS_QUOTA_CELL_COUNT_THRESHOLD = 10

# 앵커 계측용 마커 (보기 라벨 텍스트만 쓴다 — 수치는 쓰지 않는다).
# 앵커 문항 = 보기 목록에 "지지하는 정당 없다"를 포함하는 단수 선택 문항
# (정당 지지 문항). 대상 문항 = 문항 텍스트에 "직무" 또는 "총선"/"선거"를
# 포함하는 문항. 규칙 3개(국힘 2 + 민주 1) — 3번째 "민주 지지 + 야당 다수
# 기대"는 cap-scope-fix 표시 3건 (a)로 추가 (계측·표시만, 생성은 그대로).
_ANCHOR_RESERVE_MARKER = "지지하는 정당 없다"
_ANCHOR_PARTY_VALUE_MARKER = "국민의힘"
_ANCHOR_DEMOCRATIC_MARKER = "더불어민주당"
_JOB_APPROVAL_MARKER = "잘하고 있다"
_ELECTION_MAJORITY_MARKERS = ("많이", "다수", "당선", "승리")


# 숫자·금액형 주관식 응답에 붙을 수 있는 단위 접미사.
# "4명", "12000원", "12,000원", "3회", "1.5시간"처럼 숫자에 단위가 붙은 답은
# 길이가 짧아도 정상 응답이다. 접미사를 떼고 남은 부분이 숫자면 숫자 응답으로
# 본다. 텍스트 답이 우연히 단위로 끝나는 경우(예: "지원")는 남은 부분이 숫자가
# 아니라서 숫자 응답으로 오판하지 않는다.
# 복합 단위는 반복해서 뗀다 ("2만원" → "원" → "2만" → "만" → "2",
# "1천원" → "1", "3시" → "3"). 긴 접미사부터 검사해야 한다
# ("500ml"의 "ml"을 "m"보다 먼저, "3시간"의 "시간"을 "시"보다 먼저
# 떼기 위해).
_NUMERIC_UNIT_SUFFIXES = (
    "개월", "시간", "마리", "kg", "km", "cm", "mm", "ml",
    "원", "명", "개", "회", "번", "일", "분", "초", "세", "살", "점",
    "%", "주", "건", "대", "채", "권", "장", "줄", "년", "g", "L", "m",
    "만", "천", "억", "시",
)

_NUMERIC_RE = re.compile(r"^[+-]?\d+(\.\d+)?$")

# astype(str)로 바뀐 결측 표기 — 무응답이지 짧은 답변이 아니다.
_MISSING_ANSWER_STRS = {"", "nan", "none", "null", "nat"}


def _is_missing_answer(value: str) -> bool:
    """무응답 판정: 빈 문자열·공백만·결측 표기('nan'/'None' 등)."""
    return str(value).strip().lower() in _MISSING_ANSWER_STRS


def _is_numeric_answer(value: str) -> bool:
    """숫자·금액 응답 판정: 숫자만, 또는 숫자+단위(명/원/회/시간 등).

    "4명" → "4", "12,000원" → "12000", "1.5시간" → "1.5"처럼 공백·쉼표·
    단위 접미사를 제거한 뒤 남은 부분이 숫자인지 본다. 복합 단위는
    반복 제거한다 ("2만원" → "원" → "2만" → "만" → "2", "1천원" → "1",
    "3시" → "3"). 긴 접미사부터 떼어 "500ml"의 "ml"을 "m"보다 먼저,
    "3시간"의 "시간"을 "시"보다 먼저 뗀다.
    """
    s = str(value).strip().replace(",", "").replace(" ", "")
    if not s:
        return False
    units = sorted(_NUMERIC_UNIT_SUFFIXES, key=len, reverse=True)
    while True:
        stripped = False
        for unit in units:
            if s.endswith(unit) and len(s) > len(unit):
                s = s[: -len(unit)]
                stripped = True
                break
        if not stripped:
            break
    return bool(_NUMERIC_RE.match(s))



def diagnose(df: pd.DataFrame, questions: list[dict],
               panel_reference: dict[str, dict[str, float]] | None = None,
               panel_threshold_pp: float = PANEL_POPULATION_DIFF_THRESHOLD_PP,
               estimated: dict[str, dict[str, float]] | None = None
               ) -> list[dict]:
    """데이터프레임과 문항 목록을 받아 진단 결과 리스트를 반환.

    각 결과: {"문항": str, "문제": str, "근거": str, "해결책": str, "심각도": str}

    문제가 없으면 빈 리스트를 반환합니다 (환각 방지: 없는 문제를 만들지 않음).

    panel_reference (Phase 2, 선택 사항): 패널 구성과 비교할 모집단 분포.
        {"성별": {"여성": 50.4, "남성": 49.6},
         "연령대": {"20대": 14.6, ...},
         "지역": {"수도권": 50.6, ...}} — 값은 % 단위.
        발췌본 분포는 reference_distribution_from_records()로 만든다.
        None이면 패널-모집단 비교 진단을 건너뛴다 (기존 호출부 동작 유지).
        차이가 panel_threshold_pp(기본 5%p) 이상인 셀이 있으면
        심각도 "참고"로 보고한다 — 응답 품질 판단이 아니라 패널 구성의
        투명성을 위한 것이다.

    estimated (2차 캘리브레이션 C0+C1, 선택 사항): 문항 id →
        {보기: 평균 추정확률}. None이면 이 진단을 건너뛴다 (기존 동작
        그대로). 주어지면 선택형 문항마다 추정확률이
        STRUCTURAL_ZERO_THRESHOLD(0.02) 이상인데 df에서 출현 0건인
        보기에 대해 '보기 미출현(구조적 0)' finding을 추가한다 —
        모델 회피가 아니라 매칭 손실(정확 일치 실패 시 0 반환 후
        재정규화)일 수 있다는 신호다.

    """
    findings: list[dict] = []
    if df is None or df.empty:
        return findings
    for q in questions:
        qid = q.get("id")
        if qid not in df.columns:
            continue
        qtext = q.get("text", qid)
        qtype = q.get("type", "")

        series = df[qid].astype(str)

        # 공란(무응답)은 하나의 응답 범주가 아니다 — 분기 스킵 등으로 답하지
        # 않은 문항을 천장/저분산으로 오진하지 않도록 §1·§2·§3 모두에서
        # 공란을 제외한 응답만으로 판정한다 (리뷰 필수 조치 4).
        is_missing = series.map(_is_missing_answer)
        answered = series[~is_missing]
        blank_count = int(is_missing.sum())
        blank_note = f" (공란 {blank_count}건 제외)" if blank_count else ""

        # 1. 천장/바닥 효과 (선택형)
        if qtype in ("single", "likert", "multiple"):
            vc = answered.value_counts(normalize=True)
            if not vc.empty and vc.iloc[0] >= CEILING_THRESHOLD:
                findings.append({
                    "문항": qtext,
                    "문제": "천장/바닥 효과 — 한 보기에 응답이 과도하게 쏠림",
                    "근거": f"'{vc.index[0]}' 보기가 {vc.iloc[0]*100:.1f}% (임계값 {CEILING_THRESHOLD*100:.0f}%){blank_note}",
                    "해결책": "보기 문구를 더 변별력 있게 나누거나, 척도 단계를 세분화하세요. 예: 5점→7점 척도.",
                    "심각도": "높음",
                })

        # 2. 저분산 (선택형: 사용된 보기가 전체 보기의 절반 미만일 때)
        if qtype in ("single", "likert", "multiple"):
            n_unique = answered.nunique()
            n_options = len(q.get("options", [])) or n_unique
            if n_options >= 4 and n_unique < n_options / 2 and len(answered) >= 20:
                findings.append({
                    "문항": qtext,
                    "문제": "저분산 — 보기가 충분히 활용되지 않음",
                    "근거": f"사용된 보기 {n_unique}개 / 전체 보기 {n_options}개{blank_note}",
                    "해결책": "사용되지 않은 보기가 왜 선택되지 않는지 검토하세요. 보기 문구를 현실적으로 조정하세요.",
                    "심각도": "중간",
                })

        # 3. 주관식 부실 응답
        #    숫자·금액 응답(예: "4명", "12000원")과 무응답은 부실 판정에서 제외한다.
        #    숫자 응답은 길이가 짧아도 정상이고, 무응답은 '짧은 답변'이 아니라
        #    분기 스킵 등으로 답하지 않은 것이다. 비율의 분모는 무응답을 제외한
        #    응답 건수다.

        if qtype in ("open", "text"):

            is_numeric = answered.map(_is_numeric_answer)
            text_answers = answered[~is_numeric]
            short_count = (text_answers.str.len() < SHORT_ANSWER_LEN).sum()
            short_ratio = short_count / max(len(answered), 1)

            if short_ratio >= SHORT_ANSWER_RATIO:

                findings.append({
                    "문항": qtext,
                    "문제": "부실 주관식 응답 — 너무 짧은 답변이 많음",
                    "근거": (f"{SHORT_ANSWER_LEN}자 미만 서술 답변이 {short_count}건 "
                             f"({short_ratio*100:.1f}%, 분모 {len(answered)}건) — "
                             f"숫자·금액 응답 {int(is_numeric.sum())}건과 "
                             f"무응답 {int(is_missing.sum())}건은 판정에서 제외"),
                    "해결책": "질문을 더 구체적으로 바꾸거나 예시를 제시하세요. 예: '구체적으로 어떤 점이...'",
                    "심각도": "중간",
                })

        # 3b. 보기 미출현(구조적 0) — 추정확률은 있는데 df에서 출현 0건.
        #     모델 회피가 아니라 매칭 손실일 수 있다. estimated가 None이면
        #     건너뛴다 (기존 호출부 동작 유지). 다중선택은 "A, B" 형태의
        #     결합 답 안에 보기가 토큰으로 들어 있으면 출현으로 본다.
        if estimated and qtype in ("single", "likert", "multiple"):
            est = estimated.get(qid)
            if isinstance(est, dict):
                if qtype == "multiple":
                    present: set[str] = set()
                    for v in answered:
                        present.update(
                            t.strip() for t in re.split(r"[,;]", str(v))
                            if t.strip())
                else:
                    present = set(answered.unique())
                for opt in (q.get("options") or []):
                    try:
                        p = float(est.get(str(opt), 0.0))
                    except (TypeError, ValueError):
                        continue
                    if (p >= STRUCTURAL_ZERO_THRESHOLD
                            and str(opt) not in present):
                        findings.append({
                            "문항": qtext,
                            "문제": "보기 미출현(구조적 0)",
                            "근거": (f"'{opt}' 보기 평균 추정확률 {p*100:.1f}%인데 "
                                     f"출현 0건 (응답 {len(answered)}건 중) — 매칭 손실 의심"),
                            "해결책": ("추정 확률과 매칭 결과를 확인하세요. 미매칭 질량(unmatched)과 "
                                       "재시도 기록을 보고, 보기 표기(공백·괄호·번호)가 LLM 출력과 "
                                       "일치하는지 점검하세요."),
                            "심각도": "높음",
                        })


    # 4. 전체 동일 응답 패턴 (2개 이상 문항이 있을 때만 의미 있음)
    if len(df) >= 10 and len(df.columns) >= 2:
        dup_ratio = 1 - len(df.drop_duplicates()) / len(df)
        if dup_ratio >= IDENTICAL_THRESHOLD:
            findings.append({
                "문항": "(전체)",
                "문제": "동일 응답 패턴 — 너무 많은 응답자가 완전히 같은 답을 함",
                "근거": f"중복 응답 비율 {dup_ratio*100:.1f}% (임계값 {IDENTICAL_THRESHOLD*100:.0f}%)",
                "해결책": "생성 다양성을 높이거나, 실제 파일럿에서는 응답자 모집 채널을 다양화하세요.",
                "심각도": "높음",
            })

    # 5. 패널-모집단 비교 (Phase 2 — panel_reference가 주어진 경우만)
    if panel_reference:
        # C3: 발췌본 참조에는 관심도·성향 차원이 없다. 두 차원의 참조는
        # cross_quota 주변분포에서 공급해 합친다. 이미 있는 차원은
        # 건드리지 않는다 (기존 발췌본 참조와 충돌하지 않게).
        merged_ref = dict(panel_reference)
        for _dim, _dist in cross_quota_panel_reference().items():
            merged_ref.setdefault(_dim, _dist)
        findings.extend(_diagnose_panel_composition(
            df, merged_ref, panel_threshold_pp))

    # 6. 교차쿼터 셀 진단 (C3) — 관심도·성향 컬럼이 모두 있을 때만.
    #    없는 프로젝트에서는 빈 목록이라 기존 동작이 유지된다.
    findings.extend(diagnose_cross_quota_cells(df))

    # 7. 앵커 일관성 계측 (C3, 계약 C4) — 앵커 문항이 없으면 None이라
    #    finding이 없다. 규칙이 있으면 불일치 0건이어도 finding을 내보낸다
    #    (계측 기록용 — 0%면 심각도 "info", 1건 이상이면 "참고". 팀장 결정:
    #    엑셀 리포트에 계측 자체가 보여야 683/684 검증에서 "측정 안 됨"과
    #    구분된다). 계측·표시만 하고, 응답을 지우거나 다시 뽑지 않는다.
    _anchor = compute_anchor_mismatch(df, questions)
    if _anchor is not None:
        _anchor_severity = ("참고" if _anchor.get("불일치 응답자", 0) > 0
                            else "info")
        _per_rule = "; ".join(
            f"{r['규칙']} {r['건수']}건({r['비율']}%)"
            for r in _anchor.get("규칙별", []))
        findings.append({
            "문항": "(앵커 일관성)",
            "문제": "앵커 불일치 — 지지정당과 정치 문항 답이 어긋남",
            "근거": (f"불일치 응답자 {_anchor['불일치 응답자']}건 / "
                     f"전체 {_anchor['n']}건 "
                     f"({_anchor['불일치율']}%)"
                     + (f" — {_per_rule}" if _per_rule else "")),
            "해결책": ("정치 블록 공동 추출 등 생성 단계 개선 여부를 판단할 때 "
                       "참고하세요. 불일치가 있다고 응답을 지우거나 다시 "
                       "뽑지 마세요 — 실제 조사에도 불일치 꼬리가 있습니다."),
            "심각도": _anchor_severity,
        })
    return findings

# ----------------------------------------------------------------------------
# 패널-모집단 비교 진단 (Phase 2)
# ----------------------------------------------------------------------------
# 프로필 컬럼 → 참조 분포 차원 매핑
# 생성 결과 DataFrame의 프로필_ 컬럼과, 샘플링된 레코드 그대로의
# DataFrame(sex/age_band/region 컬럼)을 둘 다 받는다.
_PANEL_DIMS = {
    "프로필_성별": "성별",
    "프로필_연령대": "연령대",
    "프로필_지역": "지역",
    "프로필_정치 관심도": "정치 관심도",
    "프로필_정치 성향": "정치 성향",
    "sex": "성별",
    "age_band": "연령대",
    "region": "지역",
}


def reference_distribution_from_records(
        records: list[dict]) -> dict[str, dict[str, float]]:
    """Nemotron 발췌본 레코드에서 차원별 분포(%)를 만든다.

    diagnose()의 panel_reference 인자로 그대로 쓴다.

    발췌본 분포 ≒ 모집단 분포라는 전제는 설계안 §10과 같다.

    """
    dims: dict[str, dict[str, float]] = {
        "성별": {}, "연령대": {}, "지역": {}}
    for r in records:
        for dim, field in (("성별", "sex"), ("연령대", "age_band"),
                           ("지역", "region")):
            val = str(r.get(field, ""))
            if not val:
                continue
            dims[dim][val] = dims[dim].get(val, 0.0) + 1.0
    total = max(sum(dims["성별"].values()), 1.0)
    return {dim: {k: v / total * 100.0 for k, v in vals.items()}
            for dim, vals in dims.items()}


def _diagnose_panel_composition(
        df: pd.DataFrame,
        panel_reference: dict[str, dict[str, float]],
        threshold_pp: float) -> list[dict]:
    """패널의 연령대·성별·지역 분포와 참조(모집단) 분포를 비교한다.

    차이가 threshold_pp 이상인 셀이 있는 차원마다 1건씩,
    심각도 "참고"로 보고한다.

    """
    findings: list[dict] = []
    n = len(df)
    if n == 0:
        return findings
    seen_dims: set[str] = set()
    for col, dim in _PANEL_DIMS.items():
        if dim in seen_dims:
            continue
        ref = panel_reference.get(dim)
        if not ref or col not in df.columns:
            continue
        seen_dims.add(dim)
        actual = df[col].astype(str).value_counts(normalize=True) * 100
        deviating: list[str] = []
        for val in sorted(set(ref) | set(actual.index)):
            diff = actual.get(val, 0.0) - float(ref.get(val, 0.0))
            if abs(diff) >= threshold_pp:
                sign = "+" if diff >= 0 else ""
                deviating.append(
                    f"{val} {actual.get(val, 0.0):.1f}% "
                    f"(모집단 {float(ref.get(val, 0.0)):.1f}%, {sign}{diff:.1f}%p)")
        if deviating:
            findings.append({
                "문항": "(패널 구성)",
                "문제": f"패널-모집단 분포 차이 — {dim} 구성이 모집단과 다름",
                "근거": "; ".join(deviating),
                "해결책": "의도한 쿼터(특정 집단 과대표집 등)가 아니라면 쿼터를 "
                          "모집단 분포에 가깝게 조정하세요. 이 진단은 참고용이며 "
                          "응답 품질 판정이 아닙니다.",
                "심각도": "참고",
            })
    return findings


# ----------------------------------------------------------------------------
# 교차쿼터 참조·셀 진단 (C3)
# ----------------------------------------------------------------------------
def cross_quota_panel_reference() -> dict[str, dict[str, float]]:
    """교차쿼터 주변분포에서 패널 참조 분포(%)를 만든다.

    Nemotron 발췌본에는 관심도·성향 컬럼이 없어 panel_reference를
    공급할 수 없으므로, cross_quota marginals에서 공급한다.
    diagnose()는 이 값을 발췌본 참조에 합쳐 쓴다 (이미 있는 차원은
    건드리지 않는다). app.py step5에서도 같은 함수를 써서 참조를
    합칠 수 있다.
    """
    return {
        "정치 관심도": {k: v * 100.0
                        for k, v in interest_marginal().items()},
        "정치 성향": {k: v * 100.0
                      for k, v in ideology_marginal().items()},
    }


def diagnose_cross_quota_cells(
        df: pd.DataFrame,
        joint: dict[str, dict[str, float]] | None = None,
        n: int | None = None,
        threshold_pp: float = CROSS_QUOTA_CELL_PP_THRESHOLD,
        threshold_count: int = CROSS_QUOTA_CELL_COUNT_THRESHOLD
        ) -> list[dict]:
    """관측 9셀 건수 vs 목표 셀 건수(가드 적용 결합표 × n) 비교 진단 (C3).

    Args:
        df: 생성 결과 DataFrame ("프로필_정치 관심도"·"프로필_정치 성향"
            컬럼 필요 — 없으면 빈 목록).
        joint: 결합분포. None이면 cross_quota.CROSS_QUOTA.
        n: 목표 건수 계산의 분모. None이면 len(df).
        threshold_pp / threshold_count: 최종 임계값 —
            셀 비중 편차 3%p 이상 또는 건수 편차 10명 이상이면
            심각도 "참고"로 보고한다 (설계 §5.5 초안).

    Returns:
        finding dict 목록 (문제·근거·해결책·심각도). 편차가 임계값
        미만인 셀은 보고하지 않는다. 셀 관측 0건은 편차 크기와
        무관하게 '교차쿼터 셀 구조적 0'으로 별도 표기한다.
    """
    findings: list[dict] = []
    if df is None or df.empty:
        return findings
    if ("프로필_정치 관심도" not in df.columns
            or "프로필_정치 성향" not in df.columns):
        return findings
    total = int(n) if n is not None else len(df)
    if total <= 0:
        return findings
    # 리뷰 권고 2: 목표 셀 건수는 가드 적용 후 분포로 계산한다.
    # attach_political_axes가 가드 적용 분포로 셀을 배정하므로, 가드
    # 미적용 분포와 비교하면 n<281에서 가드 자체가 편차 finding이 된다.
    _joint = CROSS_QUOTA if joint is None else joint
    _guarded, _guard_info = apply_cell_guard(_joint, total)
    targets = cell_counts(_guarded, total)
    observed: dict[tuple[str, str], int] = {}
    for interest, ideology in zip(df["프로필_정치 관심도"].astype(str),
                                  df["프로필_정치 성향"].astype(str)):
        key = (str(interest), str(ideology))
        observed[key] = observed.get(key, 0) + 1
    for interest in INTEREST_LEVELS:
        for ideology in IDEOLOGY_LEVELS:
            target = int(targets[interest][ideology])
            obs = observed.get((interest, ideology), 0)
            obs_pp = obs / total * 100.0
            tgt_pp = target / total * 100.0
            dev_pp = obs_pp - tgt_pp
            dev_n = obs - target
            cell = f"{interest}×{ideology}"
            if obs == 0:
                findings.append({
                    "문항": "(교차쿼터 셀)",
                    "문제": "교차쿼터 셀 구조적 0 (관측 0건)",
                    "근거": (f"{cell} 셀 목표 {target}건({tgt_pp:.1f}%)인데 "
                             f"관측 0건 (전체 {total}건 중)"),
                    "해결책": ("해당 셀의 페르소나가 생성되지 않은 원인을 "
                               "확인하세요. 셀 가드·쿼터 배정 기록을 보고, "
                               "의도한 쿼터가 아니라면 셀 목표를 조정하세요."),
                    "심각도": "참고",
                })
            elif (abs(dev_pp) >= threshold_pp
                    or abs(dev_n) >= threshold_count):
                sign_pp = "+" if dev_pp >= 0 else ""
                sign_n = "+" if dev_n >= 0 else ""
                findings.append({
                    "문항": "(교차쿼터 셀)",
                    "문제": "교차쿼터 셀 편차 — 관측 셀 건수가 목표와 다름",
                    "근거": (f"{cell} 셀 관측 {obs}건({obs_pp:.1f}%) vs "
                             f"목표 {target}건({tgt_pp:.1f}%), 편차 "
                             f"{sign_n}{dev_n}건({sign_pp}{dev_pp:.1f}%p)"),
                    "해결책": ("의도한 쿼터(특정 셀 과대표집 등)가 아니라면 "
                               "쿼터 배정을 모집단 분포에 가깝게 조정하세요. "
                               "이 진단은 참고용이며 응답 품질 판정이 아닙니다."),
                    "심각도": "참고",
                })
    return findings


# ----------------------------------------------------------------------------
# 앵커 일관성 계측 진입점 (C3, 계약 C4)
# ----------------------------------------------------------------------------
def build_anchor_rules(questions: list[dict]) -> list:
    """문항 목록에서 앵커 일관성 규칙을 만든다.

    앵커 문항 = 보기 목록에 "지지하는 정당 없다"를 포함하는 단수 선택
    문항(정당 지지 문항). 대상 문항 = 문항 텍스트에 "직무" 또는
    "총선"/"선거"를 포함하는 문항. 규칙 정의는 보기 라벨 텍스트만
    쓴다 (수치는 쓰지 않는다):
      - 국힘 지지 + 직무 긍정: 앵커값에 정당명을 포함한 보기,
        대상 보기에 "잘하고 있다"를 포함한 보기
      - 국힘 지지 + 여당 다수 기대: 앵커값에 정당명을 포함한 보기,
        대상 보기에 "여당"과 다수 기대 표현을 함께 포함한 보기
      - 민주 지지 + 야당 다수 기대: 앵커값에 "더불어민주당"을 포함한 보기,
        대상 보기에 "야당"과 다수 기대 표현을 함께 포함한 보기
        (cap-scope-fix 표시 3건 (a) — 계측·표시만 바꾸고 생성은 그대로)
    앵커 문항이 없으면 빈 목록을 반환한다.
    anchor_consistency.build_rules의 규칙 spec 형태를 그대로 쓴다.
    """
    anchors = []
    for q in (questions or []):
        if not isinstance(q, dict):
            continue
        if q.get("type", "single") != "single":
            continue
        options = [str(o) for o in (q.get("options") or [])]
        if any(_ANCHOR_RESERVE_MARKER in o for o in options):
            anchors.append(q)
    if not anchors:
        return []
    specs: list[dict] = []
    for anchor in anchors:
        anchor_qid = str(anchor.get("id", ""))
        anchor_options = [str(v) for v in anchor.get("options") or []]
        anchor_values = [o for o in anchor_options
                         if _ANCHOR_PARTY_VALUE_MARKER in o]
        democratic_values = [o for o in anchor_options
                             if _ANCHOR_DEMOCRATIC_MARKER in o]
        if not anchor_qid or (not anchor_values and not democratic_values):
            continue
        for q in (questions or []):
            if not isinstance(q, dict):
                continue
            target_qid = str(q.get("id", ""))
            if not target_qid or target_qid == anchor_qid:
                continue
            text = str(q.get("text", ""))
            options = [str(o) for o in (q.get("options") or [])]
            if "직무" in text:
                incoherent = [o for o in options
                              if _JOB_APPROVAL_MARKER in o]
                if anchor_values and incoherent:
                    specs.append({
                        "anchor_qid": anchor_qid,
                        "anchor_values": anchor_values,
                        "target_qid": target_qid,
                        "incoherent_values": incoherent,
                        "label": "국민의힘 지지 + 대통령 직무 긍정",
                        "severity": "warn",
                    })
            if "총선" in text or "선거" in text:
                incoherent = [
                    o for o in options
                    if "여당" in o and any(
                        m in o for m in _ELECTION_MAJORITY_MARKERS)]
                if anchor_values and incoherent:
                    specs.append({
                        "anchor_qid": anchor_qid,
                        "anchor_values": anchor_values,
                        "target_qid": target_qid,
                        "incoherent_values": incoherent,
                        "label": "국민의힘 지지 + 여당 다수 기대",
                        "severity": "warn",
                    })
                incoherent_opp = [
                    o for o in options
                    if "야당" in o and any(
                        m in o for m in _ELECTION_MAJORITY_MARKERS)]
                if democratic_values and incoherent_opp:
                    specs.append({
                        "anchor_qid": anchor_qid,
                        "anchor_values": democratic_values,
                        "target_qid": target_qid,
                        "incoherent_values": incoherent_opp,
                        "label": "더불어민주당 지지 + 야당 다수 기대",
                        "severity": "warn",
                    })
    return build_rules(specs)


def format_cap_summary(summary: dict | None) -> str:
    """상한 적용 요약 dict → 5단계 표시용 한 줄 문자열 (표시 전용 순수 함수).

    core/reserve_cap.summarize_cap_log의 반환 dict를 받는다. Streamlit을
    import하지 않으므로 단위 테스트에서 그대로 쓸 수 있다. 키가 빠져
    있으면 0으로 본다. 예: "상한 적용 1건(50.0%) · 이동 질량 0.100 ·
    평균 유보 0.200 → 0.150". (cap-scope-fix 표시 3건 (b))
    """
    summary = summary or {}
    def _num(key: str, cast) -> float:
        try:
            return cast(summary.get(key) or 0)
        except (TypeError, ValueError):
            return cast(0)
    count = int(_num("상한 적용 건수", int))
    ratio = _num("상한 적용 비율", float)
    moved = _num("이동 질량 합계", float)
    before = _num("평균 유보(적용 전)", float)
    after = _num("평균 유보(적용 후)", float)
    # PR #5의 summarize_cap_log 키 (cap-scope-fix C안의 "상한 제외 건수"는
    # PR #5로 대체되어 폐기 — 이 함수는 PR #5 키만 읽는다).
    exempt = int(_num("실질 비의견 제외 건수", int))
    text = (f"상한 적용 {count}건({ratio * 100:.1f}%) · "
            f"이동 질량 {moved:.3f} · "
            f"평균 유보 {before:.3f} → {after:.3f}")
    if exempt > 0:
        text += f" · 실질 비의견 제외 {exempt}건"
    # 4차 ②: 복합 라벨 전용 상한 (정당 지문 제외, 전 관심도).
    composite = int(_num("복합 상한 적용 건수", int))
    if composite > 0:
        comp_moved = _num("복합 이동 질량", float)
        text += f" · 복합 상한 {composite}건·이동 {comp_moved:.3f}"
    # 15차: 정책 평가 문항에서 상한을 목표 아래로 누르지 않은 건수·최대 목표값.
    floored = int(_num("목표 하한 건수", int))
    if floored > 0:
        text += f" · 목표 하한 {floored}건(최대 {_num('목표 하한 최대', float) * 100:.1f}%)"
    return text


def _pct_pairs(vals) -> str:
    """{문항 id: %} → "Q1 7.0/Q3 8.0" (표시 전용)."""
    if not isinstance(vals, dict) or not vals:
        return ""
    parts = []
    for qid, val in vals.items():
        try:
            parts.append(f"{qid} {float(val):.1f}")
        except (TypeError, ValueError):
            continue
    return "/".join(parts)


def format_reserve_target(info: dict | None) -> str:
    """문항별 유보 목표/실현 요약 → 5단계 표시용 한 줄 (표시 전용 순수 함수).

    `core.reserve_target.combine_reserve_targets`의 info(서비스가 '실현'을
    덧붙인 것)를 받는다. 목표와 실현을 나란히 두어, 목표가 의도대로
    작동했는지 화면에서 바로 보게 한다.

    예: "목표 5문항 · Q1 8.4/Q3 12.0/Q4 21.0 (%) · 보정 Q1 9.8/Q3 14.2 (%) ·
         실현 Q1 9.8/Q3 14.2 (%) · 별도 추출 2회 · 최대 불일치 2.0%p"
    """
    info = info or {}
    if not info.get("적용"):
        return f"유보 목표 미적용({info.get('사유') or '대상 없음'})"

    def _pairs(key: str) -> str:
        return _pct_pairs(info.get(key))

    targets = _pairs("목표")
    realized = _pairs("실현")
    count = len(info.get("목표") or {})
    text = f"목표 {count}문항"
    if targets:
        text += f" · {targets} (%)"
    # 11차: 배분에 실제로 쓰는 보정 목표(추출 ↔ 실현 평균).
    # 12차: 평균이 추출 목표를 끌어내린 문항은 추출 목표를 지키므로 '유지'로
    # 따로 보여 준다(적용 목표는 둘을 합친 값).
    blend = info.get("보정") or {}
    if isinstance(blend, dict) and blend.get("적용"):
        adjusted = _pct_pairs(blend.get("보정"))
        if adjusted:
            text += f" · 보정 {adjusted} (%)"
        held = _pct_pairs(blend.get("유지"))
        if held:
            text += f" · 유지 {held} (%)"
        # 14차: 정책 평가 문항은 실현 유보를 목표로 지킴(하향 정규화 미적용).
        floored = _pct_pairs(blend.get("실현하한"))
        if floored:
            text += f" · 정책평가 실현유지 {floored} (%)"
    if realized:
        text += f" · 실현 {realized} (%)"
    calls = info.get("호출")
    if calls:
        text += f" · 별도 추출 {int(calls)}회"
    spread = info.get("최대 불일치")
    try:
        if spread:
            text += f" · 최대 불일치 {float(spread):.1f}%p"
    except (TypeError, ValueError):
        pass
    return text


# ---------------------------------------------------------------------------
# 정치 블록 표 표시 (4차 ①-B) — 표시 전용 순수 함수
#
# services.py가 gen_estimation["정치 블록 표"]에 남긴 요약
# (core.political_block.summarize_political_block)을 5단계 한 줄로 바꾼다.
# Streamlit을 import하지 않으므로 단위 테스트에서 그대로 쓸 수 있고,
# app.py는 이 함수를 metric 한 줄로 호출하기만 하면 된다.
# 앵커 불일치율 자체는 위 compute_anchor_mismatch가 다시 계산하므로, 이 줄은
# "표가 쓰였는가"와 "어느 블록이 몇 명이었나"만 보여준다.
# ---------------------------------------------------------------------------
def format_political_block(summary: dict | None) -> str:
    """정치 블록 표 요약 dict → 5단계 표시용 한 줄.

    예(사용): "정치 블록 표 사용(9셀, 시도 1회) · 응답자 300명 · 블록 민주당 "
             "118/국힘 96/군소정당 21/무당 65"
    예(폴백): "정치 블록 표 실패 → 기존 경로(conditional)"
    """
    summary = summary or {}
    if not summary.get("사용"):
        return f"정치 블록 표 {summary.get('상태') or '미적용'}"

    def _num(key, cast):
        try:
            return cast(summary.get(key) or 0)
        except (TypeError, ValueError):
            return cast(0)

    cells = int(_num("셀 수", int))
    tries = int(_num("시도", int))
    n = int(_num("응답자", int))
    text = "정치 블록 표 사용"
    if cells:
        text += f"({cells}셀"
        text += f", 시도 {tries}회)" if tries else ")"
    if n:
        text += f" · 응답자 {n}명"
    blocks = summary.get("블록별 응답자") or {}
    if isinstance(blocks, dict) and blocks:
        parts = [f"{name} {int(cnt)}" for name, cnt in blocks.items()]
        joined = "/".join(parts)
        if len(joined) > 70:
            joined = "/".join(parts[:3]) + "/…"
        text += f" · 블록 {joined}"
    fallback = int(_num("셀 없음 폴백", int))
    if fallback:
        text += f" · 셀 없음 {fallback}명"
    margin = summary.get("마진 보정") or {}
    if isinstance(margin, dict) and margin.get("적용"):
        text += " · 마진 보정"
        source = str(margin.get("목표 출처") or "")
        if source == "별도 추출":
            samples = int((summary.get("마진 추정") or {}).get("표본 수") or 0)
            text += f"(목표: 별도 추출 {samples}회 중앙값)" if samples \
                else "(목표: 별도 추출)"
        elif source:
            text += f"(목표: {source})"
        und = (summary.get("마진 추정") or {}).get("무당 목표") or {}
        if isinstance(und, dict) and und.get("적용됨"):
            text += " · 무당·유보 혼합"
    return text


def margin_detail_tables(summary: dict | None) -> tuple[list[dict], list[dict]]:
    """5단계 `마진 보정 상세` expander용 두 표 (이슈 #66).

    Returns:
        (마진 표, 보정 표). 각각 dict 행 목록(DataFrame 바로 생성 가능).
        표시할 값이 없으면 빈 목록을 돌려준다.

    마진 표 — 보기별 [별도 추출 1·2회차, 중앙값(목표), 산포, 표 행, 표 행 대비]
    보정 표 — 보기별 [보정 전, 목표, 보정 후, 편차]
    값은 모두 퍼센트(%), 소수 첫째 자리다.

    이슈 #68: 무당·유보 보정이 적용된 실행에서는 `중앙값·목표` 열이 **실제
    적용 목표**(별도 추출과 표 셀가중의 평균)다 — 원값은 `마진 추정`의
    "별도 추출 중앙값"에 남는다.
    """
    summary = summary or {}
    estimate = summary.get("마진 추정") or {}
    margin = summary.get("마진 보정") or {}
    if not isinstance(estimate, dict) or not isinstance(margin, dict):
        return [], []

    def _pct(value) -> float | None:
        try:
            return round(float(value) * 100.0, 1)
        except (TypeError, ValueError):
            return None

    options = list((margin.get("목표") or {}).keys())
    rounds = [r for r in (estimate.get("회차") or []) if isinstance(r, dict)]
    target_row = estimate.get("중앙값") or {}
    spread = estimate.get("산포") or {}
    table_row = margin.get("표 행") or {}

    margin_rows: list[dict] = []
    for opt in options:
        if not (target_row or table_row):
            break
        row = {"보기": opt}
        for i, r in enumerate(rounds, start=1):
            row[f"추정 {i}회차(%)"] = _pct(r.get(opt))
        if target_row:
            row["중앙값·목표(%)"] = _pct(target_row.get(opt))
        if spread:
            row["산포(%p)"] = _pct(spread.get(opt))
        if table_row:
            row["표 행(%)"] = _pct(table_row.get(opt))
            if target_row:
                delta = (_pct(table_row.get(opt)) or 0.0) - \
                    (_pct(target_row.get(opt)) or 0.0)
                row["표 행 대비(%p)"] = round(delta, 1)
        margin_rows.append(row)

    before = margin.get("보정 전") or {}
    after = margin.get("보정 후") or {}
    reconcile_rows: list[dict] = []
    for opt in options:
        if not (before or after):
            break
        target = (margin.get("목표") or {}).get(opt)
        row = {"보기": opt, "보정 전(%)": _pct(before.get(opt)),
               "목표(%)": _pct(target), "보정 후(%)": _pct(after.get(opt))}
        if after and target is not None:
            row["보정 후−목표(%p)"] = round(
                (_pct(after.get(opt)) or 0.0) - (_pct(target) or 0.0), 1)
        reconcile_rows.append(row)
    return margin_rows, reconcile_rows


def compute_anchor_mismatch(df: pd.DataFrame,
                            questions: list[dict]) -> dict | None:
    """앵커 일관성 계측 진입점 (계약 C4).

    build_anchor_rules(questions)로 규칙을 만들고, df 응답 행에 대해
    anchor_consistency.violation_summary를 계산한다.
    앵커 문항이 없어 규칙이 비면 None을 반환한다 (계측 없음, finding
    없음). 규칙이 있으면 응답을 건드리지 않고 요약 dict만 반환한다:
    {"n", "규칙별": [{"규칙", "건수", "비율"}], "불일치 응답자",
     "불일치율", "규칙당 평균 걸림", "규칙 수"}.
    "규칙 수"는 5단계 표시용이다 (cap-scope-fix 표시 3건 (c) —
    몇 개 규칙으로 계산한 값인지 캡션에 보여준다).
    """
    rules = build_anchor_rules(questions)
    if not rules:
        return None
    if df is None or df.empty:
        summary = violation_summary([], rules)
        summary["규칙 수"] = len(rules)
        return summary
    needed = sorted({r.anchor_qid for r in rules}
                    | {r.target_qid for r in rules})
    rows: list[dict] = []
    for _, row in df.iterrows():
        answers: dict[str, str] = {}
        for qid in needed:
            if qid in df.columns:
                val = row[qid]
                answers[qid] = "" if pd.isna(val) else str(val)
        rows.append(answers)
    summary = violation_summary(rows, rules)
    summary["규칙 수"] = len(rules)
    return summary


def findings_to_dataframe(findings: list[dict]) -> pd.DataFrame:
    """진단 결과를 엑셀 시트용 데이터프레임으로 변환."""
    if not findings:
        return pd.DataFrame(
            [["진단 결과: 문제가 발견되지 않았습니다."]],
            columns=["파일럿 진단 리포트"],
        )
    return pd.DataFrame(findings, columns=["문항", "문제", "근거", "해결책", "심각도"])


# ---------------------------------------------------------------------------
# 폴백 사유 표시 (4차 릴리스 ③) — 표시 전용 순수 함수
#
# providers.py가 남기는 LAST_CALL_INFO["fallback_reason"]을 사람이 읽는 문장으로
# 바꾼다. 판정(429/400/404 구분)은 providers.fallback_kind가 이미 끝냈고, 여기서는
# 그 값을 문구로만 옮긴다 — Streamlit을 import하지 않으므로 단위 테스트에서 그대로
# 쓸 수 있고, app.py는 이 함수를 호출하기만 한다.
# ---------------------------------------------------------------------------
_FALLBACK_KIND_TEXT = {
    "quota": "의 할당량이 소진되어(429)",
    "capability": "이(가) 이 요청 형식을 지원하지 않아서(400)",
    "bad_request": "의 요청 형식이 맞지 않아서(400)",
    "model_not_found": "이(가) 없거나 지원이 종료되어(404)",
    "overload": "이(가) 과부하 상태여서(503)",
    "auth": "의 인증·권한에 문제가 있어서",
    "timeout": "의 응답 시간이 초과되어",
    "empty": "이(가) 빈 응답을 보내서",
    "truncated": "의 응답이 출력 토큰 한도로 잘려서",
    "cli": "의 로컬 CLI 호출이 실패해서",
    "other": "에서 오류가 나서",
}


def _model_label(value) -> str:
    """모델 표기에서 ' (키 2/7)' 접미사를 떼어낸다 (문구 중복 방지)."""
    text = str(value or "").strip()
    if text.endswith(")") and " (키 " in text:
        text = text.split(" (키 ", 1)[0]
    return text


# 실행 상태를 나타내는 접미사 — 모델 ID 자체가 아니다.
#   ' (키 2/7)'   : providers.GeminiProvider.generate()가 키 라운드로빈 결과에 붙인다.
#   ' [자동 전환]' : providers.generate()가 provider 간 폴백 결과에 붙인다.
_KEY_SUFFIX_RE = re.compile(r"\s*\(키\s*\d+\s*/\s*\d+\)\s*$")
_AUTO_SWITCH_SUFFIX_RE = re.compile(r"\s*\[자동 전환\]\s*$")


def normalize_model_id(value) -> str:
    """모델 표기에서 실행 상태 접미사를 떼어 실제 모델 ID만 남긴다.

    `last_used_model`은 키 라운드로빈·provider 폴백 때문에
    'gemini-3.5-flash-lite (키 2/7)'처럼 모델 ID가 아닌 꼬리를 달고 온다.
    이 꼬리를 남긴 채 요청 모델과 문자열 비교하면 같은 모델을 다른 모델로
    오판한다(4차 ③ 오탐 경고). 접미사만 여러 번 떼고 나머지는 그대로 둔다
    — 모델 ID의 대소문자·접두(`models/`, `google/`)는 건드리지 않는다.
    """
    text = str(value or "").strip()
    for _ in range(4):
        before = text
        text = _KEY_SUFFIX_RE.sub("", text).strip()
        text = _AUTO_SWITCH_SUFFIX_RE.sub("", text).strip()
        if text == before:
            break
    return text


def model_switched(requested_model, used_model) -> bool:
    """요청 모델과 실제 사용 모델이 '다른 모델'인지 판정한다.

    키 전환(같은 모델·다른 키)이나 표시 접미사 차이는 전환이 아니다.
    둘 중 하나라도 비어 있으면 판정하지 않는다(False) — 값이 없을 때
    경고를 띄우면 구버전 프로젝트·CLI 경로에서 오탐이 된다.
    """
    requested = normalize_model_id(requested_model).casefold()
    used = normalize_model_id(used_model).casefold()
    if not requested or not used:
        return False
    return requested != used


def format_fallback_warning(requested_model, used_model, reason=None,
                            attempts=None, key_count=None,
                            keys_tried=None) -> str:
    """폴백 사유 → 화면 경고 한 줄 (4차 ③).

    Args:
        requested_model: 사용자가 요청한 모델
        used_model:      실제 생성에 쓰인 모델 (' (키 i/n)' 접미사 허용)
        reason:          providers의 LAST_CALL_INFO["fallback_reason"] 또는
                         services가 넘기는 같은 dict. None/빈 dict면 구버전
                         프로젝트·CLI 경로이므로 기존 문구를 그대로 쓴다.
        attempts, key_count, keys_tried: 있으면 시도 횟수·키 정보를 덧붙인다.

    Returns:
        "⚠️ gemma-3-12b-it이(가) 이 요청 형식을 지원하지 않아(400) …(으)로
         자동 전환되었습니다. (시도 3회 · 키 2개)" 형태의 한 줄.

    문구는 사유별로 다르다 — 같은 400이라도 '역량(capability)'과 '형식 오류
    (bad_request)'를 구분해야 "Gemma가 200으로 응답하는지"를 화면만으로
    판정할 수 있다(이 축의 목적).
    """
    requested = _model_label(requested_model)
    used = _model_label(used_model)
    if not isinstance(reason, dict) or not reason:
        # 구버전/CLI: 기존 문구 유지 (하위 호환).
        if used and requested and used != requested:
            return (f"⚠️ {requested}의 할당량이 소진되어 "
                    f"{used}(으)로 자동 전환되었습니다.")
        return f"⚠️ 요청 모델 {requested} 대신 {used or '다른 모델'}(으)로 생성했습니다."

    kind = str(reason.get("kind") or "other")
    status = reason.get("status")
    code = reason.get("code")
    failed = _model_label(reason.get("failed_model")) or requested
    phrase = _FALLBACK_KIND_TEXT.get(kind, _FALLBACK_KIND_TEXT["other"])
    target = used or "다른 모델"

    if failed and failed == target:
        # 같은 모델의 다른 키로 넘어간 경우 (모델 폴백 아님).
        text = (f"⚠️ {failed}{phrase}, 같은 모델의 다른 키로 "
                f"자동 전환되었습니다.")
    else:
        text = f"⚠️ {failed}{phrase} {target}(으)로 자동 전환되었습니다."

    detail = _token_detail(status, code, attempts, key_count, keys_tried)
    if detail:
        text += f" ({detail})"
    return text


def _token_detail(status, code, attempts, key_count, keys_tried) -> str:
    """'시도 3회 · 키 2개' 같은 부가 정보 한 토막 (없으면 빈 문자열)."""
    parts = []
    try:
        n_att = len(attempts) if attempts is not None else None
    except TypeError:
        n_att = None
    if n_att:
        parts.append(f"시도 {n_att}회")
    if status is not None or code:
        tag = f"{status} {code}".strip()
        if tag:
            parts.append(tag)
    if key_count:
        parts.append(f"키 {key_count}개" + (f" 중 {keys_tried}개 시도" if keys_tried else ""))
    return " · ".join(parts)


def format_execution_summary(execution: dict | None) -> str:
    """5단계 '실행' 메타 한 줄 (4차 ③).

    예: "요청 gemma-3-12b-it 실패(429 RESOURCE_EXHAUSTED) →
        gemini-3.5-flash-lite 폴백 · 시도 3회/키 1개".

    사유가 없는 구버전 기록은 기존 문구("폴백 키 사용 (시작 키 인덱스 N)")를
    유지한다 — 필드가 없다고 빈 줄을 남기지 않는다.
    """
    execution = execution or {}
    reason = execution.get("fallback_reason")
    if not isinstance(reason, dict) or not reason:
        return ("폴백 키 사용 "
                f"(시작 키 인덱스 {execution.get('key_start_index')})")
    requested = _model_label(reason.get("requested_model"))
    failed = _model_label(reason.get("failed_model")) or requested
    used = _model_label(execution.get("used_model"))
    status = reason.get("status")
    code = reason.get("code")
    tag = f"{status} {code}".strip() if (status is not None or code) else "사유 미상"
    n_att = len(execution.get("attempts") or [])
    key_count = execution.get("key_count") or 0
    n_keys = len({a.get("key_index") for a in (execution.get("attempts") or [])
                  if isinstance(a, dict) and a.get("key_index") is not None})
    head = f"요청 {requested or failed} 실패({tag})"
    body = f" → {used} 폴백" if used and used != failed else " → 같은 모델 다른 키"
    tail = f" · 시도 {n_att}회"
    if key_count:
        tail += f"/키 {key_count}개" + (f" 중 {n_keys}개 시도" if n_keys else "")
    return head + body + tail

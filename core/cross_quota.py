"""관심도 × 이념 성향 교차 쿼터 (2차 캘리브레이션 C3 — 피주임).

C2는 정치 관심도 축만 넣어 Q2 정당 지지도 1순위가 역전됐다
(민주 27.0% : 국힘 31.3%, 실제 37 : 30). 원인은 이념 축 없이 정당 선택을
LLM 사전확률에 맡긴 것이므로, C3는 **주관적 이념 성향(진보/중도/보수)** 축을
관심도와 교차 쿼터로 건다.

기준 분포 원칙:
- 정당 지지도를 성향 대용으로 쓰지 않는다. Q2 정당 지지도는 벤치마크
  검증 대상이므로 사전 성향으로 넣으면 타겟 누수(과적합)다.
- 두 주변분포는 **외부 조사**에서 가져온다.
    관심도: 한국복지패널 2024 정치 관심도 5점 분포(3수준 합산)
    이념  : 한국행정연구원 「2025년 사회통합실태조사」 주관적 이념 성향
- 결합 구조(오즈비)는 기존 공개 주간 여론조사 실측 경향에서 가져온다:
  고관심층에서 진보 ≥ 보수 > 중도, 저관심층에 중도·유보가 집중.
  C2처럼 고관심이 보수 41 : 진보 35로 역전되지 않는다.
- 결합분포는 IPF(반복 비례 배분, raking)로 만든다. 두 주변분포를 정확히
  재현하면서 seed의 상호작용 구조를 유지한다.

설계 원칙:
- 순수 함수. 입력 dict/배열을 수정하지 않고 난수를 쓰지 않는다.
- 셀 최소 인원 가드: 300명에서 9셀 중 일부가 너무 작아지면(예: 16명 미만)
  교차 쿼터가 개별 셀 강제가 되어 오차가 커진다. 가드는 결합분포를
  독립(행×열) 쪽으로 **최소한만** 당겨 셀을 키우고, 당긴 비율을 남긴다
  (5단계에 "완화"로 표시하기 위한 값).
"""

from __future__ import annotations

from config import POLITICAL_INTEREST_DIST

# ---------------------------------------------------------------------------
# 축 정의
# ---------------------------------------------------------------------------
IDEOLOGY_LEVELS = ("진보", "중도", "보수")

# config.POLITICAL_INTEREST_DIST의 키 순서에 의존하지 않도록 고정 순서를 쓴다.
INTEREST_LEVELS = ("높음", "보통", "낮음")

IDEOLOGY_SOURCE = (
    "한국행정연구원 2025년 사회통합실태조사 주관적 이념 성향"
    "(진보 27.1 / 중도 43.4 / 보수 29.6, 2026-07 발표, 보도 경유 확인)"
)

INTEREST_SOURCE = (
    "한국복지패널 2024 정치 관심도 5점 분포(3수준 합산, 보도 경유 확인)"
)

JOINT_SOURCE = (
    "IPF(래킹) 결합 — 주변분포는 위 두 조사, 결합 구조는 기존 공개 주간 여론조사 "
    "실측 경향(고관심 진보 ≥ 보수 > 중도, 저관심 중도·유보 집중)"
)

# 이념 주변분포 (한국행정연구원 2025 사회통합실태조사, %).
IDEOLOGY_DIST = {"진보": 27.1, "중도": 43.4, "보수": 29.6}

# 결합 구조 seed (오즈). 실제 값이 아니라 구조만 담는다 — IPF가 주변분포를
# 맞추면서 이 상호작용 구조를 보존한다. 값은 고관심층의 기존 조사 실측 경향
# (진보 35 ≥ 보수 30 > 중도 26)과 저관심층의 중도 집중을 상대 비율로 옮긴 것.
SEED_ODDS = {
    "높음": {"진보": 35.0, "중도": 26.0, "보수": 30.0},
    "보통": {"진보": 24.0, "중도": 38.0, "보수": 30.0},
    "낮음": {"진보": 18.0, "중도": 55.0, "보수": 22.0},
}

IPF_ITERATIONS = 500
IPF_TOLERANCE = 1e-10

# 300명 기준 셀 최소 인원 기본값. 이보다 작은 셀이 생기면 가드가 완화한다.
DEFAULT_MIN_CELL = 15


def _normalize_weights(d: dict[str, float]) -> dict[str, float]:
    total = sum(max(0.0, float(v)) for v in d.values())
    if total <= 0:
        raise ValueError("분포 합이 0입니다.")
    return {k: max(0.0, float(v)) / total for k, v in d.items()}


def interest_marginal() -> dict[str, float]:
    """관심도 주변분포(정규화). config의 3수준 분포를 그대로 쓴다."""
    missing = [k for k in INTEREST_LEVELS if k not in POLITICAL_INTEREST_DIST]
    if missing:
        raise ValueError(f"관심도 분포에 없는 수준: {missing}")
    return _normalize_weights(
        {k: POLITICAL_INTEREST_DIST[k] for k in INTEREST_LEVELS})


def ideology_marginal() -> dict[str, float]:
    """이념 성향 주변분포(정규화)."""
    return _normalize_weights(
        {k: IDEOLOGY_DIST[k] for k in IDEOLOGY_LEVELS})


def ipf(seed: list[list[float]], row: list[float], col: list[float],
        iterations: int = IPF_ITERATIONS,
        tolerance: float = IPF_TOLERANCE) -> list[list[float]]:
    """반복 비례 배분(Furness/IPF). 행·열 주변분포를 동시에 맞춘다.

    Args:
        seed:  행 × 열 양수 행렬 (초기 오즈).
        row:   행 주변분포 (합 1로 정규화해서 쓴다).
        col:   열 주변분포 (합 1로 정규화해서 쓴다).
        iterations: 최대 반복.
        tolerance: 수렴 판정(주변분포 최대 오차).

    Returns:
        행·열 주변분포가 맞춰진 행렬. 합은 1.
    """
    if len(seed) != len(row) or any(len(r) != len(col) for r in seed):
        raise ValueError("seed 크기와 주변분포 길이가 맞지 않습니다.")
    if any(v <= 0 for r in seed for v in r):
        raise ValueError("seed는 모두 양수여야 합니다.")
    m = [[float(v) for v in r] for r in seed]
    r_tot = sum(float(v) for v in row)
    c_tot = sum(float(v) for v in col)
    if r_tot <= 0 or c_tot <= 0:
        raise ValueError("주변분포 합이 0입니다.")
    row_n = [float(v) / r_tot for v in row]
    col_n = [float(v) / c_tot for v in col]

    for _ in range(iterations):
        # 행 맞추기
        for i in range(len(m)):
            s = sum(m[i])
            if s <= 0:
                raise ValueError("IPF 도중 0 행이 생겼습니다.")
            f = row_n[i] / s
            m[i] = [v * f for v in m[i]]
        # 열 맞추기
        for j in range(len(col_n)):
            s = sum(m[i][j] for i in range(len(m)))
            if s <= 0:
                raise ValueError("IPF 도중 0 열이 생겼습니다.")
            f = col_n[j] / s
            for i in range(len(m)):
                m[i][j] *= f
        # 수렴 판정
        err = max(
            max(abs(sum(m[i]) - row_n[i]) for i in range(len(m))),
            max(abs(sum(m[i][j] for i in range(len(m))) - col_n[j])
                for j in range(len(col_n))),
        )
        if err < tolerance:
            break
    return m


def build_joint(seed: dict[str, dict[str, float]] | None = None) -> dict[str, dict[str, float]]:
    """관심도 × 이념 결합분포를 만든다.

    Args:
        seed: {관심도: {이념: 오즈}}. None이면 SEED_ODDS.

    Returns:
        {관심도: {이념: 비율}} — 행 합 = 관심도 주변분포, 열 합 = 이념 주변분포,
        전체 합 1.
    """
    src = seed if seed is not None else SEED_ODDS
    row = interest_marginal()
    col = ideology_marginal()
    seed_matrix = [[float(src[i][j]) for j in IDEOLOGY_LEVELS]
                   for i in INTEREST_LEVELS]
    fitted = ipf(seed_matrix, [row[i] for i in INTEREST_LEVELS],
                 [col[j] for j in IDEOLOGY_LEVELS])
    return {
        i: {j: fitted[a][b] for b, j in enumerate(IDEOLOGY_LEVELS)}
        for a, i in enumerate(INTEREST_LEVELS)
    }


# 모듈 로드 시 한 번 계산한다(결정적·저비용). 값이 필요하면 이 상수를 쓴다.
CROSS_QUOTA = build_joint()


def _flatten(dist: dict[str, dict[str, float]]) -> dict[tuple[str, str], float]:
    return {(i, j): float(dist[i][j])
            for i in INTEREST_LEVELS for j in IDEOLOGY_LEVELS}


def _unflatten(flat: dict[tuple[str, str], float]) -> dict[str, dict[str, float]]:
    return {i: {j: float(flat[(i, j)]) for j in IDEOLOGY_LEVELS}
            for i in INTEREST_LEVELS}


def independent_joint() -> dict[str, dict[str, float]]:
    """관심도·이념이 독립인 결합분포(행×열). 가드·검정의 기준선."""
    row = interest_marginal()
    col = ideology_marginal()
    return {i: {j: row[i] * col[j] for j in IDEOLOGY_LEVELS}
            for i in INTEREST_LEVELS}


def blend_toward_independence(dist: dict[str, dict[str, float]],
                              t: float) -> dict[str, dict[str, float]]:
    """결합분포를 독립분포 쪽으로 t만큼 당긴다 (0=그대로, 1=완전 독립).

    주변분포는 그대로 유지된다(둘 다 같은 주변을 가진 분포의 볼록결합).
    """
    t = min(1.0, max(0.0, float(t)))
    ind = independent_joint()
    return {i: {j: (1 - t) * float(dist[i][j]) + t * ind[i][j]
                for j in IDEOLOGY_LEVELS} for i in INTEREST_LEVELS}


def apply_cell_guard(dist: dict[str, dict[str, float]], n: int,
                     min_cell: int = DEFAULT_MIN_CELL,
                     steps: int = 101) -> tuple[dict[str, dict[str, float]], dict]:
    """셀 최소 인원 가드. n명 배분에서 최소 셀이 min_cell 미만이면
    결합분포를 독립 쪽으로 필요한 만큼만 당긴다.

    Args:
        dist: 결합분포(합 1).
        n: 배분 인원.
        min_cell: 셀 최소 인원.
        steps: 탐색 단계 수(0~1 사이 t를 이 수만큼 나눠 찾는다).

    Returns:
        (adjusted_dist, info)
        info: {"adjusted": bool, "t": float, "min_cell_before": int,
               "min_cell_after": int, "min_cell_target": int}
    """
    if n <= 0:
        raise ValueError("n은 양수여야 합니다.")

    def min_count(d: dict[str, dict[str, float]]) -> float:
        return min(round(float(d[i][j]) * n, 6)
                   for i in INTEREST_LEVELS for j in IDEOLOGY_LEVELS)

    before = min_count(dist)
    if before >= min_cell:
        return _unflatten(_flatten(dist)), {
            "adjusted": False, "t": 0.0,
            "min_cell_before": int(round(before)),
            "min_cell_after": int(round(before)),
            "min_cell_target": int(min_cell),
        }

    best = dist
    best_t = 0.0
    for k in range(steps):
        t = k / (steps - 1) if steps > 1 else 1.0
        cand = blend_toward_independence(dist, t)
        if min_count(cand) >= min_cell:
            best, best_t = cand, t
            break
        best, best_t = cand, t
    after = min_count(best)
    return _unflatten(_flatten(best)), {
        "adjusted": True, "t": round(best_t, 4),
        "min_cell_before": int(round(before)),
        "min_cell_after": int(round(after)),
        "min_cell_target": int(min_cell),
    }


def cell_counts(dist: dict[str, dict[str, float]], n: int,
                min_cell: int | None = None) -> dict[str, dict[str, int]]:
    """결합분포 → 정수 셀 인원(최대잔여법). 합은 정확히 n.

    min_cell이 주어지면 apply_cell_guard를 먼저 적용한다.
    """
    if n <= 0:
        raise ValueError("n은 양수여야 합니다.")
    d = dist
    if min_cell is not None:
        d, _ = apply_cell_guard(dist, n, min_cell)
    flat = _flatten(d)
    raw = {k: v * n for k, v in flat.items()}
    floors = {k: int(v) for k, v in raw.items()}
    remain = n - sum(floors.values())
    order = sorted(raw, key=lambda k: (raw[k] - floors[k], -IDEOLOGY_LEVELS.index(k[1])),
                   reverse=True)
    for k in order[:remain]:
        floors[k] += 1
    return {i: {j: floors[(i, j)] for j in IDEOLOGY_LEVELS}
            for i in INTEREST_LEVELS}


def level_caps() -> dict[str, dict[str, float]]:
    """셀별 (관심도, 이념) 한 쌍을 그대로 돌려주는 편의 함수 —
    생성 파이프라인에서 쿼터 dict로 바로 쓰기 위한 형태.
    """
    return {f"{i}×{j}": {"관심도": i, "이념": j, "비율": round(v * 100, 2)}
            for i in INTEREST_LEVELS for j, v in CROSS_QUOTA[i].items()}

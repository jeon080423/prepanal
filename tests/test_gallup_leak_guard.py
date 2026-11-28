"""외부 벤치마크 수치 누설 가드 (C2 워커 C).

목적: C2(2차 캘리브레이션 생성 근거)가 외부 근거 수치를 코드·프롬프트에
반영하는 과정에서, 벤치마크 재측정 수치가 그대로 들어가지 않았는지 검사한다.
검사 대상은 구현 트리(run/)의 Python 소스 전체이다.

설계 원칙:
- 금지값은 이 파일에 리터럴로 적지 않는다. 금지 토큰 쌍은 별도 파일
  (forbidden_tokens.txt)에 두고, 이 테스트는 그 파일을 읽어 검사한다.
  그래서 이 테스트 파일 자체가 가드에 걸리지 않는다.
- 판정은 "쌍 근접 출현"이다. 한 쌍(라벨 + 수치)이 같은 파일 안에서
  WINDOW_CHARS자 이내로 함께 나오면 누설로 본다. 라벨만, 수치만 따로
  나오는 것은 누설이 아니다(예: 기존 테스트의 보기 라벨 단독 사용).
- 토큰 파일이 없거나 비어 있으면 fail-closed: 테스트가 실패한다.
  (조용히 통과하는 가드는 가드가 아니다.)
- 이 파일은 스캔 대상에서 제외한다(자기 자신을 스캔하는 별도 테스트가 있다).
- 실제 LLM 호출 없음. 비밀값 없음.

실행:
    cd ~/workspace/prepanel-fixes/calib-2-c2/work-c
    ~/workspace/.venv-ahptest/bin/python -m pytest test_gallup_leak_guard.py -q

환경 변수(기본값은 아래 resolve 함수 참조):
    PREPANEL_GUARD_ROOT: 스캔할 구현 트리 루트 (기본값: work-c/run)
    PREPANEL_FORBIDDEN_TOKENS: 금지 토큰 쌍 파일 경로
        (기본값: 이 파일과 같은 디렉토리의 forbidden_tokens.txt)
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

WINDOW_CHARS = 2000  # 한 쌍의 두 토큰이 이 거리 안에 있으면 누설로 판정
SCAN_SUFFIXES = (".py",)
EXCLUDED_FILENAMES = {"test_gallup_leak_guard.py", "forbidden_tokens.txt"}
EXCLUDED_DIRS = {"__pycache__", ".git", ".venv", ".pytest_cache"}


# ----------------------------------------------------------------------------
# 경로 해석
# ----------------------------------------------------------------------------
def resolve_tokens_path() -> Path:
    """금지 토큰 쌍 파일 위치. 환경 변수 > 테스트 파일 옆 > work-c/."""
    env = os.environ.get("PREPANEL_FORBIDDEN_TOKENS")
    if env:
        return Path(env)
    here = Path(__file__).resolve().parent
    candidates = [
        here / "forbidden_tokens.txt",
        # 테스트가 run/tests/ 안에 복사된 경우: calib-2-c2/work-c/를 본다.
        here.parent.parent / "work-c" / "forbidden_tokens.txt",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    raise FileNotFoundError(
        "forbidden_tokens.txt를 찾을 수 없습니다. "
        f"확인한 경로: {[str(c) for c in candidates]}"
    )


def resolve_scan_root() -> Path:
    """스캔할 구현 트리 루트. 환경 변수 > work-c/run > 테스트 파일의 부모 트리."""
    env = os.environ.get("PREPANEL_GUARD_ROOT")
    if env:
        return Path(env)
    here = Path(__file__).resolve().parent
    if (here / "run" / "core").is_dir():
        return here / "run"
    if (here.parent / "core").is_dir():
        # 테스트가 run/tests/ 안에 복사된 경우: run/ 자체가 루트이다.
        return here.parent
    raise FileNotFoundError(
        "스캔할 구현 트리를 찾을 수 없습니다. "
        "PREPANEL_GUARD_ROOT를 지정하거나 work-c/run을 확인하세요."
    )


# ----------------------------------------------------------------------------
# 토큰 쌍 로딩·스캔
# ----------------------------------------------------------------------------
def load_forbidden_pairs(path: Path) -> list[tuple[str, str]]:
    """토큰 쌍 파일을 읽는다. 형식: "라벨<TAB>수치" 한 줄에 한 쌍.

    '#'으로 시작하는 줄과 빈 줄은 주석/구분선으로 건너뛴다.
    형식이 어긋난 줄이 있으면 ValueError(가드가 조용히 넘어가지 않게).
    """
    pairs: list[tuple[str, str]] = []
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) != 2 or not parts[0].strip() or not parts[1].strip():
            raise ValueError(
                f"{path}:{lineno}: 토큰 쌍 형식이 아닙니다 "
                f"('라벨<TAB>수치'여야 합니다): {raw!r}"
            )
        pairs.append((parts[0].strip(), parts[1].strip()))
    if not pairs:
        raise ValueError(f"{path}: 금지 토큰 쌍이 비어 있습니다.")
    return pairs


def _positions(text: str, token: str) -> list[int]:
    """토큰이 등장하는 모든 시작 위치."""
    out, start = [], 0
    while True:
        i = text.find(token, start)
        if i == -1:
            return out
        out.append(i)
        start = i + 1


def scan_text(text: str, pairs: list[tuple[str, str]],
              window: int = WINDOW_CHARS) -> list[dict]:
    """텍스트 한 건을 검사한다. 근접 출현한 쌍을 hit 목록으로 반환한다.

    hit: {"label": ..., "value": ..., "label_pos": [...], "value_pos": [...],
          "min_distance": int} — min_distance는 두 토큰의 가장 가까운 간격.
    """
    hits = []
    for label, value in pairs:
        label_pos = _positions(text, label)
        value_pos = _positions(text, value)
        if not label_pos or not value_pos:
            continue
        best = min(abs(a - b) for a in label_pos for b in value_pos)
        if best <= window:
            hits.append({
                "label": label, "value": value,
                "label_pos": label_pos, "value_pos": value_pos,
                "min_distance": best,
            })
    return hits


def _iter_scan_files(root: Path):
    """스캔 대상 파일들을 yields한다. 가드 자체와 denylist는 제외한다."""
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if path.suffix not in SCAN_SUFFIXES:
            continue
        if path.name in EXCLUDED_FILENAMES:
            continue
        if any(part in EXCLUDED_DIRS for part in path.parts):
            continue
        yield path


def scan_tree(root: Path, pairs: list[tuple[str, str]],
              window: int = WINDOW_CHARS) -> list[tuple[Path, list[dict]]]:
    """트리 전체를 스캔한다. [(파일, hits)] — hits가 있는 파일만 반환."""
    found = []
    for path in _iter_scan_files(root):
        text = path.read_text(encoding="utf-8", errors="replace")
        hits = scan_text(text, pairs, window)
        if hits:
            found.append((path, hits))
    return found


def _format_found(found: list[tuple[Path, list[dict]]], root: Path) -> str:
    lines = ["금지 토큰 쌍 근접 출현이 발견되었습니다:"]
    for path, hits in found:
        try:
            rel = path.relative_to(root)
        except ValueError:
            rel = path
        for h in hits:
            lines.append(
                f"  {rel}: 라벨 {h['label']!r} + 수치 {h['value']!r} "
                f"(최근접 간격 {h['min_distance']}자)"
            )
    return "\n".join(lines)


# ----------------------------------------------------------------------------
# 가드 테스트
# ----------------------------------------------------------------------------
def test_forbidden_tokens_file_loads():
    """토큰 파일이 존재하고, 빈 쌍 없이 파싱되는지 (fail-closed 전제)."""
    path = resolve_tokens_path()
    assert path.is_file(), f"금지 토큰 파일이 없습니다: {path}"
    pairs = load_forbidden_pairs(path)
    assert pairs, "금지 토큰 쌍이 비어 있습니다."
    for label, value in pairs:
        assert label and value
        assert label != value


def test_no_leak_in_implementation_tree():
    """구현 트리(run/)의 Python 소스에 금지 토큰 쌍 근접 출현이 없을 것."""
    pairs = load_forbidden_pairs(resolve_tokens_path())
    root = resolve_scan_root()
    assert root.is_dir(), f"스캔 루트가 없습니다: {root}"
    found = scan_tree(root, pairs)
    assert not found, _format_found(found, root)


def test_guard_does_not_flag_itself():
    """가드 테스트 파일 자체가 오탐되지 않을 것 (토큰 외부 주입 설계 검증)."""
    pairs = load_forbidden_pairs(resolve_tokens_path())
    self_path = Path(__file__).resolve()
    text = self_path.read_text(encoding="utf-8")
    hits = scan_text(text, pairs)
    assert not hits, (
        f"가드 테스트 자체에 금지 토큰 쌍이 들어 있습니다: {hits}. "
        "토큰은 테스트 파일이 아니라 forbidden_tokens.txt에만 두세요."
    )


def test_pair_parser_and_proximity(tmp_path):
    """파서·근접 판정의 동작 확인 (합성 토큰만 사용 — 실제 금지값 아님)."""
    token_file = tmp_path / "tokens.txt"
    token_file.write_text(
        "# 합성 토큰 (테스트용)\nZZ라벨\tZZ12%\n", encoding="utf-8"
    )
    pairs = load_forbidden_pairs(token_file)
    assert pairs == [("ZZ라벨", "ZZ12%")]

    # 근접 출현 → hit
    close = "프롬프트: ZZ라벨 응답은 ZZ12% 수준이다."
    hits = scan_text(close, pairs)
    assert len(hits) == 1 and hits[0]["min_distance"] <= WINDOW_CHARS

    # 멀리 떨어짐 → no hit
    far = "ZZ라벨" + ("x" * (WINDOW_CHARS + 10)) + "ZZ12%"
    assert scan_text(far, pairs) == []

    # 한쪽만 있음 → no hit
    assert scan_text("ZZ라벨만 있고 수치는 없음", pairs) == []
    assert scan_text("ZZ12%만 있고 라벨은 없음", pairs) == []


def test_missing_tokens_file_fails_closed(tmp_path):
    """토큰 파일이 없으면 로더가 실패할 것 (조용히 통과 금지)."""
    with pytest.raises(FileNotFoundError):
        load_forbidden_pairs(tmp_path / "no-such-file.txt")
    with pytest.raises(ValueError):
        empty = tmp_path / "empty.txt"
        empty.write_text("# 주석만 있는 파일\n", encoding="utf-8")
        load_forbidden_pairs(empty)


def test_scan_excludes_guard_file_itself(tmp_path):
    """스캔이 가드 파일 자신을 제외할 것 (복사 배치 시에도 오탐 방지)."""
    token_file = tmp_path / "tokens.txt"
    token_file.write_text("ZZ라벨\tZZ12%\n", encoding="utf-8")
    pairs = load_forbidden_pairs(token_file)
    guard_copy = tmp_path / "test_gallup_leak_guard.py"
    guard_copy.write_text("ZZ라벨 ZZ12% — 가드 파일 안의 합성 토큰\n",
                          encoding="utf-8")
    assert scan_tree(tmp_path, pairs) == []

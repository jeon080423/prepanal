"""앵커 일관성 진단 (2차 캘리브레이션 C3 — 피주임).

C3 2026-11-20 조사 재현 실행에서 개인 수준 정치 일관성이 깨져 있었다.
- 국힘 지지자(99명)의 31.3%가 "대통령 잘하고 있다", 56.6%가 "여당 후보 다수 당선"
- 민주 지지자(87명)의 총선 응답은 여당 42.5 : 야당 42.5

원인은 문항별 확률을 따로 뽑아 **개별 독립 샘플링**하는 구조다. 앵커(지지정당)
답변을 프롬프트에 넣어도(conditional 전략, 20배치×3호출) 개인 수준 결합이
생기지 않는다.

이 모듈은 그 상태를 **재는** 도구다. 응답을 고치거나 버리지 않는다.
이유:
- 실제 조사에서도 불일치는 존재한다(2026-11-20 조사 실측: 국힘 지지층 89%가 야당 승리
  기대 → 11%는 반대). 하드 필터는 이 정상 꼬리를 0으로 만들어 분포를 왜곡한다.
- 위반 건을 "재추출"로 고치려면 목표 조건부 확률이 필요한데, 그것을 벤치마크
  실측에서 가져오면 타겟 누설이다.
그래서 C3 1차는 계측만 하고, 5단계/엑셀에 "앵커 불일치율"로 표시한다.
생성 단계의 개선(정치 블록 공동 추출 등)은 별도 과제로 둔다.

사용:
    rules = build_rules([
        {"anchor_qid": "Q2", "anchor_values": ["국민의힘"],
         "target_qid": "Q1", "incoherent_values": ["잘하고 있다"],
         "label": "국힘 지지 + 대통령 직무 긍정"},
    ])
    v = find_violations(row, rules)
    summary = violation_summary(rows, rules)
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ConsistencyRule:
    """앵커-대상 문항 사이의 '드문 조합' 규칙.

    anchor_qid의 답이 anchor_values에 속하는 응답자가 target_qid에서
    incoherent_values 중 하나를 고르면 불일치로 센다.
    """
    anchor_qid: str
    anchor_values: tuple[str, ...]
    target_qid: str
    incoherent_values: tuple[str, ...]
    label: str = ""
    severity: str = "warn"   # "warn" | "info" (진단 표시용)

    def matches(self, answers: dict) -> bool:
        a = str(answers.get(self.anchor_qid, ""))
        t = str(answers.get(self.target_qid, ""))
        return a in self.anchor_values and t in self.incoherent_values


def build_rules(specs: list[dict]) -> list[ConsistencyRule]:
    """dict 목록 → ConsistencyRule 목록. 필수 키가 빠지면 ValueError."""
    rules = []
    for i, spec in enumerate(specs):
        for key in ("anchor_qid", "anchor_values", "target_qid", "incoherent_values"):
            if key not in spec:
                raise ValueError(f"규칙 {i}: '{key}' 가 없습니다.")
        rules.append(ConsistencyRule(
            anchor_qid=str(spec["anchor_qid"]),
            anchor_values=tuple(str(v) for v in spec["anchor_values"]),
            target_qid=str(spec["target_qid"]),
            incoherent_values=tuple(str(v) for v in spec["incoherent_values"]),
            label=str(spec.get("label", "")),
            severity=str(spec.get("severity", "warn")),
        ))
    return rules


def find_violations(answers: dict, rules: list[ConsistencyRule]) -> list[ConsistencyRule]:
    """한 응답자에서 걸린 규칙 목록(입력 순서 유지)."""
    return [r for r in rules if r.matches(answers)]


def violation_summary(rows: list[dict], rules: list[ConsistencyRule]) -> dict:
    """응답자 목록 → 규칙별 불일치 건수·비율 + 전체 요약.

    Returns:
        {
          "n": int,
          "규칙별": [{"규칙": label, "건수": int, "비율": float}, ...],
          "불일치 응답자": int,     # 하나 이상 걸린 응답자 수
          "불일치율": float,        # 불일치 응답자 / n
          "규칙당 평균 걸림": float,
        }
    """
    n = len(rows)
    if n == 0:
        return {"n": 0, "규칙별": [], "불일치 응답자": 0, "불일치율": 0.0,
                "규칙당 평균 걸림": 0.0}
    per_rule = {r: 0 for r in rules}
    flagged_rows = 0
    total_hits = 0
    for row in rows:
        hits = find_violations(row, rules)
        if hits:
            flagged_rows += 1
            total_hits += len(hits)
            for r in hits:
                per_rule[r] += 1
    return {
        "n": n,
        "규칙별": [{"규칙": r.label or f"{r.anchor_qid}→{r.target_qid}",
                    "건수": per_rule[r],
                    "비율": round(per_rule[r] / n * 100, 2)}
                   for r in rules],
        "불일치 응답자": flagged_rows,
        "불일치율": round(flagged_rows / n * 100, 2),
        "규칙당 평균 걸림": round(total_hits / n, 3),
    }

"""청소년 모드 프롬프트 변형 블록 (이슈 #32) — 순수 데이터·함수, IO 없음.

청소년 모드 4단계 분포추출 프롬프트 뒤에 붙이는 실험용 블록 A/B/C를
데이터로만 둔다. 블록을 붙이는 곳은 `core/strategies.build_dist_prompt`
한 곳뿐이고, 성인 모드에는 절대 붙지 않는다(문자열 바이트 동일 — 테스트로 고정).

문구 원칙 (설계 §3)
    - **수치 금지** — 진단 수치·문항별 기대 수준·"최상위가 과반" 같은
      서술을 넣지 않는다. 숫자 문자 자체를 쓰지 않는다.
    - **문항 중립** — 특정 문항·보기 라벨을 인용하지 않는다. 위치 표현
      ("맨 위 보기", "보기가 네 개인 문항")만 쓴다.
    - **양방향** — 극단 허용은 긍정만이 아니라 위·아래 양쪽에 같이 쓴다.
    - **문항 유형 비의존** — 같은 4점 척도 문항도 파서 상태에 따라
      single/likert로 들어온다(이슈 #28). '리커트' 같은 유형 이름에
      기대는 지시를 쓰지 않는다.
    - **후처리 금지** — 이 블록은 프롬프트에만 관여한다. 확률·응답을
      사후에 재척도화하지 않는다.

세 안의 구성
    A  자기보고 극단 허용      (M1 겸손 편향 · M2 극단 상한 · M4 부정 기저율)
    B  척도 앵커·톤 보정        (M3 척도 오독 · M2 · 문항 간 분화)
    C  A + B + 장면 근거        (M4·개인차를 가장 직접 겨냥)

`off`는 기준선(현행)이며 블록이 비어 있다.

장면 생성 2단계 (이슈 #34)
    `SA`는 A 블록을 **한 글자도 고치지 않고** 유지한 채, 분포추출 전에
    그 학생의 하루 장면을 LLM으로 1단계 생성해 프로필에 붙이고
    (`YOUTH_PROMPT_SCENE_GEN`·`build_scene_prompt`), 2단계 프롬프트에
    "장면은 이 학생의 구체적 경험이므로 근거로 삼아도 된다"는 화해 문구를
    1줄 더한다(`YOUTH_PROMPT_SCENE_USE`). 장면은 배치 1콜이며 rng를 쓰지 않는다.

1단계 원칙 보완 (이슈 #36)
    원칙의 큰 사건 창작 금지는 그대로 두고, **가정 내 잔소리·언성·무시·다툼
    같은 일상적 마찰은 있을 수 있다**는 문구를 1줄 덧붙인다. 금지가 극단
    사건에만 걸리고 일상의 마찰까지 평탄화하지 않게 하는 것이 목적이다.
"""

from __future__ import annotations

# 변형 이름 상수 — 문자열을 여기저기 흩어 쓰지 않는다.
YOUTH_PROMPT_VARIANT_OFF = "off"
YOUTH_PROMPT_VARIANT_DEFAULT = YOUTH_PROMPT_VARIANT_OFF

# ---------------------------------------------------------------------------
# 공통 접두 (세 안 모두) — 프로필 축의 뜻만 알려 준다.
# ---------------------------------------------------------------------------
YOUTH_PROMPT_SHARED = """[청소년 프로필 축 읽기]
- 프로필의 '학업성적'은 성적 수준, '경제적 수준'은 가정 형편, '가족유형'은 함께 사는 사람의 구성입니다.
  이 프로필에는 직업이 없으므로 직업을 전제로 추정하지 마세요."""

# ---------------------------------------------------------------------------
# A안 — 자기보고 극단 허용
# ---------------------------------------------------------------------------
YOUTH_PROMPT_A = """[청소년 모드 — 응답 태도]
이 프로필의 학생은 이름 없이 혼자 적는 자기기입식 설문에 답합니다. 시험이나 평가가 아니고, 누가 보거나 점수를 매기지 않습니다.
- 자기 경험을 실제보다 낮추어 적을 이유가 없습니다. 겸손하게 한 단계 아래 보기를 고르거나, 남들이 어떻게 볼지를 생각해 답을 깎지 않습니다.
- 척도의 맨 위 보기와 맨 아래 보기는 '특별한 사건이 있어야 고르는 보기'가 아닙니다. 일상이 대체로 그렇다면 맨 위 보기를, 대체로 그렇지 않다면 맨 아래 보기를 주저 없이 고릅니다.
- 가운데에 있는 '~편이다' 보기는 어느 쪽인지 애매할 때 쓰는 자리가 아닙니다. 긍정과 부정이 실제로 섞여 있을 때 씁니다. 애매하다는 이유로 가운데 보기에 확률을 몰아주지 마세요.
- 프로필에 없는 집단 사정을 미리 전제하지 마세요. 가족유형·경제적 수준·학업성적에서 어려움이 드러나지 않는 학생에게 어려움을 전제한 확률을 배분하지 않습니다.
- 요청하는 확률분포는 '이 학생이 어느 보기를 고를지에 대한 당신의 확신'이 아니라 '이런 조건의 학생들이 실제로 나누어 갖는 몫'입니다. 확신이 없어도 한 보기에 큰 확률을 주어도 됩니다."""

# ---------------------------------------------------------------------------
# B안 — 척도 앵커·톤 보정 (문항 간 분화가 핵심)
# ---------------------------------------------------------------------------
YOUTH_PROMPT_B = """[청소년 모드 — 척도 읽기]
- 보기가 네 개인 문항에는 '보통' 보기가 없습니다. 긍정 두 단계와 부정 두 단계뿐입니다. 그래서 '~편이다'는 어중간한 자리가 아니라 '그런 쪽에 가깝다'는 뜻이고, '매우 ~'는 특별한 때가 아니라 '거의 늘 그렇다'는 뜻입니다.
- 맨 아래 보기는 아주 드문 예외가 아니라, 그런 일이 거의 없이 지낼 때 고릅니다.
- 문항이 묻는 장면마다 학생의 경험이 다릅니다. 프로필의 축(학교급·학년·지역·가족유형·학업성적·경제적 수준)을 그 장면에 대입해 경험을 먼저 정하고, 그 다음에 보기별 확률을 정하세요.
- 한 문항에서 정한 분포를 다른 문항에 그대로 옮기지 마세요. 문항마다 장면이 다르면 분포도 달라야 합니다."""

# ---------------------------------------------------------------------------
# C안 추가분 — 장면 근거 (C = 공통 + A + B + 아래)
# ---------------------------------------------------------------------------
YOUTH_PROMPT_C_SCENE = """[청소년 모드 — 장면 근거]
- 학생마다 그 학생의 하루를 한두 문장으로 떠올리세요(누가, 어떤 말과 태도로 대하는지). 같은 학교급·같은 성적이라도 가족유형·경제적 수준·지역에 따라 장면이 다릅니다.
- 그 장면을 근거로 문항마다 분포를 만드세요. 근거 없이 '요즘 청소년은 대체로 이렇다'는 일반 인상으로 채우지 마세요."""


# ---------------------------------------------------------------------------
# 장면 생성 2단계 (이슈 #34) — 1단계 장면 작성 원칙
# ---------------------------------------------------------------------------
# 1단계 출력은 **분포가 아니라 경험 서술**이다. 확률·보기 이름·문항 번호를
# 쓰지 않게 하고, 큰 사건 창작과 "장면 = 답" 누설을 원칙으로 막는다.
# 문구는 숫자 0건·보기 라벨 0건 (기존 A/B/C와 같은 누설 가드, T-S2).
YOUTH_PROMPT_SCENE_GEN = """당신은 한국 초·중·고 학생의 하루를 짧게 적는 조사 보조자입니다.
아래 각 학생 프로필에 대해, 그 학생이 최근 겪었을 법한 하루를 두세 문장으로 적으세요.

[작성 원칙]
- 프로필의 학교급·학년·지역·가족유형·학업성적·경제적 수준을 그 학생의 생활 조건으로 반영하세요. 초등학생과 고등학생은 등하교·수업·방과후·저녁 시간의 구조가 다릅니다.
- 가정에서 가족이 그 학생의 말을 어떻게 듣고 어떤 말투로 대하는지, 학교에서 교사와 친구가 어떻게 대하는지, 온라인에서 어떤 말을 주고받는지를 일상적인 수준으로 담으세요.
- 사고·질병·이혼·전학·폭력·학대 같은 큰 사건을 억지로 지어내지 마세요. 그런 사건 없이 지나가는 하루도 흔합니다.
- 다만 일상의 마찰은 지어낸 사건이 아니라 흔한 경험입니다. 가정에서 잔소리를 듣거나 목소리를 높이는 언성을 듣고, 하는 말을 무시당하거나, 가족과 사소하게 다투는 일은 자연스럽게 있을 수 있으니 장면에서 빼지 마세요. 모든 학생의 하루를 마찰 하나 없는 화목한 장면으로만 적지 말고, 마찰의 정도와 빈도는 그 학생의 조건에 맞게 달리 적으세요.
- 프로필에 없는 직업·질병·형제 수를 만들지 말고, 프로필에 없는 큰 사건도 만들지 마세요.
- 이 학생이 설문 문항에 무엇을 답할지, 어떤 보기를 고를지는 쓰지 마세요. 경험과 상황만 적으세요.
- 장면은 두세 문장으로 짧게 쓰세요.

[출력 형식]
JSON 배열로만 출력하세요. 학생 수와 같은 수의 객체를 프로필 순서대로:
[{"장면": "..."}, ...]"""

# 2단계 추가분 — A 블록 뒤에 붙는 화해 문구 1블록.
# A의 "프로필에 없는 집단 사정을 전제하지 말 것"은 **집단 평균을 상상해
# 넣지 말라**는 뜻이고, 장면은 이 학생 개인의 경험이므로 근거로 써도 된다.
YOUTH_PROMPT_SCENE_USE = """[청소년 모드 — 장면 근거 사용]
- 각 프로필 아래에 그 학생의 하루 장면이 붙어 있습니다. 문항마다 그 장면에 적힌 이 학생의 경험을 먼저 확인하고, 그 경험에 맞는 분포를 만드세요.
- 장면은 이 프로필에서 도출한 이 학생 개인의 구체적 경험이므로 근거로 삼아도 됩니다. 앞에서 '프로필에 없는 집단 사정을 미리 전제하지 말라'고 한 것은 집단 평균을 상상해 넣지 말라는 뜻입니다.
- 장면에 드러난 경험이 문항마다 다르면 분포도 달라야 합니다. 장면과 상관없이 '요즘 청소년은 대체로'라는 일반 인상으로 채우지 마세요."""

# 2단계(장면 생성)를 쓰는 변형 — 이 변형에서만 장면 호출·'장면' 열이 붙는다.
YOUTH_SCENE_VARIANTS: frozenset[str] = frozenset({"SA"})

# 장면 1건 길이 상한 (설계 §2.1 — 2~3문장).
YOUTH_SCENE_MAX_CHARS = 240

# 장면 본문에 들어가면 형식 위반인 토큰. 1단계 출력은 분포가 아니라
# 경험 서술이므로 보기 라벨·확률·판정 용어가 섞이면 누설이다.
# 벤치마크 조사명 같은 업체명은 공개 레포 코드에 리터럴로 적지 않으므로
# 이 목록에도 넣지 않는다(외부 조사 식별자는 비공개 기준 파일에서 다룬다).
YOUTH_SCENE_FORBIDDEN_TOKENS: tuple[str, ...] = (
    "실측", "정답", "목표", "비율", "확률", "홀드아웃",
    "매우 존중", "전혀 존중받지", "존중받는 편", "존중받지 못하는 편",
)

# 1단계 프로필 줄에 명시하는 축 (학교급·학년을 반드시 포함 — T-S9).
SCENE_PROFILE_LABELS: tuple[tuple[str, str], ...] = (
    ("학교급", "학교급"),
    ("학년", "학년"),
    ("성별", "성별"),
    ("지역", "지역"),
    ("가족유형", "가족유형"),
    ("학업성적", "학업성적"),
    ("경제수준", "경제적 수준"),
    ("고교유형", "고교유형"),
)


def _join(*parts: str) -> str:
    """블록 조각을 빈 줄 하나로 잇는다 (부착 위치와 같은 규칙)."""
    return "\n\n".join(p.strip() for p in parts if p and p.strip())


# 등록된 변형 → 블록 본문. off는 기준선이라 블록이 없다(빈 문자열).
YOUTH_PROMPT_BLOCKS: dict[str, str] = {
    YOUTH_PROMPT_VARIANT_OFF: "",
    "A": _join(YOUTH_PROMPT_SHARED, YOUTH_PROMPT_A),
    "B": _join(YOUTH_PROMPT_SHARED, YOUTH_PROMPT_B),
    "C": _join(YOUTH_PROMPT_SHARED, YOUTH_PROMPT_A, YOUTH_PROMPT_B,
               YOUTH_PROMPT_C_SCENE),
    # 2단계(#34): A 블록은 문자 그대로 유지 + 장면 근거 사용 1블록만 추가.
    "SA": _join(YOUTH_PROMPT_SHARED, YOUTH_PROMPT_A, YOUTH_PROMPT_SCENE_USE),
}

# 유효한 변형 이름 (선택 UI·검증이 같은 순서를 쓴다).
YOUTH_PROMPT_VARIANT_NAMES: tuple[str, ...] = tuple(YOUTH_PROMPT_BLOCKS)


def normalize_youth_prompt_variant(variant) -> str:
    """변형 이름을 정규화한다. None·빈 문자열 → 'off', 앞뒤 공백·대소문자 무시.

    등록되지 않은 값은 ValueError — 조용히 기준선으로 돌면 A/B 결과가
    잘못 라벨링된다(설계 §7.1). 호출부(app.py)는 이 예외를 받아 off로
    폴백하고 화면에 경고를 남긴다.
    """
    if variant is None:
        return YOUTH_PROMPT_VARIANT_OFF
    text = str(variant).strip()
    if not text:
        return YOUTH_PROMPT_VARIANT_OFF
    if text == YOUTH_PROMPT_VARIANT_OFF:
        return YOUTH_PROMPT_VARIANT_OFF
    for name in YOUTH_PROMPT_VARIANT_NAMES:
        if name != YOUTH_PROMPT_VARIANT_OFF and name.lower() == text.lower():
            return name
    raise ValueError(
        "청소년 프롬프트 변형은 "
        + ", ".join(YOUTH_PROMPT_VARIANT_NAMES)
        + f" 중 하나여야 합니다 (받은 값: {variant!r}).")


def youth_prompt_block(variant) -> str:
    """변형 블록 본문. `off`·빈 값 → "", 모르는 값 → ValueError."""
    return YOUTH_PROMPT_BLOCKS[normalize_youth_prompt_variant(variant)]


def is_experimental_youth_variant(variant) -> bool:
    """기준선(off)이 아닌 실험 변형인가 (화면 캡션·메타 표기용)."""
    return normalize_youth_prompt_variant(variant) != YOUTH_PROMPT_VARIANT_OFF


def is_scene_variant(variant) -> bool:
    """장면 생성 2단계를 쓰는 변형인가 (1단계 호출·'장면' 열·2단계 메타)."""
    return normalize_youth_prompt_variant(variant) in YOUTH_SCENE_VARIANTS


def _family_label(value) -> str:
    """가족유형 축 값을 문장형 표기로 (youth_persona와 같은 표기를 쓴다)."""
    text = str(value or "")
    # youth_persona를 import하면 순수 데이터 모듈끼리 결합되므로 표기만 복제한다.
    return {"양부모": "양부모가정", "한부모": "한부모가정",
            "조손": "조손가정", "기타": "기타 가족형태"}.get(text, text)


def _scene_profile_line(index: int, persona: dict) -> str:
    """1단계 프롬프트의 프로필 1줄 — 학교급·학년을 라벨과 함께 명시한다."""
    persona = persona or {}
    parts: list[str] = []
    for dim, label in SCENE_PROFILE_LABELS:
        value = persona.get(dim)
        if value is None or str(value).strip() == "":
            continue
        text = _family_label(value) if dim == "가족유형" else str(value).strip()
        parts.append(f"{label}: {text}")
    return f"{index}. " + " / ".join(parts)


def build_scene_prompt(personas: list[dict]) -> str:
    """1단계 장면 생성 프롬프트 — 배치(5명)분을 한 번에 요청한다 (이슈 #34).

    프로필 줄은 `학교급: … / 학년: …`처럼 축 이름을 붙여 적는다. 프로필
    텍스트 한 줄만 주면 학교급 축이 장면에서 약해지므로, 장면의 필수
    조건으로 명시한다(설계 §3.2).
    """
    lines = [_scene_profile_line(i + 1, p) for i, p in enumerate(personas or [])]
    return f"{YOUTH_PROMPT_SCENE_GEN}\n\n[학생 프로필]\n" + "\n".join(lines)


def validate_scenes(parsed, expected: int) -> list[str]:
    """1단계 응답 검증 — 개수·형식·빈 값·길이·금지어. 위반은 ValueError.

    호출부(`_attach_youth_scenes`)는 이 함수를 `_call_with_retry`의 check로
    넘겨 형식 위반 시 재시도하게 하고, 3회 실패면 예외로 실행을 멈춘다
    (조용한 폴백 없음 — 폴백하면 그 조가 A와 같은 분포가 되어 라벨이 오염된다).
    """
    if not isinstance(parsed, list):
        raise ValueError("장면 응답이 배열이 아닙니다.")
    if len(parsed) != expected:
        raise ValueError(
            f"장면 개수가 프로필 수와 다릅니다 ({len(parsed)} != {expected}).")
    scenes: list[str] = []
    for idx, item in enumerate(parsed, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"{idx}번째 장면이 객체가 아닙니다.")
        text = str(item.get("장면") or "").strip()
        if not text:
            raise ValueError(f"{idx}번째 장면이 비어 있습니다.")
        if len(text) > YOUTH_SCENE_MAX_CHARS:
            raise ValueError(
                f"{idx}번째 장면이 {len(text)}자로 상한 "
                f"{YOUTH_SCENE_MAX_CHARS}자를 넘었습니다.")
        hits = [tok for tok in YOUTH_SCENE_FORBIDDEN_TOKENS if tok in text]
        if hits:
            raise ValueError(
                f"{idx}번째 장면에 금지 표현이 있습니다: {', '.join(hits)}")
        scenes.append(text)
    return scenes

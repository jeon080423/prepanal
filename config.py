"""중앙 설정 (config.py)


상수·모델명·기본 분포·경로 등 앱 전역에서 쓰는 값을 한 곳에 모은다.

기능을 확장하거나 기본값을 바꿀 때는 이 파일만 수정한다.

API 키 같은 비밀값은 절대 여기에 두지 않는다 (`.streamlit/secrets.toml` 사용).

"""


from pathlib import Path


BASE_DIR = Path(__file__).parent

SAMPLE_Q_PATH = BASE_DIR / "samples" / "sample_questionnaire.json"

SAMPLE_XLSX_PATH = BASE_DIR / "samples" / "sample_real_data.xlsx"


APP_TITLE = "AI 합성응답자 기반 Pre-test"

APP_SUBTITLE = "AI 합성응답자 기반 사전테스트 · Synthetic Respondent Pre-Test"


# ----------------------------------------------------------------------------

# 생성 기본값

# ----------------------------------------------------------------------------

MULTI_SEP = ";"            # 다중선택 응답 구분자

DEFAULT_BATCH_SIZE = 5     # LLM 배치 호출 단위 (응답자 수)

MAX_RESPONDENTS = 1000     # 1회 생성 상한

TRANSCRIPT_EXCERPT_CHARS = 2500  # 고정밀 모드에서 쓰는 인터뷰 발췌 길이

# 긴 설문 자동 인식은 입력 문서를 여러 구간으로 나눠 처리한다.

# 겹치는 구간을 두어 문항·보기·분기 설명이 경계에서 잘리지 않도록 한다.

QUESTIONNAIRE_PARSE_CHUNK_CHARS = 10000

QUESTIONNAIRE_PARSE_OVERLAP_CHARS = 1200


LIKERT_OPTIONS = ["전혀 그렇지 않다", "그렇지 않다", "보통이다", "그렇다", "매우 그렇다"]


# ----------------------------------------------------------------------------
# 정치 관심도 (2차 캘리브레이션 C2 — 페르소나 축)
#
# 출처: 한국복지패널조사 2024 정치 관심도 5점 분포
# (한국보건사회연구원·서울대학교 사회복지연구소, KOSIS 수록 국가승인통계).
# 언론의 KOSIS 통계표 2차 분석 경유 확인 — KOSIS 원표 직접 대조는 후속 과제.
# 5점 합계 99.13% (잔차 0.87%p는 무응답/미상으로 보고 샘플링에서 제외.
# weighted_choice는 합계로 정규화하므로 원값을 그대로 쓴다).
# 3수준 축은 5점 합산: 높음=매우+상당히, 보통=다소, 낮음=별로+전혀.
# 연령별 차등 부여는 하지 않는다 (연령별 관심도 교차분포 미검증).
# 선관위 투표율은 분포로 쓰지 않는다 (투표율≠관심도).
# ----------------------------------------------------------------------------

POLITICAL_INTEREST_SOURCE = (
    "한국복지패널조사 2024 정치 관심도 5점 분포"
    "(언론의 KOSIS 통계표 2차 분석 경유 확인, "
    "KOSIS 원표 직접 대조는 후속 과제)"
)

POLITICAL_INTEREST_DIST_5 = {
    "매우 관심이 있다": 6.88,
    "상당히 관심이 있다": 13.32,
    "다소 관심이 있다": 34.84,
    "별로 관심 없다": 35.43,
    "전혀 관심 없다": 8.66,
}

POLITICAL_INTEREST_DIST = {
    "높음": 20.20,   # 매우 관심이 있다 + 상당히 관심이 있다
    "보통": 34.84,   # 다소 관심이 있다
    "낮음": 44.09,   # 별로 관심 없다 + 전혀 관심 없다
}

POLITICAL_INTEREST_DIM = "정치 관심도"

# 수준별 서술 문구 — 저관여 페르소나가 정치 질문에 답할 "성향"을 묘사하는
# 것이지, 특정 답(보기)을 지시하는 문장이 아니다. 수치·조사명을 암시하지
# 않는다. persona_to_text / nemotron_persona_to_text에서 라벨 대신 쓴다.
POLITICAL_INTEREST_NARRATIVES = {
    "높음": "정치 뉴스와 사회 현안에 관심이 많고, 정당·선거 관련 질문에도 자신의 의견을 갖고 답하는 편이다.",
    "보통": "정치 뉴스에 어느 정도 관심이 있고, 정당·선거 관련 질문에는 사안에 따라 답하는 편이다.",
    "낮음": "정치 뉴스에 관심이 적고, 정당·선거 관련 질문에는 잘 모르겠다고 답하는 편이다.",
}

# ----------------------------------------------------------------------------
# 정치 성향 (3차 캘리브레이션 C3 — 관심도×성향 교차쿼터)
#
# 차원명 + 수준별 서술 문구만 여기에 둔다. 분포 수치는 넣지 않는다 —
# 결합분포·주변분포는 core/cross_quota.py에만 있다 (단일 출처).
# 서술은 사회 변화에 대한 태도와 정책 선호의 방향 같은 태도·행동 경향만
# 묘사하고, 특정 보기 선택을 지시하는 표현은 쓰지 않는다. 정당명·수치는
# 들어가지 않는다. persona_to_text / nemotron_persona_to_text에서
# 라벨 대신 쓴다.
# ----------------------------------------------------------------------------

POLITICAL_IDEOLOGY_DIM = "정치 성향"

POLITICAL_IDEOLOGY_NARRATIVES = {
    "진보": "사회 변화에 개방적이고, 새로운 제도나 정책 변화를 긍정적으로 받아들이는 편이다.",
    "중도": "사안마다 장단점을 따져 판단하는 편이고, 어느 한쪽 방향으로 치우치지 않으려 한다.",
    "보수": "기존 제도와 관행의 안정성을 중시하고, 변화에는 신중하게 접근하는 편이다.",
}


DEFAULT_PERSONA = {

    "성별": {"남성": 50.0, "여성": 50.0},

    "연령대": {"20대": 20.0, "30대": 25.0, "40대": 25.0, "50대": 20.0, "60대 이상": 10.0},

    "지역": {"수도권": 50.0, "영남권": 25.0, "호남권": 15.0, "충청권": 5.0, "강원·제주": 5.0},

    "직업": {"직장인": 45.0, "자영업": 15.0, "학생": 10.0, "주부": 15.0, "기타": 15.0},

    "정치 관심도": dict(POLITICAL_INTEREST_DIST),

}


# ----------------------------------------------------------------------------

# Nemotron 페르소나 출처 (Phase 1 — 실측분포 기반 페르소나)

# 원본: NVIDIA Nemotron-Personas-Korea v1.0 (CC BY 4.0), 한국인 페르소나 100만 건.

# 앱에는 계층추출한 10,000건 발췌본만 내장한다 (원본 1.98GB는 리포지토리 불가).

# ----------------------------------------------------------------------------

NEMOTRON_EXTRACT_PATH = BASE_DIR / "data" / "nemotron_personas_10k.parquet"

NEMOTRON_EXTRACT_SIZE = 10_000

NEMOTRON_EXTRACT_VERSION = "v1.0"

NEMOTRON_EXTRACT_RELEASE_DATE = "2026-04-20"

NEMOTRON_SOURCE_URL = (

    "https://huggingface.co/datasets/nvidia/Nemotron-Personas-Korea"

)

NEMOTRON_LICENSE = "CC BY 4.0"

NEMOTRON_FACETS = ("persona", "professional_persona")

# Phase 2 — 측면 선택: 조사 주제별로 쓸 페르소나 측면 (설계안 §7.3).

# 전체 7종 중 10,000건 발췌본에 들어 있는 것은 4종이다.

# travel/sports/arts는 원본 스키마에는 있으나 발췌본 컬럼이 없어,

# 선택해도 텍스트에 포함되지 않는다 (발췌본 확대 시 자동 활성화).

NEMOTRON_ALL_FACETS = (

    "persona", "professional_persona", "family_persona", "culinary_persona",

    "travel_persona", "sports_persona", "arts_persona",

)

NEMOTRON_AVAILABLE_FACETS = (

    "persona", "professional_persona", "family_persona", "culinary_persona",

)

NEMOTRON_FACET_LABELS = {

    "persona": "요약",

    "professional_persona": "직업",

    "family_persona": "가족",

    "culinary_persona": "식생활",

    "travel_persona": "여행",

    "sports_persona": "스포츠",

    "arts_persona": "예술",

}

# 시도 단위 쿼터(Phase 2): 발췌본의 시도 값 목록 (정렬됨).

NEMOTRON_PROVINCES = (

    "강원", "경기", "경상남", "경상북", "광주", "대구", "대전", "부산",

    "서울", "세종", "울산", "인천", "전라남", "전북", "제주", "충청남", "충청북",

)

# 패널-모집단 비교 진단 임계값 (설계안 §10): ±5%p 이상 차이나는 셀을 보고한다.

PANEL_POPULATION_DIFF_THRESHOLD_PP = 5.0

# 1인당 프롬프트 프로필 텍스트 상한 (실측: 1인 합성 평균 287자, 최대 430자)

NEMOTRON_TEXT_MAX_CHARS = 550


# 연령 밴딩표 (Nemotron age → 연령대). 60대와 70대 이상을 분리한다 (설계안 §6.4).

# 직접 분포 모드의 DEFAULT_PERSONA는 "60대 이상" 하나를 유지한다 — 기존 출력

# 형식(프로필_연령대 구분)을 바꾸지 않기 위해서다. 밴딩표는 Nemotron 전용으로 쓴다.

# 청소년 모드는 이 표를 쓰지 않는다 (학년에서 만 나이를 유도 — YOUTH_AGE_BY_GRADE).

# 10대 밴드를 여기에 추가하지 말 것: AGE_BANDS는 Nemotron age_band_of의 단일

# 출처라, 추가하면 성인 Nemotron 샘플링 분포가 바뀌어 2026-11-20·2026-11-27 조사 회귀가 난다.

AGE_BANDS = [

    ("20대", 19, 29),    # 19세 포함 — 원본은 19세 이상 성인만 포함

    ("30대", 30, 39),

    ("40대", 40, 49),

    ("50대", 50, 59),

    ("60대", 60, 69),

    ("70대 이상", 70, 99),

]


# 권역 매핑표 (시도 → 권역, 설계안 §6.5). Phase 1 쿼터는 권역 단위다.

REGION_MAP = {

    "수도권": ["서울", "경기", "인천"],

    "영남권": ["부산", "대구", "울산", "경상북", "경상남"],

    "호남권": ["광주", "전북", "전라남"],

    "충청권": ["대전", "세종", "충청북", "충청남"],

    "강원·제주": ["강원", "제주"],

}


# ----------------------------------------------------------------------------

# 청소년 모드 코어 (이슈 #15 — A1)

#

# 2024 아동·청소년 인권실태조사(국가승인통계)의 인구구성 분포를 축·쿼터의

# 근거로 쓴다. 여기에는 **인구구성(쿼터)**만 둔다 — 문항별 응답 분포(타겟)는

# 저장소에 넣지 않는다(tests/test_brand_leak_guard.py 가드). 판정 기준값은

# 저장소 밖 판정 도구(#17)가 입력으로 받는다.

#

# 성인 축(DEFAULT_PERSONA·REGION_MAP·NEMOTRON_PROVINCES·AGE_BANDS)은 건드리지

# 않는다. 청소년 축은 별도 표로 두고 샘플링은 core/youth_persona.py만 한다

# (persona_source="youth" 분기에서만 호출 — 성인 경로 무변경).

# ----------------------------------------------------------------------------

# 앱 표시용 이름 (#16 배선에서 PERSONA_SOURCES에 등록한다).

YOUTH_MODE_LABEL = "청소년 모드 (템플릿 프로필 · 학교급 쿼터)"

# 쿼터·축의 출처 표기 (결과 메타에 그대로 뜬다).

YOUTH_SOURCE_NOTE = (

    "2024 아동·청소년 인권실태조사 인구구성 분포 "

    "(표 Ⅰ-1 전체 표본 2,991/2,938/2,830명 기준)"

)

# 학교급 (요건 ①) — 쿼터 기본값은 표 Ⅰ-1 전체 표본 비율.

YOUTH_SCHOOL_LEVELS = ("초등학교", "중학교", "고등학교")

YOUTH_SCHOOL_QUOTAS = {"초등학교": 34.2, "중학교": 33.5, "고등학교": 32.3}

# 학년 (학교급 내 조건부). 응답자 학년 분포는 보고서에 없어, 2023 교육통계

# 모집단 학생 수(표 Ⅱ-1·Ⅱ-2)를 학교급 내 구성비로 쓴다.

YOUTH_GRADES = {

    "초등학교": ("초등학교 4학년", "초등학교 5학년", "초등학교 6학년"),

    "중학교": ("중학교 1학년", "중학교 2학년", "중학교 3학년"),

    "고등학교": ("고등학교 1학년", "고등학교 2학년", "고등학교 3학년"),

}

YOUTH_GRADE_SHARES = {

    "초등학교": {"초등학교 4학년": 31.4, "초등학교 5학년": 34.7,

               "초등학교 6학년": 33.9},

    "중학교": {"중학교 1학년": 34.1, "중학교 2학년": 32.3,

             "중학교 3학년": 33.6},

    "고등학교": {"고등학교 1학년": 36.6, "고등학교 2학년": 32.5,

               "고등학교 3학년": 30.9},

}

# 학년 → 만 나이 (결정적 유도). 초4=10 … 고3=18.

YOUTH_AGE_BY_GRADE = {

    "초등학교 4학년": 10, "초등학교 5학년": 11, "초등학교 6학년": 12,

    "중학교 1학년": 13, "중학교 2학년": 14, "중학교 3학년": 15,

    "고등학교 1학년": 16, "고등학교 2학년": 17, "고등학교 3학년": 18,

}

# 축별 기본 분포 (요건 ②·④). 고교유형은 고등학교에서만 쓰는 조건부 축이다.

YOUTH_DEFAULT_DIMS = {

    "성별": {"남학생": 51.5, "여학생": 48.5},

    "학교급": dict(YOUTH_SCHOOL_QUOTAS),

    "지역": {"대도시": 38.5, "중소도시": 47.6, "읍면": 13.9},

    "가족유형": {"양부모": 89.8, "한부모": 7.9, "조손": 1.1, "기타": 1.2},

    "학업성적": {"상": 38.5, "중": 39.8, "하": 21.7},

    "경제수준": {"상": 60.2, "중": 31.5, "하": 8.3},

    "고교유형": {"일반계고": 81.8, "특성화계고": 18.2},

}

# 프로필 컬럼·텍스트 순서 (스키마 고정 — 축이 조건부여도 컬럼은 유지한다).

YOUTH_PROFILE_DIM_ORDER = (

    "성별", "학교급", "학년", "지역", "가족유형", "학업성적", "경제수준",

    "고교유형",

)

# 응답자 1인 프로필 텍스트 상한 (수동 모드 프로필과 같은 수준).

YOUTH_TEXT_MAX_CHARS = 200

# ----------------------------------------------------------------------------

# 청소년 프롬프트 변형 (이슈 #32) — 4단계 분포추출 프롬프트 뒤에 붙는 실험 블록.

# 문구 본문은 core/youth_prompt.py에 있고, 여기에는 표시 이름만 둔다

# (화면 캡션·결과 메타·PR 본문이 같은 이름을 쓰게 하려는 것).

# 청소년 모드의 화면 기본값은 SA(v8 2단계)이고(이슈 #62), off는 A/B 기준선의

# 뜻으로 남긴다. A·B·C·S는 라이브 A/B 실행에서만 ?ypv= 쿼리

# 파라미터로 고른다. SA는 장면 생성 2단계(이슈 #34)이며 A 블록을 유지한 채

# 분포추출 전에 배치 1콜 장면을 생성해 프로필에 붙인다. 검증이 끝나면 선택 안만

# 남기고 제거한다(설계 §7.1).

# S는 A 블록을 뺀 장면 2단계 교차 진단(이슈 #38)이다.

YOUTH_PROMPT_VARIANTS = {

    "off": "기준선 (현행)",

    "A": "자기보고 극단 허용",

    "B": "척도 앵커·톤 보정",

    "C": "A+B 결합 + 장면 근거",

    "SA": "A + 학년별 장면(v8)·마찰 10% 보정 2단계",

    "S": "장면 2단계 (A 제거)",
}

# A/B 기준선의 뜻 — 기준선 조는 off다.

YOUTH_PROMPT_VARIANT_DEFAULT = "off"

# 청소년 모드의 화면 기본 보정 모드 (이슈 #62) — `?ypv=` 파라미터가 없을 때

# 청소년 모드가 쓰는 변형. v8(SA 2단계) 300명 비교에서 가장 좋아 표준으로

# 확정했다(60명에서의 v12 우위는 300명에서 재현되지 않았다).

YOUTH_PROMPT_VARIANT_YOUTH_DEFAULT = "SA"

# 청소년 모드 4단계 화면에 쓰는 표준 경로 이름 (이슈 #95). 검증이 끝난 기본
# 경로는 실험 조 이름(SA) 대신 이 문구로 안내하고, 쿼리로 조를 고른 실행만
# 실험으로 표시한다.
YOUTH_PROMPT_STANDARD_LABEL = "학년별 하루 장면 2단계"


# 페르소나 출처 선택지 (기본값: Nemotron 실측분포)

# youth는 #16에서 등록했다 — 2단계 쿼터 UI·4단계 respondent_mode·5단계

# 청소년 방향 표가 함께 배선돼 있어 선택해도 빈 화면이 되지 않는다.

# 라디오는 키(persona_source)를 저장하므로 맨 뒤에 추가해도 기존 프로젝트의

# 선택값은 그대로다.

PERSONA_SOURCES = {

    "nemotron": "Nemotron 실측분포 (한국 인구 분포 기반)",

    "manual": "직접 분포 설정",

    "youth": YOUTH_MODE_LABEL,

}


# CC BY 4.0 출처 표기 (앱 푸터·엑셀 방법론 시트·Word 리포트·README 공통 문구)

NEMOTRON_ATTRIBUTION = (

    "페르소나: Nemotron-Personas-Korea (NVIDIA, CC BY 4.0), "

    "https://huggingface.co/datasets/nvidia/Nemotron-Personas-Korea"

)


# ----------------------------------------------------------------------------

# AI Provider 스펙 (인스턴스는 core/providers.py 의 레지스트리에서 생성)

# 새 AI 추가 = AIProvider 서브클래스 1개 + 아래 PROVIDER_SPECS에 한 줄.

# ----------------------------------------------------------------------------

PROVIDER_SPECS = {

    "gemini": {

        "kind": "gemini",

        "label": "Gemini",

        "default_model": "gemini-3.5-flash-lite",

        "fallback_model": "gemini-3.8-flash",

        "cli": "~/workspace/skills/gemini/bin/gemini",

        "secret_name": "GEMINI_API_KEY",

        # 모델 목록 (2026-11 검증, 출처: Google AI 공식 문서
        # https://ai.google.dev/gemini-api/docs/models)

        "models": [

            {

                "id": "gemini-3.5-flash-lite",

                "label": "Gemini 3.5 Flash-Lite (기본값)",

                "description": "가장 빠르고 저렴. 무료 티어 500 RPD·10 RPM. 대량 생성·파일럿에 적합.",

                "source": "Google AI 공식 문서 (ai.google.dev/gemini-api/docs/models)",

            },

            {

                "id": "gemini-3.6-flash",

                "label": "Gemini 3.6 Flash",

                "description": "Flash 계열. 무료 티어 20 RPD·5 RPM.",

                "source": "Google AI 공식 문서 (ai.google.dev/gemini-api/docs/models)",

            },

            {

                "id": "gemini-3.8-flash",

                "label": "Gemini 3.8 Flash",

                "description": "최신 Flash. 무료 티어 20 RPD·5 RPM.",

                "source": "Google AI 공식 문서 (ai.google.dev/gemini-api/docs/models)",

            },

        ],

    },

    "groq": {

        "kind": "groq",

        "label": "Groq",

        "default_model": "openai/gpt-oss-120b",

        "fallback_model": "qwen/qwen3.8-27b",

        "secret_name": "GROQ_API_KEY",

        "models": [

            {

                "id": "openai/gpt-oss-120b",

                "label": "GPT-OSS 120B (기본값)",

                "description": "고품질 오픈 모델. 무료 티어 30 RPM·1,000 RPD·8K TPM·200K TPD.",

                "source": "Groq 공식 문서 (console.groq.com/docs/models)",

            },

            {

                "id": "qwen/qwen3.8-27b",

                "label": "Qwen 3.8 27B",

                "description": "멀티모달 프리뷰. 무료 티어 동일 한도.",

                "source": "Groq 공식 문서 (console.groq.com/docs/models)",

            },

        ],

    },

    "cloudflare": {

        "kind": "cloudflare",

        "label": "Cloudflare",

        "default_model": "@cf/openai/gpt-oss-20b",

        "fallback_model": "@cf/meta/llama-3.1-8b-instruct-fp8-fast",

        "secret_name": "CLOUDFLARE_API_TOKEN",

        # account_id는 비밀값이라 여기에 두지 않는다. secrets의
        # CLOUDFLARE_ACCOUNT_ID에서 읽는다 (secret 이름만 기록).

        "account_id_secret": "CLOUDFLARE_ACCOUNT_ID",

        "models": [

            {

                "id": "@cf/openai/gpt-oss-20b",

                "label": "GPT-OSS 20B (기본값)",

                "description": "소형·저Neuron. 무료 10,000 Neurons/일.",

                "source": "Cloudflare Workers AI 공식 문서 (developers.cloudflare.com/workers-ai/)",

            },

            {

                "id": "@cf/meta/llama-3.1-8b-instruct-fp8-fast",

                "label": "Llama 3.1 8B Fast",

                "description": "초고속 경량. 무료 티어.",

                "source": "Cloudflare Workers AI 공식 문서 (developers.cloudflare.com/workers-ai/)",

            },

        ],

    },

    "sambanova": {

        "kind": "sambanova",

        "label": "SambaNova",

        "default_model": "gpt-oss-120b",

        "fallback_model": "",

        "secret_name": "SAMBANOVA_API_KEY",

        "models": [

            {

                "id": "gpt-oss-120b",

                "label": "GPT-OSS 120B",

                "description": "무료 티어 일 20회. 폴백용.",

                "source": "SambaNova 공식 문서 (docs.sambanova.ai)",

            },

        ],

    },

}


# ----------------------------------------------------------------------------

# 생성 전략 선택 우선순위 (앞에 있을수록 먼저 매칭)

# 새 전략 추가 = GenerationStrategy 서브클래스 1개 + 아래 리스트에 이름 추가.

# ----------------------------------------------------------------------------

# block_joint(4차 ①-B 정치 블록 공동 추출)는 conditional **앞**에 둔다 — 정당
# 지지 문항을 앵커 1차 추출로 따로 뽑지 않고 블록 표에서 함께 뽑기 위해서다.
# 정치 역할이 2개 미만이거나 300명 미만·셀 정보가 없는 프로젝트에서는
# BlockJointStrategy.supports()가 False라 기존 경로가 그대로 쓰인다.
STRATEGY_ORDER = ["learned", "precision", "block_joint", "conditional",
                  "elicitation", "open_ended"]


# ----------------------------------------------------------------------------

# 방법론 고지 (결과 화면·엑셀에 고정 표시 — 정직한 한계 고지)

# ----------------------------------------------------------------------------

DISCLAIMER = (

    "합성응답자는 탐색적·방향성 리서치용이며 인간 실측을 대체할 수 없음 "

    "(Pew: 평균 12%p 오차)"

)


METHODOLOGY_NOTE = """[방법론 안내]

1. 본 도구는 GPU 파인튜닝(모델 가중치 학습)을 하지 않습니다.

   '분포 학습'은 업로드된 실제 응답 데이터의 문항별 경험분포를 추출하는 것이며,

   '페르소나 시뮬레이션'은 LLM에 페르소나 프로필을 주고 가상 응답을 생성하게 하는 방식입니다.

2. 선택형 문항은 Prolific 연구팀(Gordon et al., 2026 pre-print) 방식에 따라,

   페르소나별 강제 단일 응답이 아닌

   보기별 선택 확률분포를 LLM으로부터 추출한 뒤 샘플링합니다.

   (연구 보고: 분포 오차 35~48% 감소)

3. 고정밀 모드(인터뷰 기반)는 스탠포드 Generative Agents 연구에서 정규화 정확도 83%로

   가장 높았으나, 1인당 약 2시간의 인터뷰가 필요합니다.

4. 한계: """ + DISCLAIMER + """

5. 참고: Gemini Pro 기본값은 1,000개 설문 공개 벤치마크에서 표준 LLM 중 최고(67%, GPT-5 62% 대비)를 기록한 리서치를 반영한 것입니다.

6. 페르소나 출처가 'Nemotron 실측분포'인 경우, 가상 응답자의 인구통계 구성은

   NVIDIA의 Nemotron-Personas-Korea(v1.0, CC BY 4.0)를 따릅니다. 이 데이터셋은

   KOSIS·대법원·국민건강보험공단·농촌경제연구원·네이버 클라우드의 실제 통계를

   씨앗으로 합성한 한국인 페르소나 100만 건이며, 본 도구는 이 가운데

   계층추출한 10,000건 발췌본을 사용합니다. 장점: (1) 손으로 정한 가중치가

   아니라 실측 분포에서 샘플링하므로 패널 구성이 모집단을 닮았다는 근거를

   제시할 수 있습니다. (2) 요약·직업·가족·식생활 등 풍부한 서술을 프롬프트

   조건으로 써서 가상 응답자의 맥락이 입체적입니다. (3) 페르소나 단계가 LLM

   호출에서 로컬 조회로 바뀌어 이 단계의 타임아웃이 원천적으로 차단됩니다.

   (4) 252개 시군구 기반 데이터라 정밀한 지역 구성이 가능합니다

   (Phase 1은 권역 단위 쿼터). 단, 패널 구성이 모집단을 닮았다는 것이

   응답이 더 정확하다는 뜻은 아닙니다.

7. Nemotron 출처의 한계: 데이터셋은 성인(만 19세 이상)만 포함하므로 청소년

   대상 조사에는 쓸 수 없습니다. 직업 배정 시 성별·소득·학력 등을 독립으로

   가정해 만들어졌기 때문에, 세부 교차 특성(예: 특정 성별×특정 전공의 직업

   분포)은 실제와 다를 수 있습니다. 페르소나 서술 속 이름은 합성 데이터의

   일부이며 실존 인물과 무관합니다. 응답자 식별은 pid(P001…)로만 표시합니다.

8. 청소년 모드(페르소나 출처 '청소년')는 만 10~18세 재학생을 대상으로 합니다.

   프로필은 성별·학교급·학년·지역규모·가족유형·학업성적·경제수준·고교유형의

   구조화 축만으로 만들고(자유서술 없음), 정치 관심도·정치 성향 축은

   부여하지 않습니다. 따라서 성인 모드의 유보·복합 라벨 확률 상한과 정당

   지지 후처리는 청소년 모드에 적용되지 않습니다. 청소년 모드는 내부

   검증 전용이며, 결과는 실제 아동·청소년의 응답이 아닙니다. 외부에

   제시할 때는 이 방법론 고지를 함께 표시해야 합니다.

9. 성인 모드에서 문항별 유보 비중 목표가 산출된 경우(응답자 없이 별도

   추정 2회, 문항마다 큰 값), 생성 후 **유보 비율 정규화**를 한 번 적용합니다.

   실현 유보 비중이 목표를 넘으면 초과분만큼의 유보 응답을 실질 보기로

   재배정하며, 재배정 수량은 그 문항의 집계 실질 응답 비율을 따릅니다(난수 없이

   결정론적). 따라서 문항의 의견 비율은 보존되고 유보 수준만 목표에 맞춰집니다.

   이 처리로 개별 응답 행의 답이 바뀌며, 5단계 `유보 정규화` 계측에

   배분 전 → 후 유보 비중과 이동 건수가 표시됩니다. 목표가 없거나 실현 유보가

   목표 이하이면 아무것도 바뀌지 않습니다(유보를 새로 만들지 않습니다).

   적용 목표는 별도 추출 2회 중 큰 값에 배분 전 실현 유보를 평균(0.5:0.5)해 쓰고,

   그 평균이 추출 목표보다 낮아지는 문항은 평균을 버리고 추출 목표를 유지합니다

   (하향 보정 금지 안전장치 — 유보를 깎아 의견 비중을 부풀리는 쪽만 막습니다)."""

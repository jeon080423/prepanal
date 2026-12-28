"""core 패키지 공개 API.

UI(app.py)나 향후 REST API는 이 모듈에서 import한다.
core/* 하위 모듈을 직접 import해도 되지만, 이 __init__이 권장 진입점이다.
"""

from .models import LearnedDist, NemotronPersona, Persona, Question, Transcript
from .persona import (attach_political_axes, attach_political_interest,
                      build_assignment_list, build_persona_texts,
                      clear_nemotron_cache,
                      load_nemotron_extract, nemotron_default_quotas,
                      nemotron_persona_to_text,
                      persona_to_text, political_ideology_narrative,
                      political_interest_narrative,
                      sample_nemotron_personas, sample_persona,
                      sample_political_axes_pair, sample_political_interest,
                      sample_political_interests,
                      weighted_choice)
from .projects import PROJECT_STATE_KEYS, ProjectStore, StaleWriteError
from .hybrid_projects import HybridProjectStore
from .sheets_projects import SheetsProjectStore
from .providers import (AIProvider, PROVIDER_REGISTRY, UnknownProviderError,
                        auth_status, generate, get_provider, register_provider)
from .question_types import (QUESTION_TYPE_REGISTRY, QuestionType,
                             UnknownQuestionTypeError, get_question_type,
                             register_question_type)
from .question_rag import (DEFAULT_MIN_SCORE, DEFAULT_TOP_K,
                           TfidfIndex, format_evidence_block,
                           has_time_series, parse_doc_date,
                           retrieve_question_blocks)
from .ppi_calibration import (VULNERABILITY_WEIGHTS, LEVEL_THRESHOLDS,
                              SENSITIVITY_KEYWORDS, EXPERIENCE_MARKERS,
                              FACT_ACTOR_STRONG_MARKERS,
                              FACT_ACTOR_ROLE_MARKERS,
                              NORMATIVE_PRIORITY_MARKERS,
                              DEFAULT_SHRINK_K,
                              Distribution as PpiDistribution,
                              adaptive_lambda, assess_application_scope,
                              estimate_table, format_cell_alternatives,
                              format_estimate_summary,
                              format_scope_advice,
                              format_vulnerability_summary,
                              merge_cells, parse_distribution, pilot_allocation,
                              ppi_estimate, residual_variance_from_pairs,
                              score_question_vulnerability,
                              shrink_cell_estimate, shrink_cell_table)
from .services import (ExportService, GenerationService, LearningService,
                       PdfQuestionnaireService, QuestionnaireService)
from .store import MemoryStore, SessionStore, Store
from .strategies import (STRATEGY_REGISTRY, GenerationContext,
                         GenerationStrategy, UnknownStrategyError,
                         get_strategy, register_strategy, select_strategy)

__all__ = [
    # models
    "Question", "LearnedDist", "Persona", "NemotronPersona", "Transcript",
    # question types (plugin point 1)
    "QuestionType", "QUESTION_TYPE_REGISTRY", "register_question_type",
    "get_question_type", "UnknownQuestionTypeError",
    # providers (plugin point 2)
    "AIProvider", "PROVIDER_REGISTRY", "register_provider",
    "get_provider", "UnknownProviderError", "generate", "auth_status",
    # strategies (plugin point 3)
    "GenerationStrategy", "GenerationContext", "STRATEGY_REGISTRY",
    "register_strategy", "get_strategy", "select_strategy",
    "UnknownStrategyError",
    # persona / services / store
    "sample_persona", "persona_to_text", "build_persona_texts",
    "weighted_choice",
    "sample_political_interest", "sample_political_interests",
    "political_interest_narrative", "attach_political_interest",
    "attach_political_axes", "build_assignment_list",
    "sample_political_axes_pair", "political_ideology_narrative",
    "load_nemotron_extract", "clear_nemotron_cache",
    "sample_nemotron_personas", "nemotron_persona_to_text",
    "nemotron_default_quotas",
    "QuestionnaireService", "LearningService", "GenerationService",
    "ExportService", "PdfQuestionnaireService",
    # PPI 하이브리드 보정 (2단계) — Distribution은 모델의 LearnedDist와
    # 헷갈리지 않게 PpiDistribution 이름으로 노출한다.
    "PpiDistribution", "parse_distribution", "ppi_estimate",
    "adaptive_lambda", "residual_variance_from_pairs",
    "score_question_vulnerability", "pilot_allocation",
    "assess_application_scope", "estimate_table",
    "merge_cells", "shrink_cell_estimate", "shrink_cell_table",
    "format_cell_alternatives",
    "SENSITIVITY_KEYWORDS", "EXPERIENCE_MARKERS", "DEFAULT_SHRINK_K",
    "FACT_ACTOR_STRONG_MARKERS", "FACT_ACTOR_ROLE_MARKERS",
    "NORMATIVE_PRIORITY_MARKERS",
    "format_estimate_summary", "format_vulnerability_summary",
    "format_scope_advice", "VULNERABILITY_WEIGHTS", "LEVEL_THRESHOLDS",
    # 문항별 RAG 근거 라우팅 (기본 OFF·opt-in)
    "TfidfIndex", "retrieve_question_blocks", "format_evidence_block",
    "has_time_series", "parse_doc_date",
    "DEFAULT_TOP_K", "DEFAULT_MIN_SCORE",
    "Store", "MemoryStore", "SessionStore",
    # projects
    "ProjectStore", "PROJECT_STATE_KEYS", "SheetsProjectStore",
    "HybridProjectStore", "StaleWriteError",
]

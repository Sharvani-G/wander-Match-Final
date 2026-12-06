"""
Sharvani WanderMatch AI Consensus & Feasibility Engine.
Exports deterministic scorers, feasibility validators, objection classifiers,
grounded candidate retrieval, compromise generators, and partition validators.
"""
from backend.app.ai.schemas import (
    ConstraintType,
    ConstraintDomain,
    ObjectionClass,
    FeasibilityStatus,
    ExtractedConstraint,
    ObjectionInterpretationResult,
    CandidateActivity,
    RoutingEvidence,
    VenueOperatingHours,
    ValidationResult,
    canonicalize_state_projection,
    compute_state_fingerprint
)
from backend.app.ai.llm_client import (
    LLMResponse,
    ILLMClient,
    OllamaOpenAIAdapter,
    MockLLMAdapter
)
from backend.app.ai.feasibility_validator import validate_plan
from backend.app.ai.objection_classifier import ObjectionClassifier
from backend.app.ai.candidate_retrieval import CandidateRetrievalService
from backend.app.ai.compromise_generator import CompromiseGenerator
from backend.app.ai.branch_grouping import BranchGroupingService, validate_partition
from backend.app.ai.model_evaluator import ModelEvaluator, BENCHMARK_FIXTURES
from backend.app.ai.matching.group_compatibility_scorer import compute_group_compatibility
from backend.app.ai.matching.guide_compatibility_scorer import compute_guide_compatibility

__all__ = [
    "ConstraintType",
    "ConstraintDomain",
    "ObjectionClass",
    "FeasibilityStatus",
    "ExtractedConstraint",
    "ObjectionInterpretationResult",
    "CandidateActivity",
    "RoutingEvidence",
    "VenueOperatingHours",
    "ValidationResult",
    "canonicalize_state_projection",
    "compute_state_fingerprint",
    "LLMResponse",
    "ILLMClient",
    "OllamaOpenAIAdapter",
    "MockLLMAdapter",
    "validate_plan",
    "ObjectionClassifier",
    "CandidateRetrievalService",
    "CompromiseGenerator",
    "BranchGroupingService",
    "validate_partition",
    "ModelEvaluator",
    "BENCHMARK_FIXTURES",
    "compute_group_compatibility",
    "compute_guide_compatibility"
]


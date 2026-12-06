"""
Authoritative AI Data Contracts, Structured Constraint Models & Canonical Fingerprint Contract.
Phase 3 Domain Models for Objection Classification, Grounded Retrieval, Feasibility, and Group Partitioning.
Preserves strict semantic types, explicit validation, and deterministic canonicalization.
"""
from typing import Optional, Any, List, Dict, Union, Set, Tuple
from enum import Enum
from decimal import Decimal, InvalidOperation
import math
import json
import hashlib
from pydantic import BaseModel, Field, ConfigDict, field_validator

# --- 1. Canonical Domain Enums ---

class ConstraintType(str, Enum):
    HARD_RESTRICTION = "HARD_RESTRICTION"  # Binary filter: renders candidate impossible/hazardous
    SOFT_PREFERENCE = "SOFT_PREFERENCE"    # Optimization objective in ranking/compromise

class ConstraintDomain(str, Enum):
    BUDGET = "BUDGET"
    MOBILITY_PHYSICAL = "MOBILITY_PHYSICAL"
    DIETARY = "DIETARY"
    SCHEDULE_TIMING = "SCHEDULE_TIMING"
    ACTIVITY_PREFERENCE = "ACTIVITY_PREFERENCE"
    ENVIRONMENT_PACE = "ENVIRONMENT_PACE"

class ObjectionClass(str, Enum):
    FIXABLE_TWEAK = "FIXABLE_TWEAK"
    FIXED_REQUIREMENT = "FIXED_REQUIREMENT"
    NEEDS_CLARIFICATION = "NEEDS_CLARIFICATION"
    UNCLASSIFIED_OR_INSUFFICIENT_EVIDENCE = "UNCLASSIFIED_OR_INSUFFICIENT_EVIDENCE"

class FeasibilityStatus(str, Enum):
    VERIFIED = "VERIFIED"
    PARTIALLY_VERIFIED = "PARTIALLY_VERIFIED"
    UNVERIFIED = "UNVERIFIED"
    NEEDS_CLARIFICATION = "NEEDS_CLARIFICATION"
    INFEASIBLE = "INFEASIBLE"
    BLOCKED = "BLOCKED"

LEGAL_ITEM_TYPES = {
    "hotel", "flight", "poi", "package", "guide", "transfer", "meal", "free"
}

LEGAL_CATALOG_ENTITY_TYPES = {
    "hotel", "room_type", "rate_plan", "flight", "flight_fare", "poi",
    "package", "package_component", "guide", "transfer", "event", "xr_scene"
}

SUPPORTED_CONSTRAINT_OPERATORS = {
    ConstraintDomain.BUDGET: {"LESS_THAN_OR_EQUAL", "LESS_THAN", "EQUALS"},
    ConstraintDomain.DIETARY: {"EXCLUDE", "EQUALS", "REQUIRE"},
    ConstraintDomain.MOBILITY_PHYSICAL: {"EQUALS", "REQUIRE", "EXCLUDE"},
    ConstraintDomain.SCHEDULE_TIMING: {"BEFORE", "AFTER", "BETWEEN", "EXCLUDE_WINDOW"},
    ConstraintDomain.ACTIVITY_PREFERENCE: {"EQUALS", "REQUIRE", "EXCLUDE"},
    ConstraintDomain.ENVIRONMENT_PACE: {"EQUALS", "REQUIRE", "EXCLUDE"},
}

def validate_constraint_data(raw: Any) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """
    Authoritative boundary validation for raw constraint dictionaries or models.
    Validates canonical traveler_user_id, constraint_type, domain, and operator.
    Rejects malformed, misspelled, or unknown types fail-closed without silent heuristics.
    Returns (normalized_dict, error_message).
    """
    if hasattr(raw, "model_dump"):
        data = raw.model_dump()
    elif isinstance(raw, dict):
        data = dict(raw)
    else:
        return None, f"Constraint record must be a dictionary or model, got {type(raw).__name__}"

    # 1. Traveler Identity Attribution
    uid = data.get("traveler_user_id") or data.get("user_id") or data.get("member_user_id")
    if not uid or not str(uid).strip():
        return None, "Constraint missing traveler identity (traveler_user_id required)"
    canonical_uid = str(uid).strip()

    # 2. Constraint Type Validation (Strictly canonical; no silent downgrades)
    c_type_raw = data.get("constraint_type")
    if c_type_raw is None:
        return None, f"Constraint for traveler '{canonical_uid}' missing constraint_type"

    if isinstance(c_type_raw, ConstraintType):
        c_type = c_type_raw.value
    else:
        c_type_str = str(c_type_raw).strip()
        if c_type_str not in (ConstraintType.HARD_RESTRICTION.value, ConstraintType.SOFT_PREFERENCE.value):
            return None, f"Invalid constraint_type '{c_type_str}' for traveler '{canonical_uid}'; must be HARD_RESTRICTION or SOFT_PREFERENCE"
        c_type = c_type_str

    # 3. Domain Validation
    domain_raw = data.get("domain")
    if domain_raw is None:
        return None, f"Constraint for traveler '{canonical_uid}' missing domain"

    if isinstance(domain_raw, ConstraintDomain):
        domain = domain_raw
    else:
        domain_str = str(domain_raw).strip().upper()
        try:
            domain = ConstraintDomain(domain_str)
        except ValueError:
            valid_domains = sorted([d.value for d in ConstraintDomain])
            return None, f"Invalid constraint domain '{domain_str}' for traveler '{canonical_uid}'; must be one of {valid_domains}"

    # 4. Operator Validation
    allowed_ops = SUPPORTED_CONSTRAINT_OPERATORS.get(domain, set())
    op_raw = data.get("operator")
    if op_raw is not None:
        op_str = str(op_raw).strip().upper()
        if op_str not in allowed_ops:
            return None, f"Unsupported operator '{op_str}' for domain '{domain.value}'; supported operators: {sorted(allowed_ops)}"
        operator = op_str
    else:
        default_ops = {
            ConstraintDomain.BUDGET: "LESS_THAN_OR_EQUAL",
            ConstraintDomain.DIETARY: "EQUALS",
            ConstraintDomain.MOBILITY_PHYSICAL: "EQUALS",
            ConstraintDomain.SCHEDULE_TIMING: "BEFORE",
            ConstraintDomain.ACTIVITY_PREFERENCE: "EQUALS",
            ConstraintDomain.ENVIRONMENT_PACE: "EQUALS"
        }
        operator = default_ops.get(domain, "EQUALS")

    normalized = {
        "traveler_user_id": canonical_uid,
        "constraint_type": c_type,
        "domain": domain.value,
        "operator": operator,
        "value": data.get("value"),
        "currency": data.get("currency"),
        "raw_comment_reference": str(data.get("raw_comment_reference") or ""),
        "normalized_expression": str(data.get("normalized_expression") or "")
    }
    return normalized, None

# --- 2. Pydantic Structured Output Contracts ---

class ExtractedConstraint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    traveler_user_id: str
    constraint_type: ConstraintType
    domain: ConstraintDomain
    operator: Optional[str] = None  # e.g. "LESS_THAN_OR_EQUAL", "EQUALS", "EXCLUDE"
    value: Optional[Any] = None
    currency: Optional[str] = None
    raw_comment_reference: str
    normalized_expression: str
    polarity: str = Field(pattern="^(POSITIVE|NEGATIVE)$")

    @field_validator("currency")
    @classmethod
    def validate_currency(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and len(v.strip()) != 3:
            raise ValueError("Currency must be an ISO-4217 3-letter code")
        return v.upper() if v else None

class ObjectionInterpretationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    classification: ObjectionClass
    confidence_score: float = Field(ge=0.0, le=1.0)
    reasoning: Optional[str] = None
    extracted_constraints: List[ExtractedConstraint] = Field(default_factory=list)
    ambiguity_notes: Optional[str] = None
    clarification_prompt: Optional[str] = None
    suggested_clarification_chips: List[str] = Field(default_factory=list)

class CandidateActivity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity_id: str
    title: str
    entity_type: str = "poi"
    item_type: str = "poi"
    category: str = "General"
    cost: Optional[Decimal] = None
    currency: Optional[str] = None
    duration_minutes: Optional[int] = Field(default=None, gt=0)
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    provenance: str = "catalog_registry"
    city_id: Optional[str] = None
    dietary_tags: List[str] = Field(default_factory=list)
    accessibility_tags: List[str] = Field(default_factory=list)
    allergens: List[str] = Field(default_factory=list)
    allergen_free: List[str] = Field(default_factory=list)
    allergens_declared: bool = False
    physical_demands: List[str] = Field(default_factory=list)
    physical_demands_declared: bool = False
    tags: List[str] = Field(default_factory=list)

    @field_validator("item_type")
    @classmethod
    def check_item_type(cls, v: str) -> str:
        if v not in LEGAL_ITEM_TYPES:
            raise ValueError(f"Invalid item_type '{v}'")
        return v

    @field_validator("entity_type")
    @classmethod
    def check_entity_type(cls, v: str) -> str:
        if v not in LEGAL_CATALOG_ENTITY_TYPES:
            raise ValueError(f"Invalid entity_type '{v}'")
        return v

class RoutingEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity_id: str
    origin_location: str
    destination_location: str
    date: str  # YYYY-MM-DD
    outbound_minutes: int = Field(ge=0)
    return_minutes: int = Field(ge=0)
    distance_meters: Optional[int] = Field(default=None, ge=0)
    is_stale: bool = False
    provider_failed: bool = False
    source: str = "osrm"

class OperatingHoursInterval(BaseModel):
    model_config = ConfigDict(extra="forbid")

    open: str   # HH:MM
    close: str  # HH:MM

class VenueOperatingHours(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity_id: str
    timezone: str
    is_closed: bool = False
    status: str = "CONFIRMED_OPEN"
    intervals: List[OperatingHoursInterval] = Field(default_factory=list)

class ValidationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    valid: bool
    status: FeasibilityStatus
    violations: List[str] = Field(default_factory=list)
    evidence_summary: Dict[str, Any] = Field(default_factory=dict)

# --- 3. Canonical Fingerprint Serializer ---

DEFAULT_SET_FIELDS = {
    "tags",
    "dietary_tags",
    "accessibility_tags",
    "allergens",
    "allergen_free",
    "physical_demands",
    "interests",
    "member_user_ids",
    "suggested_clarification_chips"
}

def canonicalize_state_projection(
    data: Any,
    path: str = "",
    declared_set_fields: Optional[Set[str]] = None
) -> str:
    """
    Deterministically serializes state projection for cryptographic hashing and freshness checks.
    Rules:
    - Dict keys must be strings and are sorted lexicographically. Non-string keys raise TypeError.
    - Semantic types strictly preserved: bool is distinct from int, None is distinct from missing.
    - Floats preserved without lossy precision truncation: uses IEEE 754 shortest round-trip string (repr).
      Non-finite floats (NaN, +/-Inf) raise ValueError.
    - Decimals formatted as exact finite decimal strings without exponential notation.
      Non-finite Decimals raise ValueError.
    - Sets and frozensets are sorted lexicographically.
    - Lists and tuples preserve order, unless the exact field name is in declared_set_fields.
    - Unknown/unsupported types raise TypeError fail-closed.
    """
    set_fields = DEFAULT_SET_FIELDS if declared_set_fields is None else declared_set_fields

    if data is None:
        return "null"

    if isinstance(data, bool):
        return "true" if data else "false"

    if isinstance(data, int):
        return str(data)

    if isinstance(data, Decimal):
        if not data.is_finite():
            raise ValueError(f"Non-finite Decimal encountered at path '{path}': {data}")
        # Format exact decimal representation without scientific notation
        sign, digits, exponent = data.as_tuple()
        if exponent >= 0:
            int_str = "".join(map(str, digits)) + ("0" * exponent)
            res = ("-" if sign else "") + (int_str or "0")
        else:
            int_part_len = len(digits) + exponent
            if int_part_len > 0:
                int_part = "".join(map(str, digits[:int_part_len]))
                frac_part = "".join(map(str, digits[int_part_len:]))
            else:
                int_part = "0"
                frac_part = ("0" * (-int_part_len)) + "".join(map(str, digits))
            res = ("-" if sign else "") + int_part + "." + frac_part
        return res

    if isinstance(data, float):
        if math.isnan(data) or math.isinf(data):
            raise ValueError(f"Non-finite float encountered at path '{path}': {data}")
        # Shortest round-trip IEEE 754 string preserving exact binary float value
        return repr(data)

    if isinstance(data, str):
        return json.dumps(data, ensure_ascii=False)

    if isinstance(data, (set, frozenset)):
        canonical_items = [canonicalize_state_projection(item, f"{path}[]", set_fields) for item in data]
        canonical_items.sort()
        return "[" + ",".join(canonical_items) + "]"

    if isinstance(data, (list, tuple)):
        items = [canonicalize_state_projection(item, f"{path}[]", set_fields) for item in data]
        # Only sort if current field leaf name is explicitly in declared_set_fields
        field_name = path.rsplit(".", 1)[-1] if "." in path else path
        if field_name in set_fields:
            items.sort()
        return "[" + ",".join(items) + "]"

    if isinstance(data, dict):
        for k in data.keys():
            if not isinstance(k, str):
                raise TypeError(f"Dictionary key at path '{path}' is not a string: {type(k)} ({k})")
        sorted_keys = sorted(data.keys())
        key_value_pairs = [
            f"{json.dumps(k)}:{canonicalize_state_projection(data[k], f'{path}.{k}' if path else k, set_fields)}"
            for k in sorted_keys
        ]
        return "{" + ",".join(key_value_pairs) + "}"

    if isinstance(data, BaseModel):
        return canonicalize_state_projection(data.model_dump(), path, set_fields)

    raise TypeError(f"Unsupported type for canonicalization at path '{path}': {type(data)}")

def compute_state_fingerprint(data: Any, declared_set_fields: Optional[Set[str]] = None) -> str:
    """Computes deterministic SHA256 hex digest of the canonical state projection."""
    canonical_repr = canonicalize_state_projection(data, declared_set_fields=declared_set_fields)
    return hashlib.sha256(canonical_repr.encode("utf-8")).hexdigest()

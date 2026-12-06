"""Pydantic v2 wire schemas for itinerary proposals and consensus triggers (docs/PANCHAMI.md §9.3, §9.5, §11)."""

from typing import Optional

from pydantic import ConfigDict, Field, field_validator

from . import CamelModel, normalize_decimal_string, to_camel

# Canonical entity_type values from docs/data/enums.json
LEGAL_ENTITY_TYPES = frozenset(
    {
        "hotel",
        "room_type",
        "rate_plan",
        "flight",
        "flight_fare",
        "poi",
        "package",
        "package_component",
        "guide",
        "transfer",
        "event",
        "xr_scene",
    }
)


class ProposalCreate(CamelModel):
    """Request wire model for creating a proposal against a contested itinerary slot."""

    itm_id: str = Field(..., alias="itmId")
    title: str = Field(..., min_length=3, max_length=120)
    rationale: str = Field(..., min_length=10, max_length=500)
    entity_type: str = Field(..., alias="entityType")
    entity_id: Optional[str] = Field(None, alias="entityId")
    cost_delta: str = Field("0.00", alias="costDelta")
    currency: str = Field("USD", min_length=3, max_length=3)

    @field_validator("entity_type")
    @classmethod
    def validate_entity_type(cls, v: str) -> str:
        """Enforce legal entity_type values from docs/data/enums.json (VAL_INVALID_ENTITY_TYPE)."""
        if v not in LEGAL_ENTITY_TYPES:
            raise ValueError(f"VAL_INVALID_ENTITY_TYPE: '{v}' is not a legal entity_type")
        return v

    @field_validator("cost_delta")
    @classmethod
    def validate_decimal_string(cls, v: str) -> str:
        """Normalize finite monetary strings to 2 decimal places; reject non-finite/invalid values."""
        return normalize_decimal_string(v, field_name="costDelta")


class ProposalResponse(CamelModel):
    """Response wire model representing a persisted proposal record (§9.3.A)."""

    prp_id: str = Field(..., alias="prpId")
    itm_id: str = Field(..., alias="itmId")
    title: str
    rationale: str
    cost_delta: str = Field(..., alias="costDelta")
    currency: str
    closes_at: Optional[str] = Field(None, alias="closesAt")
    status: str
    current_round: int = Field(1, alias="currentRound")


class CheckTimerRequest(CamelModel):
    """Production request wire model for POST /api/proposals/check-timer (§9.3.C)."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    prp_id: str = Field(..., min_length=1, alias="prpId")


class ReconcileRequest(CamelModel):
    """Request wire model for POST /api/consensus/reconcile (§9.5.A)."""

    prp_id: str = Field(..., alias="prpId")


class ChatProposeRequest(CamelModel):
    """Optional request body for POST /api/chat/{msg_id}/propose and /api/messages/{msg_id}/propose."""

    item_id: Optional[str] = Field(None, alias="itemId")
    expected_version: Optional[int] = Field(None, alias="expectedVersion")
    title: Optional[str] = Field(None, min_length=3, max_length=120)
    rationale: Optional[str] = Field(None, min_length=10, max_length=500)
    entity_type: Optional[str] = Field(None, alias="entityType")
    entity_id: Optional[str] = Field(None, alias="entityId")
    cost_delta: Optional[str] = Field(None, alias="costDelta")
    currency: Optional[str] = Field(None, min_length=3, max_length=3)

    @field_validator("entity_type")
    @classmethod
    def validate_optional_entity_type(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        if v not in LEGAL_ENTITY_TYPES:
            raise ValueError(f"VAL_INVALID_ENTITY_TYPE: '{v}' is not a legal entity_type")
        return v

    @field_validator("cost_delta")
    @classmethod
    def validate_optional_cost_delta(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        return normalize_decimal_string(v, field_name="costDelta")


MAX_BRANCH_MODIFY_COMMENT_LENGTH = 1000


class BranchModifyRequest(CamelModel):
    """Request wire model for POST /api/branches/{brc_id}/modify."""

    comment: str

    @field_validator("comment")
    @classmethod
    def validate_comment(cls, v: str) -> str:
        trimmed = v.strip()
        if not trimmed:
            raise ValueError("VAL_EMPTY_BRANCH_MODIFY_COMMENT: A non-empty modification comment is required.")
        if len(trimmed) > MAX_BRANCH_MODIFY_COMMENT_LENGTH:
            raise ValueError(
                f"VAL_BRANCH_MODIFY_COMMENT_TOO_LONG: Comment exceeds {MAX_BRANCH_MODIFY_COMMENT_LENGTH} characters."
            )
        return trimmed

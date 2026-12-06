"""Pydantic v2 wire schemas for binary proposal votes (docs/PANCHAMI.md §9.4, §11, §12)."""

from typing import Optional

from pydantic import Field, model_validator

from . import CamelModel


class VoteCreate(CamelModel):
    """Request wire model for casting a binary ('yes' | 'no') vote on a proposal."""

    prp_id: str = Field(..., alias="prpId")
    value: str = Field(..., pattern="^(yes|no)$")
    comment: Optional[str] = None

    @model_validator(mode="after")
    def validate_no_vote_comment(self) -> "VoteCreate":
        """Enforce Rule 2 (§9.4 / §12): NO votes require a non-empty trimmed comment."""
        if self.value == "no":
            trimmed = (self.comment or "").strip()
            if not trimmed:
                raise ValueError(
                    "VAL_EMPTY_NO_COMMENT: A non-empty comment explaining the objection is required when voting NO."
                )
            self.comment = trimmed
        return self


class VoteResponse(CamelModel):
    """Response wire model representing a persisted vote record."""

    vot_id: str = Field(..., alias="votId")
    prp_id: str = Field(..., alias="prpId")
    user_id: str = Field(..., alias="userId")
    value: str
    comment: Optional[str] = None
    cast_at: str = Field(..., alias="castAt")

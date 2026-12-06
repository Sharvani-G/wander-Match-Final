"""Pydantic v2 wire schemas for solo group and tour guide matching."""

from typing import Optional

from pydantic import field_validator

from . import CamelModel, normalize_decimal_string


class GuideMatchInput(CamelModel):
    city: str
    maxBudget: Optional[str] = None

    @field_validator("maxBudget")
    @classmethod
    def validate_max_budget(cls, v: Optional[str]) -> Optional[str]:
        """Validate optional maxBudget as a finite 2-decimal string when provided."""
        if v is None:
            return None
        return normalize_decimal_string(v, field_name="maxBudget")

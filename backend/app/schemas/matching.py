"""Pydantic v2 wire schemas for solo group and tour guide matching."""

from decimal import Decimal
from typing import Optional

from pydantic import field_validator

from . import CamelModel, normalize_decimal_string


class GuideMatchInput(CamelModel):
    city: str
    maxBudget: Optional[str] = None

    @field_validator("city")
    @classmethod
    def validate_city(cls, v: str) -> str:
        """Require non-empty trimmed city name."""
        trimmed = v.strip()
        if not trimmed:
            raise ValueError("VAL_EMPTY_CITY: city must not be empty.")
        return trimmed

    @field_validator("maxBudget")
    @classmethod
    def validate_max_budget(cls, v: Optional[str]) -> Optional[str]:
        """Validate optional maxBudget as a non-negative finite 2-decimal string."""
        if v is None:
            return None
        normalized = normalize_decimal_string(v, field_name="maxBudget")
        if Decimal(normalized) < Decimal("0.00"):
            raise ValueError("VAL_NEGATIVE_BUDGET: maxBudget must be non-negative.")
        return normalized

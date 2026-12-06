"""Shared Pydantic v2 wire schema helpers for WanderMatch transport contracts."""

from decimal import Decimal

from pydantic import BaseModel, ConfigDict


def to_camel(snake_str: str) -> str:
    """Convert snake_case field names to camelCase for JSON wire serialization."""
    parts = snake_str.split("_")
    return parts[0] + "".join(x.title() for x in parts[1:])


def normalize_decimal_string(v: str, field_name: str = "amount") -> str:
    """Validate and format a finite monetary decimal string to 2 decimal places."""
    try:
        d = Decimal(v)
        if not d.is_finite():
            raise ValueError("Must be a finite decimal")
        return f"{d:.2f}"
    except Exception:
        raise ValueError(f"{field_name} must be a valid formatted decimal string (e.g. '15.00')")


class CamelModel(BaseModel):
    """Base wire model enforcing camelCase JSON aliases while accepting snake_case."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

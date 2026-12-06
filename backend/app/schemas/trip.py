"""Pydantic v2 wire schemas for trips, itinerary items, join requests, chat, and photos."""

from datetime import date
from typing import Any, Dict, List, Optional

from pydantic import Field, field_validator, model_validator

from . import CamelModel, normalize_decimal_string


class CreateTripPhase1Input(CamelModel):
    title: str
    destinationCityId: str
    startDate: date
    endDate: date
    partySize: int = Field(..., ge=2)
    mode: str  # 'Mode A' | 'Mode NA'
    visibility: Optional[str] = "public"  # 'public' | 'private'
    notes: Optional[str] = None
    saveAsDraft: bool = False  # True = status='draft', False = status='planning'

    @model_validator(mode="after")
    def validate_date_range(self) -> "CreateTripPhase1Input":
        """Ensure endDate is on or after startDate (§9.2.D)."""
        if self.endDate < self.startDate:
            raise ValueError("endDate must be on or after startDate")
        return self


class ItineraryItemInput(CamelModel):
    dayIndex: int  # 1-based, e.g. Day 1 = 1
    sortOrder: int  # order within the day
    startsAt: Optional[str] = None  # ISO-8601 or "HH:MM"
    endsAt: Optional[str] = None
    title: str
    description: Optional[str] = None  # stored as explanation in itinerary_items
    entityType: Optional[str] = None  # e.g. 'poi', 'hotel', 'meal', 'free'
    entityId: Optional[str] = None
    cost: str  # money as string e.g. "65.00"
    currency: str  # ISO-4217

    @field_validator("cost")
    @classmethod
    def validate_cost_decimal_string(cls, v: str) -> str:
        """Normalize finite monetary strings to 2 decimal places (§4.3)."""
        return normalize_decimal_string(v, field_name="cost")


class AddItineraryItemsInput(CamelModel):
    items: List[ItineraryItemInput]
    expectedVersion: int  # MUST be sent — used for optimistic concurrency


class TripUpdateInput(CamelModel):
    title: Optional[str] = None
    notes: Optional[str] = None
    status: Optional[str] = None
    mode: Optional[str] = None
    visibility: Optional[str] = None


class TripResponse(CamelModel):
    trpId: str
    title: str
    destinationCityId: str
    startDate: str
    endDate: str
    partySize: int
    mode: str
    status: str
    notes: Optional[str] = None
    ownerId: str
    inviteLink: Optional[str] = None  # null for drafts
    itinerary: Optional[Dict[str, Any]] = None


class JoinRequestInput(CamelModel):
    message: Optional[str] = None


class JoinRequestResponse(CamelModel):
    requestId: str
    tripId: str
    userId: str
    status: str  # 'pending' | 'approved' | 'rejected'
    message: Optional[str] = None
    createdAt: str
    autoApproved: bool


class JoinByCodeInput(CamelModel):
    code: str
    message: Optional[str] = None


MAX_CHAT_CONTENT_LENGTH = 2000


class ChatMessageInput(CamelModel):
    content: str
    isProposal: bool = False
    proposalRefId: Optional[str] = None

    @field_validator("content")
    @classmethod
    def validate_content(cls, v: str) -> str:
        """Enforce non-empty trimmed chat content within maximum length bounds."""
        trimmed = v.strip()
        if not trimmed:
            raise ValueError("VAL_EMPTY_CHAT_MESSAGE: Chat message content cannot be empty.")
        if len(trimmed) > MAX_CHAT_CONTENT_LENGTH:
            raise ValueError(
                f"VAL_CHAT_MESSAGE_TOO_LONG: Chat message exceeds maximum length of {MAX_CHAT_CONTENT_LENGTH} characters."
            )
        return trimmed


class PhotoCreateInput(CamelModel):
    photoUrl: str
    caption: Optional[str] = None
    folder: Optional[str] = None

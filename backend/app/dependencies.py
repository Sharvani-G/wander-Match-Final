"""FastAPI dependency injection seams for Sharvani's in-process domain services (docs/PANCHAMI.md §10.2)."""

import importlib
from typing import Any

from fastapi import Depends, HTTPException, status
from sqlalchemy.orm import Session

from .database import get_db
from .models.provided import Trip, TripMember

ACTIVE_MEMBER_STATUSES = ("active", "accepted")


def verify_trip_member(db: Session, trip_id: str, user_id: str) -> Trip:
    """Verify trip exists and user is its owner or an active/accepted member."""
    trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
    if not trip:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Trip '{trip_id}' not found",
        )
    if trip.owner_user_id == user_id:
        return trip
    member = db.query(TripMember).filter(
        TripMember.trip_id == trip_id,
        TripMember.user_id == user_id,
        TripMember.status.in_(ACTIVE_MEMBER_STATUSES),
    ).first()
    if not member:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"User '{user_id}' is not an authorized member of trip '{trip_id}'",
        )
    return trip


def _load_domain_service(module_name: str, service_label: str) -> Any:
    """Lazily import a Sharvani-owned domain service or raise a deliberate 503 error."""
    full_module = f"backend.app.services.{module_name}"
    try:
        return importlib.import_module(full_module)
    except ModuleNotFoundError as exc:
        if exc.name in (full_module, "backend.app.services", module_name):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Domain service '{service_label}' is not available (missing {full_module}).",
            ) from exc
        raise


def get_consensus_service(db: Session = Depends(get_db)) -> Any:
    """Provide Sharvani's in-process consensus_service."""
    return _load_domain_service("consensus_service", "consensus_service")


def get_voting_service(db: Session = Depends(get_db)) -> Any:
    """Provide Sharvani's in-process voting_service."""
    return _load_domain_service("voting_service", "voting_service")


def get_trip_service(db: Session = Depends(get_db)) -> Any:
    """Provide Sharvani's in-process trip_service."""
    return _load_domain_service("trip_service", "trip_service")


def get_security_service(db: Session = Depends(get_db)) -> Any:
    """Provide Sharvani's in-process security service."""
    return _load_domain_service("security", "security")

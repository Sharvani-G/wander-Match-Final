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


def _load_domain_service_instance(
    module_name: str, class_name: str, service_label: str
) -> Any:
    """Lazily import and instantiate a Sharvani-owned domain service or raise 503."""
    full_module = f"backend.app.services.{module_name}"
    try:
        module = importlib.import_module(full_module)
    except ModuleNotFoundError as exc:
        if exc.name in (full_module, "backend.app.services", module_name):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Domain service '{service_label}' is not available (missing {full_module}).",
            ) from exc
        raise

    service_cls = getattr(module, class_name, None)
    if service_cls is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Domain service '{service_label}' is not available (missing {class_name}).",
        )
    return service_cls()


def get_consensus_service(db: Session = Depends(get_db)) -> Any:
    """Provide Sharvani's ConsensusDomainService instance (overridable in tests)."""
    return _load_domain_service_instance(
        "consensus_service", "ConsensusDomainService", "consensus_service"
    )


def get_proposal_service(db: Session = Depends(get_db)) -> Any:
    """Provide Sharvani's ProposalDomainService instance (overridable in tests)."""
    return _load_domain_service_instance(
        "proposal_service", "ProposalDomainService", "proposal_service"
    )


def get_voting_service(db: Session = Depends(get_db)) -> Any:
    """Provide Sharvani's VotingDomainService instance (overridable in tests)."""
    return _load_domain_service_instance(
        "voting_service", "VotingDomainService", "voting_service"
    )


def get_trip_service(db: Session = Depends(get_db)) -> Any:
    """Provide Sharvani's TripDomainService instance (overridable in tests)."""
    return _load_domain_service_instance(
        "trip_service", "TripDomainService", "trip_service"
    )


def get_photo_service(db: Session = Depends(get_db)) -> Any:
    """Provide Sharvani's PhotoPersistenceService instance (overridable in tests)."""
    return _load_domain_service_instance(
        "photo_service", "PhotoPersistenceService", "photo_service"
    )


def get_security_service(db: Session = Depends(get_db)) -> Any:
    """Provide Sharvani's SecurityService instance (overridable in tests)."""
    return _load_domain_service_instance(
        "security_service", "SecurityService", "security_service"
    )


def get_face_recognition_adapter() -> Any:
    """Provide Panchami's DeepFace HTTP adapter (overridable in tests)."""
    from .adapters.face_recognition_adapter import FaceRecognitionAdapter

    return FaceRecognitionAdapter()

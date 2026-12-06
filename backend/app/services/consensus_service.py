"""
Sharvani Authoritative Consensus Orchestrator & Domain Service.
Implements:
1. Mode A (Admin-led) and Mode NA (Democratic collaborative consensus) state machines.
2. Two-phase Short-Transaction Snapshot-and-Commit pattern across external async AI generation.
3. Durable timing with injectable IClock (UTC timestamps, first-NO timer, authoritative slot closes_at).
4. Guarded CAS itinerary version increments and atomic branch partitioning.
5. RevisionHistory audit logging and safe full-state restoration / rollback with mandatory concurrency control.
6. Unanimous chat overrides strictly bound to a single exact persisted proposed change.
7. Revalidated evidence guards for early branching (complete search, all infeasible, hard constraints conflict)
   and round-cap branching (round 3 AND closed window).
8. Durable slot clarifications tracking and end-to-end logical state freshness invalidation.
"""
import uuid
import json
import hashlib
import math
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, List, Optional, Set, Tuple

from sqlalchemy.orm import Session

from backend.app.models.provided import Trip, TripMember, Itinerary, ItineraryItem, Proposal, Vote
from backend.app.models.additive import SlotConsensus, Branch, BranchMember, RevisionHistory, SlotClarification
from backend.app.utils.clock import IClock, SystemClock
from backend.app.ai.schemas import compute_state_fingerprint as ai_compute_state_fingerprint, ConstraintType, LEGAL_ITEM_TYPES
from backend.app.ai.feasibility_validator import validate_plan
from backend.app.services.proposal_service import ProposalDomainService
from backend.app.services.audit_service import (
    AuditPersistenceService,
    extract_validation_status,
    SUPPORTED_SCHEMA_VALIDATION_OUTCOMES,
    SUPPORTED_FEASIBILITY_VALIDATION_OUTCOMES,
    SUPPORTED_VERIFICATION_STATUSES
)
from backend.app.services.contracts import (
    IConsensusDomainService,
    ConsensusDomainEvent,
    DomainError,
    EntityNotFoundError,
    UnauthorizedDomainActionError,
    VersionConflictError,
    ProposalScopeMismatchError,
    IneligibleCandidateError,
    ConsensusNotReachedError,
    InvalidStateTransitionError,
    EarlyBranchingUnavailableError,
    PartitionValidationError,
    MalformedPayloadError,
    MalformedAuditPayloadError,
    LeaseExpiredError,
    ConcurrentReconciliationError,
    StaleSnapshotError,
)

DEFAULT_LEASE_TTL_SECONDS = 30
DEFAULT_WINDOW_MINUTES = 10


def validate_branch_partition(electorate_members: Set[str], branches: List[Dict[str, Any]]) -> None:
    """
    Validates mathematical partition properties:
    1. Completeness: Union of branch members == electorate_members
    2. Disjointness: Intersection of any two branches is empty
    3. No invented members: No outsider users
    4. Non-empty branches: Every branch has at least one member
    Raises PartitionValidationError if violated.
    """
    if not electorate_members:
        if branches:
            raise PartitionValidationError("Empty electorate cannot produce non-empty branches")
        return

    seen_users: Set[str] = set()

    for idx, b in enumerate(branches):
        members = b.get("member_user_ids", [])
        if not members:
            raise PartitionValidationError(f"Branch at index {idx} ('{b.get('title')}') has no members")

        for u in members:
            if u not in electorate_members:
                raise PartitionValidationError(f"Branch at index {idx} contains outsider/invented user '{u}'")
            if u in seen_users:
                raise PartitionValidationError(f"User '{u}' is assigned to multiple branches (disjointness violated)")
            seen_users.add(u)

    missing = electorate_members - seen_users
    if missing:
        raise PartitionValidationError(f"Electorate members missing from branch partition: {sorted(missing)}")


def verify_early_branch_feasibility_evidence(
    db: Session,
    item_id: str,
    itinerary_id: str,
    slot_consensus: SlotConsensus,
    itinerary_item: ItineraryItem,
    trip: Trip,
    electorate_members: Set[str],
    current_fingerprint: str,
    server_reconciliation_context: Optional[Dict[str, Any]],
    ai_result: Dict[str, Any]
) -> bool:
    """
    Authoritative verification of deterministic early branching evidence.

    AUTHORITY BOUNDARY ENFORCEMENT:
    Automatic early branching prior to round cap (round 3) is explicitly UNAVAILABLE.
    Caller-controlled / AI-callback evidence cannot establish:
      1. Authoritative catalog search scope or catalog completeness.
      2. Verified external pricing, inventory availability, or road transit feasibility.
      3. Immutable traveler constraints (unverified AI extractions are nonbinding).

    Calling this interface fails closed with EarlyBranchingUnavailableError.
    No caller-supplied candidate records, traveler constraints, or completeness flags
    are accepted as authoritative evidence.
    """
    raise EarlyBranchingUnavailableError(
        "ERR_EARLY_BRANCHING_UNAVAILABLE: Automatic early branching prior to round cap (round 3) is unavailable. "
        "Authoritative server-side evidence prerequisites (constraint provenance, untruncated candidate retrieval scope, "
        "and approved feasibility policy) are not established; caller/callback evidence cannot authorize early branching."
    )


def canonicalize_extracted_constraints(constraints: Optional[List[Any]]) -> List[Dict[str, Any]]:
    """
    Normative canonical serializer for structured objection constraints.
    Preserves exact types, booleans, and sorts deterministically.
    """
    normalized = []
    for c in constraints or []:
        if isinstance(c, str):
            normalized.append({
                "currency": None,
                "type": "unstructured_constraint",
                "unit": None,
                "value": c.strip()
            })
        elif isinstance(c, dict):
            norm_c = {}
            for k, v in sorted(c.items()):
                k_str = str(k).strip()
                if k_str == "type":
                    norm_c["type"] = str(v).strip().lower() if v is not None else ""
                elif k_str == "currency":
                    norm_c["currency"] = str(v).strip().upper() if v else None
                elif k_str == "unit":
                    norm_c["unit"] = str(v).strip().lower() if v else None
                elif isinstance(v, bool):  # MUST precede int check
                    norm_c[k_str] = v
                elif isinstance(v, int):
                    norm_c[k_str] = v
                elif isinstance(v, (float, Decimal)):
                    norm_c[k_str] = str(v)
                elif isinstance(v, str):
                    norm_c[k_str] = v.strip()
                elif v is None:
                    norm_c[k_str] = None
                elif isinstance(v, (dict, list)):
                    norm_c[k_str] = json.loads(json.dumps(v, sort_keys=True))
                else:
                    norm_c[k_str] = str(v)

            if "type" not in norm_c:
                norm_c["type"] = "general"
            if "currency" not in norm_c:
                norm_c["currency"] = None
            if "unit" not in norm_c:
                norm_c["unit"] = None
            if "value" not in norm_c:
                norm_c["value"] = None

            normalized.append(norm_c)
        else:
            raise MalformedPayloadError(f"ERR_MALFORMED_CONSTRAINT: Expected dict or str, got {type(c).__name__}")

    return sorted(normalized, key=lambda x: json.dumps(x, sort_keys=True))


def canonicalize_clarifications(clarifications: Optional[List[Any]]) -> List[Dict[str, Any]]:
    """
    Normative canonical serializer for slot clarification records.
    Ensures deterministic ordering and tie-breaking by (vote_id, user_id, clarification_id).
    Database row arrival ordering can never alter the output.
    """
    canonical_list = []
    for c in clarifications or []:
        if not isinstance(c, dict):
            raise MalformedPayloadError(f"ERR_MALFORMED_CLARIFICATION: Expected dict, got {type(c).__name__}")
        v_id = str(c.get("vote_id", "")).strip()
        u_id = str(c.get("user_id", "")).strip()
        clar_id = str(c.get("clarification_id") or c.get("id") or "").strip()
        text = str(c.get("clarification_text", "")).strip()
        raw_constraints = c.get("extracted_constraints", [])
        norm_constraints = canonicalize_extracted_constraints(raw_constraints)
        rev = int(c.get("revision", 1) or 1)

        if not clar_id:
            tie_breaker = hashlib.sha256(f"{text}|{json.dumps(norm_constraints, sort_keys=True)}".encode()).hexdigest()[:16]
        else:
            tie_breaker = clar_id

        canonical_list.append({
            "clarification_id": tie_breaker,
            "clarification_text": text,
            "extracted_constraints": norm_constraints,
            "revision": rev,
            "user_id": u_id,
            "vote_id": v_id
        })

    return sorted(canonical_list, key=lambda x: (x["vote_id"], x["user_id"], x["clarification_id"]))


def compute_state_fingerprint(
    slot_proposals: List[Proposal],
    slot_votes: List[Vote],
    electorate_members: Set[str],
    trip_mode: str,
    clarifications: Optional[List[Dict[str, Any]]] = None
) -> str:
    """
    Computes a deterministic SHA256 canonical state fingerprint across all proposals, votes,
    and durable clarifications for a slot.
    Captures complete proposal content (title, entity_type, entity_id, cost_delta, currency, rationale, cycle)
    and canonicalized clarifications.
    """
    canonical_state = {
        "proposals": [
            {
                "id": p.proposal_id,
                "action": p.action,
                "status": p.status,
                "title": getattr(p, "title", None) or "",
                "entity_type": getattr(p, "entity_type", None) or "",
                "entity_id": getattr(p, "entity_id", None) or "",
                "cost_delta": str(p.cost_delta) if getattr(p, "cost_delta", None) is not None else "0.00",
                "currency": getattr(p, "currency", None) or "USD",
                "rationale": getattr(p, "rationale", None) or "",
                "proposed_by_user_id": getattr(p, "proposed_by_user_id", None) or "",
                "consensus_cycle": getattr(p, "consensus_cycle", None) or 1,
            }
            for p in sorted(slot_proposals, key=lambda x: x.proposal_id)
        ],
        "votes": [
            {
                "p": v.proposal_id,
                "u": v.user_id,
                "val": v.value,
                "c": v.comment or "",
                "created_at": v.created_at.isoformat() if getattr(v, "created_at", None) else None
            }
            for v in sorted(slot_votes, key=lambda x: (x.proposal_id, x.user_id))
        ],
        "clarifications": canonicalize_clarifications(clarifications),
        "electorate": sorted(list(electorate_members)),
        "mode": trip_mode
    }
    return ai_compute_state_fingerprint(canonical_state)


def get_slot_clarifications_payload(db: Session, item_id: str, consensus_cycle: int) -> List[Dict[str, Any]]:
    """Retrieves authoritative durable clarification records for the slot and cycle."""
    rows = db.query(SlotClarification).filter(
        SlotClarification.item_id == item_id,
        SlotClarification.consensus_cycle == consensus_cycle
    ).all()
    return [
        {
            "clarification_id": r.clarification_id,
            "vote_id": r.vote_id,
            "user_id": r.user_id,
            "clarification_text": r.clarification_text,
            "extracted_constraints": r.extracted_constraints or [],
            "revision": r.revision
        }
        for r in rows
    ]


class ConsensusDomainService(IConsensusDomainService):
    """
    Authoritative implementation of WanderMatch slot consensus orchestration.
    Coordinates short transactions, timing deadlines, state machine transitions, and concurrency control.
    """

    def __init__(
        self,
        clock: Optional[IClock] = None,
        window_duration: timedelta = timedelta(minutes=DEFAULT_WINDOW_MINUTES),
        lease_ttl: timedelta = timedelta(seconds=DEFAULT_LEASE_TTL_SECONDS)
    ):
        self._clock = clock or SystemClock()
        self._window_duration = window_duration
        self._lease_ttl = lease_ttl
        self._proposal_service = ProposalDomainService()
        self._audit_service = AuditPersistenceService()

    def _to_utc_aware(self, dt: Any) -> Optional[datetime]:
        """Normalizes datetime to timezone-aware UTC. Fails closed on invalid types."""
        if dt is None:
            return None
        if not isinstance(dt, datetime):
            raise MalformedPayloadError(f"Expected datetime or None for timestamp, got {type(dt).__name__}")
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    def _sanitize_user_comments(self, comments: List[Any]) -> List[str]:
        """
        Sanitizes raw user comments according to docs/AI.md §8.1 and §8.3:
        - Strips HTML/XML tags
        - Redacts credentials, tokens, emails, phone numbers, and potential injection patterns
        - Enforces maximum string length per comment
        """
        if not comments:
            return []
        import re
        sanitized = []
        for c in comments:
            if not c:
                continue
            text_str = str(c).strip()
            # 1. Strip XML/HTML tags
            text_str = re.sub(r"<[^>]+>", "", text_str)
            # 2. Redact email addresses
            text_str = re.sub(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+", "[REDACTED_EMAIL]", text_str)
            # 3. Redact potential phone numbers (7+ digits)
            text_str = re.sub(r"\b(?:\+?\d{1,3}[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b", "[REDACTED_PHONE]", text_str)
            # 4. Redact bearer tokens or auth headers
            text_str = re.sub(r"(?i)\b(bearer\s+[a-zA-Z0-9_.-]+|token[:=]\s*[a-zA-Z0-9_.-]+)", "[REDACTED_TOKEN]", text_str)
            # 5. Redact credential phrases
            text_str = re.sub(r"(?i)\b(password|secret|key|api_key)[:=]\s*\S+", "[REDACTED_CREDENTIAL]", text_str)
            # 6. Enforce max length
            if len(text_str) > 280:
                text_str = text_str[:277] + "..."
            clean_val = text_str.strip()
            if clean_val:
                sanitized.append(clean_val)
        return sanitized

    # --- Clarification Domain Operations ---

    def submit_clarification(
        self,
        db: Session,
        item_id: str,
        vote_id: str,
        user_id: str,
        clarification_text: str,
        expected_version: int,
        extracted_constraints: Optional[List[Dict[str, Any]]] = None
    ) -> Dict[str, Any]:
        """
        Durable clarification submission by the dissenting vote author.
        Validates actor ownership, checks expected itinerary version, normalizes structured constraints,
        and persists into slot_clarifications table without bumping master itinerary version.
        """
        now = self._clock.now()
        if not clarification_text or not clarification_text.strip():
            raise MalformedPayloadError("Clarification text cannot be blank")

        try:
            slot_consensus = db.query(SlotConsensus).filter(
                SlotConsensus.item_id == item_id
            ).with_for_update().first()
            if not slot_consensus:
                raise EntityNotFoundError(f"SlotConsensus for item_id '{item_id}' not found")

            itinerary_item = db.query(ItineraryItem).filter(ItineraryItem.item_id == item_id).first()
            if not itinerary_item:
                raise EntityNotFoundError(f"ItineraryItem '{item_id}' not found")

            itinerary = db.query(Itinerary).filter(Itinerary.itinerary_id == itinerary_item.itinerary_id).first()
            if not itinerary:
                raise EntityNotFoundError("Itinerary not found")

            if itinerary.version != expected_version:
                raise VersionConflictError(f"Itinerary version mismatch: expected {expected_version}, got {itinerary.version}")

            trip = db.query(Trip).filter(Trip.trip_id == itinerary.trip_id).first()
            if not trip:
                raise EntityNotFoundError("Trip not found")

            # Verify caller membership
            member = db.query(TripMember).filter(
                TripMember.trip_id == trip.trip_id,
                TripMember.user_id == user_id,
                TripMember.status == "active"
            ).first()
            if not member:
                raise UnauthorizedDomainActionError(f"User '{user_id}' is not an active member of trip '{trip.trip_id}'")

            # Verify vote exists, targets this item, and author matches user_id
            vote = db.query(Vote).filter(Vote.vote_id == vote_id).first()
            if not vote:
                raise EntityNotFoundError(f"Vote '{vote_id}' not found")
            if vote.user_id != user_id:
                raise UnauthorizedDomainActionError(f"User '{user_id}' is not the author of vote '{vote_id}'")
            if vote.value != "no":
                raise InvalidStateTransitionError(f"Clarifications are only applicable to dissenting 'no' votes, got '{vote.value}'")

            prop = db.query(Proposal).filter(Proposal.proposal_id == vote.proposal_id).first()
            if not prop or prop.target_item_id != item_id:
                raise ProposalScopeMismatchError(f"Vote '{vote_id}' targets proposal for item '{getattr(prop, 'target_item_id', None)}', not '{item_id}'")

            norm_constraints = canonicalize_extracted_constraints(extracted_constraints)

            clar = db.query(SlotClarification).filter(
                SlotClarification.vote_id == vote_id,
                SlotClarification.consensus_cycle == slot_consensus.consensus_cycle
            ).with_for_update().first()

            if clar:
                clar.clarification_text = clarification_text.strip()
                clar.extracted_constraints = norm_constraints
                clar.revision += 1
                clar.updated_at = now
            else:
                clar_id = f"cla_{uuid.uuid4().hex[:12]}"
                clar = SlotClarification(
                    clarification_id=clar_id,
                    item_id=item_id,
                    vote_id=vote_id,
                    user_id=user_id,
                    consensus_cycle=slot_consensus.consensus_cycle,
                    clarification_text=clarification_text.strip(),
                    extracted_constraints=norm_constraints,
                    revision=1,
                    created_at=now,
                    updated_at=now
                )
                db.add(clar)

            db.commit()
            return {
                "status": "CLARIFICATION_ACCEPTED",
                "clarification_id": clar.clarification_id,
                "slot_id": item_id,
                "vote_id": vote_id,
                "cycle": slot_consensus.consensus_cycle,
                "revision": clar.revision
            }
        except Exception:
            db.rollback()
            raise

    # --- Phase 1: Short Read Transaction & Lease Acquisition ---

    def start_async_reconciliation(
        self,
        db: Session,
        item_id: str,
        requesting_user_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Phase 1: Acquires a short row-lock on SlotConsensus, validates state, durably records
        a lease token and expiry, snapshots canonical projection (including authoritative durable clarifications),
        and commits to release DB locks.
        """
        now = self._clock.now()

        try:
            slot_consensus = db.query(SlotConsensus).filter(
                SlotConsensus.item_id == item_id
            ).with_for_update().first()

            if not slot_consensus:
                raise EntityNotFoundError(f"SlotConsensus for item_id '{item_id}' not found")

            if slot_consensus.slot_status in ("CONFIRMED", "BRANCHED"):
                raise InvalidStateTransitionError(
                    f"Slot '{item_id}' is in terminal status '{slot_consensus.slot_status}'; reconciliation not permitted"
                )

            itinerary_item = db.query(ItineraryItem).filter(ItineraryItem.item_id == item_id).first()
            if not itinerary_item:
                raise EntityNotFoundError(f"ItineraryItem '{item_id}' not found")

            itinerary = db.query(Itinerary).filter(Itinerary.itinerary_id == itinerary_item.itinerary_id).first()
            if not itinerary:
                raise EntityNotFoundError(f"Itinerary '{itinerary_item.itinerary_id}' not found")

            trip = db.query(Trip).filter(Trip.trip_id == itinerary.trip_id).first()
            if not trip:
                raise EntityNotFoundError(f"Trip '{itinerary.trip_id}' not found")

            if trip.mode not in ("Mode A", "Mode NA"):
                raise InvalidStateTransitionError(f"Unknown or invalid trip governance mode: '{trip.mode}'")

            # Verify caller membership if requesting_user_id is provided
            if requesting_user_id:
                member = db.query(TripMember).filter(
                    TripMember.trip_id == trip.trip_id,
                    TripMember.user_id == requesting_user_id,
                    TripMember.status == "active"
                ).first()
                if not member:
                    raise UnauthorizedDomainActionError(f"User '{requesting_user_id}' is not an active member of trip '{trip.trip_id}'")

            # Bound generation attempts (limit 2 per slot)
            current_attempts = getattr(slot_consensus, "generation_attempts", 0) or 0
            if current_attempts >= 2:
                raise InvalidStateTransitionError(
                    f"Maximum reconciliation generation attempts (2) exceeded for slot '{item_id}'"
                )

            # Atomic live claim check
            active_expiry = self._to_utc_aware(getattr(slot_consensus, "lease_expires_at", None))
            active_token = getattr(slot_consensus, "lease_token", None)
            if active_token and active_expiry is not None and now < active_expiry:
                db.rollback()
                return {
                    "status": "CONCURRENT_CLAIM_ACTIVE",
                    "active_lease_expires_at": active_expiry.isoformat(),
                    "message": "Reconciliation already in progress for this slot"
                }

            # Acquire & persist unique lease atomically
            lease_token = f"lease_{uuid.uuid4().hex}"
            lease_expires_at = now + self._lease_ttl

            slot_consensus.lease_token = lease_token
            slot_consensus.lease_expires_at = lease_expires_at
            slot_consensus.generation_attempts = current_attempts + 1

            # Canonical state capture
            slot_proposals = db.query(Proposal).filter(
                Proposal.itinerary_id == itinerary.itinerary_id,
                Proposal.target_item_id == item_id
            ).all()
            proposal_ids = [p.proposal_id for p in slot_proposals]
            slot_votes = []
            if proposal_ids:
                slot_votes = db.query(Vote).filter(Vote.proposal_id.in_(proposal_ids)).all()

            electorate_members = {
                m.user_id for m in db.query(TripMember).filter(
                    TripMember.trip_id == itinerary.trip_id,
                    TripMember.status == "active",
                    TripMember.role != "viewer"
                ).all()
            }

            trip_mode = trip.mode
            # Authoritative retrieval of persisted durable clarifications
            clarifications_payload = get_slot_clarifications_payload(db, item_id, slot_consensus.consensus_cycle)

            state_fingerprint = compute_state_fingerprint(
                slot_proposals=slot_proposals,
                slot_votes=slot_votes,
                electorate_members=electorate_members,
                trip_mode=trip_mode,
                clarifications=clarifications_payload
            )
            slot_consensus.snapshot_fingerprint = state_fingerprint

            snapshot = {
                "item_id": item_id,
                "itinerary_id": itinerary.itinerary_id,
                "trip_id": itinerary.trip_id,
                "consensus_cycle": slot_consensus.consensus_cycle,
                "itinerary_version": itinerary.version,
                "current_round": slot_consensus.current_round,
                "trip_mode": trip_mode,
                "state_fingerprint": state_fingerprint,
                "lease_token": lease_token,
                "lease_expires_at": lease_expires_at.isoformat(),
                "snapshot_timestamp": now.isoformat(),
            }

            db.commit()

            return {
                "status": "DISPATCHED",
                "lease_token": lease_token,
                "snapshot": snapshot,
                "current_round": slot_consensus.current_round,
                "generation_attempts": slot_consensus.generation_attempts
            }
        except Exception:
            db.rollback()
            raise

    # --- Phase 2: Short Write Transaction & Guarded Commit ---

    def commit_reconciliation_result(
        self,
        db: Session,
        item_id: str,
        lease_token: str,
        snapshot: Dict[str, Any],
        ai_result: Dict[str, Any],
        initiating_user_id: str,
        server_reconciliation_context: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        Phase 2: Re-acquires row locks, verifies lease ownership and OCC version/fingerprint freshness.
        Independently queries current clarification state from persistence to verify freshness.
        Enforces server authority:
        - Mode A AI callbacks are strictly advisory.
        - Mode NA branching requires closed round 3 window OR complete-catalog hard-constraint incompatibility evidence.
        """
        now = self._clock.now()
        snapshot_version = snapshot.get("itinerary_version")
        snapshot_cycle = snapshot.get("consensus_cycle")

        try:
            slot_consensus = db.query(SlotConsensus).filter(
                SlotConsensus.item_id == item_id
            ).with_for_update().first()
            if not slot_consensus:
                raise EntityNotFoundError(f"SlotConsensus for item_id '{item_id}' not found")

            itinerary_item = db.query(ItineraryItem).filter(ItineraryItem.item_id == item_id).first()
            if not itinerary_item:
                raise EntityNotFoundError(f"ItineraryItem '{item_id}' not found")

            itinerary = db.query(Itinerary).filter(
                Itinerary.itinerary_id == itinerary_item.itinerary_id
            ).with_for_update().first()
            if not itinerary:
                raise EntityNotFoundError(f"Itinerary '{itinerary_item.itinerary_id}' not found")

            trip = db.query(Trip).filter(Trip.trip_id == itinerary.trip_id).first()
            if not trip:
                raise EntityNotFoundError(f"Trip not found")

            if trip.mode not in ("Mode A", "Mode NA"):
                raise InvalidStateTransitionError(f"Unknown or invalid trip governance mode: '{trip.mode}'")
            trip_mode = trip.mode

            caller_member = db.query(TripMember).filter(
                TripMember.trip_id == trip.trip_id,
                TripMember.user_id == initiating_user_id,
                TripMember.status == "active"
            ).first()
            if not caller_member:
                raise UnauthorizedDomainActionError(f"Initiator '{initiating_user_id}' is not an active trip member")

            # Fail-Closed Lease Claim Verification
            active_token = getattr(slot_consensus, "lease_token", None)
            active_expiry = self._to_utc_aware(getattr(slot_consensus, "lease_expires_at", None))

            if not active_token:
                db.rollback()
                return {
                    "status": "DISCARDED_NO_ACTIVE_CLAIM",
                    "reason": "No active lease claim exists for this slot (already cleared or expired)"
                }

            if active_token != lease_token:
                db.rollback()
                return {
                    "status": "DISCARDED_SUPERSEDED_LEASE",
                    "reason": f"Lease token mismatch: stored '{active_token}' != callback '{lease_token}'"
                }

            if active_expiry is None or now >= active_expiry:
                slot_consensus.lease_token = None
                slot_consensus.lease_expires_at = None
                db.commit()
                return {
                    "status": "DISCARDED_LEASE_EXPIRED",
                    "reason": f"Lease expired before reconciliation committed (expiry={active_expiry}, now={now})"
                }

            # Revalidate state fingerprint (proposals, votes, and persisted clarifications)
            slot_proposals = db.query(Proposal).filter(
                Proposal.itinerary_id == itinerary.itinerary_id,
                Proposal.target_item_id == item_id
            ).all()
            proposal_ids = [p.proposal_id for p in slot_proposals]
            slot_votes = []
            if proposal_ids:
                slot_votes = db.query(Vote).filter(Vote.proposal_id.in_(proposal_ids)).all()

            electorate_members = {
                m.user_id for m in db.query(TripMember).filter(
                    TripMember.trip_id == itinerary.trip_id,
                    TripMember.status == "active",
                    TripMember.role != "viewer"
                ).all()
            }

            # Independently query current durable clarifications
            current_clarifications = get_slot_clarifications_payload(db, item_id, slot_consensus.consensus_cycle)

            current_fingerprint = compute_state_fingerprint(
                slot_proposals=slot_proposals,
                slot_votes=slot_votes,
                electorate_members=electorate_members,
                trip_mode=trip_mode,
                clarifications=current_clarifications
            )

            server_ctx = server_reconciliation_context or {}

            # Authoritative server evidence separation & representation validation:
            # Candidate output (ai_result) is untrusted. Authoritative metadata comes exclusively from server_ctx.
            def _resolve_and_validate_outcome(
                ctx: Dict[str, Any],
                canonical_key: str,
                alias_key: Optional[str],
                supported_statuses: Any
            ) -> Tuple[Optional[Any], Optional[str]]:
                has_canonical = canonical_key in ctx
                has_alias = alias_key in ctx if alias_key else False

                if not has_canonical and not has_alias:
                    return None, None

                raw_val = ctx[canonical_key] if has_canonical else ctx[alias_key]
                status = extract_validation_status(raw_val, supported_statuses, canonical_key)

                if has_canonical and has_alias:
                    alias_raw = ctx[alias_key]
                    alias_status = extract_validation_status(alias_raw, supported_statuses, alias_key)
                    if status != alias_status:
                        raise MalformedAuditPayloadError(
                            f"Contradictory outcomes supplied for '{canonical_key}' ({status}) and alias '{alias_key}' ({alias_status})"
                        )

                return raw_val, status

            # Validate representation before interpreting or committing state transitions
            raw_schema, schema_status = _resolve_and_validate_outcome(
                server_ctx, "schema_validation_outcome", "schema_validation", SUPPORTED_SCHEMA_VALIDATION_OUTCOMES
            )
            raw_feasibility, feasibility_status = _resolve_and_validate_outcome(
                server_ctx, "feasibility_validation_outcome", "constraint_validation", SUPPORTED_FEASIBILITY_VALIDATION_OUTCOMES
            )
            raw_verif, verif_status = _resolve_and_validate_outcome(
                server_ctx, "verification_status", None, SUPPORTED_VERIFICATION_STATUSES
            )

            # Execution latency validation
            raw_latency = server_ctx.get("execution_latency_ms")
            if raw_latency is not None:
                if isinstance(raw_latency, bool) or not isinstance(raw_latency, (int, float)):
                    raise MalformedAuditPayloadError(f"Attribute 'execution_latency_ms' must be numeric or None, got: {raw_latency!r}")
                if math.isnan(raw_latency) or math.isinf(raw_latency) or raw_latency < 0.0:
                    raise MalformedAuditPayloadError(f"Attribute 'execution_latency_ms' must be finite non-negative number, got: {raw_latency!r}")
                valid_latency = float(raw_latency)
            else:
                valid_latency = None

            server_model = server_ctx.get("model_identifier")
            server_prompt = server_ctx.get("prompt_template_version")
            server_req_id = server_ctx.get("request_correlation_id")
            server_ev_refs = server_ctx.get("evidence_references") or []

            is_stale = (
                (itinerary.version != snapshot_version) or
                (slot_consensus.consensus_cycle != snapshot_cycle) or
                (current_fingerprint != snapshot.get("state_fingerprint"))
            )

            if is_stale:
                slot_consensus.lease_token = None
                slot_consensus.lease_expires_at = None

                audit_payload = self._audit_service.build_decision_audit_payload(
                    consensus_cycle_id=f"slc_{slot_consensus.consensus_cycle}",
                    trip_id=itinerary.trip_id,
                    item_id=item_id,
                    itinerary_version=itinerary.version,
                    governance_mode=trip_mode,
                    round_number=slot_consensus.current_round,
                    model_identifier=server_model,
                    prompt_template_version=server_prompt,
                    request_correlation_id=server_req_id,
                    sanitized_input_context={
                        "reasons": self._sanitize_user_comments([v.comment for v in slot_votes if v.value == "no" and v.comment]),
                        "vote_counts": {"yes": sum(1 for v in slot_votes if v.value == "yes"), "no": sum(1 for v in slot_votes if v.value == "no")},
                        "discarded_action": ai_result.get("action"),
                        "reason": "State mutation detected during inference (version/cycle/vote/electorate/clarification mismatch)"
                    },
                    evidence_references=server_ev_refs,
                    generated_candidate_raw=ai_result.get("blended_plan") or ai_result.get("proposal_payload"),
                    schema_validation_outcome=raw_schema if raw_schema is not None else "NOT_APPLICABLE",
                    feasibility_validation_outcome=raw_feasibility if raw_feasibility is not None else "NOT_APPLICABLE",
                    verification_status=raw_verif if raw_verif is not None else "UNVERIFIED",
                    regeneration_attempt_count=slot_consensus.generation_attempts or 0,
                    final_action_taken="STALE_AI_DISCARDED",
                    admin_override_outcome=None,
                    execution_latency_ms=valid_latency
                )
                self._audit_service.record_decision_audit(
                    db=db,
                    audit_payload=audit_payload,
                    actor_id=initiating_user_id,
                    commit=True
                )
                return {
                    "status": "DISCARDED_STALE",
                    "reason": "State mutation occurred while inference was running"
                }

            action = ai_result.get("action")

            # Coherent interpretation of authoritative status values:
            schema_failed = (schema_status == "FAIL")
            feasibility_failed = (feasibility_status in ("FAIL", "FAILED", "INFEASIBLE"))
            verif_failed = (verif_status in ("FAIL", "FAILED", "INFEASIBLE"))

            server_validation_failed = schema_failed or feasibility_failed or verif_failed

            # Contradictory input: candidate claims BLENDED but authoritative server validation indicates failure
            if action == "BLENDED" and server_validation_failed:
                action = "NEEDS_CLARIFICATION"

            if action == "BLENDED" and (ai_result.get("blended_plan") or ai_result.get("proposal_payload")):
                plan = ai_result.get("proposal_payload") or ai_result["blended_plan"]
                new_proposal_id = f"prp_{uuid.uuid4().hex[:12]}"
                proposal_action = "ADVISORY_PROPOSAL" if trip_mode == "Mode A" else "replace_item"

                cost_delta_val = plan.get("cost_delta", "0.00")
                if not isinstance(cost_delta_val, Decimal):
                    cost_delta_val = Decimal(str(cost_delta_val))

                new_proposal = Proposal(
                    proposal_id=new_proposal_id,
                    itinerary_id=itinerary.itinerary_id,
                    proposed_by_user_id=initiating_user_id,
                    action=proposal_action,
                    target_item_id=item_id,
                    entity_type=plan.get("entity_type", "poi"),
                    entity_id=plan.get("entity_id"),
                    title=plan.get("title", "Blended Compromise Plan"),
                    rationale=plan.get("rationale", ""),
                    cost_delta=cost_delta_val,
                    currency=plan.get("currency", "USD"),
                    status="open",
                    consensus_cycle=slot_consensus.consensus_cycle,
                    created_at=now,
                    updated_at=now
                )
                db.add(new_proposal)

                slot_consensus.current_round += 1
                slot_consensus.slot_status = "IN_CONSENSUS"
                slot_consensus.lease_token = None
                slot_consensus.lease_expires_at = None

                final_action = "ADVISORY_RECOMMENDATION" if trip_mode == "Mode A" else "BLENDED_PROPOSAL_PUBLISHED"

                audit_payload = self._audit_service.build_decision_audit_payload(
                    consensus_cycle_id=f"slc_{slot_consensus.consensus_cycle}",
                    trip_id=itinerary.trip_id,
                    item_id=item_id,
                    itinerary_version=itinerary.version,
                    governance_mode=trip_mode,
                    round_number=slot_consensus.current_round,
                    model_identifier=server_model,
                    prompt_template_version=server_prompt,
                    request_correlation_id=server_req_id,
                    sanitized_input_context={
                        "reasons": self._sanitize_user_comments([v.comment for v in slot_votes if v.value == "no" and v.comment]),
                        "vote_counts": {"yes": sum(1 for v in slot_votes if v.value == "yes"), "no": sum(1 for v in slot_votes if v.value == "no")}
                    },
                    evidence_references=server_ev_refs,
                    generated_candidate_raw=plan,
                    schema_validation_outcome=raw_schema if raw_schema is not None else "UNVERIFIED",
                    feasibility_validation_outcome=raw_feasibility if raw_feasibility is not None else "UNVERIFIED",
                    verification_status=raw_verif if raw_verif is not None else "UNVERIFIED",
                    regeneration_attempt_count=slot_consensus.generation_attempts or 0,
                    final_action_taken=final_action,
                    admin_override_outcome=None,
                    execution_latency_ms=valid_latency
                )
                rev_entry = self._audit_service.record_decision_audit(
                    db=db,
                    audit_payload=audit_payload,
                    actor_id=initiating_user_id,
                    commit=False
                )
                rev_entry.snapshot_data["proposal_id"] = new_proposal_id
                rev_entry.snapshot_data["event"] = "BLENDED_PROPOSAL_PUBLISHED"
                db.commit()

                return {
                    "status": "COMMITTED",
                    "action": "BLENDED_PROPOSAL_PUBLISHED",
                    "proposal_id": new_proposal_id,
                    "round": slot_consensus.current_round
                }

            elif action in ("NEEDS_CLARIFICATION", "BLENDED_PLAN_FAILED"):
                slot_consensus.lease_token = None
                slot_consensus.lease_expires_at = None

                raw_violations = (raw_feasibility.get("violations") if isinstance(raw_feasibility, dict) else None) or server_ctx.get("violations") or ai_result.get("violations")
                raw_errors = (raw_schema.get("errors") if isinstance(raw_schema, dict) else None) or server_ctx.get("errors")

                audit_payload = self._audit_service.build_decision_audit_payload(
                    consensus_cycle_id=f"slc_{slot_consensus.consensus_cycle}",
                    trip_id=itinerary.trip_id,
                    item_id=item_id,
                    itinerary_version=itinerary.version,
                    governance_mode=trip_mode,
                    round_number=slot_consensus.current_round,
                    model_identifier=server_model,
                    prompt_template_version=server_prompt,
                    request_correlation_id=server_req_id,
                    sanitized_input_context={
                        "reasons": self._sanitize_user_comments([v.comment for v in slot_votes if v.value == "no" and v.comment]),
                        "violations": raw_violations,
                        "errors": raw_errors,
                        "status": server_ctx.get("status") or ai_result.get("status")
                    },
                    evidence_references=server_ev_refs,
                    generated_candidate_raw=ai_result.get("blended_plan") or ai_result.get("proposal_payload"),
                    schema_validation_outcome=raw_schema if raw_schema is not None else "FAIL",
                    feasibility_validation_outcome=raw_feasibility if raw_feasibility is not None else "FAILED",
                    verification_status=raw_verif if raw_verif is not None else "FAILED",
                    regeneration_attempt_count=slot_consensus.generation_attempts or 0,
                    final_action_taken="NEEDS_CLARIFICATION",
                    admin_override_outcome=None,
                    execution_latency_ms=valid_latency
                )
                rev_entry = self._audit_service.record_decision_audit(
                    db=db,
                    audit_payload=audit_payload,
                    actor_id=initiating_user_id,
                    commit=False
                )
                rev_entry.snapshot_data["violations"] = raw_violations
                if raw_errors is not None:
                    rev_entry.snapshot_data["errors"] = raw_errors
                rev_entry.snapshot_data["status"] = ai_result.get("status") or action
                db.commit()
                return {"status": "NEEDS_CLARIFICATION", "details": ai_result}

            elif action == "BRANCHED":
                branches_data = ai_result.get("branches", [])
                if not branches_data:
                    db.rollback()
                    return {"status": "FAILED", "reason": "No branch partition data supplied"}

                # Enforce branching authority guards
                if trip_mode == "Mode A":
                    db.rollback()
                    raise InvalidStateTransitionError(
                        "AI callback cannot unilaterally commit BRANCHED in Mode A; admin must explicitly execute mode_a_force_branch"
                    )

                server_ctx = server_reconciliation_context or {}
                is_round_cap = (slot_consensus.current_round >= 3)
                if is_round_cap:
                    # Enforce that round 3 window has an explicit closed deadline
                    slot_closes_raw = getattr(slot_consensus, "closes_at", None)
                    if slot_closes_raw is None:
                        db.rollback()
                        raise InvalidStateTransitionError(
                            "Round-cap branching requires a valid persisted voting deadline (closes_at); none exists"
                        )
                    slot_closes = self._to_utc_aware(slot_closes_raw)
                    if slot_closes is None:
                        db.rollback()
                        raise InvalidStateTransitionError(
                            "Round-cap branching requires a valid persisted voting deadline (closes_at); failed to parse"
                        )
                    if now < slot_closes:
                        db.rollback()
                        raise InvalidStateTransitionError(
                            f"Round-cap branching requires voting window to be closed; window is open until {slot_closes} (now is {now})"
                        )
                else:
                    # Early branching prior to round cap is explicitly UNAVAILABLE.
                    # Callback-supplied feasibility evidence cannot establish catalog completeness,
                    # pricing, or traveler constraint provenance.
                    db.rollback()
                    raise EarlyBranchingUnavailableError(
                        "ERR_EARLY_BRANCHING_UNAVAILABLE: Automatic early branching prior to round cap (round 3) is unavailable. "
                        "Authoritative server-side evidence prerequisites (constraint provenance, untruncated candidate retrieval scope, "
                        "and approved feasibility policy) are not established; caller/callback evidence cannot authorize early branching."
                    )

                authorized_parent_id = server_ctx.get("parent_branch_id")
                validate_branch_partition(electorate_members, branches_data)

                for b_data in branches_data:
                    brc_id = f"brc_{uuid.uuid4().hex[:12]}"
                    members = b_data.get("member_user_ids", [])
                    c_delta = b_data.get("cost_delta", "0.00")
                    if not isinstance(c_delta, Decimal):
                        c_delta = Decimal(str(c_delta))

                    branch_row = Branch(
                        branch_id=brc_id,
                        item_id=item_id,
                        parent_branch_id=authorized_parent_id,
                        title=b_data.get("title", "Alternative Activity"),
                        rationale=b_data.get("rationale", "Divergent preference branch"),
                        entity_type=b_data.get("entity_type", "poi"),
                        entity_id=b_data.get("entity_id"),
                        cost_delta=c_delta,
                        currency=b_data.get("currency", "USD"),
                        status="OPEN",
                        created_at=now,
                        updated_at=now
                    )
                    db.add(branch_row)

                    for uid in members:
                        bmb_id = f"bmb_{uuid.uuid4().hex[:12]}"
                        db.add(BranchMember(
                            member_id=bmb_id,
                            branch_id=brc_id,
                            user_id=uid,
                            confirmed=False,
                            created_at=now
                        ))

                slot_consensus.slot_status = "BRANCHED"
                slot_consensus.lease_token = None
                slot_consensus.lease_expires_at = None

                itinerary.version += 1

                rev_id = f"rev_{uuid.uuid4().hex[:12]}"
                db.add(RevisionHistory(
                    revision_id=rev_id,
                    item_id=item_id,
                    version_number=itinerary.version,
                    snapshot_data={
                        "event": "BRANCH_PARTITION_COMMITTED",
                        "branch_count": len(branches_data),
                        "new_version": itinerary.version
                    },
                    created_by=initiating_user_id
                ))
                db.commit()

                return {
                    "status": "COMMITTED",
                    "action": "BRANCHED",
                    "itinerary_version": itinerary.version,
                    "branch_count": len(branches_data)
                }

            # Baseline preservation fallback
            slot_consensus.lease_token = None
            slot_consensus.lease_expires_at = None
            db.commit()
            return {"status": "BASELINE_PRESERVED", "action": action}
        except Exception:
            db.rollback()
            raise

    # --- Phase 3: Authoritative Confirmation & Version CAS Increment ---

    def confirm_slot_proposal(
        self,
        db: Session,
        item_id: str,
        proposal_id: str,
        expected_version: int,
        confirming_user_id: str
    ) -> Dict[str, Any]:
        """
        Authoritatively confirms proposal for target slot:
        1. Lock SlotConsensus FIRST, then Itinerary SECOND.
        2. Authenticate caller membership. In Mode A: enforce owner authority.
        3. Idempotent return on duplicate confirm; 409 Conflict on terminal conflict.
        4. In Mode NA: enforce verified unanimity OR closed voting window with zero dissent.
        5. Atomically update ItineraryItem, Proposal statuses, bump version via CAS,
           and record full restorable item state in RevisionHistory.
        """
        now = self._clock.now()

        try:
            slot_consensus = db.query(SlotConsensus).filter(
                SlotConsensus.item_id == item_id
            ).with_for_update().first()
            if not slot_consensus:
                raise EntityNotFoundError(f"SlotConsensus for item_id '{item_id}' not found")

            itinerary_item = db.query(ItineraryItem).filter(ItineraryItem.item_id == item_id).first()
            if not itinerary_item:
                raise EntityNotFoundError(f"ItineraryItem '{item_id}' not found")

            itinerary = db.query(Itinerary).filter(
                Itinerary.itinerary_id == itinerary_item.itinerary_id
            ).with_for_update().first()
            if not itinerary:
                raise EntityNotFoundError(f"Itinerary not found")

            trip = db.query(Trip).filter(Trip.trip_id == itinerary.trip_id).first()
            if not trip:
                raise EntityNotFoundError(f"Trip not found")

            if trip.mode not in ("Mode A", "Mode NA"):
                raise InvalidStateTransitionError(f"Unknown or invalid trip governance mode: '{trip.mode}'")
            mode = trip.mode

            caller_member = db.query(TripMember).filter(
                TripMember.trip_id == trip.trip_id,
                TripMember.user_id == confirming_user_id,
                TripMember.status == "active"
            ).first()
            if not caller_member:
                raise UnauthorizedDomainActionError(f"Caller '{confirming_user_id}' is not an active trip member")

            if mode == "Mode A" and trip.owner_user_id != confirming_user_id:
                raise UnauthorizedDomainActionError(
                    f"Only trip owner '{trip.owner_user_id}' can confirm proposals in Mode A"
                )

            # Terminal State Handling & Idempotency
            if slot_consensus.slot_status == "CONFIRMED":
                existing_accepted = db.query(Proposal).filter(
                    Proposal.itinerary_id == itinerary.itinerary_id,
                    Proposal.target_item_id == item_id,
                    Proposal.status == "accepted"
                ).first()
                if existing_accepted and existing_accepted.proposal_id == proposal_id:
                    db.rollback()
                    return {
                        "status": "ALREADY_CONFIRMED",
                        "slot_id": item_id,
                        "proposal_id": proposal_id,
                        "itinerary_version": itinerary.version,
                        "idempotent": True
                    }
                else:
                    db.rollback()
                    raise VersionConflictError(f"Slot '{item_id}' is already confirmed with another proposal")

            if slot_consensus.slot_status == "BRANCHED":
                db.rollback()
                raise InvalidStateTransitionError(f"Slot '{item_id}' has branched and cannot be confirmed")

            # CAS Itinerary Version Guard
            if itinerary.version != expected_version:
                db.rollback()
                raise VersionConflictError(
                    f"Optimistic lock conflict: expected itinerary version {expected_version}, but database version is {itinerary.version}"
                )

            selected_proposal = db.query(Proposal).filter(
                Proposal.proposal_id == proposal_id,
                Proposal.itinerary_id == itinerary.itinerary_id,
                Proposal.target_item_id == item_id
            ).first()
            if not selected_proposal:
                db.rollback()
                raise ProposalScopeMismatchError(
                    f"Proposal '{proposal_id}' does not exist on itinerary '{itinerary.itinerary_id}' for slot '{item_id}'"
                )

            if selected_proposal.status != "open":
                db.rollback()
                raise IneligibleCandidateError(
                    f"Proposal '{proposal_id}' is in non-open status '{selected_proposal.status}'"
                )

            if selected_proposal.consensus_cycle is not None and selected_proposal.consensus_cycle != slot_consensus.consensus_cycle:
                db.rollback()
                raise IneligibleCandidateError(
                    f"Proposal belongs to cycle {selected_proposal.consensus_cycle}, but active slot cycle is {slot_consensus.consensus_cycle}"
                )

            # Authoritative Mode NA Consensus Evaluation
            if mode == "Mode NA":
                active_members = {
                    m.user_id for m in db.query(TripMember).filter(
                        TripMember.trip_id == trip.trip_id,
                        TripMember.status == "active",
                        TripMember.role != "viewer"
                    ).all()
                }

                if len(active_members) == 0:
                    db.rollback()
                    raise ConsensusNotReachedError("Trip has zero active electorate members; consensus cannot be satisfied")

                prop_votes = db.query(Vote).filter(
                    Vote.proposal_id == proposal_id
                ).all()
                yes_voters = {v.user_id for v in prop_votes if v.value == "yes"}
                no_voters = {v.user_id for v in prop_votes if v.value == "no"}

                is_unanimous = (len(no_voters) == 0 and active_members.issubset(yes_voters))
                slot_closes = self._to_utc_aware(getattr(slot_consensus, "closes_at", None))
                window_closed = (
                    slot_closes is not None and
                    now >= slot_closes and
                    len(no_voters) == 0
                )

                if not (is_unanimous or window_closed):
                    db.rollback()
                    raise ConsensusNotReachedError(
                        "Mode NA requires verified unanimous YES votes or closed voting window with zero dissent"
                    )

            # Apply Mutations
            competing_proposals = db.query(Proposal).filter(
                Proposal.itinerary_id == itinerary.itinerary_id,
                Proposal.target_item_id == item_id
            ).all()
            for p in competing_proposals:
                if p.proposal_id == proposal_id:
                    p.status = "accepted"
                else:
                    p.status = "rejected"

            itinerary_item.title = selected_proposal.title
            if getattr(selected_proposal, "entity_type", None):
                setattr(itinerary_item, "entity_type", selected_proposal.entity_type)
            if getattr(selected_proposal, "entity_id", None):
                setattr(itinerary_item, "entity_id", selected_proposal.entity_id)

            slot_consensus.slot_status = "CONFIRMED"
            slot_consensus.lease_token = None
            slot_consensus.lease_expires_at = None

            itinerary.version += 1

            # Full restorable item state snapshot
            restorable_state = {
                "title": itinerary_item.title,
                "item_type": itinerary_item.item_type,
                "day_index": itinerary_item.day_index,
                "sort_order": itinerary_item.sort_order,
                "entity_type": getattr(itinerary_item, "entity_type", None),
                "entity_id": getattr(itinerary_item, "entity_id", None),
                "cost": str(itinerary_item.cost) if itinerary_item.cost is not None else None,
                "currency": getattr(itinerary_item, "currency", "USD"),
                "duration_minutes": getattr(itinerary_item, "duration_minutes", None)
            }

            rev_id = f"rev_{uuid.uuid4().hex[:12]}"
            db.add(RevisionHistory(
                revision_id=rev_id,
                item_id=item_id,
                version_number=itinerary.version,
                snapshot_data={
                    "snapshot_type": "RESTORABLE_ITEM_STATE",
                    "event": "PROPOSAL_CONFIRMED",
                    "proposal_id": proposal_id,
                    "title": selected_proposal.title,
                    "confirmed_by": confirming_user_id,
                    "mode": mode,
                    "itinerary_version": itinerary.version,
                    "item_state": restorable_state
                },
                created_by=confirming_user_id,
                created_at=now
            ))

            db.commit()

            return {
                "status": "CONFIRMED",
                "slot_id": item_id,
                "proposal_id": proposal_id,
                "itinerary_version": itinerary.version,
                "confirmed_by": confirming_user_id,
                "mode": mode
            }
        except Exception:
            db.rollback()
            raise

    # --- Mode A Admin Controls ---

    def mode_a_accept(
        self,
        db: Session,
        item_id: str,
        proposal_id: str,
        expected_version: int,
        owner_user_id: str
    ) -> Dict[str, Any]:
        """Mode A: Admin confirms proposal immediately, locking plan and bumping version."""
        return self.confirm_slot_proposal(
            db=db,
            item_id=item_id,
            proposal_id=proposal_id,
            expected_version=expected_version,
            confirming_user_id=owner_user_id
        )

    def mode_a_reject(
        self,
        db: Session,
        item_id: str,
        proposal_id: str,
        owner_user_id: str
    ) -> Dict[str, Any]:
        """Mode A: Admin rejects proposal, preserving baseline and clearing active leases."""
        now = self._clock.now()

        try:
            slot_consensus = db.query(SlotConsensus).filter(
                SlotConsensus.item_id == item_id
            ).with_for_update().first()
            if not slot_consensus:
                raise EntityNotFoundError(f"SlotConsensus for item_id '{item_id}' not found")

            itinerary_item = db.query(ItineraryItem).filter(ItineraryItem.item_id == item_id).first()
            if not itinerary_item:
                raise EntityNotFoundError(f"ItineraryItem '{item_id}' not found")

            itinerary = db.query(Itinerary).filter(Itinerary.itinerary_id == itinerary_item.itinerary_id).first()
            trip = db.query(Trip).filter(Trip.trip_id == itinerary.trip_id).first()

            if not trip or trip.mode != "Mode A":
                raise InvalidStateTransitionError("mode_a_reject is only permitted in Mode A trips")

            if trip.owner_user_id != owner_user_id:
                raise UnauthorizedDomainActionError(f"Only trip owner '{trip.owner_user_id}' can reject proposals in Mode A")

            proposal = db.query(Proposal).filter(
                Proposal.proposal_id == proposal_id,
                Proposal.target_item_id == item_id
            ).first()
            if not proposal:
                raise EntityNotFoundError(f"Proposal '{proposal_id}' not found on slot '{item_id}'")

            proposal.status = "rejected"
            slot_consensus.lease_token = None
            slot_consensus.lease_expires_at = None

            rev_id = f"rev_{uuid.uuid4().hex[:12]}"
            db.add(RevisionHistory(
                revision_id=rev_id,
                item_id=item_id,
                version_number=itinerary.version,
                snapshot_data={
                    "event": "MODE_A_REJECTED",
                    "proposal_id": proposal_id,
                    "rejected_by": owner_user_id
                },
                created_by=owner_user_id,
                created_at=now
            ))
            db.commit()

            return {
                "status": "REJECTED",
                "proposal_id": proposal_id,
                "slot_id": item_id,
                "baseline_preserved": True
            }
        except Exception:
            db.rollback()
            raise

    def mode_a_extend_timer(
        self,
        db: Session,
        item_id: str,
        extension_seconds: int,
        owner_user_id: str
    ) -> Dict[str, Any]:
        """Mode A: Admin extends slot countdown deadline."""
        now = self._clock.now()

        if extension_seconds <= 0:
            raise MalformedPayloadError("extension_seconds must be positive")

        try:
            slot_consensus = db.query(SlotConsensus).filter(
                SlotConsensus.item_id == item_id
            ).with_for_update().first()
            if not slot_consensus:
                raise EntityNotFoundError(f"SlotConsensus for item_id '{item_id}' not found")

            itinerary_item = db.query(ItineraryItem).filter(ItineraryItem.item_id == item_id).first()
            itinerary = db.query(Itinerary).filter(Itinerary.itinerary_id == itinerary_item.itinerary_id).first()
            trip = db.query(Trip).filter(Trip.trip_id == itinerary.trip_id).first()

            if not trip or trip.mode != "Mode A":
                raise InvalidStateTransitionError("mode_a_extend_timer is only permitted in Mode A trips")

            if trip.owner_user_id != owner_user_id:
                raise UnauthorizedDomainActionError(f"Only trip owner '{trip.owner_user_id}' can extend timers in Mode A")

            current_closes = self._to_utc_aware(getattr(slot_consensus, "closes_at", None))
            if current_closes is not None and now >= current_closes:
                raise VersionConflictError("Voting window has already closed; cannot extend closed window")

            base_time = current_closes if current_closes is not None else now
            new_closes = base_time + timedelta(seconds=extension_seconds)
            slot_consensus.closes_at = new_closes
            slot_consensus.updated_at = now

            rev_id = f"rev_{uuid.uuid4().hex[:12]}"
            db.add(RevisionHistory(
                revision_id=rev_id,
                item_id=item_id,
                version_number=itinerary.version,
                snapshot_data={
                    "event": "MODE_A_TIMER_EXTENDED",
                    "extension_seconds": extension_seconds,
                    "new_closes_at": new_closes.isoformat()
                },
                created_by=owner_user_id,
                created_at=now
            ))
            db.commit()

            return {
                "status": "TIMER_EXTENDED",
                "slot_id": item_id,
                "closes_at": new_closes.isoformat()
            }
        except Exception:
            db.rollback()
            raise

    def mode_a_force_branch(
        self,
        db: Session,
        item_id: str,
        branches_data: List[Dict[str, Any]],
        expected_version: int,
        owner_user_id: str
    ) -> Dict[str, Any]:
        """Mode A: Admin executes immediate parallel branching."""
        now = self._clock.now()

        try:
            slot_consensus = db.query(SlotConsensus).filter(
                SlotConsensus.item_id == item_id
            ).with_for_update().first()
            if not slot_consensus:
                raise EntityNotFoundError(f"SlotConsensus for item_id '{item_id}' not found")

            itinerary_item = db.query(ItineraryItem).filter(ItineraryItem.item_id == item_id).first()
            itinerary = db.query(Itinerary).filter(
                Itinerary.itinerary_id == itinerary_item.itinerary_id
            ).with_for_update().first()
            trip = db.query(Trip).filter(Trip.trip_id == itinerary.trip_id).first()

            if not trip or trip.mode != "Mode A":
                raise InvalidStateTransitionError("mode_a_force_branch is only permitted in Mode A trips")

            if trip.owner_user_id != owner_user_id:
                raise UnauthorizedDomainActionError(f"Only trip owner '{trip.owner_user_id}' can force branches in Mode A")

            if itinerary.version != expected_version:
                raise VersionConflictError("Stale itinerary version during force branch")

            electorate = {
                m.user_id for m in db.query(TripMember).filter(
                    TripMember.trip_id == trip.trip_id,
                    TripMember.status == "active",
                    TripMember.role != "viewer"
                ).all()
            }
            validate_branch_partition(electorate, branches_data)

            for b_data in branches_data:
                brc_id = f"brc_{uuid.uuid4().hex[:12]}"
                c_delta = b_data.get("cost_delta", "0.00")
                if not isinstance(c_delta, Decimal):
                    c_delta = Decimal(str(c_delta))

                branch_row = Branch(
                    branch_id=brc_id,
                    item_id=item_id,
                    title=b_data.get("title", "Parallel Branch"),
                    rationale=b_data.get("rationale", "Admin forced parallel branch"),
                    entity_type=b_data.get("entity_type", "poi"),
                    entity_id=b_data.get("entity_id"),
                    cost_delta=c_delta,
                    currency=b_data.get("currency", "USD"),
                    status="OPEN",
                    created_at=now,
                    updated_at=now
                )
                db.add(branch_row)

                for uid in b_data.get("member_user_ids", []):
                    bmb_id = f"bmb_{uuid.uuid4().hex[:12]}"
                    db.add(BranchMember(
                        member_id=bmb_id,
                        branch_id=brc_id,
                        user_id=uid,
                        confirmed=False,
                        created_at=now
                    ))

            slot_consensus.slot_status = "BRANCHED"
            slot_consensus.lease_token = None
            slot_consensus.lease_expires_at = None

            itinerary.version += 1

            rev_id = f"rev_{uuid.uuid4().hex[:12]}"
            db.add(RevisionHistory(
                revision_id=rev_id,
                item_id=item_id,
                version_number=itinerary.version,
                snapshot_data={
                    "event": "MODE_A_FORCE_BRANCHED",
                    "branch_count": len(branches_data),
                    "new_version": itinerary.version
                },
                created_by=owner_user_id,
                created_at=now
            ))
            db.commit()

            return {
                "status": "COMMITTED",
                "action": "BRANCHED",
                "itinerary_version": itinerary.version,
                "branch_count": len(branches_data)
            }
        except Exception:
            db.rollback()
            raise

    # --- Authoritative Timer Evaluation & State Transitions ---

    def check_and_advance_slot_timer(
        self,
        db: Session,
        item_id: str,
        caller_user_id: Optional[str] = None,
        catalog_candidates: Optional[List[Dict[str, Any]]] = None,
        server_reconciliation_context: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        Evaluates authoritative slot timer:
        - Mode A: Expiration of timer leaves proposals advisory; does NOT auto-confirm or mutate master item.
        - Mode NA:
          * If window is active: returns WINDOW_ACTIVE.
          * If window closed and 0 NOs: auto-confirms leading proposal.
          * If window closed and NOs > 0:
            - If verified complete-search hard-constraint evidence proves incompatibility: early branches.
            - If round < 3: triggers reconciliation (RECONCILIATION_REQUIRED).
            - If round >= 3: round-cap automatic branching (ROUND_CAP_BRANCHED).
        """
        now = self._clock.now()

        try:
            slot_consensus = db.query(SlotConsensus).filter(
                SlotConsensus.item_id == item_id
            ).with_for_update().first()
            if not slot_consensus:
                raise EntityNotFoundError(f"SlotConsensus for item_id '{item_id}' not found")

            if slot_consensus.slot_status in ("CONFIRMED", "BRANCHED"):
                return {"status": slot_consensus.slot_status, "item_id": item_id}

            itinerary_item = db.query(ItineraryItem).filter(ItineraryItem.item_id == item_id).first()
            itinerary = db.query(Itinerary).filter(
                Itinerary.itinerary_id == itinerary_item.itinerary_id
            ).with_for_update().first()
            trip = db.query(Trip).filter(Trip.trip_id == itinerary.trip_id).first()

            if not trip or trip.mode not in ("Mode A", "Mode NA"):
                db.rollback()
                raise InvalidStateTransitionError(f"Unknown or invalid trip governance mode: '{getattr(trip, 'mode', None)}'")

            if caller_user_id:
                caller = db.query(TripMember).filter(
                    TripMember.trip_id == trip.trip_id,
                    TripMember.user_id == caller_user_id,
                    TripMember.status == "active"
                ).first()
                if not caller:
                    db.rollback()
                    raise UnauthorizedDomainActionError(f"Caller '{caller_user_id}' is not an active member of trip '{trip.trip_id}'")

            slot_closes = self._to_utc_aware(getattr(slot_consensus, "closes_at", None))
            if slot_closes is None or now < slot_closes:
                return {
                    "status": "WINDOW_ACTIVE",
                    "item_id": item_id,
                    "closes_at": slot_closes.isoformat() if slot_closes else None,
                    "current_round": slot_consensus.current_round
                }

            # Window is closed (now >= closes_at)
            if trip.mode == "Mode A":
                return {
                    "status": "WINDOW_CLOSED_ADVISORY",
                    "item_id": item_id,
                    "closes_at": slot_closes.isoformat(),
                    "current_round": slot_consensus.current_round,
                    "message": "Voting window closed in Mode A; pending admin decision"
                }

            # Mode NA authoritative processing
            slot_proposals = db.query(Proposal).filter(
                Proposal.itinerary_id == itinerary.itinerary_id,
                Proposal.target_item_id == item_id,
                Proposal.consensus_cycle == slot_consensus.consensus_cycle
            ).all()
            proposal_ids = [p.proposal_id for p in slot_proposals]
            slot_votes = []
            if proposal_ids:
                slot_votes = db.query(Vote).filter(Vote.proposal_id.in_(proposal_ids)).all()

            no_votes = [v for v in slot_votes if v.value == "no"]
            yes_votes = [v for v in slot_votes if v.value == "yes"]

            electorate = {
                m.user_id for m in db.query(TripMember).filter(
                    TripMember.trip_id == trip.trip_id,
                    TripMember.status == "active",
                    TripMember.role != "viewer"
                ).all()
            }

            # Case A: 0 NO votes -> Auto-confirm in Mode NA
            if len(no_votes) == 0:
                open_proposals = [p for p in slot_proposals if p.status == "open"]
                if not open_proposals:
                    db.rollback()
                    return {"status": "NO_OPEN_PROPOSAL", "item_id": item_id}

                best_proposal = open_proposals[0]
                for p in open_proposals:
                    p_yes = sum(1 for v in yes_votes if v.proposal_id == p.proposal_id)
                    best_yes = sum(1 for v in yes_votes if v.proposal_id == best_proposal.proposal_id)
                    if p_yes > best_yes:
                        best_proposal = p

                for p in slot_proposals:
                    if p.proposal_id == best_proposal.proposal_id:
                        p.status = "accepted"
                    else:
                        p.status = "rejected"

                itinerary_item.title = best_proposal.title
                if getattr(best_proposal, "entity_type", None):
                    setattr(itinerary_item, "entity_type", best_proposal.entity_type)
                if getattr(best_proposal, "entity_id", None):
                    setattr(itinerary_item, "entity_id", best_proposal.entity_id)

                slot_consensus.slot_status = "CONFIRMED"
                slot_consensus.lease_token = None
                slot_consensus.lease_expires_at = None

                itinerary.version += 1

                restorable_state = {
                    "title": itinerary_item.title,
                    "item_type": itinerary_item.item_type,
                    "day_index": itinerary_item.day_index,
                    "sort_order": itinerary_item.sort_order,
                    "entity_type": getattr(itinerary_item, "entity_type", None),
                    "entity_id": getattr(itinerary_item, "entity_id", None),
                    "cost": str(itinerary_item.cost) if itinerary_item.cost is not None else None,
                    "currency": getattr(itinerary_item, "currency", "USD"),
                    "duration_minutes": getattr(itinerary_item, "duration_minutes", None)
                }

                rev_id = f"rev_{uuid.uuid4().hex[:12]}"
                db.add(RevisionHistory(
                    revision_id=rev_id,
                    item_id=item_id,
                    version_number=itinerary.version,
                    snapshot_data={
                        "snapshot_type": "RESTORABLE_ITEM_STATE",
                        "event": "SLOT_AUTO_CONFIRMED_ZERO_DISSENT",
                        "proposal_id": best_proposal.proposal_id,
                        "title": best_proposal.title,
                        "itinerary_version": itinerary.version,
                        "item_state": restorable_state
                    },
                    created_by=caller_user_id or "system_timer",
                    created_at=now
                ))
                db.commit()

                return {
                    "status": "AUTO_CONFIRMED",
                    "proposal_id": best_proposal.proposal_id,
                    "itinerary_version": itinerary.version
                }

            # Case B: NO votes exist
            # Early branching prior to round cap (round 3) is explicitly UNAVAILABLE.
            # Caller-controlled / callback evidence cannot establish catalog completeness or traveler constraints.
            server_ctx = server_reconciliation_context or {}
            evidence = server_ctx.get("feasibility_evidence")
            if evidence is not None:
                db.rollback()
                raise EarlyBranchingUnavailableError(
                    "ERR_EARLY_BRANCHING_UNAVAILABLE: Automatic early branching prior to round cap (round 3) is unavailable. "
                    "Authoritative server-side evidence prerequisites (constraint provenance, untruncated candidate retrieval scope, "
                    "and approved feasibility policy) are not established; caller-controlled evidence cannot authorize early branching."
                )

            # Round check
            if slot_consensus.current_round < 3:
                slot_consensus.slot_status = "IN_CONSENSUS"
                slot_consensus.first_no_at = None
                slot_consensus.closes_at = None
                db.commit()
                return {
                    "status": "RECONCILIATION_REQUIRED",
                    "current_round": slot_consensus.current_round
                }
            else:
                # Round cap reached (R >= 3) and window closed -> Automatic Branching
                dissenters = {v.user_id for v in no_votes}
                track_b_members = sorted(list(dissenters))
                track_a_members = sorted(list(electorate - dissenters))

                if not track_a_members and electorate:
                    track_a_members = [sorted(list(electorate))[0]]
                    track_b_members = sorted(list(electorate - set(track_a_members)))

                branches_data = [
                    {"title": "Track A", "member_user_ids": track_a_members},
                    {"title": "Track B", "member_user_ids": track_b_members}
                ]

                validate_branch_partition(electorate, branches_data)

                for b_data in branches_data:
                    brc_id = f"brc_{uuid.uuid4().hex[:12]}"
                    db.add(Branch(
                        branch_id=brc_id,
                        item_id=item_id,
                        title=b_data["title"],
                        status="OPEN",
                        created_at=now,
                        updated_at=now
                    ))
                    for uid in b_data["member_user_ids"]:
                        db.add(BranchMember(
                            member_id=f"bmb_{uuid.uuid4().hex[:12]}",
                            branch_id=brc_id,
                            user_id=uid,
                            confirmed=False,
                            created_at=now
                        ))

                slot_consensus.slot_status = "BRANCHED"
                slot_consensus.lease_token = None
                slot_consensus.lease_expires_at = None
                itinerary.version += 1

                audit_payload = self._audit_service.build_decision_audit_payload(
                    consensus_cycle_id=f"slc_{slot_consensus.consensus_cycle}",
                    trip_id=trip.trip_id,
                    item_id=item_id,
                    itinerary_version=itinerary.version,
                    governance_mode=trip.mode,
                    round_number=slot_consensus.current_round,
                    model_identifier=None,
                    prompt_template_version=None,
                    request_correlation_id=f"req_{uuid.uuid4().hex[:12]}",
                    sanitized_input_context={"trigger": "round_cap_deadline_reached"},
                    evidence_references=[],
                    generated_candidate_raw=None,
                    schema_validation_outcome="NOT_APPLICABLE",
                    feasibility_validation_outcome="NOT_APPLICABLE",
                    verification_status="NOT_APPLICABLE",
                    regeneration_attempt_count=0,
                    final_action_taken="ROUND_CAP_BRANCHED",
                    admin_override_outcome=None,
                    execution_latency_ms=0.0
                )
                rev_entry = self._audit_service.record_decision_audit(
                    db=db,
                    audit_payload=audit_payload,
                    actor_id=caller_user_id or "system_timer",
                    commit=False
                )
                rev_entry.snapshot_data["new_version"] = itinerary.version
                db.commit()
                return {"status": "ROUND_CAP_BRANCHED", "itinerary_version": itinerary.version}
        except Exception:
            db.rollback()
            raise

    # --- Chat Unanimous Override ---

    def process_chat_unanimous_override(
        self,
        db: Session,
        item_id: str,
        proposed_item_data: Dict[str, Any],
        agreeing_user_ids: Optional[List[str]],
        expected_version: int,
        actor_user_id: str
    ) -> Dict[str, Any]:
        """
        Evaluates unanimous agreement in trip chat:
        - Authenticates caller membership; in Mode A strictly enforces owner authority.
        - Binds agreement to ONE exact persisted proposed change identity (proposal_id or exact open proposal).
        - Verifies that 100% of the active voting electorate has cast a persisted YES vote ON THAT EXACT PROPOSAL.
        - Rejects split votes across different proposals, unpersisted changes, or caller-altered content fail-closed.
        - Idempotent return on duplicate retry.
        - Unproven or partial agreement queues as an authorized proposal via ProposalDomainService.
        """
        now = self._clock.now()

        try:
            slot_consensus = db.query(SlotConsensus).filter(
                SlotConsensus.item_id == item_id
            ).with_for_update().first()
            if not slot_consensus:
                raise EntityNotFoundError(f"SlotConsensus for item_id '{item_id}' not found")

            itinerary_item = db.query(ItineraryItem).filter(ItineraryItem.item_id == item_id).first()
            if not itinerary_item:
                raise EntityNotFoundError(f"ItineraryItem '{item_id}' not found")

            itinerary = db.query(Itinerary).filter(
                Itinerary.itinerary_id == itinerary_item.itinerary_id
            ).with_for_update().first()
            if not itinerary:
                raise EntityNotFoundError(f"Itinerary not found")

            trip = db.query(Trip).filter(Trip.trip_id == itinerary.trip_id).first()
            if not trip:
                raise EntityNotFoundError(f"Trip not found")

            if trip.mode not in ("Mode A", "Mode NA"):
                raise InvalidStateTransitionError(f"Unknown or invalid trip governance mode: '{trip.mode}'")

            # 1. Caller authentication
            caller = db.query(TripMember).filter(
                TripMember.trip_id == trip.trip_id,
                TripMember.user_id == actor_user_id,
                TripMember.status == "active",
                TripMember.role != "viewer"
            ).first()
            if not caller:
                raise UnauthorizedDomainActionError(f"Actor '{actor_user_id}' is not an active voting member of trip '{trip.trip_id}'")

            # Mode A owner enforcement
            if trip.mode == "Mode A" and trip.owner_user_id != actor_user_id:
                raise UnauthorizedDomainActionError(f"Only trip owner '{trip.owner_user_id}' can execute overrides in Mode A")

            # Terminal / Idempotency handling
            if slot_consensus.slot_status == "CONFIRMED":
                existing_accepted = db.query(Proposal).filter(
                    Proposal.itinerary_id == itinerary.itinerary_id,
                    Proposal.target_item_id == item_id,
                    Proposal.status == "accepted"
                ).first()
                req_title = proposed_item_data.get("title")
                req_id = proposed_item_data.get("proposal_id")
                is_match = (
                    (existing_accepted and existing_accepted.proposal_id == req_id) or
                    (existing_accepted and existing_accepted.title == req_title) or
                    (itinerary_item.title == req_title)
                )
                if is_match:
                    db.rollback()
                    return {
                        "status": "ALREADY_CONFIRMED",
                        "slot_id": item_id,
                        "proposal_id": existing_accepted.proposal_id if existing_accepted else None,
                        "itinerary_version": itinerary.version,
                        "idempotent": True
                    }
                else:
                    db.rollback()
                    raise VersionConflictError(f"Slot '{item_id}' is already confirmed with another item")

            if slot_consensus.slot_status == "BRANCHED":
                db.rollback()
                raise InvalidStateTransitionError(f"Slot '{item_id}' has branched and cannot be overridden")

            # 2. CAS Version Check
            if itinerary.version != expected_version:
                raise VersionConflictError(f"Itinerary version mismatch: expected {expected_version}, got {itinerary.version}")

            electorate = {
                m.user_id for m in db.query(TripMember).filter(
                    TripMember.trip_id == trip.trip_id,
                    TripMember.status == "active",
                    TripMember.role != "viewer"
                ).all()
            }
            if not electorate:
                raise ConsensusNotReachedError("Trip has zero active voting electorate members")

            # 3. Resolve single persisted proposal subject
            target_proposal = None
            requested_prp_id = proposed_item_data.get("proposal_id")
            if requested_prp_id:
                target_proposal = db.query(Proposal).filter(
                    Proposal.proposal_id == requested_prp_id,
                    Proposal.itinerary_id == itinerary.itinerary_id,
                    Proposal.target_item_id == item_id,
                    Proposal.consensus_cycle == slot_consensus.consensus_cycle
                ).first()
                if not target_proposal or target_proposal.status != "open":
                    raise IneligibleCandidateError(f"Proposal '{requested_prp_id}' is not an open candidate in current cycle")

                # Verify caller did not supply altered content differing from persisted proposal
                req_title = proposed_item_data.get("title")
                if req_title and req_title.strip() != target_proposal.title.strip():
                    raise MalformedPayloadError(f"Supplied title '{req_title}' does not match persisted proposal title '{target_proposal.title}'")
            else:
                # Find matching open proposal with exact title in current cycle
                req_title = (proposed_item_data.get("title") or "").strip()
                if req_title:
                    matching = db.query(Proposal).filter(
                        Proposal.itinerary_id == itinerary.itinerary_id,
                        Proposal.target_item_id == item_id,
                        Proposal.consensus_cycle == slot_consensus.consensus_cycle,
                        Proposal.status == "open",
                        Proposal.title == req_title
                    ).all()
                    if matching:
                        target_proposal = matching[0]

            # 4. Evaluate unanimity strictly on THAT SINGLE PROPOSAL
            if target_proposal is not None:
                prop_votes = db.query(Vote).filter(
                    Vote.proposal_id == target_proposal.proposal_id
                ).all()
                yes_voters = {v.user_id for v in prop_votes if v.value == "yes"}
                no_voters = {v.user_id for v in prop_votes if v.value == "no"}

                is_single_subject_unanimous = (
                    len(no_voters) == 0 and
                    len(electorate) > 0 and
                    electorate.issubset(yes_voters)
                )

                if is_single_subject_unanimous:
                    # Authoritatively confirm this exact proposal
                    return self.confirm_slot_proposal(
                        db=db,
                        item_id=item_id,
                        proposal_id=target_proposal.proposal_id,
                        expected_version=expected_version,
                        confirming_user_id=actor_user_id
                    )

            # Not unanimous on a single persisted change
            # If caller claimed unanimity (via agreeing_user_ids covering all electorate), fail closed
            agreeing_set = set(agreeing_user_ids or [])
            if len(electorate) > 0 and electorate.issubset(agreeing_set):
                db.rollback()
                raise ConsensusNotReachedError(
                    "Unanimous override requires verified persisted YES votes from all active electorate members on the exact same proposed change"
                )

            # For unproven or partial agreement, queue as an authorized candidate proposal
            cost_delta_val = proposed_item_data.get("cost_delta", "0.00")
            if not isinstance(cost_delta_val, Decimal):
                cost_delta_val = Decimal(str(cost_delta_val))

            new_prp = self._proposal_service.create_slot_proposal(
                db=db,
                itinerary_id=itinerary.itinerary_id,
                target_item_id=item_id,
                proposing_user_id=actor_user_id,
                title=proposed_item_data.get("title", "Chat Proposal"),
                rationale=proposed_item_data.get("rationale", "Chat suggested activity"),
                cost_delta=cost_delta_val,
                currency=proposed_item_data.get("currency") or itinerary_item.currency,
                entity_type=proposed_item_data.get("entity_type", "poi"),
                entity_id=proposed_item_data.get("entity_id")
            )

            return {
                "status": "QUEUED_AS_PROPOSAL",
                "proposal_id": new_prp["proposal_id"],
                "slot_id": item_id
            }
        except Exception:
            db.rollback()
            raise

    # --- Safe Revision History Restoration ---

    def restore_revision(
        self,
        db: Session,
        item_id: str,
        target_version: int,
        expected_version: int,
        actor_user_id: str
    ) -> Dict[str, Any]:
        """
        Safely restores itinerary item from a historical RevisionHistory snapshot.
        Enforces CAS concurrency via mandatory expected_version, requires full restorable item state
        (rejects event-only or title-only snapshots fail-closed), resets consensus in-flight leases,
        and bumps version monotonically.
        """
        now = self._clock.now()

        if expected_version is None or not isinstance(expected_version, int):
            raise MalformedPayloadError("expected_version is mandatory for concurrency control")

        try:
            slot_consensus = db.query(SlotConsensus).filter(
                SlotConsensus.item_id == item_id
            ).with_for_update().first()
            if not slot_consensus:
                raise EntityNotFoundError(f"SlotConsensus for item_id '{item_id}' not found")

            itinerary_item = db.query(ItineraryItem).filter(ItineraryItem.item_id == item_id).first()
            if not itinerary_item:
                raise EntityNotFoundError(f"ItineraryItem '{item_id}' not found")

            itinerary = db.query(Itinerary).filter(
                Itinerary.itinerary_id == itinerary_item.itinerary_id
            ).with_for_update().first()
            if not itinerary:
                raise EntityNotFoundError(f"Itinerary not found")

            trip = db.query(Trip).filter(Trip.trip_id == itinerary.trip_id).first()
            if not trip:
                raise EntityNotFoundError(f"Trip not found")

            if trip.mode not in ("Mode A", "Mode NA"):
                raise InvalidStateTransitionError(f"Unknown or invalid trip governance mode: '{trip.mode}'")

            # Verify actor permissions
            member = db.query(TripMember).filter(
                TripMember.trip_id == trip.trip_id,
                TripMember.user_id == actor_user_id,
                TripMember.status == "active"
            ).first()
            if not member:
                raise UnauthorizedDomainActionError(f"User '{actor_user_id}' is not an active trip member")

            if trip.mode == "Mode A" and trip.owner_user_id != actor_user_id:
                raise UnauthorizedDomainActionError("Only trip owner can restore revisions in Mode A")

            # Concurrency control: verify expected_version
            if itinerary.version != expected_version:
                raise VersionConflictError(
                    f"Optimistic lock conflict: expected itinerary version {expected_version}, but database version is {itinerary.version}"
                )

            # Query revision snapshots for target_version
            revisions = db.query(RevisionHistory).filter(
                RevisionHistory.item_id == item_id,
                RevisionHistory.version_number == target_version
            ).order_by(RevisionHistory.created_at.desc()).all()

            if not revisions:
                raise EntityNotFoundError(
                    f"No RevisionHistory snapshot found for item '{item_id}' at version {target_version}"
                )

            # Find a restorable state snapshot (not an event-only audit entry)
            restorable_revision = None
            for rev in revisions:
                snap = rev.snapshot_data or {}
                if snap.get("snapshot_type") == "RESTORABLE_ITEM_STATE" or snap.get("item_state"):
                    restorable_revision = rev
                    break

            if not restorable_revision:
                raise MalformedPayloadError(
                    f"RevisionHistory snapshots for version {target_version} contain only event audit records; full item restoration is unsupported"
                )

            snap_data = restorable_revision.snapshot_data or {}
            item_state = snap_data.get("item_state")
            if not isinstance(item_state, dict):
                raise MalformedPayloadError(
                    f"RevisionHistory snapshot for version {target_version} missing item_state dictionary"
                )

            required_fields = ("title", "entity_type", "cost", "currency")
            missing_fields = [k for k in required_fields if k not in item_state]
            if missing_fields:
                raise MalformedPayloadError(
                    f"Incomplete snapshot for version {target_version}: missing required field(s) {missing_fields}"
                )

            # Title is NOT NULL in database schema
            title_val = item_state.get("title")
            if title_val is None or not str(title_val).strip():
                raise MalformedPayloadError(
                    f"Invalid snapshot for version {target_version}: title cannot be null or blank"
                )

            # Validate cost and currency combinations
            cost_val = item_state.get("cost")
            currency_val = item_state.get("currency")

            parsed_cost = None
            if cost_val is not None:
                cost_str = str(cost_val).strip()
                try:
                    parsed_cost = Decimal(cost_str)
                    if not parsed_cost.is_finite():
                        raise MalformedPayloadError(f"Cost '{cost_val}' is non-finite (NaN/Inf)")
                except (InvalidOperation, ValueError):
                    raise MalformedPayloadError(f"Cost '{cost_val}' is not a valid Decimal")

                # Inconsistent combination check: non-null cost requires non-null currency
                if currency_val is None or not str(currency_val).strip():
                    raise MalformedPayloadError(
                        f"Invalid snapshot for version {target_version}: non-null cost '{cost_val}' requires a non-null currency"
                    )
            else:
                parsed_cost = None

            # Apply full restorable state EXACTLY (including explicit nulls)
            itinerary_item.title = str(title_val).strip()
            itinerary_item.entity_type = str(item_state["entity_type"]) if item_state["entity_type"] is not None else None

            # Clear or restore entity_id
            if "entity_id" in item_state:
                itinerary_item.entity_id = str(item_state["entity_id"]) if item_state["entity_id"] is not None else None

            # Clear or restore cost & currency
            itinerary_item.cost = parsed_cost
            itinerary_item.currency = str(currency_val).strip() if currency_val is not None else None

            # Clear or restore duration_minutes
            if "duration_minutes" in item_state:
                dur_val = item_state["duration_minutes"]
                if dur_val is not None:
                    try:
                        itinerary_item.duration_minutes = int(dur_val)
                    except (ValueError, TypeError):
                        raise MalformedPayloadError(f"duration_minutes '{dur_val}' must be an integer or null")
                else:
                    itinerary_item.duration_minutes = None

            if "item_type" in item_state and item_state["item_type"] is not None:
                itinerary_item.item_type = str(item_state["item_type"])

            # Invariant verification: materialized state must exactly equal the snapshot projection
            assert itinerary_item.title == str(title_val).strip()
            assert itinerary_item.cost == parsed_cost
            assert itinerary_item.currency == (str(currency_val).strip() if currency_val is not None else None)
            assert itinerary_item.entity_type == (str(item_state["entity_type"]) if item_state["entity_type"] is not None else None)
            if "entity_id" in item_state:
                assert itinerary_item.entity_id == (str(item_state["entity_id"]) if item_state["entity_id"] is not None else None)

            # Invalidate in-flight reconciliation leases, advance cycle, and clear previous cycle timing
            slot_consensus.slot_status = "CONFIRMED"
            slot_consensus.lease_token = None
            slot_consensus.lease_expires_at = None
            slot_consensus.closes_at = None
            slot_consensus.first_no_at = None
            slot_consensus.current_round = 1
            slot_consensus.consensus_cycle += 1

            itinerary.version += 1

            restored_persisted_state = {
                "title": itinerary_item.title,
                "item_type": itinerary_item.item_type,
                "entity_type": itinerary_item.entity_type,
                "entity_id": itinerary_item.entity_id,
                "cost": str(itinerary_item.cost) if itinerary_item.cost is not None else None,
                "currency": itinerary_item.currency,
                "duration_minutes": itinerary_item.duration_minutes
            }

            new_rev_id = f"rev_{uuid.uuid4().hex[:12]}"
            db.add(RevisionHistory(
                revision_id=new_rev_id,
                item_id=item_id,
                version_number=itinerary.version,
                snapshot_data={
                    "snapshot_type": "RESTORABLE_ITEM_STATE",
                    "event": "RESTORATION_COMMITTED",
                    "source_revision_id": restorable_revision.revision_id,
                    "restored_version": target_version,
                    "restored_by": actor_user_id,
                    "new_version": itinerary.version,
                    "item_state": restored_persisted_state
                },
                created_by=actor_user_id,
                created_at=now
            ))
            db.commit()

            return {
                "status": "RESTORED",
                "slot_id": item_id,
                "restored_version": target_version,
                "new_version": itinerary.version,
                "item_title": itinerary_item.title
            }
        except Exception:
            db.rollback()
            raise

    def get_decision_audits(
        self,
        db: Session,
        item_id: str,
        cycle: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """
        Retrieves 20-attribute AI decision audit records for an itinerary slot.
        """
        consensus_cycle_id = f"slc_{cycle}" if cycle is not None else None
        return self._audit_service.get_decision_audits(db, item_id, consensus_cycle_id=consensus_cycle_id)


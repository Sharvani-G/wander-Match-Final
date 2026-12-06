"""
Authoritative Sharvani Domain Service Contracts (Protocols & Types).
Phase 2 domain interfaces for cross-member development.
Defines domain operations, expected inputs, domain error types, and return models.
Zero runtime side effects, zero database initialization, zero external network calls.
"""
from typing import Protocol, List, Dict, Any, Optional, Callable
from decimal import Decimal
from datetime import datetime
from sqlalchemy.orm import Session

# --- Custom Domain Exception Hierarchy ---

class DomainError(Exception):
    """Base class for all Sharvani domain business errors."""
    pass

class EntityNotFoundError(DomainError):
    """Requested resource (Trip, Proposal, Itinerary, ItineraryItem, User, Photo) does not exist."""
    pass

class UnauthorizedDomainActionError(DomainError):
    """Actor does not hold required role or permission (e.g. non-member, non-owner in Mode A)."""
    pass

class VersionConflictError(DomainError):
    """Optimistic concurrency check failed (itineraries.version mismatch / CAS conflict)."""
    pass

class ProposalScopeMismatchError(DomainError):
    """Target proposal does not belong to the requested trip/item or is in an incompatible state."""
    pass

class IneligibleCandidateError(DomainError):
    """Proposal status is not 'open' or does not belong to the active consensus cycle."""
    pass

class ConsensusNotReachedError(DomainError):
    """Consensus requirements (unanimity or timer) not satisfied in Mode NA."""
    pass

class MandatoryCommentMissingError(DomainError):
    """A NO vote was cast without the required typed explanation/suggestion."""
    pass

class PartitionValidationError(DomainError):
    """Proposed branch grouping violates completeness, disjointness, or membership rules."""
    pass

class InvalidStateTransitionError(DomainError):
    """Attempted transition violates lifecycle rules (e.g. confirming terminal slot)."""
    pass

class EarlyBranchingUnavailableError(InvalidStateTransitionError):
    """
    Raised when automatic early branching prior to round cap (round 3) is attempted.
    Early branching is currently unavailable because trusted server-side evidence prerequisites
    (authoritative constraint provenance, untruncated candidate retrieval scope,
    and approved feasibility policy) are not established. Caller/model-supplied evidence
    cannot authorize early branching.
    """
    pass

class MalformedPayloadError(DomainError):
    """Payload or parameters violate domain format rules (e.g. invalid vote value, malformed match tags)."""
    pass

class MalformedAuditPayloadError(MalformedPayloadError):
    """Audit payload violates schema, attribute boundaries, or value domain constraints (docs/AI.md §8.1)."""
    pass

class IncompletePricingExportError(InvalidStateTransitionError):
    """Itinerary export cannot proceed because slot pricing is missing or unknown, preventing truthful total."""
    pass

class MixedCurrencyExportError(InvalidStateTransitionError):
    """Itinerary export cannot proceed because slots use mixed currencies without authorized conversion rates."""
    pass

class UnconfirmedSlotsExportError(InvalidStateTransitionError):
    """Itinerary export cannot proceed because one or more slots are unconfirmed or in consensus."""
    pass

class AmbiguousActiveItineraryError(InvalidStateTransitionError):
    """Itinerary export cannot proceed because active itinerary state is missing or ambiguous."""
    pass

class LeaseExpiredError(DomainError):
    """Raised when an async reconciliation attempt commits after lease expiry."""
    pass

class ConcurrentReconciliationError(DomainError):
    """Raised when another worker already holds an active reconciliation lease."""
    pass

class StaleSnapshotError(DomainError):
    """Raised when itinerary version, cycle, or state fingerprint mutated during async inference."""
    pass

class ConsensusDomainEvent:
    """Standardized event types for slot consensus lifecycle transitions."""
    PROPOSAL_CREATED = "proposalCreated"
    VOTE_CAST = "voteCast"
    VOTE_RETRACTED = "voteRetracted"
    SLOT_TIMER_STARTED = "slotTimerStarted"
    SLOT_TIMER_UPDATED = "slotTimerUpdated"
    SLOT_STATUS_CHANGED = "slotStatusChanged"
    CONSENSUS_RECONCILING = "consensusReconciling"
    AI_PLAN_GENERATED = "aiPlanGenerated"
    CLARIFICATION_REQUESTED = "consensus.clarification_requested"
    CLARIFICATION_SUBMITTED = "clarificationSubmitted"
    BRANCH_CONFIRMED = "branchConfirmed"
    NEGOTIATION_CARD_RENDERED = "negotiationCardRendered"
    ITINERARY_UPDATED = "itineraryUpdated"


# Canonical ISO-4217 currencies supported in WanderMatch PS-11 data
SUPPORTED_CANONICAL_CURRENCIES = {
    "INR", "USD", "EUR", "GBP", "AED", "SGD", "THB", "LKR", "NPR", "BTN",
    "MVR", "JPY", "KRW", "KWD", "BHD", "AUD", "CAD", "CHF", "MYR", "IDR",
    "VND", "CNY", "QAR", "SAR", "NZD"
}

# --- Service Protocols ---

class ITripDomainService(Protocol):
    """Trip, membership, itinerary lifecycle, and optimistic concurrency operations."""

    def verify_trip_membership(self, db: Session, trip_id: str, user_id: str) -> bool:
        """Checks if user_id is an active member of trip_id."""
        ...

    def get_trip(self, db: Session, trip_id: str, actor_user_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Retrieves authorized trip attributes or raises EntityNotFoundError / UnauthorizedDomainActionError.
        Requires actor_user_id for access to private trips.
        """
        ...

    def get_itinerary_with_items(self, db: Session, itinerary_id: str, actor_user_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Retrieves active itinerary and items or raises EntityNotFoundError / UnauthorizedDomainActionError.
        Monetary amounts in items are formatted as exact decimal strings (e.g. '25.00').
        """
        ...

    def update_itinerary_version_cas(self, db: Session, itinerary_id: str, expected_version: int) -> int:
        """
        Executes atomic CAS update:
        UPDATE itineraries SET version = version + 1 WHERE itinerary_id = :id AND version = :expected;
        Raises VersionConflictError if 0 rows affected.
        """
        ...

    def update_itinerary_item_atomically(
        self,
        db: Session,
        item_id: str,
        expected_version: int,
        actor_user_id: str,
        title: Optional[str] = None,
        cost: Optional[Decimal] = None,
        currency: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Updates master itinerary item fields and atomically increments itinerary version via CAS.
        Records audit revision snapshot.
        """
        ...

    def get_itinerary_export_payload(
        self,
        db: Session,
        trip_id: str,
        actor_user_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Builds the authoritative ItineraryExportPayload conforming to docs/NIKITHA.md §11 (FR-EXP-01).
        Enforces membership, active itinerary retrieval, and canonical formatting.
        """
        ...

class IProposalDomainService(Protocol):
    """Proposal creation, candidate lifecycle, and retrieval operations."""

    def create_slot_proposal(
        self,
        db: Session,
        itinerary_id: str,
        target_item_id: str,
        proposing_user_id: str,
        title: str,
        rationale: str,
        cost_delta: Decimal = Decimal("0.00"),
        currency: Optional[str] = None,
        entity_type: Optional[str] = "poi",
        entity_id: Optional[str] = None,
        _before_commit_hook: Optional[Callable[[], None]] = None
    ) -> Dict[str, Any]:
        """
        Persists a candidate proposal in status='open'.
        Validates target_item_id belongs to itinerary_id and proposing_user_id is active trip member.
        Serializes and acquires row lock on SlotConsensus; validates active cycle and non-terminal slot.
        Does NOT confirm the slot or increment master itinerary version.
        """
        ...

    def list_proposals_for_slot(
        self,
        db: Session,
        target_item_id: str,
        requesting_user_id: str
    ) -> List[Dict[str, Any]]:
        """Lists candidate proposals for target slot after verifying membership."""
        ...

class IVotingDomainService(Protocol):
    """Atomic voting operations and vote invariant enforcement."""

    def cast_vote(
        self,
        db: Session,
        proposal_id: str,
        user_id: str,
        value: str,
        comment: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Enforces:
        1. value in ('yes', 'no')
        2. comment non-empty when value == 'no' (raises MandatoryCommentMissingError)
        3. AC-VOT-02: retracts prior YES on competing proposal in same slot
        4. Idempotent re-voting on same proposal
        Returns vote entity representation.
        """
        ...

    def get_slot_votes_summary(
        self,
        db: Session,
        item_id: str,
        requesting_user_id: str
    ) -> Dict[str, Any]:
        """Returns structured vote tally and comments for all proposals on target slot."""
        ...

class IConsensusDomainService(Protocol):
    """Slot consensus state machine, snapshot acquisition, and proposal confirmation."""

    def confirm_slot_proposal(
        self,
        db: Session,
        item_id: str,
        proposal_id: str,
        expected_version: int,
        confirming_user_id: str
    ) -> Dict[str, Any]:
        """
        Authoritative confirmation guard:
        1. Verifies confirming_user_id authentication & trip membership before disclosing status.
        2. Acquires row lock on SlotConsensus FIRST, then Itinerary SECOND.
        3. Idempotent return on already confirmed identical proposal.
        4. Rejects conflicting proposals with VersionConflictError / 409.
        5. Mode A: checks trip.owner_user_id == confirming_user_id.
        6. Mode NA: requires internal server evaluation under authoritative acceptance policy
           (e.g., unanimous YES across active electorate members; timer-based auto-acceptance is subject
           to approved countdown policy and unresolved cycle/timer schema prerequisites).
        7. Bumps itineraries.version via CAS.
        """
        ...

    def start_async_reconciliation(self, db: Session, item_id: str, requesting_user_id: Optional[str] = None) -> Dict[str, Any]:
        """Phase 1: Captures immutable state snapshot, acquires an atomic lease claim under configured policy."""
        ...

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
        """Phase 2: Validates live lease token, OCC version, and state fingerprint match before mutation."""
        ...

    def mode_a_accept(
        self,
        db: Session,
        item_id: str,
        proposal_id: str,
        expected_version: int,
        owner_user_id: str
    ) -> Dict[str, Any]:
        """Mode A: Trip owner binds proposal to slot immediately, bumping itinerary version."""
        ...

    def mode_a_reject(
        self,
        db: Session,
        item_id: str,
        proposal_id: str,
        owner_user_id: str
    ) -> Dict[str, Any]:
        """Mode A: Trip owner rejects proposal, preserving baseline and clearing active timers."""
        ...

    def mode_a_extend_timer(
        self,
        db: Session,
        item_id: str,
        extension_seconds: int,
        owner_user_id: str
    ) -> Dict[str, Any]:
        """Mode A: Trip owner extends the slot voting deadline."""
        ...

    def mode_a_force_branch(
        self,
        db: Session,
        item_id: str,
        branches_data: List[Dict[str, Any]],
        expected_version: int,
        owner_user_id: str
    ) -> Dict[str, Any]:
        """Mode A: Trip owner forces immediate parallel branching across member sub-groups."""
        ...

    def check_and_advance_slot_timer(
        self,
        db: Session,
        item_id: str,
        caller_user_id: Optional[str] = None,
        catalog_candidates: Optional[List[Dict[str, Any]]] = None
    ) -> Dict[str, Any]:
        """
        Evaluates authoritative slot timer status and triggers transition if window closed:
        - Mode NA: auto-confirms on 0 NOs; initiates round reconciliation if round < 3;
          round-cap branches if round >= 3; supports early branching on proof of zero feasible candidates.
        """
        ...

    def process_chat_unanimous_override(
        self,
        db: Session,
        item_id: str,
        proposed_item_data: Dict[str, Any],
        agreeing_user_ids: List[str],
        expected_version: int,
        actor_user_id: str
    ) -> Dict[str, Any]:
        """Evaluates unanimous chat agreement: 100% active electorate confirms immediately."""
        ...

    def restore_revision(
        self,
        db: Session,
        item_id: str,
        target_version: int,
        expected_version: int,
        actor_user_id: str
    ) -> Dict[str, Any]:
        """Safely restores slot item from a prior historical RevisionHistory snapshot."""
        ...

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
        """Persists durable objection clarification and structured constraints."""
        ...

    def get_decision_audits(
        self,
        db: Session,
        item_id: str,
        cycle: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """Retrieves 20-attribute AI decision audit records for an itinerary slot."""
        ...


class IPhotoPersistenceService(Protocol):
    """Biometric candidate retrieval, photo record persistence, and face tags."""

    def get_candidate_member_embeddings(self, db: Session, trip_id: str, requesting_user_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        Returns registered ArcFace embeddings scoped strictly to active members of trip_id:
        [{'user_id': str, 'embedding_data': list[float]}].
        Requires requesting_user_id to be an authorized trip member or trusted service context.
        Biometric vectors are server-internal; never sent to browser.
        """
        ...

    def save_uploaded_photo_record(
        self,
        db: Session,
        photo_id: str,
        trip_id: str,
        uploader_id: str,
        photo_url: str,
        initial_status: str = "pending"
    ) -> Dict[str, Any]:
        """Creates Photo record with initial processing_status='pending'."""
        ...

    def save_photo_tags_records(
        self,
        db: Session,
        photo_id: str,
        face_matches: List[Dict[str, Any]],
        final_status: str = "processed"
    ) -> List[Dict[str, Any]]:
        """
        Persists PhotoPerson tags under Photo row lock.
        Updates Photo.processing_status to 'processed' (success) or 'failed' (worker error).
        Enforces identical normalized retry semantic equality; rejects conflicting confidence or user changes.
        Owns its transaction: commits and releases locks on success/no-op; rolls back on error.
        """
        ...

class ISecurityService(Protocol):
    """Clerk JWT claims verification and Svix webhook signature validation."""

    def verify_svix_signature(self, payload: bytes, headers: Dict[str, str], secret: Optional[str] = None) -> Dict[str, Any]:
        """Cryptographically verifies Svix webhook signature using secret."""
        ...

    def sync_clerk_user_to_db(self, db: Session, clerk_data: Dict[str, Any]) -> Dict[str, Any]:
        """Idempotently syncs Clerk user attributes and default user preferences."""
        ...


class IAuditPersistenceService(Protocol):
    """Authoritative service for persisting and querying 20-attribute AI decision audit records."""

    def build_decision_audit_payload(
        self,
        *,
        audit_id: Optional[str] = None,
        consensus_cycle_id: str,
        trip_id: str,
        item_id: str,
        itinerary_version: int,
        governance_mode: str,
        round_number: int,
        model_identifier: Optional[str] = None,
        prompt_template_version: Optional[str] = None,
        request_correlation_id: Optional[str] = None,
        sanitized_input_context: Optional[Dict[str, Any]] = None,
        evidence_references: Optional[List[str]] = None,
        generated_candidate_raw: Optional[Dict[str, Any]] = None,
        schema_validation_outcome: Any = "NOT_APPLICABLE",
        feasibility_validation_outcome: Any = "NOT_APPLICABLE",
        verification_status: Any = "UNVERIFIED",
        regeneration_attempt_count: int = 0,
        final_action_taken: str = "BLENDED_PROPOSAL_PUBLISHED",
        admin_override_outcome: Optional[str] = None,
        execution_latency_ms: Optional[float] = None
    ) -> Dict[str, Any]:
        """Constructs and validates the canonical 20-attribute decision audit record."""
        ...

    def record_decision_audit(
        self,
        db: Session,
        audit_payload: Dict[str, Any],
        actor_id: str = "ai",
        commit: bool = False
    ) -> Any:
        """Persists a 20-attribute decision audit record."""
        ...

    def get_decision_audits(
        self,
        db: Session,
        item_id: str,
        consensus_cycle_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Retrieves durable decision audit records for an itinerary slot."""
        ...


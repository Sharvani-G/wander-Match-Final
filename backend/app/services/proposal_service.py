"""
Sharvani Proposal Domain Service.
Implements authorized proposal creation, candidate retrieval, and slot proposal listing.
Guarantees separation between candidate proposals and master itinerary confirmation.
Enforces governance mode validation without fallback, finite Decimal cost_delta validation,
lexical & precision rules (max 2 decimal places, no scientific notation),
authoritative currency derivation & compatibility, durable current-cycle binding,
and slot status eligibility.
"""
from typing import Dict, Any, List, Optional, Callable
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone
import uuid
from sqlalchemy.orm import Session
from backend.app.models.provided import Trip, TripMember, Itinerary, ItineraryItem, Proposal
from backend.app.models.additive import SlotConsensus
from backend.app.services.contracts import (
    EntityNotFoundError,
    UnauthorizedDomainActionError,
    ProposalScopeMismatchError,
    InvalidStateTransitionError,
    MalformedPayloadError,
    SUPPORTED_CANONICAL_CURRENCIES
)

SUPPORTED_GOVERNANCE_MODES = {"Mode A", "Mode NA"}

class ProposalDomainService:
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
        Creates an open candidate proposal for a specific slot.
        Enforces:
        1. target_item_id exists and belongs to itinerary_id
        2. Parent trip exists with a supported governance mode (Mode A / Mode NA)
        3. proposing_user_id is active member of parent trip with editor or owner role
        4. Target slot is not locked or terminal
        5. cost_delta is finite Decimal with max 2 decimal places and no scientific notation
        6. currency is validated against canonical currencies or derived from target item (no ungrounded USD default)
        7. Binds proposal atomically to active SlotConsensus cycle
        8. Persists proposal in status='open'
        9. Returns exact formatted string for monetary values
        """
        if not title or not title.strip():
            raise MalformedPayloadError("Proposal title cannot be blank")

        if isinstance(cost_delta, bool):
            raise MalformedPayloadError("cost_delta cannot be a boolean")
        if isinstance(cost_delta, str) and ("e" in cost_delta.lower()):
            raise MalformedPayloadError("cost_delta cannot use scientific notation")
        try:
            dec_cost_delta = Decimal(str(cost_delta))
        except (InvalidOperation, TypeError, ValueError):
            raise MalformedPayloadError(f"Invalid monetary cost_delta: '{cost_delta}'")

        if dec_cost_delta.is_nan() or dec_cost_delta.is_infinite():
            raise MalformedPayloadError("cost_delta must be a finite number")
        if dec_cost_delta.as_tuple().exponent < -2:
            raise MalformedPayloadError("cost_delta cannot have more than 2 decimal places")
        if abs(dec_cost_delta) >= Decimal("10000000000"):
            raise MalformedPayloadError("cost_delta exceeds maximum permitted scale")

        try:
            # 1. Query target itinerary item
            item = db.query(ItineraryItem).filter(ItineraryItem.item_id == target_item_id).first()
            if not item:
                raise EntityNotFoundError(f"Target itinerary item '{target_item_id}' not found")
            if item.itinerary_id != itinerary_id:
                raise ProposalScopeMismatchError(
                    f"Item '{target_item_id}' belongs to itinerary '{item.itinerary_id}', not '{itinerary_id}'"
                )
            if item.locked:
                raise InvalidStateTransitionError(f"Cannot propose alternative for locked item '{target_item_id}'")

            # 2. Currency validation & authoritative derivation (no ungrounded USD default)
            clean_currency = None
            if currency is not None and str(currency).strip():
                clean_currency = str(currency).strip().upper()
                if clean_currency not in SUPPORTED_CANONICAL_CURRENCIES:
                    raise MalformedPayloadError(f"Unsupported canonical currency code: '{currency}'")
            else:
                # Derive from target item
                if item.currency:
                    clean_currency = item.currency.strip().upper()
                else:
                    raise MalformedPayloadError("Currency is required and cannot be defaulted")

            # Validate currency compatibility with target item
            if item.currency and clean_currency != item.currency.strip().upper():
                raise MalformedPayloadError(
                    f"Proposal currency '{clean_currency}' is incompatible with slot item currency '{item.currency}'"
                )

            # 3. Query itinerary
            itinerary = db.query(Itinerary).filter(Itinerary.itinerary_id == itinerary_id).first()
            if not itinerary:
                raise EntityNotFoundError(f"Itinerary '{itinerary_id}' not found")

            # 4. Query trip and validate mode explicitly (NO silent default fallback)
            trip = db.query(Trip).filter(Trip.trip_id == itinerary.trip_id).first()
            if not trip:
                raise EntityNotFoundError(f"Parent trip '{itinerary.trip_id}' not found")
            if trip.mode not in SUPPORTED_GOVERNANCE_MODES:
                raise InvalidStateTransitionError(
                    f"Unsupported trip governance mode '{trip.mode}'. Must be one of {SUPPORTED_GOVERNANCE_MODES}"
                )

            # 5. Check membership & role
            member = db.query(TripMember).filter(
                TripMember.trip_id == itinerary.trip_id,
                TripMember.user_id == proposing_user_id,
                TripMember.status == "active"
            ).first()
            if not member:
                raise UnauthorizedDomainActionError(
                    f"User '{proposing_user_id}' is not an active member of trip '{itinerary.trip_id}'"
                )
            if member.role == "viewer":
                raise UnauthorizedDomainActionError(
                    f"User '{proposing_user_id}' has role 'viewer' and cannot submit proposals"
                )

            # 6. Authoritative serialization: Acquire row lock on SlotConsensus.
            # FAIL CLOSED: If no SlotConsensus row exists, fail closed with typed prerequisite error.
            slot_consensus = db.query(SlotConsensus).filter(
                SlotConsensus.item_id == target_item_id
            ).with_for_update().first()

            if not slot_consensus:
                raise InvalidStateTransitionError(
                    f"Authoritative SlotConsensus record missing for slot item '{target_item_id}'. Cannot create proposal without slot consensus state."
                )

            if slot_consensus.slot_status in ("CONFIRMED", "BRANCHED"):
                raise InvalidStateTransitionError(
                    f"Target slot is in terminal state '{slot_consensus.slot_status}' and cannot accept new proposals"
                )

            raw_cycle = slot_consensus.consensus_cycle
            if raw_cycle is None or isinstance(raw_cycle, bool) or not isinstance(raw_cycle, int) or raw_cycle < 1:
                raise InvalidStateTransitionError(
                    f"Target slot '{target_item_id}' has invalid consensus cycle '{raw_cycle}'. Must be an integer >= 1."
                )

            current_cycle = raw_cycle
            proposal_action = "ADVISORY_PROPOSAL" if trip.mode == "Mode A" else "replace_item"

            # 7. Create proposal bound to current cycle
            proposal_id = f"prp_{uuid.uuid4().hex[:8]}"
            proposal = Proposal(
                proposal_id=proposal_id,
                itinerary_id=itinerary_id,
                proposed_by_user_id=proposing_user_id,
                action=proposal_action,
                target_item_id=target_item_id,
                entity_type=entity_type or "poi",
                entity_id=entity_id,
                title=title.strip(),
                rationale=rationale.strip() if rationale else "",
                cost_delta=dec_cost_delta,
                currency=clean_currency,
                consensus_cycle=current_cycle,
                status="open",
                created_at=datetime.now(timezone.utc),
                updated_at=datetime.now(timezone.utc)
            )
            db.add(proposal)

            # Update SlotConsensus status if in EMPTY state
            if slot_consensus.slot_status == "EMPTY":
                slot_consensus.slot_status = "IN_CONSENSUS"
                slot_consensus.updated_at = datetime.now(timezone.utc)

            if _before_commit_hook is not None:
                _before_commit_hook()

            db.commit()

            return {
                "proposal_id": proposal.proposal_id,
                "itinerary_id": proposal.itinerary_id,
                "target_item_id": proposal.target_item_id,
                "proposed_by_user_id": proposal.proposed_by_user_id,
                "title": proposal.title,
                "rationale": proposal.rationale,
                "cost_delta": f"{Decimal(str(proposal.cost_delta)):.2f}",
                "currency": proposal.currency,
                "consensus_cycle": proposal.consensus_cycle,
                "status": proposal.status,
                "action": proposal.action
            }
        except Exception:
            db.rollback()
            raise

    def list_proposals_for_slot(
        self,
        db: Session,
        target_item_id: str,
        requesting_user_id: str
    ) -> List[Dict[str, Any]]:
        """Lists candidate proposals for target slot after verifying membership."""
        item = db.query(ItineraryItem).filter(ItineraryItem.item_id == target_item_id).first()
        if not item:
            raise EntityNotFoundError(f"Itinerary item '{target_item_id}' not found")

        itinerary = db.query(Itinerary).filter(Itinerary.itinerary_id == item.itinerary_id).first()
        if not itinerary:
            raise EntityNotFoundError(f"Itinerary '{item.itinerary_id}' not found")

        # Check membership
        member = db.query(TripMember).filter(
            TripMember.trip_id == itinerary.trip_id,
            TripMember.user_id == requesting_user_id,
            TripMember.status == "active"
        ).first()
        if not member:
            raise UnauthorizedDomainActionError(f"User '{requesting_user_id}' is not an active member")

        proposals = db.query(Proposal).filter(
            Proposal.target_item_id == target_item_id
        ).order_by(Proposal.created_at.desc()).all()

        return [
            {
                "proposal_id": p.proposal_id,
                "itinerary_id": p.itinerary_id,
                "target_item_id": p.target_item_id,
                "proposed_by_user_id": p.proposed_by_user_id,
                "title": p.title,
                "rationale": p.rationale,
                "cost_delta": f"{Decimal(str(p.cost_delta)):.2f}" if p.cost_delta is not None else "0.00",
                "currency": p.currency,
                "consensus_cycle": p.consensus_cycle,
                "status": p.status,
                "action": p.action,
                "created_at": p.created_at.isoformat() if p.created_at else None
            }
            for p in proposals
        ]

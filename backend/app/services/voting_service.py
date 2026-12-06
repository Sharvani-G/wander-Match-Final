"""
Sharvani Voting Domain Service.
Implements binary vote rules, mandatory typed comments for NO,
fail-closed SlotConsensus row locking, terminal proposal rejection,
and single active YES auto-retraction per slot (AC-VOT-02) under serialization boundary.
"""
from typing import Dict, Any, List, Optional
from datetime import datetime, timezone, timedelta
import uuid
from sqlalchemy.orm import Session
from backend.app.models.provided import Trip, TripMember, Itinerary, ItineraryItem, Proposal, Vote
from backend.app.models.additive import SlotConsensus
from backend.app.utils.clock import IClock, SystemClock
from backend.app.services.contracts import (
    EntityNotFoundError,
    UnauthorizedDomainActionError,
    MandatoryCommentMissingError,
    IneligibleCandidateError,
    InvalidStateTransitionError,
    ProposalScopeMismatchError,
    MalformedPayloadError
)

class VotingDomainService:
    def __init__(
        self,
        clock: Optional[IClock] = None,
        window_duration: timedelta = timedelta(minutes=10)
    ):
        self._clock = clock or SystemClock()
        self._window_duration = window_duration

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
        3. target proposal exists and is in status='open' (terminal/stale rejected)
        4. user is active trip member with voting permissions (viewers rejected)
        5. acquires authoritative row-lock on SlotConsensus (fails closed if missing)
        6. validates proposal and slot status under the row-lock boundary
        7. AC-VOT-02: retracts prior YES on competing proposals in same slot
        8. Idempotent re-voting on same proposal
        9. First-NO bookkeeping strictly for eligible active votes
        """
        val_clean = str(value).strip().lower()
        if val_clean not in ("yes", "no"):
            raise MalformedPayloadError(f"Vote value must be 'yes' or 'no', got '{value}'")

        comment_clean = comment.strip() if comment else None
        if val_clean == "no" and not comment_clean:
            raise MandatoryCommentMissingError("A non-empty typed comment or suggestion is strictly required when voting NO")

        try:
            # 1. Query proposal
            proposal = db.query(Proposal).filter(Proposal.proposal_id == proposal_id).first()
            if not proposal:
                raise EntityNotFoundError(f"Proposal '{proposal_id}' not found")

            # Reject terminal or non-open proposals early
            if proposal.status != "open":
                raise IneligibleCandidateError(
                    f"Proposal '{proposal_id}' is in terminal/ineligible status '{proposal.status}' (must be 'open' to accept votes)"
                )

            # 2. Query itinerary & item
            itinerary = db.query(Itinerary).filter(Itinerary.itinerary_id == proposal.itinerary_id).first()
            if not itinerary:
                raise EntityNotFoundError(f"Parent itinerary '{proposal.itinerary_id}' not found")
            if not itinerary.is_active:
                raise InvalidStateTransitionError(f"Cannot vote on proposal for inactive itinerary '{itinerary.itinerary_id}'")

            target_item_id = proposal.target_item_id
            if not target_item_id:
                raise InvalidStateTransitionError(f"Proposal '{proposal_id}' has no target slot item ID")

            item = db.query(ItineraryItem).filter(ItineraryItem.item_id == target_item_id).first()
            if not item:
                raise EntityNotFoundError(f"Target itinerary item '{target_item_id}' not found")
            if item.itinerary_id != proposal.itinerary_id:
                raise ProposalScopeMismatchError(
                    f"Proposal target item '{item.item_id}' belongs to itinerary '{item.itinerary_id}', not '{proposal.itinerary_id}'"
                )

            # 3. Check membership & role
            member = db.query(TripMember).filter(
                TripMember.trip_id == itinerary.trip_id,
                TripMember.user_id == user_id,
                TripMember.status == "active"
            ).first()
            if not member:
                raise UnauthorizedDomainActionError(f"User '{user_id}' is not an active member of trip '{itinerary.trip_id}'")

            if member.role == "viewer":
                raise UnauthorizedDomainActionError(f"User '{user_id}' has role 'viewer' and is not permitted to vote")

            # 4. Authoritative serialization: Acquire row lock on SlotConsensus.
            # FAIL CLOSED: If no SlotConsensus row exists, fail closed with typed error.
            slot_con = db.query(SlotConsensus).filter(
                SlotConsensus.item_id == target_item_id
            ).with_for_update().first()

            if not slot_con:
                raise InvalidStateTransitionError(
                    f"Authoritative SlotConsensus record missing for slot item '{target_item_id}'. Cannot vote without slot consensus state."
                )

            if slot_con.slot_status in ("CONFIRMED", "BRANCHED"):
                raise InvalidStateTransitionError(
                    f"Slot '{target_item_id}' is in terminal status '{slot_con.slot_status}' and is closed to voting"
                )

            now_utc = self._clock.now()

            # Check if voting window is closed (T-04, T-04a: ERR_WINDOW_CLOSED)
            slot_closes = getattr(slot_con, "closes_at", None)
            if slot_closes is not None:
                if slot_closes.tzinfo is None:
                    slot_closes = slot_closes.replace(tzinfo=timezone.utc)
                if now_utc >= slot_closes:
                    raise InvalidStateTransitionError(
                        f"Voting window has closed for slot '{target_item_id}' (ERR_WINDOW_CLOSED)"
                    )

            # Re-verify proposal state and cycle eligibility under lock
            db.refresh(proposal)
            if proposal.status != "open":
                raise IneligibleCandidateError(
                    f"Proposal '{proposal_id}' transitioned to ineligible status '{proposal.status}'"
                )
            if proposal.consensus_cycle is None:
                raise IneligibleCandidateError(
                    f"Proposal '{proposal_id}' has no bound consensus cycle (unbound legacy candidate)"
                )
            if proposal.consensus_cycle != slot_con.consensus_cycle:
                raise IneligibleCandidateError(
                    f"Proposal '{proposal_id}' belongs to consensus cycle {proposal.consensus_cycle}, but active slot cycle is {slot_con.consensus_cycle}"
                )

            # 5. First-NO bookkeeping only for eligible vote
            if val_clean == "no":
                if slot_con.first_no_at is None:
                    slot_con.first_no_at = now_utc
                    if getattr(slot_con, "closes_at", None) is None:
                        slot_con.closes_at = now_utc + self._window_duration
                if slot_con.slot_status == "EMPTY":
                    slot_con.slot_status = "IN_CONSENSUS"
                slot_con.updated_at = now_utc


            # 6. Enforce AC-VOT-02: Retract prior YES on competing proposals in the same slot and current cycle
            retracted_prior_yes = False
            if val_clean == "yes":
                competing_proposals = db.query(Proposal.proposal_id).filter(
                    Proposal.itinerary_id == proposal.itinerary_id,
                    Proposal.target_item_id == target_item_id,
                    Proposal.consensus_cycle == slot_con.consensus_cycle,
                    Proposal.proposal_id != proposal_id
                ).all()
                competing_ids = [p[0] for p in competing_proposals]

                if competing_ids:
                    prior_yes_votes = db.query(Vote).filter(
                        Vote.proposal_id.in_(competing_ids),
                        Vote.user_id == user_id,
                        Vote.value == "yes"
                    ).all()

                    for prior_vote in prior_yes_votes:
                        db.delete(prior_vote)
                        retracted_prior_yes = True

            # 7. Insert or update vote on current proposal (Idempotent re-voting)
            existing_vote = db.query(Vote).filter(
                Vote.proposal_id == proposal_id,
                Vote.user_id == user_id
            ).first()

            if existing_vote:
                existing_vote.value = val_clean
                existing_vote.comment = comment_clean
                existing_vote.updated_at = now_utc
                vote_record = existing_vote
            else:
                vote_id = f"vot_{uuid.uuid4().hex[:8]}"
                vote_record = Vote(
                    vote_id=vote_id,
                    proposal_id=proposal_id,
                    user_id=user_id,
                    value=val_clean,
                    comment=comment_clean,
                    cast_at=now_utc,
                    updated_at=now_utc
                )
                db.add(vote_record)

            db.commit()

            return {
                "vote_id": vote_record.vote_id,
                "proposal_id": vote_record.proposal_id,
                "user_id": vote_record.user_id,
                "value": vote_record.value,
                "comment": vote_record.comment,
                "retracted_prior_yes": retracted_prior_yes,
                "retracted_competing_yes": retracted_prior_yes
            }
        except Exception:
            db.rollback()
            raise

    def get_slot_votes_summary(
        self,
        db: Session,
        item_id: str,
        requesting_user_id: str
    ) -> Dict[str, Any]:
        """Returns structured vote tally and comments for all proposals on target slot."""
        item = db.query(ItineraryItem).filter(ItineraryItem.item_id == item_id).first()
        if not item:
            raise EntityNotFoundError(f"Itinerary item '{item_id}' not found")

        itinerary = db.query(Itinerary).filter(Itinerary.itinerary_id == item.itinerary_id).first()
        if not itinerary:
            raise EntityNotFoundError(f"Parent itinerary '{item.itinerary_id}' not found")

        # Verify membership
        member = db.query(TripMember).filter(
            TripMember.trip_id == itinerary.trip_id,
            TripMember.user_id == requesting_user_id,
            TripMember.status == "active"
        ).first()
        if not member:
            raise UnauthorizedDomainActionError(f"User '{requesting_user_id}' is not an active member")

        # Fetch proposals for this slot
        proposals = db.query(Proposal).filter(Proposal.target_item_id == item_id).all()
        proposal_ids = [p.proposal_id for p in proposals]

        votes = db.query(Vote).filter(Vote.proposal_id.in_(proposal_ids)).all() if proposal_ids else []

        summary = {
            "item_id": item_id,
            "total_proposals": len(proposals),
            "proposals": {}
        }

        for p in proposals:
            p_votes = [v for v in votes if v.proposal_id == p.proposal_id]
            yes_count = sum(1 for v in p_votes if v.value == "yes")
            no_count = sum(1 for v in p_votes if v.value == "no")
            comments = [v.comment for v in p_votes if v.comment]

            summary["proposals"][p.proposal_id] = {
                "title": p.title,
                "status": p.status,
                "yes_votes": yes_count,
                "no_votes": no_count,
                "objections": comments
            }

        return summary

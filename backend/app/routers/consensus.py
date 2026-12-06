from datetime import datetime, timedelta, timezone
from decimal import Decimal
import logging
from typing import Any, Dict, List, Optional, Union
import uuid

from fastapi import APIRouter, Body, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session

from ..database import get_db
from ..dependencies import (
    get_consensus_service,
    get_proposal_service,
    get_voting_service,
    verify_trip_member,
)
from ..errors import (
    RFC7807ValidationRoute,
    problem_detail_response,
    pydantic_validation_error_to_problem_response,
)
from ..models.provided import Trip, TripMember, Itinerary, ItineraryItem, Proposal, Vote, User
from ..models.additive import SlotConsensus, Branch, BranchMember, RevisionHistory, TripChatMessage
from ..schemas.proposal import BranchModifyRequest, ChatProposeRequest, CheckTimerRequest, ProposalCreate
from ..schemas.vote import VoteCreate
from ..services.clerk_auth import get_current_user
from ..websocket_manager import ws_manager


logger = logging.getLogger("wandermatch.consensus")

router = APIRouter(prefix="/api", tags=["consensus & proposals"], route_class=RFC7807ValidationRoute)


def generate_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


# --- Schemas ---

class CreateProposalRequest(BaseModel):
    itm_id: str = Field(..., description="Target itinerary item ID")
    proposed_by_user_id: Optional[str] = Field(default=None, description="Deprecated caller ID (derived from auth)")
    title: str = Field(..., min_length=1)
    rationale: Optional[str] = Field(default="")
    cost_delta: Optional[float] = Field(default=0.0)
    currency: Optional[str] = Field(default="USD")


class CastVoteRequest(BaseModel):
    prp_id: str = Field(..., description="Proposal ID")
    user_id: Optional[str] = Field(default=None, description="Deprecated caller ID (derived from auth)")
    value: str = Field(..., description="'yes' or 'no'")
    comment: Optional[str] = Field(default=None)


class BatchVoteItem(BaseModel):
    user_id: str
    value: str
    comment: Optional[str] = None


class BatchVoteRequest(BaseModel):
    itm_id: str
    prp_id: str
    votes: List[BatchVoteItem]


class ModeAInvokeRequest(BaseModel):
    itm_id: str
    user_id: Optional[str] = None


class ModeAAcceptRequest(BaseModel):
    itm_id: str
    user_id: Optional[str] = None
    proposal_id: Optional[str] = None


class ModeAForceBranchRequest(BaseModel):
    itm_id: str
    user_id: Optional[str] = None


class ModeAExtendRequest(BaseModel):
    itm_id: str
    user_id: Optional[str] = None
    extend_minutes: Optional[int] = 10


class ModeADirectConfirmRequest(BaseModel):
    itm_id: str
    user_id: Optional[str] = None
    proposal_id: str


class ReconcileRequest(BaseModel):
    prp_id: str
    user_id: Optional[str] = None


# --- Helpers ---

def _is_deadline_expired(closes_at: Optional[datetime], now: datetime) -> bool:
    """Safely evaluate whether a nullable UTC deadline has elapsed."""
    if closes_at is None:
        return False
    closes_utc = closes_at.replace(tzinfo=timezone.utc) if closes_at.tzinfo is None else closes_at
    return now >= closes_utc

def _get_item_and_trip(db: Session, item_id: str):
    item = db.query(ItineraryItem).filter(ItineraryItem.item_id == item_id).first()
    if not item:
        raise HTTPException(status_code=404, detail=f"Itinerary slot '{item_id}' not found")
    itinerary = db.query(Itinerary).filter(Itinerary.itinerary_id == item.itinerary_id).first()
    if not itinerary:
        raise HTTPException(status_code=404, detail="Itinerary not found")
    trip = db.query(Trip).filter(Trip.trip_id == itinerary.trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found")
    return item, itinerary, trip


def _verify_member(db: Session, trip_id: str, user_id: str):
    verify_trip_member(db, trip_id, user_id)
    return True


def _verify_owner(trip: Trip, user_id: str):
    if trip.owner_user_id != user_id:
        raise HTTPException(status_code=403, detail="Action gated to trip owner/admin only")


# --- Endpoints ---

@router.post("/proposals")
async def create_proposal(
    req: ProposalCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    proposal_service: Any = Depends(get_proposal_service),
):
    """Delegate proposal creation to ProposalDomainService and broadcast post-commit."""
    actor_id = current_user.user_id
    item, itinerary, trip = _get_item_and_trip(db, req.itm_id)
    _verify_member(db, trip.trip_id, actor_id)

    result = proposal_service.create_slot_proposal(
        db=db,
        itinerary_id=itinerary.itinerary_id,
        target_item_id=req.itm_id,
        proposing_user_id=actor_id,
        title=req.title,
        rationale=req.rationale,
        cost_delta=Decimal(req.cost_delta),
        currency=req.currency,
        entity_type=req.entity_type,
        entity_id=req.entity_id,
    )

    prp_id = result["proposal_id"]
    cost_delta_str = str(result.get("cost_delta", req.cost_delta))

    # Broadcast canonical camelCase event strictly after service commit succeeds
    await ws_manager.broadcast_event(
        trip.trip_id,
        "proposalCreated",
        {
            "itmId": req.itm_id,
            "proposal": {
                "prpId": prp_id,
                "itnId": req.itm_id,
                "proposedByUserId": result.get("proposed_by_user_id", actor_id),
                "title": result.get("title", req.title),
                "rationale": result.get("rationale", req.rationale),
                "costDelta": cost_delta_str,
                "currency": result.get("currency", req.currency),
                "status": result.get("status", "open"),
            },
        },
    )

    return {
        "message": "Proposal created. Status is IN_CONSENSUS.",
        "proposal": {
            "proposal_id": prp_id,
            "itm_id": result.get("target_item_id", req.itm_id),
            "itinerary_id": result.get("itinerary_id", itinerary.itinerary_id),
            "title": result.get("title", req.title),
            "rationale": result.get("rationale", req.rationale),
            "cost_delta": cost_delta_str,
            "currency": result.get("currency", req.currency),
            "consensus_cycle": result.get("consensus_cycle", 1),
            "status": result.get("status", "open"),
            "action": result.get("action", "replace"),
            "proposed_by_user_id": result.get("proposed_by_user_id", actor_id),
        },
    }


@router.get("/slots/{itm_id}/active-proposal")
def get_active_proposal_for_slot(
    itm_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Returns the current active proposal open for voting on an itinerary slot."""
    item, itinerary, trip = _get_item_and_trip(db, itm_id)
    _verify_member(db, trip.trip_id, current_user.user_id)
    consensus = db.query(SlotConsensus).filter(SlotConsensus.item_id == itm_id).first()
    
    active_proposal = db.query(Proposal).filter(
        Proposal.target_item_id == itm_id,
        Proposal.status == "open"
    ).order_by(Proposal.created_at.desc()).first()

    votes_list = []
    if active_proposal:
        votes = db.query(Vote).filter(Vote.proposal_id == active_proposal.proposal_id).all()
        votes_list = [{"user_id": v.user_id, "value": v.value, "comment": v.comment} for v in votes]

    return {
        "slot_id": itm_id,
        "slot_status": consensus.slot_status if consensus else "draft",
        "current_round": consensus.current_round if consensus else 0,
        "active_proposal_id": active_proposal.proposal_id if active_proposal else None,
        "active_proposal": {
            "proposal_id": active_proposal.proposal_id,
            "title": active_proposal.title,
            "rationale": active_proposal.rationale,
            "cost_delta": float(active_proposal.cost_delta) if active_proposal.cost_delta is not None else 0.0,
            "currency": active_proposal.currency,
            "status": active_proposal.status,
            "closes_at": active_proposal.closes_at.isoformat() if active_proposal.closes_at else None,
        } if active_proposal else None,
        "votes_count": len(votes_list),
        "votes": votes_list,
    }


@router.get("/slots/{itm_id}/history")
def get_slot_history(
    itm_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Returns full chronological proposal and voting history for an itinerary slot."""
    item, itinerary, trip = _get_item_and_trip(db, itm_id)
    _verify_member(db, trip.trip_id, current_user.user_id)
    consensus = db.query(SlotConsensus).filter(SlotConsensus.item_id == itm_id).first()
    proposals = db.query(Proposal).filter(Proposal.target_item_id == itm_id).order_by(Proposal.created_at.asc()).all()

    history = []
    for p in proposals:
        votes = db.query(Vote).filter(Vote.proposal_id == p.proposal_id).all()
        yes_count = sum(1 for v in votes if v.value == "yes")
        no_count = sum(1 for v in votes if v.value == "no")
        history.append({
            "proposal_id": p.proposal_id,
            "proposed_by_user_id": p.proposed_by_user_id,
            "title": p.title,
            "rationale": p.rationale,
            "cost_delta": float(p.cost_delta) if p.cost_delta is not None else 0.0,
            "status": p.status,
            "created_at": p.created_at.isoformat(),
            "votes": [{"user_id": v.user_id, "value": v.value, "comment": v.comment} for v in votes],
            "yes_count": yes_count,
            "no_count": no_count,
            "total_votes": len(votes),
        })

    return {
        "item_id": itm_id,
        "current_slot_status": consensus.slot_status if consensus else "draft",
        "current_round": consensus.current_round if consensus else 0,
        "proposals_count": len(history),
        "history": history
    }


@router.post("/votes")
async def cast_vote(
    req: VoteCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    voting_service: Any = Depends(get_voting_service),
):
    """
    Delegate binary vote casting (AC-VOT-02) to VotingDomainService and broadcast post-commit.
    Note: VotingDomainService strictly requires TripMember.status == 'active' and role != 'viewer'.
    """
    proposal = db.query(Proposal).filter(Proposal.proposal_id == req.prp_id).first()
    if not proposal:
        raise HTTPException(status_code=404, detail=f"Proposal '{req.prp_id}' not found")
    item, itinerary, trip = _get_item_and_trip(db, proposal.target_item_id)
    _verify_member(db, trip.trip_id, current_user.user_id)

    vote_result = voting_service.cast_vote(
        db=db,
        proposal_id=req.prp_id,
        user_id=current_user.user_id,
        value=req.value,
        comment=req.comment,
    )

    summary = voting_service.get_slot_votes_summary(
        db=db,
        item_id=item.item_id,
        requesting_user_id=current_user.user_id,
    )
    prp_summary = (summary.get("proposals") or {}).get(req.prp_id, {})
    yes_count = int(prp_summary.get("yes_votes", 0))
    no_count = int(prp_summary.get("no_votes", 0))
    total_votes = yes_count + no_count

    consensus = db.query(SlotConsensus).filter(SlotConsensus.item_id == item.item_id).first()
    slot_status_raw = (getattr(consensus, "slot_status", None) or "IN_CONSENSUS")
    slot_status_upper = slot_status_raw.upper()
    unanimous_confirmed = slot_status_upper == "CONFIRMED" or getattr(proposal, "status", None) == "accepted"

    closes_dt = getattr(consensus, "closes_at", None) or getattr(proposal, "closes_at", None)
    closes_at_iso = closes_dt.isoformat() if isinstance(closes_dt, datetime) else closes_dt

    # Broadcast canonical camelCase event strictly after service commit succeeds
    await ws_manager.broadcast_event(
        trip.trip_id,
        "voteCast",
        {
            "itmId": item.item_id,
            "prpId": req.prp_id,
            "usrId": current_user.user_id,
            "value": vote_result.get("value", req.value),
            "comment": vote_result.get("comment"),
            "totalVotes": total_votes,
            "yesCount": yes_count,
            "noCount": no_count,
            "unanimousConfirmed": unanimous_confirmed,
            "slotStatus": slot_status_upper,
            "retractedPriorYes": bool(vote_result.get("retracted_prior_yes", False)),
            "retractedCompetingYes": bool(vote_result.get("retracted_competing_yes", False)),
        },
    )

    if unanimous_confirmed:
        await ws_manager.broadcast_event(
            trip.trip_id,
            "slotStatusChanged",
            {
                "itmId": item.item_id,
                "slotStatus": "CONFIRMED",
                "acceptedProposalId": req.prp_id,
                "title": getattr(item, "title", None) or getattr(proposal, "title", None),
            },
        )

    return {
        "status": "success",
        "vote_id": vote_result.get("vote_id"),
        "proposal_id": req.prp_id,
        "user_id": vote_result.get("user_id", current_user.user_id),
        "value": vote_result.get("value", req.value),
        "comment": vote_result.get("comment"),
        "retracted_prior_yes": bool(vote_result.get("retracted_prior_yes", False)),
        "retracted_competing_yes": bool(vote_result.get("retracted_competing_yes", False)),
        "unanimous_fast_path": unanimous_confirmed,
        "yes_count": yes_count,
        "no_count": no_count,
        "slot_status": slot_status_raw,
        "closes_at": closes_at_iso,
        "closesAt": closes_at_iso,
    }


@router.post("/votes/batch")
async def cast_votes_batch(
    req: BatchVoteRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    voting_service: Any = Depends(get_voting_service),
):
    """Batch voting for the authenticated caller's own votes."""
    for v in req.votes:
        if v.user_id != current_user.user_id:
            raise HTTPException(status_code=403, detail="Cannot cast batch votes on behalf of another user")
    if not req.votes:
        raise HTTPException(status_code=400, detail="Empty vote list")

    validated_votes: List[VoteCreate] = []
    for v in req.votes:
        try:
            validated_votes.append(VoteCreate(prpId=req.prp_id, value=v.value, comment=v.comment))
        except ValidationError as exc:
            return pydantic_validation_error_to_problem_response(request, exc, default_status=400)

    last_res: Dict[str, Any] = {}
    for v_req in validated_votes:
        last_res = await cast_vote(
            v_req,
            current_user=current_user,
            db=db,
            voting_service=voting_service,
        )
    return last_res


# --- Mode A Admin Controls ---

@router.post("/consensus/mode-a/invoke")
async def mode_a_invoke_ai(
    req: ModeAInvokeRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Admin explicitly triggers AI reconciliation advice for a slot in Mode A. Gated to owner."""
    item, itinerary, trip = _get_item_and_trip(db, req.itm_id)
    _verify_owner(trip, current_user.user_id)

    consensus = db.query(SlotConsensus).filter(SlotConsensus.item_id == req.itm_id).first()
    if not consensus:
        consensus = SlotConsensus(
            consensus_id=generate_id("cns"),
            item_id=req.itm_id,
            slot_status="in_consensus",
            current_round=1,
            consensus_cycle=1,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
        db.add(consensus)

    active_proposal = db.query(Proposal).filter(
        Proposal.target_item_id == req.itm_id,
        Proposal.status == "open"
    ).order_by(Proposal.created_at.desc()).first()

    prop_title = active_proposal.title if active_proposal else item.title
    recommendation = {
        "advisory": True,
        "proposed_title": f"Harmonized {prop_title} & Cultural Walk",
        "rationale": "AI synthesized compromise balancing sightseeing and activity pacing for group members.",
        "cost_delta": 15.0,
        "currency": "USD",
        "generated_at": datetime.now(timezone.utc).isoformat()
    }

    consensus.updated_at = datetime.now(timezone.utc)
    db.commit()

    await ws_manager.broadcast_ai_plan(
        trip.trip_id,
        {"itmId": req.itm_id, "recommendation": recommendation},
    )

    return {
        "status": "advisory_ready",
        "itm_id": req.itm_id,
        "admin_recommendation": recommendation
    }


@router.post("/consensus/mode-a/accept")
async def mode_a_accept(
    req: ModeAAcceptRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Admin accepts the recommendation or proposal, locking it into the itinerary (CONFIRMED)."""
    item, itinerary, trip = _get_item_and_trip(db, req.itm_id)
    _verify_owner(trip, current_user.user_id)

    consensus = db.query(SlotConsensus).filter(SlotConsensus.item_id == req.itm_id).first()
    if not consensus:
        consensus = SlotConsensus(
            consensus_id=generate_id("cns"),
            item_id=req.itm_id,
            slot_status="confirmed",
            current_round=1,
            consensus_cycle=1,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
        db.add(consensus)

    if req.proposal_id:
        proposal = db.query(Proposal).filter(Proposal.proposal_id == req.proposal_id).first()
        if proposal:
            proposal.status = "accepted"
            item.title = proposal.title
            if proposal.cost_delta:
                item.cost = (item.cost or Decimal("0.0")) + proposal.cost_delta

    consensus.slot_status = "confirmed"
    consensus.updated_at = datetime.now(timezone.utc)
    item.status = "confirmed"
    db.commit()

    await ws_manager.broadcast_event(
        trip.trip_id,
        "slotStatusChanged",
        {"itmId": req.itm_id, "slotStatus": "CONFIRMED", "title": item.title},
    )

    return {"status": "confirmed", "itm_id": req.itm_id, "title": item.title}


@router.post("/consensus/mode-a/force-branch")
async def mode_a_force_branch(
    req: ModeAForceBranchRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Admin overrides consensus and creates parallel branches for the slot."""
    item, itinerary, trip = _get_item_and_trip(db, req.itm_id)
    _verify_owner(trip, current_user.user_id)

    consensus = db.query(SlotConsensus).filter(SlotConsensus.item_id == req.itm_id).first()
    if not consensus:
        consensus = SlotConsensus(
            consensus_id=generate_id("cns"),
            item_id=req.itm_id,
            slot_status="branched",
            current_round=1,
            consensus_cycle=1,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
        db.add(consensus)
    else:
        consensus.slot_status = "branched"
        consensus.updated_at = datetime.now(timezone.utc)

    # Create 2 branches
    branch_a = Branch(
        branch_id=generate_id("brn"),
        item_id=req.itm_id,
        title=f"{item.title} (Branch A)",
        status="active",
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc)
    )
    branch_b = Branch(
        branch_id=generate_id("brn"),
        item_id=req.itm_id,
        title=f"{item.title} (Branch B)",
        status="active",
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc)
    )
    db.add(branch_a)
    db.add(branch_b)
    db.commit()

    await ws_manager.broadcast_event(
        trip.trip_id,
        "slotStatusChanged",
        {
            "itmId": req.itm_id,
            "slotStatus": "BRANCHED",
            "branches": [
                {"branchId": branch_a.branch_id, "title": branch_a.title},
                {"branchId": branch_b.branch_id, "title": branch_b.title},
            ],
        },
    )

    return {
        "status": "branched",
        "itm_id": req.itm_id,
        "branches": [
            {"branch_id": branch_a.branch_id, "title": branch_a.title},
            {"branch_id": branch_b.branch_id, "title": branch_b.title},
        ]
    }


@router.post("/consensus/mode-a/extend")
async def mode_a_extend(
    req: ModeAExtendRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Admin extends voting round without auto-branching."""
    item, itinerary, trip = _get_item_and_trip(db, req.itm_id)
    _verify_owner(trip, current_user.user_id)

    consensus = db.query(SlotConsensus).filter(SlotConsensus.item_id == req.itm_id).first()
    if not consensus:
        consensus = SlotConsensus(
            consensus_id=generate_id("cns"),
            item_id=req.itm_id,
            slot_status="in_consensus",
            current_round=1,
            consensus_cycle=1,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
        db.add(consensus)
    else:
        consensus.current_round = (consensus.current_round or 1) + 1
        consensus.updated_at = datetime.now(timezone.utc)

    db.commit()

    await ws_manager.broadcast_event(
        trip.trip_id,
        "slotStatusChanged",
        {
            "itmId": req.itm_id,
            "slotStatus": (consensus.slot_status or "IN_CONSENSUS").upper(),
            "currentRound": consensus.current_round,
        },
    )

    return {"status": "extended", "itm_id": req.itm_id, "current_round": consensus.current_round}


@router.post("/consensus/mode-a/direct-confirm")
async def mode_a_direct_confirm(
    req: ModeADirectConfirmRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Admin directly confirms any open proposal into the itinerary slot without waiting."""
    item, itinerary, trip = _get_item_and_trip(db, req.itm_id)
    _verify_owner(trip, current_user.user_id)

    proposal = db.query(Proposal).filter(Proposal.proposal_id == req.proposal_id).first()
    if not proposal:
        raise HTTPException(status_code=404, detail=f"Proposal '{req.proposal_id}' not found")

    proposal.status = "accepted"
    item.title = proposal.title
    if proposal.cost_delta:
        item.cost = (item.cost or Decimal("0.0")) + proposal.cost_delta
    item.status = "confirmed"

    consensus = db.query(SlotConsensus).filter(SlotConsensus.item_id == req.itm_id).first()
    if not consensus:
        consensus = SlotConsensus(
            consensus_id=generate_id("cns"),
            item_id=req.itm_id,
            slot_status="confirmed",
            current_round=1,
            consensus_cycle=1,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
        db.add(consensus)
    else:
        consensus.slot_status = "confirmed"
        consensus.updated_at = datetime.now(timezone.utc)

    db.commit()

    await ws_manager.broadcast_event(
        trip.trip_id,
        "slotStatusChanged",
        {"itmId": req.itm_id, "slotStatus": "CONFIRMED", "title": item.title},
    )

    return {"status": "confirmed", "itm_id": req.itm_id, "title": item.title}


@router.post("/consensus/reconcile")
async def consensus_reconcile(
    req: ReconcileRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Unified consensus reconciliation endpoint per PANCHAMI.md line 771."""
    proposal = db.query(Proposal).filter(Proposal.proposal_id == req.prp_id).first()
    if not proposal:
        raise HTTPException(status_code=404, detail="Proposal not found")
    item, itinerary, trip = _get_item_and_trip(db, proposal.target_item_id)
    _verify_member(db, trip.trip_id, current_user.user_id)

    is_mode_a = (trip.mode or "").strip().lower() in ["mode a", "mode_a", "admin"]
    user_id = current_user.user_id

    if is_mode_a:
        return await mode_a_invoke_ai(ModeAInvokeRequest(itm_id=item.item_id, user_id=user_id), db)
    else:
        # Mode NA automatic reconcile
        consensus = db.query(SlotConsensus).filter(SlotConsensus.item_id == item.item_id).first()
        round_num = (consensus.current_round or 1) + 1 if consensus else 2
        if consensus:
            consensus.current_round = round_num
            consensus.updated_at = datetime.now(timezone.utc)
            db.commit()

        # Mode NA synthesis
        compromise = {
            "mode": "Mode NA",
            "round": round_num,
            "compromise_title": f"Collaborative Plan: {proposal.title} with Group Lunch",
            "status": "in_consensus",
            "closes_at": (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),
        }

        await ws_manager.broadcast_ai_plan(
            trip.trip_id,
            {"itmId": item.item_id, "recommendation": compromise},
        )

        return compromise


@router.post("/proposals/check-timer")
async def check_timer(
    req: CheckTimerRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    consensus_service: Any = Depends(get_consensus_service),
):
    """
    Delegate Mode NA / Mode A slot timer evaluation to ConsensusDomainService.
    Broadcasts slotStatusChanged strictly after successful service execution.
    """
    proposal = db.query(Proposal).filter(Proposal.proposal_id == req.prp_id).first()
    if not proposal:
        raise HTTPException(status_code=404, detail="Proposal not found")
    item, itinerary, trip = _get_item_and_trip(db, proposal.target_item_id)
    _verify_member(db, trip.trip_id, current_user.user_id)
    consensus = db.query(SlotConsensus).filter(SlotConsensus.item_id == item.item_id).first()

    result = consensus_service.check_and_advance_slot_timer(
        db=db,
        item_id=item.item_id,
        caller_user_id=current_user.user_id,
    )

    outcome_status = result.get("status", "WINDOW_ACTIVE")
    auto_confirmed = outcome_status == "AUTO_CONFIRMED"
    expired = outcome_status in (
        "AUTO_CONFIRMED",
        "WINDOW_CLOSED_ADVISORY",
        "NO_OPEN_PROPOSAL",
        "RECONCILIATION_REQUIRED",
        "ROUND_CAP_BRANCHED",
    )

    raw_closes = result.get("closes_at")
    if raw_closes is None:
        raw_closes = getattr(consensus, "closes_at", None) or getattr(proposal, "closes_at", None)
    closes_at_iso = raw_closes.isoformat() if isinstance(raw_closes, datetime) else raw_closes

    if auto_confirmed:
        slot_status_out = "confirmed"
        await ws_manager.broadcast_event(
            trip.trip_id,
            "slotStatusChanged",
            {
                "itmId": item.item_id,
                "slotStatus": "CONFIRMED",
                "acceptedProposalId": result.get("proposal_id"),
                "itineraryVersion": result.get("itinerary_version"),
                "reason": "10-minute timer expired with zero NO votes",
            },
        )
    elif outcome_status == "ROUND_CAP_BRANCHED":
        slot_status_out = "branched"
        await ws_manager.broadcast_event(
            trip.trip_id,
            "slotStatusChanged",
            {
                "itmId": item.item_id,
                "slotStatus": "BRANCHED",
                "itineraryVersion": result.get("itinerary_version"),
                "reason": "Round cap reached with unresolved NO votes",
            },
        )
    elif outcome_status == "RECONCILIATION_REQUIRED":
        slot_status_out = "in_consensus"
        await ws_manager.broadcast_event(
            trip.trip_id,
            "slotStatusChanged",
            {
                "itmId": item.item_id,
                "slotStatus": "IN_CONSENSUS",
                "currentRound": result.get("current_round"),
                "reason": "Voting window expired with NO votes; reconciliation required",
            },
        )
    elif outcome_status in ("CONFIRMED", "BRANCHED"):
        slot_status_out = outcome_status.lower()
    else:
        slot_status_out = result.get("slot_status") or (
            consensus.slot_status if consensus else "draft"
        )

    return {
        "proposal_id": req.prp_id,
        "item_id": item.item_id,
        "status": outcome_status,
        "closes_at": closes_at_iso,
        "closesAt": closes_at_iso,
        "expired": expired,
        "auto_confirmed": auto_confirmed,
        "slot_status": slot_status_out,
        "current_round": result.get("current_round"),
        "itinerary_version": result.get("itinerary_version"),
    }


async def _propose_from_chat_message(
    msg_id: str,
    req: Optional[ChatProposeRequest],
    request: Request,
    current_user: User,
    db: Session,
    consensus_service: Any,
):
    """Shared handler for POST /api/chat/{msg_id}/propose and POST /api/messages/{msg_id}/propose."""
    msg = db.query(TripChatMessage).filter(TripChatMessage.message_id == msg_id).first()
    if not msg:
        return problem_detail_response(
            error_type="chat-message-not-found",
            title="Not Found",
            status=404,
            detail=f"Chat message '{msg_id}' not found.",
            instance=request.url.path,
            code="ERR_CHAT_MESSAGE_NOT_FOUND",
        )

    verify_trip_member(db, msg.trip_id, current_user.user_id)

    if msg.proposal_ref_id:
        proposal = db.query(Proposal).filter(Proposal.proposal_id == msg.proposal_ref_id).first()
        if not proposal:
            return problem_detail_response(
                error_type="proposal-not-found",
                title="Not Found",
                status=404,
                detail=f"Referenced proposal '{msg.proposal_ref_id}' not found.",
                instance=request.url.path,
                code="ERR_PROPOSAL_NOT_FOUND",
            )
        itinerary = db.query(Itinerary).filter(Itinerary.itinerary_id == proposal.itinerary_id).first()
        if not itinerary or itinerary.trip_id != msg.trip_id:
            return problem_detail_response(
                error_type="proposal-scope-mismatch",
                title="Conflict",
                status=409,
                detail="Referenced proposal does not belong to the chat message's trip.",
                instance=request.url.path,
                code="ERR_PROPOSAL_SCOPE_MISMATCH",
            )
        item_id = proposal.target_item_id
        if not item_id:
            return problem_detail_response(
                error_type="proposal-missing-target",
                title="Bad Request",
                status=400,
                detail=f"Referenced proposal '{proposal.proposal_id}' has no target slot item.",
                instance=request.url.path,
                code="ERR_PROPOSAL_MISSING_TARGET_ITEM",
            )
        if req is not None and req.item_id and req.item_id.strip() != item_id:
            return problem_detail_response(
                error_type="chat-propose-item-conflict",
                title="Conflict",
                status=409,
                detail="Supplied itemId conflicts with referenced proposal's target slot.",
                instance=request.url.path,
                code="ERR_CHAT_PROPOSE_ITEM_CONFLICT",
            )
        expected_version = (
            req.expected_version
            if (req is not None and req.expected_version is not None)
            else itinerary.version
        )
        proposed_item_data: Dict[str, Any] = {
            "proposal_id": proposal.proposal_id,
            "title": proposal.title,
        }
    else:
        if req is None or not (req.item_id and req.item_id.strip()):
            return problem_detail_response(
                error_type="chat-propose-target-required",
                title="Validation Error",
                status=400,
                detail="Chat message has no proposalRefId; itemId is required to propose a slot change.",
                instance=request.url.path,
                code="ERR_CHAT_PROPOSE_TARGET_REQUIRED",
            )
        item_id = req.item_id.strip()
        item, itinerary, trip = _get_item_and_trip(db, item_id)
        if trip.trip_id != msg.trip_id:
            return problem_detail_response(
                error_type="proposal-scope-mismatch",
                title="Conflict",
                status=409,
                detail="Target slot does not belong to the chat message's trip.",
                instance=request.url.path,
                code="ERR_PROPOSAL_SCOPE_MISMATCH",
            )
        expected_version = (
            req.expected_version if req.expected_version is not None else itinerary.version
        )
        raw_content = (msg.content or "").strip()
        title_val = (req.title or raw_content)[:120].strip()
        if len(title_val) < 3:
            return problem_detail_response(
                error_type="validation-error",
                title="Validation Error",
                status=400,
                detail="Proposal title must be at least 3 characters.",
                instance=request.url.path,
                code="ERR_VALIDATION",
            )
        rationale_val = req.rationale or (
            raw_content if len(raw_content) >= 10 else "Proposed from trip chat discussion."
        )
        proposed_item_data = {
            "title": title_val,
            "rationale": rationale_val[:500],
            "cost_delta": req.cost_delta or "0.00",
            "currency": req.currency or getattr(item, "currency", None) or "USD",
            "entity_type": req.entity_type or getattr(item, "entity_type", None) or "poi",
            "entity_id": req.entity_id,
        }

    result = consensus_service.process_chat_unanimous_override(
        db=db,
        item_id=item_id,
        proposed_item_data=proposed_item_data,
        agreeing_user_ids=None,
        expected_version=expected_version,
        actor_user_id=current_user.user_id,
    )

    outcome_status = result.get("status")
    resolved_slot_id = result.get("slot_id", item_id)
    resolved_proposal_id = result.get("proposal_id")

    if outcome_status == "CONFIRMED":
        try:
            await ws_manager.broadcast_event(
                msg.trip_id,
                "slotStatusChanged",
                {
                    "itmId": resolved_slot_id,
                    "slotStatus": "CONFIRMED",
                    "acceptedProposalId": resolved_proposal_id,
                    "itineraryVersion": result.get("itinerary_version"),
                },
            )
        except Exception as exc:
            logger.warning(
                "Failed to broadcast slotStatusChanged for trip '%s' slot '%s': %s",
                msg.trip_id,
                resolved_slot_id,
                type(exc).__name__,
            )
    elif outcome_status == "QUEUED_AS_PROPOSAL":
        proposal_evt: Dict[str, Any] = {
            "prpId": resolved_proposal_id,
            "itnId": resolved_slot_id,
            "proposedByUserId": current_user.user_id,
            "title": result.get("title") or proposed_item_data.get("title"),
            "status": "open",
        }
        rationale_val = result.get("rationale") if "rationale" in result else proposed_item_data.get("rationale")
        if rationale_val is not None:
            proposal_evt["rationale"] = rationale_val
        cost_val = result.get("cost_delta") if "cost_delta" in result else proposed_item_data.get("cost_delta")
        if cost_val is not None:
            proposal_evt["costDelta"] = str(cost_val)
        currency_val = result.get("currency") if "currency" in result else proposed_item_data.get("currency")
        if currency_val is not None:
            proposal_evt["currency"] = currency_val
        try:
            await ws_manager.broadcast_event(
                msg.trip_id,
                "proposalCreated",
                {
                    "itmId": resolved_slot_id,
                    "proposal": proposal_evt,
                },
            )
        except Exception as exc:
            logger.warning(
                "Failed to broadcast proposalCreated for trip '%s' proposal '%s': %s",
                msg.trip_id,
                resolved_proposal_id,
                type(exc).__name__,
            )

    response: Dict[str, Any] = {
        "status": outcome_status,
        "slot_id": resolved_slot_id,
        "slotId": resolved_slot_id,
        "proposal_id": resolved_proposal_id,
        "proposalId": resolved_proposal_id,
    }
    if "itinerary_version" in result:
        response["itinerary_version"] = result["itinerary_version"]
        response["itineraryVersion"] = result["itinerary_version"]
    if "confirmed_by" in result:
        response["confirmed_by"] = result["confirmed_by"]
    if "mode" in result:
        response["mode"] = result["mode"]
    if "idempotent" in result:
        response["idempotent"] = result["idempotent"]
    return response


@router.post("/chat/{msg_id}/propose")
async def propose_from_chat(
    msg_id: str,
    request: Request,
    req: Optional[ChatProposeRequest] = Body(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    consensus_service: Any = Depends(get_consensus_service),
):
    """Canonical chat-to-proposal endpoint (docs/PANCHAMI.md §9.8.C)."""
    return await _propose_from_chat_message(
        msg_id=msg_id,
        req=req,
        request=request,
        current_user=current_user,
        db=db,
        consensus_service=consensus_service,
    )


@router.post("/messages/{msg_id}/propose")
async def propose_from_message_alias(
    msg_id: str,
    request: Request,
    req: Optional[ChatProposeRequest] = Body(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    consensus_service: Any = Depends(get_consensus_service),
):
    """Frontend-compatible alias for chat-to-proposal (origin/niki-ui api.ts)."""
    return await _propose_from_chat_message(
        msg_id=msg_id,
        req=req,
        request=request,
        current_user=current_user,
        db=db,
        consensus_service=consensus_service,
    )


# --- Branch Listing, Confirmation & Modification (Phase 5B) ---


def _serialize_branch(db: Session, branch: Branch) -> Dict[str, Any]:
    """Serialize Branch ORM row into the camelCase contract expected by niki-ui."""
    members = (
        db.query(BranchMember)
        .filter(BranchMember.branch_id == branch.branch_id)
        .order_by(BranchMember.created_at.asc(), BranchMember.member_id.asc())
        .all()
    )
    member_dtos = []
    for m in members:
        usr = db.query(User).filter(User.user_id == m.user_id).first()
        member_dtos.append(
            {
                "bmcId": m.member_id,
                "brcId": m.branch_id,
                "usrId": m.user_id,
                "displayName": usr.display_name if usr and getattr(usr, "display_name", None) else m.user_id,
                "confirmed": bool(m.confirmed),
            }
        )
    cost_str = (
        f"{Decimal(str(branch.cost_delta)):.2f}"
        if branch.cost_delta is not None
        else "0.00"
    )
    return {
        "brcId": branch.branch_id,
        "itmId": branch.item_id,
        "parentBranchId": branch.parent_branch_id,
        "title": branch.title,
        "rationale": branch.rationale or "",
        "entityType": branch.entity_type,
        "entityId": branch.entity_id,
        "costDelta": cost_str,
        "currency": branch.currency or "USD",
        "status": branch.status,
        "members": member_dtos,
    }


def _list_branches_for_item(itm_id: str, current_user: User, db: Session) -> List[Dict[str, Any]]:
    """Authorize trip membership and return deterministically ordered branches for a slot."""
    item, itinerary, trip = _get_item_and_trip(db, itm_id)
    verify_trip_member(db, trip.trip_id, current_user.user_id)
    branches = (
        db.query(Branch)
        .filter(Branch.item_id == itm_id)
        .order_by(Branch.created_at.asc(), Branch.branch_id.asc())
        .all()
    )
    return [_serialize_branch(db, b) for b in branches]


@router.get("/branches/{itm_id}")
async def get_branches_for_slot(
    itm_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Canonical branch listing endpoint (docs/PANCHAMI.md §9.7)."""
    return _list_branches_for_item(itm_id, current_user, db)


@router.get("/items/{itm_id}/branches")
async def get_branches_for_item_alias(
    itm_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Frontend-compatible alias for branch listing (origin/niki-ui api.ts)."""
    return _list_branches_for_item(itm_id, current_user, db)


@router.post("/branches/{brc_id}/confirm")
async def confirm_branch(
    brc_id: str,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Confirm branch membership choice; finalize branch and slot when all required confirmations complete."""
    branch_meta = db.query(Branch).filter(Branch.branch_id == brc_id).first()
    if not branch_meta:
        return problem_detail_response(
            error_type="branch-not-found",
            title="Not Found",
            status=404,
            detail=f"Branch '{brc_id}' not found.",
            instance=request.url.path,
            code="ERR_BRANCH_NOT_FOUND",
        )

    item, itinerary, trip = _get_item_and_trip(db, branch_meta.item_id)
    verify_trip_member(db, trip.trip_id, current_user.user_id)

    # Consistent lock order: SlotConsensus first, then target Branch, then BranchMembers
    consensus = (
        db.query(SlotConsensus)
        .filter(SlotConsensus.item_id == branch_meta.item_id)
        .with_for_update()
        .first()
    )
    branch = db.query(Branch).filter(Branch.branch_id == brc_id).with_for_update().first()
    if not branch:
        return problem_detail_response(
            error_type="branch-not-found",
            title="Not Found",
            status=404,
            detail=f"Branch '{brc_id}' not found.",
            instance=request.url.path,
            code="ERR_BRANCH_NOT_FOUND",
        )

    member = (
        db.query(BranchMember)
        .filter(
            BranchMember.branch_id == brc_id,
            BranchMember.user_id == current_user.user_id,
        )
        .with_for_update()
        .first()
    )
    if not member:
        return problem_detail_response(
            error_type="branch-member-required",
            title="Forbidden",
            status=403,
            detail=f"User '{current_user.user_id}' is not a member of branch '{brc_id}'.",
            instance=request.url.path,
            code="ERR_BRANCH_MEMBER_REQUIRED",
        )

    if branch.status == "FINALIZED":
        if member.confirmed:
            return {
                "brcId": brc_id,
                "branchId": brc_id,
                "itmId": branch.item_id,
                "status": branch.status,
                "confirmed": True,
                "alreadyConfirmed": True,
                "branchFinalized": False,
                "slotConfirmed": False,
                "slotStatus": consensus.slot_status if consensus else None,
            }
        return problem_detail_response(
            error_type="invalid-state-transition",
            title="Conflict",
            status=409,
            detail=f"Branch '{brc_id}' is already finalized.",
            instance=request.url.path,
            code="ERR_INVALID_STATE_TRANSITION",
        )

    if branch.status not in ("OPEN", "active"):
        return problem_detail_response(
            error_type="invalid-state-transition",
            title="Conflict",
            status=409,
            detail=f"Branch '{brc_id}' is in ineligible status '{branch.status}'.",
            instance=request.url.path,
            code="ERR_INVALID_STATE_TRANSITION",
        )

    if member.confirmed:
        return {
            "brcId": brc_id,
            "branchId": brc_id,
            "itmId": branch.item_id,
            "status": branch.status,
            "confirmed": True,
            "alreadyConfirmed": True,
            "branchFinalized": False,
            "slotConfirmed": False,
            "slotStatus": consensus.slot_status if consensus else None,
        }

    now_utc = datetime.now(timezone.utc)
    member.confirmed = True

    branch_members = (
        db.query(BranchMember)
        .filter(BranchMember.branch_id == brc_id)
        .with_for_update()
        .all()
    )
    branch_finalized_now = False
    slot_confirmed_now = False

    if branch_members and all(bool(m.confirmed) for m in branch_members):
        branch.status = "FINALIZED"
        branch.updated_at = now_utc
        branch_finalized_now = True

        top_level_branches = (
            db.query(Branch)
            .filter(
                Branch.item_id == branch.item_id,
                Branch.parent_branch_id.is_(None),
            )
            .with_for_update()
            .all()
        )
        if top_level_branches and all(b.status == "FINALIZED" for b in top_level_branches):
            if consensus is not None and consensus.slot_status != "CONFIRMED":
                consensus.slot_status = "CONFIRMED"
                consensus.updated_at = now_utc
                slot_confirmed_now = True

    db.commit()

    if branch_finalized_now:
        try:
            await ws_manager.broadcast_event(
                trip.trip_id,
                "branchConfirmed",
                {
                    "brcId": brc_id,
                    "itmId": branch.item_id,
                    "usrId": current_user.user_id,
                    "status": "FINALIZED",
                },
            )
        except Exception as exc:
            logger.warning(
                "Failed to broadcast branchConfirmed for trip '%s' branch '%s': %s",
                trip.trip_id,
                brc_id,
                type(exc).__name__,
            )

    if slot_confirmed_now:
        try:
            await ws_manager.broadcast_event(
                trip.trip_id,
                "slotStatusChanged",
                {
                    "itmId": branch.item_id,
                    "slotStatus": "CONFIRMED",
                },
            )
        except Exception as exc:
            logger.warning(
                "Failed to broadcast slotStatusChanged for trip '%s' slot '%s': %s",
                trip.trip_id,
                branch.item_id,
                type(exc).__name__,
            )

    return {
        "brcId": brc_id,
        "branchId": brc_id,
        "itmId": branch.item_id,
        "status": branch.status,
        "confirmed": True,
        "alreadyConfirmed": False,
        "branchFinalized": branch_finalized_now,
        "slotConfirmed": slot_confirmed_now,
        "slotStatus": consensus.slot_status if consensus else None,
    }


@router.post("/branches/{brc_id}/modify")
async def modify_branch(
    brc_id: str,
    req: BranchModifyRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Record a branch modification note in RevisionHistory for an authorized branch member."""
    branch = db.query(Branch).filter(Branch.branch_id == brc_id).first()
    if not branch:
        return problem_detail_response(
            error_type="branch-not-found",
            title="Not Found",
            status=404,
            detail=f"Branch '{brc_id}' not found.",
            instance=request.url.path,
            code="ERR_BRANCH_NOT_FOUND",
        )

    item, itinerary, trip = _get_item_and_trip(db, branch.item_id)
    verify_trip_member(db, trip.trip_id, current_user.user_id)

    member = (
        db.query(BranchMember)
        .filter(
            BranchMember.branch_id == brc_id,
            BranchMember.user_id == current_user.user_id,
        )
        .first()
    )
    if not member:
        return problem_detail_response(
            error_type="branch-member-required",
            title="Forbidden",
            status=403,
            detail=f"User '{current_user.user_id}' is not a member of branch '{brc_id}'.",
            instance=request.url.path,
            code="ERR_BRANCH_MEMBER_REQUIRED",
        )

    if branch.status == "FINALIZED":
        return problem_detail_response(
            error_type="invalid-state-transition",
            title="Conflict",
            status=409,
            detail=f"Branch '{brc_id}' is already finalized and cannot be modified.",
            instance=request.url.path,
            code="ERR_INVALID_STATE_TRANSITION",
        )

    now_utc = datetime.now(timezone.utc)
    rev_id = generate_id("rev")
    db.add(
        RevisionHistory(
            revision_id=rev_id,
            item_id=branch.item_id,
            version_number=itinerary.version,
            snapshot_data={
                "snapshot_type": "BRANCH_MODIFICATION_NOTE",
                "event": "BRANCH_MODIFICATION_REQUESTED",
                "branch_id": brc_id,
                "item_id": branch.item_id,
                "requested_by": current_user.user_id,
                "comment": req.comment,
            },
            created_by=current_user.user_id,
            created_at=now_utc,
        )
    )
    db.commit()

    return {
        "status": "MODIFICATION_RECORDED",
        "brcId": brc_id,
        "branchId": brc_id,
        "itmId": branch.item_id,
        "revisionId": rev_id,
        "comment": req.comment,
    }

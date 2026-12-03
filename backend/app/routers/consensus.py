from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Union
import re
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..database import get_db
from ..models.provided import Trip, TripMember, Itinerary, ItineraryItem, Proposal, Vote, User
from ..models.additive import SlotConsensus, Branch, BranchMember, RevisionHistory
from ..services.clerk_auth import get_current_user
from ..websocket_manager import ws_manager


router = APIRouter(prefix="/api", tags=["consensus & proposals"])


def generate_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


# --- Schemas ---

class CreateProposalRequest(BaseModel):
    itm_id: str = Field(..., description="Target itinerary item ID")
    proposed_by_user_id: Optional[str] = Field(default=None, description="User ID proposing the change")
    title: str = Field(..., min_length=1)
    rationale: Optional[str] = Field(default="")
    cost_delta: Optional[float] = Field(default=0.0)
    currency: Optional[str] = Field(default="INR")


class CastVoteRequest(BaseModel):
    prp_id: str = Field(..., description="Proposal ID")
    user_id: str = Field(..., description="User casting vote")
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
    user_id: str


class ModeAAcceptRequest(BaseModel):
    itm_id: str
    user_id: str
    proposal_id: Optional[str] = None


class ModeAForceBranchRequest(BaseModel):
    itm_id: str
    user_id: str


class ModeAExtendRequest(BaseModel):
    itm_id: str
    user_id: str
    extend_minutes: Optional[int] = 10


class ModeADirectConfirmRequest(BaseModel):
    itm_id: str
    user_id: str
    proposal_id: str


class ReconcileRequest(BaseModel):
    prp_id: Optional[str] = None
    itm_id: Optional[str] = None
    user_id: Optional[str] = None


class AcceptProposalRequest(BaseModel):
    itm_id: str
    proposal_id: str
    user_id: Optional[str] = None


class CheckTimerRequest(BaseModel):
    prp_id: str
    advance_minutes: Optional[float] = 0.0


# --- Helpers ---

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
    trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found")
    if trip.owner_user_id == user_id:
        return True
    member = db.query(TripMember).filter(
        TripMember.trip_id == trip_id,
        TripMember.user_id == user_id,
        TripMember.status.in_(["active", "accepted"])
    ).first()
    if not member:
        raise HTTPException(status_code=403, detail=f"User '{user_id}' is not an authorized member of trip '{trip_id}'")
    return True


def _verify_owner(trip: Trip, user_id: str):
    if trip.owner_user_id != user_id:
        raise HTTPException(status_code=403, detail="Action gated to trip owner/admin only")


def _ensure_initial_snapshot(db: Session, item: ItineraryItem, created_by: str = "system") -> Dict[str, Any]:
    """Saves the baseline initial plan in RevisionHistory (version_number=0) before any confirmed override."""
    existing = db.query(RevisionHistory).filter(
        RevisionHistory.item_id == item.item_id,
        RevisionHistory.version_number == 0,
    ).first()
    if existing and isinstance(existing.snapshot_data, dict):
        return existing.snapshot_data

    snapshot = {
        "title": item.title,
        "description": item.explanation or "",
        "cost": f"{float(item.cost or 0):.2f}",
        "currency": item.currency or "INR",
    }
    db.add(RevisionHistory(
        revision_id=generate_id("rev"),
        item_id=item.item_id,
        version_number=0,
        snapshot_data=snapshot,
        created_by=created_by,
    ))
    return snapshot


def _get_initial_snapshot(db: Session, item: ItineraryItem) -> Dict[str, Any]:
    existing = db.query(RevisionHistory).filter(
        RevisionHistory.item_id == item.item_id,
        RevisionHistory.version_number == 0,
    ).first()
    if existing and isinstance(existing.snapshot_data, dict):
        return existing.snapshot_data
    return {
        "title": item.title,
        "description": item.explanation or "",
        "cost": f"{float(item.cost or 0):.2f}",
        "currency": item.currency or "INR",
    }


def _as_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _is_proposal_frozen(proposal: Proposal, now: Optional[datetime] = None) -> bool:
    if proposal.status in ("expired", "closed", "frozen"):
        return True
    closes_utc = _as_utc(proposal.closes_at)
    if closes_utc is None:
        return False
    ref = now or datetime.now(timezone.utc)
    return ref >= closes_utc


# --- Endpoints ---

@router.post("/proposals")
async def create_proposal(
    req: CreateProposalRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Submits an activity proposal for a slot and immediately starts the 10-minute voting window."""
    item, itinerary, trip = _get_item_and_trip(db, req.itm_id)
    proposer_id = req.proposed_by_user_id or current_user.user_id
    _verify_member(db, trip.trip_id, proposer_id)

    # Save initial snapshot when first proposal arrives so baseline is never lost
    _ensure_initial_snapshot(db, item, proposer_id)

    now = datetime.now(timezone.utc)
    closes_at = now + timedelta(minutes=10)
    prp_id = generate_id("prp")
    proposal = Proposal(
        proposal_id=prp_id,
        itinerary_id=itinerary.itinerary_id,
        proposed_by_user_id=proposer_id,
        action="replace",
        target_item_id=req.itm_id,
        title=req.title,
        rationale=req.rationale or "",
        cost_delta=Decimal(str(req.cost_delta or 0.0)),
        currency=req.currency or "INR",
        status="open",
        closes_at=closes_at,
        created_at=now,
        updated_at=now,
    )
    db.add(proposal)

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
        consensus.slot_status = "in_consensus"
        consensus.current_round = (consensus.current_round or 0) + 1
        consensus.updated_at = datetime.now(timezone.utc)

    db.commit()
    db.refresh(proposal)

    # Broadcast to trip room
    await ws_manager.broadcast_to_trip(trip.trip_id, {
        "type": "proposalCreated",
        "trip_id": trip.trip_id,
        "itm_id": req.itm_id,
        "proposal": {
            "proposal_id": proposal.proposal_id,
            "title": proposal.title,
            "rationale": proposal.rationale,
            "cost_delta": float(proposal.cost_delta) if proposal.cost_delta is not None else 0.0,
            "currency": proposal.currency,
            "status": proposal.status,
            "proposed_by_user_id": proposal.proposed_by_user_id,
        }
    })

    return {
        "prpId": proposal.proposal_id,
        "status": proposal.status,
        "closesAt": _as_utc(proposal.closes_at).isoformat() if proposal.closes_at else None,
        "message": "Proposal created. 10-minute voting window started.",
        "proposal": {
            "proposal_id": proposal.proposal_id,
            "itm_id": proposal.target_item_id,
            "title": proposal.title,
            "rationale": proposal.rationale,
            "cost_delta": float(proposal.cost_delta) if proposal.cost_delta is not None else 0.0,
            "currency": proposal.currency,
            "status": proposal.status,
            "closes_at": _as_utc(proposal.closes_at).isoformat() if proposal.closes_at else None,
            "proposed_by_user_id": proposal.proposed_by_user_id,
            "created_at": _as_utc(proposal.created_at).isoformat() if proposal.created_at else None,
        }
    }


@router.get("/trips/{trip_id}/proposals")
def get_trip_proposals(trip_id: str, db: Session = Depends(get_db)):
    """Returns all proposals and votes grouped across the trip's active itinerary slots, freezing any expired open proposals."""
    trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found")

    itinerary = db.query(Itinerary).filter(
        Itinerary.trip_id == trip_id,
        Itinerary.is_active == True
    ).first()
    if not itinerary:
        return []

    items = db.query(ItineraryItem).filter(
        ItineraryItem.itinerary_id == itinerary.itinerary_id
    ).all()
    items_by_id = {it.item_id: it for it in items}
    if not items_by_id:
        return []

    proposals = db.query(Proposal).filter(
        Proposal.target_item_id.in_(list(items_by_id.keys()))
    ).order_by(Proposal.created_at.asc()).all()

    now = datetime.now(timezone.utc)
    expired_changed = False
    for p in proposals:
        if p.status == "open" and _is_proposal_frozen(p, now):
            p.status = "expired"
            p.updated_at = now
            expired_changed = True
    if expired_changed:
        db.commit()

    results = []
    for p in proposals:
        slot = items_by_id.get(p.target_item_id)
        votes = db.query(Vote).filter(Vote.proposal_id == p.proposal_id).all()
        proposer = db.query(User).filter(User.user_id == p.proposed_by_user_id).first()
        yes_count = sum(1 for v in votes if v.value == "yes")
        no_count = sum(1 for v in votes if v.value == "no")
        closes_utc = _as_utc(p.closes_at)
        is_frozen = _is_proposal_frozen(p, now)
        results.append({
            "prpId": p.proposal_id,
            "itmId": p.target_item_id,
            "dayIndex": slot.day_index if slot else 1,
            "slotTitle": slot.title if slot else "",
            "title": p.title,
            "rationale": p.rationale or "",
            "action": p.action or "replace",
            "isAiSuggestion": (p.action == "ai_suggestion"),
            "costDelta": float(p.cost_delta) if p.cost_delta is not None else 0.0,
            "currency": p.currency or "INR",
            "status": p.status or "open",
            "isFrozen": is_frozen,
            "proposedByUserId": p.proposed_by_user_id,
            "proposedByName": "AI Concierge" if p.action == "ai_suggestion" else (proposer.display_name if proposer else "Member"),
            "closesAt": closes_utc.isoformat() if closes_utc else None,
            "yesVotes": yes_count,
            "noVotes": no_count,
            "votes": [
                {"userId": v.user_id, "value": v.value, "comment": v.comment}
                for v in votes
            ],
            "createdAt": _as_utc(p.created_at).isoformat() if p.created_at else None,
        })
    return results


@router.get("/slots/{itm_id}/active-proposal")
def get_active_proposal_for_slot(itm_id: str, db: Session = Depends(get_db)):
    """Returns the current active proposal open for voting on an itinerary slot."""
    item, itinerary, trip = _get_item_and_trip(db, itm_id)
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
def get_slot_history(itm_id: str, db: Session = Depends(get_db)):
    """Returns full chronological proposal and voting history for an itinerary slot."""
    item, itinerary, trip = _get_item_and_trip(db, itm_id)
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
async def cast_vote(req: Union[CastVoteRequest, List[CastVoteRequest]], db: Session = Depends(get_db)):
    """
    Casts one or more votes on a proposal.
    - Pass single vote or list.
    - If all members vote YES: confirms immediately (fast-path)!
    - In Mode NA: First NO starts 10-minute timer.
    - In Mode A: NO votes do NOT start a timer; admin retains final say.
    """
    votes_in = [req] if isinstance(req, CastVoteRequest) else req
    if not votes_in:
        raise HTTPException(status_code=400, detail="Empty vote list")

    first_req = votes_in[0]
    proposal = db.query(Proposal).filter(Proposal.proposal_id == first_req.prp_id).first()
    if not proposal:
        raise HTTPException(status_code=404, detail=f"Proposal '{first_req.prp_id}' not found")
    item, itinerary, trip = _get_item_and_trip(db, proposal.target_item_id)

    # Get total trip member count (active/accepted members + owner)
    accepted_members = db.query(TripMember).filter(
        TripMember.trip_id == trip.trip_id,
        TripMember.status.in_(["active", "accepted"])
    ).all()
    member_ids = set([m.user_id for m in accepted_members] + [trip.owner_user_id])
    total_members_count = max(len(member_ids), trip.party_size or 1, 1)

    consensus = db.query(SlotConsensus).filter(SlotConsensus.item_id == item.item_id).first()
    if not consensus:
        consensus = SlotConsensus(
            consensus_id=generate_id("cns"),
            item_id=item.item_id,
            slot_status="in_consensus",
            current_round=1,
            consensus_cycle=1,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
        db.add(consensus)

    now = datetime.now(timezone.utc)
    if _is_proposal_frozen(proposal, now):
        if proposal.status == "open":
            proposal.status = "expired"
            proposal.updated_at = now
            db.commit()
        raise HTTPException(
            status_code=400,
            detail="Voting window (10 minutes) has ended — voting is now frozen for this proposal.",
        )
    if proposal.status == "accepted":
        raise HTTPException(status_code=400, detail="This proposal is already confirmed into the plan.")

    for v_in in votes_in:
        _verify_member(db, trip.trip_id, v_in.user_id)
        val_clean = v_in.value.lower().strip()
        comment_clean = v_in.comment.strip() if v_in.comment else ""
        if val_clean == "no" and not comment_clean:
            raise HTTPException(
                status_code=400,
                detail="Please enter a reason when voting No so AI Concierge can rethink the plan.",
            )
        # Check single active vote (retraction / update)
        existing_vote = db.query(Vote).filter(
            Vote.proposal_id == proposal.proposal_id,
            Vote.user_id == v_in.user_id
        ).first()
        if existing_vote:
            existing_vote.value = val_clean
            existing_vote.comment = comment_clean or None
            existing_vote.updated_at = now
        else:
            vote = Vote(
                vote_id=generate_id("vot"),
                proposal_id=proposal.proposal_id,
                user_id=v_in.user_id,
                value=val_clean,
                weight=Decimal("1.0"),
                comment=comment_clean or None,
                cast_at=now,
                updated_at=now,
            )
            db.add(vote)

    db.commit()

    # Re-evaluate all votes on proposal
    all_votes = db.query(Vote).filter(Vote.proposal_id == proposal.proposal_id).all()
    yes_votes = [v for v in all_votes if v.value == "yes"]
    no_votes = [v for v in all_votes if v.value == "no"]

    unanimous_confirmed = False
    is_mode_a = (trip.mode or "").strip().lower() in ["mode a", "mode_a", "admin"]

    # 1. Fast-path Unanimous YES: all trip members voted YES
    if len(yes_votes) >= total_members_count and len(no_votes) == 0:
        _ensure_initial_snapshot(db, item, votes_in[0].user_id)
        unanimous_confirmed = True
        proposal.status = "accepted"
        consensus.slot_status = "confirmed"
        item.title = proposal.title
        if proposal.rationale:
            item.explanation = proposal.rationale
        if proposal.cost_delta is not None and proposal.cost_delta > Decimal("0"):
            item.cost = proposal.cost_delta
        item.status = "confirmed"

    # 2. If NO vote exists: block/revert acceptance, start timer if needed, and keep slot in consensus for AI rethink
    elif len(no_votes) > 0:
        if proposal.status == "accepted":
            proposal.status = "open"
        if item.status == "confirmed" and item.title == proposal.title:
            initial = _get_initial_snapshot(db, item)
            item.title = initial.get("title") or item.title
            item.explanation = initial.get("description") or item.explanation
            item.cost = Decimal(str(initial.get("cost") or item.cost or "0.00"))
            item.status = "proposed"
        if not is_mode_a:
            if consensus.first_no_at is None:
                consensus.first_no_at = now
            if proposal.closes_at is None:
                proposal.closes_at = now + timedelta(minutes=10)
        consensus.slot_status = "in_consensus"

    consensus.updated_at = now
    proposal.updated_at = now
    db.commit()

    # Broadcast voteCast and status changed
    await ws_manager.broadcast_to_trip(trip.trip_id, {
        "type": "voteCast",
        "trip_id": trip.trip_id,
        "itm_id": item.item_id,
        "proposal_id": proposal.proposal_id,
        "total_votes": len(all_votes),
        "yes_count": len(yes_votes),
        "no_count": len(no_votes),
        "unanimous_confirmed": unanimous_confirmed,
        "slot_status": consensus.slot_status,
    })

    if unanimous_confirmed:
        await ws_manager.broadcast_to_trip(trip.trip_id, {
            "type": "slotStatusChanged",
            "trip_id": trip.trip_id,
            "itm_id": item.item_id,
            "slot_status": "confirmed",
            "accepted_proposal_id": proposal.proposal_id,
            "title": item.title,
        })

    closes_utc = _as_utc(proposal.closes_at)
    return {
        "status": "success",
        "proposal_id": proposal.proposal_id,
        "unanimous_fast_path": unanimous_confirmed,
        "yes_count": len(yes_votes),
        "no_count": len(no_votes),
        "total_members": total_members_count,
        "slot_status": consensus.slot_status,
        "closes_at": closes_utc.isoformat() if closes_utc else None,
    }


@router.post("/votes/batch")
async def cast_votes_batch(req: BatchVoteRequest, db: Session = Depends(get_db)):
    """Batch multi-member voting for simulated or simultaneous member actions."""
    votes_list = [CastVoteRequest(prp_id=req.prp_id, user_id=v.user_id, value=v.value, comment=v.comment) for v in req.votes]
    return await cast_vote(votes_list, db)


# --- Mode A Admin Controls ---

@router.post("/consensus/mode-a/invoke")
async def mode_a_invoke_ai(req: ModeAInvokeRequest, db: Session = Depends(get_db)):
    """Admin explicitly triggers AI reconciliation advice for a slot in Mode A. Gated to owner."""
    item, itinerary, trip = _get_item_and_trip(db, req.itm_id)
    _verify_owner(trip, req.user_id)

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

    await ws_manager.broadcast_to_trip(trip.trip_id, {
        "type": "aiRecommendationReady",
        "trip_id": trip.trip_id,
        "itm_id": req.itm_id,
        "recommendation": recommendation
    })

    return {
        "status": "advisory_ready",
        "itm_id": req.itm_id,
        "admin_recommendation": recommendation
    }


@router.post("/consensus/mode-a/accept")
async def mode_a_accept(req: ModeAAcceptRequest, db: Session = Depends(get_db)):
    """Admin accepts the recommendation or proposal, locking it into the itinerary (CONFIRMED)."""
    item, itinerary, trip = _get_item_and_trip(db, req.itm_id)
    _verify_owner(trip, req.user_id)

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
            _ensure_initial_snapshot(db, item, req.user_id)
            proposal.status = "accepted"
            item.title = proposal.title
            if proposal.rationale:
                item.explanation = proposal.rationale
            if proposal.cost_delta is not None and proposal.cost_delta > Decimal("0"):
                item.cost = proposal.cost_delta

    consensus.slot_status = "confirmed"
    consensus.updated_at = datetime.now(timezone.utc)
    item.status = "confirmed"
    db.commit()

    await ws_manager.broadcast_to_trip(trip.trip_id, {
        "type": "slotStatusChanged",
        "trip_id": trip.trip_id,
        "itm_id": req.itm_id,
        "slot_status": "confirmed",
        "title": item.title
    })

    return {"status": "confirmed", "itm_id": req.itm_id, "title": item.title}


@router.post("/consensus/mode-a/force-branch")
async def mode_a_force_branch(req: ModeAForceBranchRequest, db: Session = Depends(get_db)):
    """Admin overrides consensus and creates parallel branches for the slot."""
    item, itinerary, trip = _get_item_and_trip(db, req.itm_id)
    _verify_owner(trip, req.user_id)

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

    await ws_manager.broadcast_to_trip(trip.trip_id, {
        "type": "slotStatusChanged",
        "trip_id": trip.trip_id,
        "itm_id": req.itm_id,
        "slot_status": "branched",
        "branches": [
            {"branch_id": branch_a.branch_id, "title": branch_a.title},
            {"branch_id": branch_b.branch_id, "title": branch_b.title},
        ]
    })

    return {
        "status": "branched",
        "itm_id": req.itm_id,
        "branches": [
            {"branch_id": branch_a.branch_id, "title": branch_a.title},
            {"branch_id": branch_b.branch_id, "title": branch_b.title},
        ]
    }


@router.post("/consensus/mode-a/extend")
async def mode_a_extend(req: ModeAExtendRequest, db: Session = Depends(get_db)):
    """Admin extends voting round without auto-branching."""
    item, itinerary, trip = _get_item_and_trip(db, req.itm_id)
    _verify_owner(trip, req.user_id)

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

    await ws_manager.broadcast_to_trip(trip.trip_id, {
        "type": "slotStatusChanged",
        "trip_id": trip.trip_id,
        "itm_id": req.itm_id,
        "slot_status": consensus.slot_status,
        "current_round": consensus.current_round,
    })

    return {"status": "extended", "itm_id": req.itm_id, "current_round": consensus.current_round}


@router.post("/consensus/mode-a/direct-confirm")
async def mode_a_direct_confirm(req: ModeADirectConfirmRequest, db: Session = Depends(get_db)):
    """Admin directly confirms any open proposal into the itinerary slot without waiting."""
    item, itinerary, trip = _get_item_and_trip(db, req.itm_id)
    _verify_owner(trip, req.user_id)

    proposal = db.query(Proposal).filter(Proposal.proposal_id == req.proposal_id).first()
    if not proposal:
        raise HTTPException(status_code=404, detail=f"Proposal '{req.proposal_id}' not found")

    _ensure_initial_snapshot(db, item, req.user_id)
    proposal.status = "accepted"
    item.title = proposal.title
    if proposal.rationale:
        item.explanation = proposal.rationale
    if proposal.cost_delta is not None and proposal.cost_delta > Decimal("0"):
        item.cost = proposal.cost_delta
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

    await ws_manager.broadcast_to_trip(trip.trip_id, {
        "type": "slotStatusChanged",
        "trip_id": trip.trip_id,
        "itm_id": req.itm_id,
        "slot_status": "confirmed",
        "title": item.title,
    })

    return {"status": "confirmed", "itm_id": req.itm_id, "title": item.title}


def _normalize_title_key(title: str) -> str:
    """Normalizes a proposal title by stripping round suffixes so duplicates aren't repeated."""
    cleaned = re.sub(r"\s*\(round\s*\d+\)\s*$", "", (title or "").strip().lower())
    return re.sub(r"\s+", " ", cleaned)


def _build_ai_concierge_compromise(
    db: Session,
    item: ItineraryItem,
    trip: Trip,
    round_num: int = 1,
    target_prp_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Synthesizes or rethinks a non-duplicate compromise option & accurate cost from all proposals and No reasons."""
    initial = _get_initial_snapshot(db, item)
    initial_title = initial.get("title") or item.title
    raw_base_cost = initial.get("cost") if initial.get("cost") is not None else item.cost
    base_cost = round(float(raw_base_cost or 0.0), 2)

    all_proposals = db.query(Proposal).filter(
        Proposal.target_item_id == item.item_id,
    ).order_by(Proposal.created_at.asc()).all()

    member_proposals = [p for p in all_proposals if p.action != "ai_suggestion"]
    ai_proposals = [p for p in all_proposals if p.action == "ai_suggestion"]
    used_titles = {_normalize_title_key(p.title) for p in all_proposals if p.title}

    all_votes: List[Vote] = []
    votes_by_prp: Dict[str, List[Vote]] = {}
    member_no_comments: List[str] = []
    ai_no_comments: List[str] = []
    rejected_ai_titles: set[str] = set()

    for p in all_proposals:
        p_votes = db.query(Vote).filter(Vote.proposal_id == p.proposal_id).all()
        votes_by_prp[p.proposal_id] = p_votes
        all_votes.extend(p_votes)
        p_has_no = False
        for v in p_votes:
            if v.value == "no" and v.comment and v.comment.strip():
                p_has_no = True
                if p.action == "ai_suggestion":
                    ai_no_comments.append(v.comment.strip())
                else:
                    member_no_comments.append(v.comment.strip())
            elif v.value == "no":
                p_has_no = True
        if p.action == "ai_suggestion" and p_has_no and p.title:
            rejected_ai_titles.add(_normalize_title_key(p.title))

    all_no_comments = member_no_comments + ai_no_comments
    yes_count = sum(1 for v in all_votes if v.value == "yes")
    no_count = sum(1 for v in all_votes if v.value == "no")

    # Identify the specific objection driving this rethink (prioritizing target_prp_id or newest AI No vote)
    focus_comments: List[str] = []
    if target_prp_id and target_prp_id in votes_by_prp:
        focus_comments = [
            v.comment.strip()
            for v in votes_by_prp[target_prp_id]
            if v.value == "no" and v.comment and v.comment.strip()
        ]
    if not focus_comments and ai_no_comments:
        focus_comments = [ai_no_comments[-1]]
    if not focus_comments and all_no_comments:
        focus_comments = [all_no_comments[-1]]

    latest_reason = focus_comments[-1] if focus_comments else (all_no_comments[-1] if all_no_comments else "")
    latest_l = latest_reason.lower()
    all_reasons_l = " ".join(all_no_comments).lower()

    if member_proposals:
        # Match member proposal explicitly targeted, or referenced by a targeted AI suggestion, else newest member proposal
        target_prop_obj = next((p for p in all_proposals if target_prp_id and p.proposal_id == target_prp_id), None)
        if target_prop_obj and target_prop_obj.action != "ai_suggestion":
            target_member = target_prop_obj
        elif target_prop_obj and target_prop_obj.action == "ai_suggestion":
            ref_title_l = (target_prop_obj.title or "").lower()
            target_member = next(
                (p for p in reversed(member_proposals) if p.title and p.title.lower() in ref_title_l),
                member_proposals[-1],
            )
        else:
            target_member = member_proposals[-1]
        alt_title = target_member.title
        alt_cost = round(float(target_member.cost_delta if target_member.cost_delta is not None else 0.0), 2)
        currency = target_member.currency or initial.get("currency") or item.currency or "INR"
        combined_cost = round(base_cost + alt_cost, 2)

        # Pick cheaper non-zero option if applicable
        if base_cost > 0 and alt_cost > 0:
            if alt_cost <= base_cost:
                cheaper_title, cheaper_cost = alt_title, alt_cost
            else:
                cheaper_title, cheaper_cost = initial_title, base_cost
        else:
            cheaper_title, cheaper_cost = (alt_title, alt_cost) if alt_cost < base_cost else (initial_title, base_cost)

        # Define distinct compromise strategies with accurate slot/combined costs
        if alt_title.strip().lower() == initial_title.strip().lower():
            flexible_split = (
                "flexible_split",
                f"Flexible {alt_title} (Group Compromise)",
                f"Schedule \"{alt_title}\" ({currency} {alt_cost:.2f}) with flexible group pacing.",
                alt_cost if alt_cost > 0 else base_cost,
            )
        else:
            flexible_split = (
                "flexible_split",
                f"{initial_title} / {alt_title} (Flexible Split)",
                (
                    f"Try \"{alt_title}\" ({currency} {alt_cost:.2f}) as a primary stop or keep "
                    f"\"{initial_title}\" ({currency} {base_cost:.2f}) optional for members who prefer it, then regroup."
                ),
                round(max(base_cost, alt_cost), 2),
            )

        unified_together = (
            "unified_together",
            f"Unified Group: {initial_title} + {alt_title} Together",
            (
                f"Rethought for '{latest_reason or 'staying together'}': keep everyone together by visiting both "
                f"'{initial_title}' ({currency} {base_cost:.2f}) and '{alt_title}' ({currency} {alt_cost:.2f}). "
                f"Combined Est. Cost: {currency} {combined_cost:.2f}."
            ),
            combined_cost,
        )

        sequential_together = (
            "sequential_together",
            f"Sequential Together: {initial_title} First, Then {alt_title}",
            (
                f"Rethought for '{latest_reason or 'avoiding overlap'}': instead of doing different activities at the same time, "
                f"keep the whole group together sequentially — start with '{initial_title}' ({currency} {base_cost:.2f}) in the first half, "
                f"then go to '{alt_title}' ({currency} {alt_cost:.2f}) together. Combined Est. Cost: {currency} {combined_cost:.2f}."
            ),
            combined_cost,
        )

        single_alt_focus = (
            "single_alt_focus",
            f"One Slot Focus: {alt_title} Now (Defer {initial_title})",
            (
                f"Rethought for '{latest_reason or 'one activity per slot'}': keep everyone together at ONE activity "
                f"('{alt_title}', {currency} {alt_cost:.2f}) in this slot and move '{initial_title}' ({currency} {base_cost:.2f}) "
                f"to an open slot later so there is zero overlap."
            ),
            alt_cost,
        )

        single_initial_focus = (
            "single_initial_focus",
            f"Group Original Pick: {initial_title} Only (Defer {alt_title})",
            (
                f"Rethought for '{latest_reason or 'simpler schedule'}': keep the whole group on '{initial_title}' "
                f"({currency} {base_cost:.2f}) for this slot and schedule '{alt_title}' ({currency} {alt_cost:.2f}) separately."
            ),
            base_cost,
        )

        budget_pick = (
            "budget_pick",
            f"Budget Group Pick: {cheaper_title} Only",
            (
                f"Rethought for '{latest_reason or 'cost optimization'}': choose the lower-cost shared option '{cheaper_title}' "
                f"({currency} {cheaper_cost:.2f}) instead of combining both ({currency} {combined_cost:.2f}), "
                f"saving {currency} {abs(base_cost - alt_cost):.2f}."
            ),
            cheaper_cost,
        )

        nearby_sync = (
            "nearby_sync",
            f"Time & Location Synced: {alt_title} Near {initial_title}",
            (
                f"Rethought for '{latest_reason or 'time and distance'}': hold '{alt_title}' ({currency} {alt_cost:.2f}) "
                f"within the same area as '{initial_title}' ({currency} {base_cost:.2f}) so nobody travels out of the way."
            ),
            alt_cost if alt_cost > 0 else base_cost,
        )

        # Order strategies specifically by the latest objection (and historical constraints)
        if any(k in latest_l for k in ("same time", "diff", "different", "simultaneous", "at once", "overlap", "both", "rush", "tight", "can't do")):
            ordered_candidates = [
                sequential_together,
                single_alt_focus,
                single_initial_focus,
                budget_pick,
                nearby_sync,
                unified_together,
            ]
        elif any(k in latest_l for k in ("budget", "cost", "expensive", "price", "money", "cheap")):
            ordered_candidates = [
                budget_pick,
                single_alt_focus,
                single_initial_focus,
                sequential_together,
                nearby_sync,
            ]
        elif any(k in latest_l for k in ("together", "split", "group", "all", "everyone", "divide", "separate")):
            ordered_candidates = [
                unified_together,
                sequential_together,
                single_alt_focus,
                single_initial_focus,
                budget_pick,
            ]
        elif any(k in latest_l for k in ("far", "distance", "location", "travel", "late", "early")):
            ordered_candidates = [
                nearby_sync,
                single_alt_focus,
                sequential_together,
                single_initial_focus,
                budget_pick,
            ]
        elif ai_no_comments:
            # Generic rejection of a previous AI suggestion — pick fresh non-split alternatives
            ordered_candidates = [
                sequential_together,
                single_alt_focus,
                single_initial_focus,
                budget_pick,
                nearby_sync,
                unified_together,
            ]
        elif any(k in all_reasons_l for k in ("together", "split", "group", "all")):
            ordered_candidates = [
                unified_together,
                sequential_together,
                single_alt_focus,
                single_initial_focus,
                budget_pick,
            ]
        else:
            ordered_candidates = [
                flexible_split,
                sequential_together,
                single_alt_focus,
                single_initial_focus,
                budget_pick,
                unified_together,
            ]

        chosen = None
        for cand in ordered_candidates:
            if _normalize_title_key(cand[1]) not in used_titles:
                chosen = cand
                break

        if chosen is None:
            # Rotate deterministically if every base strategy was tried across rounds
            fallback_pool = [sequential_together, single_alt_focus, single_initial_focus, budget_pick, nearby_sync]
            base_cand = fallback_pool[(round_num - 1) % len(fallback_pool)]
            chosen = (
                base_cand[0],
                f"{base_cand[1]} (Option {round_num})",
                base_cand[2],
                base_cand[3],
            )

        _, proposed_title, recommendation, cost_val = chosen

        rationales = "; ".join(p.rationale for p in member_proposals if p.rationale)
        what_happened = (
            f"{len(member_proposals)} member proposal(s) and {len(ai_proposals)} AI option(s) evaluated for \"{initial_title}\". "
            f"Votes: {yes_count} Yes, {no_count} No."
        )
        concerns = (
            f"Objections to resolve: {'; '.join(all_no_comments)}"
            if all_no_comments
            else (f"Member rationale noted: {rationales}" if rationales else "Members are balancing convenience, distance, and budget across options.")
        )
    else:
        base_currency = initial.get("currency") or item.currency or "INR"
        candidates = [
            (
                f"Flexible {initial_title}",
                f"Confirm \"{initial_title}\" ({base_currency} {base_cost:.2f}) as planned or adjust timing with your group.",
            ),
            (
                f"Group Check-In: Keep {initial_title}",
                f"Confirmed shared plan for \"{initial_title}\" ({base_currency} {base_cost:.2f}).",
            ),
            (
                f"Alternate Timing: {initial_title}",
                f"Shift \"{initial_title}\" ({base_currency} {base_cost:.2f}) slightly to fit member preferences.",
            ),
        ]
        chosen_pair = next((c for c in candidates if _normalize_title_key(c[0]) not in used_titles), candidates[0])
        proposed_title, recommendation = chosen_pair
        if _normalize_title_key(proposed_title) in used_titles:
            proposed_title = f"Adjusted {initial_title} (Option {round_num})"
        what_happened = f"Slot \"{initial_title}\" currently has no competing member proposals."
        concerns = f"Objections: {'; '.join(all_no_comments)}" if all_no_comments else "No objections recorded yet."
        cost_val = base_cost
        currency = base_currency

    return {
        "proposed_title": proposed_title,
        "rationale": recommendation,
        "whatHappened": what_happened,
        "concernsRemain": concerns,
        "recommendation": recommendation,
        "cost_delta": round(float(cost_val), 2),
        "currency": currency,
    }


@router.post("/consensus/reconcile")
async def consensus_reconcile(
    req: ReconcileRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Unified AI Concierge reconciliation endpoint: analyzes slot/proposals/votes & creates a votable AI suggestion."""
    if req.prp_id:
        proposal = db.query(Proposal).filter(Proposal.proposal_id == req.prp_id).first()
        if not proposal:
            raise HTTPException(status_code=404, detail="Proposal not found")
        target_itm_id = proposal.target_item_id
    elif req.itm_id:
        target_itm_id = req.itm_id
    else:
        raise HTTPException(status_code=400, detail="Provide either prp_id or itm_id")

    item, itinerary, trip = _get_item_and_trip(db, target_itm_id)
    consensus = db.query(SlotConsensus).filter(SlotConsensus.item_id == item.item_id).first()
    if not consensus:
        consensus = SlotConsensus(
            consensus_id=generate_id("cns"),
            item_id=item.item_id,
            slot_status="in_consensus",
            current_round=1,
            consensus_cycle=1,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
        db.add(consensus)
    else:
        consensus.current_round = (consensus.current_round or 1) + 1
        consensus.slot_status = "in_consensus"
        consensus.updated_at = datetime.now(timezone.utc)

    synthesis = _build_ai_concierge_compromise(
        db,
        item,
        trip,
        consensus.current_round or 1,
        target_prp_id=req.prp_id,
    )

    # Persist an AI suggestion proposal so members can vote Yes/No on it with a 10-minute timer
    now = datetime.now(timezone.utc)
    closes_at = now + timedelta(minutes=10)
    ai_prp_id = generate_id("prp")
    ai_proposal = Proposal(
        proposal_id=ai_prp_id,
        itinerary_id=itinerary.itinerary_id,
        proposed_by_user_id=trip.owner_user_id,
        action="ai_suggestion",
        target_item_id=item.item_id,
        title=synthesis["proposed_title"],
        rationale=synthesis["rationale"],
        cost_delta=Decimal(str(synthesis["cost_delta"])),
        currency=synthesis["currency"],
        status="open",
        closes_at=closes_at,
        created_at=now,
        updated_at=now,
    )
    db.add(ai_proposal)
    db.commit()
    db.refresh(ai_proposal)

    compromise = {
        "mode": trip.mode or "Mode NA",
        "round": consensus.current_round,
        "compromise_title": synthesis["proposed_title"],
        "rationale": synthesis["rationale"],
        "whatHappened": synthesis["whatHappened"],
        "concernsRemain": synthesis["concernsRemain"],
        "recommendation": synthesis["recommendation"],
        "status": "in_consensus",
        "closes_at": closes_at.isoformat(),
        "proposal_id": ai_proposal.proposal_id,
    }

    await ws_manager.broadcast_to_trip(trip.trip_id, {
        "type": "aiRecommendationReady",
        "trip_id": trip.trip_id,
        "itm_id": item.item_id,
        "recommendation": compromise
    })

    return compromise


@router.post("/consensus/accept")
async def accept_proposal(
    req: AcceptProposalRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Confirms a proposal into the itinerary slot (owner or consensus lock-in)."""
    item, itinerary, trip = _get_item_and_trip(db, req.itm_id)
    acting_user_id = req.user_id or current_user.user_id
    if (trip.mode or "").strip().lower() in ["mode a", "mode_a", "admin"]:
        _verify_owner(trip, acting_user_id)
    else:
        _verify_member(db, trip.trip_id, acting_user_id)

    proposal = db.query(Proposal).filter(Proposal.proposal_id == req.proposal_id).first()
    if not proposal:
        raise HTTPException(status_code=404, detail="Proposal not found")

    # Block confirming any proposal that has No votes or zero Yes votes
    p_votes = db.query(Vote).filter(Vote.proposal_id == proposal.proposal_id).all()
    yes_votes = [v for v in p_votes if v.value == "yes"]
    no_votes = [v for v in p_votes if v.value == "no"]
    if len(no_votes) > 0:
        raise HTTPException(
            status_code=400,
            detail="Cannot confirm an option that has No votes. Use AI Concierge to rethink a compromise first.",
        )
    if len(yes_votes) == 0:
        raise HTTPException(
            status_code=400,
            detail="Vote Yes on this option before locking it into the Plan.",
        )

    _ensure_initial_snapshot(db, item, acting_user_id)

    # Mark any previously accepted proposals for this slot as superseded so only one option is confirmed
    prev_accepted = db.query(Proposal).filter(
        Proposal.target_item_id == req.itm_id,
        Proposal.status == "accepted",
        Proposal.proposal_id != proposal.proposal_id,
    ).all()
    for prev in prev_accepted:
        prev.status = "superseded"

    proposal.status = "accepted"
    item.title = proposal.title
    if proposal.rationale:
        item.explanation = proposal.rationale
    if proposal.cost_delta is not None and proposal.cost_delta > Decimal("0"):
        item.cost = proposal.cost_delta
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

    await ws_manager.broadcast_to_trip(trip.trip_id, {
        "type": "slotStatusChanged",
        "trip_id": trip.trip_id,
        "itm_id": req.itm_id,
        "slot_status": "confirmed",
        "title": item.title,
    })

    return {"status": "confirmed", "itm_id": req.itm_id, "title": item.title}


@router.post("/proposals/check-timer")
async def check_timer(req: CheckTimerRequest, db: Session = Depends(get_db)):
    """
    Evaluates the 10-minute voting window for a proposal (Mode NA).
    advance_minutes simulates advancing clock. If window expired with 0 NO votes -> auto-confirms!
    """
    proposal = db.query(Proposal).filter(Proposal.proposal_id == req.prp_id).first()
    if not proposal:
        raise HTTPException(status_code=404, detail="Proposal not found")
    item, itinerary, trip = _get_item_and_trip(db, proposal.target_item_id)
    consensus = db.query(SlotConsensus).filter(SlotConsensus.item_id == item.item_id).first()

    now = datetime.now(timezone.utc) + timedelta(minutes=req.advance_minutes or 0.0)
    votes = db.query(Vote).filter(Vote.proposal_id == proposal.proposal_id).all()
    no_votes = [v for v in votes if v.value == "no"]

    expired = proposal.closes_at is not None and now >= proposal.closes_at.replace(tzinfo=timezone.utc) if proposal.closes_at.tzinfo is None else now >= proposal.closes_at

    auto_confirmed = False
    if expired and len(no_votes) == 0 and proposal.status == "open":
        _ensure_initial_snapshot(db, item, "system")
        auto_confirmed = True
        proposal.status = "accepted"
        item.title = proposal.title
        if proposal.rationale:
            item.explanation = proposal.rationale
        if proposal.cost_delta is not None and proposal.cost_delta > Decimal("0"):
            item.cost = proposal.cost_delta
        item.status = "confirmed"
        if consensus:
            consensus.slot_status = "confirmed"
            consensus.updated_at = datetime.now(timezone.utc)
        db.commit()

        await ws_manager.broadcast_to_trip(trip.trip_id, {
            "type": "slotStatusChanged",
            "trip_id": trip.trip_id,
            "itm_id": item.item_id,
            "slot_status": "confirmed",
            "title": item.title,
            "reason": "10-minute timer expired with zero NO votes"
        })

    return {
        "proposal_id": proposal.proposal_id,
        "closes_at": proposal.closes_at.isoformat() if proposal.closes_at else None,
        "simulated_now": now.isoformat(),
        "expired": expired,
        "auto_confirmed": auto_confirmed,
        "no_votes_count": len(no_votes),
        "slot_status": consensus.slot_status if consensus else "draft"
    }

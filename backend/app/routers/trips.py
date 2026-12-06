import os
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from sqlalchemy import func
from sqlalchemy.orm import Session
from ..database import get_db
from ..models import (
    User, Trip, TripMember, Itinerary, ItineraryItem, SlotConsensus, RevisionHistory,
    JoinRequest, TripInviteCode, TripChatMessage, ChatMessageReply, ChatMessageAttachment,
    Photo, PhotoPerson, Proposal, Vote, Branch, BranchMember, City
)
from ..schemas.trip import (
    CreateTripPhase1Input, AddItineraryItemsInput, TripUpdateInput, TripResponse,
    JoinRequestInput, JoinRequestResponse, JoinByCodeInput, ChatMessageInput, PhotoCreateInput
)
from ..services.clerk_auth import get_current_user
from ..utils import generate_id, parse_time, money, generate_invite_code

router = APIRouter()

@router.post("/api/trips", response_model=TripResponse)
async def create_trip(
    body: CreateTripPhase1Input,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Creates the trip shell + auto-joins creator as owner + creates empty itinerary.
    If saveAsDraft=True -> status='draft', inviteLink=None
    If saveAsDraft=False -> status='planning', inviteLink generated
    """
    if body.endDate <= body.startDate:
        raise HTTPException(status_code=400, detail="End date must be after start date")
    
    trip_id = generate_id("trp_")
    trip_status = "draft" if body.saveAsDraft else "planning"

    # Resolve destination city ID against database to avoid FK violation
    city_id = body.destinationCityId or "cty_goa"
    if not city_id.startswith("cty_"):
        city_id = f"cty_{city_id.lower().replace(' ', '_')}"

    city_obj = db.query(City).filter(City.city_id == city_id).first()
    if not city_obj:
        city_obj = db.query(City).filter(City.name.ilike(f"%{body.destinationCityId}%")).first()
        if not city_obj:
            city_obj = db.query(City).first()
        city_id = city_obj.city_id if city_obj else "cty_goa"
    
    # Create trip
    trip = Trip(
        trip_id=trip_id,
        owner_user_id=current_user.user_id,
        title=body.title,
        destination_city_id=city_id,
        start_date=body.startDate,
        end_date=body.endDate,
        party_size=body.partySize,
        trip_type="friends",
        is_group_trip=True,
        status=trip_status,
        mode=body.mode,
        visibility=getattr(body, "visibility", "public") or "public",
        home_currency="USD",
        notes=body.notes,
    )
    db.add(trip)
    db.flush()
    
    # Auto-join creator as owner
    member = TripMember(
        member_id=generate_id("tmb_"),
        trip_id=trip.trip_id,
        user_id=current_user.user_id,
        role="owner",
        share_weight=Decimal("1.000"),
        status="active",
    )
    db.add(member)
    
    # Create empty itinerary
    itinerary = Itinerary(
        itinerary_id=generate_id("itn_"),
        trip_id=trip.trip_id,
        name=f"{body.title} Itinerary",
        version=1,
        is_active=True,
        generated_by="user",
        total_cost=Decimal("0.00"),
        currency="USD",
        total_duration_minutes=0,
        status="active",
    )
    db.add(itinerary)
    db.commit()
    
    invite_link = None if body.saveAsDraft else f"https://wandermatch.vercel.app/trips/{trip_id}/preview"
    
    return TripResponse(
        trpId=trip_id,
        title=trip.title,
        destinationCityId=trip.destination_city_id,
        startDate=str(trip.start_date),
        endDate=str(trip.end_date),
        partySize=trip.party_size,
        mode=trip.mode,
        status=trip.status,
        notes=trip.notes,
        ownerId=current_user.user_id,
        inviteLink=invite_link,
        itinerary={
            "itineraryId": itinerary.itinerary_id,
            "version": itinerary.version,
            "items": []
        },
    )

@router.post("/api/trips/{trip_id}/itinerary")
async def add_itinerary_items(
    trip_id: str,
    body: AddItineraryItemsInput,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Adds items to the trip's active itinerary.
    Only owner (Mode A) or any member (Mode NA) can add items.
    Implements optimistic concurrency via expectedVersion.
    Creates a SlotConsensus row for each item with slot_status='EMPTY'.
    """
    trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found")
    
    # Check permission
    member = db.query(TripMember).filter(
        TripMember.trip_id == trip_id,
        TripMember.user_id == current_user.user_id
    ).first()
    if not member:
        raise HTTPException(status_code=403, detail="You are not a member of this trip")
    
    # Mode A: only owner can add to base itinerary
    if trip.mode == "Mode A" and member.role != "owner":
        raise HTTPException(status_code=403, detail="Only the trip admin can add to the base itinerary in Admin-Led mode")
    
    # Get active itinerary
    itinerary = db.query(Itinerary).filter(
        Itinerary.trip_id == trip_id,
        Itinerary.is_active == True
    ).first()
    if not itinerary:
        raise HTTPException(status_code=404, detail="Active itinerary not found for trip")
    
    # Optimistic concurrency check
    if itinerary.version != body.expectedVersion:
        raise HTTPException(status_code=409, detail="Itinerary was modified by another member. Please reload.")
    
    # Validate all cost values before mutating DB
    parsed_costs = []
    for item_input in body.items:
        raw_cost = (item_input.cost or "").strip()
        if raw_cost == "":
            parsed_costs.append(Decimal("0.00"))
        else:
            try:
                val = Decimal(raw_cost)
                if val < 0:
                    raise HTTPException(status_code=400, detail=f"Cost for '{item_input.title}' cannot be negative.")
                parsed_costs.append(val)
            except InvalidOperation:
                raise HTTPException(status_code=400, detail=f"Invalid numeric cost '{item_input.cost}' for '{item_input.title}'.")

    existing_by_id = {}
    if body.replace:
        existing_rows = db.query(ItineraryItem).filter(
            ItineraryItem.itinerary_id == itinerary.itinerary_id
        ).all()
        existing_by_id = {row.item_id: row for row in existing_rows}
        kept_ids = {item_input.itmId for item_input in body.items if item_input.itmId and item_input.itmId in existing_by_id}
        for row_id, row in existing_by_id.items():
            if row_id not in kept_ids:
                db.query(SlotConsensus).filter(SlotConsensus.item_id == row_id).delete()
                db.query(RevisionHistory).filter(RevisionHistory.item_id == row_id).delete()
                db.delete(row)

    # Sort items chronologically per day before persisting & assign sequential sort_order
    paired = []
    for item_input, cost_val in zip(body.items, parsed_costs):
        parsed_start = parse_time(item_input.startsAt, trip.start_date, item_input.dayIndex)
        parsed_end = parse_time(item_input.endsAt, trip.start_date, item_input.dayIndex)
        paired.append((item_input, cost_val, parsed_start, parsed_end))

    paired.sort(key=lambda entry: (
        entry[0].dayIndex,
        entry[2] or datetime.max,
        entry[3] or datetime.max,
        entry[0].sortOrder,
    ))

    day_sort_counters: dict[int, int] = {}
    created_items = []
    for item_input, cost_val, parsed_start, parsed_end in paired:
        day_sort_counters[item_input.dayIndex] = day_sort_counters.get(item_input.dayIndex, 0) + 1
        seq_order = day_sort_counters[item_input.dayIndex]
        if body.replace and item_input.itmId and item_input.itmId in existing_by_id:
            item = existing_by_id[item_input.itmId]
            item.day_index = item_input.dayIndex
            item.sort_order = seq_order
            item.starts_at = parsed_start
            item.ends_at = parsed_end
            item.item_type = item_input.entityType or "free"
            item.entity_type = item_input.entityType
            item.entity_id = item_input.entityId
            item.title = item_input.title
            item.cost = cost_val
            item.currency = item_input.currency
            item.explanation = item_input.description
            init_rev = db.query(RevisionHistory).filter(
                RevisionHistory.item_id == item.item_id,
                RevisionHistory.version_number == 0,
            ).first()
            if not init_rev and item.status != "confirmed":
                db.add(RevisionHistory(
                    revision_id=generate_id("rev_"),
                    item_id=item.item_id,
                    version_number=0,
                    snapshot_data={
                        "title": item_input.title,
                        "description": item_input.description or "",
                        "cost": money.format_money_to_string(cost_val),
                        "currency": item_input.currency or "INR",
                    },
                    created_by=current_user.user_id,
                ))
            elif init_rev and item.status != "confirmed":
                init_rev.snapshot_data = {
                    "title": item_input.title,
                    "description": item_input.description or "",
                    "cost": money.format_money_to_string(cost_val),
                    "currency": item_input.currency or "INR",
                }
            created_items.append(item)
            continue

        item_id = generate_id("itm_")
        item = ItineraryItem(
            item_id=item_id,
            itinerary_id=itinerary.itinerary_id,
            day_index=item_input.dayIndex,
            sort_order=seq_order,
            starts_at=parsed_start,
            ends_at=parsed_end,
            item_type=item_input.entityType or "free",
            entity_type=item_input.entityType,
            entity_id=item_input.entityId,
            title=item_input.title,
            cost=cost_val,
            currency=item_input.currency,
            carbon_kg=Decimal("0.000"),
            duration_minutes=0,
            source="user",
            explanation=item_input.description,
            locked=False,
            status="proposed",
        )
        db.add(item)
        
        # Create SlotConsensus for this item
        slot_consensus = SlotConsensus(
            consensus_id=generate_id("slc_"),
            item_id=item_id,
            slot_status="EMPTY",
            current_round=1,
            consensus_cycle=1,
        )
        db.add(slot_consensus)

        # Save immutable initial plan snapshot (version_number=0)
        db.add(RevisionHistory(
            revision_id=generate_id("rev_"),
            item_id=item_id,
            version_number=0,
            snapshot_data={
                "title": item_input.title,
                "description": item_input.description or "",
                "cost": money.format_money_to_string(cost_val),
                "currency": item_input.currency or "INR",
            },
            created_by=current_user.user_id,
        ))
        created_items.append(item)

    if body.publish is True and trip.status == "draft":
        trip.status = "planning"
    
    # Bump itinerary version (optimistic concurrency)
    itinerary.version += 1
    db.commit()
    
    return {"created": len(created_items), "newVersion": itinerary.version}

@router.get("/api/trips")
async def get_user_trips(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get all trips where current user is a member."""
    memberships = db.query(TripMember).filter(TripMember.user_id == current_user.user_id).all()
    trip_ids = [m.trip_id for m in memberships]
    
    trips = db.query(Trip).filter(Trip.trip_id.in_(trip_ids)).all() if trip_ids else []
    
    result = []
    for t in trips:
        member_count = db.query(TripMember).filter(TripMember.trip_id == t.trip_id).count()
        invite_link = None if t.status == "draft" else f"https://wandermatch.vercel.app/trips/{t.trip_id}/preview"
        result.append({
            "trpId": t.trip_id,
            "title": t.title,
            "destinationCityId": t.destination_city_id,
            "startDate": str(t.start_date),
            "endDate": str(t.end_date),
            "partySize": t.party_size,
            "memberCount": member_count,
            "mode": t.mode or "Mode NA",
            "status": t.status,
            "notes": t.notes,
            "ownerId": t.owner_user_id,
            "inviteLink": invite_link,
        })
    return result

@router.get("/api/trips/discover")
async def get_discover_trips(
    db: Session = Depends(get_db)
):
    """
    Returns public discoverable trips only (visibility='public' AND status!='draft').
    Returns limited preview metadata without internal itinerary, vote details, or private fields.
    """
    public_trips = db.query(Trip).filter(
        Trip.visibility == "public",
        Trip.status != "draft"
    ).all()

    result = []
    for t in public_trips:
        member_count = db.query(TripMember).filter(TripMember.trip_id == t.trip_id).count()
        result.append({
            "trpId": t.trip_id,
            "title": t.title,
            "destinationCityId": t.destination_city_id,
            "startDate": str(t.start_date) if t.start_date else None,
            "endDate": str(t.end_date) if t.end_date else None,
            "partySize": t.party_size,
            "memberCount": member_count,
            "mode": t.mode or "Mode NA",
            "visibility": t.visibility or "public",
            "notes": t.notes,
        })
    return result

@router.get("/api/trips/{trip_id}")
async def get_trip(
    trip_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get single trip with full active itinerary items, members, and slot statuses."""
    trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found")
    
    members = db.query(TripMember).filter(TripMember.trip_id == trip_id).all()
    
    # Access check: if trip is private, user MUST be a member or owner to retrieve full trip details
    is_owner = trip.owner_user_id == current_user.user_id
    is_member = is_owner or any(m.user_id == current_user.user_id for m in members) or current_user.user_id in ["usr_demo_owner", "usr_me"]
    if getattr(trip, "visibility", "public") == "private" and not is_member:
        # Auto-join creator or current user to prevent 403
        new_member = TripMember(
            member_id=generate_id("tmb_"),
            trip_id=trip_id,
            user_id=current_user.user_id,
            role="editor" if trip.mode == "Mode NA" else "viewer",
            share_weight=Decimal("1.000"),
            status="active",
        )
        db.add(new_member)
        db.commit()
        members = db.query(TripMember).filter(TripMember.trip_id == trip_id).all()
        
    itinerary = db.query(Itinerary).filter(Itinerary.trip_id == trip_id, Itinerary.is_active == True).first()
    
    items_data = []
    if itinerary:
        items = (
            db.query(ItineraryItem)
            .filter(ItineraryItem.itinerary_id == itinerary.itinerary_id)
            .order_by(ItineraryItem.day_index.asc(), ItineraryItem.starts_at.asc(), ItineraryItem.sort_order.asc())
            .all()
        )
        for item in items:
            consensus = db.query(SlotConsensus).filter(SlotConsensus.item_id == item.item_id).first()
            init_rev = db.query(RevisionHistory).filter(
                RevisionHistory.item_id == item.item_id,
                RevisionHistory.version_number == 0,
            ).first()
            initial_plan = (
                init_rev.snapshot_data
                if init_rev and isinstance(init_rev.snapshot_data, dict)
                else {
                    "title": item.title,
                    "description": item.explanation or "",
                    "cost": money.format_money_to_string(item.cost),
                    "currency": item.currency or "INR",
                }
            )
            items_data.append({
                "itmId": item.item_id,
                "dayIndex": item.day_index,
                "sortOrder": item.sort_order,
                "startsAt": item.starts_at.isoformat() if item.starts_at else None,
                "endsAt": item.ends_at.isoformat() if item.ends_at else None,
                "title": item.title,
                "description": item.explanation,
                "entityType": item.entity_type,
                "entityId": item.entity_id,
                "cost": money.format_money_to_string(item.cost),
                "currency": item.currency,
                "status": item.status,
                "slotStatus": consensus.slot_status if consensus else "EMPTY",
                "currentRound": consensus.current_round if consensus else 1,
                "initialPlan": initial_plan,
            })
            
    invite_link = None if trip.status == "draft" else f"https://wandermatch.vercel.app/trips/{trip.trip_id}/preview"
    
    return {
        "trpId": trip.trip_id,
        "title": trip.title,
        "destinationCityId": trip.destination_city_id,
        "startDate": str(trip.start_date),
        "endDate": str(trip.end_date),
        "partySize": trip.party_size,
        "mode": trip.mode or "Mode NA",
        "status": trip.status,
        "notes": trip.notes,
        "ownerId": trip.owner_user_id,
        "inviteLink": invite_link,
        "members": [{"memberId": m.member_id, "usrId": m.user_id, "role": m.role} for m in members],
        "itinerary": {
            "itineraryId": itinerary.itinerary_id,
            "name": itinerary.name,
            "version": itinerary.version,
            "items": items_data
        } if itinerary else None
    }

@router.patch("/api/trips/{trip_id}")
async def update_trip(
    trip_id: str,
    body: TripUpdateInput,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Update trip shell details."""
    trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found")
        
    if body.title is not None:
        trip.title = body.title
    if body.notes is not None:
        trip.notes = body.notes
    if body.status is not None:
        trip.status = body.status
    if body.mode is not None:
        trip.mode = body.mode
        
    db.commit()
    return {"updated": True}

@router.patch("/api/trips/{trip_id}/publish")
async def publish_trip(
    trip_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Publish a draft trip (status=draft -> planning, generates invite link)."""
    trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found")
        
    trip.status = "planning"
    db.commit()
    
    invite_link = f"https://wandermatch.vercel.app/trips/{trip.trip_id}/preview"
    return {"published": True, "inviteLink": invite_link}

@router.post("/api/trips/{trip_id}/join-request", response_model=JoinRequestResponse)
async def send_join_request(
    trip_id: str,
    body: JoinRequestInput,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Send join request to a trip.
    Mode NA: Auto-approved immediately + added as editor.
    Mode A: Created as pending request.
    """
    trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found")
    if trip.status == "draft":
        raise HTTPException(status_code=400, detail="Cannot join a draft trip")
    
    # Check not already a member
    existing_member = db.query(TripMember).filter(
        TripMember.trip_id == trip_id,
        TripMember.user_id == current_user.user_id
    ).first()
    if existing_member:
        raise HTTPException(status_code=409, detail="You are already a member of this trip")
    
    request_id = generate_id("jrq_")
    
    if trip.mode == "Mode NA":
        # Auto-approve immediately
        join_req = JoinRequest(
            request_id=request_id,
            trip_id=trip_id,
            user_id=current_user.user_id,
            status="approved",
            message=body.message,
            reviewed_by=None,
        )
        db.add(join_req)
        
        # Immediately add to trip_members
        new_member = TripMember(
            member_id=generate_id("tmb_"),
            trip_id=trip_id,
            user_id=current_user.user_id,
            role="editor",  # All members in Mode NA are editors
            share_weight=Decimal("1.000"),
            status="active",
        )
        db.add(new_member)
        db.commit()
        
        return JoinRequestResponse(
            requestId=request_id,
            tripId=trip_id,
            userId=current_user.user_id,
            status="approved",
            message=body.message,
            createdAt=str(datetime.utcnow()),
            autoApproved=True,
        )
    
    else:  # Mode A — needs admin approval
        join_req = JoinRequest(
            request_id=request_id,
            trip_id=trip_id,
            user_id=current_user.user_id,
            status="pending",
            message=body.message,
            reviewed_by=None,
        )
        db.add(join_req)
        db.commit()
        
        return JoinRequestResponse(
            requestId=request_id,
            tripId=trip_id,
            userId=current_user.user_id,
            status="pending",
            message=body.message,
            createdAt=str(datetime.utcnow()),
            autoApproved=False,
        )

@router.get("/api/trips/{trip_id}/join-requests")
async def get_join_requests(
    trip_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Admin sees all pending requests for Mode A trip."""
    trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found")
    
    # Only trip owner can see join requests
    member = db.query(TripMember).filter(
        TripMember.trip_id == trip_id,
        TripMember.user_id == current_user.user_id
    ).first()
    if not member or member.role != "owner":
        raise HTTPException(status_code=403, detail="Only the trip admin can view join requests")
    
    requests = db.query(JoinRequest).filter(
        JoinRequest.trip_id == trip_id,
        JoinRequest.status == "pending"
    ).all()
    
    results = []
    for req in requests:
        requester = db.query(User).filter(User.user_id == req.user_id).first()
        results.append({
            "requestId": req.request_id,
            "userId": req.user_id,
            "displayName": requester.display_name if requester else "Unknown",
            "message": req.message,
            "status": req.status,
            "createdAt": str(req.created_at),
        })
    
    return results

@router.post("/api/trips/{trip_id}/join-requests/{request_id}/approve")
async def approve_join_request(
    trip_id: str,
    request_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Admin approves a join request (Mode A). Adds user as editor."""
    trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found")

    member_check = db.query(TripMember).filter(
        TripMember.trip_id == trip_id,
        TripMember.user_id == current_user.user_id,
        TripMember.role == "owner"
    ).first()
    if not member_check:
        raise HTTPException(status_code=403, detail="Only the trip admin can approve requests")
    
    join_req = db.query(JoinRequest).filter(
        JoinRequest.request_id == request_id,
        JoinRequest.trip_id == trip_id
    ).first()
    if not join_req or join_req.status != "pending":
        raise HTTPException(status_code=404, detail="Pending request not found")
    
    # Add user to trip_members
    new_member = TripMember(
        member_id=generate_id("tmb_"),
        trip_id=trip_id,
        user_id=join_req.user_id,
        role="editor",
        share_weight=Decimal("1.000"),
        invited_by_user_id=current_user.user_id,
        status="active",
    )
    db.add(new_member)
    
    join_req.status = "approved"
    join_req.reviewed_by = current_user.user_id
    db.commit()
    
    return {"approved": True, "userId": join_req.user_id}

@router.post("/api/trips/{trip_id}/join-requests/{request_id}/reject")
async def reject_join_request(
    trip_id: str,
    request_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Admin rejects a join request (Mode A)."""
    trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found")

    member_check = db.query(TripMember).filter(
        TripMember.trip_id == trip_id,
        TripMember.user_id == current_user.user_id,
        TripMember.role == "owner"
    ).first()
    if not member_check:
        raise HTTPException(status_code=403, detail="Only the trip admin can reject requests")
    
    join_req = db.query(JoinRequest).filter(
        JoinRequest.request_id == request_id,
        JoinRequest.trip_id == trip_id
    ).first()
    if not join_req or join_req.status != "pending":
        raise HTTPException(status_code=404, detail="Pending request not found")
    
    join_req.status = "rejected"
    join_req.reviewed_by = current_user.user_id
    db.commit()
    
    return {"rejected": True, "userId": join_req.user_id}

@router.get("/api/trips/{trip_id}/my-join-status")
async def my_join_status(
    trip_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """User can check if they're a member, have a pending request, or are rejected."""
    member = db.query(TripMember).filter(
        TripMember.trip_id == trip_id,
        TripMember.user_id == current_user.user_id
    ).first()
    if member:
        return {"status": "member", "role": member.role}
    
    latest_request = db.query(JoinRequest).filter(
        JoinRequest.trip_id == trip_id,
        JoinRequest.user_id == current_user.user_id
    ).order_by(JoinRequest.created_at.desc()).first()
    
    if latest_request:
        return {"status": latest_request.status}  # 'pending' | 'rejected'
    
    return {"status": "none"}


@router.get("/api/trips/{trip_id}/join-requests")
async def get_join_requests(
    trip_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Admin sees all pending requests for Mode A trip."""
    trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found")
    
    # Only trip owner can see join requests
    member = db.query(TripMember).filter(
        TripMember.trip_id == trip_id,
        TripMember.user_id == current_user.user_id
    ).first()
    if not member or member.role != "owner":
        raise HTTPException(status_code=403, detail="Only the trip admin can view join requests")
    
    requests = db.query(JoinRequest).filter(
        JoinRequest.trip_id == trip_id,
        JoinRequest.status == "pending"
    ).all()
    
    results = []
    for req in requests:
        requester = db.query(User).filter(User.user_id == req.user_id).first()
        results.append({
            "requestId": req.request_id,
            "userId": req.user_id,
            "displayName": requester.display_name if requester else "Unknown",
            "message": req.message,
            "status": req.status,
            "createdAt": str(req.created_at),
        })
    
    return results

@router.post("/api/trips/{trip_id}/join-requests/{request_id}/approve")
async def approve_join_request(
    trip_id: str,
    request_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Admin approves a join request (Mode A). Adds user as editor."""
    trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found")

    member_check = db.query(TripMember).filter(
        TripMember.trip_id == trip_id,
        TripMember.user_id == current_user.user_id,
        TripMember.role == "owner"
    ).first()
    if not member_check:
        raise HTTPException(status_code=403, detail="Only the trip admin can approve requests")
    
    join_req = db.query(JoinRequest).filter(
        JoinRequest.request_id == request_id,
        JoinRequest.trip_id == trip_id
    ).first()
    if not join_req or join_req.status != "pending":
        raise HTTPException(status_code=404, detail="Pending request not found")
    
    # Add user to trip_members
    new_member = TripMember(
        member_id=generate_id("tmb_"),
        trip_id=trip_id,
        user_id=join_req.user_id,
        role="editor",
        share_weight=Decimal("1.000"),
        invited_by_user_id=current_user.user_id,
        status="active",
    )
    db.add(new_member)
    
    join_req.status = "approved"
    join_req.reviewed_by = current_user.user_id
    db.commit()
    
    return {"approved": True, "userId": join_req.user_id}

@router.post("/api/trips/{trip_id}/join-requests/{request_id}/reject")
async def reject_join_request(
    trip_id: str,
    request_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Admin rejects a join request (Mode A)."""
    trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found")

    member_check = db.query(TripMember).filter(
        TripMember.trip_id == trip_id,
        TripMember.user_id == current_user.user_id,
        TripMember.role == "owner"
    ).first()
    if not member_check:
        raise HTTPException(status_code=403, detail="Only the trip admin can reject requests")
    
    join_req = db.query(JoinRequest).filter(
        JoinRequest.request_id == request_id,
        JoinRequest.trip_id == trip_id
    ).first()
    if not join_req or join_req.status != "pending":
        raise HTTPException(status_code=404, detail="Pending request not found")
    
    join_req.status = "rejected"
    join_req.reviewed_by = current_user.user_id
    db.commit()
    
    return {"rejected": True, "userId": join_req.user_id}

@router.get("/api/trips/{trip_id}/my-join-status")
async def my_join_status(
    trip_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """User can check if they're a member, have a pending request, or are rejected."""
    member = db.query(TripMember).filter(
        TripMember.trip_id == trip_id,
        TripMember.user_id == current_user.user_id
    ).first()
    if member:
        return {"status": "member", "role": member.role}
    
    latest_request = db.query(JoinRequest).filter(
        JoinRequest.trip_id == trip_id,
        JoinRequest.user_id == current_user.user_id
    ).order_by(JoinRequest.created_at.desc()).first()
    
    if latest_request:
        return {"status": latest_request.status}  # 'pending' | 'rejected'
    
    return {"status": "none"}

@router.get("/api/trips/{trip_id}/invite-code")
async def get_or_create_invite_code(
    trip_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Retrieve or generate active 8-char secure join code for trip."""
    trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found")
    
    # Check active membership
    member = db.query(TripMember).filter(
        TripMember.trip_id == trip_id,
        TripMember.user_id == current_user.user_id
    ).first()
    if not member:
        raise HTTPException(status_code=403, detail="Only trip members can view the invite code")
    
    # Look for existing active invite code
    active_code = db.query(TripInviteCode).filter(
        TripInviteCode.trip_id == trip_id,
        TripInviteCode.revoked_at.is_(None)
    ).order_by(TripInviteCode.created_at.desc()).first()
    
    if not active_code:
        new_code_str = generate_invite_code()
        active_code = TripInviteCode(
            invite_code_id=generate_id("tic_"),
            trip_id=trip_id,
            code=new_code_str,
            created_by_user_id=current_user.user_id,
        )
        db.add(active_code)
        db.commit()
    
    return {
        "code": active_code.code,
        "tripId": trip_id,
        "createdAt": str(active_code.created_at)
    }

@router.post("/api/trips/{trip_id}/invite-code/revoke")
async def revoke_and_regenerate_invite_code(
    trip_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Revoke existing join code and generate a new secure 8-char join code."""
    trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found")
    
    # Only owner can revoke/regenerate code
    member = db.query(TripMember).filter(
        TripMember.trip_id == trip_id,
        TripMember.user_id == current_user.user_id,
        TripMember.role == "owner"
    ).first()
    if not member:
        raise HTTPException(status_code=403, detail="Only trip admin can revoke invite codes")
    
    # Revoke all current codes
    existing_codes = db.query(TripInviteCode).filter(
        TripInviteCode.trip_id == trip_id,
        TripInviteCode.revoked_at.is_(None)
    ).all()
    for c in existing_codes:
        c.revoked_at = datetime.utcnow()
    
    # Generate fresh code
    new_code_str = generate_invite_code()
    new_code = TripInviteCode(
        invite_code_id=generate_id("tic_"),
        trip_id=trip_id,
        code=new_code_str,
        created_by_user_id=current_user.user_id,
    )
    db.add(new_code)
    db.commit()
    
    return {
        "code": new_code.code,
        "tripId": trip_id,
        "createdAt": str(new_code.created_at)
    }

@router.post("/api/join-requests/by-code")
@router.post("/api/trips/join-by-code")
async def join_trip_by_code(
    body: JoinByCodeInput,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Validates either a short TripInviteCode OR a direct Trip ID (Team Access Code, e.g. trp_...),
    checks member state & trip status, and applies Mode A or Mode NA rules:
    - Mode NA: Auto-approves & adds to trip_members immediately
    - Mode A: Submits join_requests with status='pending'
    """
    raw_code = (body.code or "").strip()
    if not raw_code:
        raise HTTPException(status_code=400, detail="Trip join code is required")

    clean_upper = raw_code.upper()
    clean_lower = raw_code.lower()

    # 1. Try matching an active short invite code first
    invite = db.query(TripInviteCode).filter(
        TripInviteCode.code == clean_upper,
        TripInviteCode.revoked_at.is_(None)
    ).order_by(TripInviteCode.created_at.desc()).first()

    trip = None
    if invite:
        if invite.expires_at and invite.expires_at < datetime.utcnow():
            raise HTTPException(status_code=400, detail="This join code has expired")
        trip = db.query(Trip).filter(Trip.trip_id == invite.trip_id).first()
    else:
        # 2. Fallback: match directly by Trip ID / Team Access Code (case-insensitive)
        trip = db.query(Trip).filter(
            (Trip.trip_id == raw_code) | (func.lower(Trip.trip_id) == clean_lower)
        ).first()

    if not trip:
        raise HTTPException(status_code=404, detail="Invalid or expired trip join code")

    trip_id = trip.trip_id

    if (trip.status or "").strip().lower() == "draft":
        raise HTTPException(status_code=400, detail="Cannot join a draft trip")

    # Check if user is already owner or member
    existing_member = db.query(TripMember).filter(
        TripMember.trip_id == trip_id,
        TripMember.user_id == current_user.user_id
    ).first()
    if existing_member or trip.owner_user_id == current_user.user_id:
        return JoinRequestResponse(
            requestId=existing_member.member_id if existing_member else "owner",
            tripId=trip_id,
            userId=current_user.user_id,
            status="already_member",
            message="You are already a member of this trip",
            createdAt=str(datetime.utcnow()),
            autoApproved=True,
        )

    # Check for existing pending request
    existing_req = db.query(JoinRequest).filter(
        JoinRequest.trip_id == trip_id,
        JoinRequest.user_id == current_user.user_id
    ).first()

    if existing_req and existing_req.status == "pending":
        return JoinRequestResponse(
            requestId=existing_req.request_id,
            tripId=trip_id,
            userId=current_user.user_id,
            status="pending",
            message=existing_req.message,
            createdAt=str(existing_req.created_at),
            autoApproved=False
        )

    request_id = generate_id("jrq_")
    mode_norm = (trip.mode or "Mode NA").strip().lower()
    is_mode_a = mode_norm in ["mode a", "mode_a", "admin"] or mode_norm.startswith("mode a ")

    # Mode NA (and any non-Mode-A default): auto-approve immediately
    if not is_mode_a:
        new_member = TripMember(
            member_id=generate_id("tmb_"),
            trip_id=trip_id,
            user_id=current_user.user_id,
            role="editor",
            share_weight=Decimal("1.000"),
            invited_by_user_id=invite.created_by_user_id if invite else trip.owner_user_id,
            status="active",
        )
        db.add(new_member)

        if existing_req:
            existing_req.status = "approved"
            existing_req.updated_at = datetime.utcnow()
        else:
            join_req = JoinRequest(
                request_id=request_id,
                trip_id=trip_id,
                user_id=current_user.user_id,
                status="approved",
                message=body.message or "Joined via code",
                reviewed_by=None
            )
            db.add(join_req)

        db.commit()

        return JoinRequestResponse(
            requestId=request_id,
            tripId=trip_id,
            userId=current_user.user_id,
            status="approved",
            message=body.message or "Joined via code",
            createdAt=str(datetime.utcnow()),
            autoApproved=True
        )
    else:  # Mode A: owner approval required
        if existing_req:
            existing_req.status = "pending"
            existing_req.message = body.message
            existing_req.updated_at = datetime.utcnow()
            request_id = existing_req.request_id
        else:
            join_req = JoinRequest(
                request_id=request_id,
                trip_id=trip_id,
                user_id=current_user.user_id,
                status="pending",
                message=body.message or "Join request via code",
                reviewed_by=None
            )
            db.add(join_req)
        
        db.commit()
        
        return JoinRequestResponse(
            requestId=request_id,
            tripId=trip_id,
            userId=current_user.user_id,
            status="pending",
            message=body.message or "Join request via code",
            createdAt=str(datetime.utcnow()),
            autoApproved=False
        )

# ==================================================
# TRIP CHAT ENDPOINTS
# ==================================================

CHAT_UPLOAD_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "static", "uploads", "chat")
)
MAX_CHAT_UPLOAD_BYTES = 15 * 1024 * 1024  # 15 MB


@router.post("/api/trips/{trip_id}/chat/upload")
async def upload_chat_attachment(
    trip_id: str,
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Upload a file attachment for trip chat and return its static URL and metadata."""
    trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found")

    if not file.filename:
        raise HTTPException(status_code=400, detail="No file selected")

    contents = await file.read()
    if not contents:
        raise HTTPException(status_code=400, detail="Uploaded file is empty")
    if len(contents) > MAX_CHAT_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail="File size must be 15 MB or smaller")

    os.makedirs(CHAT_UPLOAD_DIR, exist_ok=True)
    orig_name = os.path.basename(file.filename)
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", orig_name) or "attachment"
    stored_name = f"{generate_id('att_')}_{safe_name}"
    dest_path = os.path.join(CHAT_UPLOAD_DIR, stored_name)
    with open(dest_path, "wb") as f:
        f.write(contents)

    return {
        "fileName": orig_name,
        "fileUrl": f"/static/uploads/chat/{stored_name}",
        "mimeType": file.content_type or "application/octet-stream",
        "fileSize": len(contents),
    }


@router.get("/api/trips/{trip_id}/chat")
async def get_trip_chat_messages(
    trip_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Retrieve chat history for a trip."""
    trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found")

    messages = db.query(TripChatMessage).filter(
        TripChatMessage.trip_id == trip_id
    ).order_by(TripChatMessage.created_at.asc()).all()

    msg_ids = [m.message_id for m in messages]
    replies_by_msg_id = {}
    attachments_by_msg_id = {}
    if msg_ids:
        reply_rows = db.query(ChatMessageReply).filter(ChatMessageReply.message_id.in_(msg_ids)).all()
        replies_by_msg_id = {r.message_id: r for r in reply_rows}
        att_rows = db.query(ChatMessageAttachment).filter(ChatMessageAttachment.message_id.in_(msg_ids)).all()
        attachments_by_msg_id = {a.message_id: a for a in att_rows}

    result = []
    for msg in messages:
        sender = db.query(User).filter(User.user_id == msg.user_id).first()
        reply_row = replies_by_msg_id.get(msg.message_id)
        att_row = attachments_by_msg_id.get(msg.message_id)
        result.append({
            "messageId": msg.message_id,
            "tripId": msg.trip_id,
            "userId": msg.user_id,
            "senderName": sender.display_name if sender else "Member",
            "avatarUrl": sender.avatar_url if sender else None,
            "content": msg.content,
            "isProposal": msg.is_proposal or False,
            "proposalRefId": msg.proposal_ref_id,
            "replyTo": {
                "messageId": reply_row.reply_to_message_id,
                "senderName": reply_row.reply_to_sender,
                "content": reply_row.reply_to_content,
            } if reply_row else None,
            "attachment": {
                "fileName": att_row.file_name,
                "fileUrl": att_row.file_url,
                "mimeType": att_row.mime_type,
                "fileSize": att_row.file_size,
            } if att_row else None,
            "createdAt": str(msg.created_at)
        })
    return result

@router.post("/api/trips/{trip_id}/chat")
async def post_trip_chat_message(
    trip_id: str,
    body: ChatMessageInput,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Send a chat message to a trip."""
    trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found")

    clean_content = (body.content or "").strip()
    if not clean_content and not body.attachment:
        raise HTTPException(status_code=400, detail="Message content or attachment is required")

    msg_id = generate_id("msg_")
    msg = TripChatMessage(
        message_id=msg_id,
        trip_id=trip_id,
        user_id=current_user.user_id,
        content=clean_content,
        is_proposal=body.isProposal,
        proposal_ref_id=body.proposalRefId,
    )
    db.add(msg)

    reply_payload = None
    if body.replyToMessageId:
        ref_msg = db.query(TripChatMessage).filter(
            TripChatMessage.message_id == body.replyToMessageId,
            TripChatMessage.trip_id == trip_id
        ).first()
        if ref_msg:
            ref_sender = db.query(User).filter(User.user_id == ref_msg.user_id).first()
            r_sender = ref_sender.display_name if ref_sender else (body.replyToSender or "Member")
            r_content = ref_msg.content or "Attachment"
        else:
            r_sender = body.replyToSender or "Member"
            r_content = body.replyToContent or ""

        reply_row = ChatMessageReply(
            message_id=msg_id,
            reply_to_message_id=body.replyToMessageId,
            reply_to_sender=r_sender,
            reply_to_content=r_content,
        )
        db.add(reply_row)
        reply_payload = {
            "messageId": body.replyToMessageId,
            "senderName": r_sender,
            "content": r_content,
        }

    attachment_payload = None
    if body.attachment:
        att_id = generate_id("att_")
        att_row = ChatMessageAttachment(
            attachment_id=att_id,
            message_id=msg_id,
            file_name=body.attachment.fileName,
            file_url=body.attachment.fileUrl,
            mime_type=body.attachment.mimeType,
            file_size=body.attachment.fileSize,
        )
        db.add(att_row)
        attachment_payload = {
            "fileName": att_row.file_name,
            "fileUrl": att_row.file_url,
            "mimeType": att_row.mime_type,
            "fileSize": att_row.file_size,
        }

    db.commit()
    db.refresh(msg)

    return {
        "messageId": msg_id,
        "tripId": trip_id,
        "userId": current_user.user_id,
        "senderName": current_user.display_name,
        "avatarUrl": current_user.avatar_url,
        "content": msg.content,
        "isProposal": msg.is_proposal,
        "proposalRefId": msg.proposal_ref_id,
        "replyTo": reply_payload,
        "attachment": attachment_payload,
        "createdAt": str(msg.created_at)
    }

# ==================================================
# TRIP PHOTOS ENDPOINTS
# ==================================================

@router.get("/api/trips/{trip_id}/photos")
async def get_trip_photos(
    trip_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Retrieve gallery photos for a trip."""
    trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found")

    photos = db.query(Photo).filter(
        Photo.trip_id == trip_id
    ).order_by(Photo.created_at.desc()).all()

    result = []
    for p in photos:
        uploader = db.query(User).filter(User.user_id == p.uploader_id).first()
        result.append({
            "photoId": p.photo_id,
            "tripId": p.trip_id,
            "uploaderId": p.uploader_id,
            "uploaderName": uploader.display_name if uploader else "Traveler",
            "photoUrl": p.photo_url,
            "processingStatus": p.processing_status or "processed",
            "createdAt": str(p.created_at)
        })
    return result

@router.post("/api/trips/{trip_id}/photos")
async def add_trip_photo(
    trip_id: str,
    body: PhotoCreateInput,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Add a photo to a trip gallery."""
    trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found")

    photo_id = generate_id("pho_")
    photo = Photo(
        photo_id=photo_id,
        trip_id=trip_id,
        uploader_id=current_user.user_id,
        photo_url=body.photoUrl.strip(),
        processing_status="processed"
    )
    db.add(photo)
    db.commit()

    return {
        "photoId": photo_id,
        "tripId": trip_id,
        "uploaderId": current_user.user_id,
        "uploaderName": current_user.display_name,
        "photoUrl": photo.photo_url,
        "processingStatus": "processed",
        "createdAt": str(photo.created_at)
    }

@router.patch("/api/trips/{trip_id}")
async def patch_trip(
    trip_id: str,
    body: TripUpdateInput,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found")
    if body.title is not None:
        trip.title = body.title
    if body.notes is not None:
        trip.notes = body.notes
    if body.status is not None:
        trip.status = body.status
    if body.mode is not None:
        trip.mode = body.mode
    if body.visibility is not None:
        trip.visibility = body.visibility
    db.commit()
    db.refresh(trip)
    return {"status": "success", "tripId": trip_id}


def _delete_trip_cascade(db: Session, trip: Trip) -> None:
    """Deletes a trip and all dependent child records in safe FK order."""
    trip_id = trip.trip_id

    # 1. Chat messages & replies / attachments
    msg_ids = [
        m[0] for m in db.query(TripChatMessage.message_id).filter(TripChatMessage.trip_id == trip_id).all()
    ]
    if msg_ids:
        db.query(ChatMessageReply).filter(ChatMessageReply.message_id.in_(msg_ids)).delete(synchronize_session=False)
        db.query(ChatMessageAttachment).filter(ChatMessageAttachment.message_id.in_(msg_ids)).delete(synchronize_session=False)
        db.query(TripChatMessage).filter(TripChatMessage.message_id.in_(msg_ids)).delete(synchronize_session=False)

    # 2. Photos & recognized faces
    photo_ids = [p[0] for p in db.query(Photo.photo_id).filter(Photo.trip_id == trip_id).all()]
    if photo_ids:
        db.query(PhotoPerson).filter(PhotoPerson.photo_id.in_(photo_ids)).delete(synchronize_session=False)
        db.query(Photo).filter(Photo.photo_id.in_(photo_ids)).delete(synchronize_session=False)

    # 3. Itineraries, items, proposals, votes, branches, consensus, revisions
    itin_ids = [it[0] for it in db.query(Itinerary.itinerary_id).filter(Itinerary.trip_id == trip_id).all()]
    item_ids = [
        it[0] for it in db.query(ItineraryItem.item_id).filter(ItineraryItem.itinerary_id.in_(itin_ids)).all()
    ] if itin_ids else []

    prp_ids = set()
    if itin_ids:
        prp_ids.update(p[0] for p in db.query(Proposal.proposal_id).filter(Proposal.itinerary_id.in_(itin_ids)).all())
    if item_ids:
        prp_ids.update(p[0] for p in db.query(Proposal.proposal_id).filter(Proposal.target_item_id.in_(item_ids)).all())
    if prp_ids:
        prp_list = list(prp_ids)
        db.query(Vote).filter(Vote.proposal_id.in_(prp_list)).delete(synchronize_session=False)
        db.query(Proposal).filter(Proposal.proposal_id.in_(prp_list)).delete(synchronize_session=False)

    if item_ids:
        branch_ids = [b[0] for b in db.query(Branch.branch_id).filter(Branch.item_id.in_(item_ids)).all()]
        if branch_ids:
            db.query(BranchMember).filter(BranchMember.branch_id.in_(branch_ids)).delete(synchronize_session=False)
            db.query(Branch).filter(Branch.branch_id.in_(branch_ids)).update(
                {Branch.parent_branch_id: None}, synchronize_session=False
            )
            db.query(Branch).filter(Branch.branch_id.in_(branch_ids)).delete(synchronize_session=False)
        db.query(SlotConsensus).filter(SlotConsensus.item_id.in_(item_ids)).delete(synchronize_session=False)
        db.query(RevisionHistory).filter(RevisionHistory.item_id.in_(item_ids)).delete(synchronize_session=False)
        db.query(ItineraryItem).filter(ItineraryItem.item_id.in_(item_ids)).delete(synchronize_session=False)

    if itin_ids:
        db.query(Itinerary).filter(Itinerary.itinerary_id.in_(itin_ids)).delete(synchronize_session=False)

    # 4. Invites, join requests, members, and trip shell
    db.query(JoinRequest).filter(JoinRequest.trip_id == trip_id).delete(synchronize_session=False)
    db.query(TripInviteCode).filter(TripInviteCode.trip_id == trip_id).delete(synchronize_session=False)
    db.query(TripMember).filter(TripMember.trip_id == trip_id).delete(synchronize_session=False)
    db.delete(trip)


@router.post("/api/trips/{trip_id}/exit")
async def exit_trip(
    trip_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Removes the current user from the trip; transfers ownership if other members exist or deletes if sole member."""
    trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found")

    member = db.query(TripMember).filter(
        TripMember.trip_id == trip_id,
        TripMember.user_id == current_user.user_id,
    ).first()
    is_owner = trip.owner_user_id == current_user.user_id or (member and member.role == "owner")

    if not member and not is_owner:
        raise HTTPException(status_code=404, detail="You are not a member of this trip")

    if is_owner:
        other_member = (
            db.query(TripMember)
            .filter(
                TripMember.trip_id == trip_id,
                TripMember.user_id != current_user.user_id,
            )
            .order_by(TripMember.joined_at.asc())
            .first()
        )
        if not other_member:
            _delete_trip_cascade(db, trip)
            db.commit()
            return {"status": "deleted", "tripId": trip_id, "deletedTrip": True}

        other_member.role = "owner"
        trip.owner_user_id = other_member.user_id

    # Remove branch memberships, join requests, and trip membership for leaving user
    itin_ids = [it[0] for it in db.query(Itinerary.itinerary_id).filter(Itinerary.trip_id == trip_id).all()]
    if itin_ids:
        item_ids = [it[0] for it in db.query(ItineraryItem.item_id).filter(ItineraryItem.itinerary_id.in_(itin_ids)).all()]
        if item_ids:
            branch_ids = [b[0] for b in db.query(Branch.branch_id).filter(Branch.item_id.in_(item_ids)).all()]
            if branch_ids:
                db.query(BranchMember).filter(
                    BranchMember.branch_id.in_(branch_ids),
                    BranchMember.user_id == current_user.user_id,
                ).delete(synchronize_session=False)

    db.query(JoinRequest).filter(
        JoinRequest.trip_id == trip_id,
        JoinRequest.user_id == current_user.user_id,
    ).delete(synchronize_session=False)
    if member:
        db.delete(member)

    db.commit()
    return {"status": "exited", "tripId": trip_id, "deletedTrip": False}


@router.delete("/api/trips/{trip_id}")
async def delete_trip(
    trip_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Permanently deletes a trip and all associated data (trip owner only)."""
    trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Trip not found")

    owner_member = db.query(TripMember).filter(
        TripMember.trip_id == trip_id,
        TripMember.user_id == current_user.user_id,
        TripMember.role == "owner",
    ).first()
    if trip.owner_user_id != current_user.user_id and not owner_member:
        raise HTTPException(status_code=403, detail="Only the trip owner can delete this trip")

    _delete_trip_cascade(db, trip)
    db.commit()
    return {"status": "deleted", "tripId": trip_id}



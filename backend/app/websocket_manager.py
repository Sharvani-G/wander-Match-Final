import logging
import os
from decimal import Decimal
from typing import Any, Callable, Dict, Optional

import jwt
from fastapi import WebSocket
from sqlalchemy.orm import Session

from .dependencies import ACTIVE_MEMBER_STATUSES
from .models.additive import Branch, BranchMember, SlotConsensus
from .models.provided import Itinerary, ItineraryItem, Proposal, Trip, TripMember, Vote

logger = logging.getLogger("wandermatch.websocket")

CLERK_SECRET_KEY = os.getenv("CLERK_SECRET_KEY", "")
CLERK_JWKS_URL = os.getenv("CLERK_JWKS_URL", "")


def _format_decimal_str(value: Any) -> str:
    """Format monetary values as 2-decimal strings, never raw floats."""
    if value is None:
        return "0.00"
    return f"{Decimal(str(value)):.2f}"


def verify_websocket_token(token: Optional[str]) -> Optional[str]:
    """
    Verify Clerk JWT token from WebSocket query param or Authorization header.
    Derives authenticated identity strictly from the verified 'sub' claim.
    Returns authenticated user_id on success, or None on failure.
    """
    if not token or token in ("null", "undefined", ""):
        return None

    if token.startswith("Bearer "):
        token = token[7:].strip()
    if not token:
        return None

    # 1. Verify HS256 only when CLERK_SECRET_KEY is explicitly configured (non-placeholder)
    secret = os.getenv("CLERK_SECRET_KEY", CLERK_SECRET_KEY)
    if secret and not secret.startswith("sk_test_placeholder") and secret != "sk_test_default":
        try:
            payload = jwt.decode(token, secret, algorithms=["HS256"])
            sub = payload.get("sub")
            if sub:
                return str(sub)
        except jwt.ExpiredSignatureError:
            logger.warning("WebSocket HS256 JWT has expired")
            return None
        except jwt.InvalidSignatureError:
            pass  # Fall through to RS256 JWKS verification
        except Exception as exc:
            logger.warning("WebSocket HS256 token verification failed: %s", exc)
            return None

    # 2. Verify RS256 using Clerk JWKS when CLERK_JWKS_URL is explicitly configured
    jwks_url = os.getenv("CLERK_JWKS_URL", CLERK_JWKS_URL)
    if jwks_url and "your-domain" not in jwks_url and "placeholder" not in jwks_url:
        try:
            jwks_client = jwt.PyJWKClient(jwks_url)
            signing_key = jwks_client.get_signing_key_from_jwt(token)
            payload = jwt.decode(token, signing_key.key, algorithms=["RS256"])
            sub = payload.get("sub")
            if sub:
                return str(sub)
        except Exception as exc:
            logger.warning("WebSocket RS256 token verification failed: %s", exc)

    return None


class ConnectionManager:
    def __init__(self) -> None:
        # trip_id -> { user_id: WebSocket }
        self.active_rooms: Dict[str, Dict[str, WebSocket]] = {}

    def verify_token(self, token: Optional[str]) -> Optional[str]:
        """Verify token and return authenticated user_id or None."""
        return verify_websocket_token(token)

    def is_user_authorized(self, trip_id: str, user_id: str, db: Session) -> bool:
        """Verify user is the trip owner or an active/accepted trip member."""
        trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
        if not trip:
            return False
        if trip.owner_user_id == user_id:
            return True
        member = db.query(TripMember).filter(
            TripMember.trip_id == trip_id,
            TripMember.user_id == user_id,
            TripMember.status.in_(ACTIVE_MEMBER_STATUSES),
        ).first()
        return member is not None

    def get_trip_snapshot(self, trip_id: str, db: Session) -> Dict[str, Any]:
        """Build a canonical camelCase state snapshot without ORM objects, secrets, or embeddings."""
        trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
        if not trip:
            return {}
        itinerary = db.query(Itinerary).filter(Itinerary.trip_id == trip_id).first()
        if not itinerary:
            return {
                "tripId": trip_id,
                "mode": trip.mode,
                "title": trip.title,
                "status": trip.status,
                "slots": [],
            }

        items = (
            db.query(ItineraryItem)
            .filter(ItineraryItem.itinerary_id == itinerary.itinerary_id)
            .order_by(ItineraryItem.day_index, ItineraryItem.sort_order)
            .all()
        )

        slots_data = []
        for item in items:
            consensus = db.query(SlotConsensus).filter(SlotConsensus.item_id == item.item_id).first()
            proposals = (
                db.query(Proposal)
                .filter(Proposal.target_item_id == item.item_id)
                .order_by(Proposal.created_at.desc())
                .all()
            )

            proposals_list = []
            for p in proposals:
                votes = db.query(Vote).filter(Vote.proposal_id == p.proposal_id).all()
                yes_count = sum(1 for v in votes if v.value == "yes")
                no_count = sum(1 for v in votes if v.value == "no")
                proposals_list.append(
                    {
                        "proposalId": p.proposal_id,
                        "proposedByUserId": p.proposed_by_user_id,
                        "title": p.title,
                        "rationale": p.rationale,
                        "costDelta": _format_decimal_str(p.cost_delta),
                        "currency": p.currency,
                        "status": p.status,
                        "closesAt": p.closes_at.isoformat() if p.closes_at else None,
                        "yesVotes": yes_count,
                        "noVotes": no_count,
                        "totalVotes": len(votes),
                        "votes": [
                            {"userId": v.user_id, "value": v.value, "comment": v.comment}
                            for v in votes
                        ],
                    }
                )

            branches = db.query(Branch).filter(Branch.item_id == item.item_id).all()
            branches_list = []
            for b in branches:
                bm = db.query(BranchMember).filter(BranchMember.branch_id == b.branch_id).all()
                branches_list.append(
                    {
                        "branchId": b.branch_id,
                        "title": b.title,
                        "status": b.status,
                        "members": [m.user_id for m in bm],
                    }
                )

            slots_data.append(
                {
                    "itemId": item.item_id,
                    "title": item.title,
                    "dayIndex": item.day_index,
                    "sortOrder": item.sort_order,
                    "slotStatus": consensus.slot_status if consensus else "EMPTY",
                    "currentRound": consensus.current_round if consensus else 0,
                    "proposals": proposals_list,
                    "branches": branches_list,
                }
            )

        return {
            "tripId": trip_id,
            "mode": trip.mode,
            "title": trip.title,
            "status": trip.status,
            "slots": slots_data,
        }

    async def authenticate_and_connect(
        self,
        websocket: WebSocket,
        trip_id: str,
        path_user_id: Optional[str],
        token: Optional[str],
        db: Session,
        token_verifier: Optional[Callable[[Optional[str]], Optional[str]]] = None,
    ) -> Optional[str]:
        """
        1. Verify token signature and claims (4401 on missing/malformed/expired/invalid).
        2. Reject forged path_user_id != auth_user_id (4403).
        3. Verify trip membership before accepting socket (4403).
        4. Accept socket, register in active_rooms, and send canonical resyncSnapshot.
        """
        verifier = token_verifier or self.verify_token
        auth_user_id = verifier(token)
        if not auth_user_id:
            logger.warning("WebSocket connection rejected: invalid or missing token for trip %s", trip_id)
            await websocket.close(code=4401, reason="Unauthorized: Invalid or missing authentication token")
            return None

        if path_user_id and path_user_id != auth_user_id:
            logger.warning(
                "WebSocket forged identity detected: token=%s path=%s", auth_user_id, path_user_id
            )
            await websocket.close(code=4403, reason="Forbidden: Authenticated identity does not match URL identity")
            return None

        if not self.is_user_authorized(trip_id, auth_user_id, db):
            logger.warning("WebSocket rejected: user %s is not an authorized member of trip %s", auth_user_id, trip_id)
            await websocket.close(code=4403, reason="Forbidden: Not an authorized member of this trip")
            return None

        await websocket.accept()
        if trip_id not in self.active_rooms:
            self.active_rooms[trip_id] = {}
        self.active_rooms[trip_id][auth_user_id] = websocket

        snapshot = self.get_trip_snapshot(trip_id, db)
        await websocket.send_json(
            {
                "type": "resyncSnapshot",
                "tripId": trip_id,
                "userId": auth_user_id,
                "snapshot": snapshot,
            }
        )
        return auth_user_id

    def disconnect(self, trip_id: str, user_id: str) -> None:
        if trip_id in self.active_rooms and user_id in self.active_rooms[trip_id]:
            del self.active_rooms[trip_id][user_id]
            if not self.active_rooms[trip_id]:
                del self.active_rooms[trip_id]

    @staticmethod
    def build_event(
        event_type: str, trip_id: str, payload: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """Construct a canonical camelCase WebSocket event envelope."""
        return {
            "type": event_type,
            "tripId": trip_id,
            **(payload or {}),
        }

    async def broadcast_to_trip(
        self, trip_id: str, message: Dict[str, Any], exclude_user_id: Optional[str] = None
    ) -> None:
        if trip_id not in self.active_rooms:
            return
        dead_users = []
        for uid, ws in list(self.active_rooms[trip_id].items()):
            if exclude_user_id and uid == exclude_user_id:
                continue
            try:
                await ws.send_json(message)
            except Exception as exc:
                logger.warning("Failed to send ws message to user %s in trip %s: %s", uid, trip_id, exc)
                dead_users.append(uid)
        for du in dead_users:
            self.disconnect(trip_id, du)

    async def broadcast_event(
        self,
        trip_id: str,
        event_type: str,
        payload: Optional[Dict[str, Any]] = None,
        exclude_user_id: Optional[str] = None,
    ) -> None:
        """Broadcast a canonical event envelope to all connected clients in trip_id."""
        envelope = self.build_event(event_type, trip_id, payload)
        await self.broadcast_to_trip(trip_id, envelope, exclude_user_id=exclude_user_id)

    async def broadcast_ai_plan(
        self,
        trip_id: str,
        payload: Optional[Dict[str, Any]] = None,
        exclude_user_id: Optional[str] = None,
    ) -> None:
        """Emit both aiRecommendationReady and aiPlanGenerated per docs/PANCHAMI.md §0.1."""
        await self.broadcast_event(trip_id, "aiRecommendationReady", payload, exclude_user_id=exclude_user_id)
        await self.broadcast_event(trip_id, "aiPlanGenerated", payload, exclude_user_id=exclude_user_id)


ws_manager = ConnectionManager()

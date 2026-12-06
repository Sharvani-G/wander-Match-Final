"""In-memory fake domain services for Level 1 zero-dependency transport testing (docs/PANCHAMI.md §10.1–10.3)."""

from typing import Any, Dict, List, Optional


class FakeConsensusService:
    """In-memory fake implementing IDomainConsensusService for isolated transport testing."""

    def __init__(self) -> None:
        self.proposals: Dict[str, Dict[str, Any]] = {
            "prp_test_1": {
                "proposal_id": "prp_test_1",
                "slot_id": "slt_test_1",
                "version": 1,
                "status": "ACTIVE_VOTING",
                "yes_votes": 2,
                "no_votes": 0,
            }
        }
        self.clarifications: List[Dict[str, Any]] = []

    def check_and_expire_timer(self, db: Any, proposal_id: str) -> Dict[str, Any]:
        if proposal_id not in self.proposals:
            raise KeyError(f"Proposal {proposal_id} not found")
        return {
            "proposalId": proposal_id,
            "status": "CONFIRMED",
            "closedAt": "2026-10-29T12:00:00Z",
        }

    def reconcile_slot(self, db: Any, proposal_id: str) -> Dict[str, Any]:
        if proposal_id not in self.proposals:
            raise KeyError(f"Proposal {proposal_id} not found")
        return {"proposalId": proposal_id, "status": "IN_CONSENSUS", "round": 2}

    def submit_clarification(
        self,
        db: Any,
        slot_id: str,
        comment_id: str,
        user_id: str,
        text: str,
        version: int,
        token: str,
    ) -> Dict[str, Any]:
        if version != 1:
            raise ValueError("ERR_STALE_VERSION")
        record = {
            "status": "CLARIFICATION_ACCEPTED",
            "slotId": slot_id,
            "commentId": comment_id,
            "cycle": 1,
            "round": 1,
        }
        self.clarifications.append(record)
        return record


class FakeVotingService:
    """In-memory fake implementing IDomainVotingService for isolated transport testing."""

    def __init__(self) -> None:
        self.votes: Dict[str, Dict[str, Any]] = {}

    def cast_vote(
        self,
        db: Any,
        proposal_id: str,
        user_id: str,
        value: str,
        comment: Optional[str] = None,
        weight: float = 1.0,
    ) -> Dict[str, Any]:
        if value not in ("yes", "no"):
            raise ValueError("VAL_INVALID_VOTE_VALUE")
        if value == "no" and (not comment or not comment.strip()):
            raise ValueError("VAL_EMPTY_NO_COMMENT")
        key = f"{proposal_id}:{user_id}"
        record = {
            "vot_id": f"vot_fake_{len(self.votes) + 1}",
            "prp_id": proposal_id,
            "user_id": user_id,
            "value": value,
            "comment": comment,
            "cast_at": "2026-10-29T10:00:00Z",
        }
        self.votes[key] = record
        return record


class FakeTripService:
    """In-memory fake implementing IDomainTripService for isolated transport testing."""

    def __init__(self) -> None:
        self.trips: Dict[str, Dict[str, Any]] = {
            "trp_test_1": {
                "trpId": "trp_test_1",
                "title": "Kyoto Autumn Explorer",
                "destinationCityId": "cty_kyoto",
                "startDate": "2026-11-01",
                "endDate": "2026-11-07",
                "partySize": 4,
                "mode": "Mode NA",
                "status": "planning",
                "ownerId": "usr_test_panchami",
                "members": ["usr_test_panchami"],
            }
        }

    def list_user_trips(self, db: Any, user_id: str) -> List[Dict[str, Any]]:
        return [t for t in self.trips.values() if user_id in t["members"]]

    def get_trip_detail(self, db: Any, trip_id: str, user_id: str) -> Dict[str, Any]:
        if trip_id not in self.trips:
            raise KeyError(f"Trip {trip_id} not found")
        trip = self.trips[trip_id]
        if user_id not in trip["members"]:
            raise PermissionError("Not a member of trip")
        return trip

    def create_trip(self, db: Any, creator_user_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        trp_id = f"trp_fake_{len(self.trips) + 1}"
        trip = {
            "trpId": trp_id,
            **data,
            "ownerId": creator_user_id,
            "status": "draft" if data.get("saveAsDraft") else "planning",
            "members": [creator_user_id],
        }
        self.trips[trp_id] = trip
        return trip

    def publish_trip(self, db: Any, trip_id: str, user_id: str) -> Dict[str, Any]:
        trip = self.get_trip_detail(db, trip_id, user_id)
        if trip["ownerId"] != user_id:
            raise PermissionError("Only owner can publish")
        trip["status"] = "planning"
        return trip

    def is_user_authorized_member(self, db: Any, trip_id: str, user_id: str) -> bool:
        trip = self.trips.get(trip_id)
        return bool(trip and user_id in trip["members"])


class FakePhotoService:
    """In-memory fake implementing IDomainPhotoService for isolated transport testing."""

    def __init__(self) -> None:
        self.photos: Dict[str, Dict[str, Any]] = {}
        self.tags: Dict[str, List[Dict[str, Any]]] = {}
        self.candidate_embeddings: Dict[str, List[Dict[str, Any]]] = {}

    def get_candidate_member_embeddings(self, db: Any, trip_id: str) -> List[Dict[str, Any]]:
        return self.candidate_embeddings.get(trip_id, [])

    def save_uploaded_photo_record(
        self,
        db: Any,
        photo_id: str,
        trip_id: str,
        uploader_id: str,
        photo_url: str,
        initial_status: str = "pending",
    ) -> Dict[str, Any]:
        record = {
            "photo_id": photo_id,
            "trip_id": trip_id,
            "uploader_id": uploader_id,
            "photo_url": photo_url,
            "processing_status": initial_status,
        }
        self.photos[photo_id] = record
        return record

    def save_photo_tags_records(
        self,
        db: Any,
        photo_id: str,
        face_matches: List[Dict[str, Any]],
        final_status: str = "processed",
    ) -> List[Dict[str, Any]]:
        if photo_id in self.photos:
            self.photos[photo_id]["processing_status"] = final_status
        saved: List[Dict[str, Any]] = []
        for idx, match in enumerate(face_matches):
            saved.append(
                {
                    "pp_id": f"php_fake_{idx + 1}",
                    "photo_id": photo_id,
                    "user_id": match.get("user_id"),
                    "confidence": match.get("confidence", 0.0),
                    "box": match.get("box"),
                }
            )
        self.tags[photo_id] = saved
        return saved

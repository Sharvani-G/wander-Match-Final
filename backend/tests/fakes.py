"""In-memory fake domain services for Level 1 zero-dependency transport testing (docs/PANCHAMI.md §10.1–10.3)."""

from decimal import Decimal
from typing import Any, Dict, List, Optional


class DomainError(Exception):
    """Test mirror of Sharvani's DomainError base exception."""


class EntityNotFoundError(DomainError):
    pass


class UnauthorizedDomainActionError(DomainError):
    pass


class MandatoryCommentMissingError(DomainError):
    pass


class MalformedPayloadError(DomainError):
    pass


class VersionConflictError(DomainError):
    pass


class InvalidStateTransitionError(DomainError):
    pass


class IneligibleCandidateError(DomainError):
    pass


class ProposalScopeMismatchError(DomainError):
    pass


class FakeProposalService:
    """In-memory fake matching ProposalDomainService contract."""

    def __init__(self) -> None:
        self.proposals: Dict[str, Dict[str, Any]] = {}
        self.calls: List[Dict[str, Any]] = []
        self.raise_on_create: Optional[Exception] = None

    def create_slot_proposal(
        self,
        db: Any,
        itinerary_id: str,
        target_item_id: str,
        proposing_user_id: str,
        title: str,
        rationale: str,
        cost_delta: Decimal = Decimal("0.00"),
        currency: Optional[str] = None,
        entity_type: str = "poi",
        entity_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        self.calls.append(
            {
                "itinerary_id": itinerary_id,
                "target_item_id": target_item_id,
                "proposing_user_id": proposing_user_id,
                "title": title,
                "rationale": rationale,
                "cost_delta": cost_delta,
                "currency": currency,
                "entity_type": entity_type,
                "entity_id": entity_id,
            }
        )
        if self.raise_on_create is not None:
            raise self.raise_on_create
        prp_id = f"prp_fake_{len(self.proposals) + 1}"
        record = {
            "proposal_id": prp_id,
            "itinerary_id": itinerary_id,
            "target_item_id": target_item_id,
            "proposed_by_user_id": proposing_user_id,
            "title": title,
            "rationale": rationale,
            "cost_delta": f"{Decimal(str(cost_delta)):.2f}",
            "currency": currency or "USD",
            "consensus_cycle": 1,
            "status": "open",
            "action": "replace",
        }
        self.proposals[prp_id] = record
        return record

    def list_proposals_for_slot(
        self, db: Any, target_item_id: str, requesting_user_id: str
    ) -> List[Dict[str, Any]]:
        return [
            p for p in self.proposals.values() if p["target_item_id"] == target_item_id
        ]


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
        self.timer_responses: Dict[str, Dict[str, Any]] = {}
        self.timer_calls: List[Dict[str, Any]] = []
        self.raise_on_timer: Optional[Exception] = None

    def check_and_advance_slot_timer(
        self,
        db: Any,
        item_id: str,
        caller_user_id: Optional[str] = None,
        catalog_candidates: Optional[List[Dict[str, Any]]] = None,
        server_reconciliation_context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        self.timer_calls.append(
            {
                "item_id": item_id,
                "caller_user_id": caller_user_id,
            }
        )
        if self.raise_on_timer is not None:
            raise self.raise_on_timer
        if item_id in self.timer_responses:
            return dict(self.timer_responses[item_id])
        return {
            "status": "WINDOW_ACTIVE",
            "item_id": item_id,
            "closes_at": "2026-10-29T12:10:00+00:00",
            "current_round": 1,
        }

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
    """In-memory fake matching VotingDomainService contract (AC-VOT-02)."""

    def __init__(self) -> None:
        self.votes: Dict[str, Dict[str, Any]] = {}
        self.proposal_slots: Dict[str, str] = {"prp_test_1": "slt_test_1"}
        self.proposal_titles: Dict[str, str] = {"prp_test_1": "Test Proposal"}
        self.members: Optional[Dict[str, Dict[str, str]]] = None
        self.closed_slots: set[str] = set()
        self.calls: List[Dict[str, Any]] = []
        self.raise_on_vote: Optional[Exception] = None

    def cast_vote(
        self,
        db: Any,
        proposal_id: str,
        user_id: str,
        value: str,
        comment: Optional[str] = None,
    ) -> Dict[str, Any]:
        self.calls.append(
            {
                "proposal_id": proposal_id,
                "user_id": user_id,
                "value": value,
                "comment": comment,
            }
        )
        if self.raise_on_vote is not None:
            raise self.raise_on_vote

        val_clean = str(value).strip().lower()
        if val_clean not in ("yes", "no"):
            raise MalformedPayloadError("VAL_INVALID_VOTE_VALUE")
        normalized_comment = comment.strip() if comment else None
        if val_clean == "no" and not normalized_comment:
            raise MandatoryCommentMissingError("VAL_EMPTY_NO_COMMENT")

        if self.members is not None:
            member_info = self.members.get(user_id)
            if not member_info or member_info.get("status") != "active":
                raise UnauthorizedDomainActionError(
                    f"User '{user_id}' is not an active member"
                )
            if member_info.get("role") == "viewer":
                raise UnauthorizedDomainActionError(
                    f"User '{user_id}' has role 'viewer' and is not permitted to vote"
                )

        slot_id = self.proposal_slots.get(proposal_id, f"slot_for_{proposal_id}")
        if slot_id in self.closed_slots:
            raise InvalidStateTransitionError(
                f"Voting window has closed for slot '{slot_id}' (ERR_WINDOW_CLOSED)"
            )

        retracted_prior_yes = False
        if val_clean == "yes":
            # AC-VOT-02: retract prior active YES only on COMPETING proposals in same slot
            for key, existing in list(self.votes.items()):
                if (
                    existing["user_id"] == user_id
                    and existing["value"] == "yes"
                    and existing["proposal_id"] != proposal_id
                ):
                    existing_slot = self.proposal_slots.get(
                        existing["proposal_id"], f"slot_for_{existing['proposal_id']}"
                    )
                    if existing_slot == slot_id:
                        retracted_prior_yes = True
                        del self.votes[key]

        key = f"{proposal_id}:{user_id}"
        vote_id = self.votes[key]["vote_id"] if key in self.votes else f"vot_fake_{len(self.votes) + 1}"
        record = {
            "vote_id": vote_id,
            "proposal_id": proposal_id,
            "user_id": user_id,
            "value": val_clean,
            "comment": normalized_comment,
            "retracted_prior_yes": retracted_prior_yes,
            "retracted_competing_yes": retracted_prior_yes,
        }
        self.votes[key] = record
        return record

    def get_slot_votes_summary(
        self, db: Any, item_id: str, requesting_user_id: str
    ) -> Dict[str, Any]:
        proposals_summary: Dict[str, Dict[str, Any]] = {}
        for prp_id, slot_id in self.proposal_slots.items():
            if slot_id != item_id:
                continue
            prp_votes = [v for v in self.votes.values() if v["proposal_id"] == prp_id]
            yes_count = sum(1 for v in prp_votes if v["value"] == "yes")
            no_votes = [v for v in prp_votes if v["value"] == "no"]
            proposals_summary[prp_id] = {
                "title": self.proposal_titles.get(prp_id, prp_id),
                "status": "open",
                "yes_votes": yes_count,
                "no_votes": len(no_votes),
                "objections": [
                    {"user_id": v["user_id"], "comment": v["comment"]} for v in no_votes
                ],
            }
        return {
            "item_id": item_id,
            "total_proposals": len(proposals_summary),
            "proposals": proposals_summary,
        }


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

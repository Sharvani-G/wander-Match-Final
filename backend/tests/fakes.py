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


class ConsensusNotReachedError(DomainError):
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
        self.chat_override_calls: List[Dict[str, Any]] = []
        self.chat_override_responses: Dict[str, Dict[str, Any]] = {}
        self.raise_on_chat_override: Optional[Exception] = None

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

    def process_chat_unanimous_override(
        self,
        db: Any,
        item_id: str,
        proposed_item_data: Dict[str, Any],
        agreeing_user_ids: Optional[List[str]],
        expected_version: int,
        actor_user_id: str,
    ) -> Dict[str, Any]:
        self.chat_override_calls.append(
            {
                "item_id": item_id,
                "proposed_item_data": dict(proposed_item_data),
                "agreeing_user_ids": agreeing_user_ids,
                "expected_version": expected_version,
                "actor_user_id": actor_user_id,
            }
        )
        if self.raise_on_chat_override is not None:
            raise self.raise_on_chat_override
        if item_id in self.chat_override_responses:
            return dict(self.chat_override_responses[item_id])
        return {
            "status": "QUEUED_AS_PROPOSAL",
            "proposal_id": f"prp_chat_{len(self.chat_override_calls)}",
            "slot_id": item_id,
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
    """In-memory fake matching Sharvani's PhotoPersistenceService contract."""

    def __init__(self) -> None:
        self.photos: Dict[str, Dict[str, Any]] = {}
        self.tags: Dict[str, List[Dict[str, Any]]] = {}
        self.candidate_embeddings: Dict[str, List[Dict[str, Any]]] = {}
        self.active_members: Optional[Dict[str, set[str]]] = None
        self.raise_on_save: Optional[Exception] = None
        self.raise_on_candidates: Optional[Exception] = None
        self.raise_on_tags: Optional[Exception] = None
        self.raise_on_tags_by_status: Dict[str, Exception] = {}

    def get_candidate_member_embeddings(
        self,
        db: Any,
        trip_id: str,
        requesting_user_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        if self.raise_on_candidates is not None:
            raise self.raise_on_candidates
        if not trip_id:
            raise EntityNotFoundError("Trip ID must not be empty")
        if self.active_members is not None:
            if not requesting_user_id or requesting_user_id not in self.active_members.get(trip_id, set()):
                raise UnauthorizedDomainActionError(
                    f"User '{requesting_user_id}' is not an active member of trip '{trip_id}'"
                )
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
        if self.raise_on_save is not None:
            raise self.raise_on_save
        if initial_status != "pending":
            raise MalformedPayloadError(f"Invalid initial photo status: '{initial_status}'")
        if self.active_members is not None and uploader_id not in self.active_members.get(trip_id, set()):
            raise UnauthorizedDomainActionError(
                f"Uploader '{uploader_id}' is not an active member of trip '{trip_id}'"
            )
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
        if final_status in self.raise_on_tags_by_status:
            raise self.raise_on_tags_by_status[final_status]
        if self.raise_on_tags is not None:
            raise self.raise_on_tags
        if final_status not in ("processed", "failed"):
            raise MalformedPayloadError(f"Invalid final photo status '{final_status}'")
        if photo_id not in self.photos:
            raise EntityNotFoundError(f"Photo '{photo_id}' not found")

        photo = self.photos[photo_id]
        if photo["processing_status"] == "processed" and final_status == "failed":
            raise InvalidStateTransitionError(f"Stale failure rejected for photo '{photo_id}'")
        if photo["processing_status"] == "failed":
            if final_status == "failed":
                return []
            raise InvalidStateTransitionError(f"Photo '{photo_id}' is already in terminal 'failed' status")

        if final_status == "failed":
            photo["processing_status"] = "failed"
            return []

        deduped: Dict[str, float] = {}
        for idx, match in enumerate(face_matches or []):
            uid = match.get("user_id")
            if not uid or not str(uid).strip():
                raise MalformedPayloadError(f"Match item at index {idx} missing user_id")
            clean_uid = str(uid).strip()
            if self.active_members is not None and clean_uid not in self.active_members.get(photo["trip_id"], set()):
                raise UnauthorizedDomainActionError(
                    f"Matched user '{clean_uid}' is not an active member of trip '{photo['trip_id']}'"
                )
            if "confidence" not in match or match.get("confidence") is None or isinstance(match.get("confidence"), bool):
                raise MalformedPayloadError(f"Match item at index {idx} missing valid numeric confidence")
            conf = round(float(match["confidence"]), 3)
            if conf < 0.0 or conf > 1.0:
                raise MalformedPayloadError(f"Confidence at index {idx} out of [0.0, 1.0]")
            if clean_uid not in deduped or conf > deduped[clean_uid]:
                deduped[clean_uid] = conf

        if photo["processing_status"] == "processed":
            existing_tags = self.tags.get(photo_id, [])
            existing_norm = {t["user_id"]: round(float(t["confidence"]), 3) for t in existing_tags}
            if existing_norm == deduped:
                return sorted(existing_tags, key=lambda t: t["user_id"])
            raise InvalidStateTransitionError(
                f"Conflicting match completion for already processed photo '{photo_id}'"
            )

        photo["processing_status"] = "processed"
        saved: List[Dict[str, Any]] = []
        for idx, (uid, conf) in enumerate(deduped.items()):
            saved.append(
                {
                    "pp_id": f"php_fake_{idx + 1}",
                    "photo_id": photo_id,
                    "user_id": uid,
                    "confidence": conf,
                }
            )
        self.tags[photo_id] = saved
        return saved


class FakeFaceRecognitionAdapter:
    """In-memory fake for FaceRecognitionAdapter."""

    def __init__(self, result: Optional[Any] = None) -> None:
        from backend.app.adapters.face_recognition_adapter import DeepFaceMatchResult

        self.result = result or DeepFaceMatchResult(
            is_success=True,
            detected_faces_count=0,
            matched_count=0,
            unidentified_faces=False,
            tags=[],
            faces=[],
            folder="Scenery",
            status_code=200,
        )
        self.calls: List[Dict[str, Any]] = []

    async def match_photo(
        self,
        *,
        file_path: str,
        filename: str,
        content_type: str,
        trip_id: str,
        candidate_embeddings: List[Dict[str, Any]],
    ) -> Any:
        self.calls.append(
            {
                "file_path": file_path,
                "filename": filename,
                "content_type": content_type,
                "trip_id": trip_id,
                "candidate_embeddings": candidate_embeddings,
            }
        )
        return self.result

"""
Sharvani Phase 4 Defect Reproductions & Safety Regressions.
Reproduces the 3 independently demonstrated failures and additional static review defects:
1. MODE_A_TIMER -> AUTO_CONFIRMED (Mode A timer auto-confirming proposal without owner).
2. FORGED_CHAT -> OVERRIDDEN_CONFIRMED (Forged agreeing_user_ids confirmed without persisted evidence).
3. PROPOSAL_TITLE_CHANGE_SAME_HASH (Proposal content mutation ignored by state fingerprint).
4. Direct BRANCHED action from AI callback without verified authority.
5. Empty candidate list treated as early branching proof.
6. Null / stale proposal cycle admitted.
7. Incomplete restore snapshot accepted.
8. Restore with stale version accepted.
9. Unauthenticated / non-member caller accepted.
"""
import unittest
import uuid
from datetime import datetime, timezone, timedelta
from decimal import Decimal

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.app.models.base import Base
from backend.app.models.provided import Trip, TripMember, Itinerary, ItineraryItem, Proposal, Vote, User
from backend.app.models.additive import (
    SlotConsensus,
    Branch,
    BranchMember,
    RevisionHistory,
    SlotClarification
)
from backend.app.utils.clock import FrozenClock
from backend.app.services.consensus_service import (
    ConsensusDomainService,
    compute_state_fingerprint,
    get_slot_clarifications_payload,
    canonicalize_clarifications
)
from backend.app.services.voting_service import VotingDomainService
from backend.app.services.contracts import (
    UnauthorizedDomainActionError,
    VersionConflictError,
    IneligibleCandidateError,
    ConsensusNotReachedError,
    InvalidStateTransitionError,
    EarlyBranchingUnavailableError,
    EntityNotFoundError,
    MalformedPayloadError,
    ProposalScopeMismatchError
)


class TestPhase4DefectReproduction(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.SessionLocal = sessionmaker(bind=self.engine)
        self.db = self.SessionLocal()

        self.initial_time = datetime(2026, 11, 1, 12, 0, 0, tzinfo=timezone.utc)
        self.clock = FrozenClock(self.initial_time)
        self.consensus_service = ConsensusDomainService(clock=self.clock, window_duration=timedelta(minutes=10))
        self.voting_service = VotingDomainService(clock=self.clock, window_duration=timedelta(minutes=10))

        self.owner = User(user_id="usr_owner", email="owner@wander.test", display_name="Owner User")
        self.member1 = User(user_id="usr_m1", email="m1@wander.test", display_name="Member One")
        self.member2 = User(user_id="usr_m2", email="m2@wander.test", display_name="Member Two")
        self.outsider = User(user_id="usr_outsider", email="out@wander.test", display_name="Outsider")
        self.db.add_all([self.owner, self.member1, self.member2, self.outsider])
        self.db.commit()

    def tearDown(self):
        self.db.close()
        Base.metadata.drop_all(self.engine)

    def _setup_trip(self, mode: str = "Mode NA", suffix: str = ""):
        u_suffix = suffix or uuid.uuid4().hex[:6]
        trip = Trip(
            trip_id=f"trp_{mode.replace(' ', '_').lower()}_{u_suffix}",
            owner_user_id=self.owner.user_id,
            title=f"Test Trip {mode}",
            mode=mode,
            status="active",
            visibility="private"
        )
        self.db.add(trip)

        members = [
            TripMember(member_id=f"trm_{trip.trip_id}_{self.owner.user_id}", trip_id=trip.trip_id, user_id=self.owner.user_id, role="owner", status="active"),
            TripMember(member_id=f"trm_{trip.trip_id}_{self.member1.user_id}", trip_id=trip.trip_id, user_id=self.member1.user_id, role="editor", status="active"),
            TripMember(member_id=f"trm_{trip.trip_id}_{self.member2.user_id}", trip_id=trip.trip_id, user_id=self.member2.user_id, role="editor", status="active"),
        ]
        self.db.add_all(members)

        itinerary = Itinerary(
            itinerary_id=f"itn_{trip.trip_id}",
            trip_id=trip.trip_id,
            version=1,
            name="Main Itinerary"
        )
        self.db.add(itinerary)

        item = ItineraryItem(
            item_id=f"itm_{trip.trip_id}",
            itinerary_id=itinerary.itinerary_id,
            day_index=1,
            sort_order=1,
            item_type="activity",
            title="Baseline Master Activity",
            entity_type="poi",
            entity_id="poi_baseline",
            cost=Decimal("25.00"),
            currency="USD"
        )
        self.db.add(item)

        slot_con = SlotConsensus(
            consensus_id=f"slc_{trip.trip_id}",
            item_id=item.item_id,
            slot_status="IN_CONSENSUS",
            current_round=1,
            consensus_cycle=1,
            created_at=self.clock.now(),
            updated_at=self.clock.now()
        )
        self.db.add(slot_con)
        self.db.commit()

        return trip, itinerary, item, slot_con

    def _capture_slot_state(self, item_id: str, itinerary_id: str) -> dict:
        """Captures authoritative database state for invariant comparison."""
        self.db.expire_all()
        slot_con = self.db.query(SlotConsensus).filter(SlotConsensus.item_id == item_id).first()
        itinerary = self.db.query(Itinerary).filter(Itinerary.itinerary_id == itinerary_id).first()
        item = self.db.query(ItineraryItem).filter(ItineraryItem.item_id == item_id).first()
        branches = self.db.query(Branch).filter(Branch.item_id == item_id).all()
        branch_members = self.db.query(BranchMember).all()
        revisions = self.db.query(RevisionHistory).filter(RevisionHistory.item_id == item_id).all()
        proposals = self.db.query(Proposal).filter(Proposal.target_item_id == item_id).all()
        votes = self.db.query(Vote).all()

        return {
            "slot_status": slot_con.slot_status if slot_con else None,
            "current_round": slot_con.current_round if slot_con else None,
            "consensus_cycle": slot_con.consensus_cycle if slot_con else None,
            "lease_token": slot_con.lease_token if slot_con else None,
            "generation_attempts": slot_con.generation_attempts if slot_con else None,
            "itinerary_version": itinerary.version if itinerary else None,
            "item_title": item.title if item else None,
            "item_cost": item.cost if item else None,
            "item_currency": item.currency if item else None,
            "item_entity_id": getattr(item, "entity_id", None) if item else None,
            "branch_count": len(branches),
            "branch_member_count": len(branch_members),
            "revision_count": len(revisions),
            "revision_events": [r.snapshot_data.get("event") for r in revisions if r.snapshot_data],
            "proposal_statuses": {p.proposal_id: p.status for p in proposals},
            "vote_count": len(votes)
        }

    def _assert_state_unchanged(self, before: dict, after: dict):
        """Asserts zero mutations to authoritative state after rejected operation."""
        self.assertEqual(after["itinerary_version"], before["itinerary_version"], "Itinerary version must not change on rejection")
        self.assertEqual(after["slot_status"], before["slot_status"], "Slot status must not mutate on rejection")
        self.assertEqual(after["current_round"], before["current_round"], "Current round must not mutate on rejection")
        self.assertEqual(after["consensus_cycle"], before["consensus_cycle"], "Consensus cycle must not mutate on rejection")
        self.assertEqual(after["lease_token"], before["lease_token"], "Rollback preserves valid in-flight lease claim")
        self.assertEqual(after["generation_attempts"], before["generation_attempts"], "Generation attempts must not mutate on rejection")
        self.assertEqual(after["item_title"], before["item_title"], "Master item title must remain unchanged")
        self.assertEqual(after["item_cost"], before["item_cost"], "Master item cost must remain unchanged")
        self.assertEqual(after["item_currency"], before["item_currency"], "Master item currency must remain unchanged")
        self.assertEqual(after["item_entity_id"], before["item_entity_id"], "Master item entity_id must remain unchanged")
        self.assertEqual(after["branch_count"], 0, "Zero Branch rows must be created for target item")
        self.assertEqual(after["branch_member_count"], before["branch_member_count"], "Zero BranchMember rows created")
        self.assertEqual(after["revision_count"], before["revision_count"], "No RevisionHistory records added")
        for evt in after["revision_events"]:
            self.assertNotIn("BRANCH", str(evt).upper(), f"Rejection must not record branch event: {evt}")
        self.assertEqual(after["proposal_statuses"], before["proposal_statuses"], "Proposal statuses must remain unchanged")
        self.assertEqual(after["vote_count"], before["vote_count"], "Vote count must remain unchanged")

    def test_reproduce_01_mode_a_timer_must_not_auto_confirm(self):
        """
        REPRODUCTION 1: In Mode A, timer expiration MUST NOT auto-confirm proposal or mutate master item.
        Trip Admin retains sole binding authority in Mode A.
        """
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode A")

        proposal = Proposal(
            proposal_id="prp_mode_a_adv",
            itinerary_id=itinerary.itinerary_id,
            proposed_by_user_id=self.member1.user_id,
            action="ADVISORY_PROPOSAL",
            target_item_id=item.item_id,
            title="Advisory Proposal From Member",
            status="open",
            consensus_cycle=1,
            cost_delta=Decimal("0.00"),
            currency="USD",
            created_at=self.clock.now(),
            updated_at=self.clock.now()
        )
        self.db.add(proposal)
        slot_con.closes_at = self.clock.now() + timedelta(minutes=10)
        self.db.commit()

        # Advance past timer window
        self.clock.advance_minutes(15)

        # Non-owner calls timer evaluation
        res = self.consensus_service.check_and_advance_slot_timer(
            db=self.db,
            item_id=item.item_id,
            caller_user_id=self.member1.user_id
        )

        # In Mode A, this must NEVER return AUTO_CONFIRMED!
        self.assertNotEqual(res["status"], "AUTO_CONFIRMED", "Defect: Mode A timer auto-confirmed proposal without owner approval!")
        self.db.refresh(item)
        self.db.refresh(itinerary)
        self.assertEqual(item.title, "Baseline Master Activity", "Master item must remain unchanged")
        self.assertEqual(itinerary.version, 1, "Itinerary version must not increment without owner confirmation")

    def test_reproduce_02_forged_chat_agreement_must_fail(self):
        """
        REPRODUCTION 2: process_chat_unanimous_override must NOT accept caller-supplied agreeing_user_ids.
        Agreement must be proven by persisted active member actions (e.g. Vote records).
        Also, outsider caller must be rejected with UnauthorizedDomainActionError.
        """
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")

        # Outsider caller with forged user list claiming 100% agreement
        forged_list = [self.owner.user_id, self.member1.user_id, self.member2.user_id]

        # Outsider caller must be rejected
        with self.assertRaises(UnauthorizedDomainActionError):
            self.consensus_service.process_chat_unanimous_override(
                db=self.db,
                item_id=item.item_id,
                proposed_item_data={"title": "Forged Activity"},
                agreeing_user_ids=forged_list,
                expected_version=1,
                actor_user_id=self.outsider.user_id
            )

        # Even if called by member1, without persisted agreement proof, override cannot succeed
        with self.assertRaises((ConsensusNotReachedError, UnauthorizedDomainActionError)):
            self.consensus_service.process_chat_unanimous_override(
                db=self.db,
                item_id=item.item_id,
                proposed_item_data={"title": "Unverified Chat Idea"},
                agreeing_user_ids=forged_list,  # Claimed without persisted votes/records
                expected_version=1,
                actor_user_id=self.member1.user_id
            )

    def test_reproduce_03_proposal_content_change_must_change_fingerprint(self):
        """
        REPRODUCTION 3: Proposal title, cost_delta, entity_id change MUST change state_fingerprint.
        The fingerprint cannot merely hash proposal ID and status.
        """
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")

        p = Proposal(
            proposal_id="prp_fp_test",
            itinerary_id=itinerary.itinerary_id,
            proposed_by_user_id=self.owner.user_id,
            action="replace_item",
            target_item_id=item.item_id,
            title="Initial Title",
            entity_type="poi",
            entity_id="poi_1",
            cost_delta=Decimal("10.00"),
            currency="USD",
            rationale="Initial rationale",
            status="open",
            consensus_cycle=1,
            created_at=self.clock.now(),
            updated_at=self.clock.now()
        )
        self.db.add(p)
        self.db.commit()

        fp1 = compute_state_fingerprint(
            slot_proposals=[p],
            slot_votes=[],
            electorate_members={self.owner.user_id, self.member1.user_id},
            trip_mode="Mode NA"
        )

        # Mutate proposal title
        p.title = "Completely Changed Title"
        fp2 = compute_state_fingerprint(
            slot_proposals=[p],
            slot_votes=[],
            electorate_members={self.owner.user_id, self.member1.user_id},
            trip_mode="Mode NA"
        )

        self.assertNotEqual(fp1, fp2, "Defect: Changing proposal title did NOT change compute_state_fingerprint!")

    def test_reproduce_04_ai_callback_branched_action_without_authority_rejected(self):
        """
        REPRODUCTION 4: ai_result={'action': 'BRANCHED'} at round 1 without proof of irreconcilable
        hard constraints must be rejected. Phase 3 produces nonbinding partitions.
        """
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")
        slot_con.current_round = 1

        disp = self.consensus_service.start_async_reconciliation(self.db, item.item_id, requesting_user_id=self.owner.user_id)
        lease_token = disp["lease_token"]
        snapshot = disp["snapshot"]

        ai_result = {
            "action": "BRANCHED",
            "branches": [
                {"title": "Track A", "member_user_ids": [self.owner.user_id]},
                {"title": "Track B", "member_user_ids": [self.member1.user_id, self.member2.user_id]}
            ]
        }

        # Committing branch at round 1 without verified proof must fail
        with self.assertRaises(InvalidStateTransitionError):
            self.consensus_service.commit_reconciliation_result(
                db=self.db,
                item_id=item.item_id,
                lease_token=lease_token,
                snapshot=snapshot,
                ai_result=ai_result,
                initiating_user_id=self.owner.user_id
            )

    def test_reproduce_05_empty_catalog_is_not_early_branching_proof(self):
        """
        REPRODUCTION 5: catalog_candidates = [] must NOT be treated as mathematical proof of zero feasible candidates.
        It could be an empty search, provider failure, or query filter.
        """
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")
        slot_con.current_round = 1
        # Add proposal and cast NO vote while window is active
        p = Proposal(proposal_id="prp_empty_cat", itinerary_id=itinerary.itinerary_id, target_item_id=item.item_id,
                     proposed_by_user_id=self.owner.user_id, action="replace_item", title="P1", status="open",
                     consensus_cycle=1, cost_delta=Decimal("0.00"), currency="USD", created_at=self.clock.now())
        self.db.add(p)
        self.db.commit()
        self.voting_service.cast_vote(self.db, p.proposal_id, self.member1.user_id, "no", "Don't like it")

        # Now advance clock past 10-minute window
        self.clock.advance_minutes(11)

        res = self.consensus_service.check_and_advance_slot_timer(
            db=self.db,
            item_id=item.item_id,
            caller_user_id=self.member1.user_id,
            catalog_candidates=[]
        )
        self.assertNotEqual(res["status"], "EARLY_BRANCHED", "Defect: Empty catalog_candidates list was treated as proof of zero feasible activities!")

    # =========================================================================
    # REPAIR 1 REGRESSIONS: Single-Subject Chat Override Binding
    # =========================================================================

    def test_repair_1_split_votes_across_competing_proposals_rejected(self):
        """
        Split YES votes across different proposals must NOT be aggregated into unanimous agreement.
        Unanimity requires 100% of the active voting electorate to agree on ONE exact proposal.
        """
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")

        # Two competing open proposals on the same slot
        p_a = Proposal(
            proposal_id="prp_a",
            itinerary_id=itinerary.itinerary_id,
            target_item_id=item.item_id,
            proposed_by_user_id=self.owner.user_id,
            action="replace_item",
            title="Proposal A (Museum)",
            status="open",
            consensus_cycle=1,
            cost_delta=Decimal("10.00"),
            currency="USD",
            created_at=self.clock.now()
        )
        p_b = Proposal(
            proposal_id="prp_b",
            itinerary_id=itinerary.itinerary_id,
            target_item_id=item.item_id,
            proposed_by_user_id=self.member2.user_id,
            action="replace_item",
            title="Proposal B (Park)",
            status="open",
            consensus_cycle=1,
            cost_delta=Decimal("0.00"),
            currency="USD",
            created_at=self.clock.now()
        )
        self.db.add_all([p_a, p_b])
        self.db.commit()

        # Owner and Member1 vote YES on Proposal A
        self.voting_service.cast_vote(self.db, p_a.proposal_id, self.owner.user_id, "yes")
        self.voting_service.cast_vote(self.db, p_a.proposal_id, self.member1.user_id, "yes")

        # Member2 votes YES on Proposal B (split vote)
        self.voting_service.cast_vote(self.db, p_b.proposal_id, self.member2.user_id, "yes")

        # Caller asserts unanimous chat agreement for Proposal A with all 3 members
        with self.assertRaises(ConsensusNotReachedError):
            self.consensus_service.process_chat_unanimous_override(
                db=self.db,
                item_id=item.item_id,
                proposed_item_data={"proposal_id": "prp_a", "title": "Proposal A (Museum)"},
                agreeing_user_ids=[self.owner.user_id, self.member1.user_id, self.member2.user_id],
                expected_version=1,
                actor_user_id=self.owner.user_id
            )

        # Invariant checks: item, version, and slot status remain unchanged
        self.db.refresh(item)
        self.db.refresh(itinerary)
        self.db.refresh(slot_con)
        self.assertEqual(item.title, "Baseline Master Activity")
        self.assertEqual(itinerary.version, 1)
        self.assertEqual(slot_con.slot_status, "IN_CONSENSUS")

    def test_repair_1_caller_supplied_altered_content_rejected(self):
        """
        Caller cannot override a proposal with altered or arbitrary item data differing from persisted candidate.
        """
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")

        p = Proposal(
            proposal_id="prp_exact",
            itinerary_id=itinerary.itinerary_id,
            target_item_id=item.item_id,
            proposed_by_user_id=self.owner.user_id,
            action="replace_item",
            title="Beach Volleyball",
            status="open",
            consensus_cycle=1,
            cost_delta=Decimal("0.00"),
            currency="USD",
            created_at=self.clock.now()
        )
        self.db.add(p)
        self.db.commit()

        # All 3 vote YES on Beach Volleyball
        for u in [self.owner, self.member1, self.member2]:
            self.voting_service.cast_vote(self.db, p.proposal_id, u.user_id, "yes")

        # Caller attempts override claiming proposal_id "prp_exact", but alters title
        with self.assertRaises(MalformedPayloadError):
            self.consensus_service.process_chat_unanimous_override(
                db=self.db,
                item_id=item.item_id,
                proposed_item_data={"proposal_id": "prp_exact", "title": "Beach Volleyball VIP Lounge"},
                agreeing_user_ids=[self.owner.user_id, self.member1.user_id, self.member2.user_id],
                expected_version=1,
                actor_user_id=self.owner.user_id
            )

        self.db.refresh(item)
        self.db.refresh(itinerary)
        self.assertEqual(item.title, "Baseline Master Activity")
        self.assertEqual(itinerary.version, 1)

    def test_repair_1_unpersisted_change_queues_without_confirmation(self):
        """
        Partial or unpersisted chat suggestion queues as an open proposal and does NOT mutate master item.
        """
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")

        res = self.consensus_service.process_chat_unanimous_override(
            db=self.db,
            item_id=item.item_id,
            proposed_item_data={"title": "Fresh Chat Idea", "cost_delta": "5.00"},
            agreeing_user_ids=[self.owner.user_id, self.member1.user_id],  # partial (member2 absent)
            expected_version=1,
            actor_user_id=self.owner.user_id
        )

        self.assertEqual(res["status"], "QUEUED_AS_PROPOSAL")
        queued_prp_id = res["proposal_id"]

        # Proposal row created
        queued = self.db.query(Proposal).filter(Proposal.proposal_id == queued_prp_id).first()
        self.assertIsNotNone(queued)
        self.assertEqual(queued.title, "Fresh Chat Idea")
        self.assertEqual(queued.status, "open")

        # Master item and version untouched
        self.db.refresh(item)
        self.db.refresh(itinerary)
        self.assertEqual(item.title, "Baseline Master Activity")
        self.assertEqual(itinerary.version, 1)

    def test_repair_1_genuine_single_subject_unanimous_confirmed_and_idempotent(self):
        """
        When 100% of active electorate has voted YES on the same proposal, chat override confirms authoritatively.
        Subsequent retry is idempotent.
        """
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")

        p = Proposal(
            proposal_id="prp_unanimous",
            itinerary_id=itinerary.itinerary_id,
            target_item_id=item.item_id,
            proposed_by_user_id=self.owner.user_id,
            action="replace_item",
            title="Consensus Hiking",
            status="open",
            consensus_cycle=1,
            cost_delta=Decimal("15.00"),
            currency="USD",
            created_at=self.clock.now()
        )
        self.db.add(p)
        self.db.commit()

        # 100% of electorate votes YES
        for u in [self.owner, self.member1, self.member2]:
            self.voting_service.cast_vote(self.db, p.proposal_id, u.user_id, "yes")

        res = self.consensus_service.process_chat_unanimous_override(
            db=self.db,
            item_id=item.item_id,
            proposed_item_data={"proposal_id": "prp_unanimous", "title": "Consensus Hiking"},
            agreeing_user_ids=[self.owner.user_id, self.member1.user_id, self.member2.user_id],
            expected_version=1,
            actor_user_id=self.owner.user_id
        )
        self.assertEqual(res["status"], "CONFIRMED")
        self.assertEqual(res["itinerary_version"], 2)

        self.db.refresh(item)
        self.db.refresh(itinerary)
        self.db.refresh(slot_con)
        self.assertEqual(item.title, "Consensus Hiking")
        self.assertEqual(itinerary.version, 2)
        self.assertEqual(slot_con.slot_status, "CONFIRMED")

        # Duplicate retry is idempotent
        res_dup = self.consensus_service.process_chat_unanimous_override(
            db=self.db,
            item_id=item.item_id,
            proposed_item_data={"proposal_id": "prp_unanimous", "title": "Consensus Hiking"},
            agreeing_user_ids=[self.owner.user_id, self.member1.user_id, self.member2.user_id],
            expected_version=2,
            actor_user_id=self.owner.user_id
        )
        self.assertEqual(res_dup["status"], "ALREADY_CONFIRMED")
        self.assertTrue(res_dup.get("idempotent"))

    # =========================================================================
    # REPAIR 2 REGRESSIONS: Early Infeasibility Evidence & Round-Cap Conjunction
    # =========================================================================

    def test_repair_2_branching_requires_verified_complete_evidence(self):
        """
        AI callback claiming BRANCHED at round < 3 requires complete, untruncated catalog search
        with all candidates infeasible and hard constraint conflict.
        """
        branches = [
            {"title": "Track A", "member_user_ids": [self.owner.user_id]},
            {"title": "Track B", "member_user_ids": [self.member1.user_id, self.member2.user_id]}
        ]

        # Case A: Incomplete catalog search rejected
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")
        slot_con.current_round = 1
        disp = self.consensus_service.start_async_reconciliation(self.db, item.item_id, requesting_user_id=self.owner.user_id)
        with self.assertRaises(InvalidStateTransitionError):
            self.consensus_service.commit_reconciliation_result(
                db=self.db,
                item_id=item.item_id,
                lease_token=disp["lease_token"],
                snapshot=disp["snapshot"],
                ai_result={
                    "action": "BRANCHED",
                    "branches": branches,
                    "feasibility_evidence": {
                        "catalog_search_complete": False,  # Incomplete!
                        "is_catalog_truncated": False,
                        "all_candidates_infeasible": True,
                        "evaluated_candidates_count": 5,
                        "hard_constraints_conflict": True
                    }
                },
                initiating_user_id=self.owner.user_id
            )

        # Case B: Truncated catalog search rejected
        trip2, itinerary2, item2, slot_con2 = self._setup_trip(mode="Mode NA")
        slot_con2.current_round = 1
        disp2 = self.consensus_service.start_async_reconciliation(self.db, item2.item_id, requesting_user_id=self.owner.user_id)
        with self.assertRaises(InvalidStateTransitionError):
            self.consensus_service.commit_reconciliation_result(
                db=self.db,
                item_id=item2.item_id,
                lease_token=disp2["lease_token"],
                snapshot=disp2["snapshot"],
                ai_result={
                    "action": "BRANCHED",
                    "branches": branches,
                    "feasibility_evidence": {
                        "catalog_search_complete": True,
                        "is_catalog_truncated": True,  # Truncated!
                        "all_candidates_infeasible": True,
                        "evaluated_candidates_count": 5,
                        "hard_constraints_conflict": True
                    }
                },
                initiating_user_id=self.owner.user_id
            )

        # Case C: Zero evaluated candidates rejected
        trip3, itinerary3, item3, slot_con3 = self._setup_trip(mode="Mode NA")
        slot_con3.current_round = 1
        disp3 = self.consensus_service.start_async_reconciliation(self.db, item3.item_id, requesting_user_id=self.owner.user_id)
        with self.assertRaises(InvalidStateTransitionError):
            self.consensus_service.commit_reconciliation_result(
                db=self.db,
                item_id=item3.item_id,
                lease_token=disp3["lease_token"],
                snapshot=disp3["snapshot"],
                ai_result={
                    "action": "BRANCHED",
                    "branches": branches,
                    "feasibility_evidence": {
                        "catalog_search_complete": True,
                        "is_catalog_truncated": False,
                        "all_candidates_infeasible": True,
                        "evaluated_candidates_count": 0,  # Zero candidates!
                        "hard_constraints_conflict": True
                    }
                },
                initiating_user_id=self.owner.user_id
            )

        # Case D: Early branching prior to round cap is unavailable; caller evidence cannot authorize it
        trip4, itinerary4, item4, slot_con4 = self._setup_trip(mode="Mode NA")
        slot_con4.current_round = 1
        item4.item_type = "poi"
        item4.starts_at = datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc)
        item4.ends_at = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
        self.db.commit()

        disp4 = self.consensus_service.start_async_reconciliation(self.db, item4.item_id, requesting_user_id=self.owner.user_id)
        candidate4 = {
            "entity_id": "poi_expensive_test",
            "title": "Expensive Place",
            "item_type": "poi",
            "entity_type": "poi",
            "cost": "50.00",
            "cost_delta": "30.00",
            "currency": "USD",
            "evaluated_status": "INFEASIBLE"
        }
        evidence4 = {
            "item_id": item4.item_id,
            "itinerary_id": itinerary4.itinerary_id,
            "consensus_cycle": slot_con4.consensus_cycle,
            "state_fingerprint": disp4["snapshot"]["state_fingerprint"],
            "catalog_search_complete": True,
            "is_catalog_truncated": False,
            "all_candidates_infeasible": True,
            "evaluated_candidates_count": 1,
            "candidates": [candidate4],
            "hard_constraints_conflict": True,
            "trip_context": {
                "base_currency": "USD",
                "trip_date": "2026-11-01",
                "current_location": "loc_a",
                "next_location": "loc_b",
                "buffer_arrival_minutes": 5,
                "buffer_departure_minutes": 5,
                "trusted_catalog_candidates": {
                    "poi_expensive_test": {
                        "entity_id": "poi_expensive_test",
                        "title": "Expensive Place",
                        "entity_type": "poi",
                        "cost": Decimal("50.00"),
                        "currency": "USD",
                        "duration_minutes": 60
                    }
                },
                "bound_routing_evidence": {
                    "poi_expensive_test": {
                        "origin_location": "loc_a",
                        "destination_location": "loc_b",
                        "date": "2026-11-01",
                        "outbound_minutes": 10,
                        "return_minutes": 10,
                        "is_stale": False
                    }
                },
                "operating_hours": {
                    "poi_expensive_test": {
                        "timezone": "UTC",
                        "open_time": "08:00",
                        "close_time": "20:00"
                    }
                },
                "traveler_constraints": [
                    {
                        "traveler_user_id": self.member1.user_id,
                        "domain": "BUDGET",
                        "operator": "LESS_THAN_OR_EQUAL",
                        "value": "20.00",
                        "currency": "USD",
                        "constraint_type": "HARD_RESTRICTION"
                    }
                ]
            }
        }
        with self.assertRaises(EarlyBranchingUnavailableError):
            self.consensus_service.commit_reconciliation_result(
                db=self.db,
                item_id=item4.item_id,
                lease_token=disp4["lease_token"],
                snapshot=disp4["snapshot"],
                ai_result={
                    "action": "BRANCHED",
                    "branches": branches,
                    "feasibility_evidence": evidence4
                },
                initiating_user_id=self.owner.user_id
            )
        self.db.refresh(itinerary4)
        self.assertEqual(self.db.query(Branch).count(), 0)
        self.assertEqual(itinerary4.version, 1)

    def test_repair_2_round_3_open_window_cannot_branch(self):
        """
        Round-cap branching requires the voting window to actually be closed (current_round >= 3 AND now >= closes_at).
        If window is still active, branching is rejected.
        """
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")
        slot_con.current_round = 3
        slot_con.closes_at = self.clock.now() + timedelta(minutes=10)
        self.db.commit()

        branches = [
            {"title": "Track A", "member_user_ids": [self.owner.user_id]},
            {"title": "Track B", "member_user_ids": [self.member1.user_id, self.member2.user_id]}
        ]

        disp = self.consensus_service.start_async_reconciliation(self.db, item.item_id, requesting_user_id=self.owner.user_id)

        # Window still active: cannot commit round-cap branch
        with self.assertRaises(InvalidStateTransitionError):
            self.consensus_service.commit_reconciliation_result(
                db=self.db,
                item_id=item.item_id,
                lease_token=disp["lease_token"],
                snapshot=disp["snapshot"],
                ai_result={"action": "BRANCHED", "branches": branches},
                initiating_user_id=self.owner.user_id
            )

        # Advance past deadline
        self.clock.advance_minutes(11)

        # Acquire new lease and commit: now succeeds
        disp2 = self.consensus_service.start_async_reconciliation(self.db, item.item_id, requesting_user_id=self.owner.user_id)
        res = self.consensus_service.commit_reconciliation_result(
            db=self.db,
            item_id=item.item_id,
            lease_token=disp2["lease_token"],
            snapshot=disp2["snapshot"],
            ai_result={"action": "BRANCHED", "branches": branches},
            initiating_user_id=self.owner.user_id
        )
        self.assertEqual(res["status"], "COMMITTED")
        self.assertEqual(res["action"], "BRANCHED")

    # =========================================================================
    # REPAIR 3 REGRESSIONS: Full-State Restoration & Fail-Closed Snapshots
    # =========================================================================

    def test_repair_3_restore_missing_or_stale_expected_version_rejected(self):
        """
        restore_revision requires expected_version and fails closed on optimistic concurrency mismatch.
        """
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")

        # Setup valid restorable snapshot
        self.db.add(RevisionHistory(
            revision_id="rev_snap_1",
            item_id=item.item_id,
            version_number=1,
            snapshot_data={
                "snapshot_type": "RESTORABLE_ITEM_STATE",
                "item_state": {
                    "title": "Baseline Activity",
                    "entity_type": "poi",
                    "entity_id": "poi_1",
                    "cost": "25.00",
                    "currency": "USD",
                    "duration_minutes": 60
                }
            },
            created_by=self.owner.user_id,
            created_at=self.clock.now()
        ))
        self.db.commit()

        # Calling with mismatched expected_version raises VersionConflictError
        with self.assertRaises(VersionConflictError):
            self.consensus_service.restore_revision(
                db=self.db,
                item_id=item.item_id,
                target_version=1,
                expected_version=99,  # Mismatch (current is 1)
                actor_user_id=self.owner.user_id
            )

        self.db.refresh(itinerary)
        self.assertEqual(itinerary.version, 1)

    def test_repair_3_restore_legacy_or_malformed_snapshot_fails_closed(self):
        """
        Restoring an event-only audit record or incomplete snapshot fails closed with MalformedPayloadError.
        """
        # Case A: Only event-only audit snapshot
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")
        self.db.add(RevisionHistory(
            revision_id="rev_event_only",
            item_id=item.item_id,
            version_number=1,
            snapshot_data={
                "event": "BLENDED_PROPOSAL_PUBLISHED",
                "blended_plan": {"title": "Some Proposal"}
            },
            created_by=self.owner.user_id,
            created_at=self.clock.now()
        ))
        self.db.commit()

        with self.assertRaises(MalformedPayloadError):
            self.consensus_service.restore_revision(
                db=self.db,
                item_id=item.item_id,
                target_version=1,
                expected_version=1,
                actor_user_id=self.owner.user_id
            )

        self.db.refresh(itinerary)
        self.db.refresh(item)
        self.assertEqual(itinerary.version, 1)
        self.assertEqual(item.title, "Baseline Master Activity")

        # Case B: Incomplete snapshot missing entity_type, cost, currency
        trip2, itinerary2, item2, slot_con2 = self._setup_trip(mode="Mode NA")
        self.db.add(RevisionHistory(
            revision_id="rev_partial",
            item_id=item2.item_id,
            version_number=1,
            snapshot_data={
                "snapshot_type": "RESTORABLE_ITEM_STATE",
                "item_state": {
                    "title": "Title Only"
                }
            },
            created_by=self.owner.user_id,
            created_at=self.clock.now()
        ))
        self.db.commit()

        with self.assertRaises(MalformedPayloadError):
            self.consensus_service.restore_revision(
                db=self.db,
                item_id=item2.item_id,
                target_version=1,
                expected_version=1,
                actor_user_id=self.owner.user_id
            )

        self.db.refresh(itinerary2)
        self.db.refresh(item2)
        self.assertEqual(itinerary2.version, 1)
        self.assertEqual(item2.title, "Baseline Master Activity")

    def test_repair_3_full_state_restoration_monotonic_and_lease_invalidation(self):
        """
        Valid restorable snapshot restores all item attributes, monotonically increments itinerary version,
        increments consensus cycle, and clears active leases.
        """
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")

        # Snapshot at version 1
        self.db.add(RevisionHistory(
            revision_id="rev_v1_full",
            item_id=item.item_id,
            version_number=1,
            snapshot_data={
                "snapshot_type": "RESTORABLE_ITEM_STATE",
                "item_state": {
                    "title": "Restored Classical Concert",
                    "entity_type": "poi",
                    "entity_id": "poi_concert_99",
                    "cost": "45.00",
                    "currency": "EUR",
                    "duration_minutes": 120
                }
            },
            created_by=self.owner.user_id,
            created_at=self.clock.now()
        ))

        # Mutate item and bump version to 2
        item.title = "Temporary Alteration"
        item.cost = Decimal("999.00")
        itinerary.version = 2
        slot_con.consensus_cycle = 1
        slot_con.lease_token = "lease_in_flight"
        slot_con.lease_expires_at = self.clock.now() + timedelta(seconds=30)
        self.db.commit()

        # Restore version 1 at expected_version 2
        res = self.consensus_service.restore_revision(
            db=self.db,
            item_id=item.item_id,
            target_version=1,
            expected_version=2,
            actor_user_id=self.owner.user_id
        )

        self.assertEqual(res["status"], "RESTORED")
        self.assertEqual(res["new_version"], 3)
        self.assertEqual(res["restored_version"], 1)

        self.db.refresh(item)
        self.db.refresh(itinerary)
        self.db.refresh(slot_con)

        # All attributes restored
        self.assertEqual(item.title, "Restored Classical Concert")
        self.assertEqual(item.entity_type, "poi")
        self.assertEqual(item.entity_id, "poi_concert_99")
        self.assertEqual(item.cost, Decimal("45.00"))
        self.assertEqual(item.currency, "EUR")
        self.assertEqual(item.duration_minutes, 120)

        # Monotonic version and invalidated lease
        self.assertEqual(itinerary.version, 3)
        self.assertEqual(slot_con.consensus_cycle, 2)
        self.assertIsNone(slot_con.lease_token)
        self.assertIsNone(slot_con.lease_expires_at)

    # =========================================================================
    # REPAIR 4 REGRESSIONS: Durable Clarifications & Freshness Invalidation
    # =========================================================================

    def test_repair_4_submit_clarification_ownership_and_constraints(self):
        """
        submit_clarification:
        - Rejects callers who are not the author of the dissenting vote.
        - Rejects callers if the referenced vote was YES.
        - Upserts SlotClarification with extracted constraints and increments revision without bumping itinerary version.
        """
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")

        p = Proposal(
            proposal_id="prp_clar",
            itinerary_id=itinerary.itinerary_id,
            target_item_id=item.item_id,
            proposed_by_user_id=self.owner.user_id,
            action="replace_item",
            title="Long Trek",
            status="open",
            consensus_cycle=1,
            cost_delta=Decimal("0.00"),
            currency="USD",
            created_at=self.clock.now()
        )
        self.db.add(p)
        self.db.commit()

        # Member1 votes NO
        v_no = self.voting_service.cast_vote(self.db, p.proposal_id, self.member1.user_id, "no", "Too strenuous")
        # Member2 votes YES
        v_yes = self.voting_service.cast_vote(self.db, p.proposal_id, self.member2.user_id, "yes")

        # 1. Non-author cannot submit clarification on Member1's vote
        with self.assertRaises(UnauthorizedDomainActionError):
            self.consensus_service.submit_clarification(
                db=self.db,
                item_id=item.item_id,
                vote_id=v_no["vote_id"],
                user_id=self.member2.user_id,
                clarification_text="Trying to clarify for someone else",
                extracted_constraints=[{"category": "distance", "constraint_type": "max_walking_km", "value": 2}],
                expected_version=1
            )

        # 2. Author of YES vote cannot submit clarification
        with self.assertRaises((UnauthorizedDomainActionError, InvalidStateTransitionError)):
            self.consensus_service.submit_clarification(
                db=self.db,
                item_id=item.item_id,
                vote_id=v_yes["vote_id"],
                user_id=self.member2.user_id,
                clarification_text="Clarification on a YES vote not allowed",
                extracted_constraints=None,
                expected_version=1
            )

        # 3. Valid submission by dissenting author
        res1 = self.consensus_service.submit_clarification(
            db=self.db,
            item_id=item.item_id,
            vote_id=v_no["vote_id"],
            user_id=self.member1.user_id,
            clarification_text="I have knee pain, max walking 2 km",
            extracted_constraints=[{"category": "distance", "constraint_type": "max_walking_km", "value": 2}],
            expected_version=1
        )
        self.assertEqual(res1["status"], "CLARIFICATION_ACCEPTED")
        self.assertEqual(res1["revision"], 1)

        # Itinerary version remains 1 (slot clarification does not bump master itinerary)
        self.db.refresh(itinerary)
        self.assertEqual(itinerary.version, 1)

        # 4. Updating clarification increments revision to 2
        res2 = self.consensus_service.submit_clarification(
            db=self.db,
            item_id=item.item_id,
            vote_id=v_no["vote_id"],
            user_id=self.member1.user_id,
            clarification_text="Updated: max walking 1.5 km",
            extracted_constraints=[{"category": "distance", "constraint_type": "max_walking_km", "value": 1.5}],
            expected_version=1
        )
        self.assertEqual(res2["status"], "CLARIFICATION_ACCEPTED")
        self.assertEqual(res2["revision"], 2)

    def test_repair_4_clarification_invalidates_in_flight_ai_reconciliation(self):
        """
        Durable clarification submitted during in-flight inference mutates the state fingerprint,
        causing commit_reconciliation_result to discard the result as DISCARDED_STALE.
        """
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")

        p = Proposal(
            proposal_id="prp_stale_clar",
            itinerary_id=itinerary.itinerary_id,
            target_item_id=item.item_id,
            proposed_by_user_id=self.owner.user_id,
            action="replace_item",
            title="City Walk",
            status="open",
            consensus_cycle=1,
            cost_delta=Decimal("0.00"),
            currency="USD",
            created_at=self.clock.now()
        )
        self.db.add(p)
        self.db.commit()

        v = self.voting_service.cast_vote(self.db, p.proposal_id, self.member1.user_id, "no", "Too hot at noon")

        # 1. Start async reconciliation: snapshot captures pre-clarification state
        disp = self.consensus_service.start_async_reconciliation(self.db, item.item_id, requesting_user_id=self.owner.user_id)
        lease_token = disp["lease_token"]
        snapshot = disp["snapshot"]

        # 2. Concurrently, member submits durable clarification
        self.consensus_service.submit_clarification(
            db=self.db,
            item_id=item.item_id,
            vote_id=v["vote_id"],
            user_id=self.member1.user_id,
            clarification_text="Must be indoors with AC",
            extracted_constraints=[{"category": "environment", "constraint_type": "indoor", "value": True}],
            expected_version=1
        )

        # 3. AI callback attempts to commit result using the earlier snapshot
        commit_res = self.consensus_service.commit_reconciliation_result(
            db=self.db,
            item_id=item.item_id,
            lease_token=lease_token,
            snapshot=snapshot,
            ai_result={
                "action": "BLENDED",
                "blended_plan": {"title": "Outdoor Shade Walk", "cost_delta": "0.00"}
            },
            initiating_user_id=self.owner.user_id
        )

        # Commit must detect state fingerprint mismatch from clarification!
        self.assertEqual(commit_res["status"], "DISCARDED_STALE")

        # Audit entry recorded in revision history
        rev = self.db.query(RevisionHistory).filter(
            RevisionHistory.item_id == item.item_id
        ).order_by(RevisionHistory.created_at.desc()).first()
        self.assertIsNotNone(rev)
        self.assertEqual(rev.snapshot_data.get("event"), "STALE_AI_DISCARDED")

        # Master item remains baseline
        self.db.refresh(item)
        self.db.refresh(itinerary)
        self.assertEqual(item.title, "Baseline Master Activity")
        self.assertEqual(itinerary.version, 1)

    def test_repair_4_clarification_order_invariance(self):
        """
        canonicalize_clarifications produces deterministic output and identical hash
        regardless of DB row retrieval order.
        """
        c1 = {
            "vote_id": "vot_001",
            "user_id": "usr_m1",
            "clarification_id": "clr_001",
            "clarification_text": "Need vegan food",
            "extracted_constraints": {"diet": "vegan"},
            "revision": 1
        }
        c2 = {
            "vote_id": "vot_002",
            "user_id": "usr_m2",
            "clarification_id": "clr_002",
            "clarification_text": "Max budget $30",
            "extracted_constraints": {"max_cost": 30.0},
            "revision": 1
        }

        # Order 1: [c1, c2]
        canon1 = canonicalize_clarifications([c1, c2])
        # Order 2: [c2, c1]
        canon2 = canonicalize_clarifications([c2, c1])

        self.assertEqual(canon1, canon2, "canonicalize_clarifications must be order-invariant")

        # Fingerprint check with empty proposals/votes
        fp1 = compute_state_fingerprint([], [], {"usr_owner"}, "Mode NA", clarifications=canon1)
        fp2 = compute_state_fingerprint([], [], {"usr_owner"}, "Mode NA", clarifications=canon2)
        self.assertEqual(fp1, fp2, "compute_state_fingerprint must produce identical hash regardless of clarification input order")

    # =========================================================================
    # THREE REPRODUCED DEFECT REGRESSIONS (Pass 11 Follow-up)
    # =========================================================================

    # --- Defect 1: FABRICATED_EVIDENCE -> COMMITTED, BRANCHED ---

    def test_defect1_bare_fabricated_evidence_rejected_without_db_mutations(self):
        """
        DEFECT 1 REPRODUCTION:
        Callers supplying bare boolean flags (catalog_search_complete=True, all_candidates_infeasible=True)
        without candidate records must be rejected with InvalidStateTransitionError.
        Zero DB mutations: 0 branches created, itinerary version unchanged.
        """
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")
        slot_con.current_round = 1

        disp = self.consensus_service.start_async_reconciliation(self.db, item.item_id, requesting_user_id=self.owner.user_id)
        lease_token = disp["lease_token"]
        snapshot = disp["snapshot"]

        branches = [
            {"title": "Track A", "member_user_ids": [self.owner.user_id]},
            {"title": "Track B", "member_user_ids": [self.member1.user_id, self.member2.user_id]}
        ]

        with self.assertRaises(InvalidStateTransitionError):
            self.consensus_service.commit_reconciliation_result(
                db=self.db,
                item_id=item.item_id,
                lease_token=lease_token,
                snapshot=snapshot,
                ai_result={
                    "action": "BRANCHED",
                    "branches": branches,
                    "feasibility_evidence": {
                        "item_id": item.item_id,
                        "itinerary_id": itinerary.itinerary_id,
                        "consensus_cycle": slot_con.consensus_cycle,
                        "state_fingerprint": snapshot["state_fingerprint"],
                        "catalog_search_complete": True,
                        "is_catalog_truncated": False,
                        "all_candidates_infeasible": True,
                        "evaluated_candidates_count": 1,
                        # Missing candidates list!
                        "hard_constraints_conflict": True
                    }
                },
                initiating_user_id=self.owner.user_id
            )

        # Invariant checks: zero branch rows created, version remains 1, slot status remains in consensus
        self.db.refresh(slot_con)
        self.db.refresh(itinerary)
        self.db.refresh(item)
        self.assertEqual(self.db.query(Branch).count(), 0)
        self.assertEqual(itinerary.version, 1)
        self.assertEqual(slot_con.slot_status, "IN_CONSENSUS")

    def test_defect1_candidate_count_mismatch_rejected(self):
        """
        DEFECT 1 REPAIR / SAFE UNAVAILABILITY:
        Callback attempting early branching with mismatched candidate count payload
        is rejected at the early-branch authority boundary before evidence is trusted.
        Asserts EarlyBranchingUnavailableError with ERR_EARLY_BRANCHING_UNAVAILABLE and zero DB mutations.
        """
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")
        slot_con.current_round = 1

        disp = self.consensus_service.start_async_reconciliation(self.db, item.item_id, requesting_user_id=self.owner.user_id)
        candidate = {
            "entity_id": "poi_test",
            "title": "Test POI",
            "item_type": "poi",
            "cost_delta": "0.00",
            "currency": "USD"
        }

        before_state = self._capture_slot_state(item.item_id, itinerary.itinerary_id)

        with self.assertRaises(EarlyBranchingUnavailableError) as ctx:
            self.consensus_service.commit_reconciliation_result(
                db=self.db,
                item_id=item.item_id,
                lease_token=disp["lease_token"],
                snapshot=disp["snapshot"],
                ai_result={
                    "action": "BRANCHED",
                    "branches": [
                        {"title": "Track A", "member_user_ids": [self.owner.user_id]},
                        {"title": "Track B", "member_user_ids": [self.member1.user_id, self.member2.user_id]}
                    ],
                    "feasibility_evidence": {
                        "item_id": item.item_id,
                        "itinerary_id": itinerary.itinerary_id,
                        "consensus_cycle": slot_con.consensus_cycle,
                        "state_fingerprint": disp["snapshot"]["state_fingerprint"],
                        "catalog_search_complete": True,
                        "is_catalog_truncated": False,
                        "all_candidates_infeasible": True,
                        "evaluated_candidates_count": 5,  # Mismatch: claims 5, provided 1
                        "candidates": [candidate],
                        "hard_constraints_conflict": True
                    }
                },
                initiating_user_id=self.owner.user_id
            )
        self.assertIn("ERR_EARLY_BRANCHING_UNAVAILABLE", str(ctx.exception))

        after_state = self._capture_slot_state(item.item_id, itinerary.itinerary_id)
        self._assert_state_unchanged(before_state, after_state)

    def test_defect1_resource_binding_and_stale_fingerprint_rejected(self):
        """
        DEFECT 1 REPAIR:
        Feasibility evidence must strictly bind to item_id, itinerary_id, consensus_cycle,
        and current state_fingerprint.
        """
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")
        slot_con.current_round = 1

        disp = self.consensus_service.start_async_reconciliation(self.db, item.item_id, requesting_user_id=self.owner.user_id)
        candidate = {
            "entity_id": "poi_test",
            "title": "Test POI",
            "item_type": "poi",
            "cost_delta": "0.00",
            "currency": "USD"
        }
        branches = [
            {"title": "Track A", "member_user_ids": [self.owner.user_id]},
            {"title": "Track B", "member_user_ids": [self.member1.user_id, self.member2.user_id]}
        ]

        # Wrong item_id
        with self.assertRaises(InvalidStateTransitionError):
            self.consensus_service.commit_reconciliation_result(
                db=self.db,
                item_id=item.item_id,
                lease_token=disp["lease_token"],
                snapshot=disp["snapshot"],
                ai_result={
                    "action": "BRANCHED",
                    "branches": branches,
                    "feasibility_evidence": {
                        "item_id": "itm_foreign",
                        "itinerary_id": itinerary.itinerary_id,
                        "consensus_cycle": slot_con.consensus_cycle,
                        "state_fingerprint": disp["snapshot"]["state_fingerprint"],
                        "catalog_search_complete": True,
                        "is_catalog_truncated": False,
                        "all_candidates_infeasible": True,
                        "evaluated_candidates_count": 1,
                        "candidates": [candidate],
                        "hard_constraints_conflict": True
                    }
                },
                initiating_user_id=self.owner.user_id
            )

        # Wrong cycle
        with self.assertRaises(InvalidStateTransitionError):
            self.consensus_service.commit_reconciliation_result(
                db=self.db,
                item_id=item.item_id,
                lease_token=disp["lease_token"],
                snapshot=disp["snapshot"],
                ai_result={
                    "action": "BRANCHED",
                    "branches": branches,
                    "feasibility_evidence": {
                        "item_id": item.item_id,
                        "itinerary_id": itinerary.itinerary_id,
                        "consensus_cycle": 999,
                        "state_fingerprint": disp["snapshot"]["state_fingerprint"],
                        "catalog_search_complete": True,
                        "is_catalog_truncated": False,
                        "all_candidates_infeasible": True,
                        "evaluated_candidates_count": 1,
                        "candidates": [candidate],
                        "hard_constraints_conflict": True
                    }
                },
                initiating_user_id=self.owner.user_id
            )

    def test_defect1_feasible_and_uncertain_candidates_reject_early_branch(self):
        """
        DEFECT 1 REPAIR / SAFE UNAVAILABILITY:
        Callback attempting early branching with feasible/uncertain candidate payload
        is rejected at the early-branch authority boundary before evidence is trusted.
        Asserts EarlyBranchingUnavailableError with ERR_EARLY_BRANCHING_UNAVAILABLE and zero DB mutations.
        """
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")
        slot_con.current_round = 1
        item.item_type = "poi"
        item.starts_at = datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc)
        item.ends_at = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
        self.db.commit()

        disp = self.consensus_service.start_async_reconciliation(self.db, item.item_id, requesting_user_id=self.owner.user_id)
        branches = [
            {"title": "Track A", "member_user_ids": [self.owner.user_id]},
            {"title": "Track B", "member_user_ids": [self.member1.user_id, self.member2.user_id]}
        ]

        # Feasible candidate ($15 <= $20 limit)
        cand_feasible = {
            "entity_id": "poi_feasible",
            "title": "Affordable POI",
            "item_type": "poi",
            "cost": "15.00",
            "cost_delta": "-5.00",
            "currency": "USD"
        }
        evidence_feasible = {
            "item_id": item.item_id,
            "itinerary_id": itinerary.itinerary_id,
            "consensus_cycle": slot_con.consensus_cycle,
            "state_fingerprint": disp["snapshot"]["state_fingerprint"],
            "catalog_search_complete": True,
            "is_catalog_truncated": False,
            "all_candidates_infeasible": False,
            "evaluated_candidates_count": 1,
            "candidates": [cand_feasible],
            "hard_constraints_conflict": True,
            "trip_context": {
                "base_currency": "USD",
                "trip_date": "2026-11-01",
                "current_location": "loc_a",
                "next_location": "loc_b",
                "buffer_arrival_minutes": 5,
                "buffer_departure_minutes": 5,
                "trusted_catalog_candidates": {
                    "poi_feasible": {
                        "entity_id": "poi_feasible",
                        "title": "Affordable POI",
                        "entity_type": "poi",
                        "cost": Decimal("15.00"),
                        "currency": "USD",
                        "duration_minutes": 60
                    }
                },
                "bound_routing_evidence": {
                    "poi_feasible": {
                        "origin_location": "loc_a",
                        "destination_location": "loc_b",
                        "date": "2026-11-01",
                        "outbound_minutes": 10,
                        "return_minutes": 10,
                        "is_stale": False
                    }
                },
                "operating_hours": {
                    "poi_feasible": {
                        "timezone": "UTC",
                        "open_time": "08:00",
                        "close_time": "20:00"
                    }
                },
                "traveler_constraints": [
                    {
                        "traveler_user_id": self.member1.user_id,
                        "domain": "BUDGET",
                        "operator": "LESS_THAN_OR_EQUAL",
                        "value": "20.00",
                        "currency": "USD",
                        "constraint_type": "HARD_RESTRICTION"
                    }
                ]
            }
        }

        before_state = self._capture_slot_state(item.item_id, itinerary.itinerary_id)

        with self.assertRaises(EarlyBranchingUnavailableError) as ctx:
            self.consensus_service.commit_reconciliation_result(
                db=self.db,
                item_id=item.item_id,
                lease_token=disp["lease_token"],
                snapshot=disp["snapshot"],
                ai_result={"action": "BRANCHED", "branches": branches, "feasibility_evidence": evidence_feasible},
                initiating_user_id=self.owner.user_id
            )
        self.assertIn("ERR_EARLY_BRANCHING_UNAVAILABLE", str(ctx.exception))

        after_state = self._capture_slot_state(item.item_id, itinerary.itinerary_id)
        self._assert_state_unchanged(before_state, after_state)

    def test_reproduce_exact_fabricated_guide_zero_budget_rejected(self):
        """
        EXACT REPRODUCTION:
        Ordinary Mode NA slot in round 1 with dissent.
        Callback supplies action='BRANCHED' with fabricated guide candidate ($100.00)
        and trip_context containing fabricated candidate as trusted_catalog_candidates
        with fabricated hard budget limit of '0.00' for self.member1.user_id.
        Both public paths (reconciliation commit and timer evaluation with evidence)
        must reject fabricated authority with EarlyBranchingUnavailableError.
        Normal timer advance without evidence cleanly transitions to RECONCILIATION_REQUIRED.
        Zero DB mutations: 0 branches created, version unchanged.
        """
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")
        slot_con.current_round = 1
        item.item_type = "tour_guide"
        self.db.commit()

        # Dissenting vote to model active consensus cycle requiring reconciliation
        p = Proposal(
            proposal_id="prp_fab_guide",
            itinerary_id=itinerary.itinerary_id,
            target_item_id=item.item_id,
            proposed_by_user_id=self.owner.user_id,
            action="replace_item",
            title="Proposal Guide",
            status="open",
            consensus_cycle=1,
            created_at=self.clock.now()
        )
        self.db.add(p)
        self.db.commit()
        self.voting_service.cast_vote(self.db, p.proposal_id, self.member1.user_id, "no", "Too costly")

        disp = self.consensus_service.start_async_reconciliation(self.db, item.item_id, requesting_user_id=self.owner.user_id)
        lease_token = disp["lease_token"]
        snapshot = disp["snapshot"]

        branches = [
            {"title": "Track A", "member_user_ids": [self.owner.user_id]},
            {"title": "Track B", "member_user_ids": [self.member1.user_id, self.member2.user_id]}
        ]

        hostile_candidate = {
            "entity_id": "guide_fabricated_999",
            "title": "Fabricated Expensive Guide",
            "item_type": "tour_guide",
            "cost": "100.00",
            "cost_delta": "50.00",
            "currency": "USD"
        }
        hostile_evidence = {
            "item_id": item.item_id,
            "itinerary_id": itinerary.itinerary_id,
            "consensus_cycle": slot_con.consensus_cycle,
            "state_fingerprint": snapshot["state_fingerprint"],
            "catalog_search_complete": True,
            "is_catalog_truncated": False,
            "all_candidates_infeasible": True,
            "evaluated_candidates_count": 1,
            "candidates": [hostile_candidate],
            "hard_constraints_conflict": True,
            "trip_context": {
                "base_currency": "USD",
                "trusted_catalog_candidates": {
                    "guide_fabricated_999": {
                        "entity_id": "guide_fabricated_999",
                        "title": "Fabricated Expensive Guide",
                        "entity_type": "tour_guide",
                        "cost": Decimal("100.00"),
                        "currency": "USD"
                    }
                },
                "traveler_constraints": [
                    {
                        "traveler_user_id": self.member1.user_id,
                        "domain": "BUDGET",
                        "operator": "LESS_THAN_OR_EQUAL",
                        "value": "0.00",
                        "currency": "USD",
                        "constraint_type": "HARD_RESTRICTION"
                    }
                ]
            }
        }

        # Path 1: Commit reconciliation path
        before_state = self._capture_slot_state(item.item_id, itinerary.itinerary_id)
        with self.assertRaises(EarlyBranchingUnavailableError) as ctx:
            self.consensus_service.commit_reconciliation_result(
                db=self.db,
                item_id=item.item_id,
                lease_token=lease_token,
                snapshot=snapshot,
                ai_result={
                    "action": "BRANCHED",
                    "branches": branches,
                    "feasibility_evidence": hostile_evidence
                },
                initiating_user_id=self.owner.user_id
            )
        self.assertIn("ERR_EARLY_BRANCHING_UNAVAILABLE", str(ctx.exception))
        after_state = self._capture_slot_state(item.item_id, itinerary.itinerary_id)
        self._assert_state_unchanged(before_state, after_state)

        # Path 2: Timer path receiving caller-supplied feasibility evidence
        slot_con.closes_at = self.clock.now() - timedelta(minutes=1)
        self.db.commit()

        before_timer_state = self._capture_slot_state(item.item_id, itinerary.itinerary_id)
        with self.assertRaises(EarlyBranchingUnavailableError) as ctx2:
            self.consensus_service.check_and_advance_slot_timer(
                db=self.db,
                item_id=item.item_id,
                caller_user_id=self.owner.user_id,
                server_reconciliation_context={"feasibility_evidence": hostile_evidence}
            )
        self.assertIn("ERR_EARLY_BRANCHING_UNAVAILABLE", str(ctx2.exception))
        after_timer_state = self._capture_slot_state(item.item_id, itinerary.itinerary_id)
        self._assert_state_unchanged(before_timer_state, after_timer_state)

        # Path 3: Safe normal timer operation WITHOUT supplied authority evidence cleanly transitions to RECONCILIATION_REQUIRED
        normal_timer_res = self.consensus_service.check_and_advance_slot_timer(
            db=self.db,
            item_id=item.item_id,
            caller_user_id=self.owner.user_id
        )
        self.assertEqual(normal_timer_res["status"], "RECONCILIATION_REQUIRED")
        self.assertEqual(normal_timer_res["current_round"], 1)
        self.db.expire_all()
        self.assertEqual(self.db.query(Branch).count(), 0)
        itinerary_fresh = self.db.query(Itinerary).filter(Itinerary.itinerary_id == itinerary.itinerary_id).first()
        self.assertEqual(itinerary_fresh.version, 1)

    # --- Defect 2: ROUND3_NO_DEADLINE -> COMMITTED, BRANCHED ---

    def test_defect2_round3_no_deadline_exact_reproduction_rejected(self):
        """
        DEFECT 2 REPRODUCTION:
        A slot at current_round=3 with closes_at=None must NOT commit round-cap branching.
        Requires positive eligibility check (current_round >= 3 AND valid closed deadline).
        Assert zero DB mutations: 0 branches, version unchanged.
        """
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")
        slot_con.current_round = 3
        slot_con.closes_at = None
        self.db.commit()

        # Dissenting vote exists
        p = Proposal(
            proposal_id="prp_r3_nodd",
            itinerary_id=itinerary.itinerary_id,
            target_item_id=item.item_id,
            proposed_by_user_id=self.owner.user_id,
            action="replace_item",
            title="Proposal R3",
            status="open",
            consensus_cycle=1,
            created_at=self.clock.now()
        )
        self.db.add(p)
        self.db.commit()
        self.voting_service.cast_vote(self.db, p.proposal_id, self.member1.user_id, "no", "Dissent")
        # Explicitly ensure closes_at is None for the exact defect reproduction
        slot_con.closes_at = None
        self.db.commit()

        disp = self.consensus_service.start_async_reconciliation(self.db, item.item_id, requesting_user_id=self.owner.user_id)
        branches = [
            {"title": "Track A", "member_user_ids": [self.owner.user_id]},
            {"title": "Track B", "member_user_ids": [self.member1.user_id, self.member2.user_id]}
        ]

        with self.assertRaises(InvalidStateTransitionError) as ctx:
            self.consensus_service.commit_reconciliation_result(
                db=self.db,
                item_id=item.item_id,
                lease_token=disp["lease_token"],
                snapshot=disp["snapshot"],
                ai_result={"action": "BRANCHED", "branches": branches},
                initiating_user_id=self.owner.user_id
            )
        self.assertIn("Round-cap branching requires a valid persisted voting deadline", str(ctx.exception))

        # Zero DB mutations
        self.db.refresh(itinerary)
        self.assertEqual(self.db.query(Branch).count(), 0)
        self.assertEqual(itinerary.version, 1)

        # check_and_advance_slot_timer returns WINDOW_ACTIVE when closes_at is None
        timer_res = self.consensus_service.check_and_advance_slot_timer(
            db=self.db,
            item_id=item.item_id,
            caller_user_id=self.owner.user_id
        )
        self.assertEqual(timer_res["status"], "WINDOW_ACTIVE")

    def test_defect2_round3_deadline_boundaries_and_invalid_types(self):
        """
        DEFECT 2 REPAIR:
        Evaluates deadline boundaries (open vs exact vs past) and invalid timestamp types.
        """
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")
        slot_con.current_round = 3
        now = self.clock.now()
        branches = [
            {"title": "Track A", "member_user_ids": [self.owner.user_id]},
            {"title": "Track B", "member_user_ids": [self.member1.user_id, self.member2.user_id]}
        ]

        # 1. Open window (closes_at > now) -> rejected
        slot_con.closes_at = now + timedelta(minutes=5)
        self.db.commit()
        disp = self.consensus_service.start_async_reconciliation(self.db, item.item_id, requesting_user_id=self.owner.user_id)
        with self.assertRaises(InvalidStateTransitionError) as ctx:
            self.consensus_service.commit_reconciliation_result(
                db=self.db,
                item_id=item.item_id,
                lease_token=disp["lease_token"],
                snapshot=disp["snapshot"],
                ai_result={"action": "BRANCHED", "branches": branches},
                initiating_user_id=self.owner.user_id
            )
        self.assertIn("window is open until", str(ctx.exception))

        # 2. Closed window (closes_at <= now) -> succeeds
        slot_con.closes_at = now
        slot_con.lease_token = None
        slot_con.lease_expires_at = None
        slot_con.generation_attempts = 0
        self.db.commit()
        disp2 = self.consensus_service.start_async_reconciliation(self.db, item.item_id, requesting_user_id=self.owner.user_id)
        res = self.consensus_service.commit_reconciliation_result(
            db=self.db,
            item_id=item.item_id,
            lease_token=disp2["lease_token"],
            snapshot=disp2["snapshot"],
            ai_result={"action": "BRANCHED", "branches": branches},
            initiating_user_id=self.owner.user_id
        )
        self.assertEqual(res["status"], "COMMITTED")
        self.assertEqual(res["action"], "BRANCHED")
        self.assertEqual(res["itinerary_version"], 2)

    def test_defect2_round1_closed_window_does_not_round_cap_branch(self):
        """
        DEFECT 2 REPAIR:
        Round 1 with a closed deadline must advance to RECONCILIATION_REQUIRED,
        NOT automatically round-cap branch.
        """
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")
        slot_con.current_round = 1
        now = self.clock.now()

        p = Proposal(
            proposal_id="prp_r1_dissent",
            itinerary_id=itinerary.itinerary_id,
            target_item_id=item.item_id,
            proposed_by_user_id=self.owner.user_id,
            action="replace_item",
            title="Proposal R1",
            status="open",
            consensus_cycle=1,
            created_at=now
        )
        self.db.add(p)
        self.db.commit()
        self.voting_service.cast_vote(self.db, p.proposal_id, self.member1.user_id, "no", "Dissent R1")

        # Now set closed deadline after casting the dissenting vote
        slot_con.closes_at = now - timedelta(minutes=1)
        self.db.commit()

        timer_res = self.consensus_service.check_and_advance_slot_timer(
            db=self.db,
            item_id=item.item_id,
            caller_user_id=self.owner.user_id
        )
        self.assertEqual(timer_res["status"], "RECONCILIATION_REQUIRED")
        self.db.refresh(slot_con)
        self.assertEqual(slot_con.slot_status, "IN_CONSENSUS")
        self.assertIsNone(slot_con.closes_at)

    # --- Defect 3: NULL_RESTORE -> RESTORED (stale values retained) ---

    def test_defect3_exact_reproduction_explicit_nulls_erases_stale_values(self):
        """
        DEFECT 3 REPRODUCTION:
        Restoring a revision snapshot with explicit nulls for cost, currency, and entity_id
        must clear old values in the database, not retain stale values.
        """
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")

        # Setup initial state with populated cost, currency, and entity_id
        item.title = "Expensive Activity"
        item.cost = Decimal("25.00")
        item.currency = "USD"
        item.entity_id = "poi_expensive_old"
        self.db.commit()

        # Create a valid restorable revision snapshot where cost and currency are explicitly None
        rev_id = f"rev_{uuid.uuid4().hex[:12]}"
        snapshot_nulls = {
            "snapshot_type": "RESTORABLE_ITEM_STATE",
            "title": "Free Walking Tour",
            "item_type": "poi",
            "item_state": {
                "title": "Free Walking Tour",
                "item_type": "poi",
                "day_index": 0,
                "sort_order": 0,
                "entity_type": "poi",
                "entity_id": None,
                "cost": None,
                "currency": None,
                "duration_minutes": 45
            }
        }
        rev = RevisionHistory(
            revision_id=rev_id,
            item_id=item.item_id,
            version_number=1,
            snapshot_data=snapshot_nulls,
            created_by=self.owner.user_id,
            created_at=self.clock.now()
        )
        self.db.add(rev)
        self.db.commit()

        # Execute restore_revision targeting version 1
        res = self.consensus_service.restore_revision(
            db=self.db,
            item_id=item.item_id,
            target_version=1,
            expected_version=1,
            actor_user_id=self.owner.user_id
        )
        self.assertEqual(res["status"], "RESTORED")
        self.assertEqual(res["new_version"], 2)

        # Verify DB: old values (25.00 USD, poi_expensive_old) MUST BE ERASED
        self.db.refresh(item)
        self.db.refresh(itinerary)
        self.assertEqual(item.title, "Free Walking Tour")
        self.assertIsNone(item.cost, "Defect: Old cost 25.00 was retained instead of set to None")
        self.assertIsNone(item.currency, "Defect: Old currency USD was retained instead of set to None")
        self.assertIsNone(item.entity_id, "Defect: Old entity_id was retained instead of set to None")

        # Verify audit snapshot captures the restored null state
        latest_rev = self.db.query(RevisionHistory).filter(
            RevisionHistory.item_id == item.item_id
        ).order_by(RevisionHistory.version_number.desc()).first()
        self.assertIsNotNone(latest_rev)
        self.assertIsNone(latest_rev.snapshot_data["item_state"]["cost"])
        self.assertIsNone(latest_rev.snapshot_data["item_state"]["currency"])

        # Verify cycle timing was cleared
        self.db.refresh(slot_con)
        self.assertIsNone(slot_con.closes_at)
        self.assertIsNone(slot_con.first_no_at)
        self.assertEqual(slot_con.current_round, 1)

    def test_defect3_missing_cost_or_currency_key_fails_closed(self):
        """
        DEFECT 3 REPAIR:
        Missing required keys in snapshot fail closed with MalformedPayloadError.
        Invalid cost/currency combinations fail closed.
        """
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")

        # Missing "cost" key entirely
        rev1 = RevisionHistory(
            revision_id="rev_missing_cost",
            item_id=item.item_id,
            version_number=1,
            snapshot_data={
                "snapshot_type": "RESTORABLE_ITEM_STATE",
                "item_state": {
                    "title": "Valid Title",
                    "item_type": "poi",
                    "currency": "USD"
                    # "cost" missing!
                }
            },
            created_by=self.owner.user_id
        )
        self.db.add(rev1)
        self.db.commit()

        with self.assertRaises(MalformedPayloadError):
            self.consensus_service.restore_revision(
                db=self.db,
                item_id=item.item_id,
                target_version=1,
                expected_version=1,
                actor_user_id=self.owner.user_id
            )

        # Cost non-null but currency None
        rev2 = RevisionHistory(
            revision_id="rev_cost_without_curr",
            item_id=item.item_id,
            version_number=1,
            snapshot_data={
                "snapshot_type": "RESTORABLE_ITEM_STATE",
                "item_state": {
                    "title": "Valid Title",
                    "item_type": "poi",
                    "cost": "25.00",
                    "currency": None
                }
            },
            created_by=self.owner.user_id
        )
        self.db.add(rev2)
        self.db.commit()

        with self.assertRaises(MalformedPayloadError):
            self.consensus_service.restore_revision(
                db=self.db,
                item_id=item.item_id,
                target_version=1,
                expected_version=1,
                actor_user_id=self.owner.user_id
            )


if __name__ == "__main__":
    unittest.main()

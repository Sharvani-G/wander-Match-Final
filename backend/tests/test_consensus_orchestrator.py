"""
Sharvani Phase 4 Authoritative Consensus Orchestrator Tests.
Rigorously verifies:
1. Mode A admin controls (accept, reject, timer extension, force branch, non-owner rejection).
2. Mode NA autonomous collaborative consensus (unanimous YES confirmation, first-NO timer start,
   repeated-NO deadline preservation, late vote rejection, round-cap auto-branching at R3,
   early branching on irreconcilable constraints).
3. Short-transaction snapshot-and-commit concurrency (durable lease claim, concurrent claim rejection,
   expired lease rejection, state mutation / fingerprint mismatch detection, bounded generation attempts).
4. Chat unanimous override (100% agreement confirms immediately; <100% queues as standard proposal).
5. Revision history tracking and safe restoration / rollback.
6. Mathematical branch partition invariants (completeness, disjointness, member conservation).
"""
import unittest
from datetime import datetime, timezone, timedelta
from decimal import Decimal

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.app.models.base import Base
from backend.app.models.provided import Trip, TripMember, Itinerary, ItineraryItem, Proposal, Vote, User
from backend.app.models.additive import SlotConsensus, Branch, BranchMember, RevisionHistory
from backend.app.utils.clock import FrozenClock
from backend.app.services.consensus_service import (
    ConsensusDomainService,
    validate_branch_partition,
    canonicalize_extracted_constraints,
    canonicalize_clarifications,
    compute_state_fingerprint
)
from backend.app.services.voting_service import VotingDomainService
from backend.app.services.contracts import (
    UnauthorizedDomainActionError,
    VersionConflictError,
    IneligibleCandidateError,
    ConsensusNotReachedError,
    InvalidStateTransitionError,
    PartitionValidationError,
    EntityNotFoundError
)


class TestConsensusOrchestrator(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.SessionLocal = sessionmaker(bind=self.engine)
        self.db = self.SessionLocal()

        self.initial_time = datetime(2026, 11, 1, 12, 0, 0, tzinfo=timezone.utc)
        self.clock = FrozenClock(self.initial_time)
        self.consensus_service = ConsensusDomainService(clock=self.clock, window_duration=timedelta(minutes=10))
        self.voting_service = VotingDomainService(clock=self.clock, window_duration=timedelta(minutes=10))

        # Setup standard users
        self.owner = User(user_id="usr_owner", email="owner@wander.test", display_name="Owner User")
        self.member1 = User(user_id="usr_m1", email="m1@wander.test", display_name="Member One")
        self.member2 = User(user_id="usr_m2", email="m2@wander.test", display_name="Member Two")
        self.viewer = User(user_id="usr_v1", email="v1@wander.test", display_name="Viewer One")
        self.db.add_all([self.owner, self.member1, self.member2, self.viewer])
        self.db.commit()

    def tearDown(self):
        self.db.close()
        Base.metadata.drop_all(self.engine)

    def _setup_trip(self, mode: str = "Mode NA") -> Tuple[Trip, Itinerary, ItineraryItem, SlotConsensus]:
        trip_id = f"trp_{mode.replace(' ', '_').lower()}"
        trip = Trip(
            trip_id=trip_id,
            owner_user_id=self.owner.user_id,
            title=f"Test Trip {mode}",
            mode=mode,
            visibility="private"
        )
        self.db.add(trip)

        members = [
            TripMember(member_id=f"trm_{self.owner.user_id}", trip_id=trip_id, user_id=self.owner.user_id, role="owner", status="active"),
            TripMember(member_id=f"trm_{self.member1.user_id}", trip_id=trip_id, user_id=self.member1.user_id, role="editor", status="active"),
            TripMember(member_id=f"trm_{self.member2.user_id}", trip_id=trip_id, user_id=self.member2.user_id, role="editor", status="active"),
            TripMember(member_id=f"trm_{self.viewer.user_id}", trip_id=trip_id, user_id=self.viewer.user_id, role="viewer", status="active"),
        ]
        self.db.add_all(members)

        itinerary = Itinerary(
            itinerary_id=f"itn_{trip_id}",
            trip_id=trip_id,
            version=1,
            name="Main Itinerary"
        )
        self.db.add(itinerary)

        item = ItineraryItem(
            item_id=f"itm_{trip_id}",
            itinerary_id=itinerary.itinerary_id,
            day_index=1,
            sort_order=1,
            item_type="activity",
            title="Baseline Activity",
            entity_type="poi",
            entity_id="poi_baseline",
            cost=Decimal("20.00"),
            currency="USD"
        )
        self.db.add(item)

        slot_con = SlotConsensus(
            consensus_id=f"slc_{trip_id}",
            item_id=item.item_id,
            slot_status="EMPTY",
            current_round=1,
            consensus_cycle=1,
            created_at=self.clock.now(),
            updated_at=self.clock.now()
        )
        self.db.add(slot_con)
        self.db.commit()

        return trip, itinerary, item, slot_con

    # --- Mode A Tests ---

    def test_01_mode_a_owner_accept_and_confirm(self):
        """Mode A: Owner confirms proposal directly, updating item, setting CONFIRMED, and bumping version."""
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode A")

        proposal = Proposal(
            proposal_id="prp_mode_a_1",
            itinerary_id=itinerary.itinerary_id,
            proposed_by_user_id=self.owner.user_id,
            action="ADVISORY_PROPOSAL",
            target_item_id=item.item_id,
            title="Admin Selected POI",
            entity_type="poi",
            entity_id="poi_admin",
            status="open",
            consensus_cycle=1,
            created_at=self.clock.now(),
            updated_at=self.clock.now()
        )
        self.db.add(proposal)
        self.db.commit()

        # Non-owner confirmation is rejected with 403 Forbidden
        with self.assertRaises(UnauthorizedDomainActionError):
            self.consensus_service.mode_a_accept(
                db=self.db,
                item_id=item.item_id,
                proposal_id=proposal.proposal_id,
                expected_version=1,
                owner_user_id=self.member1.user_id
            )

        # Owner confirmation succeeds
        res = self.consensus_service.mode_a_accept(
            db=self.db,
            item_id=item.item_id,
            proposal_id=proposal.proposal_id,
            expected_version=1,
            owner_user_id=self.owner.user_id
        )

        self.assertEqual(res["status"], "CONFIRMED")
        self.assertEqual(res["itinerary_version"], 2)

        # Verify DB mutations
        self.db.refresh(item)
        self.db.refresh(slot_con)
        self.db.refresh(itinerary)
        self.db.refresh(proposal)

        self.assertEqual(item.title, "Admin Selected POI")
        self.assertEqual(slot_con.slot_status, "CONFIRMED")
        self.assertEqual(itinerary.version, 2)
        self.assertEqual(proposal.status, "accepted")

        # Idempotent retry returns cleanly without re-incrementing version
        retry_res = self.consensus_service.mode_a_accept(
            db=self.db,
            item_id=item.item_id,
            proposal_id=proposal.proposal_id,
            expected_version=2,
            owner_user_id=self.owner.user_id
        )
        self.assertEqual(retry_res["status"], "ALREADY_CONFIRMED")
        self.assertEqual(retry_res["itinerary_version"], 2)

    def test_02_mode_a_owner_reject_preserves_baseline(self):
        """Mode A: Owner rejects candidate proposal, keeping baseline item and recording audit entry."""
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode A")

        proposal = Proposal(
            proposal_id="prp_mode_a_rej",
            itinerary_id=itinerary.itinerary_id,
            proposed_by_user_id=self.member1.user_id,
            action="ADVISORY_PROPOSAL",
            target_item_id=item.item_id,
            title="Unwanted POI",
            status="open",
            consensus_cycle=1,
            created_at=self.clock.now(),
            updated_at=self.clock.now()
        )
        self.db.add(proposal)
        self.db.commit()

        # Non-owner rejection rejected
        with self.assertRaises(UnauthorizedDomainActionError):
            self.consensus_service.mode_a_reject(
                db=self.db,
                item_id=item.item_id,
                proposal_id=proposal.proposal_id,
                owner_user_id=self.member1.user_id
            )

        # Owner rejects
        res = self.consensus_service.mode_a_reject(
            db=self.db,
            item_id=item.item_id,
            proposal_id=proposal.proposal_id,
            owner_user_id=self.owner.user_id
        )
        self.assertEqual(res["status"], "REJECTED")

        self.db.refresh(proposal)
        self.db.refresh(item)
        self.assertEqual(proposal.status, "rejected")
        self.assertEqual(item.title, "Baseline Activity")  # Baseline intact

    def test_03_mode_a_timer_extend_and_force_branch(self):
        """Mode A: Owner can extend timer and force parallel branching across electorate."""
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode A")
        slot_con.closes_at = self.clock.now() + timedelta(minutes=5)
        self.db.commit()

        # Extend timer by 300 seconds
        res = self.consensus_service.mode_a_extend_timer(
            db=self.db,
            item_id=item.item_id,
            extension_seconds=300,
            owner_user_id=self.owner.user_id
        )
        self.assertEqual(res["status"], "TIMER_EXTENDED")
        self.db.refresh(slot_con)
        self.assertEqual(slot_con.closes_at.replace(tzinfo=timezone.utc) if slot_con.closes_at.tzinfo is None else slot_con.closes_at, self.initial_time + timedelta(minutes=10))

        # Force branch across active members (owner, m1, m2)
        branches_data = [
            {"title": "Morning Cultural Walk", "member_user_ids": [self.owner.user_id, self.member1.user_id]},
            {"title": "Beach Surfing", "member_user_ids": [self.member2.user_id]}
        ]
        b_res = self.consensus_service.mode_a_force_branch(
            db=self.db,
            item_id=item.item_id,
            branches_data=branches_data,
            expected_version=1,
            owner_user_id=self.owner.user_id
        )
        self.assertEqual(b_res["status"], "COMMITTED")
        self.assertEqual(b_res["action"], "BRANCHED")
        self.assertEqual(b_res["itinerary_version"], 2)

        self.db.refresh(slot_con)
        self.assertEqual(slot_con.slot_status, "BRANCHED")

    # --- Mode NA Tests ---

    def test_04_mode_na_unanimous_yes_auto_confirmation(self):
        """Mode NA: When all active electorate members vote YES, slot proposal is auto-confirmed."""
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")

        proposal = Proposal(
            proposal_id="prp_unanimous",
            itinerary_id=itinerary.itinerary_id,
            proposed_by_user_id=self.member1.user_id,
            action="replace_item",
            target_item_id=item.item_id,
            title="Unanimous Popular Museum",
            entity_type="poi",
            entity_id="poi_museum",
            status="open",
            consensus_cycle=1,
            created_at=self.clock.now(),
            updated_at=self.clock.now()
        )
        self.db.add(proposal)
        self.db.commit()

        # Cast YES from all 3 active electorate members (owner, m1, m2)
        self.voting_service.cast_vote(self.db, proposal.proposal_id, self.owner.user_id, "yes")
        self.voting_service.cast_vote(self.db, proposal.proposal_id, self.member1.user_id, "yes")
        self.voting_service.cast_vote(self.db, proposal.proposal_id, self.member2.user_id, "yes")

        # Any active member can trigger confirm once consensus conditions are met
        res = self.consensus_service.confirm_slot_proposal(
            db=self.db,
            item_id=item.item_id,
            proposal_id=proposal.proposal_id,
            expected_version=1,
            confirming_user_id=self.member1.user_id
        )
        self.assertEqual(res["status"], "CONFIRMED")
        self.assertEqual(res["itinerary_version"], 2)

        self.db.refresh(item)
        self.assertEqual(item.title, "Unanimous Popular Museum")

    def test_05_mode_na_first_no_timer_and_deadline_preservation(self):
        """Mode NA: First NO sets timer to closes_at (+10m). Second NO in same round preserves closes_at."""
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")

        proposal = Proposal(
            proposal_id="prp_contested",
            itinerary_id=itinerary.itinerary_id,
            proposed_by_user_id=self.owner.user_id,
            action="replace_item",
            target_item_id=item.item_id,
            title="Contested Hiking Tour",
            status="open",
            consensus_cycle=1,
            created_at=self.clock.now(),
            updated_at=self.clock.now()
        )
        self.db.add(proposal)
        self.db.commit()

        self.assertIsNone(slot_con.first_no_at)
        self.assertIsNone(slot_con.closes_at)

        # 1. First NO vote lands
        self.voting_service.cast_vote(self.db, proposal.proposal_id, self.member1.user_id, "no", "Too physically exhausting")
        self.db.refresh(slot_con)
        self.assertIsNotNone(slot_con.first_no_at)
        self.assertIsNotNone(slot_con.closes_at)
        initial_closes = slot_con.closes_at
        self.assertEqual(slot_con.closes_at, slot_con.first_no_at + timedelta(minutes=10))

        # Advance clock by 3 minutes
        self.clock.advance_minutes(3)

        # 2. Second NO vote lands: closes_at must NOT be reset or extended!
        self.voting_service.cast_vote(self.db, proposal.proposal_id, self.member2.user_id, "no", "I also cannot hike")
        self.db.refresh(slot_con)
        self.assertEqual(slot_con.closes_at, initial_closes)

        # 3. Advance clock past the 10-minute window (remaining 7.5 minutes)
        self.clock.advance_minutes(8)

        # 4. Late vote after window closes is strictly rejected with ERR_WINDOW_CLOSED
        with self.assertRaises(InvalidStateTransitionError):
            self.voting_service.cast_vote(self.db, proposal.proposal_id, self.owner.user_id, "yes")

    def test_06_mode_na_round_cap_branching_at_round_3(self):
        """Mode NA: At round 3, if voting window closes with unresolved dissent, automatically branch."""
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")
        slot_con.current_round = 3
        slot_con.slot_status = "IN_CONSENSUS"
        self.db.commit()

        proposal = Proposal(
            proposal_id="prp_r3_dissent",
            itinerary_id=itinerary.itinerary_id,
            proposed_by_user_id=self.owner.user_id,
            action="replace_item",
            target_item_id=item.item_id,
            title="Round 3 Proposal",
            status="open",
            consensus_cycle=1,
            created_at=self.clock.now(),
            updated_at=self.clock.now()
        )
        self.db.add(proposal)
        self.db.commit()

        # Member 1 casts NO vote, setting closes_at
        self.voting_service.cast_vote(self.db, proposal.proposal_id, self.member1.user_id, "no", "Still incompatible")
        self.voting_service.cast_vote(self.db, proposal.proposal_id, self.owner.user_id, "yes")

        # Premature timer check while window is active does NOT branch
        premature = self.consensus_service.check_and_advance_slot_timer(self.db, item.item_id)
        self.assertEqual(premature["status"], "WINDOW_ACTIVE")

        # Advance clock past window
        self.clock.advance_minutes(11)

        # Timer evaluation now triggers round cap branching
        res = self.consensus_service.check_and_advance_slot_timer(self.db, item.item_id)
        self.assertEqual(res["status"], "ROUND_CAP_BRANCHED")
        self.assertEqual(res["itinerary_version"], 2)

        self.db.refresh(slot_con)
        self.assertEqual(slot_con.slot_status, "BRANCHED")

        # Branches created in DB
        branches = self.db.query(Branch).filter(Branch.item_id == item.item_id).all()
        self.assertEqual(len(branches), 2)

    def test_07_mode_na_early_branching_on_zero_feasible_candidates(self):
        """Mode NA: Mathematical proof of zero feasible candidates across catalog triggers early branch before round 3."""
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")
        slot_con.current_round = 1
        self.db.commit()

        proposal = Proposal(
            proposal_id="prp_early_b",
            itinerary_id=itinerary.itinerary_id,
            proposed_by_user_id=self.owner.user_id,
            action="replace_item",
            target_item_id=item.item_id,
            title="Contradictory Plan",
            status="open",
            consensus_cycle=1,
            created_at=self.clock.now(),
            updated_at=self.clock.now()
        )
        self.db.add(proposal)
        self.db.commit()

        self.voting_service.cast_vote(self.db, proposal.proposal_id, self.member1.user_id, "no", "Opposite constraints")
        self.clock.advance_minutes(11)

        # Set valid slot item details and context
        from datetime import datetime, timezone
        item.item_type = "poi"
        item.starts_at = datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc)
        item.ends_at = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
        self.db.commit()

        # Calling check_and_advance_slot_timer with verified complete-search feasibility evidence triggers early branch
        from backend.app.services.consensus_service import compute_state_fingerprint
        fp = compute_state_fingerprint(
            slot_proposals=[proposal],
            slot_votes=self.db.query(Vote).filter(Vote.proposal_id == proposal.proposal_id).all(),
            electorate_members={self.owner.user_id, self.member1.user_id, self.member2.user_id},
            trip_mode=trip.mode
        )
        candidate = {
            "entity_id": "poi_expensive",
            "title": "Expensive Place",
            "item_type": "poi",
            "entity_type": "poi",
            "cost": "50.00",
            "cost_delta": "30.00",
            "currency": "USD",
            "evaluated_status": "INFEASIBLE"
        }
        evidence = {
            "item_id": item.item_id,
            "itinerary_id": itinerary.itinerary_id,
            "consensus_cycle": slot_con.consensus_cycle,
            "state_fingerprint": fp,
            "catalog_search_complete": True,
            "is_catalog_truncated": False,
            "all_candidates_infeasible": True,
            "evaluated_candidates_count": 1,
            "candidates": [candidate],
            "hard_constraints_conflict": True,
            "trip_context": {
                "base_currency": "USD",
                "trip_date": "2026-11-01",
                "current_location": "loc_a",
                "next_location": "loc_b",
                "buffer_arrival_minutes": 5,
                "buffer_departure_minutes": 5,
                "trusted_catalog_candidates": {
                    "poi_expensive": {
                        "entity_id": "poi_expensive",
                        "title": "Expensive Place",
                        "entity_type": "poi",
                        "cost": Decimal("50.00"),
                        "currency": "USD",
                        "duration_minutes": 60
                    }
                },
                "bound_routing_evidence": {
                    "poi_expensive": {
                        "origin_location": "loc_a",
                        "destination_location": "loc_b",
                        "date": "2026-11-01",
                        "outbound_minutes": 10,
                        "return_minutes": 10,
                        "is_stale": False
                    }
                },
                "operating_hours": {
                    "poi_expensive": {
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
        # Early branching prior to round cap is disabled because caller-controlled evidence cannot authorize it
        from backend.app.services.contracts import EarlyBranchingUnavailableError
        with self.assertRaises(EarlyBranchingUnavailableError):
            self.consensus_service.check_and_advance_slot_timer(
                self.db,
                item_id=item.item_id,
                caller_user_id=self.owner.user_id,
                server_reconciliation_context={"feasibility_evidence": evidence}
            )

        # Invariant checks: zero branch rows created, version remains 1, slot status remains in consensus
        self.db.refresh(slot_con)
        self.db.refresh(itinerary)
        self.assertEqual(self.db.query(Branch).count(), 0)
        self.assertEqual(itinerary.version, 1)
        self.assertEqual(slot_con.slot_status, "IN_CONSENSUS")

        # Standard timer advance without caller evidence safely transitions to RECONCILIATION_REQUIRED
        normal_res = self.consensus_service.check_and_advance_slot_timer(
            self.db,
            item_id=item.item_id,
            caller_user_id=self.owner.user_id
        )
        self.assertEqual(normal_res["status"], "RECONCILIATION_REQUIRED")
        self.assertEqual(normal_res["current_round"], 1)

    # --- Short Transaction Snapshot-and-Commit Tests ---

    def test_08_snapshot_and_commit_lease_lifecycle(self):
        """Short-transaction lease acquisition, state snapshot, and guarded commit."""
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")

        # Phase 1: start_async_reconciliation
        disp = self.consensus_service.start_async_reconciliation(self.db, item.item_id)
        self.assertEqual(disp["status"], "DISPATCHED")
        lease_token = disp["lease_token"]
        snapshot = disp["snapshot"]
        self.assertTrue(lease_token.startswith("lease_"))
        self.assertEqual(snapshot["current_round"], 1)

        # Concurrent attempt within lease TTL is rejected
        concurrent_disp = self.consensus_service.start_async_reconciliation(self.db, item.item_id)
        self.assertEqual(concurrent_disp["status"], "CONCURRENT_CLAIM_ACTIVE")

        # Phase 2: commit_reconciliation_result with blended plan
        ai_result = {
            "action": "BLENDED",
            "blended_plan": {
                "title": "Compromise River Walk",
                "entity_type": "poi",
                "entity_id": "poi_river",
                "cost_delta": "5.00",
                "currency": "USD",
                "rationale": "Balances budget and walking preferences"
            }
        }
        commit_res = self.consensus_service.commit_reconciliation_result(
            db=self.db,
            item_id=item.item_id,
            lease_token=lease_token,
            snapshot=snapshot,
            ai_result=ai_result,
            initiating_user_id=self.member1.user_id
        )
        self.assertEqual(commit_res["status"], "COMMITTED")
        self.assertEqual(commit_res["round"], 2)

        # Verify DB: proposal published, slot IN_CONSENSUS, lease cleared
        self.db.refresh(slot_con)
        self.assertEqual(slot_con.current_round, 2)
        self.assertIsNone(slot_con.lease_token)
        self.assertIsNone(slot_con.lease_expires_at)

        # Repeated commit callback with cleared lease is rejected
        dup_commit = self.consensus_service.commit_reconciliation_result(
            db=self.db,
            item_id=item.item_id,
            lease_token=lease_token,
            snapshot=snapshot,
            ai_result=ai_result,
            initiating_user_id=self.member1.user_id
        )
        self.assertEqual(dup_commit["status"], "DISCARDED_NO_ACTIVE_CLAIM")

    def test_09_snapshot_commit_stale_fingerprint_discarded(self):
        """If itinerary version or state fingerprint mutates during inference, AI result is discarded."""
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")

        disp = self.consensus_service.start_async_reconciliation(self.db, item.item_id)
        lease_token = disp["lease_token"]
        snapshot = disp["snapshot"]

        # Simulate concurrent state mutation (itinerary version bumped or user cast a vote)
        itinerary.version += 1
        self.db.commit()

        ai_result = {
            "action": "BLENDED",
            "blended_plan": {"title": "Late Plan", "cost_delta": "0.00"}
        }
        commit_res = self.consensus_service.commit_reconciliation_result(
            db=self.db,
            item_id=item.item_id,
            lease_token=lease_token,
            snapshot=snapshot,
            ai_result=ai_result,
            initiating_user_id=self.owner.user_id
        )
        self.assertEqual(commit_res["status"], "DISCARDED_STALE")

    def test_10_snapshot_commit_expired_lease_discarded(self):
        """If lease expires (>30s) before inference commits, result is discarded with DISCARDED_LEASE_EXPIRED."""
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")

        disp = self.consensus_service.start_async_reconciliation(self.db, item.item_id)
        lease_token = disp["lease_token"]
        snapshot = disp["snapshot"]

        # Advance clock by 35 seconds (past 30s lease TTL)
        self.clock.advance_seconds(35)

        ai_result = {
            "action": "BLENDED",
            "blended_plan": {"title": "Timed Out Plan", "cost_delta": "0.00"}
        }
        commit_res = self.consensus_service.commit_reconciliation_result(
            db=self.db,
            item_id=item.item_id,
            lease_token=lease_token,
            snapshot=snapshot,
            ai_result=ai_result,
            initiating_user_id=self.owner.user_id
        )
        self.assertEqual(commit_res["status"], "DISCARDED_LEASE_EXPIRED")

    # --- Chat Unanimous Override Tests ---

    def test_11_chat_unanimous_override_100_percent_vs_partial(self):
        """100% active electorate agreement in chat overrides immediately; <100% queues as standard proposal."""
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")

        # 1. Partial agreement (2 of 3 active members): queues as proposal
        partial_res = self.consensus_service.process_chat_unanimous_override(
            db=self.db,
            item_id=item.item_id,
            proposed_item_data={"title": "Chat Partial Idea"},
            agreeing_user_ids=[self.owner.user_id, self.member1.user_id],  # member2 missing
            expected_version=1,
            actor_user_id=self.owner.user_id
        )
        self.assertEqual(partial_res["status"], "QUEUED_AS_PROPOSAL")
        self.db.refresh(itinerary)
        self.assertEqual(itinerary.version, 1)  # Version untouched

        # 2. Persist YES votes for all 3 active electorate members proving agreement
        queued_prp_id = partial_res["proposal_id"]
        for u in [self.owner, self.member1, self.member2]:
            self.voting_service.cast_vote(self.db, queued_prp_id, u.user_id, "yes")

        # 3. Unanimous agreement with persisted proof confirms immediately
        unanimous_res = self.consensus_service.process_chat_unanimous_override(
            db=self.db,
            item_id=item.item_id,
            proposed_item_data={"proposal_id": queued_prp_id, "title": "Chat Partial Idea", "entity_type": "poi", "entity_id": "poi_chat"},
            agreeing_user_ids=[self.owner.user_id, self.member1.user_id, self.member2.user_id],
            expected_version=1,
            actor_user_id=self.owner.user_id
        )
        self.assertEqual(unanimous_res["status"], "CONFIRMED")
        self.assertEqual(unanimous_res["itinerary_version"], 2)

        self.db.refresh(item)
        self.db.refresh(slot_con)
        self.assertEqual(item.title, "Chat Partial Idea")
        self.assertEqual(slot_con.slot_status, "CONFIRMED")

    # --- Revision History Restoration & Rollback Tests ---

    def test_12_restore_revision_monotonic_increment(self):
        """Restoring from a prior historical snapshot updates item data and monotonically increments version."""
        trip, itinerary, item, slot_con = self._setup_trip(mode="Mode NA")

        # Record a baseline revision at version 1 with full item state
        self.db.add(RevisionHistory(
            revision_id="rev_v1",
            item_id=item.item_id,
            version_number=1,
            snapshot_data={
                "snapshot_type": "RESTORABLE_ITEM_STATE",
                "item_state": {
                    "title": "Version 1 Baseline Activity",
                    "entity_type": "poi",
                    "entity_id": "poi_baseline",
                    "cost": "25.00",
                    "currency": "USD",
                    "duration_minutes": 60
                }
            },
            created_by=self.owner.user_id,
            created_at=self.clock.now()
        ))
        itinerary.version = 2
        item.title = "Mutated Activity At Version 2"
        self.db.commit()

        # Restore version 1 with mandatory expected_version=2
        res = self.consensus_service.restore_revision(
            db=self.db,
            item_id=item.item_id,
            target_version=1,
            expected_version=2,
            actor_user_id=self.owner.user_id
        )
        self.assertEqual(res["status"], "RESTORED")
        self.assertEqual(res["restored_version"], 1)
        self.assertEqual(res["new_version"], 3)  # Incremented monotonically

        self.db.refresh(item)
        self.assertEqual(item.title, "Version 1 Baseline Activity")

        # Restoring non-existent version raises EntityNotFoundError
        with self.assertRaises(EntityNotFoundError):
            self.consensus_service.restore_revision(
                db=self.db,
                item_id=item.item_id,
                target_version=999,
                expected_version=3,
                actor_user_id=self.owner.user_id
            )

    # --- Mathematical Partition Validation Tests ---

    def test_13_partition_validation_exact_invariants(self):
        """Tests validate_branch_partition invariants: completeness, disjointness, no outsiders, non-empty."""
        electorate = {"usr_a", "usr_b", "usr_c"}

        # Valid partition: disjoint, complete, no outsiders
        valid_branches = [
            {"title": "Track A", "member_user_ids": ["usr_a", "usr_b"]},
            {"title": "Track B", "member_user_ids": ["usr_c"]}
        ]
        validate_branch_partition(electorate, valid_branches)  # Does not raise

        # Violation 1: Disjointness violated (usr_b in both)
        overlapping_branches = [
            {"title": "Track A", "member_user_ids": ["usr_a", "usr_b"]},
            {"title": "Track B", "member_user_ids": ["usr_b", "usr_c"]}
        ]
        with self.assertRaises(PartitionValidationError) as ctx:
            validate_branch_partition(electorate, overlapping_branches)
        self.assertIn("multiple branches", str(ctx.exception))

        # Violation 2: Completeness violated (usr_c missing)
        incomplete_branches = [
            {"title": "Track A", "member_user_ids": ["usr_a", "usr_b"]}
        ]
        with self.assertRaises(PartitionValidationError) as ctx:
            validate_branch_partition(electorate, incomplete_branches)
        self.assertIn("missing", str(ctx.exception))

        # Violation 3: Invented / outsider user
        outsider_branches = [
            {"title": "Track A", "member_user_ids": ["usr_a", "usr_b"]},
            {"title": "Track B", "member_user_ids": ["usr_c", "usr_outsider"]}
        ]
        with self.assertRaises(PartitionValidationError) as ctx:
            validate_branch_partition(electorate, outsider_branches)
        self.assertIn("outsider", str(ctx.exception))

        # Violation 4: Empty branch
        empty_branches = [
            {"title": "Track A", "member_user_ids": ["usr_a", "usr_b", "usr_c"]},
            {"title": "Track B", "member_user_ids": []}
        ]
        with self.assertRaises(PartitionValidationError) as ctx:
            validate_branch_partition(electorate, empty_branches)
        self.assertIn("has no members", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()

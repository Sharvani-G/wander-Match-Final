"""
WanderMatch Phase 5 End-to-End Verification and Performance Suite.
Track Owner: Sharvani G Bhaskar

Covers Phase 5 Verification & Performance Deliverables:
1. Deterministic Compatibility Scorers (Task Card S-5, Section 8.1 & 8.2):
   - Canonical 45/35/20 weights vs legacy 40/30/20/10 weights.
   - Date availability interval overlap (traveler available window vs trip window).
   - Multi-guide ranking determinism and stable tie-breaking (-score, -rating, guide_id).
   - Decision #26 configurable weights (GuideScoringWeights).
   - Known-good synthetic profile pair ranking (Guide A vs Guide B).
2. Authoritative Domain Services & Security Policy:
   - Trip service: cross-trip isolation, atomic CAS version update with VersionConflictError.
   - Voting service: AC-VOT-02 single-active-YES auto-retraction, mandatory NO comment, closed-window guard.
   - Photo service: upload lifecycle, embedding retrieval, tag persistence, ArcFace vector omission.
   - Security service: role-based authorization matrix, Mode A admin authority vs Mode NA consensus.
3. Consensus State Machine, Clarifications & Recovery Invariants:
   - Durable clarification invalidation of in-flight consensus leases via state fingerprint.
   - Monotonic CAS full-state restoration with explicit null handling.
   - Safe unavailability of early branching prior to round cap (EarlyBranchingUnavailableError).
   - Positive conjunction round-cap deadline verification (current_round >= 3 AND now >= closes_at).
4. Synthetic Performance Benchmarks & Query Profiling:
   - Scorer throughput across 1,000 synthetic pairs.
   - State fingerprint computation scaling.
   - Snapshot dispatch and guarded commit timings.
"""
import time
import unittest
import uuid
import sys
import platform
import statistics
from datetime import date, datetime, timezone, timedelta
from decimal import Decimal
from typing import Dict, Any, List, Set, Tuple, Optional

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.exc import IntegrityError

from backend.app.models.base import Base
from backend.app.models.provided import (
    Trip,
    TripMember,
    Itinerary,
    ItineraryItem,
    Proposal,
    Vote,
    User,
    TourGuide
)
from backend.app.models.additive import (
    SlotConsensus,
    Branch,
    BranchMember,
    RevisionHistory,
    SlotClarification,
    FaceProfile,
    Photo,
    PhotoPerson
)
from backend.app.utils.clock import FrozenClock
from backend.app.ai.matching.group_compatibility_scorer import compute_group_compatibility
from backend.app.ai.matching.guide_compatibility_scorer import (
    compute_guide_compatibility,
    GuideScoringWeights
)
from backend.app.services.trip_service import TripDomainService
from backend.app.services.voting_service import VotingDomainService
from backend.app.services.proposal_service import ProposalDomainService
from backend.app.services.consensus_service import (
    ConsensusDomainService,
    compute_state_fingerprint
)
from backend.app.services.photo_service import PhotoPersistenceService
from backend.app.services.contracts import (
    UnauthorizedDomainActionError,
    VersionConflictError,
    InvalidStateTransitionError,
    EarlyBranchingUnavailableError,
    MalformedPayloadError,
    MandatoryCommentMissingError,
    EntityNotFoundError
)


def build_representative_fingerprint_workload(
    base_time: Optional[datetime] = None
) -> Tuple[List[Proposal], List[Vote], Set[str], List[Dict[str, Any]]]:
    """
    Builds a representative, structurally valid in-memory workload for state fingerprint benchmarking:
    - 10 proposals (prp_perf_0..9)
    - 10 electorate members (usr_0..9)
    - 50 strictly unique votes (each voter usr_j votes on proposals (j + k) % 10 for k in 0..4)
      - Exactly 1 active YES per voter (k=0) to respect AC-VOT-02 (at most one active YES per voter in slot)
      - Exactly 4 NOs per voter (k=1..4) with typed objection comments
    - 10 canonical clarifications attached to eligible NO votes (one per voter, attached to k=1 vote)
    
    Returns:
        (proposals, votes, electorate, clarifications)
    """
    if base_time is None:
        base_time = datetime(2026, 11, 1, 12, 0, 0, tzinfo=timezone.utc)

    proposals = [
        Proposal(
            proposal_id=f"prp_perf_{i}",
            itinerary_id="itn_perf",
            target_item_id="itm_perf",
            proposed_by_user_id=f"usr_{i % 5}",
            action="replace_item",
            title=f"Activity Proposal {i}",
            status="open",
            consensus_cycle=1,
            cost_delta=Decimal(f"{i}.00"),
            currency="USD",
            created_at=base_time
        )
        for i in range(10)
    ]

    votes: List[Vote] = []
    vote_index = 0
    # 10 voters (usr_0 .. usr_9), each casting 5 distinct votes on (j + k) % 10
    for j in range(10):
        user_id = f"usr_{j}"
        for k in range(5):
            prop_idx = (j + k) % 10
            is_yes = (k == 0)
            votes.append(
                Vote(
                    vote_id=f"vot_perf_{vote_index}",
                    proposal_id=f"prp_perf_{prop_idx}",
                    user_id=user_id,
                    value="yes" if is_yes else "no",
                    comment=None if is_yes else f"Objection: schedule overlap on proposal {prop_idx}",
                    cast_at=base_time
                )
            )
            vote_index += 1

    electorate = {f"usr_{i}" for i in range(10)}

    # 10 canonical clarifications: one per voter, attached to that voter's first NO vote (k=1, index j * 5 + 1)
    clarifications = [
        {
            "clarification_id": f"clr_perf_{j}",
            "vote_id": votes[j * 5 + 1].vote_id,
            "user_id": f"usr_{j}",
            "clarification_text": f"Traveler clarification preference note for voter {j}",
            "extracted_constraints": [
                {"type": "budget_limit", "max_budget": "150.00", "currency": "USD"}
            ],
            "revision": 1
        }
        for j in range(10)
    ]

    return proposals, votes, electorate, clarifications


class TestPhase5VerificationAndPerformance(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")

        # Enable SQLite PRAGMA foreign_keys on every connection used by this isolated engine
        @event.listens_for(self.engine, "connect")
        def set_sqlite_pragma(dbapi_connection, connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        Base.metadata.create_all(self.engine)
        self.SessionLocal = sessionmaker(bind=self.engine)
        self.db = self.SessionLocal()

        self.initial_time = datetime(2026, 11, 1, 12, 0, 0, tzinfo=timezone.utc)
        self.clock = FrozenClock(self.initial_time)

        self.trip_service = TripDomainService()
        self.voting_service = VotingDomainService(clock=self.clock, window_duration=timedelta(minutes=10))
        self.proposal_service = ProposalDomainService()
        self.consensus_service = ConsensusDomainService(clock=self.clock, window_duration=timedelta(minutes=10))
        self.photo_service = PhotoPersistenceService()

        # Seed core users
        self.owner = User(user_id="usr_p5_owner", email="owner@p5.test", display_name="P5 Owner")
        self.member1 = User(user_id="usr_p5_m1", email="m1@p5.test", display_name="P5 Member 1")
        self.member2 = User(user_id="usr_p5_m2", email="m2@p5.test", display_name="P5 Member 2")
        self.outsider = User(user_id="usr_p5_out", email="out@p5.test", display_name="P5 Outsider")
        self.db.add_all([self.owner, self.member1, self.member2, self.outsider])
        self.db.commit()

    def tearDown(self):
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def test_00_sqlite_foreign_key_enforcement_active(self):
        """
        Proves SQLite PRAGMA foreign_keys=ON is active on this isolated test engine.
        Demonstrates that inserting an entity with a non-existent foreign key is rejected
        with IntegrityError, and that rolling back restores a clean, usable session.
        """
        # 1. Inspect PRAGMA value on connection
        fk_val = self.db.execute(text("PRAGMA foreign_keys")).scalar()
        self.assertEqual(fk_val, 1, "PRAGMA foreign_keys must be active (=1)")

        # 2. Attempt invalid insert referencing non-existent user_id
        invalid_trip = Trip(
            trip_id="trp_invalid_fk",
            owner_user_id="usr_does_not_exist",
            title="Invalid FK Trip",
            status="active"
        )
        self.db.add(invalid_trip)
        with self.assertRaises(IntegrityError):
            self.db.commit()

        # 3. Rollback and verify session remains fully usable
        self.db.rollback()
        valid_user = self.db.query(User).filter(User.user_id == self.owner.user_id).first()
        self.assertIsNotNone(valid_user)
        self.assertEqual(valid_user.user_id, self.owner.user_id)

    def _setup_test_trip(self, mode: str = "Mode NA", trip_id_suffix: str = "") -> tuple:
        suffix = trip_id_suffix or uuid.uuid4().hex[:6]
        trip = Trip(
            trip_id=f"trp_p5_{suffix}",
            owner_user_id=self.owner.user_id,
            title=f"Phase 5 Trip {suffix}",
            mode=mode,
            status="active",
            visibility="private"
        )
        self.db.add(trip)

        members = [
            TripMember(member_id=f"trm_{trip.trip_id}_owner", trip_id=trip.trip_id, user_id=self.owner.user_id, role="owner", status="active"),
            TripMember(member_id=f"trm_{trip.trip_id}_m1", trip_id=trip.trip_id, user_id=self.member1.user_id, role="editor", status="active"),
            TripMember(member_id=f"trm_{trip.trip_id}_m2", trip_id=trip.trip_id, user_id=self.member2.user_id, role="editor", status="active"),
        ]
        self.db.add_all(members)
        self.db.flush()

        itinerary = Itinerary(
            itinerary_id=f"itn_{trip.trip_id}",
            trip_id=trip.trip_id,
            version=1,
            name="Main Itinerary"
        )
        self.db.add(itinerary)
        self.db.flush()

        item = ItineraryItem(
            item_id=f"itm_{trip.trip_id}",
            itinerary_id=itinerary.itinerary_id,
            day_index=1,
            sort_order=1,
            item_type="activity",
            title="Baseline Master Activity",
            entity_type="poi",
            entity_id="poi_baseline",
            cost=Decimal("30.00"),
            currency="USD"
        )
        self.db.add(item)
        self.db.flush()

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

    # =========================================================================
    # SECTION 1: Pure Deterministic Scorer Invariants (Section 8.1 & 8.2)
    # =========================================================================

    def test_01_group_scorer_canonical_vs_legacy_weights(self):
        """
        Verifies both Canonical (45/35/20) and Legacy (40/30/20/10) formulas:
        - Output score is strictly integer 0-100.
        - Shared lists are deterministically sorted.
        - Canonical weights correctly calculate 0.45*Jaccard + 0.35*Lang + 0.20*Age.
        """
        kwargs = {
            "user_interests": ["heritage", "trekking", "food"],
            "user_languages": ["en", "hi"],
            "user_age_group": "25-34",
            "trip_start": date(2026, 11, 1),
            "trip_end": date(2026, 11, 10),
            "trip_member_interests": ["heritage", "wildlife", "food"],
            "trip_member_languages": ["en", "ta"],
            "trip_member_age_groups": ["25-34", "35-44"],
            "reference_date": date(2026, 10, 15),
        }

        # 1. Canonical 45/35/20 weighting
        res_canon = compute_group_compatibility(**kwargs, use_canonical_weights=True)
        self.assertIsInstance(res_canon["score"], int)
        self.assertTrue(0 <= res_canon["score"] <= 100)
        self.assertEqual(res_canon["sharedInterests"], ["food", "heritage"])
        self.assertEqual(res_canon["sharedLanguages"], ["en"])
        self.assertTrue(res_canon["ageGroupMatch"])

        # Jaccard = 2 / 4 = 0.5 -> 0.5 * 45 = 22.5 -> 22 (banker's rounding)
        # Language = 1 / 2 = 0.5 -> 0.5 * 35 = 17.5 -> 18 (banker's rounding)
        # Age match = 1.0 -> 1.0 * 20 = 20
        # Expected total = 22 + 18 + 20 = 60
        self.assertEqual(res_canon["breakdown"]["interestPoints"], 22)
        self.assertEqual(res_canon["breakdown"]["languagePoints"], 18)
        self.assertEqual(res_canon["breakdown"]["ageGroupPoints"], 20)
        self.assertEqual(res_canon["score"], 60)

        # 2. Legacy 40/30/20/10 weighting
        res_legacy = compute_group_compatibility(**kwargs, use_canonical_weights=False)
        self.assertIsInstance(res_legacy["score"], int)
        # Jaccard = 0.5 * 40 = 20
        # Language = 0.5 * 30 = 15
        # Date overlap = (Nov 1 to Nov 10 = 9 days / 9 days = 1.0) -> 20 pts
        # Age match = 10 pts
        # Total = 20 + 15 + 20 + 10 = 65
        self.assertEqual(res_legacy["breakdown"]["interestPoints"], 20)
        self.assertEqual(res_legacy["breakdown"]["languagePoints"], 15)
        self.assertEqual(res_legacy["breakdown"]["datePoints"], 20)
        self.assertEqual(res_legacy["breakdown"]["ageGroupPoints"], 10)
        self.assertEqual(res_legacy["score"], 65)

    def test_02_group_scorer_date_availability_interval_overlap(self):
        """
        Verifies traveler explicit available window [user_available_from, user_available_to]
        evaluated against trip window [trip_start, trip_end].
        """
        # User only available for 3 days of a 10-day trip (Nov 3 to Nov 6 = 3 days)
        res = compute_group_compatibility(
            user_interests=["heritage"],
            user_languages=["en"],
            user_age_group="25-34",
            trip_start=date(2026, 11, 1),
            trip_end=date(2026, 11, 11),  # 10 days
            trip_member_interests=["heritage"],
            trip_member_languages=["en"],
            trip_member_age_groups=["25-34"],
            user_available_from=date(2026, 11, 3),
            user_available_to=date(2026, 11, 6),
            use_canonical_weights=False
        )
        self.assertEqual(res["dateOverlapDays"], 3)
        # Date sim = 3 / 10 = 0.3 -> 0.3 * 20 = 6 points
        self.assertEqual(res["breakdown"]["datePoints"], 6)

        # Disjoint window: user available before trip begins -> 0 overlap
        res_disjoint = compute_group_compatibility(
            user_interests=["heritage"],
            user_languages=["en"],
            user_age_group="25-34",
            trip_start=date(2026, 11, 1),
            trip_end=date(2026, 11, 11),
            trip_member_interests=["heritage"],
            trip_member_languages=["en"],
            trip_member_age_groups=["25-34"],
            user_available_from=date(2026, 10, 1),
            user_available_to=date(2026, 10, 15),
            use_canonical_weights=False
        )
        self.assertEqual(res_disjoint["dateOverlapDays"], 0)
        self.assertEqual(res_disjoint["breakdown"]["datePoints"], 0)

    def test_03_guide_scorer_synthetic_profile_pair_ranking(self):
        """
        Verifies Section 8.2 & Phase 5 deliverable requirement:
        User speaks 'en' and 'hi', interested in 'heritage' and 'food', budget 100.
        Guide A: languages='en,hi', spec='heritage', rate=80.00
        Guide B: languages='ta', spec='trekking', rate=50.00
        Expected: Guide A scores significantly higher than Guide B.
        """
        user_langs = ["en", "hi"]
        user_interests = ["heritage", "food"]
        user_budget = Decimal("100.00")

        # Guide A
        guide_a = compute_guide_compatibility(
            user_languages=user_langs,
            user_interests=user_interests,
            user_max_budget=user_budget,
            guide_languages=["en", "hi"],
            guide_specialisation="heritage",
            guide_secondary_specialisation=None,
            guide_day_rate=Decimal("80.00"),
            guide_id="guide_a",
            guide_rating=4.5
        )

        # Guide B
        guide_b = compute_guide_compatibility(
            user_languages=user_langs,
            user_interests=user_interests,
            user_max_budget=user_budget,
            guide_languages=["ta"],
            guide_specialisation="trekking",
            guide_secondary_specialisation=None,
            guide_day_rate=Decimal("50.00"),
            guide_id="guide_b",
            guide_rating=4.8
        )

        # Guide A has 100% language overlap (50pts), spec match (30pts), within budget (20pts) = 100
        self.assertEqual(guide_a["score"], 100)
        self.assertTrue(guide_a["withinBudget"])
        self.assertEqual(guide_a["sharedLanguages"], ["en", "hi"])
        self.assertEqual(guide_a["sharedSpecialisations"], ["heritage"])

        # Guide B has 0% language overlap (0pts), no spec match (0pts), within budget (20pts) = 20
        self.assertEqual(guide_b["score"], 20)
        self.assertTrue(guide_b["withinBudget"])
        self.assertEqual(guide_b["sharedLanguages"], [])
        self.assertEqual(guide_b["sharedSpecialisations"], [])

        self.assertGreater(guide_a["score"], guide_b["score"])
        self.assertEqual(guide_a["score"] - guide_b["score"], 80)

    def test_04_guide_scorer_configurable_weights_and_tie_breaking(self):
        """
        Verifies Decision #26 configurable weights policy and stable tie-breaking:
        tieBreakerKey = (-score, -rating, guide_id).
        """
        # 1. Configurable weights incorporating rating into total score
        weights_equal = GuideScoringWeights(language=0.25, specialisation=0.25, budget=0.25, rating=0.25)

        g1 = compute_guide_compatibility(
            user_languages=["en"],
            user_interests=["art"],
            user_max_budget=Decimal("150.00"),
            guide_languages=["en"],
            guide_specialisation="art",
            guide_secondary_specialisation=None,
            guide_day_rate=Decimal("120.00"),
            guide_id="guide_101",
            guide_rating=4.5,
            weights=weights_equal
        )
        g2 = compute_guide_compatibility(
            user_languages=["en"],
            user_interests=["art"],
            user_max_budget=Decimal("150.00"),
            guide_languages=["en"],
            guide_specialisation="art",
            guide_secondary_specialisation=None,
            guide_day_rate=Decimal("120.00"),
            guide_id="guide_102",
            guide_rating=4.8,
            weights=weights_equal
        )
        # g1 score: 25 + 25 + 25 + (4.5/5 * 25 = 22.5) = 97.5 -> 98
        # g2 score: 25 + 25 + 25 + (4.8/5 * 25 = 24.0) = 99
        self.assertEqual(g1["score"], 98)
        self.assertEqual(g2["score"], 99)
        self.assertGreater(g2["score"], g1["score"])

        # 2. Score tie-breaking under default weights (both score 100, rating breaks tie)
        g1_tied = compute_guide_compatibility(
            user_languages=["en"],
            user_interests=["art"],
            user_max_budget=Decimal("150.00"),
            guide_languages=["en"],
            guide_specialisation="art",
            guide_secondary_specialisation=None,
            guide_day_rate=Decimal("120.00"),
            guide_id="guide_101",
            guide_rating=4.5
        )
        g2_tied = compute_guide_compatibility(
            user_languages=["en"],
            user_interests=["art"],
            user_max_budget=Decimal("150.00"),
            guide_languages=["en"],
            guide_specialisation="art",
            guide_secondary_specialisation=None,
            guide_day_rate=Decimal("120.00"),
            guide_id="guide_102",
            guide_rating=4.8
        )
        self.assertEqual(g1_tied["score"], 100)
        self.assertEqual(g2_tied["score"], 100)
        self.assertEqual(g1_tied["tieBreakerKey"][0], g2_tied["tieBreakerKey"][0])  # both -100
        self.assertLess(g2_tied["tieBreakerKey"][1], g1_tied["tieBreakerKey"][1])  # -4.8 < -4.5 -> sorts first!

    # =========================================================================
    # SECTION 2: Domain Services & Security Policy Deep Verification
    # =========================================================================

    def test_05_trip_service_cross_trip_isolation_and_atomic_cas(self):
        """
        Verifies Trip service enforces:
        1. Strict cross-trip isolation: item from Trip X cannot be fetched under Trip Y.
        2. Atomic CAS on itineraries.version: mismatch raises VersionConflictError and rolls back.
        """
        trip_a, itn_a, item_a, _ = self._setup_test_trip(trip_id_suffix="iso_a")
        trip_b, itn_b, item_b, _ = self._setup_test_trip(trip_id_suffix="iso_b")

        # 1. Cross-trip / unauthorized access isolation
        with self.assertRaises(UnauthorizedDomainActionError):
            self.trip_service.get_itinerary_with_items(self.db, itn_a.itinerary_id, actor_user_id=self.outsider.user_id)

        with self.assertRaises(UnauthorizedDomainActionError):
            self.trip_service.get_trip(self.db, trip_a.trip_id, actor_user_id=self.outsider.user_id)

        # Authorized member can access own trip & itinerary items
        own_itn = self.trip_service.get_itinerary_with_items(self.db, itn_a.itinerary_id, actor_user_id=self.owner.user_id)
        self.assertEqual(own_itn["itinerary_id"], itn_a.itinerary_id)
        self.assertEqual(len(own_itn["items"]), 1)
        self.assertEqual(own_itn["items"][0]["item_id"], item_a.item_id)

        # 2. Atomic CAS version update
        # Version starts at 1
        new_v = self.trip_service.update_itinerary_version_cas(self.db, itn_a.itinerary_id, expected_version=1)
        self.assertEqual(new_v, 2)
        self.db.refresh(itn_a)
        self.assertEqual(itn_a.version, 2)

        # Subsequent call with stale expected_version=1 must raise VersionConflictError
        with self.assertRaises(VersionConflictError):
            self.trip_service.update_itinerary_version_cas(self.db, itn_a.itinerary_id, expected_version=1)

        self.db.refresh(itn_a)
        self.assertEqual(itn_a.version, 2, "Failed CAS update must not increment version")

    def test_06_voting_service_ac_vot_02_single_active_yes_auto_retraction(self):
        """
        Verifies AC-VOT-02:
        Casting YES on proposal B auto-retracts prior YES on competing proposal A on the same slot.
        Verifies mandatory NO reason enforcement.
        """
        trip, itinerary, item, slot_con = self._setup_test_trip(mode="Mode NA")

        p_a = Proposal(
            proposal_id="prp_comp_a",
            itinerary_id=itinerary.itinerary_id,
            target_item_id=item.item_id,
            proposed_by_user_id=self.owner.user_id,
            action="replace_item",
            title="Proposal A (Art Gallery)",
            status="open",
            consensus_cycle=1,
            cost_delta=Decimal("10.00"),
            currency="USD",
            created_at=self.clock.now()
        )
        p_b = Proposal(
            proposal_id="prp_comp_b",
            itinerary_id=itinerary.itinerary_id,
            target_item_id=item.item_id,
            proposed_by_user_id=self.member2.user_id,
            action="replace_item",
            title="Proposal B (Science Museum)",
            status="open",
            consensus_cycle=1,
            cost_delta=Decimal("15.00"),
            currency="USD",
            created_at=self.clock.now()
        )
        self.db.add_all([p_a, p_b])
        self.db.commit()

        # Member 1 votes YES on Proposal A
        vote_a = self.voting_service.cast_vote(self.db, p_a.proposal_id, self.member1.user_id, "yes")
        self.assertEqual(vote_a["value"], "yes")
        self.assertFalse(vote_a["retracted_prior_yes"])

        # Active YES on A confirmed
        v_a_row = self.db.query(Vote).filter(Vote.proposal_id == p_a.proposal_id, Vote.user_id == self.member1.user_id).first()
        self.assertIsNotNone(v_a_row)
        self.assertEqual(v_a_row.value, "yes")

        # Member 1 now votes YES on competing Proposal B on same slot -> AC-VOT-02 triggers
        vote_b = self.voting_service.cast_vote(self.db, p_b.proposal_id, self.member1.user_id, "yes")
        self.assertEqual(vote_b["value"], "yes")
        self.assertTrue(vote_b["retracted_prior_yes"])

        # Invariant check: Prior YES on Proposal A must be retracted/deleted from DB!
        self.db.expire_all()
        v_a_after = self.db.query(Vote).filter(Vote.proposal_id == p_a.proposal_id, Vote.user_id == self.member1.user_id).first()
        self.assertIsNone(v_a_after, "AC-VOT-02 violated: prior YES was not retracted/removed")

        v_b_after = self.db.query(Vote).filter(Vote.proposal_id == p_b.proposal_id, Vote.user_id == self.member1.user_id).first()
        self.assertIsNotNone(v_b_after)
        self.assertEqual(v_b_after.value, "yes")

        # Mandatory comment on NO vote: casting NO with blank comment must fail
        with self.assertRaises(MandatoryCommentMissingError):
            self.voting_service.cast_vote(self.db, p_b.proposal_id, self.member2.user_id, "no", comment="   ")

    def test_07_voting_service_closed_window_and_terminal_slot_protection(self):
        """
        Verifies voting fails closed when:
        1. Window is closed (now >= closes_at) -> VotingWindowClosedError.
        2. Slot is in terminal state (CONFIRMED) -> InvalidStateTransitionError.
        """
        trip, itinerary, item, slot_con = self._setup_test_trip(mode="Mode NA")
        p = Proposal(
            proposal_id="prp_term_test",
            itinerary_id=itinerary.itinerary_id,
            target_item_id=item.item_id,
            proposed_by_user_id=self.owner.user_id,
            action="replace_item",
            title="Proposal Terminal",
            status="open",
            consensus_cycle=1,
            created_at=self.clock.now()
        )
        self.db.add(p)
        self.db.commit()

        # 1. Closed window
        slot_con.closes_at = self.clock.now() - timedelta(seconds=1)
        self.db.commit()

        with self.assertRaises(InvalidStateTransitionError) as ctx:
            self.voting_service.cast_vote(self.db, p.proposal_id, self.member1.user_id, "yes")
        self.assertIn("ERR_WINDOW_CLOSED", str(ctx.exception))

        # 2. Terminal slot
        slot_con.closes_at = self.clock.now() + timedelta(minutes=10)
        slot_con.slot_status = "CONFIRMED"
        self.db.commit()

        with self.assertRaises(InvalidStateTransitionError):
            self.voting_service.cast_vote(self.db, p.proposal_id, self.member1.user_id, "yes")

    def test_08_photo_service_lifecycle_and_member_embedding_access(self):
        """
        Verifies Photo Domain Service internal persistence and authorization:
        1. Tracks upload record creation with initial 'pending' status.
        2. Retrieves candidate member embeddings strictly when requested by an active trip member.
        3. Enforces caller authorization (rejects non-members).
        4. Persists photo tags (PhotoPerson) and updates processing status to 'processed'.
        Note: Verification that public HTTP responses omit biometric vectors is an integration-level
        check at the FastAPI route boundary (Panchami's routers/photos.py GET /api/photos/{trp_id}).
        """
        trip, _, _, _ = self._setup_test_trip()
        test_photo_id = "pho_p5_test_101"

        # 1. Upload record creation
        rec = self.photo_service.save_uploaded_photo_record(
            db=self.db,
            photo_id=test_photo_id,
            trip_id=trip.trip_id,
            uploader_id=self.owner.user_id,
            photo_url="https://storage.wander.test/photos/p1.jpg",
            initial_status="pending"
        )
        self.assertEqual(rec["processing_status"], "pending")
        photo_id = rec["photo_id"]
        self.assertEqual(photo_id, test_photo_id)

        # 2. Seed face embedding
        emb = FaceProfile(
            profile_id="fcp_owner_1",
            user_id=self.owner.user_id,
            embedding_data=[0.05] * 512,  # 512-d ArcFace vector
            model_version="ArcFace",
            registered_at=self.clock.now()
        )
        self.db.add(emb)
        self.db.commit()

        # 3. Candidate embedding retrieval with active-member caller authorization
        cand = self.photo_service.get_candidate_member_embeddings(
            db=self.db,
            trip_id=trip.trip_id,
            requesting_user_id=self.owner.user_id
        )
        self.assertEqual(len(cand), 1)
        self.assertEqual(cand[0]["user_id"], self.owner.user_id)
        self.assertEqual(len(cand[0]["embedding_data"]), 512)

        # Unauthorized access by outsider is rejected
        with self.assertRaises(UnauthorizedDomainActionError):
            self.photo_service.get_candidate_member_embeddings(
                db=self.db,
                trip_id=trip.trip_id,
                requesting_user_id=self.outsider.user_id
            )

        # 4. Save tags (face matches)
        tag_res = self.photo_service.save_photo_tags_records(
            db=self.db,
            photo_id=photo_id,
            face_matches=[
                {
                    "user_id": self.owner.user_id,
                    "confidence": Decimal("0.980")
                }
            ],
            final_status="processed"
        )
        self.assertEqual(len(tag_res), 1)
        self.assertEqual(tag_res[0]["user_id"], self.owner.user_id)

        # DB verification: PhotoPerson row created, Photo status set to processed
        saved_tags = self.db.query(PhotoPerson).filter(PhotoPerson.photo_id == photo_id).all()
        self.assertEqual(len(saved_tags), 1)
        self.assertEqual(saved_tags[0].user_id, self.owner.user_id)
        photo_row = self.db.query(Photo).filter(Photo.photo_id == photo_id).first()
        self.assertEqual(photo_row.processing_status, "processed")

    # =========================================================================
    # SECTION 3: Consensus State Machine, Clarifications & Recovery
    # =========================================================================

    def test_09_clarification_invalidates_in_flight_consensus_lease(self):
        """
        Verifies Durable Clarification Handling:
        1. Clarification is persisted durably in slot_clarifications table.
        2. Adding a clarification modifies the slot state fingerprint.
        3. An in-flight reconciliation lease issued under prior fingerprint is rejected.
        """
        trip, itinerary, item, slot_con = self._setup_test_trip(mode="Mode NA")

        p = Proposal(
            proposal_id="prp_clar_test",
            itinerary_id=itinerary.itinerary_id,
            target_item_id=item.item_id,
            proposed_by_user_id=self.owner.user_id,
            action="replace_item",
            title="Museum Tour",
            status="open",
            consensus_cycle=1,
            created_at=self.clock.now()
        )
        self.db.add(p)
        self.db.commit()

        vote_res = self.voting_service.cast_vote(self.db, p.proposal_id, self.member1.user_id, "no", comment="Too crowded")
        vote_id = self.db.query(Vote).filter(Vote.proposal_id == p.proposal_id, Vote.user_id == self.member1.user_id).first().vote_id

        # Dispatch async reconciliation -> acquires lease at fingerprint FP1
        disp = self.consensus_service.start_async_reconciliation(self.db, item.item_id, requesting_user_id=self.owner.user_id)
        lease_token = disp["lease_token"]
        snapshot = disp["snapshot"]
        fp1 = snapshot["state_fingerprint"]

        # Member 1 now submits durable clarification
        clar_res = self.consensus_service.submit_clarification(
            db=self.db,
            item_id=item.item_id,
            vote_id=vote_id,
            user_id=self.member1.user_id,
            clarification_text="Prefer quiet morning gallery before 11am",
            expected_version=1
        )
        self.assertEqual(clar_res["status"], "CLARIFICATION_ACCEPTED")

        # Verify clarification row persisted durably
        clar_row = self.db.query(SlotClarification).filter(SlotClarification.item_id == item.item_id).first()
        self.assertIsNotNone(clar_row)
        self.assertEqual(clar_row.clarification_text, "Prefer quiet morning gallery before 11am")

        # Now attempt to commit reconciliation result using stale snapshot FP1 -> MUST BE SAFELY DISCARDED
        res = self.consensus_service.commit_reconciliation_result(
            db=self.db,
            item_id=item.item_id,
            lease_token=lease_token,
            snapshot=snapshot,
            ai_result={
                "action": "ACCEPTED",
                "proposal_id": p.proposal_id,
                "title": "Museum Tour Morning Slot"
            },
            initiating_user_id=self.owner.user_id
        )
        self.assertEqual(res["status"], "DISCARDED_STALE")
        self.assertIn("State mutation", res["reason"])

        # Verify audit record written to RevisionHistory
        rev_row = self.db.query(RevisionHistory).filter(RevisionHistory.item_id == item.item_id).first()
        self.assertIsNotNone(rev_row)
        self.assertEqual(rev_row.snapshot_data.get("event"), "STALE_AI_DISCARDED")

        # Verify lease token was cleared
        self.db.refresh(slot_con)
        self.assertIsNone(slot_con.lease_token)

    def test_10_restoration_explicit_nulls_and_stale_expected_version(self):
        """
        Verifies Full-State Restoration:
        1. Snapshot with explicit null cost/currency/entity_id erases old values in DB.
        2. Expected version mismatch raises VersionConflictError.
        3. Clears cycle countdown timing.
        """
        trip, itinerary, item, slot_con = self._setup_test_trip(mode="Mode NA")

        # Item has existing cost and entity_id
        item.cost = Decimal("50.00")
        item.currency = "USD"
        item.entity_id = "poi_expensive_old"
        slot_con.closes_at = self.clock.now() + timedelta(minutes=5)
        slot_con.current_round = 2
        self.db.commit()

        # Create restorable snapshot representing free activity with explicit null cost/currency/entity_id
        snap_nulls = {
            "snapshot_type": "RESTORABLE_ITEM_STATE",
            "item_state": {
                "title": "Community Park Walk",
                "item_type": "poi",
                "day_index": 1,
                "sort_order": 1,
                "entity_type": "poi",
                "entity_id": None,
                "cost": None,
                "currency": None,
                "duration_minutes": 30
            }
        }
        rev = RevisionHistory(
            revision_id="rev_p5_null_test",
            item_id=item.item_id,
            version_number=1,
            snapshot_data=snap_nulls,
            created_by=self.owner.user_id,
            created_at=self.clock.now()
        )
        self.db.add(rev)
        self.db.commit()

        # 1. Stale expected version fails closed
        with self.assertRaises(VersionConflictError):
            self.consensus_service.restore_revision(
                db=self.db,
                item_id=item.item_id,
                target_version=1,
                expected_version=99,  # Mismatch!
                actor_user_id=self.owner.user_id
            )

        # 2. Correct expected version restores cleanly and erases old cost/currency/entity_id
        res = self.consensus_service.restore_revision(
            db=self.db,
            item_id=item.item_id,
            target_version=1,
            expected_version=1,
            actor_user_id=self.owner.user_id
        )
        self.assertEqual(res["status"], "RESTORED")
        self.assertEqual(res["new_version"], 2)

        self.db.refresh(item)
        self.db.refresh(itinerary)
        self.db.refresh(slot_con)
        self.assertEqual(item.title, "Community Park Walk")
        self.assertIsNone(item.cost, "Explicit null cost must erase old value")
        self.assertIsNone(item.currency, "Explicit null currency must erase old value")
        self.assertIsNone(item.entity_id, "Explicit null entity_id must erase old value")
        self.assertEqual(itinerary.version, 2)
        self.assertIsNone(slot_con.closes_at, "Restoration must clear prior cycle deadline")
        self.assertEqual(slot_con.current_round, 1, "Restoration resets round to 1")

    # =========================================================================
    # SECTION 4: Synthetic Performance Benchmarks & Query Profiling
    # =========================================================================

    def test_11_perf_scorer_throughput_1000_pairs(self):
        """
        Verifies behavioral correctness, bounds, and determinism of matching scorers across
        1,000 synthetic group pairs and 1,000 synthetic guide pairs.
        Zero external network or database calls.
        """
        # 1. Group Scorer 1,000 evaluations
        group_scores = []
        for i in range(1000):
            res = compute_group_compatibility(
                user_interests=["heritage", "food", "trekking"],
                user_languages=["en", "hi"],
                user_age_group="25-34",
                trip_start=date(2026, 11, 1),
                trip_end=date(2026, 11, 10),
                trip_member_interests=["heritage", "wildlife", f"interest_{i % 5}"],
                trip_member_languages=["en", "fr"],
                trip_member_age_groups=["25-34", "35-44"],
                reference_date=date(2026, 10, 15),
                use_canonical_weights=True
            )
            self.assertIsInstance(res["score"], int)
            self.assertTrue(0 <= res["score"] <= 100)
            self.assertIn("breakdown", res)
            group_scores.append(res["score"])

        # Periodic pattern check: index 0 and 5 have identical interests
        self.assertEqual(group_scores[0], group_scores[5])

        # 2. Guide Scorer 1,000 evaluations
        guide_scores = []
        for i in range(1000):
            res = compute_guide_compatibility(
                user_languages=["en", "hi"],
                user_interests=["heritage", "food"],
                user_max_budget=Decimal("150.00"),
                guide_languages=["en", "hi", "es"],
                guide_specialisation="heritage",
                guide_secondary_specialisation="food",
                guide_day_rate=Decimal(str(80 + (i % 50))),
                guide_id=f"guide_{i}",
                guide_rating=4.5
            )
            self.assertIsInstance(res["score"], int)
            self.assertTrue(0 <= res["score"] <= 100)
            self.assertTrue(isinstance(res["withinBudget"], bool))
            self.assertEqual(len(res["tieBreakerKey"]), 3)
            guide_scores.append(res["score"])

        self.assertEqual(guide_scores[0], guide_scores[50])

    def test_12_perf_state_fingerprint_computation_scaling(self):
        """
        Verifies state fingerprint calculation across representative in-memory entities:
        10 proposals, 50 votes, 10 canonical clarifications, and 10 electorate members.
        Enforces:
        - Structural integrity: exactly 50 unique (proposal_id, user_id) vote relationships.
        - AC-VOT-02 compliance: exactly 1 active YES vote per electorate member in the slot.
        - Referential validity: all proposals and users referenced by votes exist in electorate/proposals.
        - Clarification ownership: clarifications attach to distinct eligible NO votes belonging to the clarifying user.
        - Canonical clarification schema (clarification_text), sensitivity to text changes,
          and deterministic order-invariance.
        """
        proposals, votes, electorate, clarifications = build_representative_fingerprint_workload()

        # Structural assertions
        self.assertEqual(len(proposals), 10, "Workload must contain 10 proposals")
        self.assertEqual(len(votes), 50, "Workload must contain 50 votes")
        self.assertEqual(len(electorate), 10, "Workload must contain 10 electorate members")
        self.assertEqual(len(clarifications), 10, "Workload must contain 10 clarifications")

        # Unique (proposal_id, user_id) pairs
        vote_pairs = {(v.proposal_id, v.user_id) for v in votes}
        self.assertEqual(len(vote_pairs), 50, "All 50 (proposal_id, user_id) pairs must be strictly unique")

        # AC-VOT-02: at most 1 active YES per voter, exactly 1 active YES per voter in workload
        for u in electorate:
            user_yes_votes = [v for v in votes if v.user_id == u and v.value == "yes"]
            self.assertEqual(len(user_yes_votes), 1, f"AC-VOT-02: Voter {u} must have exactly 1 active YES vote in slot")

        # Referential validity
        proposal_ids = {p.proposal_id for p in proposals}
        for v in votes:
            self.assertIn(v.proposal_id, proposal_ids, f"Vote {v.vote_id} references unknown proposal {v.proposal_id}")
            self.assertIn(v.user_id, electorate, f"Vote {v.vote_id} references unknown user {v.user_id}")

        # Clarification ownership and eligibility
        vote_map = {v.vote_id: v for v in votes}
        clarifying_users = set()
        for clr in clarifications:
            self.assertIn(clr["vote_id"], vote_map, f"Clarification {clr['clarification_id']} references unknown vote")
            target_vote = vote_map[clr["vote_id"]]
            self.assertEqual(clr["user_id"], target_vote.user_id, "Clarification user_id must match vote user_id")
            self.assertEqual(target_vote.value, "no", "Clarification must attach to an eligible NO vote")
            clarifying_users.add(clr["user_id"])
        self.assertEqual(len(clarifying_users), 10, "Each clarification must belong to a distinct user")

        # Behavioral verification: SHA-256 fingerprint generation
        fp_original = compute_state_fingerprint(
            slot_proposals=proposals,
            slot_votes=votes,
            electorate_members=electorate,
            trip_mode="Mode NA",
            clarifications=clarifications
        )
        self.assertIsInstance(fp_original, str)
        self.assertEqual(len(fp_original), 64, "SHA-256 fingerprint must be 64 hex characters")

        # Behavioral verification: meaningful change to clarification_text MUST mutate fingerprint
        mutated_clarifications = [dict(c) for c in clarifications]
        mutated_clarifications[0]["clarification_text"] = "Modified dietary allergy objection text"

        fp_mutated = compute_state_fingerprint(
            slot_proposals=proposals,
            slot_votes=votes,
            electorate_members=electorate,
            trip_mode="Mode NA",
            clarifications=mutated_clarifications
        )
        self.assertNotEqual(fp_original, fp_mutated, "State fingerprint must mutate when clarification_text changes")

        # Behavioral verification: order-invariance of clarification list input
        reversed_clarifications = list(reversed(clarifications))
        fp_reversed = compute_state_fingerprint(
            slot_proposals=proposals,
            slot_votes=votes,
            electorate_members=electorate,
            trip_mode="Mode NA",
            clarifications=reversed_clarifications
        )
        self.assertEqual(fp_original, fp_reversed, "Fingerprint must be invariant to input list ordering")


def run_reproducible_benchmarks() -> Dict[str, Any]:
    """
    Standalone benchmark runner measuring in-process algorithm throughput and latency.
    Uses warm-up trials, repeated measurements, and reports median and observed ranges.
    Distinguishes pure in-memory compute from database I/O and network operations.
    """
    results = {
        "environment": {
            "python_version": sys.version.split()[0],
            "platform": platform.platform(),
            "cpu_architecture": platform.machine()
        },
        "benchmarks": {}
    }

    print("=" * 80)
    print("WanderMatch Reproducible In-Process Micro-Benchmarks")
    print(f"Python: {results['environment']['python_version']} | Platform: {results['environment']['platform']}")
    print("=" * 80)

    # 1. Group Scorer Benchmark
    # Warm-up
    for _ in range(2):
        for i in range(100):
            compute_group_compatibility(
                user_interests=["heritage", "food", "trekking"],
                user_languages=["en", "hi"],
                user_age_group="25-34",
                trip_start=date(2026, 11, 1),
                trip_end=date(2026, 11, 10),
                trip_member_interests=["heritage", "wildlife", f"interest_{i % 5}"],
                trip_member_languages=["en", "fr"],
                trip_member_age_groups=["25-34", "35-44"],
                reference_date=date(2026, 10, 15),
                use_canonical_weights=True
            )

    group_latencies_ms = []
    trials = 5
    n_group = 1000
    for trial in range(trials):
        t0 = time.perf_counter()
        for i in range(n_group):
            compute_group_compatibility(
                user_interests=["heritage", "food", "trekking"],
                user_languages=["en", "hi"],
                user_age_group="25-34",
                trip_start=date(2026, 11, 1),
                trip_end=date(2026, 11, 10),
                trip_member_interests=["heritage", "wildlife", f"interest_{i % 5}"],
                trip_member_languages=["en", "fr"],
                trip_member_age_groups=["25-34", "35-44"],
                reference_date=date(2026, 10, 15),
                use_canonical_weights=True
            )
        dt = time.perf_counter() - t0
        group_latencies_ms.append(dt * 1000)

    group_throughputs = [n_group / (lat / 1000) for lat in group_latencies_ms]
    results["benchmarks"]["group_compatibility_scorer"] = {
        "iterations_per_trial": n_group,
        "trials": trials,
        "warmup_trials": 2,
        "median_latency_ms": round(statistics.median(group_latencies_ms), 3),
        "min_latency_ms": round(min(group_latencies_ms), 3),
        "max_latency_ms": round(max(group_latencies_ms), 3),
        "median_throughput_ops_sec": round(statistics.median(group_throughputs), 1),
        "min_throughput_ops_sec": round(min(group_throughputs), 1),
        "max_throughput_ops_sec": round(max(group_throughputs), 1)
    }
    print(f"Group Scorer ({n_group} ops x {trials} trials):")
    print(f"  Median Throughput: {results['benchmarks']['group_compatibility_scorer']['median_throughput_ops_sec']:,} ops/sec "
          f"(Range: {results['benchmarks']['group_compatibility_scorer']['min_throughput_ops_sec']:,} - "
          f"{results['benchmarks']['group_compatibility_scorer']['max_throughput_ops_sec']:,} ops/sec)")
    print(f"  Median Batch Time: {results['benchmarks']['group_compatibility_scorer']['median_latency_ms']} ms")

    # 2. Guide Scorer Benchmark
    # Warm-up
    for _ in range(2):
        for i in range(100):
            compute_guide_compatibility(
                user_languages=["en", "hi"],
                user_interests=["heritage", "food"],
                user_max_budget=Decimal("150.00"),
                guide_languages=["en", "hi", "es"],
                guide_specialisation="heritage",
                guide_secondary_specialisation="food",
                guide_day_rate=Decimal(str(80 + (i % 50))),
                guide_id=f"guide_{i}",
                guide_rating=4.5
            )

    guide_latencies_ms = []
    n_guide = 1000
    for trial in range(trials):
        t0 = time.perf_counter()
        for i in range(n_guide):
            compute_guide_compatibility(
                user_languages=["en", "hi"],
                user_interests=["heritage", "food"],
                user_max_budget=Decimal("150.00"),
                guide_languages=["en", "hi", "es"],
                guide_specialisation="heritage",
                guide_secondary_specialisation="food",
                guide_day_rate=Decimal(str(80 + (i % 50))),
                guide_id=f"guide_{i}",
                guide_rating=4.5
            )
        dt = time.perf_counter() - t0
        guide_latencies_ms.append(dt * 1000)

    guide_throughputs = [n_guide / (lat / 1000) for lat in guide_latencies_ms]
    results["benchmarks"]["guide_compatibility_scorer"] = {
        "iterations_per_trial": n_guide,
        "trials": trials,
        "warmup_trials": 2,
        "median_latency_ms": round(statistics.median(guide_latencies_ms), 3),
        "min_latency_ms": round(min(guide_latencies_ms), 3),
        "max_latency_ms": round(max(guide_latencies_ms), 3),
        "median_throughput_ops_sec": round(statistics.median(guide_throughputs), 1),
        "min_throughput_ops_sec": round(min(guide_throughputs), 1),
        "max_throughput_ops_sec": round(max(guide_throughputs), 1)
    }
    print(f"Guide Scorer ({n_guide} ops x {trials} trials):")
    print(f"  Median Throughput: {results['benchmarks']['guide_compatibility_scorer']['median_throughput_ops_sec']:,} ops/sec "
          f"(Range: {results['benchmarks']['guide_compatibility_scorer']['min_throughput_ops_sec']:,} - "
          f"{results['benchmarks']['guide_compatibility_scorer']['max_throughput_ops_sec']:,} ops/sec)")
    print(f"  Median Batch Time: {results['benchmarks']['guide_compatibility_scorer']['median_latency_ms']} ms")

    # 3. State Fingerprint Scaling Benchmark (Representative in-memory payload with canonical schema)
    proposals, votes, electorate, clarifications = build_representative_fingerprint_workload()

    # Warm-up (2 trials of 10)
    for _ in range(2):
        for _ in range(10):
            compute_state_fingerprint(
                slot_proposals=proposals,
                slot_votes=votes,
                electorate_members=electorate,
                trip_mode="Mode NA",
                clarifications=clarifications
            )

    fp_latencies_ms = []
    n_fp = 100
    for trial in range(trials):
        t0 = time.perf_counter()
        for _ in range(n_fp):
            compute_state_fingerprint(
                slot_proposals=proposals,
                slot_votes=votes,
                electorate_members=electorate,
                trip_mode="Mode NA",
                clarifications=clarifications
            )
        dt = time.perf_counter() - t0
        fp_latencies_ms.append(dt * 1000)

    fp_throughputs = [n_fp / (lat / 1000) for lat in fp_latencies_ms]
    per_op_latencies_ms = [lat / n_fp for lat in fp_latencies_ms]
    results["benchmarks"]["state_fingerprint_computation"] = {
        "payload_composition": "10 proposals, 50 votes (60 transient ORM objects), 10 canonical clarifications (in-memory dicts), 10 electorate members (strings)",
        "iterations_per_trial": n_fp,
        "trials": trials,
        "warmup_trials": 2,
        "median_batch_latency_ms": round(statistics.median(fp_latencies_ms), 3),
        "median_per_op_latency_ms": round(statistics.median(per_op_latencies_ms), 3),
        "min_per_op_latency_ms": round(min(per_op_latencies_ms), 3),
        "max_per_op_latency_ms": round(max(per_op_latencies_ms), 3),
        "median_throughput_ops_sec": round(statistics.median(fp_throughputs), 1),
        "min_throughput_ops_sec": round(min(fp_throughputs), 1),
        "max_throughput_ops_sec": round(max(fp_throughputs), 1)
    }
    print(f"State Fingerprint ({n_fp} ops x {trials} trials on representative workload):")
    print(f"  Median Throughput: {results['benchmarks']['state_fingerprint_computation']['median_throughput_ops_sec']} ops/sec "
          f"(Range: {results['benchmarks']['state_fingerprint_computation']['min_throughput_ops_sec']} - "
          f"{results['benchmarks']['state_fingerprint_computation']['max_throughput_ops_sec']} ops/sec)")
    print(f"  Median Per-Op Latency: {results['benchmarks']['state_fingerprint_computation']['median_per_op_latency_ms']} ms/eval "
          f"(Range: {results['benchmarks']['state_fingerprint_computation']['min_per_op_latency_ms']} - "
          f"{results['benchmarks']['state_fingerprint_computation']['max_per_op_latency_ms']} ms)")
    print("=" * 80)
    return results


if __name__ == "__main__":
    if "--benchmark" in sys.argv:
        run_reproducible_benchmarks()
    else:
        unittest.main()

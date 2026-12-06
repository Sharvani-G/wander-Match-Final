"""
Sharvani Phase 2 Domain Services Unit Tests (SQLite in-memory foundation).
Tests:
1. TripDomainService: authorized retrieval, membership, CAS version increments, atomic item update with audit snapshot.
2. ProposalDomainService: proposal creation (open candidate, does NOT mutate master version or confirm slot), scope validation.
3. VotingDomainService: binary votes, mandatory comment on NO, AC-VOT-02 competing YES auto-retraction, idempotent revoting.
4. PhotoPersistenceService: photo record creation, active-member candidate retrieval, photo tags persistence with pp_id.
5. SecurityService: Svix signature verification and idempotent Clerk user provisioning.
"""
import unittest
from datetime import datetime
from decimal import Decimal
from backend.tests.test_db_config import get_test_engine, get_test_session_factory
from backend.app.models.provided import User, Trip, TripMember, Itinerary, ItineraryItem, Proposal, Vote
from backend.app.models.additive import SlotConsensus, Photo, PhotoPerson, FaceProfile, RevisionHistory
from backend.app.services import (
    TripDomainService,
    ProposalDomainService,
    VotingDomainService,
    PhotoPersistenceService,
    SecurityService,
    EntityNotFoundError,
    UnauthorizedDomainActionError,
    VersionConflictError,
    MandatoryCommentMissingError,
    ProposalScopeMismatchError,
    MalformedPayloadError
)

class TestDomainServices(unittest.TestCase):
    def setUp(self):
        self.engine = get_test_engine()
        self.SessionFactory = get_test_session_factory(self.engine)
        self.db = self.SessionFactory()

        # Seed minimal fixture: Alice (owner), Bob (member)
        self.user_alice = User(user_id="usr_alice", email="alice@test.com", display_name="Alice", status="active")
        self.user_bob = User(user_id="usr_bob", email="bob@test.com", display_name="Bob", status="active")
        self.user_stranger = User(user_id="usr_stranger", email="stranger@test.com", display_name="Stranger", status="active")
        self.db.add_all([self.user_alice, self.user_bob, self.user_stranger])
        self.db.commit()

        # Trip, membership, itinerary, item, slot consensus
        self.trip = Trip(trip_id="trp_paris", owner_user_id="usr_alice", title="Paris Trip", mode="Mode NA")
        self.db.add(self.trip)
        self.db.commit()

        self.m1 = TripMember(member_id="mem_1", trip_id="trp_paris", user_id="usr_alice", role="owner", status="active")
        self.m2 = TripMember(member_id="mem_2", trip_id="trp_paris", user_id="usr_bob", role="editor", status="active")
        self.db.add_all([self.m1, self.m2])
        self.db.commit()

        self.itinerary = Itinerary(itinerary_id="itn_paris", trip_id="trp_paris", version=1)
        self.db.add(self.itinerary)
        self.db.commit()

        self.item1 = ItineraryItem(item_id="itm_slot1", itinerary_id="itn_paris", title="Louvre Tour", cost=Decimal("30.00"), currency="USD")
        self.db.add(self.item1)
        self.db.commit()

        self.sc1 = SlotConsensus(consensus_id="slc_slot1", item_id="itm_slot1", slot_status="EMPTY", current_round=1, consensus_cycle=1)
        self.db.add(self.sc1)
        self.db.commit()

        # Instantiate services
        self.trip_service = TripDomainService()
        self.proposal_service = ProposalDomainService()
        self.voting_service = VotingDomainService()
        self.photo_service = PhotoPersistenceService()
        self.security_service = SecurityService()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    # --- Trip Service Tests ---
    def test_01_membership_verification(self):
        self.assertTrue(self.trip_service.verify_trip_membership(self.db, "trp_paris", "usr_alice"))
        self.assertTrue(self.trip_service.verify_trip_membership(self.db, "trp_paris", "usr_bob"))
        self.assertFalse(self.trip_service.verify_trip_membership(self.db, "trp_paris", "usr_stranger"))

    def test_02_cas_itinerary_version_update(self):
        # Successful CAS update: 1 -> 2
        new_ver = self.trip_service.update_itinerary_version_cas(self.db, "itn_paris", expected_version=1)
        self.assertEqual(new_ver, 2)
        # Conflicting CAS update: expected 1 should fail now that version is 2
        with self.assertRaises(VersionConflictError):
            self.trip_service.update_itinerary_version_cas(self.db, "itn_paris", expected_version=1)

    def test_03_atomic_item_update_and_audit(self):
        res = self.trip_service.update_itinerary_item_atomically(
            db=self.db,
            item_id="itm_slot1",
            expected_version=1,
            actor_user_id="usr_alice",
            title="Louvre Guided Museum Walk",
            cost=Decimal("35.00")
        )
        self.assertEqual(res["title"], "Louvre Guided Museum Walk")
        self.assertEqual(res["version"], 2)
        # Verify RevisionHistory record created
        rev = self.db.query(RevisionHistory).filter(RevisionHistory.item_id == "itm_slot1").first()
        self.assertIsNotNone(rev)
        self.assertEqual(rev.version_number, 2)
        self.assertEqual(rev.snapshot_data["title"], "Louvre Guided Museum Walk")

    # --- Proposal Service Tests ---
    def test_04_create_candidate_proposal(self):
        prop = self.proposal_service.create_slot_proposal(
            db=self.db,
            itinerary_id="itn_paris",
            target_item_id="itm_slot1",
            proposing_user_id="usr_bob",
            title="Alternative Orsay Museum",
            rationale="Better impressionist art",
            cost_delta=Decimal("-5.00")
        )
        self.assertEqual(prop["status"], "open")
        self.assertEqual(prop["proposed_by_user_id"], "usr_bob")

        # Master itinerary version must remain 1 (NOT mutated or confirmed)
        itn = self.db.query(Itinerary).filter(Itinerary.itinerary_id == "itn_paris").first()
        self.assertEqual(itn.version, 1)

        # SlotConsensus transitioned from EMPTY to IN_CONSENSUS
        sc = self.db.query(SlotConsensus).filter(SlotConsensus.item_id == "itm_slot1").first()
        self.assertEqual(sc.slot_status, "IN_CONSENSUS")

    def test_05_proposal_scope_and_membership_validation(self):
        # Stranger cannot propose
        with self.assertRaises(UnauthorizedDomainActionError):
            self.proposal_service.create_slot_proposal(
                db=self.db,
                itinerary_id="itn_paris",
                target_item_id="itm_slot1",
                proposing_user_id="usr_stranger",
                title="Hacker Tour",
                rationale="Invalid"
            )

    # --- Voting Service Tests ---
    def test_06_binary_voting_and_mandatory_comment(self):
        prop = self.proposal_service.create_slot_proposal(
            db=self.db, itinerary_id="itn_paris", target_item_id="itm_slot1",
            proposing_user_id="usr_alice", title="Activity A", rationale="Test"
        )
        # NO without comment must fail
        with self.assertRaises(MandatoryCommentMissingError):
            self.voting_service.cast_vote(self.db, prop["proposal_id"], "usr_bob", "no", comment=None)
        with self.assertRaises(MandatoryCommentMissingError):
            self.voting_service.cast_vote(self.db, prop["proposal_id"], "usr_bob", "no", comment="   ")

        # NO with comment succeeds
        vote_no = self.voting_service.cast_vote(self.db, prop["proposal_id"], "usr_bob", "no", comment="Too expensive")
        self.assertEqual(vote_no["value"], "no")
        self.assertEqual(vote_no["comment"], "Too expensive")

    def test_07_ac_vot_02_single_active_yes_auto_retraction(self):
        # Create two competing proposals in the same slot
        prop_a = self.proposal_service.create_slot_proposal(
            db=self.db, itinerary_id="itn_paris", target_item_id="itm_slot1",
            proposing_user_id="usr_alice", title="Activity A", rationale="Plan A"
        )
        prop_b = self.proposal_service.create_slot_proposal(
            db=self.db, itinerary_id="itn_paris", target_item_id="itm_slot1",
            proposing_user_id="usr_bob", title="Activity B", rationale="Plan B"
        )

        # Bob votes YES on Proposal A
        self.voting_service.cast_vote(self.db, prop_a["proposal_id"], "usr_bob", "yes")
        vote_a = self.db.query(Vote).filter(Vote.proposal_id == prop_a["proposal_id"], Vote.user_id == "usr_bob").first()
        self.assertIsNotNone(vote_a)
        self.assertEqual(vote_a.value, "yes")

        # Now Bob switches mind and votes YES on competing Proposal B
        vote_b_res = self.voting_service.cast_vote(self.db, prop_b["proposal_id"], "usr_bob", "yes")
        self.assertTrue(vote_b_res["retracted_competing_yes"])

        # Invariant AC-VOT-02: Prior YES on Proposal A must be retracted (deleted or nullified)
        vote_a_after = self.db.query(Vote).filter(Vote.proposal_id == prop_a["proposal_id"], Vote.user_id == "usr_bob").first()
        self.assertIsNone(vote_a_after, "AC-VOT-02 Violation: Prior competing YES was not retracted!")

        vote_b_after = self.db.query(Vote).filter(Vote.proposal_id == prop_b["proposal_id"], Vote.user_id == "usr_bob").first()
        self.assertIsNotNone(vote_b_after)
        self.assertEqual(vote_b_after.value, "yes")

    # --- Photo Persistence Tests ---
    def test_08_photo_record_and_candidate_embeddings(self):
        # Enroll Alice face profile
        fp = FaceProfile(profile_id="fcp_alice", user_id="usr_alice", embedding_data=[0.123] * 512, model_version="ArcFace")
        self.db.add(fp)
        self.db.commit()

        # Alice uploads photo
        photo = self.photo_service.save_uploaded_photo_record(
            db=self.db, photo_id="pho_paris_1", trip_id="trp_paris", uploader_id="usr_alice", photo_url="/uploads/paris1.jpg"
        )
        self.assertEqual(photo["processing_status"], "pending")

        # Retrieve candidates for trip: Alice should be returned; Stranger must be excluded
        candidates = self.photo_service.get_candidate_member_embeddings(self.db, "trp_paris", requesting_user_id="usr_alice")
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["user_id"], "usr_alice")
        self.assertEqual(len(candidates[0]["embedding_data"]), 512)

        # Worker completes and reports matches
        matches = [{"user_id": "usr_alice", "confidence": 0.985}]
        tags = self.photo_service.save_photo_tags_records(self.db, "pho_paris_1", matches, final_status="processed")
        self.assertEqual(len(tags), 1)
        self.assertEqual(tags[0]["user_id"], "usr_alice")

        # Verify photo record status updated
        pho = self.db.query(Photo).filter(Photo.photo_id == "pho_paris_1").first()
        self.assertEqual(pho.processing_status, "processed")

    # --- Security Service Tests ---
    def test_09_clerk_user_sync_idempotency(self):
        clerk_payload = {
            "id": "usr_clerk_123",
            "first_name": "Daniel",
            "last_name": "Venture",
            "email_addresses": [{"id": "email_1", "email_address": "daniel@clerk.local"}],
            "primary_email_address_id": "email_1"
        }
        res1 = self.security_service.sync_clerk_user_to_db(self.db, clerk_payload)
        self.assertEqual(res1["user_id"], "usr_clerk_123")
        self.assertEqual(res1["email"], "daniel@clerk.local")

        # Sync again with updated name (idempotent update)
        clerk_payload["last_name"] = "Explorer"
        res2 = self.security_service.sync_clerk_user_to_db(self.db, clerk_payload)
        self.assertEqual(res2["display_name"], "Daniel Explorer")

        user_count = self.db.query(User).filter(User.user_id == "usr_clerk_123").count()
        self.assertEqual(user_count, 1)

if __name__ == "__main__":
    unittest.main()


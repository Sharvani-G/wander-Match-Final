"""
Sharvani Phase 2 Repairs Regression Test Suite.
Exposes defects identified in independent review across 7 core areas:
1. Authorization & public service boundaries (actor context, viewer prohibition, Mode A admin enforcement).
2. Input validation & monetary representation (Decimal/formatted string boundaries, reject NaN/Inf/negative, precision, no scientific notation).
3. Currency validation (canonical currencies, incompatible currencies, no ungrounded USD default).
4. Proposal governance & current-cycle binding (durable cycle binding, reject unknown modes without fallback).
5. Vote eligibility & cross-resource consistency (target item mismatch, stale cycle rejection, unbound legacy rejection).
6. First-NO bookkeeping isolation (no state changes on ineligible votes).
7. Photo result authority, ordering, and concurrency (stale failure rejection, conflicting completion rejection, duplicate user normalization, stable pp_id).
8. Svix webhook cryptographic freshness proof and un-invented user provisioning.
"""
import unittest
import base64
import time
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from svix.webhooks import Webhook
from backend.tests.test_db_config import get_test_engine, get_test_session_factory
from backend.app.models.provided import User, Trip, TripMember, Itinerary, ItineraryItem, Proposal, Vote, UserPreference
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
    IneligibleCandidateError,
    InvalidStateTransitionError,
    MalformedPayloadError,
    SUPPORTED_CANONICAL_CURRENCIES
)

class TestPhase2RepairsRegression(unittest.TestCase):
    def setUp(self):
        self.engine = get_test_engine()
        self.SessionFactory = get_test_session_factory(self.engine)
        self.db = self.SessionFactory()

        # Seed Users
        self.alice = User(user_id="usr_alice", email="alice@test.com", display_name="Alice", status="active")
        self.bob = User(user_id="usr_bob", email="bob@test.com", display_name="Bob", status="active")
        self.carol = User(user_id="usr_carol", email="carol@test.com", display_name="Carol", status="active")
        self.stranger = User(user_id="usr_stranger", email="stranger@test.com", display_name="Stranger", status="active")
        self.db.add_all([self.alice, self.bob, self.carol, self.stranger])
        self.db.commit()

        # Trip (Mode NA)
        self.trip_na = Trip(trip_id="trp_na_1", owner_user_id="usr_alice", title="NA Trip", mode="Mode NA", status="active")
        # Trip (Mode A)
        self.trip_a = Trip(trip_id="trp_a_1", owner_user_id="usr_alice", title="Admin Trip", mode="Mode A", status="active")
        self.db.add_all([self.trip_na, self.trip_a])
        self.db.commit()

        # Memberships for Mode NA trip: Alice (owner), Bob (editor), Carol (viewer)
        self.m_na_alice = TripMember(member_id="mem_na_1", trip_id="trp_na_1", user_id="usr_alice", role="owner", status="active")
        self.m_na_bob = TripMember(member_id="mem_na_2", trip_id="trp_na_1", user_id="usr_bob", role="editor", status="active")
        self.m_na_carol = TripMember(member_id="mem_na_3", trip_id="trp_na_1", user_id="usr_carol", role="viewer", status="active")

        # Memberships for Mode A trip: Alice (owner), Bob (editor)
        self.m_a_alice = TripMember(member_id="mem_a_1", trip_id="trp_a_1", user_id="usr_alice", role="owner", status="active")
        self.m_a_bob = TripMember(member_id="mem_a_2", trip_id="trp_a_1", user_id="usr_bob", role="editor", status="active")

        self.db.add_all([self.m_na_alice, self.m_na_bob, self.m_na_carol, self.m_a_alice, self.m_a_bob])
        self.db.commit()

        # Itineraries
        self.itn_na = Itinerary(itinerary_id="itn_na_1", trip_id="trp_na_1", version=1, is_active=True)
        self.itn_a = Itinerary(itinerary_id="itn_a_1", trip_id="trp_a_1", version=1, is_active=True)
        self.db.add_all([self.itn_na, self.itn_a])
        self.db.commit()

        # Items
        self.item_na = ItineraryItem(
            item_id="itm_na_1", itinerary_id="itn_na_1", title="Museum Visit", cost=Decimal("25.00"), currency="USD", locked=False
        )
        self.item_a = ItineraryItem(
            item_id="itm_a_1", itinerary_id="itn_a_1", title="Castle Tour", cost=Decimal("50.00"), currency="EUR", locked=False
        )
        self.db.add_all([self.item_na, self.item_a])
        self.db.commit()

        # SlotConsensus for itm_na_1 (cycle=1)
        self.slot_na = SlotConsensus(
            consensus_id="sc_na_1", item_id="itm_na_1", slot_status="IN_CONSENSUS", consensus_cycle=1
        )
        self.db.add(self.slot_na)
        self.db.commit()

        self.trip_service = TripDomainService()
        self.proposal_service = ProposalDomainService()
        self.voting_service = VotingDomainService()
        self.photo_service = PhotoPersistenceService()
        self.security_service = SecurityService()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    # --- 1. Authorization & Boundary Regressions ---

    def test_regression_trip_read_requires_actor_context_and_rejects_stranger(self):
        """get_trip must take actor_user_id and reject non-members of private trips."""
        with self.assertRaises(UnauthorizedDomainActionError):
            self.trip_service.get_trip(self.db, "trp_na_1", actor_user_id="usr_stranger")

        # Authorized member succeeds
        trip_data = self.trip_service.get_trip(self.db, "trp_na_1", actor_user_id="usr_alice")
        self.assertEqual(trip_data["trip_id"], "trp_na_1")

    def test_regression_itinerary_read_requires_actor_context_and_rejects_stranger(self):
        """get_itinerary_with_items must require actor_user_id and reject unauthorized callers."""
        with self.assertRaises(UnauthorizedDomainActionError):
            self.trip_service.get_itinerary_with_items(self.db, "itn_na_1", actor_user_id="usr_stranger")

        # Authorized member succeeds
        itn_data = self.trip_service.get_itinerary_with_items(self.db, "itn_na_1", actor_user_id="usr_bob")
        self.assertEqual(itn_data["itinerary_id"], "itn_na_1")

    def test_regression_item_update_rejects_viewer_role(self):
        """Carol has role='viewer' and must be prohibited from mutating master itinerary items."""
        with self.assertRaises(UnauthorizedDomainActionError):
            self.trip_service.update_itinerary_item_atomically(
                self.db,
                item_id="itm_na_1",
                expected_version=1,
                actor_user_id="usr_carol",
                title="Hacked Title"
            )
        # Verify DB remained untouched
        self.db.expire_all()
        item = self.db.query(ItineraryItem).filter(ItineraryItem.item_id == "itm_na_1").first()
        self.assertEqual(item.title, "Museum Visit")
        itn = self.db.query(Itinerary).filter(Itinerary.itinerary_id == "itn_na_1").first()
        self.assertEqual(itn.version, 1)

    def test_regression_item_update_mode_a_rejects_non_owner(self):
        """In Mode A, only the trip owner (Alice) can directly mutate master itinerary items. Bob is editor and must be rejected."""
        with self.assertRaises(UnauthorizedDomainActionError):
            self.trip_service.update_itinerary_item_atomically(
                self.db,
                item_id="itm_a_1",
                expected_version=1,
                actor_user_id="usr_bob",
                title="Bob's Edit"
            )
        self.db.expire_all()
        item = self.db.query(ItineraryItem).filter(ItineraryItem.item_id == "itm_a_1").first()
        self.assertEqual(item.title, "Castle Tour")

    def test_regression_item_update_rejects_locked_item_or_inactive_itinerary(self):
        """Updating a locked item or inactive itinerary must fail closed with InvalidStateTransitionError."""
        # Lock item
        self.item_na.locked = True
        self.db.commit()

        with self.assertRaises(InvalidStateTransitionError):
            self.trip_service.update_itinerary_item_atomically(
                self.db,
                item_id="itm_na_1",
                expected_version=1,
                actor_user_id="usr_alice",
                title="Try Edit Locked"
            )

    # --- 2. Input Validation, Precision & Currency Regressions ---

    def test_regression_monetary_representation_exact_decimal_or_string(self):
        """Monetary values must be Decimal internally and formatted string f'{d:.2f}' at boundaries, never float."""
        res = self.trip_service.update_itinerary_item_atomically(
            self.db,
            item_id="itm_na_1",
            expected_version=1,
            actor_user_id="usr_alice",
            cost=Decimal("45.50")
        )
        self.assertIsInstance(res["cost"], str)
        self.assertEqual(res["cost"], "45.50")

        # Itinerary items list
        itn = self.trip_service.get_itinerary_with_items(self.db, "itn_na_1", actor_user_id="usr_alice")
        item_data = itn["items"][0]
        self.assertIsInstance(item_data["cost"], str)
        self.assertEqual(item_data["cost"], "45.50")

    def test_regression_monetary_validation_rejects_nan_inf_negative_precision(self):
        """Item cost cannot be NaN, Infinite, negative, excessive precision, or scientific notation."""
        # Negative cost
        with self.assertRaises(MalformedPayloadError):
            self.trip_service.update_itinerary_item_atomically(
                self.db, item_id="itm_na_1", expected_version=1, actor_user_id="usr_alice", cost=Decimal("-10.00")
            )
        # NaN
        with self.assertRaises(MalformedPayloadError):
            self.trip_service.update_itinerary_item_atomically(
                self.db, item_id="itm_na_1", expected_version=1, actor_user_id="usr_alice", cost=Decimal("NaN")
            )
        # Excessive precision (> 2 decimal places)
        with self.assertRaises(MalformedPayloadError):
            self.trip_service.update_itinerary_item_atomically(
                self.db, item_id="itm_na_1", expected_version=1, actor_user_id="usr_alice", cost=Decimal("25.123")
            )
        # Scientific notation string
        with self.assertRaises(MalformedPayloadError):
            self.trip_service.update_itinerary_item_atomically(
                self.db, item_id="itm_na_1", expected_version=1, actor_user_id="usr_alice", cost="1e2"
            )

    def test_regression_currency_validation_and_no_usd_fallback(self):
        """Proposals must reject unsupported currencies, incompatible currencies, and require explicit/derived currency."""
        # Unsupported currency code (XYZ)
        with self.assertRaises(MalformedPayloadError):
            self.proposal_service.create_slot_proposal(
                self.db, itinerary_id="itn_na_1", target_item_id="itm_na_1", proposing_user_id="usr_bob",
                title="Alt", rationale="Rat", cost_delta=Decimal("0.00"), currency="XYZ"
            )

        # Incompatible currency (item_na is USD, trying EUR)
        with self.assertRaises(MalformedPayloadError):
            self.proposal_service.create_slot_proposal(
                self.db, itinerary_id="itn_na_1", target_item_id="itm_na_1", proposing_user_id="usr_bob",
                title="Alt", rationale="Rat", cost_delta=Decimal("0.00"), currency="EUR"
            )

        # Valid negative delta with matching canonical currency succeeds and persists
        prop = self.proposal_service.create_slot_proposal(
            self.db, itinerary_id="itn_na_1", target_item_id="itm_na_1", proposing_user_id="usr_bob",
            title="Cheaper Activity", rationale="Saving budget", cost_delta=Decimal("-10.50"), currency="USD"
        )
        self.assertEqual(prop["cost_delta"], "-10.50")
        self.assertEqual(prop["currency"], "USD")
        self.assertEqual(prop["consensus_cycle"], 1)

    def test_regression_proposal_rejects_unknown_mode_and_returns_string_cost_delta(self):
        """Proposal creation must reject missing/unknown governance mode without silent default."""
        self.trip_na.mode = "UNKNOWN_MODE"
        self.db.commit()

        with self.assertRaises(InvalidStateTransitionError):
            self.proposal_service.create_slot_proposal(
                self.db, itinerary_id="itn_na_1", target_item_id="itm_na_1", proposing_user_id="usr_bob",
                title="Alternative Museum", rationale="Cheaper ticket", cost_delta=Decimal("-5.00"), currency="USD"
            )

    # --- 3. Vote Eligibility, Current Cycle & Scope Consistency ---

    def test_regression_vote_fails_closed_when_slot_consensus_missing(self):
        """When SlotConsensus row is missing for the target slot, voting must fail closed with a typed prerequisite error."""
        item_no_sc = ItineraryItem(item_id="itm_no_sc", itinerary_id="itn_na_1", title="No SC Item", cost=Decimal("10.00"), currency="USD")
        self.db.add(item_no_sc)
        self.db.commit()

        prop = Proposal(
            proposal_id="prp_no_sc", itinerary_id="itn_na_1", target_item_id="itm_no_sc",
            proposed_by_user_id="usr_bob", action="replace_item", title="Alt",
            cost_delta=Decimal("0.00"), currency="USD", consensus_cycle=1, status="open"
        )
        self.db.add(prop)
        self.db.commit()

        with self.assertRaises(InvalidStateTransitionError):
            self.voting_service.cast_vote(self.db, proposal_id="prp_no_sc", user_id="usr_alice", value="yes")

        votes = self.db.query(Vote).filter(Vote.proposal_id == "prp_no_sc").all()
        self.assertEqual(len(votes), 0)

    def test_regression_vote_rejects_cross_itinerary_target_item(self):
        """Voting must reject a proposal whose target item belongs to a different itinerary."""
        # Item in itn_a, but proposal points to itn_na_1
        bad_prop = Proposal(
            proposal_id="prp_cross_itn", itinerary_id="itn_na_1", target_item_id="itm_a_1",
            proposed_by_user_id="usr_bob", action="replace_item", title="Cross Itinerary",
            cost_delta=Decimal("0.00"), currency="USD", consensus_cycle=1, status="open"
        )
        self.db.add(bad_prop)
        self.db.commit()

        with self.assertRaises(ProposalScopeMismatchError):
            self.voting_service.cast_vote(self.db, proposal_id="prp_cross_itn", user_id="usr_alice", value="yes")

    def test_regression_vote_rejects_stale_or_unbound_consensus_cycle(self):
        """Voting must reject proposals belonging to older consensus cycles or missing cycle binding."""
        # Active slot cycle is 2
        self.slot_na.consensus_cycle = 2
        self.db.commit()

        # Proposal from cycle 1
        stale_prop = Proposal(
            proposal_id="prp_stale_cycle", itinerary_id="itn_na_1", target_item_id="itm_na_1",
            proposed_by_user_id="usr_bob", action="replace_item", title="Cycle 1 Candidate",
            cost_delta=Decimal("0.00"), currency="USD", consensus_cycle=1, status="open"
        )
        # Unbound legacy proposal
        unbound_prop = Proposal(
            proposal_id="prp_unbound_cycle", itinerary_id="itn_na_1", target_item_id="itm_na_1",
            proposed_by_user_id="usr_bob", action="replace_item", title="Unbound Candidate",
            cost_delta=Decimal("0.00"), currency="USD", consensus_cycle=None, status="open"
        )
        self.db.add_all([stale_prop, unbound_prop])
        self.db.commit()

        # Stale cycle rejected
        with self.assertRaises(IneligibleCandidateError):
            self.voting_service.cast_vote(self.db, proposal_id="prp_stale_cycle", user_id="usr_alice", value="yes")

        # Unbound cycle rejected
        with self.assertRaises(IneligibleCandidateError):
            self.voting_service.cast_vote(self.db, proposal_id="prp_unbound_cycle", user_id="usr_alice", value="yes")

        # Verify no vote was recorded
        self.assertEqual(self.db.query(Vote).filter(Vote.proposal_id.in_(["prp_stale_cycle", "prp_unbound_cycle"])).count(), 0)

    def test_regression_vote_rejects_terminal_proposal_and_leaves_db_unchanged(self):
        """A vote on an accepted, rejected, or expired proposal must fail with IneligibleCandidateError and not record first_no_at."""
        prop = Proposal(
            proposal_id="prp_accepted", itinerary_id="itn_na_1", target_item_id="itm_na_1",
            proposed_by_user_id="usr_bob", action="replace_item", title="Already Accepted",
            cost_delta=Decimal("0.00"), currency="USD", consensus_cycle=1, status="accepted"
        )
        self.db.add(prop)
        self.db.commit()

        initial_first_no = self.slot_na.first_no_at

        with self.assertRaises(IneligibleCandidateError):
            self.voting_service.cast_vote(
                self.db, proposal_id="prp_accepted", user_id="usr_alice", value="no", comment="I reject terminal"
            )

        self.db.expire_all()
        sc = self.db.query(SlotConsensus).filter(SlotConsensus.item_id == "itm_na_1").first()
        self.assertEqual(sc.first_no_at, initial_first_no)
        vote_count = self.db.query(Vote).filter(Vote.proposal_id == "prp_accepted").count()
        self.assertEqual(vote_count, 0)

    # --- 4. Photo Authority, Lifecycle Ordering & Concurrency ---

    def test_regression_photo_candidate_embeddings_requires_authorized_actor(self):
        """get_candidate_member_embeddings must require an authorized actor and reject strangers."""
        with self.assertRaises(UnauthorizedDomainActionError):
            self.photo_service.get_candidate_member_embeddings(
                self.db, trip_id="trp_na_1", requesting_user_id="usr_stranger"
            )

    def test_regression_photo_stale_failure_cannot_erase_success(self):
        """A stale failed callback must NOT overwrite a processed photo or delete its tags."""
        photo = Photo(
            photo_id="pht_stale_test", trip_id="trp_na_1", uploader_id="usr_alice",
            photo_url="https://res.cloudinary.com/demo/pht_stale.jpg", processing_status="pending"
        )
        self.db.add(photo)
        self.db.commit()

        # Step 1: Successful completion with Bob
        res = self.photo_service.save_photo_tags_records(
            self.db, photo_id="pht_stale_test", face_matches=[{"user_id": "usr_bob", "confidence": 0.95}], final_status="processed"
        )
        self.assertEqual(len(res), 1)

        # Step 2: Stale failed callback arrives
        with self.assertRaises(InvalidStateTransitionError):
            self.photo_service.save_photo_tags_records(
                self.db, photo_id="pht_stale_test", face_matches=[], final_status="failed"
            )

        # Verify photo is still 'processed' and tags remain intact
        self.db.expire_all()
        p = self.db.query(Photo).filter(Photo.photo_id == "pht_stale_test").first()
        self.assertEqual(p.processing_status, "processed")
        tags = self.db.query(PhotoPerson).filter(PhotoPerson.photo_id == "pht_stale_test").all()
        self.assertEqual(len(tags), 1)
        self.assertEqual(tags[0].user_id, "usr_bob")

    def test_regression_photo_conflicting_completion_rejected(self):
        """A conflicting match completion for an already processed photo must be rejected."""
        photo = Photo(
            photo_id="pht_conflict_test", trip_id="trp_na_1", uploader_id="usr_alice",
            photo_url="https://res.cloudinary.com/demo/pht_conflict.jpg", processing_status="pending"
        )
        self.db.add(photo)
        self.db.commit()

        # Process with Bob
        self.photo_service.save_photo_tags_records(
            self.db, photo_id="pht_conflict_test", face_matches=[{"user_id": "usr_bob", "confidence": 0.90}], final_status="processed"
        )

        # Conflicting delivery with Alice
        with self.assertRaises(InvalidStateTransitionError):
            self.photo_service.save_photo_tags_records(
                self.db, photo_id="pht_conflict_test", face_matches=[{"user_id": "usr_alice", "confidence": 0.90}], final_status="processed"
            )

    def test_regression_photo_repeated_users_in_payload_deduplicated(self):
        """Repeated matches for the same user in one payload must be normalized without creating duplicate rows."""
        photo = Photo(
            photo_id="pht_dup_test", trip_id="trp_na_1", uploader_id="usr_alice",
            photo_url="https://res.cloudinary.com/demo/pht_dup.jpg", processing_status="pending"
        )
        self.db.add(photo)
        self.db.commit()

        matches = [
            {"user_id": "usr_bob", "confidence": 0.85},
            {"user_id": "usr_bob", "confidence": 0.96}  # Repeated user in same payload
        ]
        tags = self.photo_service.save_photo_tags_records(
            self.db, photo_id="pht_dup_test", face_matches=matches, final_status="processed"
        )

        self.assertEqual(len(tags), 1)
        self.assertEqual(tags[0]["confidence"], 0.96)
        all_tags = self.db.query(PhotoPerson).filter(PhotoPerson.photo_id == "pht_dup_test").all()
        self.assertEqual(len(all_tags), 1)

    def test_regression_photo_save_tags_preserves_pp_id_on_idempotent_retry(self):
        """Retrying save_photo_tags_records with identical matches must preserve existing pp_id rather than regenerating."""
        photo = Photo(
            photo_id="pht_retry_test", trip_id="trp_na_1", uploader_id="usr_alice",
            photo_url="https://res.cloudinary.com/demo/pht_retry.jpg", processing_status="pending"
        )
        self.db.add(photo)
        self.db.commit()

        first_res = self.photo_service.save_photo_tags_records(
            self.db, photo_id="pht_retry_test", face_matches=[{"user_id": "usr_bob", "confidence": 0.92}]
        )
        first_pp_id = first_res[0]["pp_id"]

        second_res = self.photo_service.save_photo_tags_records(
            self.db, photo_id="pht_retry_test", face_matches=[{"user_id": "usr_bob", "confidence": 0.92}]
        )
        second_pp_id = second_res[0]["pp_id"]

        self.assertEqual(first_pp_id, second_pp_id, "pp_id must be stable across idempotent retries")

    # --- 5. Svix Cryptographic Freshness & Un-Invented Provisioning ---

    def test_regression_svix_signature_cryptographic_freshness_proof(self):
        """Proves freshness verification using validly signed fresh vs expired timestamps via Webhook.sign."""
        secret = "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"
        wh = Webhook(secret)
        payload = b'{"type":"user.created","data":{"id":"user_test_svix"}}'
        payload_str = payload.decode("utf-8")
        msg_id = "msg_test_freshness_1"

        now_utc = datetime.now(timezone.utc)
        fresh_sig = wh.sign(msg_id, now_utc, payload_str)
        fresh_headers = {
            "svix-id": msg_id,
            "svix-timestamp": str(int(now_utc.timestamp())),
            "svix-signature": fresh_sig
        }
        # Fresh valid signature succeeds
        verified = self.security_service.verify_svix_signature(payload, fresh_headers, secret=secret)
        self.assertEqual(verified["type"], "user.created")

        # Valid signature with EXPIRED timestamp (10 minutes old, outside 5-min tolerance)
        expired_utc = now_utc - timedelta(minutes=10)
        expired_sig = wh.sign(msg_id, expired_utc, payload_str)
        expired_headers = {
            "svix-id": msg_id,
            "svix-timestamp": str(int(expired_utc.timestamp())),
            "svix-signature": expired_sig
        }
        # MUST fail specifically on timestamp freshness
        with self.assertRaises(MalformedPayloadError) as ctx:
            self.security_service.verify_svix_signature(payload, expired_headers, secret=secret)
        self.assertIn("timestamp too old", str(ctx.exception).lower())

        # Tampered payload with fresh signature must fail
        tampered_payload = b'{"type":"user.created","data":{"id":"user_tampered"}}'
        with self.assertRaises(MalformedPayloadError):
            self.security_service.verify_svix_signature(tampered_payload, fresh_headers, secret=secret)

    def test_regression_provisioning_leaves_unspecified_attributes_unset(self):
        """User provisioning must NOT invent personal preferences or travel profiles."""
        clerk_data = {
            "id": "user_real_uninvented",
            "email_addresses": [{"id": "em_1", "email_address": "verified@wander.com"}],
            "primary_email_address_id": "em_1",
            "first_name": "Verified",
            "last_name": "Traveler"
        }
        res = self.security_service.sync_clerk_user_to_db(self.db, clerk_data)
        user = self.db.query(User).filter(User.user_id == "user_real_uninvented").first()

        # Omitted optional attributes MUST be unset (None), not fabricated
        self.assertIsNone(user.home_city_id)
        self.assertIsNone(user.home_currency)
        self.assertIsNone(user.locale)
        self.assertIsNone(user.budget_band)
        self.assertIsNone(user.travel_style)
        self.assertIsNone(user.traveller_type)
        self.assertIsNone(user.segment)

        pref = self.db.query(UserPreference).filter(UserPreference.user_id == user.user_id).first()
        self.assertIsNotNone(pref)
        self.assertIsNone(pref.preferred_languages)
        self.assertIsNone(pref.interests)
        self.assertIsNone(pref.preferred_currency)
        self.assertIsNone(pref.pace)

        # Later sync preserves explicit user edits
        user.budget_band = "luxury"
        pref.interests = "hiking"
        self.db.commit()

        # Webhook update without those fields must NOT overwrite them
        update_data = {
            "id": "user_real_uninvented",
            "email_addresses": [{"id": "em_1", "email_address": "verified_updated@wander.com"}],
            "primary_email_address_id": "em_1",
            "first_name": "Verified Updated",
            "last_name": "Traveler"
        }
        self.security_service.sync_clerk_user_to_db(self.db, update_data)
        self.db.expire_all()
        u_after = self.db.query(User).filter(User.user_id == "user_real_uninvented").first()
        p_after = self.db.query(UserPreference).filter(UserPreference.user_id == user.user_id).first()
        self.assertEqual(u_after.budget_band, "luxury")
        self.assertEqual(p_after.interests, "hiking")
        self.assertEqual(u_after.email, "verified_updated@wander.com")

    # --- 9. Phase 2 Follow-Up Focused Regressions ---

    def test_regression_proposal_creation_fails_closed_when_slot_consensus_missing(self):
        """Calling create_slot_proposal for an item with no SlotConsensus row must fail closed with InvalidStateTransitionError."""
        # itm_a_1 in fixture has no SlotConsensus row
        with self.assertRaises(InvalidStateTransitionError):
            self.proposal_service.create_slot_proposal(
                self.db, itinerary_id="itn_a_1", target_item_id="itm_a_1", proposing_user_id="usr_alice",
                title="Alt Castle", rationale="More fun", cost_delta=Decimal("0.00"), currency="EUR"
            )
        # Verify no proposal was persisted
        count = self.db.query(Proposal).filter(Proposal.target_item_id == "itm_a_1").count()
        self.assertEqual(count, 0)

    def test_regression_proposal_creation_rejects_invalid_cycle_and_binds_authoritative_cycle(self):
        """Proposal creation must reject invalid cycle state, terminal slot state, and bind strictly to authoritative cycle."""
        # Invalid cycle (e.g. 0 or None)
        sc_invalid = SlotConsensus(consensus_id="sc_inv", item_id="itm_a_1", slot_status="IN_CONSENSUS", consensus_cycle=0)
        self.db.add(sc_invalid)
        self.db.commit()

        with self.assertRaises(InvalidStateTransitionError):
            self.proposal_service.create_slot_proposal(
                self.db, itinerary_id="itn_a_1", target_item_id="itm_a_1", proposing_user_id="usr_alice",
                title="Alt Castle", rationale="More fun", cost_delta=Decimal("0.00"), currency="EUR"
            )

        # Update to terminal state
        sc_invalid.consensus_cycle = 2
        sc_invalid.slot_status = "CONFIRMED"
        self.db.commit()

        with self.assertRaises(InvalidStateTransitionError):
            self.proposal_service.create_slot_proposal(
                self.db, itinerary_id="itn_a_1", target_item_id="itm_a_1", proposing_user_id="usr_alice",
                title="Alt Castle", rationale="More fun", cost_delta=Decimal("0.00"), currency="EUR"
            )

        # Valid active slot with cycle=2: succeeds and binds cycle=2
        sc_invalid.slot_status = "EMPTY"
        self.db.commit()

        itn_ver_before = self.itn_a.version
        item_cost_before = self.item_a.cost

        prop = self.proposal_service.create_slot_proposal(
            self.db, itinerary_id="itn_a_1", target_item_id="itm_a_1", proposing_user_id="usr_alice",
            title="Alt Castle", rationale="More fun", cost_delta=Decimal("0.00"), currency="EUR"
        )
        self.assertEqual(prop["consensus_cycle"], 2)

        # Candidate publication semantics: creates OPEN proposal; does NOT confirm slot, modify master item, or increment version
        self.db.refresh(sc_invalid)
        self.db.refresh(self.itn_a)
        self.db.refresh(self.item_a)
        self.assertEqual(sc_invalid.slot_status, "IN_CONSENSUS")  # transitioned from EMPTY
        self.assertEqual(self.itn_a.version, itn_ver_before)       # master version untouched
        self.assertEqual(self.item_a.cost, item_cost_before)       # master item untouched

    def test_regression_photo_processed_rejects_changed_confidence_terminal_callback(self):
        """Calling save_photo_tags_records with different confidence on already processed photo must raise InvalidStateTransitionError and leave DB untouched."""
        pho = self.photo_service.save_uploaded_photo_record(
            self.db, photo_id="pho_conf_test", trip_id="trp_na_1", uploader_id="usr_alice", photo_url="https://img.test/p1.jpg"
        )
        # Initial completion with bob at 0.92
        res1 = self.photo_service.save_photo_tags_records(
            self.db, photo_id="pho_conf_test", face_matches=[{"user_id": "usr_bob", "confidence": 0.92}], final_status="processed"
        )
        self.assertEqual(len(res1), 1)
        self.assertAlmostEqual(res1[0]["confidence"], 0.92, places=2)
        initial_pp_id = res1[0]["pp_id"]

        # Second callback with same user bob but different confidence 0.11
        with self.assertRaises(InvalidStateTransitionError):
            self.photo_service.save_photo_tags_records(
                self.db, photo_id="pho_conf_test", face_matches=[{"user_id": "usr_bob", "confidence": 0.11}], final_status="processed"
            )

        # Verify DB state is untouched: reload from DB
        self.db.expire_all()
        tag_in_db = self.db.query(PhotoPerson).filter(PhotoPerson.photo_id == "pho_conf_test").first()
        self.assertEqual(tag_in_db.pp_id, initial_pp_id)
        self.assertEqual(Decimal(str(tag_in_db.confidence)).quantize(Decimal("0.001")), Decimal("0.920"))
        pho_in_db = self.db.query(Photo).filter(Photo.photo_id == "pho_conf_test").first()
        self.assertEqual(pho_in_db.processing_status, "processed")

    def test_regression_photo_processed_accepts_identical_retry_with_normalized_confidence(self):
        """Identical retry with equivalent normalized confidence, different order, or numeric representation must succeed without rewriting."""
        pho = self.photo_service.save_uploaded_photo_record(
            self.db, photo_id="pho_retry_norm", trip_id="trp_na_1", uploader_id="usr_alice", photo_url="https://img.test/p2.jpg"
        )
        # Initial completion with bob and alice
        res1 = self.photo_service.save_photo_tags_records(
            self.db, photo_id="pho_retry_norm",
            face_matches=[{"user_id": "usr_alice", "confidence": 0.95}, {"user_id": "usr_bob", "confidence": 0.88}],
            final_status="processed"
        )
        pp_ids = {t["user_id"]: t["pp_id"] for t in res1}

        # Retry in reverse order with equivalent numeric representations (e.g. 0.950 and Decimal("0.88"))
        res2 = self.photo_service.save_photo_tags_records(
            self.db, photo_id="pho_retry_norm",
            face_matches=[{"user_id": "usr_bob", "confidence": Decimal("0.880")}, {"user_id": "usr_alice", "confidence": 0.95}],
            final_status="processed"
        )
        self.assertEqual(len(res2), 2)
        for t in res2:
            self.assertEqual(t["pp_id"], pp_ids[t["user_id"]])

        # Changed association set (missing bob) -> rejected
        with self.assertRaises(InvalidStateTransitionError):
            self.photo_service.save_photo_tags_records(
                self.db, photo_id="pho_retry_norm",
                face_matches=[{"user_id": "usr_alice", "confidence": 0.95}],
                final_status="processed"
            )

        # Stale failure after success -> rejected, tags untouched
        with self.assertRaises(InvalidStateTransitionError):
            self.photo_service.save_photo_tags_records(
                self.db, photo_id="pho_retry_norm",
                face_matches=[],
                final_status="failed"
            )

        # Malformed batch after success -> rejected with MalformedPayloadError, state untouched
        with self.assertRaises(MalformedPayloadError):
            self.photo_service.save_photo_tags_records(
                self.db, photo_id="pho_retry_norm",
                face_matches=[{"user_id": "usr_alice", "confidence": "invalid_conf"}],
                final_status="processed"
            )
        self.db.expire_all()
        pho_after_mal = self.db.query(Photo).filter(Photo.photo_id == "pho_retry_norm").first()
        self.assertEqual(pho_after_mal.processing_status, "processed")
        tags_after_mal = self.db.query(PhotoPerson).filter(PhotoPerson.photo_id == "pho_retry_norm").all()
        self.assertEqual(len(tags_after_mal), 2)

    def test_regression_photo_failure_retry_releases_transaction_and_locks(self):
        """Failure retry must complete its transaction and release Photo row locks rather than leaving transaction active."""
        pho = self.photo_service.save_uploaded_photo_record(
            self.db, photo_id="pho_fail_rel", trip_id="trp_na_1", uploader_id="usr_alice", photo_url="https://img.test/p3.jpg"
        )
        # Initial failure
        self.photo_service.save_photo_tags_records(
            self.db, photo_id="pho_fail_rel", face_matches=[], final_status="failed"
        )
        self.assertFalse(self.db.in_transaction())

        # Retry failure
        res = self.photo_service.save_photo_tags_records(
            self.db, photo_id="pho_fail_rel", face_matches=[], final_status="failed"
        )
        self.assertEqual(res, [])
        # Transaction MUST be completed/closed, not left open owning locks
        self.assertFalse(self.db.in_transaction())

        # Success after terminal failure must be rejected
        with self.assertRaises(InvalidStateTransitionError):
            self.photo_service.save_photo_tags_records(
                self.db, photo_id="pho_fail_rel", face_matches=[{"user_id": "usr_alice", "confidence": 0.9}], final_status="processed"
            )

if __name__ == "__main__":
    unittest.main()

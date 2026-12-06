"""
Sharvani Phase 1 Independent Foundation Tests.
Uses standard library unittest with in-memory SQLite and PRAGMA foreign_keys=ON.
Verifies:
1. Isolated session factory and table schema creation.
2. Foreign key enforcement (child insert rejected when parent is missing).
3. ORM write and query persistence.
4. Total test isolation (data from one test does not leak into another).
5. Physical column mapping fidelity on provided & additive models.
"""
import unittest
from datetime import datetime
from sqlalchemy.exc import IntegrityError
from backend.tests.test_db_config import get_test_engine, get_test_session_factory
from backend.app.models.provided import User, Trip, TripMember, Itinerary, ItineraryItem, Proposal, Vote
from backend.app.models.additive import SlotConsensus, Photo, PhotoPerson

class TestDatabaseFoundation(unittest.TestCase):
    def setUp(self):
        # Create fresh, isolated in-memory engine and session for each test
        self.engine = get_test_engine()
        self.SessionFactory = get_test_session_factory(self.engine)
        self.db = self.SessionFactory()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_01_schema_created_successfully(self):
        """Verifies that provided and additive tables exist and can be queried."""
        users_count = self.db.query(User).count()
        self.assertEqual(users_count, 0)
        trips_count = self.db.query(Trip).count()
        self.assertEqual(trips_count, 0)

    def test_02_foreign_key_enforcement(self):
        """Verifies that inserting a Trip without an existing User fails with IntegrityError."""
        orphaned_trip = Trip(
            trip_id="trp_orphan",
            owner_user_id="usr_nonexistent",
            title="Orphan Trip",
            mode="Mode NA"
        )
        self.db.add(orphaned_trip)
        with self.assertRaises(IntegrityError):
            self.db.commit()
        self.db.rollback()

    def test_03_write_and_query_persistence(self):
        """Verifies that parent and child models persist and relate correctly."""
        user = User(
            user_id="usr_alice",
            email="alice@example.com",
            display_name="Alice Explorer",
            status="active"
        )
        self.db.add(user)
        self.db.commit()

        trip = Trip(
            trip_id="trp_paris",
            owner_user_id=user.user_id,
            title="Paris 2026",
            mode="Mode NA",
            status="ACTIVE"
        )
        self.db.add(trip)
        self.db.commit()

        queried_trip = self.db.query(Trip).filter(Trip.trip_id == "trp_paris").first()
        self.assertIsNotNone(queried_trip)
        self.assertEqual(queried_trip.owner_user_id, "usr_alice")
        self.assertEqual(queried_trip.mode, "Mode NA")

    def test_04_test_isolation_guarantee(self):
        """Verifies that records from test_03 do not leak into this test."""
        user = self.db.query(User).filter(User.user_id == "usr_alice").first()
        self.assertIsNone(user, "Test isolation failure: usr_alice leaked across tests!")
        trip = self.db.query(Trip).filter(Trip.trip_id == "trp_paris").first()
        self.assertIsNone(trip, "Test isolation failure: trp_paris leaked across tests!")

    def test_05_slot_consensus_physical_mapping(self):
        """Verifies physical column names on SlotConsensus (item_id, slot_status, consensus_cycle, first_no_at)."""
        user = User(user_id="usr_bob", email="bob@example.com", status="active")
        self.db.add(user)
        self.db.commit()

        trip = Trip(trip_id="trp_tokyo", owner_user_id="usr_bob", title="Tokyo", mode="Mode A")
        self.db.add(trip)
        self.db.commit()

        itinerary = Itinerary(itinerary_id="itn_tokyo", trip_id="trp_tokyo", version=1)
        self.db.add(itinerary)
        self.db.commit()

        item = ItineraryItem(item_id="itm_slot1", itinerary_id="itn_tokyo", title="Morning Shrine")
        self.db.add(item)
        self.db.commit()

        consensus = SlotConsensus(
            consensus_id="slc_slot1",
            item_id="itm_slot1",
            slot_status="IN_CONSENSUS",
            current_round=1,
            consensus_cycle=1,
            first_no_at=datetime.utcnow()
        )
        self.db.add(consensus)
        self.db.commit()

        sc = self.db.query(SlotConsensus).filter(SlotConsensus.item_id == "itm_slot1").first()
        self.assertIsNotNone(sc)
        self.assertEqual(sc.slot_status, "IN_CONSENSUS")
        self.assertEqual(sc.consensus_cycle, 1)

    def test_06_photo_person_physical_mapping(self):
        """Verifies Photo and PhotoPerson physical models (pp_id, photo_id, user_id, confidence)."""
        user = User(user_id="usr_carol", email="carol@example.com", status="active")
        self.db.add(user)
        self.db.commit()

        trip = Trip(trip_id="trp_rome", owner_user_id="usr_carol", title="Rome", mode="Mode NA")
        self.db.add(trip)
        self.db.commit()

        photo = Photo(photo_id="pho_1", trip_id="trp_rome", uploader_id="usr_carol", photo_url="/static/uploads/pho_1.jpg", processing_status="pending")
        self.db.add(photo)
        self.db.commit()

        pp = PhotoPerson(pp_id="php_1", photo_id="pho_1", user_id="usr_carol", confidence=0.985)
        self.db.add(pp)
        self.db.commit()

        queried_pp = self.db.query(PhotoPerson).filter(PhotoPerson.pp_id == "php_1").first()
        self.assertIsNotNone(queried_pp)
        self.assertEqual(queried_pp.user_id, "usr_carol")
        self.assertEqual(float(queried_pp.confidence), 0.985)

if __name__ == "__main__":
    unittest.main()

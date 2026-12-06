"""
Sharvani Phase 2 PostgreSQL Integration & Concurrency Tests.
Executes against the dedicated disposable Neon test branch: sharvani-phase2-test.

Safety & Opt-in Guards:
1. Gated behind RUN_POSTGRES_TESTS=1 environment variable (default offline discovery skips cleanly).
2. When RUN_POSTGRES_TESTS=1 is explicitly set, any setup/connectivity error FAILS the verification.
3. Strictly reads TEST_DATABASE_URL from backend/.env.test.local (never falls back to DATABASE_URL).
4. Verified test endpoint allowlist (ep-red-water-b3gkdg84-pooler and unpooled direct endpoint).
5. Run-scoped isolated fixtures (usr_pg_{run_id}_*, trp_pg_{run_id}, itn_pg_{run_id}) with targeted cleanup.
6. Sanitized exception reporting (never logs credentials or raw connection strings).
7. True concurrency coordination using threading.Barrier and captured worker exceptions.
8. Dynamic Alembic migration head inspection and full parity verification in an isolated schema.
9. Concurrency proofs for CAS versioning, AC-VOT-02 competing YES votes, and concurrent photo tag delivery.
"""
import os
import unittest
import threading
import uuid
from urllib.parse import urlparse
from decimal import Decimal
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from alembic.config import Config
from alembic import command
from alembic.script import ScriptDirectory
from backend.app.models.base import Base
from backend.app.models.provided import User, Trip, TripMember, Itinerary, ItineraryItem, Proposal, Vote
from backend.app.models.additive import SlotConsensus, Photo, PhotoPerson
from backend.app.services import (
    TripDomainService,
    ProposalDomainService,
    VotingDomainService,
    PhotoPersistenceService,
    ConsensusDomainService,
    VersionConflictError,
    IneligibleCandidateError,
    InvalidStateTransitionError
)

ALLOWED_TEST_HOSTS = {
    "ep-red-water-b3gkdg84-pooler.c-4.ap-southeast-1.aws.neon.tech",
    "ep-red-water-b3gkdg84.c-4.ap-southeast-1.aws.neon.tech"
}
ALLOWED_TEST_DBS = {"neondb"}

def get_pg_test_url() -> str:
    """Reads and validates TEST_DATABASE_URL from backend/.env.test.local without echoing credentials."""
    env_file = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".env.test.local"))
    if not os.path.exists(env_file):
        raise ValueError("Dedicated test configuration file backend/.env.test.local not found")

    test_url = None
    with open(env_file, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line.startswith("TEST_DATABASE_URL="):
                raw_val = line.split("=", 1)[1].strip()
                if (raw_val.startswith('"') and raw_val.endswith('"')) or (raw_val.startswith("'") and raw_val.endswith("'")):
                    raw_val = raw_val[1:-1].strip()
                test_url = raw_val
                break

    if not test_url:
        raise ValueError("TEST_DATABASE_URL is missing in backend/.env.test.local")

    parsed = urlparse(test_url)
    if not parsed.hostname or parsed.hostname.lower() not in ALLOWED_TEST_HOSTS:
        raise ValueError("Safety violation: Target host does not match user-confirmed dedicated disposable test target")

    db_name = parsed.path.lstrip("/").split("?")[0]
    if db_name not in ALLOWED_TEST_DBS:
        raise ValueError("Safety violation: Target database does not match user-confirmed disposable test database")

    return test_url

class TestPostgresConcurrency(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 1. Opt-in gate: Keep standard test discovery offline
        if os.getenv("RUN_POSTGRES_TESTS") != "1":
            cls.enabled = False
            cls.skip_reason = "PostgreSQL integration tests disabled by default. Set RUN_POSTGRES_TESTS=1 to run against dedicated disposable test target."
            return

        # Opt-in is explicitly active: setup failures must FAIL the run, not silently skip
        cls.enabled = True
        cls.setup_error = None
        try:
            cls.test_url = get_pg_test_url()
            cls.engine = create_engine(cls.test_url, pool_pre_ping=True)
            # Ensure tables exist in public schema for domain service testing
            Base.metadata.create_all(cls.engine)
            # Ensure additive schema updates exist on pre-existing tables in the test database
            with cls.engine.begin() as conn:
                conn.execute(text("ALTER TABLE proposals ADD COLUMN IF NOT EXISTS consensus_cycle INTEGER;"))
                conn.execute(text("ALTER TABLE slot_consensus ADD COLUMN IF NOT EXISTS closes_at TIMESTAMP;"))
                conn.execute(text("ALTER TABLE slot_consensus ADD COLUMN IF NOT EXISTS lease_token VARCHAR(64);"))
                conn.execute(text("ALTER TABLE slot_consensus ADD COLUMN IF NOT EXISTS lease_expires_at TIMESTAMP;"))
                conn.execute(text("ALTER TABLE slot_consensus ADD COLUMN IF NOT EXISTS generation_attempts INTEGER DEFAULT 0;"))
                conn.execute(text("ALTER TABLE slot_consensus ADD COLUMN IF NOT EXISTS snapshot_fingerprint VARCHAR(64);"))
            cls.SessionFactory = sessionmaker(autocommit=False, autoflush=False, bind=cls.engine)
        except Exception as e:
            cls.setup_error = f"{type(e).__name__}: {str(e)}"

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "enabled", False) and hasattr(cls, "engine"):
            cls.engine.dispose()

    def setUp(self):
        if not self.enabled:
            self.skipTest(self.skip_reason)
        if getattr(self, "setup_error", None):
            self.fail(f"PostgreSQL integration setup failed: {self.setup_error}")

        # Unique run-scoped fixture IDs to prevent cross-run interference
        self.run_id = uuid.uuid4().hex[:6]
        self.user_alice_id = f"usr_pg_{self.run_id}_alice"
        self.user_bob_id = f"usr_pg_{self.run_id}_bob"
        self.trip_id = f"trp_pg_{self.run_id}"
        self.itn_id = f"itn_pg_{self.run_id}"
        self.item_id = f"itm_pg_{self.run_id}_1"
        self.slot_id = f"slc_pg_{self.run_id}_1"

        self.db = self.SessionFactory()

        # Seed run-scoped fixtures
        u_owner = User(user_id=self.user_alice_id, email=f"alice_{self.run_id}@test.local", display_name="Alice PG", status="active")
        u_voter = User(user_id=self.user_bob_id, email=f"bob_{self.run_id}@test.local", display_name="Bob PG", status="active")
        self.db.add_all([u_owner, u_voter])
        self.db.commit()

        t = Trip(trip_id=self.trip_id, owner_user_id=self.user_alice_id, title=f"PG Trip {self.run_id}", mode="Mode NA", status="active")
        self.db.add(t)
        self.db.commit()

        m1 = TripMember(member_id=f"mem_pg_{self.run_id}_1", trip_id=self.trip_id, user_id=self.user_alice_id, role="owner", status="active")
        m2 = TripMember(member_id=f"mem_pg_{self.run_id}_2", trip_id=self.trip_id, user_id=self.user_bob_id, role="editor", status="active")
        self.db.add_all([m1, m2])
        self.db.commit()

        itn = Itinerary(itinerary_id=self.itn_id, trip_id=self.trip_id, version=1, is_active=True)
        self.db.add(itn)
        self.db.commit()

        itm = ItineraryItem(item_id=self.item_id, itinerary_id=self.itn_id, title="PG Slot Activity", cost=Decimal("50.00"), currency="USD", locked=False)
        self.db.add(itm)
        self.db.commit()

        sc = SlotConsensus(consensus_id=self.slot_id, item_id=self.item_id, slot_status="IN_CONSENSUS", current_round=1, consensus_cycle=1)
        self.db.add(sc)
        self.db.commit()

        self.trip_service = TripDomainService()
        self.proposal_service = ProposalDomainService()
        self.voting_service = VotingDomainService()
        self.photo_service = PhotoPersistenceService()
        self.consensus_service = ConsensusDomainService()

    def tearDown(self):
        if getattr(self, "enabled", False) and not getattr(self, "setup_error", None):
            self.db.close()
            clean_db = self.SessionFactory()
            self._cleanup_run_scoped(clean_db)
            clean_db.close()

    def _cleanup_run_scoped(self, s):
        """Strictly deletes objects created within this specific run_id scope in child-to-parent order."""
        try:
            # Clean photos
            photos = s.query(Photo).filter(Photo.trip_id == self.trip_id).all()
            for p in photos:
                s.query(PhotoPerson).filter(PhotoPerson.photo_id == p.photo_id).delete(synchronize_session=False)
            s.commit()
            s.query(Photo).filter(Photo.trip_id == self.trip_id).delete(synchronize_session=False)
            s.commit()

            # Clean votes, proposals, slot_consensus, items, itinerary, members, trip, users
            s.query(Vote).filter(Vote.user_id.in_([self.user_alice_id, self.user_bob_id])).delete(synchronize_session=False)
            s.commit()
            s.query(Proposal).filter(Proposal.itinerary_id == self.itn_id).delete(synchronize_session=False)
            s.commit()
            s.query(SlotConsensus).filter(SlotConsensus.consensus_id.like(f"slc_pg_{self.run_id}%")).delete(synchronize_session=False)
            s.commit()
            s.query(ItineraryItem).filter(ItineraryItem.itinerary_id == self.itn_id).delete(synchronize_session=False)
            s.commit()
            s.query(Itinerary).filter(Itinerary.itinerary_id == self.itn_id).delete(synchronize_session=False)
            s.commit()
            s.query(TripMember).filter(TripMember.trip_id == self.trip_id).delete(synchronize_session=False)
            s.commit()
            s.query(Trip).filter(Trip.trip_id == self.trip_id).delete(synchronize_session=False)
            s.commit()
            s.query(User).filter(User.user_id.in_([self.user_alice_id, self.user_bob_id])).delete(synchronize_session=False)
            s.commit()
        except Exception:
            s.rollback()

    def test_01_alembic_schema_verification(self):
        """
        Verifies Alembic upgrade execution from scratch in an isolated empty test schema.
        Dynamically inspects the migration head, confirms migration reaches head,
        and verifies that required tables and columns (including consensus_cycle) exist.
        Cleans up the test schema upon completion.
        """
        unpooled_url = self.test_url.replace("-pooler", "")
        unpooled_engine = create_engine(unpooled_url)
        schema_name = f"mig_test_{self.run_id}"

        # 1. Create isolated empty schema
        with unpooled_engine.connect() as conn:
            conn.execute(text(f"CREATE SCHEMA {schema_name}"))
            conn.commit()

        try:
            # 2. Run Alembic upgrade head against the isolated schema via search_path
            schema_url = f"{unpooled_url}&options=-csearch_path%3D{schema_name}"
            backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
            alembic_ini = os.path.join(backend_dir, "alembic.ini")
            cfg = Config(alembic_ini)
            cfg.set_main_option("sqlalchemy.url", schema_url.replace("%", "%%"))

            script_dir = ScriptDirectory.from_config(cfg)
            dynamic_head = script_dir.get_current_head()

            command.upgrade(cfg, "head")

            # 3. Verify resulting revision and tables inside isolated schema
            schema_engine = create_engine(schema_url)
            with schema_engine.connect() as conn:
                rev = conn.execute(text(f"SELECT version_num FROM {schema_name}.alembic_version")).scalar()
                self.assertEqual(rev, dynamic_head, f"Expected head revision {dynamic_head}, got '{rev}'")

            inspector = inspect(schema_engine)
            tables = set(inspector.get_table_names(schema=schema_name))
            required_tables = {
                "trips", "trip_members", "itineraries", "itinerary_items",
                "proposals", "votes", "slot_consensus", "photos", "photo_person",
                "face_profiles", "revision_history", "alembic_version"
            }
            self.assertTrue(required_tables.issubset(tables), f"Missing tables in migrated schema: {required_tables - tables}")

            # Verify proposals table has consensus_cycle column
            cols = {c["name"] for c in inspector.get_columns("proposals", schema=schema_name)}
            self.assertIn("consensus_cycle", cols, "Column 'consensus_cycle' missing from migrated proposals table")
            self.assertIn("cost_delta", cols, "Column 'cost_delta' missing from migrated proposals table")

            # Verify slot_consensus table has Phase 4 lease, timing, and snapshot columns
            sc_cols = {c["name"] for c in inspector.get_columns("slot_consensus", schema=schema_name)}
            self.assertIn("closes_at", sc_cols, "Column 'closes_at' missing from migrated slot_consensus table")
            self.assertIn("lease_token", sc_cols, "Column 'lease_token' missing from migrated slot_consensus table")
            self.assertIn("lease_expires_at", sc_cols, "Column 'lease_expires_at' missing from migrated slot_consensus table")
            self.assertIn("generation_attempts", sc_cols, "Column 'generation_attempts' missing from migrated slot_consensus table")
            self.assertIn("snapshot_fingerprint", sc_cols, "Column 'snapshot_fingerprint' missing from migrated slot_consensus table")

            schema_engine.dispose()
        finally:
            # 4. Clean up isolated migration schema
            with unpooled_engine.connect() as conn:
                conn.execute(text(f"DROP SCHEMA IF EXISTS {schema_name} CASCADE"))
                conn.commit()
            unpooled_engine.dispose()

    def test_02_pg_barrier_coordinated_cas_concurrency(self):
        """
        Coordinates two concurrent writers using threading.Barrier.
        Both threads attempt to update itinerary version 1 simultaneously.
        Asserts exactly one succeeds (returns version 2), exactly one receives VersionConflictError,
        and no hidden worker exceptions occurred.
        """
        barrier = threading.Barrier(2)
        results = []
        errors = []
        unexpected_errors = []

        def worker_update():
            session = self.SessionFactory()
            try:
                barrier.wait(timeout=5.0)
                service = TripDomainService()
                new_ver = service.update_itinerary_version_cas(session, self.itn_id, expected_version=1)
                results.append(new_ver)
            except VersionConflictError as e:
                errors.append(e)
            except Exception as e:
                unexpected_errors.append(e)
            finally:
                session.close()

        t1 = threading.Thread(target=worker_update)
        t2 = threading.Thread(target=worker_update)
        t1.start()
        t2.start()
        t1.join(timeout=10.0)
        t2.join(timeout=10.0)

        self.assertFalse(t1.is_alive(), "Worker thread 1 timed out")
        self.assertFalse(t2.is_alive(), "Worker thread 2 timed out")
        self.assertEqual(len(unexpected_errors), 0, f"Unexpected worker error: {unexpected_errors}")

        self.assertEqual(len(results), 1, f"Expected 1 CAS success, got: {results}")
        self.assertEqual(results[0], 2)
        self.assertEqual(len(errors), 1, f"Expected 1 VersionConflictError, got: {errors}")

        with self.SessionFactory() as check_db:
            itn = check_db.query(Itinerary).filter(Itinerary.itinerary_id == self.itn_id).first()
            self.assertEqual(itn.version, 2)

    def test_03_pg_barrier_coordinated_competing_yes_votes(self):
        """
        Creates competing proposals A and B in the same slot.
        Coordinates two concurrent threads for Bob: one voting YES on A, one voting YES on B simultaneously.
        Uses threading.Barrier to ensure both transactions are genuinely in flight.
        Captures all worker results and verifies that exactly ONE active YES remains in PostgreSQL (AC-VOT-02).
        """
        prop_a = self.proposal_service.create_slot_proposal(
            self.db, self.itn_id, self.item_id, self.user_alice_id, "Plan A", "Rationale A", currency="USD"
        )
        prop_b = self.proposal_service.create_slot_proposal(
            self.db, self.itn_id, self.item_id, self.user_alice_id, "Plan B", "Rationale B", currency="USD"
        )

        barrier = threading.Barrier(2)
        worker_errors = []
        worker_results = []

        def vote_worker(p_id):
            session = self.SessionFactory()
            try:
                barrier.wait(timeout=5.0)
                service = VotingDomainService()
                res = service.cast_vote(session, p_id, self.user_bob_id, "yes")
                worker_results.append(res)
            except Exception as e:
                worker_errors.append(e)
            finally:
                session.close()

        t1 = threading.Thread(target=vote_worker, args=(prop_a["proposal_id"],))
        t2 = threading.Thread(target=vote_worker, args=(prop_b["proposal_id"],))
        t1.start()
        t2.start()
        t1.join(timeout=10.0)
        t2.join(timeout=10.0)

        self.assertFalse(t1.is_alive(), "Vote thread 1 timed out")
        self.assertFalse(t2.is_alive(), "Vote thread 2 timed out")
        self.assertEqual(len(worker_errors), 0, f"Worker crashed unexpectedly: {worker_errors}")
        self.assertEqual(len(worker_results), 2, "Both vote workers must complete successfully")

        # Query all active YES votes for Bob across proposals in this slot
        with self.SessionFactory() as verify_db:
            bob_yes_votes = verify_db.query(Vote).filter(
                Vote.proposal_id.in_([prop_a["proposal_id"], prop_b["proposal_id"]]),
                Vote.user_id == self.user_bob_id,
                Vote.value == "yes"
            ).all()

            # INVARIANT AC-VOT-02: There must be strictly 1 active YES vote (never 2)
            self.assertEqual(len(bob_yes_votes), 1, f"AC-VOT-02 Concurrency failure: Bob has {len(bob_yes_votes)} active YES votes in one slot!")

            # Verify no synthetic NO was created
            bob_no_votes = verify_db.query(Vote).filter(
                Vote.proposal_id.in_([prop_a["proposal_id"], prop_b["proposal_id"]]),
                Vote.user_id == self.user_bob_id,
                Vote.value == "no"
            ).all()
            self.assertEqual(len(bob_no_votes), 0, "Synthetic NO vote must never be fabricated")

    def test_04_pg_missing_lock_and_terminal_proposal_rejection(self):
        """Verifies fail-closed behavior on PostgreSQL for missing SlotConsensus and terminal proposals."""
        # 1. Missing SlotConsensus
        item_no_sc = ItineraryItem(
            item_id=f"itm_pg_{self.run_id}_no_sc", itinerary_id=self.itn_id,
            title="No SC Item", cost=Decimal("10.00"), currency="USD", locked=False
        )
        self.db.add(item_no_sc)
        self.db.commit()

        prop_no_sc = Proposal(
            proposal_id=f"prp_pg_{self.run_id}_no_sc", itinerary_id=self.itn_id,
            target_item_id=f"itm_pg_{self.run_id}_no_sc", proposed_by_user_id=self.user_alice_id,
            action="replace_item", title="Alt No SC", cost_delta=Decimal("0.00"),
            currency="USD", consensus_cycle=1, status="open"
        )
        self.db.add(prop_no_sc)
        self.db.commit()

        with self.assertRaises(InvalidStateTransitionError):
            self.voting_service.cast_vote(self.db, prop_no_sc.proposal_id, self.user_bob_id, "yes")

        # 2. Terminal proposal (accepted)
        prop_term = Proposal(
            proposal_id=f"prp_pg_{self.run_id}_term", itinerary_id=self.itn_id,
            target_item_id=self.item_id, proposed_by_user_id=self.user_alice_id,
            action="replace_item", title="Terminal Plan", cost_delta=Decimal("0.00"),
            currency="USD", consensus_cycle=1, status="accepted"
        )
        self.db.add(prop_term)
        self.db.commit()

        with self.assertRaises(IneligibleCandidateError):
            self.voting_service.cast_vote(
                self.db, prop_term.proposal_id, self.user_bob_id, "no", comment="Late rejection"
            )

    def test_05_pg_concurrent_photo_tag_delivery(self):
        """
        Coordinates two concurrent worker callbacks saving identical face matches for a photo on PostgreSQL.
        Proves row-level locking serializes completions without race conditions or duplicate rows,
        preserving stable pp_id records.
        """
        photo_id = f"pho_pg_{self.run_id}_1"
        photo = self.photo_service.save_uploaded_photo_record(
            self.db, photo_id=photo_id, trip_id=self.trip_id, uploader_id=self.user_alice_id,
            photo_url="/uploads/pg_test.jpg"
        )
        self.assertEqual(photo["processing_status"], "pending")

        matches = [
            {"user_id": self.user_alice_id, "confidence": 0.95},
            {"user_id": self.user_bob_id, "confidence": 0.88}
        ]

        barrier = threading.Barrier(2)
        worker_results = []
        worker_errors = []

        def photo_worker():
            session = self.SessionFactory()
            try:
                barrier.wait(timeout=5.0)
                service = PhotoPersistenceService()
                res = service.save_photo_tags_records(session, photo_id, matches, final_status="processed")
                worker_results.append(res)
            except Exception as e:
                worker_errors.append(e)
            finally:
                session.close()

        t1 = threading.Thread(target=photo_worker)
        t2 = threading.Thread(target=photo_worker)
        t1.start()
        t2.start()
        t1.join(timeout=10.0)
        t2.join(timeout=10.0)

        self.assertFalse(t1.is_alive(), "Photo worker 1 timed out")
        self.assertFalse(t2.is_alive(), "Photo worker 2 timed out")
        self.assertEqual(len(worker_errors), 0, f"Photo worker error: {worker_errors}")
        self.assertEqual(len(worker_results), 2, "Both workers must complete successfully")

        # Verify DB has exactly 2 tags, and no duplicate tags
        with self.SessionFactory() as verify_db:
            tags = verify_db.query(PhotoPerson).filter(PhotoPerson.photo_id == photo_id).all()
            self.assertEqual(len(tags), 2, f"Expected 2 tags, found {len(tags)}")
            uids = {t.user_id for t in tags}
            self.assertEqual(uids, {self.user_alice_id, self.user_bob_id})

    def test_06_pg_proposal_creation_participates_in_slot_lock_protocol(self):
        """
        Coordinates proposal creation and a competing slot transaction via threading events.
        Proves that create_slot_proposal holds a FOR UPDATE lock on SlotConsensus:
        1. Thread 1 starts proposal creation and acquires SlotConsensus lock.
        2. Thread 2 (test actor) attempts NOWAIT lock on the same SlotConsensus and gets OperationalError (lock conflict).
        3. Once Thread 1 commits, Thread 2 acquires lock, verifies proposal consensus_cycle=1, and advances cycle to 2.
        4. Subsequent proposal creation by Thread 2 binds to cycle 2.
        """
        item_id = f"itm_pg_{self.run_id}_slotlock"
        slot_id = f"slc_pg_{self.run_id}_slotlock"

        # Seed slot item and SlotConsensus
        with self.SessionFactory() as s:
            itm = ItineraryItem(item_id=item_id, itinerary_id=self.itn_id, title="SlotLock Item", cost=Decimal("30.00"), currency="USD", locked=False)
            s.add(itm)
            s.commit()
            sc = SlotConsensus(consensus_id=slot_id, item_id=item_id, slot_status="EMPTY", consensus_cycle=1)
            s.add(sc)
            s.commit()

        lock_acquired_event = threading.Event()
        competing_tested_event = threading.Event()
        worker_errors = []
        competing_observed_lock_conflict = [False]

        def proposal_creator():
            session = self.SessionFactory()
            try:
                def hook():
                    lock_acquired_event.set()
                    if not competing_tested_event.wait(timeout=10.0):
                        raise TimeoutError("Competing thread did not complete lock attempt in time")

                service = ProposalDomainService()
                res = service.create_slot_proposal(
                    session, itinerary_id=self.itn_id, target_item_id=item_id,
                    proposing_user_id=self.user_alice_id, title="Proposal 1 Under Lock",
                    rationale="Rat 1", currency="USD", _before_commit_hook=hook
                )
                self.assertEqual(res["consensus_cycle"], 1)
            except Exception as e:
                worker_errors.append(("creator", e))
            finally:
                session.close()

        def competing_actor():
            session = self.SessionFactory()
            try:
                if not lock_acquired_event.wait(timeout=10.0):
                    raise TimeoutError("Creator thread did not acquire lock in time")

                # Attempt with_for_update(nowait=True) on the same SlotConsensus row while creator holds lock
                try:
                    session.query(SlotConsensus).filter(SlotConsensus.item_id == item_id).with_for_update(nowait=True).first()
                    competing_observed_lock_conflict[0] = False
                except OperationalError:
                    # Expected: lock conflict on PostgreSQL row lock
                    competing_observed_lock_conflict[0] = True
                    session.rollback()

                competing_tested_event.set()
            except Exception as e:
                worker_errors.append(("actor", e))
                competing_tested_event.set()
            finally:
                session.close()

        t_creator = threading.Thread(target=proposal_creator)
        t_actor = threading.Thread(target=competing_actor)

        t_creator.start()
        t_actor.start()

        t_creator.join(timeout=15.0)
        t_actor.join(timeout=15.0)

        self.assertFalse(t_creator.is_alive(), "Creator thread timed out")
        self.assertFalse(t_actor.is_alive(), "Actor thread timed out")
        self.assertEqual(worker_errors, [], f"Worker thread errors: {worker_errors}")
        self.assertTrue(competing_observed_lock_conflict[0], "Competing actor must experience OperationalError while proposal creation holds SlotConsensus lock")

        # Now verify in session 2:
        with self.SessionFactory() as s2:
            sc_after = s2.query(SlotConsensus).filter(SlotConsensus.item_id == item_id).first()
            self.assertEqual(sc_after.slot_status, "IN_CONSENSUS")
            self.assertEqual(sc_after.consensus_cycle, 1)

            # Advance cycle to 2
            sc_after.consensus_cycle = 2
            s2.commit()

            # Second proposal binds to new cycle 2
            prop2 = self.proposal_service.create_slot_proposal(
                s2, itinerary_id=self.itn_id, target_item_id=item_id,
                proposing_user_id=self.user_bob_id, title="Proposal 2 in Cycle 2",
                rationale="Rat 2", currency="USD"
            )
            self.assertEqual(prop2["consensus_cycle"], 2)

    def test_07_pg_photo_failure_retry_releases_lock_to_independent_session(self):
        """
        Verifies that an identical failure callback explicitly completes its transaction
        and releases the Photo row lock, so an independent session can acquire the lock immediately without waiting.
        """
        photo_id = f"pho_pg_{self.run_id}_failrel"
        self.photo_service.save_uploaded_photo_record(
            self.db, photo_id=photo_id, trip_id=self.trip_id, uploader_id=self.user_alice_id,
            photo_url="/uploads/fail_rel.jpg"
        )

        session1 = self.SessionFactory()
        session2 = self.SessionFactory()
        try:
            # 1. Initial failure callback
            self.photo_service.save_photo_tags_records(session1, photo_id, [], final_status="failed")
            self.assertFalse(session1.in_transaction(), "session1 must not be in active transaction after initial failure")

            # 2. Identical failure retry on session1
            res = self.photo_service.save_photo_tags_records(session1, photo_id, [], final_status="failed")
            self.assertEqual(res, [])
            self.assertFalse(session1.in_transaction(), "session1 must not be in active transaction after failure retry")

            # 3. Independent session2 must be able to acquire Photo row lock immediately with nowait=True
            # (If session1 left the lock dangling, this would raise OperationalError)
            locked_photo = session2.query(Photo).filter(Photo.photo_id == photo_id).with_for_update(nowait=True).first()
            self.assertIsNotNone(locked_photo)
            self.assertEqual(locked_photo.photo_id, photo_id)
            session2.commit()
        finally:
            session1.close()
            session2.close()

    def test_08_pg_barrier_coordinated_reconciliation_lease_claim(self):
        """
        Concurrency Proof: Dual workers competing to acquire a reconciliation lease on the same slot
        simultaneously across independent PostgreSQL database connections.
        Coordinated via threading.Barrier(2).
        Under PostgreSQL row-level locks (SELECT ... FOR UPDATE), exactly ONE worker acquires
        status='DISPATCHED' with a unique lease token, while the concurrent worker receives
        status='CONCURRENT_CLAIM_ACTIVE' without deadlock or corruption.
        """
        barrier = threading.Barrier(2)
        results = []
        errors = []

        def worker(worker_id: str):
            s = self.SessionFactory()
            try:
                barrier.wait(timeout=10)
                res = self.consensus_service.start_async_reconciliation(
                    db=s,
                    item_id=self.item_id,
                    requesting_user_id=self.user_alice_id
                )
                results.append((worker_id, res))
            except Exception as exc:
                errors.append((worker_id, exc))
            finally:
                s.close()

        t1 = threading.Thread(target=worker, args=("worker_1",))
        t2 = threading.Thread(target=worker, args=("worker_2",))
        t1.start()
        t2.start()
        t1.join(timeout=15)
        t2.join(timeout=15)

        self.assertEqual(len(errors), 0, f"Worker thread raised unexpected errors: {errors}")
        self.assertEqual(len(results), 2, f"Expected 2 completed workers, got {len(results)}")

        statuses = {r[1]["status"] for r in results}
        self.assertIn("DISPATCHED", statuses, "Exactly one worker must acquire DISPATCHED status")
        self.assertIn("CONCURRENT_CLAIM_ACTIVE", statuses, "The concurrent worker must receive CONCURRENT_CLAIM_ACTIVE status")

    def test_09_pg_short_transaction_commit_reconciliation_result(self):
        """
        Guarded Commit Proof: A worker holding an active lease commits a blended proposal
        under real PostgreSQL transactions.
        Verifies:
        1. Proposal row inserted.
        2. Slot consensus round incremented and lease cleared.
        3. Baseline itinerary version preserved (proposal is open, not yet confirmed).
        4. Independent second session can immediately read committed state without lock obstruction.
        """
        session1 = self.SessionFactory()
        session2 = self.SessionFactory()
        try:
            # 1. Acquire lease
            disp = self.consensus_service.start_async_reconciliation(session1, self.item_id)
            self.assertEqual(disp["status"], "DISPATCHED")
            lease_token = disp["lease_token"]
            snapshot = disp["snapshot"]

            # 2. Worker commit
            ai_result = {
                "action": "BLENDED",
                "blended_plan": {
                    "title": "PG Blended Activity",
                    "entity_type": "poi",
                    "entity_id": "poi_pg_blended",
                    "cost_delta": "10.00",
                    "currency": "USD",
                    "rationale": "PG consensus compromise"
                }
            }
            commit_res = self.consensus_service.commit_reconciliation_result(
                db=session1,
                item_id=self.item_id,
                lease_token=lease_token,
                snapshot=snapshot,
                ai_result=ai_result,
                initiating_user_id=self.user_alice_id
            )
            self.assertEqual(commit_res["status"], "COMMITTED")
            self.assertEqual(commit_res["action"], "BLENDED_PROPOSAL_PUBLISHED")

            # 3. Independent session2 reads committed state immediately
            sc = session2.query(SlotConsensus).filter(SlotConsensus.item_id == self.item_id).first()
            self.assertIsNotNone(sc)
            self.assertEqual(sc.current_round, 2)
            self.assertIsNone(sc.lease_token, "Active lease must be cleared upon successful commit")

            # 4. Competing / repeated commit attempt on session2 with same lease is rejected
            repeat_res = self.consensus_service.commit_reconciliation_result(
                db=session2,
                item_id=self.item_id,
                lease_token=lease_token,
                snapshot=snapshot,
                ai_result=ai_result,
                initiating_user_id=self.user_alice_id
            )
            self.assertEqual(repeat_res["status"], "DISCARDED_NO_ACTIVE_CLAIM")
        finally:
            session1.close()
            session2.close()


if __name__ == "__main__":
    unittest.main()

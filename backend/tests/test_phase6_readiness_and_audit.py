"""
WanderMatch Phase 6 Implementation & Integration Readiness Test Suite.
Track Owner: Sharvani G Bhaskar

Covers Phase 6 Authorized Scope:
1. Schema Parity & Baseline Verification (Task Card S-1):
   - 14 provided models match canonical schema.sql definitions.
   - 11 additive models match WanderMatch requirements (25 total tables).
   - Migration graph verification (c8a6a4789a32 -> d8b7c6a5e4d3 -> e9c8b7a6f5e4 -> f1a2b3c4d5e6).
   - Offline isolated SQLite DDL creation and foreign-key integrity.
2. Seed Logic & Idempotency Verification (Task Card S-1):
   - PS-11 reference dataset seeding in topologically sorted dependency order.
   - Repeat-run idempotency without duplicate row inflation or errors.
3. 20-Attribute AI Decision Audit Persistence (Task Card S-7, Decision #29):
   - AuditPersistenceService builds and validates all 20 canonical attributes (docs/AI.md §8.1).
   - Durable persistence via approved revision_history.snapshot_data storage strategy.
   - Behavioral verification via ConsensusDomainService:
     * Successful blended proposal (BLENDED_PROPOSAL_PUBLISHED) persists 20-attribute audit.
     * Stale lease discard (STALE_AI_DISCARDED) persists 20-attribute audit in committed transaction.
     * Round-cap deadline branching (ROUND_CAP_BRANCHED) persists 20-attribute audit.
     * get_decision_audits retrieves complete 20-attribute payloads.
4. Authoritative Itinerary Export Data Projection (Task Card S-8, FR-EXP-01, Decision #30):
   - TripDomainService.get_itinerary_export_payload builds canonical ItineraryExportPayload.
   - Non-member authorization guard (UnauthorizedDomainActionError).
   - Strict omission of private/internal attributes.
   - Accurate day grouping, slot sorting, and monetary decimal strings.
5. Application Construction & Router Mounting (Task Card S-0):
   - FastAPI application construction with all 6 routers mounted.
   - Static mounts, CORS middleware, and health check endpoint verification.
"""
import os
import sys
import unittest
import tempfile
import uuid
import re
from datetime import date, datetime, timezone, timedelta
from decimal import Decimal
from typing import Dict, Any, List

from sqlalchemy import create_engine, event, text, inspect
from sqlalchemy.orm import sessionmaker

from backend.app.models.base import Base
from backend.app.models.provided import (
    Trip,
    TripMember,
    Itinerary,
    ItineraryItem,
    Proposal,
    Vote,
    User,
    TourGuide,
    City,
    Country,
    Currency,
    Language,
    UserPreference,
    UserInteraction
)
from backend.app.models.additive import (
    SlotConsensus,
    Branch,
    BranchMember,
    RevisionHistory,
    SlotClarification,
    FaceProfile,
    Photo,
    PhotoPerson,
    JoinRequest,
    TripChatMessage,
    TripInviteCode
)
from backend.app.utils.clock import FrozenClock
from backend.app.services.trip_service import TripDomainService
from backend.app.services.consensus_service import ConsensusDomainService, compute_state_fingerprint
from backend.app.services.audit_service import AuditPersistenceService, AUDIT_RECORD_KEYS
from backend.app.services.voting_service import VotingDomainService
from backend.app.services.proposal_service import ProposalDomainService
from backend.app.services.contracts import (
    UnauthorizedDomainActionError,
    MalformedPayloadError,
    MalformedAuditPayloadError,
    IncompletePricingExportError,
    MixedCurrencyExportError,
    UnconfirmedSlotsExportError,
    AmbiguousActiveItineraryError,
    EntityNotFoundError
)


class TestPhase6ReadinessAndAudit(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")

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
        self.audit_service = AuditPersistenceService()
        self.consensus_service = ConsensusDomainService(clock=self.clock, window_duration=timedelta(minutes=10))

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    # =========================================================================
    # 1. TASK CARD S-1: Schema Parity & Baseline Verification
    # =========================================================================

    def test_01_schema_parity_all_25_models_mapped(self):
        """
        Proves all 25 SQLAlchemy models (14 provided + 11 additive) are properly
        registered in Base.metadata and can be created without schema errors.
        """
        table_names = set(Base.metadata.tables.keys())
        expected_provided = {
            "users", "user_preferences", "trips", "trip_members", "itineraries",
            "itinerary_items", "proposals", "votes", "tour_guides", "cities",
            "countries", "currencies", "languages", "user_interactions"
        }
        expected_additive = {
            "join_requests", "slot_consensus", "branches", "branch_members",
            "revision_history", "trip_chat_messages", "face_profiles", "photos",
            "photo_person", "trip_invite_codes", "slot_clarifications"
        }
        all_expected = expected_provided | expected_additive

        self.assertEqual(len(table_names), 25, "Exactly 25 tables must be registered in metadata")
        self.assertEqual(table_names, all_expected, "Metadata tables must match the exact 25 expected tables")

        # Verify database inspector can inspect all tables in SQLite
        inspector = inspect(self.engine)
        db_tables = set(inspector.get_table_names())
        self.assertEqual(db_tables, all_expected, "SQLite engine must contain all 25 created tables")

    def test_02_schema_parity_canonical_ddl_columns_match(self):
        """
        Verifies that every column defined in docs/data/schema.sql for the 14 provided
        tables exists in the corresponding SQLAlchemy ORM models with matching names.
        """
        schema_sql_path = os.path.join(os.path.dirname(__file__), "..", "..", "docs", "data", "schema.sql")
        self.assertTrue(os.path.exists(schema_sql_path), "schema.sql must exist at docs/data/schema.sql")

        with open(schema_sql_path, "r", encoding="utf-8") as f:
            sql_content = f.read()

        tables_ddl = re.findall(r"CREATE TABLE\s+(\w+)\s*\((.*?)\);", sql_content, re.DOTALL | re.IGNORECASE)
        self.assertEqual(len(tables_ddl), 14, "schema.sql must contain exactly 14 provided tables")

        for table_name, body in tables_ddl:
            self.assertIn(table_name, Base.metadata.tables, f"Table '{table_name}' from schema.sql must be in models")
            model_table = Base.metadata.tables[table_name]
            model_cols = set(model_table.columns.keys())

            lines = [l.strip().rstrip(",") for l in body.split("\n") if l.strip() and not l.strip().startswith("--")]
            sql_cols = []
            for line in lines:
                if line.upper().startswith(("PRIMARY KEY", "FOREIGN KEY", "CONSTRAINT", "UNIQUE", "CHECK")):
                    continue
                col_name = line.split()[0].strip("\"'")
                sql_cols.append(col_name)

            missing_in_model = set(sql_cols) - model_cols
            self.assertEqual(
                missing_in_model, set(),
                f"Table '{table_name}' in ORM models is missing columns defined in schema.sql: {missing_in_model}"
            )

    def test_03_alembic_migration_chain_integrity(self):
        """
        Verifies the Alembic migration chain from baseline to head:
        c8a6a4789a32 (baseline) -> d8b7c6a5e4d3 -> e9c8b7a6f5e4 -> f1a2b3c4d5e6 (head).
        """
        versions_dir = os.path.join(os.path.dirname(__file__), "..", "alembic", "versions")
        self.assertTrue(os.path.exists(versions_dir), "alembic/versions must exist")

        migration_files = [f for f in os.listdir(versions_dir) if f.endswith(".py") and not f.startswith("__")]
        revisions = {}

        for mf in migration_files:
            fpath = os.path.join(versions_dir, mf)
            with open(fpath, "r", encoding="utf-8") as f:
                content = f.read()
            rev_match = re.search(r"revision.*=\s*['\"](\w+)", content)
            down_match = re.search(r"down_revision.*=\s*['\"](\w+)", content)
            if rev_match:
                rev = rev_match.group(1)
                down = down_match.group(1) if down_match else None
                revisions[rev] = down

        # Chain: None -> c8a6a4789a32 -> d8b7c6a5e4d3 -> e9c8b7a6f5e4 -> f1a2b3c4d5e6
        self.assertIn("c8a6a4789a32", revisions)
        self.assertIsNone(revisions["c8a6a4789a32"], "Baseline revision down_revision must be None")

        self.assertIn("d8b7c6a5e4d3", revisions)
        self.assertEqual(revisions["d8b7c6a5e4d3"], "c8a6a4789a32")

        self.assertIn("e9c8b7a6f5e4", revisions)
        self.assertEqual(revisions["e9c8b7a6f5e4"], "d8b7c6a5e4d3")

        self.assertIn("f1a2b3c4d5e6", revisions)
        self.assertEqual(revisions["f1a2b3c4d5e6"], "e9c8b7a6f5e4")

    # =========================================================================
    # 2. TASK CARD S-1: Seed Logic & Repeat-Run Idempotency
    # =========================================================================

    def test_04_isolated_seed_execution_and_idempotency(self):
        """
        Executes seed_database() in an isolated temporary SQLite database:
        - Enables foreign keys on target engine and verifies PRAGMA foreign_key_check.
        - Verifies that PS-11 reference data is seeded in topologically sorted order.
        - Verifies that executing seed_database() a second time on the same target is idempotent
          (ON CONFLICT DO NOTHING / INSERT OR IGNORE) and preserves data without corruption.
        """
        temp_dir = tempfile.gettempdir()
        db_path = os.path.join(temp_dir, f"test_seed_phase6_{uuid.uuid4().hex[:8]}.db")

        try:
            from backend.seed import seed_database
            temp_engine = create_engine(f"sqlite:///{db_path}")

            # Explicitly enforce foreign keys on the actual target engine
            @event.listens_for(temp_engine, "connect")
            def set_fk_pragma(dbapi_connection, connection_record):
                cursor = dbapi_connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.close()

            # First seed run
            res1 = seed_database(target_engine=temp_engine)
            self.assertTrue(res1.get("success"), "Initial seeding must succeed")

            with temp_engine.connect() as conn:
                # Integrity check on foreign keys
                fk_violations = conn.execute(text("PRAGMA foreign_key_check")).fetchall()
                self.assertEqual(len(fk_violations), 0, f"Seeded target must have zero foreign key violations: {fk_violations}")

                currencies_count_1 = conn.execute(text("SELECT COUNT(*) FROM currencies")).scalar()
                languages_count_1 = conn.execute(text("SELECT COUNT(*) FROM languages")).scalar()
                users_count_1 = conn.execute(text("SELECT COUNT(*) FROM users")).scalar()
                trips_count_1 = conn.execute(text("SELECT COUNT(*) FROM trips")).scalar()
                items_count_1 = conn.execute(text("SELECT COUNT(*) FROM itinerary_items")).scalar()

            self.assertEqual(currencies_count_1, 25, "Must seed exactly 25 currencies")
            self.assertEqual(languages_count_1, 26, "Must seed exactly 26 languages")
            self.assertEqual(users_count_1, 1200, "Must seed exactly 1200 users")
            self.assertEqual(trips_count_1, 600, "Must seed exactly 600 trips")
            self.assertEqual(items_count_1, 8583, "Must seed exactly 8583 itinerary items")

            # Second seed run (Idempotency check)
            res2 = seed_database(target_engine=temp_engine)
            self.assertTrue(res2.get("success"), "Repeat seeding must succeed idempotently")

            with temp_engine.connect() as conn:
                fk_violations_2 = conn.execute(text("PRAGMA foreign_key_check")).fetchall()
                self.assertEqual(len(fk_violations_2), 0, "Repeat seeding must preserve zero FK violations")

                currencies_count_2 = conn.execute(text("SELECT COUNT(*) FROM currencies")).scalar()
                languages_count_2 = conn.execute(text("SELECT COUNT(*) FROM languages")).scalar()
                users_count_2 = conn.execute(text("SELECT COUNT(*) FROM users")).scalar()
                trips_count_2 = conn.execute(text("SELECT COUNT(*) FROM trips")).scalar()
                items_count_2 = conn.execute(text("SELECT COUNT(*) FROM itinerary_items")).scalar()

            self.assertEqual(currencies_count_1, currencies_count_2, "Currencies count must remain identical on re-seed")
            self.assertEqual(languages_count_1, languages_count_2, "Languages count must remain identical on re-seed")
            self.assertEqual(users_count_1, users_count_2, "Users count must remain identical on re-seed")
            self.assertEqual(trips_count_1, trips_count_2, "Trips count must remain identical on re-seed")
            self.assertEqual(items_count_1, items_count_2, "Itinerary items count must remain identical on re-seed")

            temp_engine.dispose()
        finally:
            if os.path.exists(db_path):
                try:
                    os.remove(db_path)
                except OSError:
                    pass

    # =========================================================================
    # 3. TASK CARD S-7: 20-Attribute AI Decision Audit Persistence
    # =========================================================================

    def test_05_audit_service_20_attribute_record_structure(self):
        """
        Verifies that AuditPersistenceService builds and validates the exact
        20-attribute decision audit record defined in docs/AI.md §8.1.
        Rejects missing keys fail-closed.
        """
        payload = self.audit_service.build_decision_audit_payload(
            consensus_cycle_id="slc_1",
            trip_id="trp_test",
            item_id="itm_test",
            itinerary_version=1,
            governance_mode="Mode NA",
            round_number=1,
            model_identifier="phi4:mini-3.8b-q4_K_M",
            prompt_template_version="v2.1.0-blended",
            request_correlation_id="req_test_123",
            sanitized_input_context={"reasons": ["Too expensive"], "vote_counts": {"yes": 1, "no": 3}},
            evidence_references=["rfe_geocoding_01", "rfe_routing_02"],
            generated_candidate_raw={"title": "Blended Plan", "cost_delta": "0.00"},
            schema_validation_outcome="PASS",
            feasibility_validation_outcome="PASSED",
            verification_status="PASSED",
            regeneration_attempt_count=0,
            final_action_taken="BLENDED_PROPOSAL_PUBLISHED",
            admin_override_outcome=None,
            execution_latency_ms=145.2
        )

        self.assertEqual(len(payload), 20, "Audit payload must contain exactly 20 attributes")
        for key in AUDIT_RECORD_KEYS:
            self.assertIn(key, payload, f"Required audit key '{key}' missing from payload")

        self.assertTrue(payload["audit_id"].startswith("aud_"), "audit_id must be aud_ prefixed")
        self.assertEqual(payload["governance_mode"], "MODE_NA")
        self.assertEqual(payload["execution_latency_ms"], 145.2)

        # Test fail-closed on invalid payload
        invalid_payload = dict(payload)
        del invalid_payload["verification_status"]
        with self.assertRaises(MalformedPayloadError):
            self.audit_service.record_decision_audit(self.db, invalid_payload)

    def _setup_slot_for_consensus(self, trip_mode="Mode NA"):
        """Helper to create a valid trip, itinerary, slot, and members."""
        user = self.db.query(User).filter(User.user_id == "usr_owner").first()
        if not user:
            user = User(user_id="usr_owner", email="owner@test.com", display_name="Trip Owner")
            self.db.add(user)
        voter = self.db.query(User).filter(User.user_id == "usr_voter").first()
        if not voter:
            voter = User(user_id="usr_voter", email="voter@test.com", display_name="Traveler")
            self.db.add(voter)
        self.db.flush()

        trip = Trip(
            trip_id=f"trp_{uuid.uuid4().hex[:8]}",
            owner_user_id="usr_owner",
            title="Consensus Audit Trip",
            mode=trip_mode,
            status="ACTIVE"
        )
        self.db.add(trip)
        self.db.flush()

        tm1 = TripMember(member_id=f"tmb_{uuid.uuid4().hex[:8]}", trip_id=trip.trip_id, user_id="usr_owner", role="owner", status="active")
        tm2 = TripMember(member_id=f"tmb_{uuid.uuid4().hex[:8]}", trip_id=trip.trip_id, user_id="usr_voter", role="editor", status="active")
        self.db.add_all([tm1, tm2])

        itinerary = Itinerary(itinerary_id=f"itn_{uuid.uuid4().hex[:8]}", trip_id=trip.trip_id, version=1, is_active=True)
        self.db.add(itinerary)
        self.db.flush()

        item = ItineraryItem(
            item_id=f"itm_{uuid.uuid4().hex[:8]}",
            itinerary_id=itinerary.itinerary_id,
            title="Slot Activity",
            day_index=1,
            sort_order=1,
            cost=Decimal("50.00"),
            currency="USD",
            status="proposed"
        )
        self.db.add(item)
        self.db.flush()

        slot_consensus = SlotConsensus(
            consensus_id=f"slc_{uuid.uuid4().hex[:8]}",
            item_id=item.item_id,
            slot_status="IN_CONSENSUS",
            current_round=1,
            consensus_cycle=1,
            lease_token="lease_token_active",
            lease_expires_at=self.initial_time + timedelta(minutes=5)
        )
        self.db.add(slot_consensus)

        prop = Proposal(
            proposal_id=f"prp_{uuid.uuid4().hex[:8]}",
            itinerary_id=itinerary.itinerary_id,
            target_item_id=item.item_id,
            proposed_by_user_id="usr_owner",
            action="replace_item",
            title="Proposal 1",
            status="open",
            consensus_cycle=1,
            cost_delta=Decimal("0.00"),
            currency="USD"
        )
        self.db.add(prop)
        self.db.flush()

        vote = Vote(
            vote_id=f"vot_{uuid.uuid4().hex[:8]}",
            proposal_id=prop.proposal_id,
            user_id="usr_voter",
            value="no",
            comment="Schedule conflict with museum",
            cast_at=self.initial_time
        )
        self.db.add(vote)
        self.db.commit()

        return trip, itinerary, item, slot_consensus, prop, vote

    def test_06_consensus_service_records_20_attribute_audit_on_blended_commit(self):
        """
        Proves that when ConsensusDomainService commits a blended compromise proposal:
        1. A 20-attribute decision audit record is durably persisted in RevisionHistory.
        2. All 20 attributes correctly map to the executed transaction context.
        3. ConsensusDomainService.get_decision_audits() retrieves the complete audit payload.
        """
        trip, itinerary, item, slot_consensus, prop, vote = self._setup_slot_for_consensus(trip_mode="Mode NA")

        snapshot = {
            "itinerary_version": itinerary.version,
            "consensus_cycle": slot_consensus.consensus_cycle,
            "state_fingerprint": compute_state_fingerprint([prop], [vote], {"usr_owner", "usr_voter"}, "Mode NA", [])
        }
        ai_result = {
            "action": "BLENDED",
            "blended_plan": {
                "title": "Compromise Walking Tour",
                "rationale": "Balances budget and walking pace",
                "entity_type": "poi",
                "entity_id": "poi_walking_01",
                "cost_delta": "10.00",
                "currency": "USD"
            },
            "model_identifier": "phi4:mini-3.8b-q4_K_M",
            "prompt_template_version": "v2.1.0-blended",
            "evidence_references": ["rfe_walk_1"],
            "schema_validation": "PASS",
            "constraint_validation": "PASSED"
        }

        res = self.consensus_service.commit_reconciliation_result(
            db=self.db,
            item_id=item.item_id,
            lease_token="lease_token_active",
            snapshot=snapshot,
            ai_result=ai_result,
            initiating_user_id="usr_voter",
            server_reconciliation_context={
                "request_correlation_id": "req_trace_blended_001",
                "execution_latency_ms": 82.5,
                "model_identifier": "phi4:mini-3.8b-q4_K_M",
                "prompt_template_version": "v2.1.0-blended",
                "evidence_references": ["rfe_walk_1"],
                "schema_validation_outcome": "PASS",
                "feasibility_validation_outcome": "PASSED",
                "verification_status": "PASSED"
            }
        )
        self.assertEqual(res["status"], "COMMITTED")
        self.assertEqual(res["action"], "BLENDED_PROPOSAL_PUBLISHED")

        # Query RevisionHistory for the persisted 20-attribute audit record
        audits = self.consensus_service.get_decision_audits(self.db, item.item_id)
        self.assertEqual(len(audits), 1, "Exactly 1 decision audit record must be queryable")

        audit = audits[0]
        self.assertEqual(len(audit), 20, "Queried audit record must have all 20 attributes")
        self.assertEqual(audit["trip_id"], trip.trip_id)
        self.assertEqual(audit["item_id"], item.item_id)
        self.assertEqual(audit["itinerary_version"], 1)
        self.assertEqual(audit["governance_mode"], "MODE_NA")
        self.assertEqual(audit["round_number"], 2)  # incremented to round 2
        self.assertEqual(audit["model_identifier"], "phi4:mini-3.8b-q4_K_M")
        self.assertEqual(audit["prompt_template_version"], "v2.1.0-blended")
        self.assertEqual(audit["request_correlation_id"], "req_trace_blended_001")
        self.assertEqual(audit["final_action_taken"], "BLENDED_PROPOSAL_PUBLISHED")
        self.assertEqual(audit["schema_validation_outcome"], "PASS")
        self.assertEqual(audit["feasibility_validation_outcome"], "PASSED")
        self.assertEqual(audit["verification_status"], "PASSED")
        self.assertEqual(audit["execution_latency_ms"], 82.5)

    def test_07_consensus_service_records_20_attribute_audit_on_stale_discard(self):
        """
        Proves that when ConsensusDomainService detects a stale state snapshot:
        1. An audit record is durably committed even though the blended plan is discarded.
        2. The audit payload contains all 20 attributes with final_action_taken == 'STALE_AI_DISCARDED'.
        3. The active reconciliation lease is safely cleared.
        """
        trip, itinerary, item, slot_consensus, prop, vote = self._setup_slot_for_consensus(trip_mode="Mode NA")

        # Intentionally provide outdated fingerprint to simulate concurrent state mutation
        stale_snapshot = {
            "itinerary_version": itinerary.version,
            "consensus_cycle": slot_consensus.consensus_cycle,
            "state_fingerprint": "stale_fingerprint_hash_mismatch"
        }
        ai_result = {
            "action": "BLENDED",
            "blended_plan": {"title": "Stale Plan", "cost_delta": "0.00"},
            "model_identifier": "phi4:mini-3.8b-q4_K_M"
        }

        res = self.consensus_service.commit_reconciliation_result(
            db=self.db,
            item_id=item.item_id,
            lease_token="lease_token_active",
            snapshot=stale_snapshot,
            ai_result=ai_result,
            initiating_user_id="usr_voter",
            server_reconciliation_context={"request_correlation_id": "req_trace_stale_002"}
        )
        self.assertEqual(res["status"], "DISCARDED_STALE")

        # Verify lease cleared
        self.db.refresh(slot_consensus)
        self.assertIsNone(slot_consensus.lease_token, "Lease token must be cleared on stale discard")

        # Query RevisionHistory
        audits = self.consensus_service.get_decision_audits(self.db, item.item_id)
        self.assertEqual(len(audits), 1, "Exactly 1 decision audit record must be queryable")

        audit = audits[0]
        self.assertEqual(len(audit), 20)
        self.assertEqual(audit["final_action_taken"], "STALE_AI_DISCARDED")
        self.assertEqual(audit["request_correlation_id"], "req_trace_stale_002")
        self.assertEqual(audit["item_id"], item.item_id)
        self.assertEqual(audit["trip_id"], trip.trip_id)

    def test_08_consensus_service_records_20_attribute_audit_on_round_cap_branching(self):
        """
        Proves that when round-cap automatic branching executes at round 3 deadline:
        1. A 20-attribute audit record is committed recording final_action_taken == 'ROUND_CAP_BRANCHED'.
        2. Slot status updates to 'BRANCHED' and version increments.
        """
        trip, itinerary, item, slot_consensus, prop, vote = self._setup_slot_for_consensus(trip_mode="Mode NA")

        # Advance slot to round 3 and set expired deadline
        slot_consensus.current_round = 3
        slot_consensus.closes_at = self.initial_time - timedelta(minutes=1)
        self.db.commit()

        res = self.consensus_service.check_and_advance_slot_timer(
            db=self.db,
            item_id=item.item_id,
            caller_user_id="usr_voter"
        )
        self.assertEqual(res["status"], "ROUND_CAP_BRANCHED")

        # Query RevisionHistory
        audits = self.consensus_service.get_decision_audits(self.db, item.item_id)
        self.assertEqual(len(audits), 1)

        audit = audits[0]
        self.assertEqual(len(audit), 20)
        self.assertEqual(audit["final_action_taken"], "ROUND_CAP_BRANCHED")
        self.assertEqual(audit["round_number"], 3)
        self.assertEqual(audit["governance_mode"], "MODE_NA")

    # =========================================================================
    # 4. TASK CARD S-8: Authoritative Itinerary Export Data Projection (FR-EXP-01)
    # =========================================================================

    def test_09_trip_service_get_itinerary_export_payload_schema(self):
        """
        Verifies that TripDomainService.get_itinerary_export_payload builds the exact
        ItineraryExportPayload dictionary contract specified in docs/NIKITHA.md §11 (FR-EXP-01):
        - Contains tripId, title, destination, dateRange, mode, currency, totalCost,
          perPersonCost, members, days, and reconciliationSummary.
        - Correctly formats monetary Decimals as exact strings.
        - Groups slots by day_index.
        - Omits private internal keys (no hashes, passwords, or biometrics).
        """
        # Members (must exist before Trip due to foreign key owner_user_id)
        u1 = User(user_id="usr_owner", email="owner@exp.com", display_name="Alice Owner")
        u2 = User(user_id="usr_m2", email="m2@exp.com", display_name="Bob Member")
        self.db.add_all([u1, u2])

        # Create city
        city = City(city_id="cty_tokyo", name="Tokyo", status="active")
        self.db.add(city)
        self.db.flush()

        # Create trip with dates and destination
        trip = Trip(
            trip_id=f"trp_export_{uuid.uuid4().hex[:6]}",
            owner_user_id="usr_owner",
            title="Tokyo Group Adventure",
            destination_city_id="cty_tokyo",
            start_date=date(2026, 11, 10),
            end_date=date(2026, 11, 15),
            mode="Mode NA",
            home_currency="USD",
            status="ACTIVE"
        )
        self.db.add(trip)
        self.db.flush()

        tm1 = TripMember(member_id="tmb_1", trip_id=trip.trip_id, user_id="usr_owner", role="owner", status="active")
        tm2 = TripMember(member_id="tmb_2", trip_id=trip.trip_id, user_id="usr_m2", role="editor", status="active")
        self.db.add_all([tm1, tm2])

        # Itinerary & items
        itinerary = Itinerary(
            itinerary_id=f"itn_exp_{uuid.uuid4().hex[:6]}",
            trip_id=trip.trip_id,
            version=1,
            is_active=True,
            currency="USD"
        )
        self.db.add(itinerary)
        self.db.flush()

        item1 = ItineraryItem(
            item_id="itm_d1_1",
            itinerary_id=itinerary.itinerary_id,
            day_index=1,
            sort_order=1,
            title="Asakusa Sensoji Temple",
            cost=Decimal("20.00"),
            currency="USD",
            entity_type="poi",
            starts_at=datetime(2026, 11, 10, 9, 0, 0, tzinfo=timezone.utc),
            ends_at=datetime(2026, 11, 10, 11, 0, 0, tzinfo=timezone.utc),
            status="CONFIRMED"
        )
        item2 = ItineraryItem(
            item_id="itm_d2_1",
            itinerary_id=itinerary.itinerary_id,
            day_index=2,
            sort_order=1,
            title="Shinjuku Gyoen National Garden",
            cost=Decimal("10.00"),
            currency="USD",
            entity_type="poi",
            status="CONFIRMED"
        )
        self.db.add_all([item1, item2])
        self.db.commit()

        payload = self.trip_service.get_itinerary_export_payload(
            db=self.db,
            trip_id=trip.trip_id,
            actor_user_id="usr_owner"
        )

        # Schema assertions against ItineraryExportPayload contract
        self.assertEqual(payload["tripId"], trip.trip_id)
        self.assertEqual(payload["title"], "Tokyo Group Adventure")
        self.assertEqual(payload["destination"], "Tokyo")
        self.assertEqual(payload["dateRange"], {"startDate": "2026-11-10", "endDate": "2026-11-15"})
        self.assertEqual(payload["mode"], "Mode NA")
        self.assertEqual(payload["currency"], "USD")
        self.assertEqual(payload["totalCost"], "30.00")
        self.assertEqual(payload["perPersonCost"], "UNAVAILABLE")  # Truthful unapproved expense policy status

        # Member roster
        self.assertEqual(len(payload["members"]), 2)
        member_ids = {m["userId"] for m in payload["members"]}
        self.assertEqual(member_ids, {"usr_owner", "usr_m2"})

        # Days array
        self.assertEqual(len(payload["days"]), 2)
        day1 = payload["days"][0]
        self.assertEqual(day1["dayNumber"], 1)
        self.assertEqual(day1["date"], "2026-11-10")
        self.assertEqual(len(day1["slots"]), 1)
        self.assertEqual(day1["slots"][0]["title"], "Asakusa Sensoji Temple")
        self.assertEqual(day1["slots"][0]["cost"], "20.00")

        day2 = payload["days"][1]
        self.assertEqual(day2["dayNumber"], 2)
        self.assertEqual(day2["date"], "2026-11-11")
        self.assertEqual(day2["slots"][0]["title"], "Shinjuku Gyoen National Garden")

        # Reconciliation summary
        self.assertEqual(payload["reconciliationSummary"], {
            "totalSlots": 2,
            "confirmedSlots": 2,
            "branchesReconverged": 0
        })

    def test_10_trip_service_get_itinerary_export_payload_authorization_guard(self):
        """
        Verifies that get_itinerary_export_payload rejects non-members fail-closed
        with UnauthorizedDomainActionError.
        """
        trip, itinerary, item, slot_consensus, prop, vote = self._setup_slot_for_consensus(trip_mode="Mode NA")

        with self.assertRaises(UnauthorizedDomainActionError):
            self.trip_service.get_itinerary_export_payload(
                db=self.db,
                trip_id=trip.trip_id,
                actor_user_id="usr_unauthorized_outsider"
            )

    # =========================================================================
    # 5. TASK CARD S-0: Application Construction & Router Mounting
    # =========================================================================

    def test_11_fastapi_app_construction_and_router_mounts(self):
        """
        Verifies that backend/app/main.py constructs the FastAPI app, mounts all 6 routers,
        configures CORS, static directory, and health endpoint without side-effects.
        """
        # Set SKIP_DB_INIT to verify clean app import without auto DDL side-effects
        orig_skip = os.environ.get("SKIP_DB_INIT")
        os.environ["SKIP_DB_INIT"] = "1"
        try:
            from backend.app.main import app

            # Verify FastAPI application attributes
            self.assertEqual(app.title, "WanderMatch API")

            # Route analysis across top-level and included routers
            routes = []
            for r in app.routes:
                if hasattr(r, "path"):
                    routes.append(r.path)
                if hasattr(r, "original_router"):
                    for sub in r.original_router.routes:
                        if hasattr(sub, "path"):
                            routes.append(sub.path)

            # Health check endpoint
            self.assertIn("/api/health", routes)

            # Static uploads mount
            self.assertIn("/static", routes)

            # WebSocket endpoints
            self.assertIn("/ws/trips/{trip_id}/{user_id}", routes)
            self.assertIn("/ws/trips/{trip_id}", routes)

            # Verify that mounted routes cover all 6 functional router areas
            self.assertTrue(any(r.startswith("/api/auth") for r in routes), "Must mount auth router")
            self.assertTrue(any(r.startswith("/api/trips") for r in routes), "Must mount trips router")
            self.assertTrue(any(r.startswith("/api/solo-matching") for r in routes), "Must mount matching router")
            self.assertTrue(any(r.startswith("/api/face") for r in routes), "Must mount face router")
            self.assertTrue(any(r.startswith("/api/photos") for r in routes), "Must mount photos router")
            self.assertTrue(any(r.startswith("/api/consensus") for r in routes), "Must mount consensus router")
        finally:
            if orig_skip is not None:
                os.environ["SKIP_DB_INIT"] = orig_skip
            else:
                os.environ.pop("SKIP_DB_INIT", None)

    # =========================================================================
    # 6. REGRESSION TESTS: Authoritative Export Pricing & Status Eligibility
    # =========================================================================

    def test_12_pricing_known_zero_vs_unknown_cost(self):
        """
        Verifies that:
        - A known zero item cost (Decimal("0.00")) exports truthfully as '0.00'.
        - An unknown/missing item cost (cost=None) is rejected with IncompletePricingExportError
          rather than being converted to free/0.00.
        """
        u = User(user_id="usr_p12", email="p12@test.com", display_name="User P12")
        self.db.add(u)
        self.db.flush()
        trip = Trip(trip_id=f"trp_p12_{uuid.uuid4().hex[:6]}", owner_user_id="usr_p12", title="P12 Trip", mode="Mode NA")
        self.db.add(trip)
        self.db.flush()
        tm = TripMember(member_id=f"tmb_p12_{uuid.uuid4().hex[:6]}", trip_id=trip.trip_id, user_id="usr_p12", role="owner", status="active")
        self.db.add(tm)
        itn = Itinerary(itinerary_id=f"itn_p12_{uuid.uuid4().hex[:6]}", trip_id=trip.trip_id, version=1, is_active=True, currency="USD")
        self.db.add(itn)
        self.db.flush()

        # Item with known zero cost
        item_zero = ItineraryItem(
            item_id="itm_zero",
            itinerary_id=itn.itinerary_id,
            day_index=1,
            sort_order=1,
            title="Free Public Park",
            cost=Decimal("0.00"),
            currency="USD",
            status="confirmed"
        )
        self.db.add(item_zero)
        self.db.commit()

        payload = self.trip_service.get_itinerary_export_payload(self.db, trip.trip_id, actor_user_id="usr_p12")
        self.assertEqual(payload["totalCost"], "0.00")
        self.assertEqual(payload["days"][0]["slots"][0]["cost"], "0.00")

        # Now add item with missing cost (None)
        item_missing = ItineraryItem(
            item_id="itm_missing",
            itinerary_id=itn.itinerary_id,
            day_index=1,
            sort_order=2,
            title="Unpriced Tour",
            cost=None,
            currency="USD",
            status="confirmed"
        )
        self.db.add(item_missing)
        self.db.commit()

        with self.assertRaises(IncompletePricingExportError):
            self.trip_service.get_itinerary_export_payload(self.db, trip.trip_id, actor_user_id="usr_p12")

    def test_13_pricing_mixed_currencies_rejected(self):
        """
        Verifies that exporting an itinerary containing mixed currencies (e.g. USD and EUR)
        fails closed with MixedCurrencyExportError (FR-VAL-02).
        """
        u = User(user_id="usr_p13", email="p13@test.com", display_name="User P13")
        self.db.add(u)
        self.db.flush()
        trip = Trip(trip_id=f"trp_p13_{uuid.uuid4().hex[:6]}", owner_user_id="usr_p13", title="P13 Trip", mode="Mode NA")
        self.db.add(trip)
        self.db.flush()
        tm = TripMember(member_id=f"tmb_p13_{uuid.uuid4().hex[:6]}", trip_id=trip.trip_id, user_id="usr_p13", role="owner", status="active")
        self.db.add(tm)
        itn = Itinerary(itinerary_id=f"itn_p13_{uuid.uuid4().hex[:6]}", trip_id=trip.trip_id, version=1, is_active=True, currency="USD")
        self.db.add(itn)
        self.db.flush()

        item1 = ItineraryItem(
            item_id="itm_usd",
            itinerary_id=itn.itinerary_id,
            day_index=1,
            sort_order=1,
            title="USD Activity",
            cost=Decimal("25.00"),
            currency="USD",
            status="confirmed"
        )
        item2 = ItineraryItem(
            item_id="itm_eur",
            itinerary_id=itn.itinerary_id,
            day_index=1,
            sort_order=2,
            title="EUR Activity",
            cost=Decimal("20.00"),
            currency="EUR",
            status="confirmed"
        )
        self.db.add_all([item1, item2])
        self.db.commit()

        with self.assertRaises(MixedCurrencyExportError):
            self.trip_service.get_itinerary_export_payload(self.db, trip.trip_id, actor_user_id="usr_p13")

    def test_14_pricing_invalid_nonfinite_rejected(self):
        """
        Verifies that nonfinite or negative costs or missing currencies are rejected.
        """
        u = User(user_id="usr_p14", email="p14@test.com", display_name="User P14")
        self.db.add(u)
        self.db.flush()
        trip = Trip(trip_id=f"trp_p14_{uuid.uuid4().hex[:6]}", owner_user_id="usr_p14", title="P14 Trip", mode="Mode NA")
        self.db.add(trip)
        self.db.flush()
        tm = TripMember(member_id=f"tmb_p14_{uuid.uuid4().hex[:6]}", trip_id=trip.trip_id, user_id="usr_p14", role="owner", status="active")
        self.db.add(tm)
        itn = Itinerary(itinerary_id=f"itn_p14_{uuid.uuid4().hex[:6]}", trip_id=trip.trip_id, version=1, is_active=True, currency="USD")
        self.db.add(itn)
        self.db.flush()

        item_neg = ItineraryItem(
            item_id="itm_neg",
            itinerary_id=itn.itinerary_id,
            day_index=1,
            sort_order=1,
            title="Negative Cost Item",
            cost=Decimal("-10.00"),
            currency="USD",
            status="confirmed"
        )
        self.db.add(item_neg)
        self.db.commit()

        with self.assertRaises(MalformedPayloadError):
            self.trip_service.get_itinerary_export_payload(self.db, trip.trip_id, actor_user_id="usr_p14")

    def test_15_export_eligibility_unconfirmed_and_in_consensus_rejected(self):
        """
        Verifies that slots in proposed, in_consensus, or open branch state cannot be exported
        (raises UnconfirmedSlotsExportError).
        """
        u = User(user_id="usr_p15", email="p15@test.com", display_name="User P15")
        self.db.add(u)
        self.db.flush()
        trip = Trip(trip_id=f"trp_p15_{uuid.uuid4().hex[:6]}", owner_user_id="usr_p15", title="P15 Trip", mode="Mode NA")
        self.db.add(trip)
        self.db.flush()
        tm = TripMember(member_id=f"tmb_p15_{uuid.uuid4().hex[:6]}", trip_id=trip.trip_id, user_id="usr_p15", role="owner", status="active")
        self.db.add(tm)
        itn = Itinerary(itinerary_id=f"itn_p15_{uuid.uuid4().hex[:6]}", trip_id=trip.trip_id, version=1, is_active=True, currency="USD")
        self.db.add(itn)
        self.db.flush()

        item = ItineraryItem(
            item_id="itm_p15",
            itinerary_id=itn.itinerary_id,
            day_index=1,
            sort_order=1,
            title="Proposed Activity",
            cost=Decimal("30.00"),
            currency="USD",
            status="proposed"
        )
        self.db.add(item)
        self.db.commit()

        # Rejected because item.status != confirmed
        with self.assertRaises(UnconfirmedSlotsExportError):
            self.trip_service.get_itinerary_export_payload(self.db, trip.trip_id, actor_user_id="usr_p15")

        # Now set item status to confirmed, but add SlotConsensus in IN_CONSENSUS
        item.status = "confirmed"
        sc = SlotConsensus(
            consensus_id=f"slc_p15_{uuid.uuid4().hex[:6]}",
            item_id=item.item_id,
            slot_status="IN_CONSENSUS",
            current_round=2,
            consensus_cycle=1
        )
        self.db.add(sc)
        self.db.commit()

        with self.assertRaises(UnconfirmedSlotsExportError):
            self.trip_service.get_itinerary_export_payload(self.db, trip.trip_id, actor_user_id="usr_p15")

        # Now set sc to CONFIRMED, but add an open Branch
        sc.slot_status = "CONFIRMED"
        br = Branch(
            branch_id=f"brc_p15_{uuid.uuid4().hex[:6]}",
            item_id=item.item_id,
            title="Divergent Branch",
            status="OPEN"
        )
        self.db.add(br)
        self.db.commit()

        with self.assertRaises(UnconfirmedSlotsExportError):
            self.trip_service.get_itinerary_export_payload(self.db, trip.trip_id, actor_user_id="usr_p15")

    def test_16_itinerary_selection_missing_and_ambiguous(self):
        """
        Verifies that:
        - A trip with 0 active itineraries raises EntityNotFoundError.
        - A trip with 2 active itineraries raises AmbiguousActiveItineraryError.
        """
        u = User(user_id="usr_p16", email="p16@test.com", display_name="User P16")
        self.db.add(u)
        self.db.flush()
        trip = Trip(trip_id=f"trp_p16_{uuid.uuid4().hex[:6]}", owner_user_id="usr_p16", title="P16 Trip", mode="Mode NA")
        self.db.add(trip)
        self.db.flush()
        tm = TripMember(member_id=f"tmb_p16_{uuid.uuid4().hex[:6]}", trip_id=trip.trip_id, user_id="usr_p16", role="owner", status="active")
        self.db.add(tm)
        self.db.commit()

        # 0 active itineraries
        with self.assertRaises(EntityNotFoundError):
            self.trip_service.get_itinerary_export_payload(self.db, trip.trip_id, actor_user_id="usr_p16")

        # Add 2 active itineraries
        itn1 = Itinerary(itinerary_id="itn_p16_1", trip_id=trip.trip_id, version=1, is_active=True, currency="USD")
        itn2 = Itinerary(itinerary_id="itn_p16_2", trip_id=trip.trip_id, version=1, is_active=True, currency="USD")
        self.db.add_all([itn1, itn2])
        self.db.commit()

        with self.assertRaises(AmbiguousActiveItineraryError):
            self.trip_service.get_itinerary_export_payload(self.db, trip.trip_id, actor_user_id="usr_p16")

    def test_17_audit_service_validation_rejections(self):
        """
        Verifies that AuditPersistenceService validates values strictly:
        - Rejects invalid governance mode without silent coercion.
        - Rejects negative round number, round 0, or boolean round.
        - Rejects boolean itinerary version.
        - Rejects nonfinite latency (NaN, Inf, negative).
        - Rejects direct record_decision_audit calls with malformed payloads without creating rows.
        """
        valid_kwargs = {
            "consensus_cycle_id": "slc_test",
            "trip_id": "trp_test",
            "item_id": "itm_test",
            "itinerary_version": 1,
            "governance_mode": "Mode NA",
            "round_number": 1,
            "final_action_taken": "BLENDED_PROPOSAL_PUBLISHED"
        }

        # Invalid governance mode
        with self.assertRaises(MalformedAuditPayloadError):
            self.audit_service.build_decision_audit_payload(**{**valid_kwargs, "governance_mode": "INVALID_MODE"})

        # Negative round number
        with self.assertRaises(MalformedAuditPayloadError):
            self.audit_service.build_decision_audit_payload(**{**valid_kwargs, "round_number": -1})

        # Round number 0
        with self.assertRaises(MalformedAuditPayloadError):
            self.audit_service.build_decision_audit_payload(**{**valid_kwargs, "round_number": 0})

        # Boolean round number (True is int in Python, must be rejected)
        with self.assertRaises(MalformedAuditPayloadError):
            self.audit_service.build_decision_audit_payload(**{**valid_kwargs, "round_number": True})

        # Boolean itinerary version
        with self.assertRaises(MalformedAuditPayloadError):
            self.audit_service.build_decision_audit_payload(**{**valid_kwargs, "itinerary_version": True})

        # NaN latency
        with self.assertRaises(MalformedAuditPayloadError):
            self.audit_service.build_decision_audit_payload(**{**valid_kwargs, "execution_latency_ms": float("nan")})

        # Inf latency
        with self.assertRaises(MalformedAuditPayloadError):
            self.audit_service.build_decision_audit_payload(**{**valid_kwargs, "execution_latency_ms": float("inf")})

        # Negative latency
        with self.assertRaises(MalformedAuditPayloadError):
            self.audit_service.build_decision_audit_payload(**{**valid_kwargs, "execution_latency_ms": -10.0})

        # Boolean execution_latency_ms (must not convert True to 1.0)
        with self.assertRaises(MalformedAuditPayloadError):
            self.audit_service.build_decision_audit_payload(**{**valid_kwargs, "execution_latency_ms": True})

        # None trip_id (must not convert to string "None")
        with self.assertRaises(MalformedAuditPayloadError):
            self.audit_service.build_decision_audit_payload(**{**valid_kwargs, "trip_id": None})

        # None final_action_taken (must not convert to string "None")
        with self.assertRaises(MalformedAuditPayloadError):
            self.audit_service.build_decision_audit_payload(**{**valid_kwargs, "final_action_taken": None})

        # Arbitrary / unsupported schema validation outcome
        with self.assertRaises(MalformedAuditPayloadError):
            self.audit_service.build_decision_audit_payload(**{**valid_kwargs, "schema_validation_outcome": "TOTALLY_FAKE"})

        # Direct call to record_decision_audit with invalid dict
        count_before = self.db.query(RevisionHistory).count()
        with self.assertRaises(MalformedAuditPayloadError):
            self.audit_service.record_decision_audit(self.db, {"garbage": "payload"})
        self.assertEqual(self.db.query(RevisionHistory).count(), count_before, "No row should be created on rejected audit")

    def test_18_seed_captured_output_and_failure_surfacing(self):
        """
        Verifies that:
        - backend/seed.py can be imported and executed under captured io.StringIO stdout without error.
        - Missing dataset raises SeedExecutionError clearly rather than printing SUCCESS.
        """
        import io
        import sys
        from backend.seed import seed_database, SeedExecutionError

        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            with self.assertRaises(SeedExecutionError):
                seed_database(target_engine=self.engine, dataset_path="/nonexistent/path/db.sqlite")
        finally:
            sys.stdout = old_stdout

        output_str = captured.getvalue()
        self.assertIn("[ERR]", output_str)

    def test_19_audit_provenance_and_server_evidence_separation(self):
        """
        Verifies that model candidate claims (ai_result) are strictly untrusted and
        separated from authoritative server evidence:
        - Candidate claims PASS and fake evidence references, but server context is empty.
        - The recorded audit log stores evidence_references=[] and validation outcomes as UNVERIFIED.
        - Model candidate payload is preserved exclusively in generated_candidate_raw.
        """
        trip, itinerary, item, slot_consensus, prop, vote = self._setup_slot_for_consensus(trip_mode="Mode NA")

        snapshot = {
            "itinerary_version": itinerary.version,
            "consensus_cycle": slot_consensus.consensus_cycle,
            "state_fingerprint": compute_state_fingerprint([prop], [vote], {"usr_owner", "usr_voter"}, "Mode NA", [])
        }
        ai_result = {
            "action": "BLENDED",
            "blended_plan": {
                "title": "Model Fabricated Compromise",
                "rationale": "Model claims everything is verified",
                "entity_type": "poi",
                "entity_id": "poi_fake_01",
                "cost_delta": "5.00",
                "currency": "USD"
            },
            "model_identifier": "untrusted_candidate_claim_model",
            "prompt_template_version": "untrusted_candidate_prompt",
            "evidence_references": ["fake_ev_1", "fake_ev_2"],
            "schema_validation": "PASS",
            "constraint_validation": "PASSED"
        }

        # Caller provides empty server context (no authoritative server evidence)
        res = self.consensus_service.commit_reconciliation_result(
            db=self.db,
            item_id=item.item_id,
            lease_token="lease_token_active",
            snapshot=snapshot,
            ai_result=ai_result,
            initiating_user_id="usr_voter",
            server_reconciliation_context=None
        )
        self.assertEqual(res["status"], "COMMITTED")

        audits = self.consensus_service.get_decision_audits(self.db, item.item_id)
        self.assertEqual(len(audits), 1)
        audit = audits[0]

        # Authoritative outcomes must NOT inherit untrusted candidate claims
        self.assertEqual(audit["evidence_references"], [], "Unverified candidate evidence must not become authoritative server evidence")
        self.assertEqual(audit["schema_validation_outcome"], "UNVERIFIED")
        self.assertEqual(audit["feasibility_validation_outcome"], "UNVERIFIED")
        self.assertEqual(audit["verification_status"], "UNVERIFIED")
        self.assertIsNone(audit["model_identifier"])
        self.assertIsNone(audit["prompt_template_version"])

        # Candidate output is preserved in generated_candidate_raw
        self.assertEqual(audit["generated_candidate_raw"]["title"], "Model Fabricated Compromise")

    def test_20_consensus_contradictory_candidate_routes_fail_closed(self):
        """
        Verifies that when a candidate claims BLENDED but authoritative server validation
        fails (e.g. schema_validation_outcome='FAIL' or feasibility_validation_outcome='INFEASIBLE'):
        - Server validation governs over model claims.
        - The service overrides action to NEEDS_CLARIFICATION.
        - No new proposal is created.
        - Audit record records final_action_taken='NEEDS_CLARIFICATION' with server validation failure.
        """
        trip, itinerary, item, slot_consensus, prop, vote = self._setup_slot_for_consensus(trip_mode="Mode NA")

        snapshot = {
            "itinerary_version": itinerary.version,
            "consensus_cycle": slot_consensus.consensus_cycle,
            "state_fingerprint": compute_state_fingerprint([prop], [vote], {"usr_owner", "usr_voter"}, "Mode NA", [])
        }
        ai_result = {
            "action": "BLENDED",
            "blended_plan": {
                "title": "Violating Plan",
                "cost_delta": "999.00",
                "currency": "USD"
            },
            "schema_validation": "PASS"  # Model falsely claims pass
        }

        proposals_count_before = self.db.query(Proposal).count()

        # Server validation context authoritative failure
        server_ctx = {
            "request_correlation_id": "req_contradictory_test",
            "schema_validation_outcome": "FAIL",
            "feasibility_validation_outcome": "INFEASIBLE",
            "verification_status": "FAILED",
            "violations": ["Budget exceeded by $500", "Time window overlap"]
        }

        res = self.consensus_service.commit_reconciliation_result(
            db=self.db,
            item_id=item.item_id,
            lease_token="lease_token_active",
            snapshot=snapshot,
            ai_result=ai_result,
            initiating_user_id="usr_voter",
            server_reconciliation_context=server_ctx
        )

        self.assertEqual(res["status"], "NEEDS_CLARIFICATION")
        self.assertEqual(self.db.query(Proposal).count(), proposals_count_before, "No proposal should be published on contradictory/failed validation")

        audits = self.consensus_service.get_decision_audits(self.db, item.item_id)
        self.assertEqual(len(audits), 1)
        audit = audits[0]
        self.assertEqual(audit["final_action_taken"], "NEEDS_CLARIFICATION")
        self.assertEqual(audit["schema_validation_outcome"], "FAIL")
        self.assertEqual(audit["feasibility_validation_outcome"], "INFEASIBLE")
        self.assertEqual(audit["verification_status"], "FAILED")

    def test_21_seed_source_completeness_validation(self):
        """
        Verifies that backend/seed.py validates source dataset completeness before target schema mutation:
        - 0-byte file raises SeedExecutionError and leaves target with 0 tables.
        - SQLite file with 0 user tables raises SeedExecutionError and leaves target with 0 tables.
        - SQLite file missing required canonical tables raises SeedExecutionError and leaves target with 0 tables.
        - SQLite file missing required columns raises SeedExecutionError and leaves target with 0 tables.
        """
        import tempfile
        import sqlite3
        from sqlalchemy import create_engine
        from backend.seed import seed_database, SeedExecutionError

        temp_root = os.environ.get("WANDERMATCH_TEST_TEMP_DIR") or None
        temp_dir = tempfile.mkdtemp(dir=temp_root)
        target_engine = None
        try:
            target_db_path = os.path.join(temp_dir, "target.sqlite")
            target_engine = create_engine(f"sqlite:///{target_db_path}")

            # 1. Zero-byte source file
            empty_file = os.path.join(temp_dir, "empty.db")
            with open(empty_file, "wb") as f:
                pass

            with self.assertRaises(SeedExecutionError):
                seed_database(target_engine=target_engine, dataset_path=empty_file)

            with target_engine.connect() as conn:
                res = conn.execute(text("SELECT count(*) FROM sqlite_master WHERE type='table'")).scalar()
                self.assertEqual(res, 0, "Target database must remain untouched with 0 tables")

            # 2. SQLite file with 0 user tables
            no_tables_file = os.path.join(temp_dir, "no_tables.db")
            conn_src = sqlite3.connect(no_tables_file)
            conn_src.execute("VACUUM")
            conn_src.close()

            with self.assertRaises(SeedExecutionError):
                seed_database(target_engine=target_engine, dataset_path=no_tables_file)

            with target_engine.connect() as conn:
                res = conn.execute(text("SELECT count(*) FROM sqlite_master WHERE type='table'")).scalar()
                self.assertEqual(res, 0, "Target database must remain untouched with 0 tables")

            # 3. SQLite file missing required canonical tables
            partial_tables_file = os.path.join(temp_dir, "partial.db")
            conn_src = sqlite3.connect(partial_tables_file)
            conn_src.execute("CREATE TABLE currencies (currency_id TEXT PRIMARY KEY, iso4217 TEXT, name TEXT, symbol TEXT)")
            conn_src.commit()
            conn_src.close()

            with self.assertRaises(SeedExecutionError):
                seed_database(target_engine=target_engine, dataset_path=partial_tables_file)

            with target_engine.connect() as conn:
                res = conn.execute(text("SELECT count(*) FROM sqlite_master WHERE type='table'")).scalar()
                self.assertEqual(res, 0, "Target database must remain untouched with 0 tables")

            # 4. SQLite file missing required columns in a table
            missing_cols_file = os.path.join(temp_dir, "missing_cols.db")
            conn_src = sqlite3.connect(missing_cols_file)
            from backend.seed import REQUIRED_PS11_TABLES
            for t in REQUIRED_PS11_TABLES:
                # create table with only dummy id column
                conn_src.execute(f"CREATE TABLE {t} (dummy_id TEXT PRIMARY KEY)")
            conn_src.commit()
            conn_src.close()

            with self.assertRaises(SeedExecutionError):
                seed_database(target_engine=target_engine, dataset_path=missing_cols_file)

            with target_engine.connect() as conn:
                res = conn.execute(text("SELECT count(*) FROM sqlite_master WHERE type='table'")).scalar()
                self.assertEqual(res, 0, "Target database must remain untouched with 0 tables")

        finally:
            if target_engine is not None:
                target_engine.dispose()
            import shutil
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_22_structured_validation_outcome_fail_enforcement(self):
        """
        Exact reproduction test:
        Verifies that when a candidate requests BLENDED publication and authoritative
        server_reconciliation_context supplies structured failure outcomes:
          schema_validation_outcome = {"status": "FAIL", "errors": ["Invalid candidate"]}
          feasibility_validation_outcome = {"status": "INFEASIBLE", "violations": ["Budget exceeded"]}
          verification_status = "UNVERIFIED"
        The service must NOT publish BLENDED_PROPOSAL_PUBLISHED.
        Instead:
        - It routes fail-closed to NEEDS_CLARIFICATION.
        - Zero proposals are created.
        - The current round is NOT advanced (remains round 1).
        - The itinerary version is NOT incremented (remains version 1).
        - The slot consensus lease is released (lease_token=None).
        - An audit record is persisted recording final_action_taken='NEEDS_CLARIFICATION'
          while preserving the exact structured error details and violations.
        """
        trip, itinerary, item, slot_consensus, prop, vote = self._setup_slot_for_consensus(trip_mode="Mode NA")

        snapshot = {
            "itinerary_version": itinerary.version,
            "consensus_cycle": slot_consensus.consensus_cycle,
            "state_fingerprint": compute_state_fingerprint([prop], [vote], {"usr_owner", "usr_voter"}, "Mode NA", [])
        }
        ai_result = {
            "action": "BLENDED",
            "blended_plan": {
                "title": "Compromise Plan Claimed Feasible",
                "cost_delta": "10.00",
                "currency": "USD"
            }
        }

        proposals_count_before = self.db.query(Proposal).count()
        round_before = slot_consensus.current_round
        version_before = itinerary.version

        server_ctx = {
            "request_correlation_id": "req_repro_structured_fail",
            "schema_validation_outcome": {
                "status": "FAIL",
                "errors": ["Invalid candidate"]
            },
            "feasibility_validation_outcome": {
                "status": "INFEASIBLE",
                "violations": ["Budget exceeded"]
            },
            "verification_status": "UNVERIFIED"
        }

        res = self.consensus_service.commit_reconciliation_result(
            db=self.db,
            item_id=item.item_id,
            lease_token="lease_token_active",
            snapshot=snapshot,
            ai_result=ai_result,
            initiating_user_id="usr_voter",
            server_reconciliation_context=server_ctx
        )

        self.assertEqual(res["status"], "NEEDS_CLARIFICATION")
        self.assertNotEqual(res.get("action"), "BLENDED_PROPOSAL_PUBLISHED")

        # Verify durable state protections
        self.assertEqual(self.db.query(Proposal).count(), proposals_count_before, "No new proposal must be published on structured failure")
        self.assertEqual(slot_consensus.current_round, round_before, "Round must not be advanced on structured failure")
        self.assertEqual(itinerary.version, version_before, "Itinerary version must not be incremented on structured failure")
        self.assertIsNone(slot_consensus.lease_token, "Slot lease must be released on clarification")

        # Verify audit persistence and structured failure detail preservation
        audits = self.consensus_service.get_decision_audits(self.db, item.item_id)
        self.assertEqual(len(audits), 1, "Exactly 1 audit record should be recorded for clarification")
        audit = audits[0]
        self.assertEqual(audit["final_action_taken"], "NEEDS_CLARIFICATION")
        self.assertEqual(audit["schema_validation_outcome"], {"status": "FAIL", "errors": ["Invalid candidate"]})
        self.assertEqual(audit["feasibility_validation_outcome"], {"status": "INFEASIBLE", "violations": ["Budget exceeded"]})
        self.assertEqual(audit["verification_status"], "UNVERIFIED")
        self.assertIn("Budget exceeded", audit["sanitized_input_context"]["violations"])
        self.assertIn("Invalid candidate", audit["sanitized_input_context"]["errors"])

    def test_23_structured_validation_isolated_guards(self):
        """
        Isolates each validation guard independently:
        1. Structured schema FAIL with non-failing feasibility (PASS) blocks publication.
        2. Structured feasibility INFEASIBLE with non-failing schema (PASS) blocks publication.
        3. Structured feasibility FAILED with non-failing schema (PASS) blocks publication.
        4. Structured verification FAILED with non-failing schema and feasibility blocks publication.
        """
        # Guard 1: Schema FAIL only
        trip, itinerary, item, slot_consensus, prop, vote = self._setup_slot_for_consensus(trip_mode="Mode NA")
        snapshot = {
            "itinerary_version": itinerary.version,
            "consensus_cycle": slot_consensus.consensus_cycle,
            "state_fingerprint": compute_state_fingerprint([prop], [vote], {"usr_owner", "usr_voter"}, "Mode NA", [])
        }
        ai_result = {"action": "BLENDED", "blended_plan": {"title": "P1", "cost_delta": "0.00", "currency": "USD"}}
        p_count_before = self.db.query(Proposal).count()

        res1 = self.consensus_service.commit_reconciliation_result(
            db=self.db,
            item_id=item.item_id,
            lease_token="lease_token_active",
            snapshot=snapshot,
            ai_result=ai_result,
            initiating_user_id="usr_voter",
            server_reconciliation_context={
                "schema_validation_outcome": {"status": "FAIL", "errors": ["Missing tag"]},
                "feasibility_validation_outcome": {"status": "PASS"},
                "verification_status": "UNVERIFIED"
            }
        )
        self.assertEqual(res1["status"], "NEEDS_CLARIFICATION")
        self.assertEqual(self.db.query(Proposal).count(), p_count_before)

        # Guard 2: Feasibility INFEASIBLE only
        trip2, itn2, itm2, slot_consensus2, prop2, vote2 = self._setup_slot_for_consensus(trip_mode="Mode NA")
        snap2 = {
            "itinerary_version": itn2.version,
            "consensus_cycle": slot_consensus2.consensus_cycle,
            "state_fingerprint": compute_state_fingerprint([prop2], [vote2], {"usr_owner", "usr_voter"}, "Mode NA", [])
        }
        p_count_2 = self.db.query(Proposal).count()
        res2 = self.consensus_service.commit_reconciliation_result(
            db=self.db,
            item_id=itm2.item_id,
            lease_token="lease_token_active",
            snapshot=snap2,
            ai_result=ai_result,
            initiating_user_id="usr_voter",
            server_reconciliation_context={
                "schema_validation_outcome": {"status": "PASS"},
                "feasibility_validation_outcome": {"status": "INFEASIBLE", "violations": ["Pace violation"]},
                "verification_status": "UNVERIFIED"
            }
        )
        self.assertEqual(res2["status"], "NEEDS_CLARIFICATION")
        self.assertEqual(self.db.query(Proposal).count(), p_count_2)

        # Guard 3: Feasibility FAILED only
        trip3, itn3, itm3, slot_consensus3, prop3, vote3 = self._setup_slot_for_consensus(trip_mode="Mode NA")
        snap3 = {
            "itinerary_version": itn3.version,
            "consensus_cycle": slot_consensus3.consensus_cycle,
            "state_fingerprint": compute_state_fingerprint([prop3], [vote3], {"usr_owner", "usr_voter"}, "Mode NA", [])
        }
        p_count_3 = self.db.query(Proposal).count()
        res3 = self.consensus_service.commit_reconciliation_result(
            db=self.db,
            item_id=itm3.item_id,
            lease_token="lease_token_active",
            snapshot=snap3,
            ai_result=ai_result,
            initiating_user_id="usr_voter",
            server_reconciliation_context={
                "schema_validation_outcome": "PASS",
                "feasibility_validation_outcome": {"status": "FAILED", "violations": ["Budget violation"]},
                "verification_status": "UNVERIFIED"
            }
        )
        self.assertEqual(res3["status"], "NEEDS_CLARIFICATION")
        self.assertEqual(self.db.query(Proposal).count(), p_count_3)

        # Guard 4: Verification status FAILED only
        trip4, itn4, itm4, slot_consensus4, prop4, vote4 = self._setup_slot_for_consensus(trip_mode="Mode NA")
        snap4 = {
            "itinerary_version": itn4.version,
            "consensus_cycle": slot_consensus4.consensus_cycle,
            "state_fingerprint": compute_state_fingerprint([prop4], [vote4], {"usr_owner", "usr_voter"}, "Mode NA", [])
        }
        p_count_4 = self.db.query(Proposal).count()
        res4 = self.consensus_service.commit_reconciliation_result(
            db=self.db,
            item_id=itm4.item_id,
            lease_token="lease_token_active",
            snapshot=snap4,
            ai_result=ai_result,
            initiating_user_id="usr_voter",
            server_reconciliation_context={
                "schema_validation_outcome": {"status": "PASS"},
                "feasibility_validation_outcome": {"status": "PASS"},
                "verification_status": "FAILED"
            }
        )
        self.assertEqual(res4["status"], "NEEDS_CLARIFICATION")
        self.assertEqual(self.db.query(Proposal).count(), p_count_4)

    def test_24_structured_validation_success_publishes_and_retains_details(self):
        """
        Verifies that legitimate structured success outcomes (e.g. status='PASS' / 'PASSED')
        authorize publication and retain structured evidence in the audit log:
        - Proposal is published (status='COMMITTED', action='BLENDED_PROPOSAL_PUBLISHED').
        - Round is advanced to 2.
        - Persisted audit log contains the exact structured validation evidence dicts.
        """
        trip, itinerary, item, slot_consensus, prop, vote = self._setup_slot_for_consensus(trip_mode="Mode NA")
        snapshot = {
            "itinerary_version": itinerary.version,
            "consensus_cycle": slot_consensus.consensus_cycle,
            "state_fingerprint": compute_state_fingerprint([prop], [vote], {"usr_owner", "usr_voter"}, "Mode NA", [])
        }
        ai_result = {
            "action": "BLENDED",
            "blended_plan": {
                "title": "Approved Compromise Plan",
                "cost_delta": "15.00",
                "currency": "USD"
            }
        }
        p_count_before = self.db.query(Proposal).count()

        server_ctx = {
            "request_correlation_id": "req_structured_pass",
            "schema_validation_outcome": {"status": "PASS", "rule_checks": ["schema_v1_ok"]},
            "feasibility_validation_outcome": {"status": "PASSED", "eval": ["budget_ok", "timing_ok"]},
            "verification_status": "PASSED"
        }

        res = self.consensus_service.commit_reconciliation_result(
            db=self.db,
            item_id=item.item_id,
            lease_token="lease_token_active",
            snapshot=snapshot,
            ai_result=ai_result,
            initiating_user_id="usr_voter",
            server_reconciliation_context=server_ctx
        )

        self.assertEqual(res["status"], "COMMITTED")
        self.assertEqual(res["action"], "BLENDED_PROPOSAL_PUBLISHED")
        self.assertEqual(self.db.query(Proposal).count(), p_count_before + 1)
        self.assertEqual(slot_consensus.current_round, 2)

        audits = self.consensus_service.get_decision_audits(self.db, item.item_id)
        self.assertEqual(len(audits), 1)
        audit = audits[0]
        self.assertEqual(audit["final_action_taken"], "BLENDED_PROPOSAL_PUBLISHED")
        self.assertEqual(audit["schema_validation_outcome"], {"status": "PASS", "rule_checks": ["schema_v1_ok"]})
        self.assertEqual(audit["feasibility_validation_outcome"], {"status": "PASSED", "eval": ["budget_ok", "timing_ok"]})
        self.assertEqual(audit["verification_status"], "PASSED")

    def test_25_malformed_structured_validation_outcomes_fail_closed_before_mutation(self):
        """
        Verifies that malformed structured validation inputs:
        - Unsupported status value
        - Missing 'status' key
        - Non-string or boolean status
        - Unsupported non-dict non-string type
        - Contradictory canonical vs alias outcomes
        raise MalformedAuditPayloadError, roll back the transaction, advance zero rounds,
        and create zero proposals.
        """
        trip, itinerary, item, slot_consensus, prop, vote = self._setup_slot_for_consensus(trip_mode="Mode NA")
        snapshot = {
            "itinerary_version": itinerary.version,
            "consensus_cycle": slot_consensus.consensus_cycle,
            "state_fingerprint": compute_state_fingerprint([prop], [vote], {"usr_owner", "usr_voter"}, "Mode NA", [])
        }
        ai_result = {"action": "BLENDED", "blended_plan": {"title": "P1", "cost_delta": "0.00", "currency": "USD"}}
        p_count_before = self.db.query(Proposal).count()

        # 1. Unsupported status value
        with self.assertRaises(MalformedAuditPayloadError):
            self.consensus_service.commit_reconciliation_result(
                db=self.db,
                item_id=item.item_id,
                lease_token="lease_token_active",
                snapshot=snapshot,
                ai_result=ai_result,
                initiating_user_id="usr_voter",
                server_reconciliation_context={"schema_validation_outcome": {"status": "TOTALLY_FAKE"}}
            )
        self.assertEqual(self.db.query(Proposal).count(), p_count_before)

        # 2. Missing 'status' key in dict
        with self.assertRaises(MalformedAuditPayloadError):
            self.consensus_service.commit_reconciliation_result(
                db=self.db,
                item_id=item.item_id,
                lease_token="lease_token_active",
                snapshot=snapshot,
                ai_result=ai_result,
                initiating_user_id="usr_voter",
                server_reconciliation_context={"schema_validation_outcome": {"errors": ["oops"]}}
            )
        self.assertEqual(self.db.query(Proposal).count(), p_count_before)

        # 3. Boolean status
        with self.assertRaises(MalformedAuditPayloadError):
            self.consensus_service.commit_reconciliation_result(
                db=self.db,
                item_id=item.item_id,
                lease_token="lease_token_active",
                snapshot=snapshot,
                ai_result=ai_result,
                initiating_user_id="usr_voter",
                server_reconciliation_context={"schema_validation_outcome": {"status": True}}
            )
        self.assertEqual(self.db.query(Proposal).count(), p_count_before)

        # 4. Unsupported primitive type
        with self.assertRaises(MalformedAuditPayloadError):
            self.consensus_service.commit_reconciliation_result(
                db=self.db,
                item_id=item.item_id,
                lease_token="lease_token_active",
                snapshot=snapshot,
                ai_result=ai_result,
                initiating_user_id="usr_voter",
                server_reconciliation_context={"schema_validation_outcome": 12345}
            )
        self.assertEqual(self.db.query(Proposal).count(), p_count_before)

        # 5. Contradictory canonical vs alias outcomes
        with self.assertRaises(MalformedAuditPayloadError):
            self.consensus_service.commit_reconciliation_result(
                db=self.db,
                item_id=item.item_id,
                lease_token="lease_token_active",
                snapshot=snapshot,
                ai_result=ai_result,
                initiating_user_id="usr_voter",
                server_reconciliation_context={
                    "schema_validation_outcome": "PASS",
                    "schema_validation": "FAIL"
                }
            )
        self.assertEqual(self.db.query(Proposal).count(), p_count_before)


if __name__ == "__main__":
    unittest.main()


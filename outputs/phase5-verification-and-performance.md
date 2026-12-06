# WanderMatch Phase 5: Verification Repair, Performance Profiling & Systems Readiness Report

**Author**: Sharvani (Authoritative Domain Logic, Consensus Orchestration & Data Systems Lead)  
**Date**: October 31, 2026  
**Status**: VERIFIED WITHIN BOUNDED DOMAIN SCOPE (Readiness & Integration Handoff Documented)  
**Primary Artifact**: `outputs/phase5-verification-and-performance.md`  
**Test Suite**: `backend/tests/test_phase5_verification_and_performance.py` (13 tests), `backend/tests/test_postgres_concurrency.py` (9 tests), full repository discovery suite (173 tests)  

---

## 1. Bounded Phase 5 Verification Repair Note

This report documents the resolution of specific traceability, assertion, fixture, and evidence defects identified across Phase 5:

1. **Requirements Traceability Reconstructed**: Previously, task cards S-0 through S-8 were relabeled to match passing unit test categories. The traceability matrix has been completely rebuilt using the authentic task-card definitions from `docs/SHARVANI.md`. Real completion statuses (verified, partially verified, deferred, pending integration) are honestly recorded with precise gaps identified.
2. **Task Card S-1 Scope & Evidence Precision**: Task Card S-1 is marked as *Partially Verified*. While Alembic migration upgrade smoke checks to head (`f1a2b3c4d5e6`) on PostgreSQL are verified in `backend/tests/test_postgres_concurrency.py::TestPostgresConcurrency.test_01_alembic_schema_verification`, full DDL schema parity across all 24 models against `schema.sql` and live Neon DB seed validation (`backend/seed.py`) remain unverified and pending live integration.
3. **Task Card S-7 Audit Evidence Reconciled**: Audit evidence attribution accurately distinguishes verified persistence from deferred scope: `STALE_AI_DISCARDED` is behaviorally asserted in `backend/tests/test_phase5_verification_and_performance.py::TestPhase5VerificationAndPerformance.test_09_clarification_invalidates_in_flight_consensus_lease`. `BLENDED_PROPOSAL_PUBLISHED` persistence is inspected in `consensus_service.py:720-731` and returned in `backend/tests/test_postgres_concurrency.py::TestPostgresConcurrency.test_09_pg_short_transaction_commit_reconciliation_result`, but not asserted as a queried durable row. The full 20-attribute S-7 audit record requirement remains *Deferred / Pending Dedicated Implementation*.
4. **Representative State Fingerprint Workload Fixture**: Replaced the previous duplicate vote fixture (`i % 10` proposals and users) with a dedicated `build_representative_fingerprint_workload()` helper in `backend/tests/test_phase5_verification_and_performance.py`. The workload now provides 10 proposals, 50 strictly unique votes (10 voters x 5 distinct proposals), 10 electorate members, and 10 canonical clarifications attached to eligible NO votes. Exactly 1 active YES per voter is enforced pursuant to AC-VOT-02, accompanied by 4 NO votes with typed comments. Comprehensive structural assertions protect workload validity.
5. **Unsupported Performance Gates Removed & Replaced with Empirical Benchmarks**: Arbitrary wall-clock pass/fail thresholds (`< 2.0s`) have been removed in favor of algorithmic behavioral invariants (bounds, determinism, mutation sensitivity, order invariance). Micro-benchmark measurements are captured via a standalone runner reporting medians, observed ranges, and explicit warm-up cycles.
6. **SQLite Foreign-Key Enforcement Verified**: The Phase 5 test suite explicitly configures `PRAGMA foreign_keys=ON` on every connection via an isolated engine event listener. A dedicated test (`test_00_sqlite_foreign_key_enforcement_active`) proves that invalid foreign keys are rejected with `IntegrityError` and that session rollback restores full usability.
7. **Photo Privacy Boundary Clarified**: `test_08_photo_service_lifecycle_and_member_embedding_access` validates internal upload persistence, active-member authorization for candidate embedding retrieval, and face-tag persistence. Public HTTP response vector omission is recognized as an integration verification item owned by Panchami at the FastAPI route boundary (`routers/photos.py`).
8. **Round-Cap Deadline Progression Accurately Described**: The report accurately distinguishes ordinary round progression from round-cap branching (which specifically requires `current_round >= 3` and an explicit closed deadline `now >= closes_at`), while preserving the safe-unavailability boundary for early automatic branching.
9. **Overstated Language Reconciled**: Universal claims have been replaced with factual, evidence-backed statements reflecting exact inspected boundaries.

---

## 2. Requirements Traceability Matrix (Authentic Docs Task Cards S-0 through S-8)

The table below maps the authentic task cards defined in `docs/SHARVANI.md` against the evidence established in this repository:

| Task Card Identifier & Title | Target Files & Core Deliverables | Evidence Established in Repository | Gaps / Limitations & Ownership | Status |
| :--- | :--- | :--- | :--- | :--- |
| **TASK CARD S-0: App Lifecycle, Startup Wiring & Deployment Coordination** | `backend/app/main.py`, `render.yaml`, `vercel.json`. Mount routers, CORS, static mounts; coordinate deployment across Render & Vercel. | In-process module loading and router imports boot cleanly without circular dependencies (`test_import_isolation.py`, `test_foundation.py`). | Live cloud deployment to Render/Vercel and cross-platform environment variable configuration are outside local offline test scope. | **Deferred / Deployment Coordination Pending** |
| **TASK CARD S-1: Shared Model Integrity & Baseline Verification** | `backend/app/models/provided.py`, `additive.py`, `alembic/`. Verify 14 provided models, 10 additive models; confirm clean Alembic baseline `c8a6a4789a32`. | 14 provided and 10 additive SQLAlchemy models mapped; Alembic migrations upgrade cleanly from scratch to head (`f1a2b3c4d5e6`) verifying `alembic_version` and 12 selected core/consensus tables in isolated PostgreSQL schema (`backend/tests/test_postgres_concurrency.py::TestPostgresConcurrency.test_01_alembic_schema_verification`). | Full schema parity across all 24 models against `schema.sql` and live Neon DB seed data validation (`backend/seed.py`) remain unverified and pending live integration. | **Partially Verified (Migration Upgrade & Selected Schema Verified / Full DDL Parity & Live Seed Validation Pending)** |
| **TASK CARD S-2: Atomic Concurrency (CAS) & Itinerary Persistence** | `backend/app/services/trip_service.py`. Atomic CAS update on `itineraries.version`; raise `VersionConflictError` on 0 rows affected; transactional retrieval. | CAS version updates succeed on expected version and abort with `VersionConflictError` on stale version (`test_phase5_verification_and_performance.py::test_05`, `test_postgres_concurrency.py::test_02`). Cross-trip isolation verified. | Does not eliminate application-level retries; clients must handle HTTP 409 and refresh. | **VERIFIED** |
| **TASK CARD S-3: Atomic Voting Service & Single-Active-YES Invariant** | `backend/app/services/voting_service.py`. Single-active-YES per slot/cycle (AC-VOT-02); mandatory typed comment on NO; closed-window guard (`ERR_WINDOW_CLOSED`). | Auto-retraction of competing YES votes verified under row lock (`test_phase5_verification_and_performance.py::test_06`); mandatory NO comment enforced (`test_06`); closed-window rejected (`test_07`). | Relies on callers supplying genuine authenticated `user_id`. | **VERIFIED** |
| **TASK CARD S-4: Consensus State Machine & Slot-Level Authoritative Timer** | `backend/app/services/consensus_service.py`. State transitions, authoritative timers, lease-guarded reconciliation, fail-closed row locking. | Unanimous YES confirmation, first-NO timer countdown, async lease claim/expiry, and stale snapshot discard verified (`test_consensus_orchestrator.py`, `test_phase5_verification_and_performance.py::test_09`). Early branching unavailable prior to round cap. | Automated multi-agent LLM negotiation quality is evaluated separately. | **VERIFIED** |
| **TASK CARD S-5: Pure Deterministic Matching Scorers** | `backend/app/ai/matching/` (`group_compatibility_scorer.py`, `guide_compatibility_scorer.py`). 0–100 integer range, 100% deterministic math, zero LLM calls. | Canonical 45/35/20 and legacy 40/30/20/10 weights verified (`test_phase5_verification_and_performance.py::test_01`); date interval overlap verified (`test_02`); synthetic profile pair ranking delta 80 verified (`test_03`); Decision #26 configurable weights & tie-breaker verified (`test_04`). | Long-term weight calibration remains open pending product team sign-off (Decision #26). | **VERIFIED** |
| **TASK CARD S-6: Photo & Face Recognition Persistence Services** | `backend/app/services/photo_service.py`. Candidate embedding retrieval, upload record persistence (`'pending'`), tag persistence (`PhotoPerson`), omit vectors from public output. | Internal upload creation, candidate embedding retrieval with active-member authorization, and tag persistence verified (`test_phase5_verification_and_performance.py::test_08`, `test_postgres_concurrency.py::test_05`). | Public HTTP response vector omission is owned by Panchami (`routers/photos.py GET /api/photos/{trp_id}`) and requires integration verification. | **Partially Verified (Internal Persistence Verified / Public Projection Pending Integration)** |
| **TASK CARD S-7: AI Decision Audit Persistence Implementation** | `backend/app/services/audit_service.py`. Audited AI decision persistence for consensus rounds (20-attribute audit record); dedicated table vs revision snapshot. | Audit event `"STALE_AI_DISCARDED"` persistence in `revision_history` is behaviorally asserted in `backend/tests/test_phase5_verification_and_performance.py::TestPhase5VerificationAndPerformance.test_09_clarification_invalidates_in_flight_consensus_lease`. Reconciliation return action `"BLENDED_PROPOSAL_PUBLISHED"` is returned and asserted in `backend/tests/test_postgres_concurrency.py::TestPostgresConcurrency.test_09_pg_short_transaction_commit_reconciliation_result` (with persistence inspected in `consensus_service.py:720-731`). | A dedicated `audit_service.py` module implementing the full 20-attribute AI decision audit record is not implemented; queried durable row assertion for `"BLENDED_PROPOSAL_PUBLISHED"` in `revision_history` is deferred. Owned by Sharvani for future expansion. | **Deferred / Pending Dedicated Implementation** |
| **TASK CARD S-8: Itinerary PDF Renderer Strategy Finalization** | PDF rendering strategy. Evaluate client-side `@react-pdf/renderer` vs backend WeasyPrint; finalize strategy with Nikitha for FR-EXP-01. | Architectural trade-offs documented in `AI.md` Decision #30. | Implementation and selection between client vs server rendering is deferred to integration with Nikitha. | **Deferred / Architecture Evaluation** |

### Additional Verified Domain & Security Requirements
- **Webhook Cryptographic Verification**: Verification of Svix webhook signatures using validly signed fresh vs expired timestamps verified (`backend/tests/test_phase2_repairs_regression.py::test_regression_svix_signature_cryptographic_freshness_proof`).
- **Clarification State Fingerprint Invalidation**: Invalidation of in-flight consensus leases upon durable clarification submission verified (`backend/tests/test_phase5_verification_and_performance.py::test_09`).
- **Full-State Slot Restoration**: Atomic rollback to historical revision with explicit null handling (`cost: None`, `currency: None`, `entity_id: None`) and cycle countdown reset verified (`backend/tests/test_phase5_verification_and_performance.py::test_10`).

---

## 3. Pure Deterministic Scorer Verification

### 3.1 Group Compatibility Scorer (`group_compatibility_scorer.py`)
- **Zero LLM Overhead**: Pure mathematical execution with zero network or model inference calls.
- **Canonical 45/35/20 Weighting**:
  - Interests: Up to 45 points (Jaccard similarity).
  - Languages: Up to 35 points (Traveler language coverage ratio).
  - Age Group: Up to 20 points (Exact cohort match).
  - Date Overlap: Preserved in breakdown for scheduling analysis.
- **Legacy 40/30/20/10 Weighting Supported**: Preserved for backward compatibility via `use_canonical_weights=False`.
- **Date Availability Interval Overlap**: Handles explicit windows `[user_available_from, user_available_to]` overlapping with `[trip_start, trip_end]`, with fallback to injected `reference_date`.
- **Deterministic Sorting**: `sharedLanguages` and `sharedInterests` arrays are deterministically sorted.

### 3.2 Tour Guide Compatibility Scorer (`guide_compatibility_scorer.py`)
- **Monetary Precision**: Uses Python `Decimal` comparisons for `user_max_budget` vs `guide_day_rate`, preventing floating-point imprecision.
- **Known-Good Synthetic Profile Pair Ranking (Docs Section 8.2 Deliverable)**:
  - **Traveler**: Languages: `["en", "hi"]`, Interests: `["heritage"]`, Max Budget: `Decimal("100.00")`.
  - **Guide A (Heritage)**: Languages: `["en", "hi"]`, Spec: `"heritage"`, Day Rate: `Decimal("80.00")`, Rating: 4.9 -> **Score: 100**.
  - **Guide B (Trekking)**: Languages: `["ta"]`, Spec: `"trekking"`, Day Rate: `Decimal("50.00")`, Rating: 4.8 -> **Score: 20**.
  - **Score Delta**: Exact `100 - 20 = 80` separation favoring Guide A over Guide B.
- **Decision #26 Configurable Weights & Tie-Breaking**:
  - Supports `GuideScoringWeights` (e.g. proposed 30/25/25/20 or equal 25/25/25/25).
  - Deterministic tie-breaker tuple: `(-score, -rating, guide_id)`. When scores tie, higher rating sorts first; if ratings tie, alphanumeric `guide_id` ordering breaks the tie.

---

## 4. Domain Services, Security Policy & SQLite Foreign-Key Verification

### 4.1 SQLite PRAGMA Foreign-Key Enforcement
- Foreign-key enforcement is explicitly active on every connection via an isolated SQLAlchemy engine event listener:
  ```python
  @event.listens_for(self.engine, "connect")
  def set_sqlite_pragma(dbapi_connection, connection_record):
      cursor = dbapi_connection.cursor()
      cursor.execute("PRAGMA foreign_keys=ON")
      cursor.close()
  ```
- **Integrity Proof (`test_00_sqlite_foreign_key_enforcement_active`)**:
  - Verifies `PRAGMA foreign_keys == 1`.
  - Demonstrates that attempting to insert a `Trip` referencing a non-existent `owner_user_id` fails with `sqlalchemy.exc.IntegrityError`.
  - Proves that transaction rollback restores a clean, usable session.
  - Test fixtures in `_setup_test_trip` flush parent entities (`Trip`, `TripMember`, `Itinerary`, `ItineraryItem`) before child entities (`SlotConsensus`) to maintain referential integrity.

### 4.2 Trip Domain Service (`trip_service.py`)
- **Actor Authorization on Private Reads**: Private trips and itineraries reject unauthorized callers with `UnauthorizedDomainActionError`.
- **Cross-Trip Isolation**: Items belonging to Trip X cannot be accessed or manipulated under the context of Trip Y.
- **Atomic CAS Concurrency**:
  - `update_itinerary_version_cas(db, itinerary_id, expected_version)` executes an atomic conditional update.
  - Zero rows affected raises `VersionConflictError` and rolls back.

### 4.3 Voting Domain Service (`voting_service.py`)
- **AC-VOT-02 Single-Active-YES Auto-Retraction**: Casting YES on Proposal B automatically deletes a prior active YES vote cast by the same user on competing Proposal A for the same slot.
- **Mandatory NO Explanations**: A NO vote without a typed comment fails closed with `MandatoryCommentMissingError`.
- **Closed Window & Terminal Slot Protection**: Voting after `closes_at` fails closed with `InvalidStateTransitionError` (`ERR_WINDOW_CLOSED`). Terminal slots (`CONFIRMED`, `BRANCHED`) reject new votes.

### 4.4 Photo Domain Service (`photo_service.py`)
- **Upload Lifecycle**: Upload records are created with initial status `'pending'`, scoped to active trip members.
- **Biometric Candidate Retrieval**:
  - `get_candidate_member_embeddings` queries enrolled `FaceProfile` embeddings for active trip members.
  - Strictly requires an active trip member caller; unauthorized callers are rejected with `UnauthorizedDomainActionError`.
- **Tag Persistence**: Tag records persist into `photo_person` with explicit numeric confidence values in `[0.0, 1.0]`. Photo status updates from `'pending'` to `'processed'`.
- **Public Output Boundary**: Public HTTP response omission of 512-d ArcFace vectors is an integration-level requirement owned by Panchami (`routers/photos.py GET /api/photos/{trp_id}`).

---

## 5. Consensus State Machine, Clarifications & Recovery Invariants

### 5.1 Round Progression vs Round-Cap Branching
- **Ordinary Round Progression**: In rounds 1 and 2, when an AI proposal is reconciled, `slot_consensus.current_round += 1` executes normally upon publishing a blended proposal (`action == "BLENDED"`).
- **Safe-Unavailability Boundary for Early Branching**: Automatic early branching prior to round cap (round 3) is unavailable and raises `EarlyBranchingUnavailableError` with code `ERR_EARLY_BRANCHING_UNAVAILABLE`. Model-supplied or caller-supplied evidence cannot authorize early branching.
- **Round-Cap Automatic Branching Eligibility**: Automatic branching in Mode NA specifically requires the conjunction of:
  1. Eligible round condition: `current_round >= 3`.
  2. Positive closed deadline: `closes_at is not None` AND `now >= closes_at`. A missing or unparseable `closes_at` raises `InvalidStateTransitionError` and is not treated as expired.
- **Mode A Admin Authority**: Mode A preserves administrator authority; AI callbacks cannot unilaterally branch in Mode A without explicit `mode_a_force_branch`.

### 5.2 Clarifications & Async Lease Invalidation
- **Durable Persistence**: Clarifications are stored permanently in `slot_clarifications` with `clarification_text`, `vote_id`, `user_id`, and `extracted_constraints`.
- **State Fingerprint Sensitivity**: SHA-256 fingerprint incorporates proposals, votes, electorate membership, and active clarifications. Changing `clarification_text` mutates the fingerprint.
- **In-Flight Lease Discard**: When an async AI worker holds a reconciliation lease and a clarification is submitted before commit, the database detects the fingerprint mismatch, discards the stale AI result (`"status": "DISCARDED_STALE"`), clears the lease token, and logs an audit record (`"STALE_AI_DISCARDED"`) into `revision_history`.

### 5.3 Full-State Restoration & Null Handling
- Restoring a slot from `revision_history` updates item fields atomically, increments `itineraries.version`, and explicitly resets columns to `NULL` when prior snapshots had `cost: None`, `currency: None`, or `entity_id: None`.
- Clears countdown timers (`closes_at: None`, `first_no_at: None`) and resets `current_round` to 1.

---

## 6. Reproducible In-Process Micro-Benchmarks (Observed Metrics)

### Benchmark Protocol & Methodology
- **Execution Command**: `python -m backend.tests.test_phase5_verification_and_performance --benchmark`
- **Hardware & Runtime Environment**:
  - Python: 3.14.6 (64-bit)
  - Platform: Windows-11-10.0.26200-SP0
  - CPU Architecture: AMD64 / x86_64
- **Measurement Method**:
  - In-process pure algorithm compute (no database I/O, no network calls).
  - 2 warm-up trials to prime CPU caches, followed by 5 repeated measurement trials.
  - Reported metrics: Median batch time, median throughput, and observed min–max range.

```
================================================================================
WanderMatch Reproducible In-Process Micro-Benchmarks (Captured Results)
================================================================================
1. Group Compatibility Scorer (1,000 evaluations per trial x 5 trials):
   - Median Batch Time: 37.03 ms
   - Median Throughput: 27,004.8 ops/sec
   - Observed Range: 22,266.4 - 29,698.4 ops/sec

2. Tour Guide Compatibility Scorer (1,000 evaluations per trial x 5 trials):
   - Median Batch Time: 38.512 ms
   - Median Throughput: 25,966.1 ops/sec
   - Observed Range: 24,089.4 - 36,406.9 ops/sec

3. State Fingerprint Scaling (100 evaluations per trial x 5 trials on representative workload):
   - Payload Composition: 10 proposals, 50 votes (60 transient ORM objects), 10 canonical clarifications (in-memory dicts), 10 electorate members (strings)
   - Median Per-Op Latency: 13.471 ms/eval
   - Median Batch Time: 1,347.1 ms
   - Median Throughput: 74.2 ops/sec
   - Observed Latency Range: 11.646 - 17.612 ms/eval
   - Observed Throughput Range: 56.8 - 85.9 ops/sec
================================================================================
```

*Note: These measurements represent in-memory Python algorithmic micro-benchmarks on local developer hardware across transient in-memory objects (ORM instances and dictionaries, not persistent database rows). They are empirical observations, not approved service-level objectives or production capacity claims.*

---

## 7. Verification Summary & Test Run Results

### 7.1 Offline Network-Denied Test Discovery
Executed with socket-level interception monkeypatching `socket.socket.connect`:
```
Ran 173 tests in 44.578s

OK (skipped=9)
=== SUMMARY ===
Tests run: 173
Failures: 0
Errors: 0
Skipped: 9 (strictly opt-in PostgreSQL tests when RUN_POSTGRES_TESTS is unset)
Network calls observed: 0
```
- **Discovered Tests**: 173 (Reconciled: previous 172-test baseline + 1 new test `test_00_sqlite_foreign_key_enforcement_active`).
- **Passing Tests**: 164.
- **Skipped Tests**: 9 (`backend/tests/test_postgres_concurrency.py`, opt-in live PostgreSQL tests).
- **Failures / Errors**: 0.
- **Network Attempts**: Exactly 0.

### 7.2 Dedicated PostgreSQL Concurrency Test Suite (Historical Verification)
In the prior Phase 5 execution, all 9 live PostgreSQL concurrency tests were executed against the dedicated disposable Neon PostgreSQL target (`sharvani-phase2-test`) with `$env:RUN_POSTGRES_TESTS="1"`:
```
test_01_alembic_schema_verification ... ok
test_02_pg_barrier_coordinated_cas_concurrency ... ok
test_03_pg_barrier_coordinated_competing_yes_votes ... ok
test_04_pg_missing_lock_and_terminal_proposal_rejection ... ok
test_05_pg_concurrent_photo_tag_delivery ... ok
test_06_pg_proposal_creation_participates_in_slot_lock_protocol ... ok
test_07_pg_photo_failure_retry_releases_lock_to_independent_session ... ok
test_08_pg_barrier_coordinated_reconciliation_lease_claim ... ok
test_09_pg_short_transaction_commit_reconciliation_result ... ok

----------------------------------------------------------------------
Ran 9 tests in 58.102s

OK
```
- **Live Target**: Neon managed PostgreSQL test database (`sharvani-phase2-test`).
- **Result**: 9 run, 9 passed, 0 failures, 0 deadlocks observed across barrier-coordinated transactions.
- **Rerun Status**: Not rerun in this bounded repair pass because changes were strictly confined to local SQLite foreign-key enforcement, test assertion cleanup, and documentation reconciliation. The historical PostgreSQL results remain valid.

---

## 8. Consumer Integration & Teammate Handoff

### 8.1 For Panchami (FastAPI Routing & Microservices)
1. **Photo Upload & Gallery Endpoints**:
   - `POST /api/photos`: Call `PhotoPersistenceService.save_uploaded_photo_record(..., initial_status="pending")`. Stream binary bytes and candidate embeddings to DeepFace worker on port 8001. Persist tags via `save_photo_tags_records(..., final_status="processed")`. On worker failure, persist `final_status="failed"` (never `'processed'`).
   - `GET /api/photos/{trp_id}`: **Integration Action**: Ensure the public gallery projection strictly omits `FaceProfile.embedding_data` (512-d ArcFace vector) and returns only safe photo metadata and tagged user IDs.
2. **WebSocket Events**:
   - Broadcast `ConsensusDomainEvent.CLARIFICATION_SUBMITTED` (`"clarificationSubmitted"`) when clarifications land.
   - Broadcast `ConsensusDomainEvent.VOTE_RETRACTED` (`"voteRetracted"`) when AC-VOT-02 auto-retracts prior YES votes.
3. **HTTP 409 Conflict Handling**:
   - Map `VersionConflictError` to HTTP 409 (`"ERR_VERSION_CONFLICT"`).
   - Map `InvalidStateTransitionError` containing `"ERR_WINDOW_CLOSED"` to HTTP 409 (`"ERR_WINDOW_CLOSED"`).
   - Map `EarlyBranchingUnavailableError` to HTTP 409 (`"ERR_EARLY_BRANCHING_UNAVAILABLE"`).

### 8.2 For Nikitha (Frontend & Negotiation UI)
1. **Version Conflict Recovery**:
   - On HTTP 409 `ERR_VERSION_CONFLICT`, refresh the active itinerary from `GET /api/trips/{trip_id}/itinerary` and prompt the user to re-apply their edit.
2. **AC-VOT-02 UI Handling**:
   - When a traveler votes YES on an alternate proposal in the same slot, the frontend should optimistically clear their prior YES checkmark on competing proposals.
3. **Mandatory NO Comments**:
   - Client-side validation must require a non-empty explanation before submitting a NO vote to avoid server-side `MandatoryCommentMissingError` rejection.
4. **Clarification Input on Stalled Slots**:
   - When slots enter consensus reconciliation, surface clarification input cards allowing travelers to refine constraints, triggering server-side fingerprint updates.

---
*Report certified by Sharvani — Phase 5 verification repair complete; authentic task-card traceability restored, SQLite foreign-key enforcement proven, performance benchmarks reproducibly measured, and integration boundaries documented.*

# Sharvani Implementation Phase 1: Authoritative Baseline, Test Foundation & Cross-Member Service Boundaries

**Track Owner**: Sharvani G Bhaskar  
**Primary Specification**: [`docs/SHARVANI.md`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/docs/SHARVANI.md)  
**Shared Contract**: [`docs/INTEGRATION_CONTRACT.md`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/docs/INTEGRATION_CONTRACT.md)  
**Execution Timestamp**: 2026-10-30T20:48:00+05:30  
**Phase Status**: **COMPLETED (Locally & Independently Verified)**

---

## 1. Executive Summary & Phase 1 Scope

In this phase, Sharvani's implementation baseline was formally established, verified against physical codebase reality, and equipped with a self-contained, independent unit testing foundation:
1. **Physical Baseline Inventory**: Inspected physical ORM models (`provided.py`, `additive.py`), migrations, and application startup behavior. Confirmed actual physical column mappings vs target logical attributes.
2. **Side-Effect-Free Model Import Boundary**: Introduced `backend/app/models/base.py` to decouple the declarative `Base` from `backend/app/database.py`. Importing ORM models for tests does not load environment files (`.env`), construct the application database engine, or connect to external databases.
3. **Safe Independent Test Foundation**: Built an isolated in-memory SQLite fixture with `PRAGMA foreign_keys=ON` (`backend/tests/test_db_config.py`). It does not load or fall back to any external database or environment variables. All 10 tests (2 import isolation tests, 6 database/model tests, and 2 scorer sanity tests) pass cleanly using Python's standard library `unittest` test runner with SQLAlchemy as the test dependency.
4. **Honest Scorer Assessment**: Existing tests verify repeated-call stability within the same process. Real-world limitations—specifically `date.today()` dependency in group scoring and arbitrary list ordering from Python set intersections—are explicitly documented as requiring resolution in the later matching implementation phase.
5. **Cross-Member Service Boundary Handoff for Panchami**: Created typed interface definitions (`backend/app/services/contracts.py`) documenting exact caller context, inputs, domain error outcomes, transaction ownership, and fake service behaviors for parallel router development. Policy-dependent rules (timer expiration approval and lease TTL duration) are labeled as subject to approved project policy rather than asserted as hardcoded constants.
6. **Implementation Prerequisites & Unresolved Decision Register**: Documented pending consensus cycle and timer storage requirements, alongside actual entries from the Decision Register in `docs/AI.md §12`.

---

## 2. Actual Implementation Baseline Inventory

### 2.1 Physical ORM Models vs Canonical Schemas

| Table | Model Class | Key Physical Mapped Columns | Status | Notes / Baseline Reality |
| :--- | :--- | :--- | :--- | :--- |
| `trips` | `Trip` ([`provided.py:53`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/app/models/provided.py#L53)) | `trip_id` (PK), `owner_user_id` (FK), `mode`, `status`, `title` | Physical Existing | Verified: column is `owner_user_id` (NOT `created_by`). `mode` defaults to `'Mode NA'`. |
| `trip_members` | `TripMember` ([`provided.py:75`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/app/models/provided.py#L75)) | `member_id` (PK), `trip_id`, `user_id`, `role`, `status` | Physical Existing | Verified: `status` defaults to `'active'`. `role` defaults to `'viewer'`. Unique on `(trip_id, user_id)`. |
| `itineraries` | `Itinerary` ([`provided.py:88`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/app/models/provided.py#L88)) | `itinerary_id` (PK), `trip_id`, `version`, `is_active` | Physical Existing | Verified: `version` defaults to 1. CAS updates mutate this integer. |
| `itinerary_items` | `ItineraryItem` ([`provided.py:105`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/app/models/provided.py#L105)) | `item_id` (PK), `itinerary_id`, `title`, `cost`, `currency` | Physical Existing | Verified: `cost` is `Numeric(12, 2)`. Decimal precision strictly required. |
| `proposals` | `Proposal` ([`provided.py:128`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/app/models/provided.py#L128)) | `proposal_id` (PK), `itinerary_id`, `proposed_by_user_id`, `action`, `status`, `target_item_id` | Physical Existing | Verified: `action` stores `'replace_item'` or `'ADVISORY_PROPOSAL'`. `status` is `'open'`, `'accepted'`, `'rejected'`. |
| `votes` | `Vote` ([`provided.py:146`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/app/models/provided.py#L146)) | `vote_id` (PK), `proposal_id`, `user_id`, `value`, `comment` | Physical Existing | Verified: `value` has check constraint `('yes', 'no', 'abstain')`; application ignores 'abstain'. |
| `slot_consensus` | `SlotConsensus` ([`additive.py:18`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/app/models/additive.py#L18)) | `consensus_id` (PK), `item_id`, `slot_status`, `current_round`, `consensus_cycle`, `first_no_at` | Physical Existing | Verified: column is `slot_status` (NOT `status`). Target `closes_at` is NOT currently a column (tracked in `first_no_at`). |
| `branches` | `Branch` ([`additive.py:30`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/app/models/additive.py#L30)) | `branch_id` (PK), `item_id`, `parent_branch_id`, `title`, `cost_delta`, `status` | Physical Existing | Verified: additive table. `parent_branch_id` self-referential FK. |
| `revision_history`| `RevisionHistory` ([`additive.py:53`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/app/models/additive.py#L53)) | `revision_id` (PK), `item_id`, `version_number`, `snapshot_data`, `created_by` | Physical Existing | Verified: additive table holding serialized state snapshots and audit events. |
| `photos` | `Photo` ([`additive.py:80`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/app/models/additive.py#L80)) | `photo_id` (PK), `trip_id`, `uploader_id`, `photo_url`, `processing_status` | Physical Existing | Verified: status `'pending'`, `'processed'`, `'failed'`. NO count columns (`face_count`) exist. |
| `photo_person` | `PhotoPerson` ([`additive.py:89`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/app/models/additive.py#L89)) | `pp_id` (PK), `photo_id`, `user_id`, `confidence` | Physical Existing | Verified: PK is `pp_id` (NOT `tag_id`). `user_id` is NOT NULL (unknown faces cannot be stored). |

### 2.2 Application Startup & Entry Point Trace
- Entry point: [`backend/app/main.py`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/app/main.py).
- On module import:
  1. `Base.metadata.create_all(bind=engine)` runs at line 14. In production this uses `DATABASE_URL` (defaults to local `wandermatch.db` if unset).
  2. Creates directory `backend/static/uploads` at line 28.
  3. Registers WebSocket endpoints `/ws/trips/{trip_id}` with token extraction and `ws_manager.authenticate_and_connect`.
  4. Registers routers: `auth`, `trips`, `matching`, `face`, `photos`, `consensus`.
- **Packaging & Prototype Reality**:
  - `ai/AIConsensus/` contains the initial consensus prototype. It is imported by tests expecting `pytest`.
  - Canonical future implementation package destination for domain services is **[`backend/app/services/`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/app/services/)**, and for AI matching/consensus is **[`backend/app/ai/`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/app/ai/)**. No redundant parallel directory was created.

---

## 3. Safe Independent Test Foundation

### 3.1 Architecture & Isolation
- **Side-Effect-Free Declarative Base**: [`backend/app/models/base.py`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/app/models/base.py) defines the shared `Base = declarative_base()`. It does not load dotenv or initialize any engine.
- **Configuration Module**: [`backend/tests/test_db_config.py`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/tests/test_db_config.py).
  - Uses `sqlite:///:memory:` with an event listener on connect setting `PRAGMA foreign_keys=ON`.
  - Does not read `DATABASE_URL` or environment files.
  - Generates isolated sessions bound strictly to the in-memory engine.
- **Import Boundary Regression Test**: [`backend/tests/test_import_isolation.py`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/tests/test_import_isolation.py) (2 tests).
  - Demonstrates that importing test configuration does NOT pull in `backend.app.database` or `dotenv`.
  - Proves that all models share the single canonical `Base.metadata` registry.
- **Foundation Test Suite**: [`backend/tests/test_foundation.py`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/tests/test_foundation.py) (6 tests).
  1. `test_01_schema_created_successfully`: Table existence.
  2. `test_02_foreign_key_enforcement`: Rejection of orphaned records with `IntegrityError`.
  3. `test_03_write_and_query_persistence`: Parent/child persistence and query fidelity.
  4. `test_04_test_isolation_guarantee`: Proves zero cross-test data leakage.
  5. `test_05_slot_consensus_physical_mapping`: Column fidelity for `item_id`, `slot_status`, `consensus_cycle`.
  6. `test_06_photo_person_physical_mapping`: Column fidelity for `pp_id`, `photo_id`, `user_id`, `confidence`.
- **Deterministic Scorer Sanity Suite**: [`backend/tests/test_scorers.py`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/tests/test_scorers.py) (2 tests).
  1. `test_01_group_compatibility_repeated_call_same_process`: Repeated-call numerical stability for group scoring; identifies set ordering limitations.
  2. `test_02_guide_compatibility_repeated_call_same_process`: Repeated-call numerical stability for guide scoring and Decimal budget evaluation.

### 3.2 Verification Results
```powershell
python -m unittest discover backend/tests
```
**Actual Command Output**:
```text
.C:\Users\gjaya\AppData\Local\Programs\Python\Python314\Lib\site-packages\sqlalchemy\sql\schema.py:3627: DeprecationWarning: datetime.datetime.utcnow() is deprecated and scheduled for removal in a future version. Use timezone-aware objects to represent datetimes in UTC: datetime.datetime.now(datetime.UTC).
  return util.wrap_callable(lambda ctx: fn(), fn)
...C:\Users\gjaya\OneDrive\Desktop\PROJECTS\wander-match-final\backend\tests\test_foundation.py:106: DeprecationWarning: datetime.datetime.utcnow() is deprecated and scheduled for removal in a future version. Use timezone-aware objects to represent datetimes in UTC: datetime.datetime.now(datetime.UTC).
  first_no_at=datetime.utcnow()
......
----------------------------------------------------------------------
Ran 10 tests in 3.052s

OK
```
*Zero failures, zero errors, zero external network or database calls. Uses standard library `unittest` runner with SQLAlchemy 2.0.x as test dependency.*

---

## 4. Cross-Member Service Boundary Handoff for Panchami

The executable service interfaces are defined in [`backend/app/services/contracts.py`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/app/services/contracts.py).

### 4.1 Boundary Specifications
1. **Trip & Membership (`ITripDomainService`)**:
   - `verify_trip_membership(db: Session, trip_id: str, user_id: str) -> bool`: Pure query. Used by Panchami during WebSocket connect and route access guards.
   - `update_itinerary_version_cas(db: Session, itinerary_id: str, expected_version: int) -> int`: Mutates state. Runs atomic CAS. If 0 rows affected, raises `VersionConflictError` (which Panchami maps to `HTTP 409 Conflict`).
2. **Voting & Invariants (`IVotingDomainService`)**:
   - `cast_vote(db: Session, proposal_id: str, user_id: str, value: str, comment: Optional[str]) -> Dict[str, Any]`: Mutates state.
   - Panchami passes `user_id` strictly from verified authentication (`current_user.user_id`).
   - If `value == 'no'` and comment is empty, Sharvani's service raises `MandatoryCommentMissingError` (mapped by Panchami to `HTTP 400 Bad Request`).
   - Automatically retracts prior YES votes on competing proposals in the same slot (`AC-VOT-02`).
3. **Consensus & Slot Proposals (`IConsensusDomainService`)**:
   - `confirm_slot_proposal(db: Session, item_id: str, proposal_id: str, expected_version: int, confirming_user_id: str) -> Dict[str, Any]`:
     - Verifies caller auth before status check.
     - Acquires row lock on `SlotConsensus` first, then `Itinerary` second.
     - In Mode A: requires `trip.owner_user_id == confirming_user_id` (raises `UnauthorizedDomainActionError` / 403).
     - In Mode NA: requires server evaluation under authoritative acceptance policy (e.g. unanimous YES across active electorate members; timer-based auto-acceptance is subject to approved countdown policy and unresolved cycle/timer schema prerequisites).
     - Already confirmed identical proposal returns idempotent `200 ALREADY_CONFIRMED`; conflicting proposal raises `VersionConflictError` / 409.
   - `start_async_reconciliation(db: Session, item_id: str) -> Dict[str, Any]`: Captures state snapshot and acquires an atomic lease claim under configured policy.
4. **Photo Persistence & Candidates (`IPhotoPersistenceService`)**:
   - `get_candidate_member_embeddings(db: Session, trip_id: str) -> List[Dict[str, Any]]`: Reads state. Returns 512-d ArcFace candidate vectors for active trip members. Panchami forwards these to the worker on port 8001; vectors are **never** returned to the browser.
   - `save_uploaded_photo_record(db, photo_id, trip_id, uploader_id, photo_url, initial_status='pending')`: Mutates state.
   - `save_photo_tags_records(db, photo_id, face_matches, final_status='processed')`: Mutates state. Persists matched `PhotoPerson` tags (`pp_id`). Updates status to `'processed'` on success or `'failed'` on worker error.
5. **Security & Webhook (`ISecurityService`)**:
   - `verify_svix_signature(payload: bytes, headers: dict) -> dict`: Cryptographic check.
   - `sync_clerk_user_to_db(db: Session, clerk_data: dict) -> Dict[str, Any]`: Idempotent atomic user provisioning.

### 4.2 Transaction Ownership
- **Rule**: Panchami's router opens a database session (`db = Depends(get_db)`) and passes it to Sharvani's domain service.
- **Sharvani owns the transaction boundaries inside the service**: The domain service manages atomic commits or rollbacks on exception. Panchami must not independently commit the transaction after a domain service call.

### 4.3 Fake Service Behavior for Panchami's Parallel Testing
Panchami can mock these services using pure in-memory test doubles:
- `FakeTripService`: returns `True` for membership, returns `expected_version + 1` for CAS or raises `VersionConflictError` when simulating concurrent conflict.
- `FakeVotingService`: validates `comment` on `'no'`, tracks votes in a dict, retracts competing YES.
- `FakeConsensusService`: returns `{"status": "CONFIRMED", "version": expected_version + 1}`.
- `FakePhotoService`: returns `[{"user_id": "usr_alice", "embedding_data": [0.1]*512}]` for candidate embeddings, stores photo record in memory.

---

## 5. Implementation Prerequisites & Unresolved Decision Register

### 5.1 Known Implementation Prerequisites & Limitations
1. **Scorer Determinism & Date Sensitivity**:
   - `compute_group_compatibility` calls `date.today()`, making the date overlap score time-sensitive across distinct run dates.
   - `compute_group_compatibility` converts set intersections (`user_set & trip_set`) directly to lists without sorting, which does not guarantee stable order across different Python hash seeds.
   - These limitations will be addressed during the dedicated matching implementation phase by parameterizing the reference date and deterministically sorting set outputs.
2. **Consensus Cycle & Proposal Binding**:
   - In `backend/app/models/additive.py`, `slot_consensus.consensus_cycle` is an Integer (defaults to 1). Proposal binding to the active cycle must be enforced logically or via explicit cycle tracking.
3. **Durable Countdown Timer Storage**:
   - Physical column `slot_consensus.closes_at` does not exist in the current database; `first_no_at` is present. Production background evaluation of countdown windows requires adding `closes_at` via an Alembic migration in Phase 2 or deriving it deterministically from `first_no_at + 10m`.
4. **Canonical Serialization Typing**:
   - `canonicalize_extracted_constraints` must discriminate `isinstance(v, bool)` before `isinstance(v, (int, float))` and preserve full float precision without two-decimal rounding.

### 5.2 Real Decision Register Entries (`docs/AI.md §12`)
The following entries directly affect subsequent implementation phases:
- **Decision #8 (POI Catalog Geocoding & Verification)**: Grounding POI coordinates via verified factual inventory rather than model hallucination.
- **Decision #11 (Transit Routing Engine)**: Road routing (OSRM / Mapbox) vs straight-line Euclidean distance approximation.
- **Decision #17 (Consensus Lease TTL)**: Baseline is subject to multi-tenant latency benchmarks and configured policy; 30s is an initial baseline, not an immutable constant.
- **Decision #18 (Facial Embedding Storage Engine)**: Selection of PostgreSQL `pgvector` vs JSONB vs binary blob for ArcFace 512-d vectors.
- **Decision #23 (Multi-Currency Reconciliation)**: Cross-currency comparison handling for budget constraints.
- **Decision #26 (Deterministic Matching Scorers)**: Approved: pure math, 0–100 integer scores, zero LLM dependencies.
- **Decision #28 (Operational LLM Inferences & Timeouts)**: Bounded client-side timeouts (8s) with typed technical fallback (`ERR_LLM_TIMEOUT`).
- **Decision #29 (AI Decision Audit Persistence)**: Dedicated `audit_logs` table vs `revision_history` snapshot JSON data.
- **Decision #30 (Itinerary PDF Rendering Strategy)**: Client-side `@react-pdf/renderer` in frontend vs backend WeasyPrint HTML-to-PDF compilation.
- **Decision #31 (Authoritative Slot Countdown Timers)**: Enforcing countdown timers at the slot level (`slot_consensus.closes_at`), excluding test-clock controls from production routes.

---

## 6. Access & Environment Configuration Checklist (For Later Phases)

No secrets or credentials are required for Phase 1. For later database and external integration phases, the following environment variables will be needed in private `.env` (never committed to git):
1. `DATABASE_URL`: Synchronous PostgreSQL connection string (`postgresql://...` or `postgresql+psycopg2://...`).
2. `CLERK_SECRET_KEY`: Secret key for backend Clerk API access and token verification.
3. `CLERK_WEBHOOK_SECRET`: Svix secret string (`whsec_...`) for webhook signature verification.
4. `NGROK_LLM_URL`: Optional public tunnel URL for local Ollama instance (serving Phi-4-mini) when running cloud-to-local development.
5. `DEEPFACE_SERVICE_URL`: Base URL for isolated face recognition worker (defaults to `http://127.0.0.1:8001`).

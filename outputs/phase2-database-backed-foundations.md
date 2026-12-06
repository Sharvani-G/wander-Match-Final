# Sharvani Implementation Phase 2: Database-Backed Domain Foundations & Service Handoffs

**Track Owner**: Sharvani G Bhaskar  
**Primary Specifications**: [`docs/SHARVANI.md`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/docs/SHARVANI.md), [`docs/INTEGRATION_CONTRACT.md`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/docs/INTEGRATION_CONTRACT.md), [`docs/DATABASE.md`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/docs/DATABASE.md), [`docs/AI.md`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/docs/AI.md)  
**Execution Timestamp**: 2026-10-30T22:04:00+05:30  
**Phase Status**: **COMPLETED (Locally & PostgreSQL Verified on Dedicated Disposable Test Branch)**

---

## 1. Executive Summary & Implemented Operations

Phase 2 establishes the core persistence and domain business foundations that Panchami's transport routers can invoke in-process:
1. **Trip & Membership Domain Service (`TripDomainService`)**:
   - `verify_trip_membership`: Pure authorized query.
   - `get_trip`, `get_itinerary_with_items`: Authorized domain reads.
   - `update_itinerary_version_cas`: Atomic CAS update on `itineraries.version`. Raises `VersionConflictError` on 0 rows affected.
   - `update_itinerary_item_atomically`: Atomically updates master item, increments itinerary version, and records `RevisionHistory` snapshot in a single transaction.
2. **Proposal Domain Service (`ProposalDomainService`)**:
   - `create_slot_proposal`: Creates candidate proposal with status `'open'`, validates target item and membership. Guarantees that creating a proposal does **NOT** increment the master itinerary version or confirm the slot.
   - `list_proposals_for_slot`: Lists slot candidate proposals.
3. **Voting Domain Service (`VotingDomainService`)**:
   - `cast_vote`: Enforces binary votes (`yes`/`no`), mandatory non-empty comment for `no`, and single-active-YES auto-retraction (`AC-VOT-02`) across competing proposals in the same slot.
   - `get_slot_votes_summary`: Summarizes tallies and dissent comments.
4. **Photo Persistence Domain Service (`PhotoPersistenceService`)**:
   - `get_candidate_member_embeddings`: Queries 512-d ArcFace vectors scoped strictly to active members of the trip.
   - `save_uploaded_photo_record`: Creates Photo record in status `'pending'`.
   - `save_photo_tags_records`: Validates face matches structure, maps to `PhotoPerson.pp_id`, rejects null `user_id`, and transitions photo status to `'processed'` or `'failed'`.
5. **Security & Provisioning Domain Service (`SecurityService`)**:
   - `verify_svix_signature`: Cryptographic verification of Svix webhook headers.
   - `sync_clerk_user_to_db`: Idempotent atomic user provisioning and preference creation.
6. **PostgreSQL Concurrency & Invariant Verification**:
   - Verified multi-session CAS version conflicts (`VersionConflictError` &rarr; HTTP 409 simulation) and concurrent `AC-VOT-02` row lock serialization against the dedicated disposable Neon test branch `sharvani-phase2-test`.

---

## 2. Bounded Implementation Map & Route Consumer Handoff

| Domain Service File | Implemented Operations | Target Consumer Route(s) | Current Route Status & Required Extraction |
| :--- | :--- | :--- | :--- |
| [`trip_service.py`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/app/services/trip_service.py) | `verify_trip_membership`<br>`get_trip`<br>`get_itinerary_with_items`<br>`update_itinerary_version_cas`<br>`update_itinerary_item_atomically` | `routers/trips.py` (`GET /api/trips/{id}`, `PATCH /api/trips/{id}/items/{item_id}`)<br>`websocket_manager.py` | Currently, `trips.py` performs direct inline ORM mutations without atomic CAS. Panchami will replace inline queries with `TripDomainService` calls passing `db: Session`. |
| [`proposal_service.py`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/app/services/proposal_service.py) | `create_slot_proposal`<br>`list_proposals_for_slot` | `routers/consensus.py` (`POST /api/proposals`, `GET /api/proposals/item/{item_id}`) | Currently, `consensus.py` creates proposals inline. It must invoke `ProposalDomainService.create_slot_proposal()` and map `ProposalScopeMismatchError` to HTTP 400. |
| [`voting_service.py`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/app/services/voting_service.py) | `cast_vote`<br>`get_slot_votes_summary` | `routers/consensus.py` (`POST /api/votes`, `POST /api/votes/batch`) | Currently, `consensus.py` only retracts prior votes on the *same* proposal. It must call `VotingDomainService.cast_vote()` to enforce `AC-VOT-02` cross-proposal auto-retraction. |
| [`photo_service.py`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/app/services/photo_service.py) | `get_candidate_member_embeddings`<br>`save_uploaded_photo_record`<br>`save_photo_tags_records` | `routers/photos.py` (`POST /api/photos`, `GET /api/photos/{trip_id}`) | Currently, `photos.py` sends local file paths to worker and sets premature completion. Panchami will call `save_uploaded_photo_record(status='pending')`, stream bytes + candidate vectors, then call `save_photo_tags_records()`. |
| [`security_service.py`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/app/services/security_service.py) | `verify_svix_signature`<br>`sync_clerk_user_to_db` | `routers/auth.py` (`POST /api/auth/webhook`) | Currently, `auth.py` extracts svix headers inline. It will delegate verification and atomic sync to `SecurityService`. |

---

## 3. Database & Migration Findings

1. **Preserved Schema Baseline**:
   - Baseline migration `c8a6a4789a32` remains the authoritative starting revision.
   - All physical column names are preserved: `Trip.owner_user_id`, `SlotConsensus.slot_status`, `consensus_cycle`, `first_no_at`, `PhotoPerson.pp_id`.
2. **Decoupled Declarative Base**:
   - `backend/app/models/base.py` guarantees side-effect-free imports without dotenv side effects or unwanted engine initialization.
3. **Pending Migration Prerequisites (Phase 3/4)**:
   - `SlotConsensus.closes_at` is an explicit requirement for durable countdown state machine evaluation. In Phase 2, countdown state was initialized in `first_no_at`. An additive migration will be prepared when consensus orchestration is implemented.
   - Physical storage for 512-d ArcFace vectors remains pending Decision #18 (currently stored as JSON arrays in `face_profiles.embedding_data`).

---

## 4. Test Verification Evidence

The test suite contains **21 passing tests** across 5 modules:

```powershell
python -m unittest discover backend/tests
```

### Actual Command Output
```text
C:\Users\gjaya\AppData\Local\Programs\Python\Python314\Lib\site-packages\sqlalchemy\sql\schema.py:3627: DeprecationWarning: datetime.datetime.utcnow() is deprecated and scheduled for removal in a future version. Use timezone-aware objects to represent datetimes in UTC: datetime.datetime.now(datetime.UTC).
  return util.wrap_callable(lambda ctx: fn(), fn)  # type: ignore
.....................
----------------------------------------------------------------------
Ran 21 tests in 27.937s

OK
```

### Test Breakdown
- [`backend/tests/test_import_isolation.py`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/tests/test_import_isolation.py) (2 tests):
  - `test_01_clean_import_boundary`: Proves importing test fixtures does not pull in `backend.app.database` or `dotenv`.
  - `test_02_shared_metadata_registry`: Proves single shared `Base.metadata`.
- [`backend/tests/test_foundation.py`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/tests/test_foundation.py) (6 tests):
  - Schema creation, foreign key enforcement, ORM query persistence, test isolation, physical column mapping for `SlotConsensus` and `PhotoPerson`.
- [`backend/tests/test_scorers.py`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/tests/test_scorers.py) (2 tests):
  - Repeated-call stability for group and guide scorers within the same process.
- [`backend/tests/test_domain_services.py`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/tests/test_domain_services.py) (9 tests):
  - `test_01_membership_verification`: Active membership verification.
  - `test_02_cas_itinerary_version_update`: Atomic CAS update and `VersionConflictError` on mismatch.
  - `test_03_atomic_item_update_and_audit`: Atomic master item update with `RevisionHistory` audit snapshot.
  - `test_04_create_candidate_proposal`: Proposal in status `'open'`; itinerary version remains unmodified.
  - `test_05_proposal_scope_and_membership_validation`: Non-member proposal creation blocked.
  - `test_06_binary_voting_and_mandatory_comment`: Rejection of NO without comment; acceptance of NO with typed comment.
  - `test_07_ac_vot_02_single_active_yes_auto_retraction`: Auto-retraction of prior YES on competing proposal in same slot.
  - `test_08_photo_record_and_candidate_embeddings`: Scoped candidate retrieval and `PhotoPerson` tags persistence.
  - `test_09_clerk_user_sync_idempotency`: Idempotent user and preference provisioning.
- [`backend/tests/test_postgres_concurrency.py`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final/backend/tests/test_postgres_concurrency.py) (2 tests):
  - `test_01_pg_cas_concurrency_conflict`: Concurrent multi-threaded writers attempting simultaneous CAS updates; exactly one succeeds and one raises `VersionConflictError` (HTTP 409 simulation).
  - `test_02_pg_concurrent_ac_vot_02_serialization`: Concurrent multi-threaded competing YES votes on the same slot; row-lock serialization guarantees exactly 1 active YES vote remains.

---

## 5. Panchami’s Actionable Handoff

Panchami can now import and call these domain services directly in-process:

```python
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
```

### Error Mapping Table for Routers
- `EntityNotFoundError` &rarr; `HTTPException(status_code=404, detail=str(e))`
- `UnauthorizedDomainActionError` &rarr; `HTTPException(status_code=403, detail=str(e))`
- `VersionConflictError` &rarr; `HTTPException(status_code=409, detail=str(e))`
- `MandatoryCommentMissingError` &rarr; `HTTPException(status_code=400, detail=str(e))`
- `ProposalScopeMismatchError` &rarr; `HTTPException(status_code=400, detail=str(e))`
- `MalformedPayloadError` &rarr; `HTTPException(status_code=400, detail=str(e))`

### Transaction Ownership Contract
- Routers obtain `db: Session = Depends(get_db)` and pass it into the domain service methods.
- **The domain service owns the transaction boundary** (executing `db.commit()` on success or `db.rollback()` on error).
- Routers must **not** independently commit transactions after domain calls.

---

## 6. Git Working Tree State

Inspected via `git status --short`:
```text
 M .gitignore
 M backend/app/database.py
 M backend/app/models/additive.py
 M backend/app/models/provided.py
 M outputs/phase1-implementation-baseline-and-service-boundaries.md
?? backend/app/models/base.py
?? backend/app/services/__init__.py
?? backend/app/services/contracts.py
?? backend/app/services/photo_service.py
?? backend/app/services/proposal_service.py
?? backend/app/services/security_service.py
?? backend/app/services/trip_service.py
?? backend/app/services/voting_service.py
?? backend/tests/
?? outputs/phase2-database-backed-foundations.md
```
- No commits or pushes were performed.
- All credentials remain strictly confined to the gitignored `backend/.env.test.local`.


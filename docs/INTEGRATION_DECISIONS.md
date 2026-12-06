# WanderMatch — Integration Decision Record (Phase 1 Baseline)

**Branch:** `panch-api` (uncommitted working baseline; no commits/pushes to `main`)  
**Author:** Panchami P (Transport, Schemas, WebSocket & DeepFace Microservice Owner)  
**Authoritative References:** `docs/PANCHAMI.md`, `docs/INTEGRATION_CONTRACT.md`, `docs/data/enums.json`  
**Status:** Active Working Decision Record (`[PHASE 1 REVIEW]`)

> [!IMPORTANT]
> **Classification Key:**
> - **CONFIRMED:** Verified directly in repository files, `docs/INTEGRATION_CONTRACT.md`, `docs/PANCHAMI.md`, or `origin/niki-ui`.
> - **SELECTED DECISION:** Chosen engineering direction for Panchami's transport layer, pending cross-team sync where noted.
> - **UNRESOLVED:** Missing service module, unconfirmed return shape, or cross-branch conflict requiring Sharvani/Nikitha confirmation.

---

## 1. Proposal Creation Contract (`POST /api/proposals`)

- **CONFIRMED (Panchami Schema):** `ProposalCreate` in `backend/app/schemas/proposal.py` enforces `CamelModel` (`itmId`, `title` 3–120 chars, `rationale` 10–500 chars, `entityType` validated against `LEGAL_ENTITY_TYPES` from `docs/data/enums.json`, `entityId`, `costDelta` normalized 2-decimal string, `currency` 3 chars) and omits caller identity (`proposed_by_user_id`).
- **CONFIRMED (`origin/niki-ui` Conflict):** `origin/niki-ui:frontend/src/lib/api.ts` currently sends snake_case `{ itm_id, proposed_by_user_id, title, rationale, cost_delta: float, currency: 'INR' }` and omits `entityType`.
- **SELECTED DECISION:**
  - Caller identity is always derived from `current_user.user_id` (`Depends(get_current_user)`), never from request body fields.
  - `POST /api/proposals` will return `ProposalResponse` camelCase fields (`prpId`, `itmId`, `title`, `rationale`, `costDelta`, `currency`, `closesAt`, `status`, `currentRound`).
  - Frontend `api.ts` alignment to `ProposalCreate` is scheduled for Phase 6 cross-boundary integration (or coordinated with Nikitha).
- **UNRESOLVED:**
  - `submit_proposal(db, slot_id, user_id, data)` (`docs/PANCHAMI.md` §9.3.A) is **not** declared in `IDomainTripService` (§10.1), and `backend/app/services/trip_service.py` does not exist yet.
  - Exact return type of `submit_proposal` (`(Proposal ORM, bool is_queued)` vs `(dict, bool)`) and `is_queued` semantics require Sharvani's confirmation.

---

## 2. Voting Request & Response Contract (`POST /api/votes`)

- **CONFIRMED (Panchami Schema):** `VoteCreate` in `backend/app/schemas/vote.py` enforces binary `value` (`yes` | `no`, rejecting `abstain`), trims valid `no`-vote comments, and rejects `None`/empty/whitespace `no`-vote comments with `VAL_EMPTY_NO_COMMENT`. `VoteResponse` defines `votId`, `prpId`, `userId`, `value`, `comment`, `castAt`.
- **CONFIRMED (Service Contract):** `docs/INTEGRATION_CONTRACT.md` §6.1 specifies `backend/app/services/voting_service.py` exporting `cast_vote(db: Session, proposal_id: str, user_id: str, value: str, comment: str | None) -> Vote`.
- **CONFIRMED (`origin/niki-ui` Conflict):** Current `consensus.py` and `origin/niki-ui` accept `user_id` in `CastVoteRequest` and return a consensus summary dict (`status`, `proposal_id`, `unanimous_fast_path`, `yes_count`, `no_count`, `total_members`, `slot_status`, `closes_at`).
- **SELECTED DECISION:**
  - `POST /api/votes` will accept `VoteCreate` and derive `user_id` strictly from `current_user.user_id`.
- **UNRESOLVED:**
  - Whether `POST /api/votes` returns strictly `VoteResponse` (§11) or includes consensus summary fields for Nikitha's UI requires Sharvani & Nikitha confirmation.
  - `backend/app/services/voting_service.py` does not exist yet on `panch-api` or `main`.

---

## 3. Timer Check Contract & `closes_at` Handling (`POST /api/proposals/check-timer`)

- **CONFIRMED (Implemented on `panch-api`):**
  - `CheckTimerRequest` in `backend/app/schemas/proposal.py` accepts `prpId` (`min_length=1`) with `extra="forbid"`, rejecting `advance_minutes` / `advanceMinutes` in production.
  - `consensus.py` `_is_deadline_expired(closes_at, now)` fixes the Python operator-precedence bug (`proposal.closes_at.tzinfo` evaluated before `proposal.closes_at is not None`), safely returning `False` when `closes_at is None` without fabricating a deadline.
  - `check_timer` evaluates `datetime.now(timezone.utc)` and omits `simulated_now`.
- **UNRESOLVED:**
  - `SlotConsensus.closes_at` column is still missing from `backend/app/models/additive.py` (Sharvani-owned Alembic migration prerequisite per `docs/PANCHAMI.md` §3).
  - `backend/app/services/consensus_service.py` does not exist yet; `check_timer` currently preserves inline DB queries until `consensus_service` lands.

---

## 4. Security Module Path & Webhook Contract (`POST /api/auth/webhook`)

- **CONFIRMED (Audit of `backend/app/routers/auth.py`):**
  - `clerk_webhook` extracts `svix-id`, `svix-timestamp`, and `svix-signature` headers and reads raw `await request.body()` bytes without JSON re-serialization.
  - **CRITICAL FINDING:** `auth.py:L116–122` currently contains an **insecure unverified fallback** (`json.loads(body.decode("utf-8"))`) when Svix headers are missing or `CLERK_WEBHOOK_SECRET` is unset/placeholder, and writes `User` records inline instead of delegating to Sharvani's security boundary.
- **CONFIRMED (Path Conflict):**
  - `docs/INTEGRATION_CONTRACT.md:L103` and `docs/SHARVANI.md:L88` specify `backend/app/core/security.py` `[PROPOSED]`.
  - `backend/app/dependencies.py` (`get_security_service`) currently targets `backend/app/services/security.py`. Neither file exists yet, and `svix` is not installed in Python 3.12.
- **SELECTED DECISION:**
  - Leave `auth.py` webhook delegation untouched until Sharvani confirms the canonical security module path (`backend/app/core/security.py` vs `backend/app/services/security.py`) and exact `verify_svix_signature` / `sync_clerk_user_to_db` signatures.
  - Once confirmed, remove the unverified JSON fallback and delegate strictly via `Depends(get_security_service)`.

---

## 5. Consensus Reconciliation Contract (`POST /api/consensus/reconcile`)

- **CONFIRMED (Panchami Schema):** `ReconcileRequest` in `backend/app/schemas/proposal.py` accepts `prpId` (`prp_id`) and omits caller `user_id`.
- **CONFIRMED (`origin/niki-ui` Conflict):** `origin/niki-ui` `api.ts` sends `{ prp_id, itm_id, user_id }` and expects `ReconcileResult` (`mode`, `round`, `compromise_title`, `rationale`, `whatHappened`, `concernsRemain`, `recommendation`, `status`, `closes_at`, `proposal_id`), whereas `docs/PANCHAMI.md` §9.5.A specifies `{ prpId }` → `{ action, currentRound, blendedPlan }`.
- **UNRESOLVED:** Requires cross-team alignment with Sharvani (`consensus_service.reconcile_slot`) and Nikitha (`api.ts`) before refactoring `POST /api/consensus/reconcile`.

---

## 6. Route Compatibility Decisions (`origin/niki-ui` vs. `docs/PANCHAMI.md`)

| Route | `origin/niki-ui` | `docs/PANCHAMI.md` | Decision |
| --- | --- | --- | --- |
| `GET /api/trips/{trpId}/proposals` | Implemented in `consensus.py:L284` | Not listed in §9.3 | **UNRESOLVED:** Decide whether to retain as additive read route or migrate frontend to `/slots/{itm_id}/active-proposal`. |
| `POST /api/consensus/accept` | Implemented in `consensus.py:L1239` | Only `/api/consensus/mode-a/accept` | **UNRESOLVED:** Clarify with Sharvani & Nikitha whether `/consensus/accept` is retained or consolidated. |
| Branches `GET` | `/api/items/${itmId}/branches` | `/api/branches/{itm_id}` (§9.7) | **SELECTED DECISION:** Align to canonical `/api/branches/{itm_id}` or provide coordinated alias during Phase 5/6. |

---

## 7. RFC 7807 Error Handling

- **CONFIRMED (Implemented on `panch-api`):** `backend/app/errors.py` implements `build_problem_detail` and `problem_detail_response` with `application/problem+json` and exact §12 fields (`type`, `title`, `status`, `detail`, `instance`, `code`, `invalidParams`).
- **SELECTED DECISION:**
  - Because `backend/app/main.py` is owned by Sharvani, Panchami will convert FastAPI `RequestValidationError` into §12 RFC 7807 `400`/`422` responses using a router-scoped custom `APIRoute` (`RFC7807ValidationRoute`) on Panchami-owned routers, avoiding edits to `main.py`.
- **UNRESOLVED:** Confirm whether `https://wandermatch.app/errors` is the canonical base URI for all error `type` values beyond the §12 `val-empty-no-comment` example.

---

## 8. Transaction & WebSocket Ownership

- **CONFIRMED (`docs/PANCHAMI.md` §0.C & §7):**
  - All database transactions and atomic CAS concurrency (`itineraries.version`) execute inside Sharvani's domain services (`backend/app/services/`).
  - Panchami's routers pass `db: Session = Depends(get_db)` in-process and trigger `ws_manager.broadcast_to_trip(...)` **strictly after** the domain transaction commits.
  - **Phase 2 Implemented on `panch-api` (`backend/app/websocket_manager.py`):**
    - `verify_websocket_token` removes the hardcoded `"sk_test_default"` fallback; verifies HS256 only when `CLERK_SECRET_KEY` is explicitly configured and RS256 JWKS when `CLERK_JWKS_URL` is configured.
    - `authenticate_and_connect` closes with `4401` on missing/malformed/expired/invalid tokens, `4403` on forged `path_user_id != sub` or non-membership/pending membership, and delivers canonical camelCase `resyncSnapshot` (`tripId`, `userId`, `snapshot` with Decimal-string `costDelta`).
    - `broadcast_event` and `broadcast_ai_plan` emit canonical camelCase envelopes (`voteCast`, `proposalCreated`, `slotStatusChanged`, and dual `aiRecommendationReady` + `aiPlanGenerated`), isolate broadcasts by `tripId`, and remove failed clients on send errors.
- **CONFIRMED (`origin/niki-ui` Frontend WS Mismatch):**
  - `origin/niki-ui:frontend/src/lib/websocket.ts` and `TripContext.tsx` currently connect to `${WS_BASE}/ws/trips/${trpId}/${usrId}` **without `?token=...`** and handle `voteCast`, `proposalCreated`, `branchConfirmed`, `slotStatusChanged`, `aiPlanGenerated` (without `resyncSnapshot` or `aiRecommendationReady`). Frontend `?token=` alignment is required in Phase 6.

---

## 9. Ownership Matrix

| Area | Owner | Notes |
| --- | --- | --- |
| `backend/app/routers/*` | **Panchami** | Thin HTTP/WS transport only; note `origin/niki-ui` also edited `consensus.py`, `trips.py`, `auth.py` on its branch. |
| `backend/app/schemas/*` | **Panchami** | Pydantic v2 `CamelModel` wire schemas; coordinate `origin/niki-ui` additions (`trip.py`, `user.py`). |
| `backend/app/dependencies.py`, `errors.py`, `websocket_manager.py`, `backend/tests/*` | **Panchami** | DI seams, RFC 7807 helpers, WS manager, Level 1 tests. |
| `ai/DeepFace/*` | **Panchami** | Isolated Port 8001 microservice & Level 2/3 tests. |
| `backend/app/main.py`, `database.py`, `models/*`, `alembic/*`, `services/*`, `core/security.py` | **Sharvani** | Do not modify without explicit coordination. |
| `frontend/*` | **Nikitha** | Do not modify. |

---

## 10. Integration Sequence

1. **Resolve open service contracts with Sharvani:** `submit_proposal` return shape, `POST /api/votes` response shape (`VoteResponse` vs summary), and security module path (`core/security.py` vs `services/security.py`).
2. **Complete remaining Phase 1C transport wiring on `panch-api`:** Wire `POST /api/proposals`, `POST /api/votes`, and `POST /api/auth/webhook` to DI seams + `RFC7807ValidationRoute`, verified with Level 1 `TestClient` tests.
3. **Phase 2 (WebSocket hardening & resync):** Harden `websocket_manager.py` and verify `resyncSnapshot` / event broadcasts in Level 1.
4. **Coordinate branch reconciliation:** Align `panch-api`, `origin/niki-ui`, and `origin/sharvani-backend` before Phase 6 end-to-end integration.

---

## 11. Risks & Acceptance Criteria

### Key Risks
1. **Merge conflict risk with `origin/niki-ui`:** `origin/niki-ui` has `+756` lines in `consensus.py`, `+492` in `trips.py`, and `+174` in `auth.py` not yet on `main` or `panch-api`.
2. **Missing domain service implementations:** None of `trip_service`, `voting_service`, `consensus_service`, or `security` exist yet on `panch-api` or `origin/sharvani-backend`.
3. **Insecure webhook fallback:** `auth.py` currently accepts unverified webhook JSON when Svix headers/secret are absent.
4. **Environment & schema prerequisites:** `SlotConsensus.closes_at` migration is pending; `svix`, `alembic`, and `pydantic_settings` are missing in Python 3.12; Windows sandbox blocks `TestClient` loopback `socketpair` (tests must run outside the sandbox).

### Acceptance Criteria (Level 1 Readiness)
- All Panchami-owned schemas enforce camelCase wire serialization, Decimal-string money, `LEGAL_ENTITY_TYPES`, and binary `yes`/`no` voting with trimmed non-empty `no` comments.
- `CheckTimerRequest` rejects `advance_minutes` and `check_timer` handles `closes_at=None` safely.
- Routers delegate strictly to DI service seams (`Fake*Service` in Level 1 tests) with zero DB, LLM, or worker dependencies and return §12 RFC 7807 error payloads.
- All commits stay on `panch-api` with zero edits to teammate-owned files.

---

## 12. Phase 2.1 Integration Decision Register

### `IDR-001` — Canonical Trip Membership Status Rule (`"active"` and `"accepted"`)
- **Date:** 2026-12-06
- **Status:** Implemented
- **Problem & Evidence:** `backend/app/models/provided.py:L84` defaults `TripMember.status` to `"active"`, and `backend/app/routers/trips.py:L74, L284, L425, L535, L676, L900` inserts `TripMember(status="active")`, while `docs/PANCHAMI.md` and `origin/niki-ui:consensus.py:L124` reference `"accepted"` / `in_(["active", "accepted"])`. Checking only `"accepted"` would lock out legitimate trip members created via `trips.py`.
- **Chosen Approach:** Define `ACTIVE_MEMBER_STATUSES = ("active", "accepted")` in `backend/app/dependencies.py` and share it across `verify_trip_member` (HTTP) and `ConnectionManager.is_user_authorized` (WebSocket).
- **Alternatives Considered:** (1) Check only `"accepted"` (breaks `trips.py` members); (2) Allow any `TripMember` row regardless of status (security flaw: would authorize `"pending"` or `"rejected"` members).
- **Reason:** Aligns HTTP and WebSocket authorization with Sharvani's model default and `trips.py` while strictly rejecting `"pending"`, `"rejected"`, `"removed"`, and non-members.
- **Panchami-Owned Files Affected:** `backend/app/dependencies.py`, `backend/app/websocket_manager.py`, `backend/tests/test_authorization_phase1d2.py`, `backend/tests/test_websocket_phase2.py`.
- **Integration Consequences:** Members created by `trips.py` (`status="active"`) and fixtures using `"accepted"` both authenticate uniformly across HTTP and WebSocket.
- **Remaining Dependencies / Risks:** None on `panch-api`; Sharvani's future `trip_service.py` should use the same `("active", "accepted")` or standardize on one canonical value.

### `IDR-002` — WebSocket Event Payload Compatibility (`consensus.py` → `TripContext.tsx`)
- **Date:** 2026-12-06
- **Status:** Implemented
- **Problem & Evidence:** `consensus.py` previously called `ws_manager.broadcast_to_trip` with snake_case keys (`trip_id`, `itm_id`, `proposal_id`, `slot_status: "confirmed"`), whereas `origin/niki-ui:frontend/src/context/TripContext.tsx` reads camelCase (`event.prpId`, `event.usrId`, `event.value`, `event.comment`, `event.slotStatus`, `event.itmId`, `event.proposal.itnId`).
- **Chosen Approach:** Convert all 9 `consensus.py` broadcasts to `ws_manager.broadcast_event(...)` / `ws_manager.broadcast_ai_plan(...)` emitting camelCase envelopes (`tripId`, `itmId`, `prpId`, `usrId`, `slotStatus` uppercase, `costDelta` Decimal string) strictly after `db.commit()`.
- **Alternatives Considered:** Leaving snake_case broadcasts in `consensus.py` (breaks live UI updates in `TripContext.tsx`).
- **Reason:** Satisfies `docs/PANCHAMI.md` §4.2/§4.4 and `TripContext.tsx` consumers without inventing unverified fields or touching `frontend/`.
- **Panchami-Owned Files Affected:** `backend/app/routers/consensus.py`, `backend/tests/test_websocket_phase2.py`.
- **Integration Consequences:** Frontend `TripContext.tsx` receives matching camelCase event fields when connected.
- **Remaining Dependencies / Risks:** `branchConfirmed` is not yet produced because `/api/branches/*` is Phase 5 scope (if/when implemented by Sharvani or Panchami, it must emit `ws_manager.broadcast_event(..., "branchConfirmed", ...)`).

### `IDR-003` — WebSocket Event Naming & AI Dual-Alias Policy
- **Date:** 2026-12-06
- **Status:** Implemented
- **Problem & Evidence:** `consensus.py` emitted only `aiRecommendationReady`, whereas `origin/niki-ui:TripContext.tsx:L121` only handles `aiPlanGenerated`.
- **Chosen Approach:** `ws_manager.broadcast_ai_plan` emits both `aiRecommendationReady` and `aiPlanGenerated` with identical camelCase payloads per `docs/PANCHAMI.md` §0.1.
- **Alternatives Considered:** Emitting only one event name (breaks either `docs/PANCHAMI.md` consumers or `TripContext.tsx`).
- **Reason:** Zero-risk dual-alias compatibility until frontend and backend converge.
- **Panchami-Owned Files Affected:** `backend/app/websocket_manager.py`, `backend/app/routers/consensus.py`.
- **Integration Consequences:** Both event consumers are satisfied.
- **Remaining Dependencies / Risks:** None.

### `IDR-004` — Resync Snapshot Compatibility (`resyncSnapshot`)
- **Date:** 2026-12-06
- **Status:** Implemented (Frontend Consumer Pending)
- **Problem & Evidence:** `TripContext.tsx` on `origin/niki-ui` does not currently handle `resyncSnapshot`, instead re-fetching `GET /api/trips/{trpId}` on reconnect (`TripContext.tsx:L166–172`).
- **Chosen Approach:** `ConnectionManager.authenticate_and_connect` immediately delivers canonical camelCase `resyncSnapshot` (`type`, `tripId`, `userId`, `snapshot` with Decimal-string `costDelta` and zero ORM objects/secrets/embeddings).
- **Alternatives Considered:** Omitting `resyncSnapshot` (violates `docs/PANCHAMI.md` §7 and §13 Phase 2).
- **Reason:** Preserves authoritative backend resync contract; frontend can adopt `resyncSnapshot` in Phase 6 without backend changes.
- **Panchami-Owned Files Affected:** `backend/app/websocket_manager.py`, `backend/tests/test_websocket_phase2.py`.
- **Integration Consequences:** Safe no-op (`default: break`) in `TripContext.tsx` until Nikitha wires `case 'resyncSnapshot':`.
- **Remaining Dependencies / Risks:** Frontend `resyncSnapshot` handler is a Nikitha-owned Phase 6 task.

### `IDR-005` — WebSocket Token Authentication vs. Frontend URL Construction
- **Date:** 2026-12-06
- **Status:** Implemented (Frontend Token Query Pending)
- **Problem & Evidence:** `origin/niki-ui:frontend/src/lib/websocket.ts:L21` and `TripContext.tsx:L148` connect to `${WS_BASE}/ws/trips/${trpId}/${usrId}` without `?token=...`, while `clerk_auth.py` has an insecure `"usr_demo_owner"` fallback.
- **Chosen Approach:** `verify_websocket_token` enforces real HS256 (only when `CLERK_SECRET_KEY` is configured) or RS256 JWKS (`CLERK_JWKS_URL`) verification, rejecting missing/invalid/expired tokens with `4401` and unauthorized/forged connections with `4403` before `accept()`.
- **Alternatives Considered:** Allowing unauthenticated WebSocket connections or copying `clerk_auth.py`'s demo fallback (unacceptable security regression).
- **Reason:** Preserves strict WebSocket authentication per `docs/PANCHAMI.md` §7.
- **Panchami-Owned Files Affected:** `backend/app/websocket_manager.py`, `backend/tests/test_websocket_phase2.py`.
- **Integration Consequences:** `origin/niki-ui` WebSocket connections will receive `4401` until Nikitha appends `?token=${token}` in Phase 6.
- **Remaining Dependencies / Risks:** Live Clerk RS256 JWKS verification remains pending runtime verification with real Clerk credentials.

---

## 13. Phase 3 Integration Decision Register

### `IDR-006` — Class-Based Domain Service DI Providers (`dependencies.py`)
- **Date:** 2026-12-07
- **Status:** Implemented
- **Problem & Evidence:** `origin/sharvani-backend` (`3b869f2`) exposes class-based services (`TripDomainService`, `ProposalDomainService`, `VotingDomainService`, `ConsensusDomainService`, `PhotoPersistenceService`, `SecurityService` in `backend/app/services/security_service.py`), whereas `dependencies.py` previously imported modules and looked up `backend.app.services.security`.
- **Chosen Approach:** Added `_load_domain_service_instance(module_name, class_name, service_label)` in `backend/app/dependencies.py`, updated `get_consensus_service`, `get_voting_service`, `get_trip_service`, and `get_security_service` (`security_service.SecurityService`), and added `get_proposal_service` and `get_photo_service`.
- **Alternatives Considered:** Importing `backend.app.services.*` at module top level (breaks Level 1 isolation when Sharvani's services are not yet merged onto `panch-api`).
- **Reason:** Preserves Level 1 zero-dependency testability (deliberate `503` when absent, `dependency_overrides` with fakes) while matching Sharvani's exact class constructors when integrated.
- **Panchami-Owned Files Affected:** `backend/app/dependencies.py`, `backend/tests/test_routers_phase1c.py`, `docs/INTEGRATION_DECISIONS.md` (§4 revised security path note: `backend/app/services/security_service.py`).
- **Remaining Dependencies / Risks:** None on `panch-api`. Sharvani's and Nikitha's branches remain read-only references during independent implementation, with no early merge or copying of entire teammate-owned files; Panchami's implementation continues independently on `panch-api`. Full runtime integration and combined application testing happen ONLY at the agreed FINAL integration checkpoint, where Sharvani's actual `backend/app/services/` implementations and required migrations must be assembled before combined runtime testing.

### `IDR-007` — Domain Exception to RFC 7807 Mapping Without Eager Service Imports (`errors.py`)
- **Date:** 2026-12-07
- **Status:** Implemented
- **Problem & Evidence:** Sharvani's `contracts.py` defines `DomainError` subclasses (`EntityNotFoundError`, `UnauthorizedDomainActionError`, `MandatoryCommentMissingError`, `MalformedPayloadError`, `VersionConflictError`, `InvalidStateTransitionError`, `IneligibleCandidateError`, `ProposalScopeMismatchError`, `ConcurrentReconciliationError`, `StaleSnapshotError`, `LeaseExpiredError`, `EarlyBranchingUnavailableError`), which are not yet present on `panch-api`.
- **Chosen Approach:** Added `domain_error_to_problem_response` in `backend/app/errors.py` and wired it into `RFC7807ValidationRoute`, matching exception class names across MRO (`404`, `403`, `400`, `409`) without eagerly importing `backend.app.services.contracts`.
- **Alternatives Considered:** Catching `DomainError` in every endpoint with hardcoded imports (couples transport to unmerged files).
- **Reason:** Ensures every domain error produces compliant RFC 7807 `application/problem+json` responses while keeping `panch-api` self-contained.
- **Panchami-Owned Files Affected:** `backend/app/errors.py`, `backend/tests/fakes.py`, `backend/tests/test_phase3_consensus_countdown.py`.

### `IDR-008` — Proposal, Voting (`AC-VOT-02`), and Mode NA Timer Routing (`consensus.py`)
- **Date:** 2026-12-07
- **Status:** Implemented
- **Problem & Evidence:** `consensus.py` previously contained inline SQLAlchemy writes for `/api/proposals`, `/api/votes`, and `/api/proposals/check-timer`, and `ConsensusDomainService.check_and_advance_slot_timer` takes `item_id` (slot ID) while `CheckTimerRequest` accepts `prpId`, reading `SlotConsensus.closes_at` added in Sharvani's Alembic migration `e9c8b7a6f5e4_add_consensus_lease_and_timing.py`.
- **Chosen Approach:** Wired `POST /api/proposals` (`ProposalCreate` -> `ProposalDomainService.create_slot_proposal`), `POST /api/votes` (`VoteCreate` -> `VotingDomainService.cast_vote` + `get_slot_votes_summary`, enforcing `AC-VOT-02` single active YES retraction), and `POST /api/proposals/check-timer` (`CheckTimerRequest` -> resolves `proposal.target_item_id` -> `ConsensusDomainService.check_and_advance_slot_timer`). All canonical camelCase WS broadcasts occur strictly after service calls succeed.
- **Alternatives Considered:** Keeping inline DB mutations in `consensus.py` (would bypass Sharvani's transaction/rollback, `AC-VOT-02` retraction, and Mode NA round-cap logic).
- **Reason:** Satisfies `docs/PANCHAMI.md` §13 Phase 3 and aligns with Sharvani's authoritative service contracts.
- **Panchami-Owned Files Affected:** `backend/app/routers/consensus.py`, `backend/tests/fakes.py`, `backend/tests/test_phase3_consensus_countdown.py`.
- **Remaining Dependencies / Risks:** Sharvani's and Nikitha's branches remain read-only references during independent implementation (no early merge or copying of entire teammate-owned files), while Panchami's implementation continues independently on `panch-api`. Full runtime integration and combined application testing against Sharvani's actual service implementations and Alembic migration `e9c8b7a6f5e4` (`SlotConsensus.closes_at`) happen ONLY at the agreed FINAL integration checkpoint, after assembling the actual services and required migrations.

### `IDR-009` — Batch Vote Validation Error Handling (`consensus.py`, `errors.py`)
- **Date:** 2026-12-07
- **Status:** Implemented
- **Problem & Evidence:** `cast_votes_batch` manually constructs `VoteCreate` inside the route handler; an invalid `value` or blank `no` comment raised `pydantic.ValidationError` (bypassing FastAPI's `RequestValidationError` handler) and could cause HTTP `500`.
- **Chosen Approach:** Added `pydantic_validation_error_to_problem_response(request, exc, default_status=400)` in `backend/app/errors.py` and caught `ValidationError` in `cast_votes_batch` before delegating to `cast_vote`.
- **Panchami-Owned Files Affected:** `backend/app/errors.py`, `backend/app/routers/consensus.py`, `backend/tests/test_phase3_consensus_countdown.py`.

### `IDR-010` — Voting Membership (`active`, Non-Viewer) vs. Read/WS Membership (`IDR-001`)
- **Date:** 2026-12-07
- **Status:** Implemented
- **Problem & Evidence:** `verify_trip_member` (`IDR-001`) accepts `ACTIVE_MEMBER_STATUSES = ("active", "accepted")` and `trip.owner_user_id` for HTTP read/WS access, whereas Sharvani's `VotingDomainService.cast_vote` strictly requires `TripMember.status == "active"` and `TripMember.role != "viewer"`.
- **Chosen Approach:** Kept `verify_trip_member` as the transport pre-check while never bypassing `VotingDomainService`'s stricter `active` + non-`viewer` enforcement (`UnauthorizedDomainActionError` -> RFC 7807 `403`), and documented this distinction on `cast_vote`.
- **Panchami-Owned Files Affected:** `backend/app/routers/consensus.py`, `backend/tests/fakes.py`, `backend/tests/test_phase3_consensus_countdown.py`.

### `IDR-011` — Actual Voting Retraction Flags & Closed Window Contract (`AC-VOT-02`)
- **Date:** 2026-12-07
- **Status:** Implemented
- **Problem & Evidence:** `origin/sharvani-backend:voting_service.py` sets both `retracted_prior_yes` and `retracted_competing_yes` to `True` only when a prior `yes` on a *competing* proposal in the same slot/cycle is deleted (same-proposal re-voting updates in place with both flags `False`), and raises `InvalidStateTransitionError` (`ERR_WINDOW_CLOSED` -> `409` RFC 7807) when `now >= slot_con.closes_at`.
- **Chosen Approach:** Aligned `FakeVotingService` to match these exact flags, viewer/active-member guards, and `closed_slots` error behavior. Noted explicitly that fakes do not model DB row locks (`SELECT ... FOR UPDATE`), `itinerary.is_active`, or `consensus_cycle` checks.
- **Panchami-Owned Files Affected:** `backend/tests/fakes.py`, `backend/tests/test_phase3_consensus_countdown.py`.

### `IDR-012` — Timer Response Contract Alignment (`ConsensusDomainService.check_and_advance_slot_timer`)
- **Date:** 2026-12-07
- **Status:** Implemented
- **Problem & Evidence:** `origin/sharvani-backend:consensus_service.py` returns `WINDOW_ACTIVE`, `WINDOW_CLOSED_ADVISORY`, `AUTO_CONFIRMED`, `RECONCILIATION_REQUIRED`, `ROUND_CAP_BRANCHED`, `NO_OPEN_PROPOSAL`, and terminal `CONFIRMED` / `BRANCHED`, and does **not** return `remaining_seconds`.
- **Chosen Approach:** Removed `remaining_seconds` from `consensus.py`'s `check_timer` response and `FakeConsensusService`, handled terminal `CONFIRMED`/`BRANCHED` idempotently without duplicate WebSocket broadcasts, and kept broadcasts strictly post-service-commit.
- **Panchami-Owned Files Affected:** `backend/app/routers/consensus.py`, `backend/tests/fakes.py`, `backend/tests/test_phase3_consensus_countdown.py`.

---

## 14. Phase 4 Integration Decision Register

### `IDR-013` — Resilient DeepFace Multipart Adapter (`face_recognition_adapter.py`)
- **Date:** 2026-12-07
- **Status:** Implemented (Contract-verified with fakes/MockTransport; live worker runtime verification pending final integration checkpoint)
- **Problem & Evidence:** `photos.py` previously sent a JSON `photo_url` to `/api/face/match-trip-photo` with inline `httpx` calls, silently degrading to `"completed"` on failure. `docs/PANCHAMI.md` §9.10 requires streaming multipart binary bytes + trip-scoped `candidate_embeddings` to `POST /api/face/match-photo` on port 8001.
- **Chosen Approach:** Created `FaceRecognitionAdapter` (`backend/app/adapters/face_recognition_adapter.py`) and `get_face_recognition_adapter` (`backend/app/dependencies.py`), returning `DeepFaceMatchResult` and capturing `TimeoutException` (`ERR_WORKER_TIMEOUT` / 504), `RequestError` (`ERR_WORKER_UNAVAILABLE` / 503), and non-200 / bad JSON responses without leaking raw embeddings. Uses `httpx` `0.28.1`'s native `MultipartStream.__aiter__` with an open file handle (`with open(file_path, "rb") as stream:`), reading in `65536`-byte (64 KB) chunks (`FileField.CHUNK_SIZE`) without constructing a full-file `bytes` object in RAM and closing the file handle on success, error, and cancellation. (Note: `httpx.FileField.render_data` invokes `.read(65536)` synchronously per 64 KB chunk.)
- **Alternatives Considered:** Calling `httpx.AsyncClient` inline inside `photos.py` (untestable without monkeypatching `httpx` globally and mixes transport with HTTP client logic).
- **Reason:** Clean DI seam matching `docs/PANCHAMI.md` §3.1 and §9.10.
- **Panchami-Owned Files Affected:** `backend/app/adapters/__init__.py`, `backend/app/adapters/face_recognition_adapter.py`, `backend/app/dependencies.py`, `backend/app/routers/photos.py`.
- **Integration Consequences / Risks:** Full end-to-end runtime integration with live DeepFace + Neon DB happens at the FINAL integration checkpoint (not via early merge).

### `IDR-014` — Streaming Multipart Validation, Size Limits & Failure Cleanup (`photos.py`)
- **Date:** 2026-12-07
- **Status:** Implemented
- **Problem & Evidence:** `photos.py` previously called `await upload_file.read()` unbounded into memory, wrote empty `b""` placeholders when no file was sent, and left orphan files on disk if DB persistence failed.
- **Chosen Approach:** Added `_validate_and_stream_upload` streaming 64 KB chunks to disk (`UPLOAD_DIR/{photo_id}{ext}`), enforcing `ALLOWED_IMAGE_EXTENSIONS` (`.jpg`, `.jpeg`, `.png`, `.webp`), `ALLOWED_IMAGE_CONTENT_TYPES`, `MAX_PHOTO_UPLOAD_BYTES` (`413` on overflow), `os.path.commonpath` traversal safety, and `_safe_cleanup_file` on any validation or `PhotoPersistenceService` failure.
- **Alternatives Considered:** Buffering entire uploads in RAM via `await upload_file.read()` (DoS risk on large uploads).
- **Reason:** Prevents OOM, path traversal, and orphaned upload artifacts.
- **Panchami-Owned Files Affected:** `backend/app/routers/photos.py`, `backend/tests/test_phase4_photos_deepface.py`.

### `IDR-015` — `PhotoPersistenceService` Orchestration, Status Mapping & Membership Distinction (`photos.py`)
- **Date:** 2026-12-07
- **Status:** Implemented (Contract-verified with `FakePhotoService`; live DB + migration runtime testing pending FINAL integration checkpoint)
- **Problem & Evidence:** `origin/sharvani-backend:photo_service.py` requires `save_uploaded_photo_record(..., initial_status="pending")`, `get_candidate_member_embeddings(db, trip_id, requesting_user_id=...)` (checking `TripMember.status == "active"`), and `save_photo_tags_records(db, photo_id, face_matches, final_status="processed"|"failed")` (which commits internally and rejects missing/boolean/out-of-range confidences). Also, `docs/INTEGRATION_CONTRACT.md:L714` notes `DeepFace timeout -> 504`, whereas `docs/PANCHAMI.md` §9.10.9 specifies persisting `final_status="failed"` and returning `"processingStatus": "failed"` without emitting uncatalogued WebSocket events.
- **Chosen Approach:** Wired `POST /api/photos` to `PhotoPersistenceService` via `Depends(get_photo_service)`, kept `verify_trip_member` as transport pre-check while never bypassing `PhotoPersistenceService`'s `status == "active"` enforcement, implemented `normalize_photo_tag_record` for both `PhotoPerson` ORM rows and `FakePhotoService` dicts, and mapped `'processed' -> "completed"` and `'failed' -> "failed"` cleanly in the HTTP response (zero duplicate `db.commit()` calls).
- **Alternatives Considered:** Returning HTTP 504 instead of the persisted `"failed"` payload (would discard the persisted `photoId` and `"failed"` status from UI callers).
- **Panchami-Owned Files Affected:** `backend/app/routers/photos.py`, `backend/tests/fakes.py`, `backend/tests/test_phase4_photos_deepface.py`.
- **Remaining Dependencies / Risks:** Full runtime integration with Sharvani's `PhotoPersistenceService` and `photo_face_tags` target migration happens ONLY at the agreed FINAL integration checkpoint.

### `IDR-016` — DeepFace `/api/face/match-photo` Instance-Counting Endpoint (`ai/DeepFace/`)
- **Date:** 2026-12-07
- **Status:** Implemented (Unit-tested with mocked `DeepFace.extract_faces`/`represent`; live ArcFace weights verification pending runtime environment)
- **Problem & Evidence:** `ai/DeepFace` previously only exposed `POST /api/photos` (using its own SQLite `FaceProfile` table), whereas the main backend must pass trip-scoped `candidate_embeddings` from Neon PostgreSQL and distinguish `detected_faces_count == 0` (`Scenery`) from `detected_faces_count > 0, matched_count == 0` (`unidentified_faces=True`, `GroupPhotos`).
- **Chosen Approach:** Added `match_photo_against_candidates` in `ai/DeepFace/backend/services/face/matching.py` (using `DeepFace.extract_faces(..., enforce_detection=True)` to avoid false full-image embeddings on scenery, assigning `face_index` + `box`) and `POST /api/face/match-photo` in `ai/DeepFace/backend/routers/face.py` offloaded via `asyncio.to_thread`.
- **Panchami-Owned Files Affected:** `ai/DeepFace/backend/services/face/matching.py`, `ai/DeepFace/backend/routers/face.py`, `backend/tests/test_phase4_photos_deepface.py`.

### `IDR-017` — Full Image-Content Decode Validation & DB/FS Consistency Ordering (Supersedes `IDR-014` Validation Scope)
- **Date:** 2026-12-07
- **Status:** Implemented
- **Problem & Evidence:** Extension/MIME checks alone allow spoofed or corrupted payloads renamed to `.jpg` onto disk. Furthermore, `PhotoPersistenceService.save_uploaded_photo_record` commits internally (`photo_service.py:L114`); calling `get_candidate_member_embeddings` *after* `save_uploaded_photo_record` and deleting the file on error risked DB/FS split-brain, and uncaught `save_photo_tags_records` failures could leave `Photo` rows stuck in `'pending'`.
- **Chosen Approach:**
  1. `_validate_and_stream_upload` (`photos.py`) verifies extension/MIME agreement, leading magic bytes (`JPEG`/`PNG`/`WEBP`), bounded chunk size (`413` `HTTP_413_CONTENT_TOO_LARGE`), and full pixel decode via `PIL.Image.load()` (`asyncio.to_thread`), deleting invalid/corrupt files immediately.
  2. `upload_photo` calls `get_candidate_member_embeddings` **before** `save_uploaded_photo_record`; pre-commit failures clean up the disk file.
  3. Once `save_uploaded_photo_record` commits, the disk file is **never** deleted on downstream errors. If `save_photo_tags_records(..., final_status="processed")` fails, `upload_photo` attempts `save_photo_tags_records(..., [], final_status="failed")` and returns an RFC 7807 error; if failed-status persistence also fails, it preserves the file and returns RFC 7807 `500` (`ERR_PHOTO_TAG_AND_FAILED_STATUS_PERSISTENCE` / `ERR_PHOTO_FAILED_STATUS_PERSISTENCE`) without claiming success.
- **Remaining Dependencies / Risks:** Full runtime integration across Neon PostgreSQL + live disk storage + `photo_face_tags` migration remains scheduled for the FINAL integration checkpoint (no early merge).
- **Panchami-Owned Files Affected:** `backend/app/routers/photos.py`, `backend/tests/fakes.py`, `backend/tests/test_auth_identity_phase1d.py`, `backend/tests/test_phase4_photos_deepface.py`.

### `IDR-018` — DeepFace Embedding Validation, Decompression-Bomb Protection & Chunked Adapter Reads
- **Date:** 2026-12-07
- **Status:** Implemented
- **Problem & Evidence:** Unvalidated candidate vectors (wrong dimension, `bool`, `NaN`/`Inf`, or incompatible `model_version`) could raise `ValueError` in `np.dot`, aborting matching for valid candidates. Additionally, `PIL.Image.DecompressionBombError` inherits directly from `Exception` (not `OSError`/`ValueError`), and `DecompressionBombWarning` only warns below `2 * MAX_IMAGE_PIXELS`.
- **Chosen Approach:**
  1. Added `_is_compatible_model_version` (`ArcFace*`) and `_coerce_valid_vector` (finite numeric length-matched check) in `ai/DeepFace/backend/services/face/matching.py` to skip malformed candidates safely without altering `CONFIDENCE_THRESHOLD = 0.90`.
  2. In `backend/app/routers/photos.py`, set `DEFAULT_MAX_IMAGE_PIXELS = 25_000_000` (`MAX_IMAGE_PIXELS` env), promoted `Image.DecompressionBombWarning` to error inside `_verify_decoded_image`, and caught `DecompressionBombError`/`DecompressionBombWarning` with immediate `_safe_cleanup_file` and RFC 7807 `400` (`ERR_IMAGE_DECOMPRESSION_BOMB`).
  3. In `FaceRecognitionAdapter.match_photo`, passed an open file handle (`with open(file_path, "rb")`) directly to `httpx` (`FileField.CHUNK_SIZE = 65536`) for bounded 64 KB chunked multipart transfer with guaranteed file-handle closure.
- **Panchami-Owned Files Affected:** `ai/DeepFace/backend/services/face/matching.py`, `backend/app/routers/photos.py`, `backend/app/adapters/face_recognition_adapter.py`, `backend/tests/test_phase4_photos_deepface.py`.

---

## 15. Phase 5 Integration Decision Register

### `IDR-019` — Trip Chat Hardening, Validation & Post-Commit `newChatMessage` Broadcast (`trips.py`)
- **Date:** 2026-12-07
- **Status:** Implemented (Phase 5A.1)
- **Problem & Evidence:** `GET /api/trips/{trip_id}/chat` and `POST /api/trips/{trip_id}/chat` in `backend/app/routers/trips.py` previously queried `Trip` without `verify_trip_member`, accepted blank/unbounded chat messages, and did not broadcast `newChatMessage` over WebSocket. Additionally, `origin/niki-ui` sends optional `replyTo*` / `attachment` metadata, whereas `TripChatMessage` (`backend/app/models/additive.py`) has no attachment or reply-to columns.
- **Chosen Approach:**
  1. Enforced `verify_trip_member(db, trip_id, current_user.user_id)` (`ACTIVE_MEMBER_STATUSES` / owner) on both `GET` and `POST /api/trips/{trip_id}/chat` and derived `user_id` exclusively from `current_user.user_id`.
  2. Added `ChatMessageInput.validate_content` (`backend/app/schemas/trip.py`) trimming whitespace, rejecting empty messages, and enforcing `MAX_CHAT_CONTENT_LENGTH = 2000` (`422` RFC 7807). Unsupported frontend fields (`attachment`, `replyToMessageId`, `replyToSender`, `replyToContent`) are ignored without inventing DB persistence.
  3. Broadcast `newChatMessage` via `ws_manager.broadcast_event` strictly after `db.commit()`, including both `PANCHAMI.md` (`messageId`, `tripId`, `userId`, `senderName`, `content`, `createdAt`) and `INTEGRATION_CONTRACT.md`/`niki-ui` (`msgId`, `usrId`, `displayName`, `text`, `sentAt`) fields. Post-commit WebSocket delivery failures are logged and do not roll back or fail the persisted HTTP response.
- **Panchami-Owned Files Affected:** `backend/app/schemas/trip.py`, `backend/app/routers/trips.py`, `backend/tests/test_phase5a1_chat.py`.

### `IDR-020` — Chat-to-Proposal Integration & Persisted-Vote Unanimity (`consensus.py`)
- **Date:** 2026-12-07
- **Status:** Implemented (Phase 5A.2; contract-verified with `FakeConsensusService`, live runtime testing pending FINAL integration checkpoint)
- **Problem & Evidence:** `docs/PANCHAMI.md` §9.8.C specifies `POST /api/chat/{msg_id}/propose`, while `origin/niki-ui:frontend/src/lib/api.ts:L328` calls `POST /api/messages/{msg_id}/propose` with an empty body. `origin/sharvani-backend:consensus_service.py` implements `ConsensusDomainService.process_chat_unanimous_override(db, item_id, proposed_item_data, agreeing_user_ids, expected_version, actor_user_id)`, which requires persisted `YES` votes from all active non-viewer electorate members on a single proposal and fails closed if `agreeing_user_ids` claims unverified unanimity.
- **Chosen Approach:**
  1. Mounted both `POST /api/chat/{msg_id}/propose` and `POST /api/messages/{msg_id}/propose` in `backend/app/routers/consensus.py` via `_propose_from_chat_message`, enforcing `verify_trip_member` before accessing proposal/itinerary records.
  2. When `TripChatMessage.proposal_ref_id` is present, resolved the referenced `Proposal`, verified trip scope, rejected conflicting caller `itemId`, and passed `{"proposal_id": proposal.proposal_id, "title": proposal.title}` + `expected_version`.
  3. When `proposal_ref_id` is absent, rejected empty-body / missing-`itemId` calls with RFC 7807 `400` (`ERR_CHAT_PROPOSE_TARGET_REQUIRED`) instead of guessing a slot.
  4. Always passed `agreeing_user_ids=None` so unanimity is evaluated strictly from persisted `Vote` rows, never from chat text or client-supplied arrays.
  5. Broadcast `slotStatusChanged` on `CONFIRMED` and `proposalCreated` on `QUEUED_AS_PROPOSAL` strictly post-service-completion, and suppressed duplicate broadcasts on `ALREADY_CONFIRMED`.
- **Panchami-Owned Files Affected:** `backend/app/schemas/proposal.py`, `backend/app/routers/consensus.py`, `backend/tests/fakes.py`, `backend/tests/test_phase5a2_chat_propose.py`.

### `IDR-021` — Branch Listing, Confirmation & Modification Transport Implementation (`consensus.py`)
- **Date:** 2026-12-07
- **Status:** Implemented (Phase 5B; awaiting FINAL integration checkpoint for PostgreSQL `FOR UPDATE` and AI sub-group revision wiring)
- **Problem & Evidence:** `docs/PANCHAMI.md` §9.7 references `sharvani_consensus_service.confirm_branch_member`, and `origin/niki-ui` calls `GET /api/items/{itmId}/branches`, `POST /api/branches/{brcId}/confirm`, and `POST /api/branches/{brcId}/modify` (`{ comment }`). However, `origin/sharvani-backend:consensus_service.py` does not implement `confirm_branch_member` or a branch modification service, and `Branch` has no modification-comment column.
- **Chosen Approach:**
  1. Mounted both `GET /api/branches/{itm_id}` and `GET /api/items/{itm_id}/branches` in `backend/app/routers/consensus.py`, enforcing `verify_trip_member` and serializing `Branch` / `BranchMember` into the exact `niki-ui` contract (`frontend/src/types/branch.ts`) with deterministic ordering.
  2. Implemented `POST /api/branches/{brc_id}/confirm` directly against `Branch`, `BranchMember`, and `SlotConsensus` using `with_for_update()` row locks, idempotent member confirmation, branch finalization (`FINALIZED`) when all branch members confirm, and slot confirmation (`CONFIRMED`) when all top-level (`parent_branch_id IS NULL`) branches finalize, broadcasting `branchConfirmed` and `slotStatusChanged` strictly post-commit. (Note: SQLite unit tests do not enforce `FOR UPDATE` row locks; PostgreSQL enforces them at runtime.)
  3. Implemented `POST /api/branches/{brc_id}/modify` (`BranchModifyRequest` rejecting blank/oversized comments), recording an explicit `RevisionHistory` entry (`snapshot_type="BRANCH_MODIFICATION_NOTE"`) for non-finalized branches without inventing `Branch` columns or AI sub-group regeneration.
- **Panchami-Owned Files Affected:** `backend/app/schemas/proposal.py`, `backend/app/routers/consensus.py`, `backend/tests/test_phase5b_branches.py`.

---

### `IDR-022` — Solo Group & Tour Guide Matching Hardening (`matching.py`, `ai/matching/`)
- **Date:** 2026-12-07
- **Status:** Adopted
- **Problem & Evidence:** `origin/sharvani-backend` does not define `matching_service.py`; solo group and guide matching live in Panchami-owned `backend/app/routers/matching.py` and `backend/app/ai/matching/`. Previously, `match_groups` excluded `"pending"`/`"rejected"` `TripMember` rows, aggregated inactive members' preferences, and lacked deterministic tie-breaking, while `match_guides` silently fell back to `db.query(City).first()` and `db.query(TourGuide).limit(10).all()` when a city or active city guides were absent and accepted negative `maxBudget` values.
- **Chosen Approach:**
  1. Hardened `POST /api/solo-matching/groups` to exclude only `Trip.owner_user_id == current_user.user_id` and `TripMember.status.in_(ACTIVE_MEMBER_STATUSES)`, aggregate preferences and distinct `memberCount` exclusively from active members (`ACTIVE_MEMBER_STATUSES`), and sort deterministically by `(-compatibilityScore, startDate, trpId)` with `0..100` clamped deterministic scores.
  2. Hardened `POST /api/solo-matching/guides` (`GuideMatchInput`) to reject blank `city` and negative/non-finite `maxBudget` via RFC 7807 `422`, treat `maxBudget=None` as unbounded and `maxBudget="0.00"` as `day_rate <= 0.00` for `withinBudget` scoring, remove all wrong-city and inactive-guide fallbacks (returning `[]` cleanly), format `dayRate`/`halfDayRate` to 2-decimal strings, and sort deterministically by `(-compatibilityScore, gidId)`.
  3. Preserved deterministic rule-based scoring without LLM calls; if Sharvani adds `matching_service.py` in final integration, `matching.py` can delegate directly while keeping these contract invariants.
- **Panchami-Owned Files Affected:** `backend/app/schemas/matching.py`, `backend/app/ai/matching/group_compatibility_scorer.py`, `backend/app/ai/matching/guide_compatibility_scorer.py`, `backend/app/routers/matching.py`, `backend/tests/test_phase5c_matching.py`.

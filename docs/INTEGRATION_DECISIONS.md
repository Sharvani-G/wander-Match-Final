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
  - WebSocket connection hardening (`?token=...`, `4401`/`4403` close codes, camelCase `resyncSnapshot`, dual `aiRecommendationReady` + `aiPlanGenerated` broadcast) is owned by Panchami in `backend/app/websocket_manager.py` (Phase 2).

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

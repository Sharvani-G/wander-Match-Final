# Panchami Integration Handoff — `panch-api` (Phases 1–5)

**Repository:** `WanderMatchFinal`  
**Branch:** `panch-api`  
**HEAD:** `28a9bb15925a7779e323db2fa84b94d82dc5a1cf` (`ahead 8` of `origin/panch-api`)  
**Author / Track:** Panchami (HTTP/WS Transport, Wire Schemas, DeepFace Integration, Deterministic Matching)  
**Date:** 2026-12-07

---

## 1. Executive Summary

Panchami's implementation Phases 1–5 are **complete** on `panch-api` across eight atomic commits ahead of `origin/panch-api`. This track delivers:

- Strict camelCase Pydantic v2 wire schemas, RFC 7807 `application/problem+json` error mapping, and `current_user.user_id` authentication/membership hardening across all transport routers (Phase 1).
- Hardened WebSocket trip room broadcasting, token authentication (`4401`/`4403` close codes), and `resyncSnapshot` state recovery (Phase 2).
- Voting (`AC-VOT-02` competing YES retraction), Mode A / Mode NA consensus orchestration, and slot countdown timer endpoints (Phase 3).
- Streaming multipart photo upload, full image decode validation, `PhotoPersistenceService` orchestration, and DeepFace `/api/face/match-photo` worker integration (Phase 4).
- Trip chat hardening & post-commit `newChatMessage` broadcasting (Phase 5A.1), chat-to-proposal integration with persisted-vote unanimity (Phase 5A.2), branch listing/confirmation/modification (Phase 5B), and solo group/guide matching hardening (Phase 5C).

**Important Boundary Distinction:** All local unit/transport/contract tests pass (`136 passed` on `panch-api` using SQLite in-memory DBs and isolated service/worker fakes). **Combined cross-branch integration, live PostgreSQL concurrency verification, live DeepFace runtime execution, and end-to-end (E2E) testing remain pending** and are owned by the team lead during final integration.

---

## 2. Commit History (`origin/panch-api..HEAD`)

All eight commits on `panch-api` belong exclusively to Panchami's Phases 1–5 work and do not modify `backend/app/main.py`, `backend/app/models/`, `backend/app/services/`, `backend/alembic/`, or `frontend/`.

| # | Short | Full Hash | Message | Functional Summary & Key Files / Tests |
| :--- | :--- | :--- | :--- | :--- |
| 1 | `e4f79c1` | `e4f79c178cca63bd22e545e1e777c06ece4717ee` | `complete phase 1` | Wire schemas (`schemas/`), `RFC7807ValidationRoute` (`errors.py`), `verify_trip_member` (`dependencies.py`), caller identity derivation across routers; tests: `test_schemas_phase1b.py`, `test_routers_phase1c.py`, `test_auth_identity_phase1d.py`, `test_authorization_phase1d2.py`, `test_transport_contracts_phase1e.py`, `test_schemas_and_fakes.py`. |
| 2 | `b97f01f` | `b97f01f3ea00e46e0e5581821ed1848d2b2fd6a2` | `complete phase 2 websocket integration` | WS JWT auth, room isolation, `resyncSnapshot`, camelCase event payloads, post-commit broadcast pattern (`websocket_manager.py`, `consensus.py`); tests: `test_websocket_phase2.py`. |
| 3 | `9e33b50` | `9e33b5036c4774d7dfc1b625e599ad489b494169` | `complete phase 3 voting and countdown integration` | Class-based DI (`dependencies.py`), domain-exception RFC 7807 mapping (`errors.py`), `AC-VOT-02` retraction, Mode A/NA + timer routes (`consensus.py`); tests: `test_phase3_consensus_countdown.py`. |
| 4 | `cc2bd84` | `cc2bd8435739154a8e101ac176f7188df31d00ba` | `complete phase 4 photo orchestration and DeepFace integration` | Streaming multipart upload, Pillow decode + decompression-bomb protection, resilient adapter (`adapters/face_recognition_adapter.py`), `photos.py`, DeepFace `/api/face/match-photo` (`ai/DeepFace/`); tests: `test_phase4_photos_deepface.py`. |
| 5 | `ec176e1` | `ec176e101d649809c6f83a1420c55cf7c5f350d9` | `complete phase 5a1 chat hardening and websocket broadcast` | `ChatMessageInput` (`schemas/trip.py`), trip membership enforcement, UTC timestamps, post-commit `newChatMessage` WS broadcast (`routers/trips.py`); tests: `test_phase5a1_chat.py`. |
| 6 | `f3e2021` | `f3e20214a2520c98763cfc0f8118a1763acf5efb` | `complete phase 5a2 chat to proposal integration` | `POST /api/chat/{msg_id}/propose` & `/api/messages/{msg_id}/propose`, persisted-vote unanimity, `ConsensusNotReachedError` -> `409` (`errors.py`, `consensus.py`, `schemas/proposal.py`); tests: `test_phase5a2_chat_propose.py`. |
| 7 | `f5401c7` | `f5401c7c6763d570c458f61606fb169efc2fa24f` | `complete phase 5b branch operations` | `GET /api/branches/{itm_id}` & `/api/items/{itm_id}/branches`, `POST /api/branches/{brc_id}/confirm` (`with_for_update`), `POST /api/branches/{brc_id}/modify` (`RevisionHistory` note) (`consensus.py`, `schemas/proposal.py`); tests: `test_phase5b_branches.py`. |
| 8 | `28a9bb1` | `28a9bb15925a7779e323db2fa84b94d82dc5a1cf` | `complete phase 5c solo and guide matching` | Active-only group matching, deterministic tie-breaking, null-date guard, non-empty city / non-negative `maxBudget` validation, no wrong-city/inactive fallbacks (`routers/matching.py`, `schemas/matching.py`, `ai/matching/`); tests: `test_phase5c_matching.py`. |

---

## 3. Implementation Summary (Phases 1–5)

- **Transport & Schema Validation (`backend/app/schemas/`, `backend/app/errors.py`, `backend/app/dependencies.py`):** `CamelModel` enforces camelCase wire serialization; `normalize_decimal_string` validates finite 2-decimal money strings; `RFC7807ValidationRoute` and `domain_error_to_problem_response` emit RFC 7807 `application/problem+json` responses without eager service imports. `verify_trip_member` enforces `ACTIVE_MEMBER_STATUSES = ("active", "accepted")` and `verify_trip_voting_member` enforces `status == "active"` with `role != "viewer"`.
- **WebSocket Hardening & Resync (`backend/app/websocket_manager.py`, `backend/app/main.py`):** Authenticates WS connections via JWT (`4401` on invalid/missing/expired token, `4403` on non-member), sends `resyncSnapshot` on connect, isolates rooms per `trip_id`, handles dead sockets gracefully, and broadcasts strictly after `db.commit()`.
- **Voting & Countdown (`backend/app/routers/consensus.py`):** Delegates proposal creation, binary voting (`yes`/`no`, required trimmed `comment` on `no`, `AC-VOT-02` competing YES retraction), Mode A actions, itinerary reconciliation, and Mode NA timer checks (`POST /api/proposals/check-timer`) to Sharvani's DI service providers (`ConsensusDomainService`, `VotingDomainService`).
- **Photo Orchestration & DeepFace (`backend/app/routers/photos.py`, `backend/app/adapters/face_recognition_adapter.py`, `ai/DeepFace/`):** Validates multipart uploads via chunked streaming, MIME/magic checks, Pillow full-image decode, and decompression-bomb bounds; persists initial `"pending"` photo records via `PhotoPersistenceService`, forwards multipart bytes + active-member candidate vectors to DeepFace `/api/face/match-photo`, and persists/maps `"processed"` -> `"completed"` or `"failed"` cleanly.
- **Chat Hardening & Broadcast (`backend/app/routers/trips.py`, `backend/app/schemas/trip.py`):** Validates `ChatMessageInput` (non-empty trimmed `content`), enforces trip membership, persists `TripChatMessage`, and broadcasts `newChatMessage` post-commit without failing HTTP `200` if WS delivery raises.
- **Chat-to-Proposal (`backend/app/routers/consensus.py`, `backend/app/schemas/proposal.py`):** Exposes both `POST /api/chat/{msg_id}/propose` and `POST /api/messages/{msg_id}/propose`, verifies cross-trip/itinerary integrity, computes agreeing users strictly from persisted `Vote` rows among active non-viewer members, delegates to `process_chat_unanimous_override`, maps `ConsensusNotReachedError` to `409`, and broadcasts `slotStatusChanged` or `proposalCreated` post-commit.
- **Branch Operations (`backend/app/routers/consensus.py`, `backend/app/schemas/proposal.py`):** Exposes `GET /api/branches/{itm_id}` and `/api/items/{itm_id}/branches`, transactional `POST /api/branches/{brc_id}/confirm` (`with_for_update()` row locks, idempotent member confirmation, branch `FINALIZED` + top-level slot `CONFIRMED` transitions), and `POST /api/branches/{brc_id}/modify` (`RevisionHistory` `BRANCH_MODIFICATION_NOTE` persistence).
- **Solo Group & Guide Matching (`backend/app/routers/matching.py`, `backend/app/schemas/matching.py`, `backend/app/ai/matching/`):** Hardens `POST /api/solo-matching/groups` (owner + `ACTIVE_MEMBER_STATUSES` exclusion, active-only preference aggregation and distinct `memberCount`, deterministic `(-compatibilityScore, startDate, trpId)` sort) and `POST /api/solo-matching/guides` (non-empty `city`, non-negative finite `maxBudget`, no wrong-city/inactive fallbacks, deterministic `(-compatibilityScore, gidId)` sort).

---

## 4. API Integration Reference

All Panchami-modified/hardened routes require Bearer Clerk JWT (`get_current_user`) unless noted, return `application/problem+json` (RFC 7807) on validation/domain/auth errors, and are mounted with `prefix=""` in `backend/app/main.py`.

| Method & Path | Auth / Role | Request Body | Response Shape | Key Errors | Router / Service | Frontend Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `POST /api/proposals` | Trip voting member | `ProposalCreate` (`slotId`, `entityType`, `title`, `costDelta`, `currency`, `expectedVersion`, ...) | `ProposalResponse` (`prpId`, `status`, ...) | `403`, `404`, `409`, `422` | `consensus.py` -> `ConsensusDomainService` | Broadcasts `proposalCreated` post-commit |
| `GET /api/slots/{itm_id}/active-proposal` | Trip member | — | Active proposal + votes / `null` | `403`, `404` | `consensus.py` | — |
| `GET /api/slots/{itm_id}/history` | Trip member | — | Slot revision history list | `403`, `404` | `consensus.py` | — |
| `POST /api/votes` | Trip voting member | `VoteCreate` (`prpId`, `value`: `yes`\|`no`, `comment`) | `VoteResponse` + `retractedProposalIds` | `403`, `404`, `409`, `422` | `consensus.py` -> `VotingDomainService` | Broadcasts `voteCast` (+ `slotStatusChanged` if confirmed) |
| `POST /api/votes/batch` | Trip voting member | `BatchVoteRequest` (`votes[]`) | Batch vote results | `400`/`422`, `403`, `409` | `consensus.py` -> `VotingDomainService` | `400` on validation per `IDR-009` |
| `POST /api/consensus/mode-a/{invoke,accept,force-branch,extend,direct-confirm}` | Trip member / Owner (Mode A) | Mode A action DTOs | Updated slot/branch/proposal state | `403`, `404`, `409`, `422` | `consensus.py` -> `ConsensusDomainService` | Broadcasts `slotStatusChanged` post-commit |
| `POST /api/consensus/reconcile` | Trip member | `ReconcileRequest` (`tripId`, `expectedVersion`) | Reconciled itinerary result | `403`, `409`, `503` | `consensus.py` -> `ConsensusDomainService` | Returns `503` if service unavailable |
| `POST /api/proposals/check-timer` | Trip member | `CheckTimerRequest` (`slotId` / `itmId`) | Timer evaluation outcome | `403`, `404`, `409` | `consensus.py` -> `ConsensusDomainService` | Broadcasts `slotStatusChanged` on transition |
| `POST /api/chat/{msg_id}/propose` & `POST /api/messages/{msg_id}/propose` | Trip member (active non-viewer for override) | Optional `ChatProposeRequest` (`itemId`, `expectedVersion`, `title`, ...) | `CONFIRMED` or `QUEUED_AS_PROPOSAL` payload | `403`, `404`, `409`, `422` | `consensus.py` -> `ConsensusDomainService` | Dual path alias for `niki-ui` & `PANCHAMI.md` |
| `GET /api/branches/{itm_id}` & `GET /api/items/{itm_id}/branches` | Trip member | — | `BranchResponse[]` (nested `members[]`) | `403`, `404` | `consensus.py` (direct ORM) | Dual path alias (`niki-ui` uses `/items/...`) |
| `POST /api/branches/{brc_id}/confirm` | Branch member (in trip) | — | `{brcId, itmId, branchStatus, slotStatus, confirmedByUserId}` | `403`, `404`, `409` | `consensus.py` (direct ORM) | Idempotent; broadcasts `branchConfirmed` & `slotStatusChanged` |
| `POST /api/branches/{brc_id}/modify` | Branch member (in trip) | `BranchModifyRequest` (`comment`) | `{brcId, itmId, revisionId, status, comment}` | `403`, `404`, `409`, `422` | `consensus.py` (direct ORM) | Writes `RevisionHistory` (`BRANCH_MODIFICATION_NOTE`) |
| `GET /api/trips/{trip_id}/chat` | Trip member | — | `ChatMessage[]` (`messageId`, `tripId`, `userId`, `senderName`, `avatarUrl`, `content`, `isProposal`, `proposalRefId`, `createdAt`) | `403`, `404` | `trips.py` | Ordered `created_at` asc |
| `POST /api/trips/{trip_id}/chat` | Trip member | `ChatMessageInput` (`content`, `isProposal`, `proposalRefId`) | Created chat message object | `403`, `404`, `422` | `trips.py` | Broadcasts `newChatMessage` post-commit |
| `POST /api/photos` | Trip member | `multipart/form-data` (`file`\|`photo`, `trpId`\|`trp_id`, `caption`, `title`, `folder`) | `{photoId, processingStatus, facesDetected, tags, ...}` | `403`, `404`, `413`, `422`, `502`/`504` | `photos.py` -> `PhotoPersistenceService` + DeepFace | `uploader_id` derived from JWT |
| `GET /api/photos/{trp_id}` & `GET /api/photos/memories/{trp_id}` | Trip member | Query: `folder`, `taggedUserId` | Photo gallery / grouped memories | `403`, `404` | `photos.py` | `GET /api/photos/{trp_id}` is mounted route |
| `GET /api/face/status/{usr_id}` & `POST /api/face/register` | Self (`usr_id == current_user.user_id`) | `POST`: `straight`, `left`, `right` files + optional `displayName` | Status / registration JSON | `403`, `422` | `face.py` | Derives `uid` from JWT |
| `POST /api/solo-matching/groups` | Authenticated user | `{}` (optional empty JSON) | `GroupMatchItem[]` (`trip`, `compatibilityScore`, `ageGroupMatch`, `sharedLanguages`, `sharedInterests`, `dateOverlapDays`) | `401` | `matching.py` + `group_compatibility_scorer.py` | Matches `SoloMatchScreen.tsx` array contract |
| `POST /api/solo-matching/guides` | Authenticated user | `GuideMatchInput` (`city`, `maxBudget`) | `GuideMatchItem[]` (`guide`, `compatibilityScore`, `sharedLanguages`, `sharedSpecialisations`, `withinBudget`) | `401`, `422` | `matching.py` + `guide_compatibility_scorer.py` | Returns `[]` when city/active guides absent |
| `POST /api/face/match-photo` (DeepFace worker) | Internal adapter | `multipart/form-data` (`file` + `candidates_json`) | `{facesDetected, matches[]}` | `400`, `422` | `ai/DeepFace/backend/routers/face.py` | Worker port `8001` |

---

## 5. WebSocket Integration Reference

WS endpoints in `backend/app/main.py`: `/ws/trips/{trip_id}` and `/ws/trips/{trip_id}/{user_id}` (`4401` invalid/missing JWT, `4403` non-member). All broadcasts execute **strictly post-commit**; post-commit WS exceptions are logged and suppressed so persisted HTTP mutations never turn into misleading HTTP 500s.

| Event Name | Trigger Operation(s) | Payload Keys | Frontend Consumption Notes |
| :--- | :--- | :--- | :--- |
| `resyncSnapshot` | WS connect | `tripId`, `slots`, `proposals`, `branches`, `itineraryVersion` | Consumed on connect/reconnect |
| `proposalCreated` | `POST /api/proposals`, chat-to-proposal (`QUEUED_AS_PROPOSAL`) | `itmId`, `proposal` (`prpId`, `itnId`, `proposedByUserId`, `title`, `status`, `rationale`, `costDelta`, `currency`) | Updates slot proposal list |
| `voteCast` | `POST /api/votes` | `prpId`, `itmId`, `usrId`, `value`, `yesCount`, `noCount`, `retractedProposalIds` | Updates vote tallies in `TripContext` |
| `slotStatusChanged` | `POST /api/votes` (auto-confirm), Mode A actions, `check-timer`, chat-to-proposal (`CONFIRMED`), `branches/{brc_id}/confirm` (slot confirmed) | `itmId`, `slotStatus` (plus optional `acceptedProposalId`, `itineraryVersion`, `branches`) | Updates slot status badge/state |
| `branchConfirmed` | `POST /api/branches/{brc_id}/confirm` (when branch reaches `FINALIZED`) | `brcId`, `itmId`, `usrId`, `status`: `"FINALIZED"` | Updates branch confirmation state |
| `newChatMessage` | `POST /api/trips/{trip_id}/chat` | `messageId`, `tripId`, `userId`, `senderName`, `avatarUrl`, `content`, `isProposal`, `proposalRefId`, `createdAt`, `msgId`, `usrId`, `displayName`, `text`, `sentAt` | Appends message to `TripChatScreen` |
| `aiRecommendationReady` / `aiPlanGenerated` | `ws_manager.broadcast_ai_event` (helper) | `payload` (dual-alias emission per `IDR-003`) | Helper ready for AI/consensus triggers |

---

## 6. Ownership and Integration Boundaries

- **Panchami (this branch):** `backend/app/routers/`, `backend/app/schemas/`, `backend/app/websocket_manager.py`, `backend/app/dependencies.py`, `backend/app/errors.py`, `backend/app/adapters/`, `backend/app/ai/matching/` (Phase 5C hardening), `ai/DeepFace/`, `backend/tests/`, `docs/INTEGRATION_DECISIONS.md`, `docs/PANCHAMI_INTEGRATION_HANDOFF.md`.
- **Sharvani:** `backend/app/main.py`, `backend/app/models/`, `backend/app/services/`, `backend/app/database.py`, `backend/alembic/`, `ai/AIConsensus/`, `docs/SHARVANI.md`, `docs/INTEGRATION_CONTRACT.md`.
- **Nikitha:** `frontend/`, `docs/NIKITHA.md`.
- **Integration Rule:** Do not overwrite Sharvani-owned models/services/`main.py` or Nikitha-owned `frontend/` files from `panch-api`, and do not drop Panchami's router/schema/WS/adapter hardening when merging with `origin/sharvani-backend` and `origin/niki-ui`. The team lead owns final cross-branch integration.

---

## 7. Integration Decisions (`IDR-001` – `IDR-022`)

All 22 architecture/contract decisions are recorded sequentially in [`docs/INTEGRATION_DECISIONS.md`](INTEGRATION_DECISIONS.md). Key Phase 5 decisions:

- **`IDR-019` (Chat Hardening & `newChatMessage`):** Enforced `verify_trip_member`, `ChatMessageInput` validation, and post-commit `newChatMessage` broadcast with non-fatal WS error handling.
- **`IDR-020` (Chat-to-Proposal):** Implemented `/api/chat/{msg_id}/propose` and `/api/messages/{msg_id}/propose`, cross-trip/itinerary verification, persisted-vote unanimity, `ConsensusNotReachedError` -> `409`, and post-commit WS broadcasts.
- **`IDR-021` (Branch Operations):** Implemented `/api/branches/{itm_id}` & `/api/items/{itm_id}/branches`, `/api/branches/{brc_id}/confirm` (`with_for_update()` row locks + idempotency + `branchConfirmed`/`slotStatusChanged`), and `/api/branches/{brc_id}/modify` (`RevisionHistory` note) directly against ORM models because `origin/sharvani-backend` lacks `confirm_branch_member`.
- **`IDR-022` (Solo & Guide Matching):** Enforced `ACTIVE_MEMBER_STATUSES` + owner exclusion, distinct active `memberCount`, deterministic tie-breaking, null-date scoring guard, `GuideMatchInput` validation (`maxBudget=None` unbounded, `"0.00"` -> `day_rate <= 0.00`), and removal of wrong-city/inactive fallbacks.

---

## 8. Verification Evidence

Observed on `panch-api` at `28a9bb15925a7779e323db2fa84b94d82dc5a1cf` (prior to adding this handoff document):

- **Focused Phase 5C Suite:** `pytest backend\tests\test_phase5c_matching.py -v` -> **15 passed** (`1.11s`).
- **Full Backend Test Suite:** `pytest backend\tests -v` -> **136 passed** (`3.31s`) across 15 test modules.
- **Python Compilation:** `python -m py_compile` on all Phase 5C modified/created Python files -> **exited 0**.
- **Git Diff Check:** `git diff --check` -> **exited 0**.

**Scope Caveat:** All 136 tests ran against in-memory SQLite (`StaticPool`) and test doubles (`fakes.py` / mocked DeepFace worker). Live PostgreSQL, live DeepFace runtime, cross-branch combined backend+frontend, and browser E2E tests have **not** been executed yet.

---

## 9. Known Limitations and Risks

1. **Live PostgreSQL Concurrency Pending:** Branch confirmation (`POST /api/branches/{brc_id}/confirm`) uses `with_for_update()` row locks, which SQLite ignores in unit tests; concurrent lock behavior must be verified against PostgreSQL.
2. **AI Sub-Group Regeneration Dependency:** `POST /api/branches/{brc_id}/modify` records an explicit `RevisionHistory` (`BRANCH_MODIFICATION_NOTE`) entry on non-finalized branches; automatic AI sub-group re-clustering on modification notes awaits Sharvani's AI orchestrator wiring.
3. **DeepFace `FaceProfile` Compatibility:** `backend/app/routers/face.py` (`POST /api/face/register`) currently stores placeholder metadata (`{"registered": True, "model": "ArcFace-512", ...}`) rather than a 512-d numeric embedding vector, whereas `photos.py` expects numeric vectors in `FaceProfile.embedding_data` for candidate matching. Live DeepFace registration/matching needs vector generation wired before E2E photo tagging.
4. **Shared Service Integration:** `panch-api` tested consensus/photo orchestration against `fakes.py` and in-process mocks; `origin/sharvani-backend` lacks `confirm_branch_member` and `matching_service.py` (handled cleanly via `IDR-021`/`IDR-022`). Combined testing with Sharvani's live services is pending.
5. **City Substring Matching & Doc Drift:** `City.name.ilike(f"%{body.city}%")` preserves substring matching (e.g., `"Delhi"` vs `"New Delhi"` picks lowest `city_id`). Older docs (`PANCHAMI.md`, `INTEGRATION_CONTRACT.md` §13, `IMPLEMENTATION_PLAN.md` §2) contain pre-Phase-5 references (`confirm_branch_member`, `matching_service.py`, wrapped `{"matches": ...}` solo DTO, unimplemented PDF export Decision #30); `INTEGRATION_DECISIONS.md` and this handoff are authoritative for `panch-api`.

---

## 10. Team Lead Integration Checklist

- [ ] Fetch remote branches (`origin/panch-api`, `origin/sharvani-backend`, `origin/niki-ui`).
- [ ] Review the 8 commits on `panch-api` (`origin/panch-api..panch-api`).
- [ ] Integrate `panch-api` with the shared baseline (`sharvani-backend` + `niki-ui`) under team lead direction.
- [ ] Verify ownership boundaries (`main.py`, `models/`, `services/`, `frontend/` untouched by `panch-api`).
- [ ] Verify PostgreSQL migrations and ORM compatibility (`Branch`, `BranchMember`, `RevisionHistory`, `TripChatMessage`, `Photo`, `FaceProfile`).
- [ ] Verify frontend route aliases and response contracts (`/items/{itm_id}/branches`, `/messages/{msg_id}/propose`, `/solo-matching/*`).
- [ ] Verify WebSocket subscriptions and event handling (`resyncSnapshot`, `proposalCreated`, `voteCast`, `slotStatusChanged`, `branchConfirmed`, `newChatMessage`).
- [ ] Test authentication and active/voting membership boundaries against live Clerk JWTs.
- [ ] Test multipart photo upload and live DeepFace `/api/face/match-photo` + `FaceProfile` vector compatibility.
- [ ] Test voting (`AC-VOT-02`), Mode A/NA timer transitions, chat-to-proposal, and concurrent branch finalization on PostgreSQL.
- [ ] Test solo group and tour guide matching with seeded `cities`, `tour_guides`, and `user_preferences`.
- [ ] Run combined backend and frontend test suites.
- [ ] Perform full E2E testing and demo rehearsal.

---

## 11. Handoff Status

- **Panchami implementation:** Complete (Phases 1–5).
- **Local tests:** Verified (`136 passed` in `backend/tests`, `15 passed` in `test_phase5c_matching.py`).
- **Combined integration:** Pending.
- **E2E testing:** Pending.
- **Push status:** Not pushed yet (`panch-api` is 8 commits ahead of `origin/panch-api`; awaiting final review/approval).

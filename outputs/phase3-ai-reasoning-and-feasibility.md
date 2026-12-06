# Phase 3 Implementation & Verification Evidence: Grounded AI Reasoning & Feasibility Pipeline

## 1. Executive Summary & Scope Authorization

**WanderMatch Implementation Phase 3** establishes the grounded, testable AI reasoning and deterministic schedule feasibility pipeline within Sharvani's domain ownership.

In accordance with strict boundary guidelines:
- **Local Isolation Preserved**: No Git commits, pushes, merges, publishes, or remote alterations have occurred. All changes reside strictly on the local working tree.
- **Panchami & Nikitha Boundaries Protected**: Zero changes were made to transport wire schemas, FastAPI route files, WebSocket connection managers, or frontend code. Precise consumer handoff contracts are provided.
- **Single Canonical Location**: All AI pipeline components are anchored in `backend/app/ai/`. No duplicate AI packages exist.
- **Pure Suggestion / Evidence Role**: The Phase 3 pipeline produces typed recommendations, objection classifications, candidate evaluations, and partition proposals. It **does NOT** independently mutate master itinerary version/items, confirm slots, advance consensus rounds, or create database branches (which are reserved for Phase 4 FSM).
- **100% Offline Testability**: Zero network or GPU dependencies required during default test execution. When local Ollama (`localhost:11434`) is offline, the pipeline handles connection states gracefully without crashing, falling back to deterministic test doubles.

---

## 2. Core Architecture & Implemented Modules

### 2.1 Authoritative Schemas & Deterministic State Fingerprinting (`backend/app/ai/schemas.py`)
- **Domain Enums**:
  - `ConstraintType`: `HARD_RESTRICTION`, `SOFT_PREFERENCE`
  - `ConstraintDomain`: `BUDGET`, `MOBILITY_PHYSICAL`, `DIETARY`, `SCHEDULE_TIMING`, `ACTIVITY_PREFERENCE`, `ENVIRONMENT_PACE`
  - `ObjectionClass`: `FIXABLE_TWEAK`, `FIXED_REQUIREMENT`, `NEEDS_CLARIFICATION`, `UNCLASSIFIED_OR_INSUFFICIENT_EVIDENCE`
  - `FeasibilityStatus`: `VERIFIED`, `PARTIALLY_VERIFIED`, `UNVERIFIED`, `NEEDS_CLARIFICATION`, `INFEASIBLE`, `BLOCKED`
- **Pydantic Data Contracts**:
  - `ExtractedConstraint`: Typed traveler constraint with explicit polarity, normalized expression, and ISO-4217 currency.
  - `ObjectionInterpretationResult`: Classification outcome, confidence score (0.0 to 1.0), extracted constraints, clarification prompt, and suggested chips.
  - `CandidateActivity`: Verified catalog candidate with distinct `item_type` and `entity_type`, cost as Decimal, and duration in minutes.
  - `RoutingEvidence`: Road network transit times (`outbound_minutes`, `return_minutes`), distances, freshness flags, and provider status.
  - `VenueOperatingHours`: Local opening intervals (`OperatingHoursInterval`) and timezone string.
  - `ValidationResult`: Boolean validity, multi-state status enum, and structured violation messages.
- **Canonical Fingerprint Contract (`canonicalize_state_projection`, `compute_state_fingerprint`)**:
  - Lexicographically sorted dictionary keys.
  - Exact Decimal representation (no scientific exponents).
  - Float coordinates formatted to 6 decimal places.
  - Rejection of non-finite numbers (`NaN`, `Infinity`).
  - SHA-256 state fingerprinting for cache validation and consensus staleness detection.

### 2.2 LLM Client Protocol & Adapters (`backend/app/ai/llm_client.py`)
- **`ILLMClient` Protocol**: Declares `call(system_prompt, user_message, expect_json, timeout_seconds) -> LLMResponse`.
- **`OllamaOpenAIAdapter`**:
  - Standard OpenAI-compatible client targeted at local Ollama (`http://localhost:11434/v1` or ngrok tunnel).
  - Defaults to `phi4-mini`.
  - Handles markdown code fence stripping (` ```json ... ``` `).
  - Catches connection refusals, timeouts, and JSON decode errors, returning typed `LLMResponse(success=False, error_type=...)` without uncaught runtime crashes.
- **`MockLLMAdapter`**:
  - High-fidelity offline test double.
  - Enqueues responses (`queue_json_response`), error simulations (`queue_error`), and inspects call history (`call_history`).

### 2.3 Deterministic Schedule Feasibility Validator (`backend/app/ai/feasibility_validator.py`)
- Pure deterministic Python (zero LLM reliance) implementing a 6-stage validation pipeline:
  1. **Parse & Types**: Enforces regex `^-?\d+(\.\d{1,2})?$` on monetary amounts. Prohibits scientific notation, negative values, and non-finite numbers. Prohibits silent currency defaulting.
  2. **Structural & Reference Validation**: Validates `item_type` against legal set (`hotel`, `flight`, `poi`, `package`, `guide`, `transfer`, `meal`, `free`) and `entity_type` against legal catalog types. Verifies candidate `entity_id` against trusted catalog inventory.
  3. **Route Context Binding**: Verifies origin and destination coordinates, date, freshness TTL, and provider success. Missing route evidence produces `UNVERIFIED`.
  4. **Temporal & Timezone Evaluation**: Verifies timezone awareness on slot boundaries. Uses dated interval arithmetic in the venue's native `ZoneInfo` timezone, including overnight shift evaluation (e.g., 18:00 to 02:00 next day).
  5. **Physical Feasibility Inequality**:
     $$\text{transit}_{\text{outbound}} + \text{buffer}_{\text{arr}} + \text{duration} + \text{buffer}_{\text{dep}} + \text{transit}_{\text{return}} \le \text{slot\_duration}$$
     Any overflow results in `status="INFEASIBLE"`.
  6. **Canonical Outcome Synthesis**: Emits typed outcomes (`VERIFIED`, `PARTIALLY_VERIFIED`, `UNVERIFIED`, `NEEDS_CLARIFICATION`, `INFEASIBLE`, `BLOCKED`).

### 2.4 Four-Class Objection Classifier (`backend/app/ai/objection_classifier.py`)
- Classifies member NO votes into the canonical 4-class taxonomy:
  - `FIXABLE_TWEAK`: Modifiable preference (timing, budget, pacing).
  - `FIXED_REQUIREMENT`: Hard physical or non-negotiable restriction (medical, allergy, religious).
  - `NEEDS_CLARIFICATION`: Vague or low-information objections ("not feeling it", "idk"). Bounded to $\le 4$ interactive clarification chips.
  - `UNCLASSIFIED_OR_INSUFFICIENT_EVIDENCE`: Sarcasm, contradictory input, or fallback on technical failure.
- **Injection Defense**: Delimits user comments inside `<objection>` XML tags, neutralizing prompt injection attempts.
- **Deterministic Fallback**: On provider timeout or malformed output, returns safe baseline-preserving fallback with 0.0 confidence.

### 2.5 Grounded Candidate Retrieval (`backend/app/ai/candidate_retrieval.py`)
- Separates `item_type` from `entity_type`.
- Supports parameterized SQL/ORM retrieval for `TourGuide` records (`backend.app.models.provided.TourGuide`) and trusted catalog items.
- Enforces strict limits ($\le 8$ candidates) and filters on budget, city, and category exclusions.

### 2.6 Bounded Compromise Plan Generator (`backend/app/ai/compromise_generator.py`)
- Blends baseline proposal with holdout objections.
- Strictly bounds candidate selection to the shown verified IDs (`eligible_ids`).
- Validates model synthesis through `validate_plan`.
- Enforces candidate retry budget: 1 initial attempt + 1 permitted retry = 2 total attempts.
- Returns typed failure outcome (`BLENDED_PLAN_FAILED` / `UNVERIFIED`) preserving baseline proposal ID on exhaustion.

### 2.7 Branch Grouping & Partition Validation Engine (`backend/app/ai/branch_grouping.py`)
- Clusters holdout members into distinct branches based on genuine incompatibilities.
- **Partition Invariant Enforcement (`validate_partition`)**:
  - Completeness: $\bigcup B_i = \text{holdout\_user\_ids}$
  - Disjointness: $B_i \cap B_j = \emptyset$ for $i \neq j$
  - No outsider/invented users.
  - No empty branches.
- **Singleton Auto-Finalization**: Single-member branches automatically receive `auto_finalized = True`. Multi-member branches receive `auto_finalized = False`.
- **Deterministic Fallback**: On LLM partition failure, partitions holdouts into individual singleton tracks.

### 2.8 Diagnostic & Model Evaluator (`backend/app/ai/model_evaluator.py`)
- Probes local Ollama instance (`/api/tags`) for installed models.
- If Ollama is offline, reports clean diagnostic status (`status="BLOCKED"`) without application failure.
- Executes benchmark suite (`BENCHMARK_FIXTURES`) across timing, accuracy, and constraint extraction when online.

---

## 3. Test Suite Execution & Verification Evidence

### 3.1 Phase 3 Test Discovery
All Phase 3 AI test modules were executed locally via `python -m unittest discover -s backend/tests -p "test_ai_*.py"`:

```
Ran 43 tests in 15.932s
OK
```

Breakdown of Phase 3 Test Coverage:
1. `backend/tests/test_ai_schemas_and_fingerprint.py` (8 tests):
   - Key sorting, semantic type preservation (int vs bool), non-finite Decimal rejection, float coordinate precision, and fingerprint alterations on state changes.
2. `backend/tests/test_ai_llm_adapter.py` (3 tests):
   - Queued mock responses, error simulations, and connection refusal handling.
3. `backend/tests/test_ai_objection_classifier.py` (6 tests):
   - `FIXABLE_TWEAK`, `FIXED_REQUIREMENT`, `NEEDS_CLARIFICATION` with bounded chips ($\le 4$), prompt injection neutralization, empty input fallback, and provider outage fallback.
4. `backend/tests/test_ai_feasibility_validator.py` (9 tests):
   - Lexical monetary rejection, currency mismatch, invalid entity types, catalog existence, missing road route evidence, venue opening hours, overnight shifts, and inequality overflow.
5. `backend/tests/test_ai_candidate_retrieval.py` (3 tests):
   - Budget filtering, category exclusion, and database `TourGuide` retrieval.
6. `backend/tests/test_ai_compromise_generator.py` (4 tests):
   - First-attempt compromise selection, out-of-set candidate retry, retry budget exhaustion, and empty pool return.
7. `backend/tests/test_ai_branch_grouping.py` (7 tests):
   - Partition disjointness, missing member detection, overlap detection, empty branch detection, singleton auto-finalization, multi-member grouping, and partition fallback.
8. `backend/tests/test_ai_model_evaluator.py` (3 tests):
   - Online probe mock, offline probe handling, and offline blocked reporting.

### 3.2 Full Repository Test Suite Discovery
All repository tests were executed via `python -m unittest discover backend/tests`:

```
Ran 94 tests in 25.339s
OK (skipped=7)
```
- **87 tests passed** completely offline.
- **7 PostgreSQL integration tests skipped** cleanly as intended when `TEST_DATABASE_URL` is omitted (disposable Neon branch tests run only when explicitly targeted).
- **0 failures, 0 errors**.
- All Phase 1 baseline tests, Phase 2 database & service tests, and Phase 3 AI tests are mutually compatible and passing.

---

## 4. Local Ollama Runtime Status & Diagnostic Findings

During environment probing:
- `http://localhost:11434/api/tags` timed out (local Ollama daemon was not running during this session).
- `ModelEvaluator.probe_local_ollama()` returned:
  ```json
  {
    "available": false,
    "base_url": "http://localhost:11434",
    "installed_models": [],
    "error": "URLError: <urlopen error timed out>"
  }
  ```
- **Portability Verification**: The entire WanderMatch test suite and runtime services execute 100% offline without crashing or requiring a live model server. When a developer or evaluator starts Ollama with `phi4-mini`, the pipeline seamlessly connects without code changes.

---

## 5. Consumer Integration Handoff Contracts

To maintain clear member boundaries, the Phase 3 components hand off to Panchami and Nikitha through typed, documented interfaces:

### 5.1 Transport / Wire Handoff for Panchami
- **Objection Classification Endpoint**:
  - Request: `List[{"user_id": str, "comment": str, "round": int}]`, `current_round: int`
  - Response Schema: `ObjectionInterpretationResult` (classification, confidence, extracted constraints, chips)
- **Feasibility Validation Endpoint**:
  - Request: `blended_plan: dict`, `itinerary_item: dict`, `trip_context: dict`
  - Response Schema: `ValidationResult` (`valid: bool`, `status: FeasibilityStatus`, `violations: list[str]`)
- **Compromise Generation Endpoint**:
  - Input: Current proposal, NO-vote comments, itinerary item, trip context, round number
  - Response: `{"action": "BLENDED" | "BLENDED_PLAN_FAILED", "blended_plan": dict, "status": FeasibilityStatus}`
- **Branch Grouping Endpoint**:
  - Input: Holdout members list, itinerary item, trip context
  - Response: `{"action": "BRANCHED", "branches": list[BranchPlan]}`

### 5.2 UI / Client Handoff for Nikitha
- **Interactive Clarification Chips**:
  - When `classification == "NEEDS_CLARIFICATION"`, `suggested_clarification_chips` contains at most 4 concise chips (e.g. `["Too expensive?", "Too early in the morning?", "Wrong vibe?"]`) for one-tap traveler feedback.
- **Feasibility Badging**:
  - Status indicators: `VERIFIED` (green), `PARTIALLY_VERIFIED` (amber), `INFEASIBLE` / `BLOCKED` (red), `UNVERIFIED` (gray).
- **Split Track Indicators**:
  - When branches are formed, singletons display as `Auto-finalized: Solo Track`, while multi-member branches initiate a focused sub-vote.

---

## 6. Phase 4 Readiness & Architectural Invariants

Phase 3 establishes the grounded reasoning components. Phase 4 (Consensus Finite State Machine & Branch Versioning) is fully prepared to consume these components:
1. `validate_plan` provides the hard guardrails for proposal promotion in Phase 4.
2. `CompromiseGenerator` provides candidate compromise activities for consensus rounds 2 and 3.
3. `BranchGroupingService` provides mathematically valid holdout partitions when consensus reaches round cap or irreconcilable hard constraints.
4. All database mutations, OCC version increments, and lock-protected slot confirmations remain cleanly separated for Phase 4 FSM execution.


# Phase 3 Repair & Verification Evidence: Grounded AI Reasoning & Feasibility Pipeline

## 1. Executive Summary & Audit Context

During rigorous local audit of the WanderMatch Phase 3 AI reasoning pipeline, three specific fail-open defects were reproduced and closed:
1. **Misspelled Constraint Type Downgrade**:
   - `constraint_type="HARD_RESTRICTION_TYPO"` was previously treated as a soft preference, bypassing constraint validation and permitting `valid=True, status="VERIFIED"`.
2. **Mobility Exclusion False-Positive Satisfaction**:
   - A hard `MOBILITY_PHYSICAL` constraint with `operator="EXCLUDE"` and `value="long_distance_walking"` returned `valid=True, status="VERIFIED"` merely because the candidate venue had an unrelated accessibility tag (`wheelchair_accessible`) and lacked stairs.
3. **Group Compatibility False-Success Without Evidence**:
   - Calling `check_branch_compatibility` for an unbound group without candidate evidence and without supplied constraints returned `("VERIFIED_COMPATIBLE", [])`.

All three fail-open paths have been completely closed and verified in the local workspace. No changes have been pushed, committed, published, or deployed.

---

## 2. Targeted Defect Repairs & Enforcing Architecture

### 2.1 Repair 1: Shared Boundary Constraint Type Validation
- **Location**: [`backend/app/ai/schemas.py`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final\backend\app\ai\schemas.py), [`backend/app/ai/feasibility_validator.py`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final\backend\app\ai\feasibility_validator.py)
- **Mechanics**:
  - Implemented `validate_constraint_data(raw)` in `schemas.py` as an authoritative validation operation across all callers (direct `validate_plan`, classifier, generator, grouping).
  - Explicitly validates `constraint_type` against canonical `ConstraintType` (`HARD_RESTRICTION` or `SOFT_PREFERENCE`). Any typo (e.g. `HARD_RESTRICTION_TYPO`), missing, or unknown type is strictly rejected fail-closed; silent downgrading to soft preference is removed.
  - Validates `traveler_user_id` and canonical `domain` against `ConstraintDomain`. Missing identity or domain immediately fails validation.
  - In `feasibility_validator.py` Stage 6: Any malformed constraint sets `has_malformed_constraint = True`, appends to `evidence_missing` and `violations`, and records `status="UNVERIFIED"` in `constraint_outcomes`.
  - In Stage 7 Aggregation: `has_unverified` and `all_hard_satisfied` strictly check `not has_malformed_constraint`, ensuring `valid=False, status="UNVERIFIED"`.
- **Regressions**:
  - `test_constraint_type_typo_fails_closed_unverified`
  - `test_constraint_type_missing_or_unknown_fails_closed_unverified`
  - `test_explicit_soft_preference_noted_and_allows_verification`
  - `test_pydantic_extracted_constraint_representation_validated`

### 2.2 Repair 2: Field-Specific Supported Evidence Contract for Mobility
- **Location**: [`backend/app/ai/feasibility_validator.py`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final\backend\app\ai\feasibility_validator.py), [`backend/app/ai/schemas.py`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final\backend\app\ai\schemas.py)
- **Mechanics**:
  - Added `physical_demands_declared: bool` to `CandidateActivity` to distinguish an incomplete list of demands from a declared complete inventory.
  - Replaced generic absence-based satisfaction with a field-specific evidence contract:
    - **Long Distance Walking**: Quantitative walking distance metrics are not modeled in the catalog. Evaluating `long_distance_walking` returns `status="UNVERIFIED"` with stable reason `Catalog lacks quantitative walking distance evidence for 'long_distance_walking'`. It is never falsely satisfied by unrelated tags like `wheelchair_accessible`.
    - **Stairs Exclusion**: Rejection requires explicit `step_free` or `no_stairs` tag, `has_stairs is False`, or declared demand list. Unrelated `wheelchair_accessible` tag alone returns `status="UNVERIFIED"`. Presence of `stairs_only` or `stairs` in `physical_demands` returns `status="VIOLATED"`.
    - **Wheelchair Accessibility**: Explicit positive tags (`wheelchair_accessible`) required; missing tags return `status="UNVERIFIED"`.
- **Regressions**:
  - `test_mobility_exclude_long_distance_walking_unverified_despite_unrelated_accessibility_tag`
  - `test_mobility_exclude_stairs_paired_unrelated_vs_specific_approved_evidence`
  - `test_mobility_exclude_stairs_confirmed_incompatible_evidence_fails`

### 2.3 Repair 3: Group Compatibility Requires Grounded Evidence
- **Location**: [`backend/app/ai/branch_grouping.py`](file:///C:/Users/gjaya/OneDrive/Desktop/PROJECTS/wander-match-final\backend\app\ai\branch_grouping.py)
- **Mechanics**:
  - Removed the path in `check_branch_compatibility` that returned `("VERIFIED_COMPATIBLE", [])` when catalog and constraints were empty.
  - A nonempty group lacking candidate inventory cannot be verified for activity compatibility. It returns `("UNVERIFIED", ["No candidate evidence or activity catalog provided to verify branch compatibility"])`.
  - Normalized all member constraints using `validate_constraint_data`. Malformed constraints return `UNVERIFIED` with typed failure reason.
  - Canonical `traveler_user_id` attribution enforced: constraints for outsider travelers are excluded and never leak into branches.
  - Overall partition aggregation: Any unverified branch forces the entire partition `compatibility_status` to `UNVERIFIED`.
- **Regressions**:
  - `test_check_branch_compatibility_unbound_group_without_evidence_returns_unverified`
  - `test_check_branch_compatibility_unbound_group_with_empty_constraints_returns_unverified`
  - `test_branch_grouping_malformed_member_constraints_yields_unverified`
  - `test_branch_grouping_canonical_traveler_identity_no_outsider_leakage`
  - `test_branch_grouping_mixed_partition_aggregates_to_unverified`

---

## 3. Test Execution & Evidence

### 3.1 AI Reasoning & Feasibility Pipeline Suites
```powershell
python -m unittest discover -s backend/tests -p "test_ai_*.py"
```
**Output**:
```
.................................................................
----------------------------------------------------------------------
Ran 65 tests in 8.542s

OK
```
All **65 AI tests** pass with 0 failures, 0 errors, and 0 socket connections (verified by `test_ai_network_guard.py`).

### 3.2 Complete Repository Test Discovery
```powershell
python -m unittest discover backend/tests
```
**Output**:
```
.................................................................
.............
.............................sssssss..
----------------------------------------------------------------------
Ran 116 tests in 16.700s

OK (skipped=7)
```
- **109 tests passed** completely offline and local.
- **7 PostgreSQL integration tests skipped** cleanly as designed (disposable Neon branch tests run only when explicitly targeted with `TEST_DATABASE_URL`).
- **0 failures, 0 errors**.

---

## 4. Phase 4 Consumer Handoff & Boundaries

1. **Malformed Constraint Rejection**:
   - `validate_constraint_data` guarantees that only `HARD_RESTRICTION` and `SOFT_PREFERENCE` are admitted. Misspelled, unknown, or missing types fail closed as `UNVERIFIED`.
   - Consumers must not catch `UNVERIFIED` and promote it to `VERIFIED`.
2. **Mobility Evidence Limitations**:
   - `wheelchair_accessible` indicates physical access for mobility equipment; it does not certify absence of walking distance or absence of steps unless accompanied by `step_free`.
   - `long_distance_walking` remains safely `UNVERIFIED` until quantitative trail distance or pace telemetry is integrated.
3. **Partition Compatibility vs Membership Validity**:
   - `membership_valid=True` guarantees that a proposed partition is a mathematically sound, complete, and disjoint clustering of holdout members.
   - `compatibility_status` independently measures whether candidates exist in the eligible inventory satisfying joint member constraints.
   - A partition with `membership_valid=True` and `compatibility_status="UNVERIFIED"` remains a non-binding proposal (`action="PROPOSED_PARTITION"`, `auto_finalized=False`). Phase 4 Consensus FSM must never treat unverified compatibility as an auto-finalized consensus branch.

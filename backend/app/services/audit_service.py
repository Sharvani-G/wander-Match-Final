"""
WanderMatch Authoritative AI Decision Audit Persistence Service.
Implements Task Card S-7 and Decision #29.
Captures complete 20-attribute decision audit records for consensus operations
persisting via approved revision_history.snapshot_data storage strategy.
Zero external network calls, zero schema alterations without approved DDL.
"""
from typing import Dict, Any, List, Optional
from datetime import datetime, timezone
import math
import uuid
from sqlalchemy.orm import Session

from backend.app.models.additive import RevisionHistory
from backend.app.services.contracts import MalformedPayloadError, MalformedAuditPayloadError

# The exact 20 canonical attribute keys required by docs/AI.md §8.1
AUDIT_RECORD_KEYS = (
    "audit_id",
    "consensus_cycle_id",
    "trip_id",
    "item_id",
    "itinerary_version",
    "governance_mode",
    "round_number",
    "model_identifier",
    "prompt_template_version",
    "request_correlation_id",
    "sanitized_input_context",
    "evidence_references",
    "generated_candidate_raw",
    "schema_validation_outcome",
    "feasibility_validation_outcome",
    "verification_status",
    "regeneration_attempt_count",
    "final_action_taken",
    "admin_override_outcome",
    "execution_latency_ms"
)

SUPPORTED_GOVERNANCE_MODES = {"MODE_A", "MODE_NA"}

SUPPORTED_SCHEMA_VALIDATION_OUTCOMES = {"PASS", "FAIL", "UNVERIFIED", "NOT_APPLICABLE"}

SUPPORTED_FEASIBILITY_VALIDATION_OUTCOMES = {
    "PASS", "FAIL", "PASSED", "FAILED", "FEASIBLE", "INFEASIBLE", "UNVERIFIED", "NOT_APPLICABLE"
}

SUPPORTED_VERIFICATION_STATUSES = {
    "VERIFIED", "UNVERIFIED", "PASSED", "FAILED", "FEASIBLE", "INFEASIBLE", "NOT_APPLICABLE"
}

SUPPORTED_FINAL_ACTIONS = {
    "ADVISORY_RECOMMENDATION",
    "VOTING_WINDOW_OPENED",
    "EARLY_BRANCHED",
    "ROUND_CAP_BRANCHED",
    "BLENDED_PROPOSAL_PUBLISHED",
    "STALE_AI_DISCARDED",
    "NEEDS_CLARIFICATION",
    "ADMIN_OVERRIDE"
}

SUPPORTED_ADMIN_OVERRIDE_OUTCOMES = {
    "ACCEPTED", "REJECTED", "EXTENDED", "FORCE_BRANCHED", "NOT_APPLICABLE"
}


def extract_validation_status(
    outcome: Any,
    supported_statuses: Any,
    attribute_name: str
) -> str:
    """
    Validates and extracts the canonical status string from either a supported
    plain string outcome or a structured dictionary outcome.
    Raises MalformedAuditPayloadError if the type is unsupported, 'status' is missing,
    or the status value is not supported.
    """
    if outcome is None:
        raise MalformedAuditPayloadError(f"Attribute '{attribute_name}' cannot be None")
    if isinstance(outcome, bool):
        raise MalformedAuditPayloadError(f"Attribute '{attribute_name}' cannot be a boolean")
    if isinstance(outcome, str):
        if outcome not in supported_statuses:
            raise MalformedAuditPayloadError(
                f"Attribute '{attribute_name}' must be one of {sorted(supported_statuses)}, got: {outcome!r}"
            )
        return outcome
    elif isinstance(outcome, dict):
        if "status" not in outcome:
            raise MalformedAuditPayloadError(
                f"Structured '{attribute_name}' is missing required key 'status'"
            )
        status = outcome.get("status")
        if isinstance(status, bool) or not isinstance(status, str) or status not in supported_statuses:
            raise MalformedAuditPayloadError(
                f"Structured '{attribute_name}' has invalid status: {status!r}. Must be one of {sorted(supported_statuses)}"
            )
        return status
    else:
        raise MalformedAuditPayloadError(
            f"Attribute '{attribute_name}' must be a string or structured outcome dict, got: {type(outcome).__name__}"
        )


class AuditPersistenceService:
    """
    Authoritative domain service for recording, validating, and retrieving
    20-attribute AI consensus decision audit records.
    """
    def validate_decision_audit_payload(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """
        Single coherent validation boundary for 20-attribute AI decision audit records.
        Validates required identifiers, supported governance modes, numeric types,
        permitted ranges, supported action/status values, and shapes.
        Enforces docs/AI.md §8.1.
        """
        if not isinstance(payload, dict):
            raise MalformedAuditPayloadError("Decision audit record must be a dictionary")

        # 1. Key completeness
        missing_keys = [k for k in AUDIT_RECORD_KEYS if k not in payload]
        if missing_keys:
            raise MalformedAuditPayloadError(f"Decision audit record is missing required attributes: {missing_keys}")

        # 2. Required non-empty string identifiers (reject non-strings, booleans, and empty strings)
        for str_id_field in ("audit_id", "consensus_cycle_id", "trip_id", "item_id", "request_correlation_id"):
            val = payload[str_id_field]
            if isinstance(val, bool) or not isinstance(val, str) or not val.strip() or val.strip() == "None":
                raise MalformedAuditPayloadError(f"Attribute '{str_id_field}' must be a non-empty string, got: {val!r}")

        # 3. Governance mode validation (Strict: MODE_A or MODE_NA, no silent coercion)
        gov_mode = payload["governance_mode"]
        if gov_mode not in SUPPORTED_GOVERNANCE_MODES:
            raise MalformedAuditPayloadError(
                f"Attribute 'governance_mode' must be one of {sorted(SUPPORTED_GOVERNANCE_MODES)}, got: {gov_mode!r}"
            )

        # 4. Itinerary version (exact integer, not bool, >= 0)
        itin_ver = payload["itinerary_version"]
        if isinstance(itin_ver, bool) or not isinstance(itin_ver, int) or itin_ver < 0:
            raise MalformedAuditPayloadError(
                f"Attribute 'itinerary_version' must be a non-negative integer (not boolean), got: {itin_ver!r}"
            )

        # 5. Round number (exact integer, not bool, in {1, 2, 3})
        round_num = payload["round_number"]
        if isinstance(round_num, bool) or not isinstance(round_num, int) or round_num not in (1, 2, 3):
            raise MalformedAuditPayloadError(
                f"Attribute 'round_number' must be an integer in {{1, 2, 3}}, got: {round_num!r}"
            )

        # 6. Regeneration attempt count (exact integer, not bool, >= 0)
        regen_count = payload["regeneration_attempt_count"]
        if isinstance(regen_count, bool) or not isinstance(regen_count, int) or regen_count < 0:
            raise MalformedAuditPayloadError(
                f"Attribute 'regeneration_attempt_count' must be a non-negative integer, got: {regen_count!r}"
            )

        # 7. Execution latency (None if unmeasured; if provided, must be finite numeric >= 0.0, not bool, not NaN/Inf)
        lat = payload["execution_latency_ms"]
        if lat is not None:
            if isinstance(lat, bool) or not isinstance(lat, (int, float)):
                raise MalformedAuditPayloadError(
                    f"Attribute 'execution_latency_ms' must be a numeric float/int or None, got: {lat!r}"
                )
            if math.isnan(lat) or math.isinf(lat):
                raise MalformedAuditPayloadError(
                    f"Attribute 'execution_latency_ms' must be a finite number, got nonfinite: {lat!r}"
                )
            if lat < 0.0:
                raise MalformedAuditPayloadError(
                    f"Attribute 'execution_latency_ms' cannot be negative, got: {lat!r}"
                )

        # 8. Structural types
        if not isinstance(payload["sanitized_input_context"], dict):
            raise MalformedAuditPayloadError("Attribute 'sanitized_input_context' must be a dictionary")

        ev_refs = payload["evidence_references"]
        if not isinstance(ev_refs, list):
            raise MalformedAuditPayloadError("Attribute 'evidence_references' must be a list of reference identifiers")
        for ref_item in ev_refs:
            if isinstance(ref_item, bool) or not isinstance(ref_item, str) or not ref_item.strip():
                raise MalformedAuditPayloadError(f"Each reference in 'evidence_references' must be a non-empty string, got: {ref_item!r}")

        raw_cand = payload["generated_candidate_raw"]
        if raw_cand is not None and not isinstance(raw_cand, (dict, list)):
            raise MalformedAuditPayloadError("Attribute 'generated_candidate_raw' must be a dict, list, or None")

        # 9. Schema validation outcome validation
        extract_validation_status(
            payload["schema_validation_outcome"],
            SUPPORTED_SCHEMA_VALIDATION_OUTCOMES,
            "schema_validation_outcome"
        )

        # 10. Feasibility validation outcome validation
        extract_validation_status(
            payload["feasibility_validation_outcome"],
            SUPPORTED_FEASIBILITY_VALIDATION_OUTCOMES,
            "feasibility_validation_outcome"
        )

        # 11. Verification status validation
        extract_validation_status(
            payload["verification_status"],
            SUPPORTED_VERIFICATION_STATUSES,
            "verification_status"
        )

        # 12. Final action taken validation
        fat = payload["final_action_taken"]
        if not isinstance(fat, str) or fat not in SUPPORTED_FINAL_ACTIONS:
            raise MalformedAuditPayloadError(
                f"Attribute 'final_action_taken' must be one of {sorted(SUPPORTED_FINAL_ACTIONS)}, got: {fat!r}"
            )

        # 13. Admin override outcome validation
        aoo = payload["admin_override_outcome"]
        if aoo is not None:
            if not isinstance(aoo, str) or aoo not in SUPPORTED_ADMIN_OVERRIDE_OUTCOMES:
                raise MalformedAuditPayloadError(
                    f"Attribute 'admin_override_outcome' must be one of {sorted(SUPPORTED_ADMIN_OVERRIDE_OUTCOMES)} or None, got: {aoo!r}"
                )

        # 14. Optional string metadata validation
        for opt_str_field in ("model_identifier", "prompt_template_version"):
            opt_val = payload[opt_str_field]
            if opt_val is not None:
                if isinstance(opt_val, bool) or not isinstance(opt_val, str) or not opt_val.strip():
                    raise MalformedAuditPayloadError(f"Attribute '{opt_str_field}' must be a non-empty string or None, got: {opt_val!r}")

        return payload

    def build_decision_audit_payload(
        self,
        *,
        audit_id: Optional[str] = None,
        consensus_cycle_id: str,
        trip_id: str,
        item_id: str,
        itinerary_version: int,
        governance_mode: str,
        round_number: int,
        model_identifier: Optional[str] = None,
        prompt_template_version: Optional[str] = None,
        request_correlation_id: Optional[str] = None,
        sanitized_input_context: Optional[Dict[str, Any]] = None,
        evidence_references: Optional[List[str]] = None,
        generated_candidate_raw: Optional[Dict[str, Any]] = None,
        schema_validation_outcome: Any = "NOT_APPLICABLE",
        feasibility_validation_outcome: Any = "NOT_APPLICABLE",
        verification_status: Any = "UNVERIFIED",
        regeneration_attempt_count: int = 0,
        final_action_taken: str,
        admin_override_outcome: Optional[str] = None,
        execution_latency_ms: Optional[float] = None
    ) -> Dict[str, Any]:
        """
        Constructs and validates the canonical 20-attribute decision audit record.
        Ensures all 20 required keys are present and correctly typed according to docs/AI.md §8.1.
        Does not coerce invalid inputs (e.g., None -> 'None', True -> 1.0) before validation.
        """
        rec_id = audit_id or f"aud_{uuid.uuid4().hex[:12]}"
        corr_id = request_correlation_id or f"req_{uuid.uuid4().hex[:12]}"

        # Governance mode: only normalize supported aliases; reject unsupported values
        if governance_mode in ("Mode A", "MODE_A"):
            gov_mode = "MODE_A"
        elif governance_mode in ("Mode NA", "MODE_NA"):
            gov_mode = "MODE_NA"
        else:
            gov_mode = governance_mode

        # Latency: validate boolean / non-numeric before float conversion
        if execution_latency_ms is not None:
            if isinstance(execution_latency_ms, bool):
                raise MalformedAuditPayloadError("Attribute 'execution_latency_ms' cannot be a boolean")
            if not isinstance(execution_latency_ms, (int, float)):
                raise MalformedAuditPayloadError(
                    f"Attribute 'execution_latency_ms' must be a numeric float/int or None, got: {execution_latency_ms!r}"
                )
            if math.isnan(execution_latency_ms) or math.isinf(execution_latency_ms) or execution_latency_ms < 0.0:
                raise MalformedAuditPayloadError(
                    f"Attribute 'execution_latency_ms' must be a finite non-negative number, got: {execution_latency_ms!r}"
                )
            clean_latency = round(float(execution_latency_ms), 3)
        else:
            clean_latency = None

        # Evidence references: reject non-list without list() coercion
        if evidence_references is not None:
            if not isinstance(evidence_references, list):
                raise MalformedAuditPayloadError("Attribute 'evidence_references' must be a list of reference identifiers")
            clean_ev_refs = evidence_references
        else:
            clean_ev_refs = []

        # Sanitized context: reject non-dict without dict() coercion
        if sanitized_input_context is not None:
            if not isinstance(sanitized_input_context, dict):
                raise MalformedAuditPayloadError("Attribute 'sanitized_input_context' must be a dictionary")
            clean_ctx = sanitized_input_context
        else:
            clean_ctx = {}

        payload = {
            "audit_id": rec_id,
            "consensus_cycle_id": consensus_cycle_id,
            "trip_id": trip_id,
            "item_id": item_id,
            "itinerary_version": itinerary_version,
            "governance_mode": gov_mode,
            "round_number": round_number,
            "model_identifier": model_identifier,
            "prompt_template_version": prompt_template_version,
            "request_correlation_id": corr_id,
            "sanitized_input_context": clean_ctx,
            "evidence_references": clean_ev_refs,
            "generated_candidate_raw": generated_candidate_raw,
            "schema_validation_outcome": schema_validation_outcome,
            "feasibility_validation_outcome": feasibility_validation_outcome,
            "verification_status": verification_status,
            "regeneration_attempt_count": regeneration_attempt_count,
            "final_action_taken": final_action_taken,
            "admin_override_outcome": admin_override_outcome,
            "execution_latency_ms": clean_latency
        }

        # Unified validation
        return self.validate_decision_audit_payload(payload)

    def record_decision_audit(
        self,
        db: Session,
        audit_payload: Dict[str, Any],
        actor_id: str = "ai",
        commit: bool = False
    ) -> RevisionHistory:
        """
        Persists a 20-attribute decision audit record into RevisionHistory
        under the approved snapshot_data schema strategy (Decision #29).
        Validates payload prior to database mutation.
        """
        # Enforce unified validation boundary on incoming payload
        validated_payload = self.validate_decision_audit_payload(audit_payload)

        rev_id = f"rev_{uuid.uuid4().hex[:12]}"
        snapshot_data = {
            "snapshot_type": "AI_DECISION_AUDIT",
            "event": validated_payload["final_action_taken"],
            "audit_record": validated_payload,
            # Top-level mirrors for backwards compatibility with historical readers
            "reason": validated_payload.get("sanitized_input_context", {}).get("reasons"),
            "discarded_action": validated_payload.get("generated_candidate_raw", {}).get("action") if isinstance(validated_payload.get("generated_candidate_raw"), dict) else None,
            "round": validated_payload["round_number"],
            "advisory": (validated_payload["governance_mode"] == "MODE_A")
        }

        rev_entry = RevisionHistory(
            revision_id=rev_id,
            item_id=validated_payload["item_id"],
            version_number=validated_payload["itinerary_version"],
            snapshot_data=snapshot_data,
            created_by=actor_id
        )
        db.add(rev_entry)

        if commit:
            try:
                db.commit()
            except Exception:
                db.rollback()
                raise

        return rev_entry

    def get_decision_audits(
        self,
        db: Session,
        item_id: str,
        consensus_cycle_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """
        Retrieves durable decision audit records for an itinerary slot.
        """
        query = db.query(RevisionHistory).filter(
            RevisionHistory.item_id == item_id
        ).order_by(RevisionHistory.created_at.desc())

        results = []
        for rev in query.all():
            snap = rev.snapshot_data or {}
            audit_rec = snap.get("audit_record")
            if isinstance(audit_rec, dict) and len(audit_rec) == 20:
                if consensus_cycle_id is None or audit_rec.get("consensus_cycle_id") == consensus_cycle_id:
                    results.append(audit_rec)
        return results


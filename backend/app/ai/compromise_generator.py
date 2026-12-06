"""
Compromise Plan Generator with Grounded Model Selection and Deterministic Cost Derivation.
Generates a compromise activity by selecting from verified catalog candidate records.
Derives authoritative cost delta, currency, duration, and entity type deterministically from the catalog;
never allows the model to synthesize or alter factual attributes.
Enforces bounded repair attempts (max 1 retry for candidate invalidity; 0 retries on technical failure).
"""
from typing import Dict, Any, List, Optional, Tuple, Set
from decimal import Decimal, InvalidOperation
from backend.app.ai.llm_client import ILLMClient, OllamaOpenAIAdapter, LLMResponse
from backend.app.ai.feasibility_validator import validate_plan

BLEND_SYSTEM_PROMPT = """You are a travel activity compromise selector for a group trip planning app.

Your job: Given a proposed group activity and typed objection comments from NO-voters,
select EXACTLY ONE candidate from the provided list of verified catalog candidate IDs (`candidate_ids`)
that best accommodates the objections.

RULES:
1. Select EXACTLY ONE entity_id from the supplied candidate list. Never invent or hallucinate IDs.
2. If NO supplied candidate can satisfy the objections, respond with action "NO_FEASIBLE_CANDIDATE".
3. If objections are too ambiguous or contradictory to select a candidate, respond with action "NEEDS_CLARIFICATION".
4. Provide a clear one-to-two sentence rationale explaining why this candidate was chosen.
5. You select the candidate and provide the rationale. Factual attributes (exact cost, currency, duration)
   are derived authoritatively by the system from the verified catalog record.

Respond ONLY with a JSON object in this exact format:
For candidate selection:
{
  "action": "SELECT_CANDIDATE",
  "entity_id": "verified_id_from_supplied_list",
  "rationale": "One or two sentences explaining why this satisfies the objections."
}

For clarification needed:
{
  "action": "NEEDS_CLARIFICATION",
  "rationale": "Objections are ambiguous or contradictory.",
  "clarification_prompt": "What type of activity does the group prefer?"
}

For no feasible candidate:
{
  "action": "NO_FEASIBLE_CANDIDATE",
  "rationale": "None of the available candidates satisfy the group's hard restrictions."
}"""


class CompromiseGenerator:
    """
    Grounded Compromise Generator.
    Coordinates model selection with authoritative catalog derivation and deterministic feasibility validation.
    """
    def __init__(self, llm_client: Optional[ILLMClient] = None):
        self.llm = llm_client or OllamaOpenAIAdapter()

    def generate_blended_plan(
        self,
        current_proposal: dict,
        no_vote_comments: List[dict],
        itinerary_item: dict,
        trip_context: dict,
        current_round: int,
        eligible_candidates: Optional[List[dict]] = None
    ) -> dict:
        """
        Bounded Candidate Synthesis Pipeline:
        1. Confines candidate set to at most 8 trusted catalog candidates.
        2. Prompts LLM for candidate selection or typed clarification / infeasibility outcome.
        3. If technical provider failure occurs, halts immediately without retry (baseline preserved).
        4. Derives authoritative title, entity_type, duration, currency, and cost_delta from the catalog record.
        5. Validates candidate through deterministic feasibility validator.
        6. Allows at most 1 candidate repair attempt if candidate selection is invalid.
        """
        baseline_id = current_proposal.get("proposal_id")

        if eligible_candidates is not None and len(eligible_candidates) == 0:
            return {
                "action": "BLENDED_PLAN_FAILED",
                "blended_plan": None,
                "preserved_baseline_proposal_id": baseline_id,
                "status": "UNVERIFIED",
                "error_type": "EMPTY_ELIGIBLE_SET",
                "violations": ["Supplied eligible candidate set is explicitly empty"],
                "error": "Supplied eligible candidate set is explicitly empty; broadening search is prohibited",
                "current_round": current_round,
                "constraint_validation": "EMPTY_ELIGIBLE_SET"
            }

        candidates = eligible_candidates or list(trip_context.get("trusted_catalog_candidates", {}).values())
        if not candidates:
            return {
                "action": "BLENDED_PLAN_FAILED",
                "blended_plan": None,
                "preserved_baseline_proposal_id": baseline_id,
                "status": "UNVERIFIED",
                "error_type": "NO_CANDIDATES",
                "violations": ["No verified catalog candidates available for this destination"],
                "error": "No verified catalog candidates available for this destination",
                "current_round": current_round,
                "constraint_validation": "NO_CANDIDATES"
            }

        # Bounded candidate set: exactly top 8
        shown_candidates = candidates[:8]
        candidates_by_id = {}
        for c in shown_candidates:
            cid = c.get("entity_id") or c.get("poi_id")
            if cid:
                candidates_by_id[cid] = c

        eligible_ids: Set[str] = set(candidates_by_id.keys())

        # Baseline cost extraction (authoritative Decimal)
        baseline_cost_raw = current_proposal.get("cost")
        baseline_currency = current_proposal.get("currency") or trip_context.get("base_currency")
        baseline_cost_dec: Optional[Decimal] = None
        if baseline_cost_raw is not None:
            try:
                baseline_cost_dec = Decimal(str(baseline_cost_raw))
            except (InvalidOperation, ValueError):
                baseline_cost_dec = None

        # Format candidates for system prompt
        candidate_lines = []
        for cid, c in candidates_by_id.items():
            name = c.get("title") or c.get("name") or "Unnamed"
            cat = c.get("category", "General")
            cost_val = c.get("cost")
            cost_str = f"{cost_val:.2f}" if isinstance(cost_val, (int, float, Decimal)) else ("UNKNOWN" if cost_val is None else str(cost_val))
            dur_val = c.get("duration_minutes")
            dur_str = f"{dur_val}m" if dur_val is not None else "UNKNOWN"
            candidate_lines.append(f"- ID: {cid} | Name: {name} | Category: {cat} | Cost: {cost_str} | Duration: {dur_str}")
        candidates_evidence_text = "\n".join(candidate_lines)

        comments_text = "\n".join([f"- {c.get('comment', '')}" for c in no_vote_comments])

        user_message = f"""
Current proposed activity: "{current_proposal.get('title', 'Untitled')}"
Baseline Cost: {baseline_cost_dec} {baseline_currency}
Destination: {trip_context.get('destination_city', 'Unknown')}
Round: {current_round}

Eligible Verified Catalog Candidates (Select EXACTLY ONE ID from this list):
{candidates_evidence_text}

NO-voter objections and suggestions:
{comments_text}

Task: Select the optimal compromise candidate from the eligible candidates above.
"""

        def verify_all_candidates_infeasible() -> Tuple[str, Dict[str, str], Optional[str]]:
            """
            Deterministically evaluates all eligible candidates against validate_plan.
            Returns:
              (state, candidate_statuses, first_verified_id)
              state: "FEASIBLE_EXISTS", "ALL_INFEASIBLE", or "UNVERIFIED"
            """
            eval_map = {}
            first_verified = None
            has_unverified = False
            for cid, c_data in candidates_by_id.items():
                plan_repr = {
                    "title": c_data.get("title") or c_data.get("name") or "Candidate",
                    "candidate_title": c_data.get("title") or c_data.get("name") or "Candidate",
                    "entity_type": c_data.get("entity_type", "poi"),
                    "item_type": c_data.get("item_type", "poi"),
                    "entity_id": cid,
                    "cost": str(c_data.get("cost", "0.00")),
                    "cost_delta": "0.00",
                    "currency": c_data.get("currency") or trip_context.get("base_currency", "USD"),
                    "duration_minutes": c_data.get("duration_minutes")
                }
                v_res = validate_plan(plan_repr, itinerary_item, trip_context)
                c_stat = v_res.get("status", "UNVERIFIED")
                eval_map[cid] = {
                    "status": c_stat,
                    "valid": v_res.get("valid", False),
                    "violations": v_res.get("violations", []),
                    "evidence_missing": v_res.get("evidence_missing", [])
                }
                if c_stat == "VERIFIED" and first_verified is None:
                    first_verified = cid
                elif c_stat in ("UNVERIFIED", "PARTIALLY_VERIFIED", "NEEDS_CLARIFICATION"):
                    has_unverified = True

            if first_verified is not None:
                return "FEASIBLE_EXISTS", eval_map, first_verified
            if has_unverified:
                return "UNVERIFIED", eval_map, None
            return "ALL_INFEASIBLE", eval_map, None

        def evaluate_model_response(resp_payload: Any) -> Tuple[Optional[dict], dict]:
            if not isinstance(resp_payload, dict):
                return None, {
                    "valid": False,
                    "status": "UNVERIFIED",
                    "error_type": "MALFORMED_OUTPUT",
                    "violations": ["LLM response is not a valid JSON dictionary object"]
                }

            action = resp_payload.get("action")
            if action == "NEEDS_CLARIFICATION":
                return {
                    "action": "NEEDS_CLARIFICATION",
                    "status": "NEEDS_CLARIFICATION",
                    "rationale": resp_payload.get("rationale", "Clarification requested by model"),
                    "clarification_prompt": resp_payload.get("clarification_prompt", "Could you clarify your preferences?")
                }, {"valid": True, "status": "NEEDS_CLARIFICATION", "violations": []}

            if action == "NO_FEASIBLE_CANDIDATE":
                eval_state, eval_map, verified_id = verify_all_candidates_infeasible()
                if eval_state == "FEASIBLE_EXISTS":
                    # Model claimed infeasibility, but candidate is deterministically verified feasible!
                    return {
                        "action": "MODEL_ABSTENTION_OVERRIDDEN",
                        "status": "UNVERIFIED",
                        "error_type": "MODEL_ABSTENTION_WITH_FEASIBLE_CANDIDATE",
                        "rationale": f"Model reported NO_FEASIBLE_CANDIDATE, but candidate '{verified_id}' was deterministically verified feasible.",
                        "candidate_evaluations": eval_map
                    }, {"valid": False, "status": "UNVERIFIED", "violations": [f"Model abstained despite feasible candidate '{verified_id}' in candidate set"]}

                elif eval_state == "UNVERIFIED":
                    return {
                        "action": "NO_FEASIBLE_CANDIDATE",
                        "status": "UNVERIFIED",
                        "error_type": "INSUFFICIENT_CANDIDATE_EVIDENCE",
                        "rationale": "Model reported NO_FEASIBLE_CANDIDATE; candidate feasibility cannot be confirmed due to unverified evidence.",
                        "candidate_evaluations": eval_map
                    }, {"valid": True, "status": "UNVERIFIED", "violations": []}

                else:
                    return {
                        "action": "NO_FEASIBLE_CANDIDATE",
                        "status": "INFEASIBLE",
                        "error_type": "ALL_CANDIDATES_INFEASIBLE",
                        "rationale": "All eligible candidates in the evaluated set were deterministically verified to be infeasible.",
                        "candidate_evaluations": eval_map
                    }, {"valid": True, "status": "INFEASIBLE", "violations": []}

            # Candidate selection path
            sel_id = resp_payload.get("entity_id")
            if not sel_id or sel_id not in eligible_ids:
                return None, {
                    "valid": False,
                    "status": "BLOCKED",
                    "error_type": "OUT_OF_SET_CANDIDATE",
                    "violations": [f"Selected entity_id '{sel_id}' does not belong to the shown eligible candidate set"]
                }

            cand_rec = candidates_by_id[sel_id]

            # Derive authoritative facts from the catalog record
            cand_title = cand_rec.get("title") or cand_rec.get("name") or "Compromise Activity"
            cand_entity_type = cand_rec.get("entity_type", "poi")
            cand_item_type = cand_rec.get("item_type", "poi")
            cand_currency = cand_rec.get("currency") or trip_context.get("base_currency")
            cand_duration = cand_rec.get("duration_minutes")

            cand_cost_raw = cand_rec.get("cost")
            if cand_cost_raw is None:
                return None, {
                    "valid": False,
                    "status": "UNVERIFIED",
                    "error_type": "INCOMPLETE_CANDIDATE_PRICE",
                    "violations": [f"Authoritative catalog cost is missing for selected candidate '{sel_id}'"]
                }

            try:
                cand_cost_dec = Decimal(str(cand_cost_raw))
            except (InvalidOperation, ValueError):
                return None, {
                    "valid": False,
                    "status": "UNVERIFIED",
                    "error_type": "INVALID_PRICE_FORMAT",
                    "violations": [f"Authoritative cost '{cand_cost_raw}' cannot be parsed as Decimal"]
                }

            # Authoritative cost delta calculation
            if baseline_cost_dec is None:
                return None, {
                    "valid": False,
                    "status": "UNVERIFIED",
                    "error_type": "INCOMPLETE_BASELINE_PRICE",
                    "violations": ["Baseline proposal cost is missing; deterministic cost_delta cannot be derived"]
                }

            if baseline_currency and cand_currency and baseline_currency != cand_currency:
                return None, {
                    "valid": False,
                    "status": "UNVERIFIED",
                    "error_type": "CURRENCY_MISMATCH",
                    "violations": [f"Currency mismatch between baseline ({baseline_currency}) and candidate ({cand_currency})"]
                }

            cost_delta_dec = cand_cost_dec - baseline_cost_dec
            cost_delta_str = f"{cost_delta_dec:.2f}"

            model_rationale = str(resp_payload.get("rationale", "")).strip()

            blended_dict = {
                "title": cand_title,
                "candidate_title": cand_title,
                "rationale": model_rationale,
                "entity_type": cand_entity_type,
                "item_type": cand_item_type,
                "entity_id": sel_id,
                "cost": str(cand_cost_dec),
                "cost_delta": cost_delta_str,
                "currency": cand_currency,
                "duration_minutes": cand_duration
            }

            # Pass through deterministic feasibility validation
            val_result = validate_plan(blended_dict, itinerary_item, trip_context)
            return blended_dict, val_result

        # Attempt 1
        llm_resp1: LLMResponse = self.llm.call(
            system_prompt=BLEND_SYSTEM_PROMPT,
            user_message=user_message,
            expect_json=True
        )

        # Technical failure handling: do NOT retry technical errors; preserve baseline immediately
        if not llm_resp1.success:
            return {
                "action": "BLENDED_PLAN_FAILED",
                "blended_plan": None,
                "preserved_baseline_proposal_id": baseline_id,
                "status": "UNVERIFIED",
                "error_type": llm_resp1.error_type or "PROVIDER_FAILURE",
                "violations": [f"LLM provider error: {llm_resp1.error_message}"],
                "error": f"LLM provider technical failure: {llm_resp1.error_type}",
                "current_round": current_round,
                "constraint_validation": "TECHNICAL_FAILURE"
            }

        processed, validation = evaluate_model_response(llm_resp1.parsed_json)

        # Check for non-selection typed outcomes
        if processed and processed.get("action") in ("NEEDS_CLARIFICATION", "NO_FEASIBLE_CANDIDATE", "MODEL_ABSTENTION_OVERRIDDEN"):
            return {
                "action": processed["action"],
                "blended_plan": None,
                "preserved_baseline_proposal_id": baseline_id,
                "status": processed["status"],
                "rationale": processed.get("rationale", ""),
                "clarification_prompt": processed.get("clarification_prompt"),
                "candidate_evaluations": processed.get("candidate_evaluations"),
                "current_round": current_round,
                "constraint_validation": "TYPED_OUTCOME"
            }

        # Attempt 2 (Permitted single candidate repair retry if validation or selection failed)
        if not validation.get("valid", False):
            violations_text = "; ".join(validation.get("violations", ["Validation failed"]))
            retry_message = user_message + f"\n\nPrevious attempt failed: {violations_text}. Select a valid ID from the eligible list and provide a grounded rationale."
            llm_resp2: LLMResponse = self.llm.call(
                system_prompt=BLEND_SYSTEM_PROMPT,
                user_message=retry_message,
                expect_json=True
            )

            if not llm_resp2.success:
                return {
                    "action": "BLENDED_PLAN_FAILED",
                    "blended_plan": None,
                    "preserved_baseline_proposal_id": baseline_id,
                    "status": "UNVERIFIED",
                    "error_type": llm_resp2.error_type or "PROVIDER_FAILURE",
                    "violations": [f"Retry LLM provider error: {llm_resp2.error_message}"],
                    "error": f"LLM provider technical failure on retry: {llm_resp2.error_type}",
                    "current_round": current_round,
                    "constraint_validation": "TECHNICAL_FAILURE"
                }

            processed_retry, validation2 = evaluate_model_response(llm_resp2.parsed_json)
            if processed_retry and processed_retry.get("action") in ("NEEDS_CLARIFICATION", "NO_FEASIBLE_CANDIDATE", "MODEL_ABSTENTION_OVERRIDDEN"):
                return {
                    "action": processed_retry["action"],
                    "blended_plan": None,
                    "preserved_baseline_proposal_id": baseline_id,
                    "status": processed_retry["status"],
                    "rationale": processed_retry.get("rationale", ""),
                    "clarification_prompt": processed_retry.get("clarification_prompt"),
                    "candidate_evaluations": processed_retry.get("candidate_evaluations"),
                    "current_round": current_round,
                    "constraint_validation": "TYPED_OUTCOME"
                }

            if not validation2.get("valid", False):
                final_status = validation2.get("status", "UNVERIFIED")
                return {
                    "action": "BLENDED_PLAN_FAILED",
                    "blended_plan": None,
                    "preserved_baseline_proposal_id": baseline_id,
                    "status": final_status,
                    "error_type": validation2.get("error_type", final_status),
                    "violations": validation2.get("violations", []),
                    "error": f"Blended plan candidate generation failed validation: {validation2.get('error_type', final_status)}",
                    "current_round": current_round,
                    "constraint_validation": "ATTEMPTS_EXHAUSTED"
                }
            processed = processed_retry
            constraint_status = "REGENERATED_ONCE"
        else:
            constraint_status = "PASSED"

        return {
            "action": "BLENDED",
            "blended_plan": processed,
            "proposal_payload": {
                "title": processed["title"],
                "candidate_title": processed["candidate_title"],
                "rationale": processed.get("rationale", ""),
                "entity_type": processed.get("entity_type", "poi"),
                "entity_id": processed["entity_id"],
                "cost_delta": processed["cost_delta"],
                "currency": processed["currency"]
            },
            "current_round": current_round,
            "constraint_validation": constraint_status,
            "status": "VERIFIED"
        }

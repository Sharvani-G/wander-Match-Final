"""
Branch Grouping and Partition Validation Engine.
Clusters dissenting holdout members into distinct proposed parallel partitions.
Enforces strict membership conservation, disjointness, deterministic validation,
and member constraint compatibility across candidate inventory.
Never creates authoritative branches or auto-finalized activities on technical model failure.
"""
from typing import List, Dict, Any, Optional, Set, Tuple
from decimal import Decimal, InvalidOperation

from backend.app.ai.llm_client import ILLMClient, OllamaOpenAIAdapter, LLMResponse
from backend.app.ai.feasibility_validator import validate_plan
from backend.app.ai.schemas import validate_constraint_data
from backend.app.services.contracts import PartitionValidationError

BRANCH_GROUPING_SYSTEM_PROMPT = """You are a travel preference clustering assistant.

You receive a list of group members who voted NO on a proposed travel activity and their stated objections.
Your job: Group these members into proposed sub-group tracks based on genuinely distinct, incompatible preferences.

RULES:
1. Create tracks only for genuinely distinct preferences (e.g. active outdoor vs relaxed indoor).
2. Merge compatible preferences into the SAME track (e.g. "art museum" and "historical temple" are cultural activities).
3. Every holdout member from the input MUST be assigned to exactly ONE track. Do NOT omit any member, and do NOT invent new members.
4. Each track must have a concise title and rationale.
5. Entity selection: Set `entity_id: null` and `entity_type: null` unless selecting an exact verified candidate ID from the provided inventory. Never invent IDs.
6. This output is a non-binding proposal. You do NOT have authority to commit or finalize branches.

Respond ONLY with a JSON object in this exact format:
{
  "branches": [
    {
      "title": "Track title",
      "rationale": "Why this group was formed",
      "entity_type": null,
      "entity_id": null,
      "member_user_ids": ["usr_abc", "usr_def"]
    }
  ]
}"""

def validate_partition(holdout_user_ids: Set[str], branches: List[Dict[str, Any]]) -> None:
    """
    Validates mathematical partition properties:
    1. Completeness: Union of branch members == holdout_user_ids
    2. Disjointness: Intersection of any two branches is empty
    3. No invented members: No outsider users
    4. Non-empty branches: Every branch has at least one member
    Raises PartitionValidationError if violated.
    """
    if not holdout_user_ids:
        if branches:
            raise PartitionValidationError("Empty holdouts set cannot produce non-empty branches")
        return

    seen_users: Set[str] = set()

    for idx, b in enumerate(branches):
        members = b.get("member_user_ids", [])
        if not members:
            raise PartitionValidationError(f"Branch at index {idx} ('{b.get('title')}') has no members")

        for u in members:
            if u not in holdout_user_ids:
                raise PartitionValidationError(f"Branch at index {idx} contains outsider/invented user '{u}'")
            if u in seen_users:
                raise PartitionValidationError(f"User '{u}' is assigned to multiple branches (disjointness violated)")
            seen_users.add(u)

    missing = holdout_user_ids - seen_users
    if missing:
        raise PartitionValidationError(f"Holdout users missing from branch partition: {sorted(missing)}")


def check_pairwise_constraint_contradictions(constraints: List[Dict[str, Any]]) -> Tuple[bool, str]:
    """
    Checks for direct pairwise hard constraint contradictions between members in a branch.
    Returns (has_contradiction, explanation).
    """
    # Check SCHEDULE_TIMING conflicts
    before_times = []
    after_times = []
    max_budget = None
    min_budget = None

    for c in constraints:
        if not isinstance(c, dict):
            continue
        c_domain = str(c.get("domain") or c.get("constraint_type", "")).upper()
        op = str(c.get("operator", "")).upper()
        val = c.get("value")

        if c_domain == "SCHEDULE_TIMING":
            if op == "BEFORE" and val:
                before_times.append(str(val))
            elif op == "AFTER" and val:
                after_times.append(str(val))
        elif c_domain == "BUDGET":
            if val is not None:
                try:
                    dec_val = Decimal(str(val))
                    if op in ("LESS_THAN", "LESS_THAN_OR_EQUAL"):
                        if max_budget is None or dec_val < max_budget:
                            max_budget = dec_val
                    elif op in ("GREATER_THAN", "GREATER_THAN_OR_EQUAL"):
                        if min_budget is None or dec_val > min_budget:
                            min_budget = dec_val
                except (InvalidOperation, ValueError):
                    pass

    # Compare before and after times
    for bt in before_times:
        for at in after_times:
            if bt <= at:
                return True, f"Conflicting schedule timing constraints: BEFORE {bt} vs AFTER {at}"

    # Compare budget
    if max_budget is not None and min_budget is not None and max_budget < min_budget:
        return True, f"Conflicting budget constraints: maximum {max_budget} is less than required minimum {min_budget}"

    return False, ""


def check_branch_compatibility(
    branch_members: List[str],
    entity_id: Optional[str],
    activity_grounding: str,
    itinerary_item: dict,
    trip_context: dict,
    holdout_members: List[dict]
) -> Tuple[str, List[str]]:
    """
    Evaluates hard constraint compatibility for members assigned to a proposed branch.
    Returns (compatibility_status, incompatibility_reasons).
    Status is one of: VERIFIED_COMPATIBLE, INCOMPATIBLE, UNVERIFIED.
    """
    if not branch_members:
        return "NOT_APPLICABLE", ["Branch has no members"]

    if activity_grounding == "UNGROUNDED_ENTITY":
        return "UNVERIFIED", [f"Model specified ungrounded entity_id '{entity_id}' not found in eligible candidate inventory"]

    # Gather and validate all constraints for members of this branch
    branch_constraints: List[Dict[str, Any]] = []
    branch_members_set = set(branch_members)

    for hm in holdout_members:
        uid = hm.get("user_id")
        if uid in branch_members_set:
            raw_c_list = hm.get("constraints") or hm.get("extracted_constraints") or []
            if isinstance(raw_c_list, list):
                for c in raw_c_list:
                    norm_c, err = validate_constraint_data(c)
                    if err is not None:
                        return "UNVERIFIED", [f"Member '{uid}' has malformed constraint evidence: {err}"]
                    branch_constraints.append(norm_c)

    mem_c = trip_context.get("member_constraints", {})
    if isinstance(mem_c, dict):
        for uid in branch_members:
            if uid in mem_c and isinstance(mem_c[uid], list):
                for c in mem_c[uid]:
                    norm_c, err = validate_constraint_data(c)
                    if err is not None:
                        return "UNVERIFIED", [f"Member '{uid}' has malformed constraint evidence: {err}"]
                    branch_constraints.append(norm_c)

    tc = trip_context.get("traveler_constraints", [])
    if isinstance(tc, dict):
        for uid in branch_members:
            if uid in tc and isinstance(tc[uid], list):
                for c in tc[uid]:
                    norm_c, err = validate_constraint_data(c)
                    if err is not None:
                        return "UNVERIFIED", [f"Member '{uid}' has malformed constraint evidence: {err}"]
                    branch_constraints.append(norm_c)
    elif isinstance(tc, list):
        for c in tc:
            c_uid = (c.get("traveler_user_id") or c.get("user_id") or c.get("member_user_id")) if isinstance(c, dict) else (c.traveler_user_id if hasattr(c, "traveler_user_id") else None)
            if not c_uid:
                # Unknown attribution: do NOT guess or apply to all branches!
                continue
            if c_uid in branch_members_set:
                norm_c, err = validate_constraint_data(c)
                if err is not None:
                    return "UNVERIFIED", [f"Member '{c_uid}' has malformed constraint evidence: {err}"]
                branch_constraints.append(norm_c)

    # Collect candidate catalog
    candidates_dict: Dict[str, Any] = {}
    raw_candidates = trip_context.get("trusted_catalog_candidates")
    if isinstance(raw_candidates, dict):
        candidates_dict = raw_candidates
    elif isinstance(raw_candidates, list):
        for c in raw_candidates:
            if isinstance(c, dict) and c.get("entity_id"):
                candidates_dict[c["entity_id"]] = c

    # Case 1: Specific grounded entity was requested
    if entity_id:
        if entity_id not in candidates_dict:
            return "UNVERIFIED", [f"Candidate details for '{entity_id}' missing from trusted_catalog_candidates"]
        cand = candidates_dict[entity_id]
        cand_plan = {
            "title": cand.get("title") or cand.get("name") or "Track Activity",
            "entity_type": cand.get("entity_type", "poi"),
            "item_type": cand.get("item_type", "poi"),
            "entity_id": entity_id,
            "cost": str(cand.get("cost", "0.00")),
            "currency": cand.get("currency") or trip_context.get("base_currency", "USD"),
            "duration_minutes": cand.get("duration_minutes")
        }
        sub_ctx = dict(trip_context)
        sub_ctx["traveler_constraints"] = branch_constraints
        v_res = validate_plan(cand_plan, itinerary_item, sub_ctx)
        if v_res.get("valid", False) and v_res.get("status") == "VERIFIED":
            return "VERIFIED_COMPATIBLE", []
        elif v_res.get("status") in ("INFEASIBLE", "BLOCKED"):
            return "INCOMPATIBLE", v_res.get("violations", ["Selected entity violates member hard constraints"])
        else:
            return "UNVERIFIED", v_res.get("evidence_missing", ["Candidate feasibility unverified against member constraints"])

    # Case 2: Abstract track (entity_id is None)
    if candidates_dict:
        # Check if ANY candidate in catalog satisfies the joint constraints of this branch
        any_verified = False
        any_unverified = False
        all_violations = []

        for cid, cand in candidates_dict.items():
            cand_plan = {
                "title": cand.get("title") or cand.get("name") or "Track Activity",
                "entity_type": cand.get("entity_type", "poi"),
                "item_type": cand.get("item_type", "poi"),
                "entity_id": cid,
                "cost": str(cand.get("cost", "0.00")),
                "currency": cand.get("currency") or trip_context.get("base_currency", "USD"),
                "duration_minutes": cand.get("duration_minutes")
            }
            sub_ctx = dict(trip_context)
            sub_ctx["traveler_constraints"] = branch_constraints
            v_res = validate_plan(cand_plan, itinerary_item, sub_ctx)
            if v_res.get("valid", False) and v_res.get("status") == "VERIFIED":
                any_verified = True
                break
            elif v_res.get("status") == "UNVERIFIED":
                any_unverified = True
            else:
                all_violations.extend(v_res.get("violations", []))

        if any_verified:
            return "VERIFIED_COMPATIBLE", []
        elif any_unverified:
            return "UNVERIFIED", ["Candidates in pool cannot be verified due to missing evidence"]
        else:
            return "INCOMPATIBLE", [f"No candidate in pool satisfies branch constraints: {'; '.join(sorted(set(all_violations))[:3])}"]

    # Case 3: No catalog candidates provided (Nonempty group with no candidate catalog cannot be verified)
    has_contra, contra_msg = check_pairwise_constraint_contradictions(branch_constraints)
    if has_contra:
        return "INCOMPATIBLE", [contra_msg]
    return "UNVERIFIED", ["No candidate evidence or activity catalog provided to verify branch compatibility"]


class BranchGroupingService:
    """
    Proposes non-binding holdout partitions based on objection clustering.
    All proposed groupings require Phase 4 orchestrator authority and validation.
    On model failure or invalid partition, returns an explicit unverified outcome;
    never fabricates singleton branches or auto-finalized activities.
    """
    def __init__(self, llm_client: Optional[ILLMClient] = None):
        self.llm = llm_client or OllamaOpenAIAdapter()

    def group_into_branches(
        self,
        holdout_members: List[dict],
        itinerary_item: dict,
        trip_context: dict,
        eligible_candidate_ids: Optional[Set[str]] = None
    ) -> Dict[str, Any]:
        """
        Groups dissenting members into a proposed partition.
        Returns a non-binding proposal ('action': 'PROPOSED_PARTITION') on valid clustering.
        Returns 'action': 'GROUPING_FAILED' on technical or partition validation failure.
        """
        if not holdout_members:
            return {
                "action": "NO_OP",
                "status": "NOT_APPLICABLE",
                "membership_valid": True,
                "compatibility_status": "NOT_APPLICABLE",
                "error_type": None,
                "error_message": "No holdout members to partition",
                "branches": [],
                "proposed_partition": None
            }

        holdout_uids = {h.get("user_id") for h in holdout_members if h.get("user_id")}
        if not holdout_uids or len(holdout_uids) != len(holdout_members):
            return {
                "action": "GROUPING_FAILED",
                "status": "UNVERIFIED",
                "membership_valid": False,
                "compatibility_status": "UNVERIFIED",
                "error_type": "INVALID_MEMBERSHIP",
                "error_message": "Holdout members list contains missing or duplicate user IDs",
                "branches": [],
                "proposed_partition": None
            }

        # Build prompt for LLM clustering
        member_lines = []
        for h in holdout_members:
            uid = h.get("user_id")
            comment = str(h.get("comment", "")).replace("<", "&lt;").replace(">", "&gt;")
            sugg = str(h.get("suggestion", "")).replace("<", "&lt;").replace(">", "&gt;")
            member_lines.append(f"- Member ID: {uid} | Comment: \"{comment}\" | Suggestion: \"{sugg}\"")
        members_text = "\n".join(member_lines)

        user_message = f"""
Itinerary Item: "{itinerary_item.get('title', 'Slot')}"
Destination: {trip_context.get('destination_city', 'Unknown')}

Holdout Members and Their Preferences:
{members_text}

Task: Propose a valid partition of these members into cohesive interest tracks.
Every member must be in exactly one track.
"""

        resp: LLMResponse = self.llm.call(
            system_prompt=BRANCH_GROUPING_SYSTEM_PROMPT,
            user_message=user_message,
            expect_json=True
        )

        if not resp.success:
            return {
                "action": "GROUPING_FAILED",
                "status": "UNVERIFIED",
                "membership_valid": False,
                "compatibility_status": "UNVERIFIED",
                "error_type": resp.error_type or "PROVIDER_FAILURE",
                "error_message": f"LLM clustering call failed: {resp.error_message}",
                "branches": [],
                "proposed_partition": None
            }

        if not resp.parsed_json or "branches" not in resp.parsed_json or not isinstance(resp.parsed_json["branches"], list):
            return {
                "action": "GROUPING_FAILED",
                "status": "UNVERIFIED",
                "membership_valid": False,
                "compatibility_status": "UNVERIFIED",
                "error_type": "MALFORMED_OUTPUT",
                "error_message": "Model returned invalid JSON structure lacking 'branches' list",
                "branches": [],
                "proposed_partition": None
            }

        raw_branches = resp.parsed_json["branches"]
        cleaned_branches = []

        allowed_entity_ids = set(eligible_candidate_ids) if eligible_candidate_ids is not None else set()
        if not allowed_entity_ids and "trusted_catalog_candidates" in trip_context:
            tc_cand = trip_context["trusted_catalog_candidates"]
            if isinstance(tc_cand, dict):
                allowed_entity_ids = set(tc_cand.keys())
            elif isinstance(tc_cand, list):
                allowed_entity_ids = {c.get("entity_id") for c in tc_cand if isinstance(c, dict) and c.get("entity_id")}

        for b in raw_branches:
            if not isinstance(b, dict):
                continue
            m_ids = b.get("member_user_ids", [])
            if not isinstance(m_ids, list):
                continue
            clean_m_ids = [str(m).strip() for m in m_ids if str(m).strip()]
            if not clean_m_ids:
                continue

            # Ground entity_id if provided; never quietly mutate ungrounded entity IDs to None
            ent_id = b.get("entity_id")
            ent_type = b.get("entity_type")
            if ent_id:
                if ent_id in allowed_entity_ids:
                    activity_grounding = "GROUNDED"
                else:
                    activity_grounding = "UNGROUNDED_ENTITY"
            else:
                activity_grounding = "UNBOUND_TRACK"

            branch_compat, incompat_reasons = check_branch_compatibility(
                branch_members=clean_m_ids,
                entity_id=ent_id,
                activity_grounding=activity_grounding,
                itinerary_item=itinerary_item,
                trip_context=trip_context,
                holdout_members=holdout_members
            )

            cleaned_branches.append({
                "title": str(b.get("title", "Proposed Sub-Group Track")).strip(),
                "rationale": str(b.get("rationale", "")).strip(),
                "entity_type": ent_type,
                "entity_id": ent_id,
                "member_user_ids": clean_m_ids,
                "membership_valid": True,
                "activity_grounding": activity_grounding,
                "compatibility_status": branch_compat,
                "incompatibility_reasons": incompat_reasons,
                "auto_finalized": False  # Phase 3 never auto-finalizes branches
            })

        # Validate mathematical partition properties
        try:
            validate_partition(holdout_uids, cleaned_branches)
        except PartitionValidationError as pve:
            return {
                "action": "GROUPING_FAILED",
                "status": "UNVERIFIED",
                "membership_valid": False,
                "compatibility_status": "UNVERIFIED",
                "error_type": "PARTITION_INVALID",
                "error_message": f"Proposed partition failed mathematical validation: {str(pve)}",
                "branches": [],
                "proposed_partition": None
            }

        # Derive overall compatibility
        if any(b["compatibility_status"] == "INCOMPATIBLE" for b in cleaned_branches):
            overall_compatibility = "INCOMPATIBLE"
        elif any(b["compatibility_status"] == "UNVERIFIED" for b in cleaned_branches):
            overall_compatibility = "UNVERIFIED"
        else:
            overall_compatibility = "VERIFIED_COMPATIBLE"

        return {
            "action": "PROPOSED_PARTITION",
            "status": "PROPOSED",
            "membership_valid": True,
            "compatibility_status": overall_compatibility,
            "error_type": None,
            "error_message": None,
            "branches": cleaned_branches,
            "proposed_partition": {
                "total_tracks": len(cleaned_branches),
                "member_count": len(holdout_uids),
                "membership_valid": True,
                "compatibility_status": overall_compatibility,
                "tracks": cleaned_branches
            }
        }


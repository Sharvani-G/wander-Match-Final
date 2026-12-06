"""
Authoritative Deterministic Hard Constraint & Schedule Feasibility Validator.
Evaluates candidate feasibility using pure deterministic mathematics, dated interval arithmetic,
road network transit evidence, and traveler hard constraints (dietary, mobility, budget, schedule).
Zero LLM dependencies. Fail-closed: missing evidence or malformed constraints cannot produce VERIFIED.
"""
import re
from datetime import datetime, timezone, timedelta, date, time
from decimal import Decimal, InvalidOperation
from typing import Dict, Any, List, Optional
try:
    from zoneinfo import ZoneInfo
except ImportError:
    from backports.zoneinfo import ZoneInfo

from backend.app.ai.schemas import (
    LEGAL_ITEM_TYPES,
    LEGAL_CATALOG_ENTITY_TYPES,
    ValidationResult,
    FeasibilityStatus,
    ConstraintType,
    ConstraintDomain,
    SUPPORTED_CONSTRAINT_OPERATORS,
    validate_constraint_data
)

def validate_plan(blended_plan: dict, itinerary_item: dict, trip_context: dict) -> dict:
    """
    Authoritative Hard Constraint & Feasibility Validator (Deterministic; No LLM dependency).

    SEVEN SEQUENTIAL EVALUATION STAGES:
      Stage 1: Parse & Types (fail-closed typing, strict decimal format, no silent defaults)
      Stage 2: Structural & Reference Validation (enums, catalog existence)
      Stage 3: Slot-Specific Requirements & Full Route Context Binding
      Stage 4: Temporal & Timezone Evaluation (dated intervals, local hours, overnight shifts)
      Stage 5: Physical Feasibility Inequality & Next Commitment Reachability
      Stage 6: Traveler Hard Constraints & Budget Evaluation (dietary, mobility, budget, schedule)
      Stage 7: Canonical Multi-State Typed Outcome Synthesis
    """
    violations: List[str] = []
    evidence_missing: List[str] = []
    constraint_outcomes: Dict[str, Any] = {}

    bound_evidence = None
    t_outbound = None
    t_return = None
    act_duration = None
    b_arr = None
    b_dep = None
    slot_duration_minutes = None
    visit_start = None
    visit_end = None
    venue_tz = None

    venue_hours_status = "NOT_APPLICABLE"
    routing_status = "NOT_APPLICABLE"
    catalog_record = None

    # -------------------------------------------------------------
    # STAGE 1: Parse & Types (Fail-Closed Input Contracts)
    # -------------------------------------------------------------
    if not isinstance(blended_plan, dict) or not isinstance(itinerary_item, dict) or not isinstance(trip_context, dict):
        return {
            "valid": False,
            "status": "UNVERIFIED",
            "violations": ["Invalid input contracts: blended_plan, itinerary_item, and trip_context must be dictionaries"],
            "evidence_summary": {"error_type": "TYPE_CONTRACT_VIOLATION"}
        }

    # Lexical monetary validation: ^-?\d+(\.\d{1,2})?$ (rejects exponents 1e2 and >2 decimals)
    cost_delta_raw = blended_plan.get("cost_delta")
    if cost_delta_raw is not None:
        cost_str = str(cost_delta_raw).strip()
        if not re.match(r"^-?\d+(\.\d{1,2})?$", cost_str):
            violations.append(f"cost_delta '{cost_delta_raw}' violates lexical currency format (scientific notation and >2 decimals prohibited)")
        else:
            try:
                cost_dec = Decimal(cost_str)
                if not cost_dec.is_finite():
                    violations.append(f"cost_delta '{cost_delta_raw}' is non-finite (NaN or Infinity prohibited)")
            except (InvalidOperation, ValueError, TypeError):
                violations.append(f"cost_delta '{cost_delta_raw}' cannot be parsed as a valid Decimal")

    # Currency validation: required, no silent USD defaulting
    currency = blended_plan.get("currency")
    expected_currency = trip_context.get("base_currency") or itinerary_item.get("currency")
    if not currency:
        violations.append("Missing required currency on candidate proposal; silent USD defaulting prohibited")
    elif expected_currency and currency != expected_currency:
        violations.append(f"Currency mismatch: candidate '{currency}' != authoritative base currency '{expected_currency}'")

    # -------------------------------------------------------------
    # STAGE 2: Structural & Reference Validation
    # -------------------------------------------------------------
    item_type = blended_plan.get("item_type") or itinerary_item.get("item_type")
    if not item_type:
        violations.append("Missing item_type: candidate and itinerary item lack an item_type")
    elif item_type not in LEGAL_ITEM_TYPES:
        violations.append(f"Invalid slot item_type: '{item_type}'. Must be one of {sorted(LEGAL_ITEM_TYPES)}")

    entity_type = blended_plan.get("entity_type")
    if entity_type and entity_type not in LEGAL_CATALOG_ENTITY_TYPES:
        violations.append(f"Invalid catalog entity_type: '{entity_type}'. Must be one of {sorted(LEGAL_CATALOG_ENTITY_TYPES)}")

    candidate_title = blended_plan.get("title") or blended_plan.get("candidate_title", "")
    if not str(candidate_title).strip():
        violations.append("Candidate title is missing or blank (must provide 'title' or 'candidate_title')")

    entity_id = blended_plan.get("entity_id")
    trusted_catalog = trip_context.get("trusted_catalog_candidates") or {}

    # Entity reference check against authoritative catalog
    if entity_id:
        catalog_record = trusted_catalog.get(entity_id)
        if catalog_record is None:
            violations.append(f"Unknown catalog entity_id '{entity_id}': does not exist in trusted catalog")
            return {
                "valid": False,
                "status": "BLOCKED",
                "violations": violations,
                "evidence_summary": {
                    "entity_id": entity_id,
                    "catalog_verified": False,
                    "routing_bound": False,
                    "venue_hours_status": "UNKNOWN_ENTITY",
                    "evidence_missing": [f"Catalog entity '{entity_id}' not found"],
                }
            }

    # -------------------------------------------------------------
    # STAGE 3: Slot-Specific Requirements & Full Route Context Binding
    # -------------------------------------------------------------
    local_trip_date = trip_context.get("trip_date")
    expected_origin = trip_context.get("current_location")
    expected_destination = trip_context.get("next_location") or expected_origin

    is_stationary = (item_type in ["free", "meal"] and not entity_id)
    is_transit = (item_type == "transfer")
    is_flight = (item_type == "flight")
    is_guide = (item_type == "guide")
    is_venue_activity = (item_type in ["poi", "hotel", "event", "package"] or (item_type in ["meal", "free"] and entity_id))

    if is_stationary:
        routing_status = "NOT_APPLICABLE"
        venue_hours_status = "NOT_APPLICABLE"
        t_outbound = 0
        t_return = 0
        b_arr = 0
        b_dep = 0
    elif is_transit:
        venue_hours_status = "NOT_APPLICABLE"
        routing_map = trip_context.get("bound_routing_evidence") or {}
        bound_evidence = routing_map.get(entity_id or "transfer_route")
        if not bound_evidence:
            evidence_missing.append(f"Transit route evidence missing for transfer '{item_type}'")
            routing_status = "NO_ROUTE_FOUND"
        else:
            t_outbound = bound_evidence.get("outbound_minutes")
            t_return = 0
            b_arr = 0
            b_dep = 0
            routing_status = "ROUTE_VERIFIED" if (t_outbound is not None and t_outbound >= 0) else "ROUTE_INCOMPLETE"
    elif is_flight:
        venue_hours_status = "NOT_APPLICABLE"
        routing_status = "NOT_APPLICABLE"
        t_outbound = 0
        t_return = 0
        b_arr = 0
        b_dep = 0
        flight_evidence = trip_context.get("flight_evidence") or (catalog_record.get("flight_evidence") if catalog_record else None)
        if not flight_evidence:
            evidence_missing.append(f"Flight schedule/ticket evidence missing for '{entity_id}'")
    elif is_guide:
        venue_hours_status = "NOT_APPLICABLE"
        routing_status = "NOT_APPLICABLE"
        t_outbound = 0
        t_return = 0
        b_arr = 0
        b_dep = 0
        if catalog_record and catalog_record.get("status") != "active":
            violations.append(f"Tour guide '{entity_id}' is not confirmed active")
    elif entity_id:
        routing_map = trip_context.get("bound_routing_evidence") or {}
        bound_evidence = routing_map.get(entity_id)

        if not bound_evidence:
            evidence_missing.append(f"Bound road-routing transit evidence missing for entity '{entity_id}'")
            routing_status = "NO_ROUTE_FOUND"
        else:
            ev_date = bound_evidence.get("date")
            ev_origin = bound_evidence.get("origin_location")
            ev_dest = bound_evidence.get("destination_location")
            ev_stale = bound_evidence.get("is_stale")
            ev_failed = bound_evidence.get("provider_failed", False)

            if not ev_date or not ev_origin or not ev_dest or ev_stale is None:
                evidence_missing.append(f"Routing evidence for entity '{entity_id}' has incomplete context bindings (date/origin/destination/freshness missing)")
                routing_status = "ROUTE_INCOMPLETE"
            elif ev_failed:
                evidence_missing.append(f"Routing provider failed for entity '{entity_id}'")
                routing_status = "ROUTING_PROVIDER_FAILED"
            elif ev_stale is True:
                evidence_missing.append(f"Routing evidence for entity '{entity_id}' is stale (exceeds freshness TTL)")
                routing_status = "ROUTE_EVIDENCE_STALE"
            elif (local_trip_date and ev_date != local_trip_date) or \
                 (expected_origin and ev_origin != expected_origin) or \
                 (expected_destination and ev_dest != expected_destination):
                evidence_missing.append(
                    f"Routing evidence context mismatch for '{entity_id}': "
                    f"date '{ev_date}' vs '{local_trip_date}', origin '{ev_origin}' vs '{expected_origin}', "
                    f"destination '{ev_dest}' vs '{expected_destination}'"
                )
                routing_status = "ROUTE_MISMATCHED_CONTEXT"
            else:
                t_outbound = bound_evidence.get("outbound_minutes")
                t_return = bound_evidence.get("return_minutes")
                if t_outbound is None or t_return is None:
                    evidence_missing.append(f"Incomplete routing evidence for entity '{entity_id}': missing outbound or return leg duration")
                    routing_status = "ROUTE_INCOMPLETE"
                elif t_outbound < 0 or t_return < 0:
                    violations.append(f"Routing evidence contains negative travel duration: outbound={t_outbound}m, return={t_return}m")
                    routing_status = "ROUTE_INVALID"
                else:
                    routing_status = "ROUTE_VERIFIED"
    else:
        evidence_missing.append("Candidate lacks entity_id; cannot bind routing or catalog evidence")
        routing_status = "MISSING_ENTITY"

    # -------------------------------------------------------------
    # STAGE 4: Temporal & Timezone Evaluation (Dated Intervals)
    # -------------------------------------------------------------
    starts_at = itinerary_item.get("starts_at")
    ends_at = itinerary_item.get("ends_at")

    if not starts_at or not ends_at:
        evidence_missing.append("Slot timestamps ('starts_at' / 'ends_at') are missing; schedule feasibility cannot be evaluated")
    else:
        is_start_dt = isinstance(starts_at, datetime)
        is_end_dt = isinstance(ends_at, datetime)

        if not is_start_dt or not is_end_dt:
            violations.append("Slot timestamps must be valid Python datetime objects")
        else:
            is_start_aware = (starts_at.tzinfo is not None and starts_at.tzinfo.utcoffset(starts_at) is not None)
            is_end_aware = (ends_at.tzinfo is not None and ends_at.tzinfo.utcoffset(ends_at) is not None)

            if is_start_aware != is_end_aware:
                evidence_missing.append("Slot timestamps have mixed timezone awareness (one aware, one naive); subtraction unsafe")
            elif not is_start_aware:
                evidence_missing.append("Slot timestamps lack explicit timezone awareness; timezone conversion unsafe")
            else:
                slot_duration_minutes = (ends_at - starts_at).total_seconds() / 60
                if slot_duration_minutes <= 0:
                    violations.append(f"Invalid slot time window: ends_at must be strictly after starts_at (duration={slot_duration_minutes}m)")

    # Timezone-Aware Venue Opening Hours Evaluation Using Dated Intervals
    if is_venue_activity and entity_id:
        operating_hours_map = trip_context.get("operating_hours") or {}
        venue_hours = operating_hours_map.get(entity_id)

        b_arr = trip_context.get("buffer_arrival_minutes")
        b_dep = trip_context.get("buffer_departure_minutes")
        act_duration = catalog_record.get("duration_minutes") if catalog_record else None

        if b_arr is None or b_dep is None:
            evidence_missing.append("Transit buffer policy (arrival/departure buffers) is missing from trip context")
        elif b_arr < 0 or b_dep < 0:
            violations.append(f"Transit buffer policy contains negative buffer: arr={b_arr}m, dep={b_dep}m")

        if not venue_hours:
            evidence_missing.append(f"Operating hours missing for venue '{entity_id}'")
            venue_hours_status = "HOURS_MISSING"
        elif venue_hours.get("is_closed") or venue_hours.get("status") == "CLOSED_REPORTED":
            violations.append(f"Venue '{entity_id}' is confirmed CLOSED on scheduled date")
            venue_hours_status = "CONFIRMED_CLOSED"
        elif venue_hours.get("status") == "PROVIDER_FAILED":
            evidence_missing.append(f"Operating hours provider failed for venue '{entity_id}'")
            venue_hours_status = "PROVIDER_FAILED"
        elif t_outbound is None or b_arr is None or act_duration is None:
            evidence_missing.append(f"Cannot evaluate opening hours for '{entity_id}' without verified transit duration and buffer policy")
            venue_hours_status = "HOURS_MISSING"
        else:
            tz_str = venue_hours.get("timezone")
            if not tz_str:
                evidence_missing.append(f"Venue '{entity_id}' missing declared timezone; timezone-aware hours evaluation cannot proceed")
                venue_hours_status = "TIMEZONE_AMBIGUOUS"
            else:
                try:
                    venue_tz = ZoneInfo(tz_str)
                except Exception:
                    evidence_missing.append(f"Venue '{entity_id}' has unrecognized timezone '{tz_str}'")
                    venue_hours_status = "TIMEZONE_AMBIGUOUS"
                    venue_tz = None

                if venue_tz and starts_at and isinstance(starts_at, datetime) and starts_at.tzinfo:
                    visit_start = starts_at + timedelta(minutes=t_outbound + b_arr)
                    visit_end = visit_start + timedelta(minutes=act_duration)

                    local_visit_start = visit_start.astimezone(venue_tz)
                    local_visit_end = visit_end.astimezone(venue_tz)
                    local_date = local_visit_start.date()

                    raw_intervals = venue_hours.get("intervals")
                    if not raw_intervals and venue_hours.get("open_time") and venue_hours.get("close_time"):
                        raw_intervals = [{"open": venue_hours["open_time"], "close": venue_hours["close_time"]}]

                    if not raw_intervals:
                        evidence_missing.append(f"Unsupported or missing opening interval format for venue '{entity_id}'")
                        venue_hours_status = "HOURS_MISSING"
                    else:
                        dated_intervals = []
                        for d_ref in [local_date - timedelta(days=1), local_date]:
                            for iv in raw_intervals:
                                o_str = iv.get("open")
                                c_str = iv.get("close")
                                if not o_str or not c_str:
                                    continue
                                try:
                                    o_h, o_m = map(int, o_str.split(":"))
                                    c_h, c_m = map(int, c_str.split(":"))
                                    iv_start = datetime.combine(d_ref, time(o_h, o_m), tzinfo=venue_tz)
                                    if (c_h, c_m) > (o_h, o_m):
                                        iv_end = datetime.combine(d_ref, time(c_h, c_m), tzinfo=venue_tz)
                                    else:
                                        iv_end = datetime.combine(d_ref + timedelta(days=1), time(c_h, c_m), tzinfo=venue_tz)
                                    dated_intervals.append((iv_start, iv_end))
                                except Exception:
                                    continue

                        is_contained = any(
                            (local_visit_start >= iv_st and local_visit_end <= iv_et)
                            for iv_st, iv_et in dated_intervals
                        )

                        if is_contained:
                            venue_hours_status = "CONFIRMED_OPEN"
                        else:
                            violations.append(
                                f"Candidate visit window ({local_visit_start.strftime('%Y-%m-%d %H:%M')} to "
                                f"{local_visit_end.strftime('%Y-%m-%d %H:%M')} {tz_str}) outside venue open intervals for '{entity_id}'"
                            )
                            venue_hours_status = "OUTSIDE_HOURS"

    # -------------------------------------------------------------
    # STAGE 5: Physical Feasibility Inequality & Next Commitment Reachability
    # -------------------------------------------------------------
    if is_venue_activity and entity_id:
        if (t_outbound is not None and t_return is not None and 
            act_duration is not None and b_arr is not None and b_dep is not None and
            slot_duration_minutes is not None):

            total_needed_minutes = t_outbound + b_arr + act_duration + b_dep + t_return
            if total_needed_minutes > slot_duration_minutes:
                violations.append(
                    f"Schedule feasibility violated for '{entity_id}': total needed duration "
                    f"({total_needed_minutes}m = outbound {t_outbound}m + arr_buf {b_arr}m + activity {act_duration}m + "
                    f"dep_buf {b_dep}m + return {t_return}m) exceeds slot window ({slot_duration_minutes}m)"
                )

            # Next fixed commitment reachability check
            next_comm = trip_context.get("next_fixed_commitment")
            if next_comm and isinstance(next_comm, dict):
                next_start = next_comm.get("starts_at")
                if isinstance(next_start, datetime) and starts_at and isinstance(starts_at, datetime):
                    slot_finish_time = starts_at + timedelta(minutes=total_needed_minutes)
                    if slot_finish_time > next_start:
                        violations.append(
                            f"Next fixed commitment unreachable: activity and return transit finishes at "
                            f"{slot_finish_time.strftime('%H:%M')}, but next fixed commitment starts at {next_start.strftime('%H:%M')}"
                        )

    # -------------------------------------------------------------
    # STAGE 6: Traveler Hard Constraints & Budget Evaluation (Fail-Closed)
    # -------------------------------------------------------------
    traveler_constraints = trip_context.get("traveler_constraints") or []
    has_malformed_constraint = False

    for idx, c in enumerate(traveler_constraints):
        c_user_pre = (c.get("traveler_user_id") or c.get("user_id") or c.get("member_user_id") or f"anon_{idx}") if isinstance(c, dict) else f"anon_{idx}"
        c_dom_pre = (c.get("domain") or c.get("constraint_type") or "UNKNOWN") if isinstance(c, dict) else "UNKNOWN"
        c_id = f"{c_user_pre}_{c_dom_pre}_{idx}"

        norm_c, err = validate_constraint_data(c)
        if err is not None:
            has_malformed_constraint = True
            evidence_missing.append(f"Malformed constraint at index {idx}: {err}")
            violations.append(f"Constraint validation failed: {err}")
            constraint_outcomes[c_id] = {"status": "UNVERIFIED", "domain": str(c_dom_pre), "reason": err}
            continue

        c_type = norm_c["constraint_type"]
        domain_key = ConstraintDomain(norm_c["domain"])
        c_user = norm_c["traveler_user_id"]
        c_val = norm_c["value"]
        c_op = norm_c["operator"]
        c_id = f"{c_user}_{domain_key.value}_{idx}"

        if c_type == ConstraintType.SOFT_PREFERENCE.value:
            constraint_outcomes[c_id] = {"status": "SOFT_PREFERENCE_NOTED", "domain": domain_key.value}
            continue

        # ------------------------------------
        # Domain 1: BUDGET
        # ------------------------------------
        if domain_key == ConstraintDomain.BUDGET:
            cand_cost = catalog_record.get("cost") if catalog_record else blended_plan.get("cost")
            cand_curr = catalog_record.get("currency") if catalog_record else blended_plan.get("currency")

            if c_val is None:
                # Missing budget limit cannot be accepted fail-open
                evidence_missing.append(f"Hard budget constraint for traveler {c_user} lacks a numeric value (value is None)")
                constraint_outcomes[c_id] = {"status": "UNVERIFIED", "domain": "BUDGET", "reason": "Budget value is None"}
                continue

            try:
                limit_dec = Decimal(str(c_val))
                if not limit_dec.is_finite() or limit_dec < 0:
                    evidence_missing.append(f"Budget limit for traveler {c_user} is invalid or non-finite: '{c_val}'")
                    constraint_outcomes[c_id] = {"status": "UNVERIFIED", "domain": "BUDGET", "reason": "Non-finite or negative limit"}
                    continue
            except (InvalidOperation, ValueError):
                evidence_missing.append(f"Budget limit for traveler {c_user} cannot be parsed as Decimal: '{c_val}'")
                constraint_outcomes[c_id] = {"status": "UNVERIFIED", "domain": "BUDGET", "reason": "Unparseable budget limit"}
                continue

            if cand_cost is None:
                evidence_missing.append(f"Authoritative cost missing for '{entity_id}' to evaluate traveler budget limit")
                constraint_outcomes[c_id] = {"status": "UNVERIFIED", "domain": "BUDGET", "reason": "Missing candidate cost evidence"}
                continue

            try:
                cost_dec = Decimal(str(cand_cost))
            except (InvalidOperation, ValueError):
                evidence_missing.append(f"Candidate cost '{cand_cost}' cannot be parsed as Decimal")
                constraint_outcomes[c_id] = {"status": "UNVERIFIED", "domain": "BUDGET", "reason": "Unparseable candidate cost"}
                continue

            c_currency = norm_c.get("currency") or expected_currency
            if cand_curr and c_currency and cand_curr != c_currency:
                evidence_missing.append(f"Currency mismatch for budget check: candidate '{cand_curr}' vs traveler '{c_currency}'")
                constraint_outcomes[c_id] = {"status": "UNVERIFIED", "domain": "BUDGET", "reason": "Cross-currency budget comparison unsupported"}
                continue

            # Evaluate supported operators
            effective_op = c_op or "LESS_THAN_OR_EQUAL"
            if effective_op == "LESS_THAN_OR_EQUAL":
                is_satisfied = (cost_dec <= limit_dec)
            elif effective_op == "LESS_THAN":
                is_satisfied = (cost_dec < limit_dec)
            elif effective_op == "EQUALS":
                is_satisfied = (cost_dec == limit_dec)
            else:
                is_satisfied = False

            if is_satisfied:
                constraint_outcomes[c_id] = {"status": "SATISFIED", "domain": "BUDGET", "reason": f"Cost {cost_dec} satisfies {effective_op} {limit_dec}"}
            else:
                violations.append(f"Candidate cost {cost_dec} {cand_curr} exceeds traveler {c_user}'s hard budget limit of {limit_dec}")
                constraint_outcomes[c_id] = {"status": "VIOLATED", "domain": "BUDGET", "reason": f"Cost {cost_dec} violates {effective_op} {limit_dec}"}

        # ------------------------------------
        # Domain 2: DIETARY
        # ------------------------------------
        elif domain_key == ConstraintDomain.DIETARY:
            if not c_val or not str(c_val).strip():
                evidence_missing.append(f"Dietary restriction for traveler {c_user} lacks a specific target value")
                constraint_outcomes[c_id] = {"status": "UNVERIFIED", "domain": "DIETARY", "reason": "Missing dietary value"}
                continue

            target_diet = str(c_val).lower().strip()
            effective_op = c_op or "EQUALS"

            cand_allergens = [str(a).lower().strip() for a in catalog_record.get("allergens", [])] if catalog_record else []
            cand_allergen_free = [str(af).lower().strip() for af in catalog_record.get("allergen_free", [])] if catalog_record else []
            allergens_declared = catalog_record.get("allergens_declared", False) if catalog_record else False
            cand_diet_tags = [str(t).lower().strip() for t in catalog_record.get("dietary_tags", [])] if catalog_record else []

            if effective_op == "EXCLUDE":
                # Check confirmed presence
                has_allergen_in_tags = any(f"contains_{target_diet}" in t or f"contains {target_diet}" in t for t in cand_diet_tags)
                if target_diet in cand_allergens or has_allergen_in_tags:
                    violations.append(f"Candidate '{entity_id}' contains excluded allergen '{c_val}' restricted by traveler {c_user}")
                    constraint_outcomes[c_id] = {"status": "VIOLATED", "domain": "DIETARY", "reason": f"Contains excluded allergen {c_val}"}
                # Check confirmed absence
                elif target_diet in cand_allergen_free or f"{target_diet}_free" in cand_diet_tags:
                    constraint_outcomes[c_id] = {"status": "SATISFIED", "domain": "DIETARY", "reason": f"Catalog explicitly confirms absence of {c_val}"}
                elif allergens_declared and target_diet not in cand_allergens:
                    constraint_outcomes[c_id] = {"status": "SATISFIED", "domain": "DIETARY", "reason": f"Catalog complete allergen declaration does not contain {c_val}"}
                else:
                    # Unrelated dietary tags (e.g. vegetarian_friendly) do NOT establish absence of peanuts!
                    evidence_missing.append(f"Candidate '{entity_id}' lacks explicit allergen declaration or absence evidence for '{c_val}'; absence cannot be inferred from unrelated dietary tags")
                    constraint_outcomes[c_id] = {"status": "UNVERIFIED", "domain": "DIETARY", "reason": f"Missing explicit allergen declaration for {c_val}"}

            else:  # EQUALS or REQUIRE (e.g. vegan, halal, gluten_free)
                if not cand_diet_tags:
                    evidence_missing.append(f"Dietary restriction for traveler {c_user} ('{c_val}') cannot be verified: catalog lacks dietary evidence for '{entity_id}'")
                    constraint_outcomes[c_id] = {"status": "UNVERIFIED", "domain": "DIETARY", "reason": "Missing catalog dietary tags"}
                elif target_diet in cand_diet_tags:
                    constraint_outcomes[c_id] = {"status": "SATISFIED", "domain": "DIETARY", "reason": f"Candidate provides required dietary tag {c_val}"}
                else:
                    violations.append(f"Candidate '{entity_id}' does not satisfy traveler {c_user}'s required diet '{c_val}' (available: {sorted(cand_diet_tags)})")
                    constraint_outcomes[c_id] = {"status": "VIOLATED", "domain": "DIETARY", "reason": f"Lacks required dietary tag {c_val}"}

        # ------------------------------------
        # Domain 3: MOBILITY_PHYSICAL
        # ------------------------------------
        elif domain_key == ConstraintDomain.MOBILITY_PHYSICAL:
            if not c_val or not str(c_val).strip():
                evidence_missing.append(f"Mobility constraint for traveler {c_user} lacks a specific target value")
                constraint_outcomes[c_id] = {"status": "UNVERIFIED", "domain": "MOBILITY_PHYSICAL", "reason": "Missing mobility value"}
                continue

            target_trait = str(c_val).lower().strip()
            effective_op = c_op or "EQUALS"
            cand_access_tags = {str(t).lower().strip() for t in catalog_record.get("accessibility_tags", [])} if catalog_record else set()
            cand_demands = {str(t).lower().strip() for t in catalog_record.get("physical_demands", [])} if catalog_record else set()
            demands_declared = bool(catalog_record.get("physical_demands_declared", False)) if catalog_record else False

            # Positive accessibility requirements (EQUALS / REQUIRE)
            if effective_op in ("EQUALS", "REQUIRE"):
                if target_trait in ("wheelchair_accessible", "wheelchair", "mobility_accessible"):
                    if not catalog_record or not cand_access_tags:
                        evidence_missing.append(f"Physical/mobility restriction for traveler {c_user} ('{c_val}') cannot be verified: catalog lacks accessibility evidence for '{entity_id}'")
                        constraint_outcomes[c_id] = {"status": "UNVERIFIED", "domain": "MOBILITY_PHYSICAL", "reason": "Missing accessibility evidence"}
                    elif target_trait in cand_access_tags or ("wheelchair_accessible" in cand_access_tags and target_trait == "mobility_accessible"):
                        constraint_outcomes[c_id] = {"status": "SATISFIED", "domain": "MOBILITY_PHYSICAL", "reason": f"Candidate verified for {c_val}"}
                    else:
                        violations.append(f"Candidate '{entity_id}' is not confirmed wheelchair/mobility accessible for traveler {c_user}")
                        constraint_outcomes[c_id] = {"status": "VIOLATED", "domain": "MOBILITY_PHYSICAL", "reason": "Lacks required accessibility tag"}

                elif target_trait in ("step_free", "requires_ramp"):
                    if not catalog_record or not cand_access_tags:
                        evidence_missing.append(f"Step-free accessibility restriction for traveler {c_user} ('{c_val}') cannot be verified: catalog lacks accessibility evidence for '{entity_id}'")
                        constraint_outcomes[c_id] = {"status": "UNVERIFIED", "domain": "MOBILITY_PHYSICAL", "reason": "Missing step-free accessibility evidence"}
                    elif "step_free" in cand_access_tags or catalog_record.get("step_free") is True:
                        constraint_outcomes[c_id] = {"status": "SATISFIED", "domain": "MOBILITY_PHYSICAL", "reason": f"Candidate verified for {c_val}"}
                    else:
                        violations.append(f"Candidate '{entity_id}' lacks required step-free access for traveler {c_user}")
                        constraint_outcomes[c_id] = {"status": "VIOLATED", "domain": "MOBILITY_PHYSICAL", "reason": "Lacks required step-free access tag"}

                else:
                    evidence_missing.append(f"Unsupported mobility requirement '{c_val}' for traveler {c_user}")
                    constraint_outcomes[c_id] = {"status": "UNVERIFIED", "domain": "MOBILITY_PHYSICAL", "reason": f"Unsupported trait {c_val}"}

            # Negative restrictions / Exclusions (EXCLUDE or target_trait like no_stairs)
            elif effective_op == "EXCLUDE" or target_trait in ("no_stairs", "limited_walking", "no_strenuous_hiking"):
                if target_trait in ("stairs", "no_stairs", "stairs_only"):
                    if any(incomp in cand_demands for incomp in ("stairs_only", "stairs")) or catalog_record.get("has_stairs") is True:
                        violations.append(f"Candidate '{entity_id}' has physical demands incompatible with traveler {c_user} ('{c_val}'): venue requires stairs")
                        constraint_outcomes[c_id] = {"status": "VIOLATED", "domain": "MOBILITY_PHYSICAL", "reason": "Requires stairs"}
                    elif "step_free" in cand_access_tags or "no_stairs" in cand_access_tags or catalog_record.get("has_stairs") is False or (demands_declared and not ({"stairs", "stairs_only"} & cand_demands)):
                        constraint_outcomes[c_id] = {"status": "SATISFIED", "domain": "MOBILITY_PHYSICAL", "reason": "Candidate explicitly confirms absence of stairs"}
                    else:
                        evidence_missing.append(f"Candidate '{entity_id}' lacks explicit step-free or declared demand evidence confirming absence of stairs")
                        constraint_outcomes[c_id] = {"status": "UNVERIFIED", "domain": "MOBILITY_PHYSICAL", "reason": "Missing explicit step-free evidence"}

                elif target_trait in ("strenuous_hiking", "strenuous_climbing", "rocky_climb", "steep_incline"):
                    if any(incomp in cand_demands for incomp in ("strenuous_hiking", "strenuous_climbing", "rocky_climb", "steep_incline")):
                        violations.append(f"Candidate '{entity_id}' has physical demands incompatible with traveler {c_user} ('{c_val}')")
                        constraint_outcomes[c_id] = {"status": "VIOLATED", "domain": "MOBILITY_PHYSICAL", "reason": "Incompatible physical demands"}
                    elif demands_declared:
                        constraint_outcomes[c_id] = {"status": "SATISFIED", "domain": "MOBILITY_PHYSICAL", "reason": f"Candidate declared demand list confirms absence of {c_val}"}
                    else:
                        evidence_missing.append(f"Candidate '{entity_id}' lacks declared physical demand evidence to confirm absence of '{c_val}'")
                        constraint_outcomes[c_id] = {"status": "UNVERIFIED", "domain": "MOBILITY_PHYSICAL", "reason": "Incomplete physical demand evidence"}

                elif target_trait in ("long_distance_walking", "limited_walking", "excessive_walking"):
                    # The catalog lacks quantitative walking distance metrics or walking pace models.
                    evidence_missing.append(f"Candidate '{entity_id}' lacks quantitative walking distance metrics; cannot verify exclusion of '{c_val}'")
                    constraint_outcomes[c_id] = {"status": "UNVERIFIED", "domain": "MOBILITY_PHYSICAL", "reason": f"Catalog lacks quantitative walking distance evidence for '{c_val}'"}

                else:
                    if target_trait in cand_demands:
                        violations.append(f"Candidate '{entity_id}' contains excluded physical demand '{c_val}'")
                        constraint_outcomes[c_id] = {"status": "VIOLATED", "domain": "MOBILITY_PHYSICAL", "reason": f"Contains excluded physical demand {c_val}"}
                    else:
                        evidence_missing.append(f"Unsupported mobility exclusion requirement '{c_val}' for traveler {c_user}")
                        constraint_outcomes[c_id] = {"status": "UNVERIFIED", "domain": "MOBILITY_PHYSICAL", "reason": f"Unsupported exclusion requirement {c_val}"}

            else:
                evidence_missing.append(f"Unsupported mobility operator '{effective_op}' for traveler {c_user}")
                constraint_outcomes[c_id] = {"status": "UNVERIFIED", "domain": "MOBILITY_PHYSICAL", "reason": f"Unsupported operator {effective_op}"}

        # ------------------------------------
        # Domain 4: SCHEDULE_TIMING (Fail-Closed)
        # ------------------------------------
        elif domain_key == ConstraintDomain.SCHEDULE_TIMING:
            if not c_val:
                evidence_missing.append(f"Hard schedule constraint for traveler {c_user} has no value")
                constraint_outcomes[c_id] = {"status": "UNVERIFIED", "domain": "SCHEDULE_TIMING", "reason": "Missing schedule value"}
                continue

            if not starts_at or not ends_at or not isinstance(starts_at, datetime):
                evidence_missing.append(f"Slot timestamps missing to evaluate traveler {c_user} schedule constraint")
                constraint_outcomes[c_id] = {"status": "UNVERIFIED", "domain": "SCHEDULE_TIMING", "reason": "Slot timestamps missing"}
                continue

            effective_op = c_op or "BEFORE"
            tz = venue_tz or starts_at.tzinfo or timezone.utc
            local_v_start = (visit_start or starts_at).astimezone(tz)
            local_v_end = (visit_end or ends_at).astimezone(tz)
            v_start_time = local_v_start.time()
            v_end_time = local_v_end.time()

            # Parse target time string
            target_t = None
            if isinstance(c_val, str) and ":" in c_val:
                try:
                    parts = list(map(int, c_val.strip().split(":")[:2]))
                    target_t = time(parts[0], parts[1])
                except Exception:
                    target_t = None

            if effective_op == "BEFORE":
                if target_t is None:
                    evidence_missing.append(f"Malformed time string '{c_val}' in traveler {c_user} schedule constraint")
                    constraint_outcomes[c_id] = {"status": "UNVERIFIED", "domain": "SCHEDULE_TIMING", "reason": f"Malformed time string '{c_val}'"}
                elif v_end_time <= target_t:
                    constraint_outcomes[c_id] = {"status": "SATISFIED", "domain": "SCHEDULE_TIMING", "reason": f"Visit finishes at {v_end_time.strftime('%H:%M')} <= {target_t.strftime('%H:%M')}"}
                else:
                    violations.append(f"Activity finishes at {v_end_time.strftime('%H:%M')} which is after traveler {c_user} hard limit of {target_t.strftime('%H:%M')}")
                    constraint_outcomes[c_id] = {"status": "VIOLATED", "domain": "SCHEDULE_TIMING", "reason": f"Finishes at {v_end_time.strftime('%H:%M')} > {target_t.strftime('%H:%M')}"}

            elif effective_op == "AFTER":
                if target_t is None:
                    evidence_missing.append(f"Malformed time string '{c_val}' in traveler {c_user} schedule constraint")
                    constraint_outcomes[c_id] = {"status": "UNVERIFIED", "domain": "SCHEDULE_TIMING", "reason": f"Malformed time string '{c_val}'"}
                elif v_start_time >= target_t:
                    constraint_outcomes[c_id] = {"status": "SATISFIED", "domain": "SCHEDULE_TIMING", "reason": f"Visit starts at {v_start_time.strftime('%H:%M')} >= {target_t.strftime('%H:%M')}"}
                else:
                    violations.append(f"Activity starts at {v_start_time.strftime('%H:%M')} which is before traveler {c_user} hard limit of {target_t.strftime('%H:%M')}")
                    constraint_outcomes[c_id] = {"status": "VIOLATED", "domain": "SCHEDULE_TIMING", "reason": f"Starts at {v_start_time.strftime('%H:%M')} < {target_t.strftime('%H:%M')}"}

            elif effective_op == "BETWEEN" and isinstance(c_val, dict) and "start" in c_val and "end" in c_val:
                try:
                    s_parts = list(map(int, str(c_val["start"]).strip().split(":")[:2]))
                    e_parts = list(map(int, str(c_val["end"]).strip().split(":")[:2]))
                    st_t = time(s_parts[0], s_parts[1])
                    et_t = time(e_parts[0], e_parts[1])
                    if v_start_time >= st_t and v_end_time <= et_t:
                        constraint_outcomes[c_id] = {"status": "SATISFIED", "domain": "SCHEDULE_TIMING", "reason": f"Visit fits within {st_t.strftime('%H:%M')}-{et_t.strftime('%H:%M')}"}
                    else:
                        violations.append(f"Activity interval {v_start_time.strftime('%H:%M')}-{v_end_time.strftime('%H:%M')} outside traveler {c_user} window {st_t.strftime('%H:%M')}-{et_t.strftime('%H:%M')}")
                        constraint_outcomes[c_id] = {"status": "VIOLATED", "domain": "SCHEDULE_TIMING", "reason": "Outside allowed window"}
                except Exception:
                    evidence_missing.append(f"Invalid time range dict in schedule constraint for traveler {c_user}")
                    constraint_outcomes[c_id] = {"status": "UNVERIFIED", "domain": "SCHEDULE_TIMING", "reason": "Invalid time range format"}

            else:
                evidence_missing.append(f"Unsupported schedule timing operator '{effective_op}' for traveler {c_user}")
                constraint_outcomes[c_id] = {"status": "UNVERIFIED", "domain": "SCHEDULE_TIMING", "reason": f"Unsupported operator {effective_op}"}

        else:
            evidence_missing.append(f"Unsupported constraint domain '{c_domain}' for traveler {c_user}; cannot verify feasibility")
            constraint_outcomes[c_id] = {"status": "UNVERIFIED", "domain": str(c_domain), "reason": f"Domain {c_domain} unsupported"}

    # -------------------------------------------------------------
    # STAGE 7: Canonical Multi-State Outcome Synthesis (Exhaustive & Fail-Closed)
    # -------------------------------------------------------------
    has_hard_violation = any(
        out.get("status") == "VIOLATED"
        for out in constraint_outcomes.values()
    )
    has_hard_unverified = any(
        out.get("status") == "UNVERIFIED"
        for out in constraint_outcomes.values()
    )

    has_blocked = (venue_hours_status in ["CONFIRMED_CLOSED", "OUTSIDE_HOURS"] or
                   any("Unknown catalog" in v or "CLOSED" in v or "outside" in v or "contains excluded allergen" in v or "is not confirmed wheelchair" in v for v in violations))
    has_infeasible = (any("Schedule feasibility violated" in v or "exceeds traveler" in v or "Next fixed commitment unreachable" in v or "Activity finishes at" in v or "Activity starts at" in v or "incompatible with traveler" in v for v in violations))
    has_unverified = (bool(evidence_missing) or has_hard_unverified or has_malformed_constraint or
                      routing_status in ["NO_ROUTE_FOUND", "ROUTING_PROVIDER_FAILED", "ROUTE_EVIDENCE_STALE", "ROUTE_MISMATCHED_CONTEXT", "ROUTE_INCOMPLETE"])
    has_partial = (venue_hours_status in ["HOURS_MISSING", "TIMEZONE_AMBIGUOUS", "PROVIDER_FAILED"])

    if has_hard_violation:
        valid = False
        status = "BLOCKED" if has_blocked else "INFEASIBLE"
    elif has_blocked:
        valid = False
        status = "BLOCKED"
    elif has_infeasible:
        valid = False
        status = "INFEASIBLE"
    elif has_unverified:
        valid = False
        status = "UNVERIFIED"
        violations.extend([m for m in evidence_missing if m not in violations])
    elif violations:
        valid = False
        status = "BLOCKED"
    elif has_partial:
        valid = False
        status = "PARTIALLY_VERIFIED"
    else:
        # Exhaustive verification guard: every hard constraint MUST be explicitly SATISFIED or NOT_APPLICABLE
        all_hard_satisfied = (
            not has_malformed_constraint and
            all(
                outcome.get("status") in ("SATISFIED", "NOT_APPLICABLE", "SOFT_PREFERENCE_NOTED")
                for outcome in constraint_outcomes.values()
            )
        )
        if not all_hard_satisfied:
            valid = False
            status = "UNVERIFIED"
        else:
            valid = True
            status = "VERIFIED"

    return {
        "valid": valid,
        "status": status,
        "violations": violations,
        "evidence_missing": evidence_missing,
        "constraint_outcomes": constraint_outcomes,
        "evidence_summary": {
            "entity_id": entity_id,
            "catalog_verified": catalog_record is not None or is_stationary,
            "routing_status": routing_status,
            "routing_bound": routing_status in ["ROUTE_VERIFIED", "NOT_APPLICABLE"],
            "venue_hours_status": venue_hours_status,
            "evidence_missing": evidence_missing,
        }
    }

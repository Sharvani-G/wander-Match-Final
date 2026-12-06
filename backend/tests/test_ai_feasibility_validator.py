"""
Tests for AI Feasibility Validator (backend/app/ai/feasibility_validator.py).
Exercises the deterministic 7-stage validator across:
1. Lexical monetary format & bounds
2. Currency matching & entity types
3. Catalog existence
4. Traveler hard constraints: budget, dietary, mobility/accessibility
5. Road routing context & travel times
6. Timezone-aware venue operating hours (including overnight shifts)
7. Full schedule inequality & next fixed commitment reachability
"""
import unittest
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from backend.app.ai.feasibility_validator import validate_plan
from backend.app.ai.schemas import ExtractedConstraint, ConstraintType, ConstraintDomain


class TestAIFeasibilityValidator(unittest.TestCase):

    def setUp(self):
        self.tokyo_tz = ZoneInfo("Asia/Tokyo")
        self.base_trip_context = {
            "base_currency": "JPY",
            "trip_date": "2026-11-01",
            "current_location": "hotel_shinjuku",
            "next_location": "hotel_shinjuku",
            "buffer_arrival_minutes": 10,
            "buffer_departure_minutes": 10,
            "trusted_catalog_candidates": {
                "poi_sensoji": {
                    "entity_id": "poi_sensoji",
                    "title": "Senso-ji Temple",
                    "entity_type": "poi",
                    "cost": "0.00",
                    "currency": "JPY",
                    "duration_minutes": 60,
                    "dietary_tags": ["vegetarian_friendly"],
                    "accessibility_tags": ["wheelchair_accessible"]
                },
                "poi_roppongi_bar": {
                    "entity_id": "poi_roppongi_bar",
                    "title": "Roppongi Izakaya",
                    "entity_type": "poi",
                    "cost": "3000.00",
                    "currency": "JPY",
                    "duration_minutes": 90,
                    "dietary_tags": [],  # No dietary tags
                    "accessibility_tags": []  # No accessibility tags
                },
                "poi_bakery": {
                    "entity_id": "poi_bakery",
                    "title": "Peanut Butter Bakery",
                    "entity_type": "poi",
                    "cost": "1000.00",
                    "currency": "JPY",
                    "duration_minutes": 45,
                    "allergens": ["peanuts"],
                    "dietary_tags": ["contains_nuts"],
                    "accessibility_tags": ["wheelchair_accessible"]
                }
            },
            "bound_routing_evidence": {
                "poi_sensoji": {
                    "entity_id": "poi_sensoji",
                    "origin_location": "hotel_shinjuku",
                    "destination_location": "hotel_shinjuku",
                    "date": "2026-11-01",
                    "outbound_minutes": 20,
                    "return_minutes": 20,
                    "distance_meters": 8000,
                    "is_stale": False,
                    "provider_failed": False
                },
                "poi_roppongi_bar": {
                    "entity_id": "poi_roppongi_bar",
                    "origin_location": "hotel_shinjuku",
                    "destination_location": "hotel_shinjuku",
                    "date": "2026-11-01",
                    "outbound_minutes": 15,
                    "return_minutes": 15,
                    "distance_meters": 5000,
                    "is_stale": False,
                    "provider_failed": False
                },
                "poi_bakery": {
                    "entity_id": "poi_bakery",
                    "origin_location": "hotel_shinjuku",
                    "destination_location": "hotel_shinjuku",
                    "date": "2026-11-01",
                    "outbound_minutes": 10,
                    "return_minutes": 10,
                    "distance_meters": 3000,
                    "is_stale": False,
                    "provider_failed": False
                }
            },
            "operating_hours": {
                "poi_sensoji": {
                    "entity_id": "poi_sensoji",
                    "timezone": "Asia/Tokyo",
                    "is_closed": False,
                    "status": "CONFIRMED_OPEN",
                    "intervals": [{"open": "09:00", "close": "17:00"}]
                },
                "poi_roppongi_bar": {
                    "entity_id": "poi_roppongi_bar",
                    "timezone": "Asia/Tokyo",
                    "is_closed": False,
                    "status": "CONFIRMED_OPEN",
                    "intervals": [{"open": "18:00", "close": "02:00"}]
                },
                "poi_bakery": {
                    "entity_id": "poi_bakery",
                    "timezone": "Asia/Tokyo",
                    "is_closed": False,
                    "status": "CONFIRMED_OPEN",
                    "intervals": [{"open": "08:00", "close": "18:00"}]
                }
            }
        }

        self.itinerary_item = {
            "id": 101,
            "item_type": "poi",
            "currency": "JPY",
            "starts_at": datetime(2026, 11, 1, 10, 0, tzinfo=self.tokyo_tz),
            "ends_at": datetime(2026, 11, 1, 13, 0, tzinfo=self.tokyo_tz)  # 180 min window
        }

    def test_traveler_budget_constraint_violated(self):
        """Hard budget limit violated renders candidate INFEASIBLE."""
        ctx = dict(self.base_trip_context)
        ctx["traveler_constraints"] = [{
            "traveler_user_id": "usr_tight_budget",
            "constraint_type": "HARD_RESTRICTION",
            "domain": "BUDGET",
            "operator": "LESS_THAN_OR_EQUAL",
            "value": "1500.00",
            "currency": "JPY"
        }]
        # Roppongi Izakaya costs 3000 JPY > 1500 limit. Scheduled at 19:00 (venue open 18:00 - 02:00)
        evening_item = dict(
            self.itinerary_item,
            starts_at=datetime(2026, 11, 1, 19, 0, tzinfo=self.tokyo_tz),
            ends_at=datetime(2026, 11, 1, 22, 0, tzinfo=self.tokyo_tz)
        )
        plan = {
            "entity_id": "poi_roppongi_bar",
            "title": "Roppongi Izakaya",
            "entity_type": "poi",
            "cost_delta": "3000.00",
            "currency": "JPY"
        }
        res = validate_plan(plan, evening_item, ctx)
        self.assertFalse(res["valid"])
        self.assertEqual(res["status"], "INFEASIBLE")
        self.assertIn("exceeds traveler", res["violations"][0])

    def test_traveler_dietary_allergen_violated(self):
        """Candidate containing restricted allergen renders candidate BLOCKED."""
        ctx = dict(self.base_trip_context)
        ctx["traveler_constraints"] = [{
            "traveler_user_id": "usr_peanut_allergy",
            "constraint_type": "HARD_RESTRICTION",
            "domain": "DIETARY",
            "operator": "EXCLUDE",
            "value": "peanuts"
        }]
        plan = {
            "entity_id": "poi_bakery",
            "title": "Peanut Butter Bakery",
            "entity_type": "poi",
            "cost_delta": "1000.00",
            "currency": "JPY"
        }
        res = validate_plan(plan, self.itinerary_item, ctx)
        self.assertFalse(res["valid"])
        self.assertIn("contains excluded allergen 'peanuts'", res["violations"][0])

    def test_traveler_dietary_missing_evidence_unverified(self):
        """Dietary requirement cannot be verified from title alone if catalog lacks dietary tags."""
        ctx = dict(self.base_trip_context)
        ctx["traveler_constraints"] = [{
            "traveler_user_id": "usr_vegan",
            "constraint_type": "HARD_RESTRICTION",
            "domain": "DIETARY",
            "operator": "EQUALS",
            "value": "vegan"
        }]
        # Roppongi bar has no dietary tags in catalog
        evening_item = dict(
            self.itinerary_item,
            starts_at=datetime(2026, 11, 1, 19, 0, tzinfo=self.tokyo_tz),
            ends_at=datetime(2026, 11, 1, 22, 0, tzinfo=self.tokyo_tz)
        )
        plan = {
            "entity_id": "poi_roppongi_bar",
            "title": "Roppongi Izakaya",
            "entity_type": "poi",
            "cost_delta": "3000.00",
            "currency": "JPY"
        }
        res = validate_plan(plan, evening_item, ctx)
        self.assertFalse(res["valid"])
        self.assertEqual(res["status"], "UNVERIFIED")
        self.assertTrue(any("catalog lacks dietary evidence" in v for v in res["violations"]))

    def test_traveler_mobility_restriction(self):
        """Absence of warning is not proof of accessibility; missing accessibility tags produces UNVERIFIED."""
        ctx = dict(self.base_trip_context)
        ctx["traveler_constraints"] = [{
            "traveler_user_id": "usr_wheelchair",
            "constraint_type": "HARD_RESTRICTION",
            "domain": "MOBILITY_PHYSICAL",
            "operator": "EQUALS",
            "value": "wheelchair_accessible"
        }]
        # Sensoji has accessibility_tags: ["wheelchair_accessible"] -> SATISFIED
        plan_sensoji = {
            "entity_id": "poi_sensoji",
            "title": "Senso-ji Temple",
            "entity_type": "poi",
            "cost_delta": "0.00",
            "currency": "JPY"
        }
        res_sensoji = validate_plan(plan_sensoji, self.itinerary_item, ctx)
        self.assertTrue(res_sensoji["valid"])

        # Roppongi Bar has no accessibility tags -> UNVERIFIED
        evening_item = dict(
            self.itinerary_item,
            starts_at=datetime(2026, 11, 1, 19, 0, tzinfo=self.tokyo_tz),
            ends_at=datetime(2026, 11, 1, 22, 0, tzinfo=self.tokyo_tz)
        )
        plan_bar = {
            "entity_id": "poi_roppongi_bar",
            "title": "Roppongi Izakaya",
            "entity_type": "poi",
            "cost_delta": "3000.00",
            "currency": "JPY"
        }
        res_bar = validate_plan(plan_bar, evening_item, ctx)
        self.assertFalse(res_bar["valid"])
        self.assertEqual(res_bar["status"], "UNVERIFIED")

    def test_next_fixed_commitment_unreachable(self):
        """If activity return transit finishes after next fixed commitment starts, status is INFEASIBLE."""
        ctx = dict(self.base_trip_context)
        # Next commitment starts at 11:30 AM
        # Senso-ji: slot starts 10:00, outbound 20m + arr_buf 10m + duration 60m + dep_buf 10m + return 20m = 120m -> finishes at 12:00 PM > 11:30 AM
        ctx["next_fixed_commitment"] = {
            "starts_at": datetime(2026, 11, 1, 11, 30, tzinfo=self.tokyo_tz),
            "location": "shinjuku_station"
        }
        plan = {
            "entity_id": "poi_sensoji",
            "title": "Senso-ji Temple",
            "entity_type": "poi",
            "cost_delta": "0.00",
            "currency": "JPY"
        }
        res = validate_plan(plan, self.itinerary_item, ctx)
        self.assertFalse(res["valid"])
        self.assertEqual(res["status"], "INFEASIBLE")
        self.assertIn("Next fixed commitment unreachable", res["violations"][0])

    def test_lexical_monetary_rejection(self):
        plan = {
            "entity_id": "poi_sensoji",
            "title": "Senso-ji Temple",
            "entity_type": "poi",
            "cost_delta": "1e3",
            "currency": "JPY"
        }
        res = validate_plan(plan, self.itinerary_item, self.base_trip_context)
        self.assertFalse(res["valid"])
        self.assertIn("violates lexical currency format", res["violations"][0])

    def test_venue_operating_hours_regular_verified(self):
        plan = {
            "entity_id": "poi_sensoji",
            "title": "Senso-ji Temple",
            "entity_type": "poi",
            "cost_delta": "0.00",
            "currency": "JPY"
        }
        res = validate_plan(plan, self.itinerary_item, self.base_trip_context)
        self.assertTrue(res["valid"])
        self.assertEqual(res["status"], "VERIFIED")

    def test_traveler_budget_none_fails_closed_unverified(self):
        """Budget constraint with value=None must fail closed as UNVERIFIED, never silently pass."""
        ctx = dict(self.base_trip_context)
        ctx["traveler_constraints"] = [{
            "traveler_user_id": "usr_missing_budget_val",
            "constraint_type": "HARD_RESTRICTION",
            "domain": "BUDGET",
            "operator": "LESS_THAN_OR_EQUAL",
            "value": None,
            "currency": "JPY"
        }]
        plan = {
            "entity_id": "poi_sensoji",
            "title": "Senso-ji Temple",
            "entity_type": "poi",
            "cost_delta": "0.00",
            "currency": "JPY"
        }
        res = validate_plan(plan, self.itinerary_item, ctx)
        self.assertFalse(res["valid"])
        self.assertEqual(res["status"], "UNVERIFIED")
        self.assertTrue(any("lacks a numeric value" in m for m in res["evidence_missing"]))

    def test_traveler_schedule_timing_evaluated_not_deferred(self):
        """Schedule timing constraint (e.g. BEFORE 11:30) must be evaluated against venue visit window, not deferred."""
        ctx = dict(self.base_trip_context)
        # Senso-ji visit window: 10:00 start + 20m outbound + 10m arr buffer = 10:30 visit start; 60m duration = 11:30 visit end.
        # If constraint requires BEFORE 11:00, 11:30 visit end violates it deterministically!
        ctx["traveler_constraints"] = [{
            "traveler_user_id": "usr_early_bird",
            "constraint_type": "HARD_RESTRICTION",
            "domain": "SCHEDULE_TIMING",
            "operator": "BEFORE",
            "value": "11:00"
        }]
        plan = {
            "entity_id": "poi_sensoji",
            "title": "Senso-ji Temple",
            "entity_type": "poi",
            "cost_delta": "0.00",
            "currency": "JPY"
        }
        res = validate_plan(plan, self.itinerary_item, ctx)
        self.assertFalse(res["valid"])
        self.assertEqual(res["status"], "INFEASIBLE")
        self.assertTrue(any("hard limit of 11:00" in v for v in res["violations"]))

    def test_dietary_peanut_exclusion_requires_explicit_evidence_unverified_on_unrelated_tags(self):
        """Peanut exclusion cannot be inferred absent from 'vegetarian_friendly' tags alone without explicit allergen evidence."""
        ctx = dict(self.base_trip_context)
        ctx["traveler_constraints"] = [{
            "traveler_user_id": "usr_peanut_allergy",
            "constraint_type": "HARD_RESTRICTION",
            "domain": "DIETARY",
            "operator": "EXCLUDE",
            "value": "peanuts"
        }]
        # Sensoji has dietary_tags: ["vegetarian_friendly"], but no allergen disclosure or peanut-free declaration
        plan = {
            "entity_id": "poi_sensoji",
            "title": "Senso-ji Temple",
            "entity_type": "poi",
            "cost_delta": "0.00",
            "currency": "JPY"
        }
        res = validate_plan(plan, self.itinerary_item, ctx)
        self.assertFalse(res["valid"])
        self.assertEqual(res["status"], "UNVERIFIED")
        self.assertTrue(any("lacks explicit allergen declaration" in m for m in res["evidence_missing"]))

    def test_constraint_type_typo_fails_closed_unverified(self):
        """A constraint with constraint_type='HARD_RESTRICTION_TYPO' must not be downgraded to soft preference."""
        ctx = dict(self.base_trip_context)
        ctx["traveler_constraints"] = [{
            "traveler_user_id": "usr_typo",
            "constraint_type": "HARD_RESTRICTION_TYPO",
            "domain": "BUDGET",
            "operator": "LESS_THAN_OR_EQUAL",
            "value": "100.00",
            "currency": "JPY"
        }]
        plan = {
            "entity_id": "poi_sensoji",
            "title": "Senso-ji Temple",
            "entity_type": "poi",
            "cost_delta": "0.00",
            "currency": "JPY"
        }
        res = validate_plan(plan, self.itinerary_item, ctx)
        self.assertFalse(res["valid"])
        self.assertEqual(res["status"], "UNVERIFIED")
        self.assertTrue(any("Invalid constraint_type 'HARD_RESTRICTION_TYPO'" in v for v in res["violations"]))
        # Verify outcome is recorded as UNVERIFIED, not SOFT_PREFERENCE_NOTED
        outcomes = res["constraint_outcomes"]
        self.assertTrue(any(o.get("status") == "UNVERIFIED" for o in outcomes.values()))
        self.assertFalse(any(o.get("status") == "SOFT_PREFERENCE_NOTED" for o in outcomes.values()))

    def test_constraint_type_missing_or_unknown_fails_closed_unverified(self):
        """Constraints with missing, null, or malformed constraint_type fail closed without guessing defaults."""
        ctx = dict(self.base_trip_context)
        ctx["traveler_constraints"] = [{
            "traveler_user_id": "usr_missing_type",
            "constraint_type": None,
            "domain": "BUDGET",
            "operator": "LESS_THAN_OR_EQUAL",
            "value": "100.00",
            "currency": "JPY"
        }]
        plan = {
            "entity_id": "poi_sensoji",
            "title": "Senso-ji Temple",
            "entity_type": "poi",
            "cost_delta": "0.00",
            "currency": "JPY"
        }
        res = validate_plan(plan, self.itinerary_item, ctx)
        self.assertFalse(res["valid"])
        self.assertEqual(res["status"], "UNVERIFIED")
        self.assertTrue(any("missing constraint_type" in v for v in res["violations"]))

    def test_explicit_soft_preference_noted_and_allows_verification(self):
        """Only an explicit SOFT_PREFERENCE may follow the soft preference path and note it."""
        ctx = dict(self.base_trip_context)
        ctx["traveler_constraints"] = [{
            "traveler_user_id": "usr_pref",
            "constraint_type": "SOFT_PREFERENCE",
            "domain": "ACTIVITY_PREFERENCE",
            "operator": "EQUALS",
            "value": "cultural_heritage"
        }]
        plan = {
            "entity_id": "poi_sensoji",
            "title": "Senso-ji Temple",
            "entity_type": "poi",
            "cost_delta": "0.00",
            "currency": "JPY"
        }
        res = validate_plan(plan, self.itinerary_item, ctx)
        self.assertTrue(res["valid"])
        self.assertEqual(res["status"], "VERIFIED")
        outcomes = res["constraint_outcomes"]
        self.assertTrue(any(o.get("status") == "SOFT_PREFERENCE_NOTED" for o in outcomes.values()))

    def test_pydantic_extracted_constraint_representation_validated(self):
        """Pydantic ExtractedConstraint instances pass canonical validation seamlessly."""
        ctx = dict(self.base_trip_context)
        pydantic_c = ExtractedConstraint(
            traveler_user_id="usr_model",
            constraint_type=ConstraintType.HARD_RESTRICTION,
            domain=ConstraintDomain.BUDGET,
            operator="LESS_THAN_OR_EQUAL",
            value="5000.00",
            currency="JPY",
            raw_comment_reference="budget max 5000",
            normalized_expression="cost <= 5000 JPY",
            polarity="POSITIVE"
        )
        ctx["traveler_constraints"] = [pydantic_c]
        plan = {
            "entity_id": "poi_sensoji",
            "title": "Senso-ji Temple",
            "entity_type": "poi",
            "cost_delta": "0.00",
            "currency": "JPY"
        }
        res = validate_plan(plan, self.itinerary_item, ctx)
        self.assertTrue(res["valid"])
        self.assertEqual(res["status"], "VERIFIED")

    def test_mobility_exclude_long_distance_walking_unverified_despite_unrelated_accessibility_tag(self):
        """A candidate with unrelated 'wheelchair_accessible' tag must remain UNVERIFIED for long_distance_walking."""
        ctx = dict(self.base_trip_context)
        # Sensoji has accessibility_tags: ["wheelchair_accessible"]
        ctx["traveler_constraints"] = [{
            "traveler_user_id": "usr_mobility",
            "constraint_type": "HARD_RESTRICTION",
            "domain": "MOBILITY_PHYSICAL",
            "operator": "EXCLUDE",
            "value": "long_distance_walking"
        }]
        plan = {
            "entity_id": "poi_sensoji",
            "title": "Senso-ji Temple",
            "entity_type": "poi",
            "cost_delta": "0.00",
            "currency": "JPY"
        }
        res = validate_plan(plan, self.itinerary_item, ctx)
        self.assertFalse(res["valid"])
        self.assertEqual(res["status"], "UNVERIFIED")
        self.assertTrue(any("quantitative walking distance" in m for m in res["evidence_missing"]))
        outcomes = res["constraint_outcomes"]
        self.assertTrue(any(o.get("status") == "UNVERIFIED" for o in outcomes.values()))

    def test_mobility_exclude_stairs_paired_unrelated_vs_specific_approved_evidence(self):
        """Paired test: unrelated accessibility tag yields UNVERIFIED, whereas specific 'step_free' tag yields SATISFIED."""
        # 1. Candidate with only wheelchair_accessible yields UNVERIFIED
        ctx_unrelated = dict(self.base_trip_context)
        ctx_unrelated["traveler_constraints"] = [{
            "traveler_user_id": "usr_no_stairs",
            "constraint_type": "HARD_RESTRICTION",
            "domain": "MOBILITY_PHYSICAL",
            "operator": "EXCLUDE",
            "value": "stairs"
        }]
        plan = {
            "entity_id": "poi_sensoji",
            "title": "Senso-ji Temple",
            "entity_type": "poi",
            "cost_delta": "0.00",
            "currency": "JPY"
        }
        res_unrelated = validate_plan(plan, self.itinerary_item, ctx_unrelated)
        self.assertFalse(res_unrelated["valid"])
        self.assertEqual(res_unrelated["status"], "UNVERIFIED")

        # 2. Candidate with specific approved 'step_free' tag yields SATISFIED / VERIFIED
        ctx_step_free = dict(self.base_trip_context)
        ctx_step_free["traveler_constraints"] = [{
            "traveler_user_id": "usr_no_stairs",
            "constraint_type": "HARD_RESTRICTION",
            "domain": "MOBILITY_PHYSICAL",
            "operator": "EXCLUDE",
            "value": "stairs"
        }]
        ctx_step_free["trusted_catalog_candidates"]["poi_sensoji"]["accessibility_tags"] = ["wheelchair_accessible", "step_free"]
        res_step_free = validate_plan(plan, self.itinerary_item, ctx_step_free)
        self.assertTrue(res_step_free["valid"])
        self.assertEqual(res_step_free["status"], "VERIFIED")

    def test_mobility_exclude_stairs_confirmed_incompatible_evidence_fails(self):
        """Candidate with physical_demands containing 'stairs_only' confirms violation of stairs exclusion."""
        ctx = dict(self.base_trip_context)
        ctx["traveler_constraints"] = [{
            "traveler_user_id": "usr_no_stairs",
            "constraint_type": "HARD_RESTRICTION",
            "domain": "MOBILITY_PHYSICAL",
            "operator": "EXCLUDE",
            "value": "stairs"
        }]
        ctx["trusted_catalog_candidates"]["poi_sensoji"]["physical_demands"] = ["stairs_only"]
        plan = {
            "entity_id": "poi_sensoji",
            "title": "Senso-ji Temple",
            "entity_type": "poi",
            "cost_delta": "0.00",
            "currency": "JPY"
        }
        res = validate_plan(plan, self.itinerary_item, ctx)
        self.assertFalse(res["valid"])
        self.assertIn(res["status"], ("INFEASIBLE", "BLOCKED"))
        outcomes = res["constraint_outcomes"]
        self.assertTrue(any(o.get("status") == "VIOLATED" for o in outcomes.values()))


if __name__ == "__main__":
    unittest.main()

"""
Tests for AI Compromise Generator (backend/app/ai/compromise_generator.py).
Tests authoritative catalog derivation, deterministic Decimal cost_delta calculation,
technical failure handling without retries, typed clarification and infeasibility outcomes,
and candidate repair retry budget (max 1 retry).
"""
import unittest
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from backend.app.ai.llm_client import MockLLMAdapter
from backend.app.ai.compromise_generator import CompromiseGenerator


class TestAICompromiseGenerator(unittest.TestCase):

    def setUp(self):
        self.mock_llm = MockLLMAdapter()
        self.generator = CompromiseGenerator(llm_client=self.mock_llm)
        self.tokyo_tz = ZoneInfo("Asia/Tokyo")

        self.current_proposal = {
            "proposal_id": 42,
            "title": "Senso-ji Temple Group Visit",
            "cost": "500.00",
            "currency": "JPY"
        }
        self.no_vote_comments = [
            {"user_id": "usr_1", "comment": "Too crowded outdoors, prefer quiet indoor museum"}
        ]
        self.itinerary_item = {
            "id": 101,
            "item_type": "poi",
            "currency": "JPY",
            "starts_at": datetime(2026, 11, 1, 10, 0, tzinfo=self.tokyo_tz),
            "ends_at": datetime(2026, 11, 1, 13, 0, tzinfo=self.tokyo_tz)
        }
        self.trip_context = {
            "base_currency": "JPY",
            "destination_city": "Tokyo",
            "trip_date": "2026-11-01",
            "current_location": "hotel_shinjuku",
            "next_location": "hotel_shinjuku",
            "buffer_arrival_minutes": 10,
            "buffer_departure_minutes": 10,
            "trusted_catalog_candidates": {
                "poi_museum": {
                    "entity_id": "poi_museum",
                    "title": "Mori Art Museum",
                    "entity_type": "poi",
                    "item_type": "poi",
                    "cost": "2000.00",
                    "currency": "JPY",
                    "duration_minutes": 90
                }
            },
            "bound_routing_evidence": {
                "poi_museum": {
                    "entity_id": "poi_museum",
                    "origin_location": "hotel_shinjuku",
                    "destination_location": "hotel_shinjuku",
                    "date": "2026-11-01",
                    "outbound_minutes": 15,
                    "return_minutes": 15,
                    "distance_meters": 5000,
                    "is_stale": False,
                    "provider_failed": False
                }
            },
            "operating_hours": {
                "poi_museum": {
                    "entity_id": "poi_museum",
                    "timezone": "Asia/Tokyo",
                    "is_closed": False,
                    "status": "CONFIRMED_OPEN",
                    "intervals": [{"open": "10:00", "close": "18:00"}]
                }
            }
        }
        self.eligible_candidates = [
            {
                "entity_id": "poi_museum",
                "title": "Mori Art Museum",
                "category": "Museum",
                "item_type": "poi",
                "entity_type": "poi",
                "cost": Decimal("2000.00"),
                "currency": "JPY",
                "duration_minutes": 90
            }
        ]

    def test_authoritative_cost_delta_derived_from_catalog(self):
        """cost_delta must be derived as candidate_cost (2000) - baseline_cost (500) = 1500.00."""
        # Even if model attempts to claim cost_delta: "0.00", system derives exact 1500.00
        self.mock_llm.queue_json_response({
            "action": "SELECT_CANDIDATE",
            "entity_id": "poi_museum",
            "rationale": "Quiet indoor museum directly addresses the crowd concern."
        })
        result = self.generator.generate_blended_plan(
            current_proposal=self.current_proposal,
            no_vote_comments=self.no_vote_comments,
            itinerary_item=self.itinerary_item,
            trip_context=self.trip_context,
            current_round=1,
            eligible_candidates=self.eligible_candidates
        )
        self.assertEqual(result["action"], "BLENDED")
        self.assertEqual(result["status"], "VERIFIED")
        self.assertEqual(result["constraint_validation"], "PASSED")
        self.assertEqual(result["blended_plan"]["cost_delta"], "1500.00")
        self.assertEqual(result["blended_plan"]["entity_id"], "poi_museum")

    def test_technical_failure_halts_immediately_without_retries(self):
        """Technical provider failure must not trigger a second attempt and must preserve baseline."""
        self.mock_llm.queue_error("TIMEOUT", "Ollama gateway timed out")
        result = self.generator.generate_blended_plan(
            current_proposal=self.current_proposal,
            no_vote_comments=self.no_vote_comments,
            itinerary_item=self.itinerary_item,
            trip_context=self.trip_context,
            current_round=1,
            eligible_candidates=self.eligible_candidates
        )
        self.assertEqual(result["action"], "BLENDED_PLAN_FAILED")
        self.assertEqual(result["status"], "UNVERIFIED")
        self.assertEqual(result["error_type"], "TIMEOUT")
        self.assertEqual(result["preserved_baseline_proposal_id"], 42)
        # Exactly 1 call was made; no retry
        self.assertEqual(len(self.mock_llm.call_history), 1)

    def test_typed_needs_clarification_outcome(self):
        """Model returning NEEDS_CLARIFICATION is supported as a typed outcome."""
        self.mock_llm.queue_json_response({
            "action": "NEEDS_CLARIFICATION",
            "rationale": "Objections conflict with each other.",
            "clarification_prompt": "Do you prefer a walk or a sit-down meal?"
        })
        result = self.generator.generate_blended_plan(
            current_proposal=self.current_proposal,
            no_vote_comments=self.no_vote_comments,
            itinerary_item=self.itinerary_item,
            trip_context=self.trip_context,
            current_round=1,
            eligible_candidates=self.eligible_candidates
        )
        self.assertEqual(result["action"], "NEEDS_CLARIFICATION")
        self.assertEqual(result["status"], "NEEDS_CLARIFICATION")
        self.assertEqual(result["preserved_baseline_proposal_id"], 42)

    def test_typed_no_feasible_candidate_overridden_when_candidate_feasible(self):
        """Model returning NO_FEASIBLE_CANDIDATE is overridden when an eligible candidate is feasible."""
        self.mock_llm.queue_json_response({
            "action": "NO_FEASIBLE_CANDIDATE",
            "rationale": "Claiming falsely that no museum is feasible."
        })
        result = self.generator.generate_blended_plan(
            current_proposal=self.current_proposal,
            no_vote_comments=self.no_vote_comments,
            itinerary_item=self.itinerary_item,
            trip_context=self.trip_context,
            current_round=1,
            eligible_candidates=self.eligible_candidates
        )
        self.assertEqual(result["action"], "MODEL_ABSTENTION_OVERRIDDEN")
        self.assertEqual(result["status"], "UNVERIFIED")
        self.assertEqual(result["preserved_baseline_proposal_id"], 42)
        self.assertIn("poi_museum", result["candidate_evaluations"])
        self.assertEqual(result["candidate_evaluations"]["poi_museum"]["status"], "VERIFIED")

    def test_typed_no_feasible_candidate_genuine_infeasible(self):
        """Model returning NO_FEASIBLE_CANDIDATE is confirmed as INFEASIBLE when all candidates are infeasible."""
        # Mutate operating hours so museum is confirmed closed
        infeasible_context = dict(self.trip_context)
        infeasible_context["operating_hours"] = {
            "poi_museum": {
                "entity_id": "poi_museum",
                "timezone": "Asia/Tokyo",
                "is_closed": True,
                "status": "CONFIRMED_CLOSED",
                "intervals": []
            }
        }
        self.mock_llm.queue_json_response({
            "action": "NO_FEASIBLE_CANDIDATE",
            "rationale": "No museum is open at this hour."
        })
        result = self.generator.generate_blended_plan(
            current_proposal=self.current_proposal,
            no_vote_comments=self.no_vote_comments,
            itinerary_item=self.itinerary_item,
            trip_context=infeasible_context,
            current_round=1,
            eligible_candidates=self.eligible_candidates
        )
        self.assertEqual(result["action"], "NO_FEASIBLE_CANDIDATE")
        self.assertEqual(result["status"], "INFEASIBLE")
        self.assertEqual(result["preserved_baseline_proposal_id"], 42)
        self.assertIn("poi_museum", result["candidate_evaluations"])
        self.assertIn(result["candidate_evaluations"]["poi_museum"]["status"], ("INFEASIBLE", "BLOCKED"))

    def test_typed_no_feasible_candidate_unverified_when_evidence_missing(self):
        """Model returning NO_FEASIBLE_CANDIDATE returns UNVERIFIED when candidate evidence is incomplete."""
        unverified_context = dict(self.trip_context)
        unverified_context["operating_hours"] = {}  # Missing operating hours evidence
        self.mock_llm.queue_json_response({
            "action": "NO_FEASIBLE_CANDIDATE",
            "rationale": "Cannot verify venue."
        })
        result = self.generator.generate_blended_plan(
            current_proposal=self.current_proposal,
            no_vote_comments=self.no_vote_comments,
            itinerary_item=self.itinerary_item,
            trip_context=unverified_context,
            current_round=1,
            eligible_candidates=self.eligible_candidates
        )
        self.assertEqual(result["action"], "NO_FEASIBLE_CANDIDATE")
        self.assertEqual(result["status"], "UNVERIFIED")
        self.assertEqual(result["preserved_baseline_proposal_id"], 42)

    def test_out_of_set_candidate_rejection_triggers_single_repair_attempt(self):
        """Hallucinated candidate ID triggers exactly 1 repair retry."""
        # Attempt 1: hallucinated candidate ID
        self.mock_llm.queue_json_response({
            "action": "SELECT_CANDIDATE",
            "entity_id": "poi_invented_spa_999",
            "rationale": "Great spa"
        })
        # Attempt 2 (retry): valid candidate from pool
        self.mock_llm.queue_json_response({
            "action": "SELECT_CANDIDATE",
            "entity_id": "poi_museum",
            "rationale": "Retrying with Mori Art Museum."
        })
        result = self.generator.generate_blended_plan(
            current_proposal=self.current_proposal,
            no_vote_comments=self.no_vote_comments,
            itinerary_item=self.itinerary_item,
            trip_context=self.trip_context,
            current_round=1,
            eligible_candidates=self.eligible_candidates
        )
        self.assertEqual(result["action"], "BLENDED")
        self.assertEqual(result["status"], "VERIFIED")
        self.assertEqual(result["constraint_validation"], "REGENERATED_ONCE")
        self.assertEqual(len(self.mock_llm.call_history), 2)


if __name__ == "__main__":
    unittest.main()

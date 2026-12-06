"""
Network Denial Guard Regression Test for Phase 3 Portable Suite.
Hooks socket.socket.connect and socket.create_connection to assert that the entire
Phase 3 testable AI pipeline executes completely network-free without any socket calls.
"""
import unittest
import socket
from datetime import datetime, timezone, timedelta
from unittest.mock import patch

from backend.app.ai.llm_client import MockLLMAdapter
from backend.app.ai.objection_classifier import ObjectionClassifier
from backend.app.ai.feasibility_validator import validate_plan
from backend.app.ai.candidate_retrieval import CandidateRetrievalService
from backend.app.ai.compromise_generator import CompromiseGenerator
from backend.app.ai.branch_grouping import BranchGroupingService
from backend.app.ai.schemas import compute_state_fingerprint


class TestAINetworkGuard(unittest.TestCase):

    def setUp(self):
        # Install strict network denial hook
        self.original_connect = socket.socket.connect

        def guarded_connect(sock_self, address):
            raise AssertionError(f"NETWORK ACCESS VIOLATION: Test attempted socket connection to {address}")

        self.connect_patcher = patch.object(socket.socket, "connect", side_effect=guarded_connect)
        self.connect_patcher.start()

    def tearDown(self):
        self.connect_patcher.stop()

    def test_entire_phase3_pipeline_executes_network_free(self):
        """Exercises every Phase 3 service component under strict socket-denial guard."""
        # 1. Schemas & fingerprinting
        fp = compute_state_fingerprint({"cost": 100.50, "entity_id": "poi_1"})
        self.assertIsNotNone(fp)

        # 2. Candidate retrieval (in-memory catalog)
        retriever = CandidateRetrievalService(catalog_registry={
            "poi_1": {"entity_id": "poi_1", "item_type": "poi", "cost": "50.00", "currency": "JPY"}
        })
        candidates = retriever.retrieve_candidates_for_slot(None, None, item_type="poi")
        self.assertEqual(len(candidates), 1)

        # 3. Objection classification (Mock LLM)
        mock_llm = MockLLMAdapter()
        mock_llm.queue_json_response({
            "classification": "FIXABLE_TWEAK",
            "confidence_score": 0.9,
            "reasoning": "Timing tweak",
            "extracted_constraints": []
        })
        classifier = ObjectionClassifier(llm_client=mock_llm)
        class_res = classifier.classify_objection([{"user_id": "u1", "comment": "start later"}], current_round=1)
        self.assertEqual(class_res["classification"], "FIXABLE_TWEAK")

        # 4. Feasibility validation
        now = datetime.now(timezone.utc)
        val_res = validate_plan(
            {"title": "Test", "entity_type": "poi", "currency": "JPY", "cost_delta": "0.00"},
            {"item_type": "free", "starts_at": now, "ends_at": now + timedelta(hours=1)},
            {"base_currency": "JPY"}
        )
        self.assertTrue(val_res["valid"])

        # 5. Compromise generation
        mock_llm_gen = MockLLMAdapter()
        mock_llm_gen.queue_json_response({
            "action": "SELECT_CANDIDATE",
            "entity_id": "poi_1",
            "rationale": "Good compromise"
        })
        gen = CompromiseGenerator(llm_client=mock_llm_gen)
        comp_res = gen.generate_blended_plan(
            current_proposal={"proposal_id": 1, "cost": "50.00", "currency": "JPY"},
            no_vote_comments=[{"user_id": "u1", "comment": "different time"}],
            itinerary_item={"item_type": "free", "currency": "JPY", "starts_at": now, "ends_at": now + timedelta(hours=1)},
            trip_context={
                "base_currency": "JPY",
                "trusted_catalog_candidates": {"poi_1": {"cost": "50.00", "currency": "JPY", "duration_minutes": 30}},
                "bound_routing_evidence": {
                    "poi_1": {
                        "entity_id": "poi_1",
                        "origin_location": "loc",
                        "destination_location": "loc",
                        "date": "2026-11-01",
                        "outbound_minutes": 5,
                        "return_minutes": 5,
                        "is_stale": False
                    }
                },
                "operating_hours": {
                    "poi_1": {
                        "timezone": "UTC",
                        "intervals": [{"open": "00:00", "close": "23:59"}]
                    }
                },
                "buffer_arrival_minutes": 5,
                "buffer_departure_minutes": 5
            },
            current_round=1,
            eligible_candidates=[{"entity_id": "poi_1", "item_type": "poi", "cost": "50.00", "currency": "JPY", "title": "Test", "duration_minutes": 30}]
        )
        self.assertEqual(comp_res["action"], "BLENDED")

        # 6. Branch grouping
        mock_llm.queue_json_response({
            "branches": [
                {"title": "Track 1", "member_user_ids": ["u1"]}
            ]
        })
        grouper = BranchGroupingService(llm_client=mock_llm)
        group_res = grouper.group_into_branches(
            [{"user_id": "u1", "comment": "solo"}],
            {"item_type": "meal"},
            {"base_currency": "JPY"}
        )
        self.assertEqual(group_res["action"], "PROPOSED_PARTITION")


if __name__ == "__main__":
    unittest.main()

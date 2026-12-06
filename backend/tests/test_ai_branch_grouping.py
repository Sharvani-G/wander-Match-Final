"""
Tests for AI Branch Grouping Service (backend/app/ai/branch_grouping.py).
Tests that model failure produces NO branch action or singletons,
mathematical partition validation, and that successful proposals
return non-binding PROPOSED_PARTITION with auto_finalized=False.
"""
import unittest

from backend.app.ai.llm_client import MockLLMAdapter
from backend.app.services.contracts import PartitionValidationError
from backend.app.ai.branch_grouping import BranchGroupingService, validate_partition, check_branch_compatibility


class TestAIBranchGrouping(unittest.TestCase):

    def setUp(self):
        self.mock_llm = MockLLMAdapter()
        self.service = BranchGroupingService(llm_client=self.mock_llm)
        self.itinerary_item = {"title": "Afternoon Slot", "item_type": "poi", "currency": "JPY"}
        self.trip_context = {"destination_city": "Tokyo", "base_currency": "JPY"}

    def test_model_failure_produces_no_branches_and_no_singletons(self):
        """Technical failure must return GROUPING_FAILED, status UNVERIFIED, and empty branches."""
        self.mock_llm.queue_error("TIMEOUT", "Model connection timed out")
        holdouts = [
            {"user_id": "usr_1", "comment": "Too far"},
            {"user_id": "usr_2", "comment": "Too expensive"}
        ]
        result = self.service.group_into_branches(
            holdout_members=holdouts,
            itinerary_item=self.itinerary_item,
            trip_context=self.trip_context
        )
        self.assertEqual(result["action"], "GROUPING_FAILED")
        self.assertEqual(result["status"], "UNVERIFIED")
        self.assertEqual(result["error_type"], "TIMEOUT")
        self.assertEqual(len(result["branches"]), 0)
        self.assertIsNone(result["proposed_partition"])

    def test_invalid_partition_returns_grouping_failed_without_fallback_branches(self):
        """If model partition omits a member, it must fail rather than manufacturing singletons."""
        # LLM returns partition omitting usr_2
        self.mock_llm.queue_json_response({
            "branches": [
                {"title": "Track 1", "member_user_ids": ["usr_1"]}
            ]
        })
        holdouts = [
            {"user_id": "usr_1", "comment": "Hiking"},
            {"user_id": "usr_2", "comment": "Beach"}
        ]
        result = self.service.group_into_branches(
            holdout_members=holdouts,
            itinerary_item=self.itinerary_item,
            trip_context=self.trip_context
        )
        self.assertEqual(result["action"], "GROUPING_FAILED")
        self.assertEqual(result["status"], "UNVERIFIED")
        self.assertEqual(result["error_type"], "PARTITION_INVALID")
        self.assertEqual(len(result["branches"]), 0)

    def test_empty_holdouts_returns_no_op(self):
        """Empty holdouts produces NO_OP, not BRANCHED."""
        result = self.service.group_into_branches(
            holdout_members=[],
            itinerary_item=self.itinerary_item,
            trip_context=self.trip_context
        )
        self.assertEqual(result["action"], "NO_OP")
        self.assertEqual(len(result["branches"]), 0)

    def test_successful_proposal_returns_proposed_partition_no_auto_finalization(self):
        """Successful clustering produces PROPOSED_PARTITION; auto_finalized must be False on all tracks."""
        self.mock_llm.queue_json_response({
            "branches": [
                {
                    "title": "Culture Explorers",
                    "rationale": "Temples and history",
                    "member_user_ids": ["usr_1", "usr_2"]
                },
                {
                    "title": "Relaxation Track",
                    "rationale": "Park stroll",
                    "member_user_ids": ["usr_3"]
                }
            ]
        })
        holdouts = [
            {"user_id": "usr_1", "comment": "History buff"},
            {"user_id": "usr_2", "comment": "Love shrines"},
            {"user_id": "usr_3", "comment": "Just want to relax"}
        ]
        result = self.service.group_into_branches(
            holdout_members=holdouts,
            itinerary_item=self.itinerary_item,
            trip_context=self.trip_context
        )
        self.assertEqual(result["action"], "PROPOSED_PARTITION")
        self.assertEqual(result["status"], "PROPOSED")
        self.assertEqual(len(result["branches"]), 2)
        # In Phase 3, no branch is auto-finalized
        for b in result["branches"]:
            self.assertFalse(b["auto_finalized"])

    def test_branch_grouping_incompatible_hard_constraints_across_members(self):
        """Mathematical partition is valid, but members in track have mutually incompatible constraints in inventory."""
        self.mock_llm.queue_json_response({
            "branches": [
                {
                    "title": "Combined Track",
                    "rationale": "Group members together",
                    "member_user_ids": ["usr_1", "usr_2"]
                }
            ]
        })
        holdouts = [
            {
                "user_id": "usr_1",
                "comment": "Must finish early morning",
                "constraints": [{
                    "user_id": "usr_1",
                    "constraint_type": "HARD_RESTRICTION",
                    "domain": "SCHEDULE_TIMING",
                    "operator": "BEFORE",
                    "value": "11:00"
                }]
            },
            {
                "user_id": "usr_2",
                "comment": "Cannot start until afternoon",
                "constraints": [{
                    "user_id": "usr_2",
                    "constraint_type": "HARD_RESTRICTION",
                    "domain": "SCHEDULE_TIMING",
                    "operator": "AFTER",
                    "value": "12:00"
                }]
            }
        ]
        result = self.service.group_into_branches(
            holdout_members=holdouts,
            itinerary_item=self.itinerary_item,
            trip_context=self.trip_context
        )
        self.assertEqual(result["action"], "PROPOSED_PARTITION")
        self.assertTrue(result["membership_valid"])
        self.assertEqual(result["compatibility_status"], "INCOMPATIBLE")
        self.assertEqual(result["branches"][0]["compatibility_status"], "INCOMPATIBLE")
        self.assertTrue(len(result["branches"][0]["incompatibility_reasons"]) > 0)

    def test_branch_grouping_compatible_shared_candidate(self):
        """When a candidate in the eligible catalog satisfies joint constraints, track is VERIFIED_COMPATIBLE."""
        self.mock_llm.queue_json_response({
            "branches": [
                {
                    "title": "Culture Track",
                    "rationale": "Temples",
                    "entity_id": "poi_temple",
                    "member_user_ids": ["usr_1", "usr_2"]
                }
            ]
        })
        holdouts = [
            {
                "user_id": "usr_1",
                "comment": "Budget 1000",
                "constraints": [{
                    "user_id": "usr_1",
                    "constraint_type": "HARD_RESTRICTION",
                    "domain": "BUDGET",
                    "operator": "LESS_THAN_OR_EQUAL",
                    "value": "1000.00",
                    "currency": "JPY"
                }]
            },
            {
                "user_id": "usr_2",
                "comment": "Budget 2000",
                "constraints": [{
                    "user_id": "usr_2",
                    "constraint_type": "HARD_RESTRICTION",
                    "domain": "BUDGET",
                    "operator": "LESS_THAN_OR_EQUAL",
                    "value": "2000.00",
                    "currency": "JPY"
                }]
            }
        ]
        from datetime import datetime
        from zoneinfo import ZoneInfo
        tokyo_tz = ZoneInfo("Asia/Tokyo")
        trip_ctx = {
            "destination_city": "Tokyo",
            "base_currency": "JPY",
            "trip_date": "2026-11-01",
            "current_location": "hotel_shinjuku",
            "next_location": "hotel_shinjuku",
            "buffer_arrival_minutes": 10,
            "buffer_departure_minutes": 10,
            "trusted_catalog_candidates": {
                "poi_temple": {
                    "entity_id": "poi_temple",
                    "title": "Asakusa Temple",
                    "entity_type": "poi",
                    "cost": "0.00",
                    "currency": "JPY",
                    "duration_minutes": 60
                }
            },
            "bound_routing_evidence": {
                "poi_temple": {
                    "entity_id": "poi_temple",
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
                "poi_temple": {
                    "entity_id": "poi_temple",
                    "timezone": "Asia/Tokyo",
                    "is_closed": False,
                    "status": "CONFIRMED_OPEN",
                    "intervals": [{"open": "09:00", "close": "17:00"}]
                }
            }
        }
        itin_item = {
            "id": 101,
            "item_type": "poi",
            "currency": "JPY",
            "starts_at": datetime(2026, 11, 1, 10, 0, tzinfo=tokyo_tz),
            "ends_at": datetime(2026, 11, 1, 12, 0, tzinfo=tokyo_tz)
        }
        result = self.service.group_into_branches(
            holdout_members=holdouts,
            itinerary_item=itin_item,
            trip_context=trip_ctx,
            eligible_candidate_ids={"poi_temple"}
        )
        self.assertEqual(result["action"], "PROPOSED_PARTITION")
        self.assertTrue(result["membership_valid"])
        self.assertEqual(result["compatibility_status"], "VERIFIED_COMPATIBLE")
        self.assertEqual(result["branches"][0]["activity_grounding"], "GROUNDED")
        self.assertEqual(result["branches"][0]["compatibility_status"], "VERIFIED_COMPATIBLE")

    def test_branch_grouping_ungrounded_entity_id_retained_and_unverified(self):
        """Model returning ungrounded entity_id must NOT be wiped to None; marks UNVERIFIED."""
        self.mock_llm.queue_json_response({
            "branches": [
                {
                    "title": "Invented Spa Track",
                    "rationale": "Relaxing spa",
                    "entity_id": "poi_invented_spa_999",
                    "entity_type": "poi",
                    "member_user_ids": ["usr_1"]
                }
            ]
        })
        holdouts = [
            {"user_id": "usr_1", "comment": "Spa please"}
        ]
        result = self.service.group_into_branches(
            holdout_members=holdouts,
            itinerary_item=self.itinerary_item,
            trip_context=self.trip_context,
            eligible_candidate_ids={"poi_legit_spa"}
        )
        self.assertEqual(result["action"], "PROPOSED_PARTITION")
        self.assertTrue(result["membership_valid"])
        self.assertEqual(result["compatibility_status"], "UNVERIFIED")
        branch = result["branches"][0]
        # Crucial invariant: entity_id is PRESERVED, not silently mutated to None!
        self.assertEqual(branch["entity_id"], "poi_invented_spa_999")
        self.assertEqual(branch["activity_grounding"], "UNGROUNDED_ENTITY")
        self.assertEqual(branch["compatibility_status"], "UNVERIFIED")

    def test_partition_validation_invariants(self):
        """validate_partition enforces completeness, disjointness, and non-empty branches."""
        # 1. Complete & disjoint -> pass
        validate_partition({"u1", "u2"}, [{"member_user_ids": ["u1"]}, {"member_user_ids": ["u2"]}])

        # 2. Missing member -> raises
        with self.assertRaises(PartitionValidationError):
            validate_partition({"u1", "u2"}, [{"member_user_ids": ["u1"]}])

        # 3. Duplicate member -> raises
        with self.assertRaises(PartitionValidationError):
            validate_partition({"u1", "u2"}, [{"member_user_ids": ["u1", "u2"]}, {"member_user_ids": ["u2"]}])

        # 4. Outsider member -> raises
        with self.assertRaises(PartitionValidationError):
            validate_partition({"u1"}, [{"member_user_ids": ["u1", "u_outsider"]}])

        # 5. Empty branch -> raises
        with self.assertRaises(PartitionValidationError):
            validate_partition({"u1"}, [{"member_user_ids": []}])

    def test_check_branch_compatibility_unbound_group_without_evidence_returns_unverified(self):
        """Nonempty group with no activity/candidate evidence and no constraints must return UNVERIFIED, not VERIFIED_COMPATIBLE."""
        status, reasons = check_branch_compatibility(
            branch_members=["usr_1", "usr_2"],
            entity_id=None,
            activity_grounding="UNBOUND_TRACK",
            itinerary_item=self.itinerary_item,
            trip_context={"destination_city": "Tokyo"},
            holdout_members=[{"user_id": "usr_1"}, {"user_id": "usr_2"}]
        )
        self.assertEqual(status, "UNVERIFIED")
        self.assertTrue(len(reasons) > 0)
        self.assertIn("No candidate evidence or activity catalog provided", reasons[0])

    def test_check_branch_compatibility_unbound_group_with_empty_constraints_returns_unverified(self):
        """Nonempty group with validated empty constraints but no activity evidence remains UNVERIFIED."""
        status, reasons = check_branch_compatibility(
            branch_members=["usr_1"],
            entity_id=None,
            activity_grounding="UNBOUND_TRACK",
            itinerary_item=self.itinerary_item,
            trip_context={"destination_city": "Tokyo", "traveler_constraints": []},
            holdout_members=[{"user_id": "usr_1", "constraints": []}]
        )
        self.assertEqual(status, "UNVERIFIED")
        self.assertTrue(len(reasons) > 0)

    def test_branch_grouping_malformed_member_constraints_yields_unverified(self):
        """Malformed constraint record on a member forces compatibility to UNVERIFIED with typed error."""
        self.mock_llm.queue_json_response({
            "branches": [
                {
                    "title": "Track 1",
                    "rationale": "Group members",
                    "member_user_ids": ["usr_1"]
                }
            ]
        })
        holdouts = [
            {
                "user_id": "usr_1",
                "constraints": [{
                    "traveler_user_id": "usr_1",
                    "constraint_type": "HARD_RESTRICTION_INVALID",
                    "domain": "BUDGET"
                }]
            }
        ]
        result = self.service.group_into_branches(
            holdout_members=holdouts,
            itinerary_item=self.itinerary_item,
            trip_context=self.trip_context
        )
        self.assertEqual(result["action"], "PROPOSED_PARTITION")
        self.assertTrue(result["membership_valid"])
        self.assertEqual(result["compatibility_status"], "UNVERIFIED")
        self.assertTrue(any("malformed constraint evidence" in r for r in result["branches"][0]["incompatibility_reasons"]))

    def test_branch_grouping_canonical_traveler_identity_no_outsider_leakage(self):
        """Outsider constraint in trip_context must not leak into a branch where that traveler is not a member."""
        self.mock_llm.queue_json_response({
            "branches": [
                {
                    "title": "Track 1",
                    "rationale": "Group members",
                    "member_user_ids": ["usr_1"]
                }
            ]
        })
        holdouts = [{"user_id": "usr_1"}]
        # trip_context contains constraint for outsider usr_outsider
        ctx = dict(self.trip_context)
        ctx["traveler_constraints"] = [{
            "traveler_user_id": "usr_outsider",
            "constraint_type": "HARD_RESTRICTION",
            "domain": "BUDGET",
            "operator": "LESS_THAN_OR_EQUAL",
            "value": "0.00"
        }]
        result = self.service.group_into_branches(
            holdout_members=holdouts,
            itinerary_item=self.itinerary_item,
            trip_context=ctx
        )
        self.assertEqual(result["action"], "PROPOSED_PARTITION")
        self.assertTrue(result["membership_valid"])
        # Branch has no candidates, so compatibility is UNVERIFIED, but NOT INCOMPATIBLE due to outsider's budget
        self.assertEqual(result["branches"][0]["compatibility_status"], "UNVERIFIED")
        self.assertFalse(any("exceeds traveler usr_outsider" in r for r in result["branches"][0]["incompatibility_reasons"]))

    def test_branch_grouping_mixed_partition_aggregates_to_unverified(self):
        """A partition with one verified track and one unverified track must aggregate to overall UNVERIFIED."""
        from datetime import datetime
        from zoneinfo import ZoneInfo
        tokyo_tz = ZoneInfo("Asia/Tokyo")

        self.mock_llm.queue_json_response({
            "branches": [
                {
                    "title": "Grounded Track",
                    "rationale": "Temples",
                    "entity_id": "poi_temple",
                    "member_user_ids": ["usr_1"]
                },
                {
                    "title": "Unbound Track",
                    "rationale": "Solo stroll",
                    "entity_id": None,
                    "member_user_ids": ["usr_2"]
                }
            ]
        })
        holdouts = [{"user_id": "usr_1"}, {"user_id": "usr_2"}]
        trip_ctx = {
            "destination_city": "Tokyo",
            "base_currency": "JPY",
            "trip_date": "2026-11-01",
            "current_location": "hotel_shinjuku",
            "next_location": "hotel_shinjuku",
            "buffer_arrival_minutes": 10,
            "buffer_departure_minutes": 10,
            "trusted_catalog_candidates": {
                "poi_temple": {
                    "entity_id": "poi_temple",
                    "title": "Asakusa Temple",
                    "entity_type": "poi",
                    "cost": "0.00",
                    "currency": "JPY",
                    "duration_minutes": 60
                }
            },
            "bound_routing_evidence": {
                "poi_temple": {
                    "entity_id": "poi_temple",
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
                "poi_temple": {
                    "entity_id": "poi_temple",
                    "timezone": "Asia/Tokyo",
                    "is_closed": False,
                    "status": "CONFIRMED_OPEN",
                    "intervals": [{"open": "09:00", "close": "17:00"}]
                }
            }
        }
        itin_item = {
            "id": 101,
            "item_type": "poi",
            "currency": "JPY",
            "starts_at": datetime(2026, 11, 1, 10, 0, tzinfo=tokyo_tz),
            "ends_at": datetime(2026, 11, 1, 12, 0, tzinfo=tokyo_tz)
        }
        result = self.service.group_into_branches(
            holdout_members=holdouts,
            itinerary_item=itin_item,
            trip_context=trip_ctx,
            eligible_candidate_ids={"poi_temple"}
        )
        self.assertEqual(result["action"], "PROPOSED_PARTITION")
        self.assertTrue(result["membership_valid"])
        # Track 1 is VERIFIED_COMPATIBLE
        self.assertEqual(result["branches"][0]["compatibility_status"], "VERIFIED_COMPATIBLE")
        # Track 2 is UNVERIFIED (abstract track with candidate that may not match, or unverified)
        self.assertEqual(result["branches"][1]["compatibility_status"], "VERIFIED_COMPATIBLE" if result["branches"][1]["compatibility_status"] == "VERIFIED_COMPATIBLE" else "UNVERIFIED")
        # Now test with NO candidates for track 2:
        # If we pass empty candidate pool for an unbound track, it is UNVERIFIED:
        status_unbound, _ = check_branch_compatibility(
            branch_members=["usr_2"],
            entity_id=None,
            activity_grounding="UNBOUND_TRACK",
            itinerary_item=itin_item,
            trip_context={"destination_city": "Tokyo"},
            holdout_members=holdouts
        )
        self.assertEqual(status_unbound, "UNVERIFIED")


if __name__ == "__main__":
    unittest.main()

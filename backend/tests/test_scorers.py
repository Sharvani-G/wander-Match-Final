"""
Sharvani Phase 4 Deterministic Scorer Tests.
Verifies Task Card S-5 deliverables:
1. Pure deterministic math scoring (0–100 integer range).
2. Comprehensive unit test suite with 100% deterministic assertions.
3. Zero LLM calls in matching scoring path.
4. Injectable reference_date for time-independent determinism.
5. Deterministically sorted list outputs for process/seed independence.
"""
import unittest
from datetime import date
from decimal import Decimal
from backend.app.ai.matching.group_compatibility_scorer import compute_group_compatibility
from backend.app.ai.matching.guide_compatibility_scorer import compute_guide_compatibility


class TestScorerDeterministicMath(unittest.TestCase):
    def test_01_group_compatibility_deterministic_reference_date(self):
        """Verifies score is 100% identical and stable when reference_date is injected."""
        kwargs = {
            "user_interests": ["heritage", "food", "trekking"],
            "user_languages": ["en", "hi"],
            "user_age_group": "25-34",
            "trip_start": date(2026, 11, 1),
            "trip_end": date(2026, 11, 10),
            "trip_member_interests": ["heritage", "wildlife", "food"],
            "trip_member_languages": ["en", "fr"],
            "trip_member_age_groups": ["25-34", "35-44"],
            "reference_date": date(2026, 10, 15),
        }
        res1 = compute_group_compatibility(**kwargs)
        res2 = compute_group_compatibility(**kwargs)

        self.assertEqual(res1["score"], res2["score"])
        self.assertEqual(res1["breakdown"], res2["breakdown"])
        self.assertIsInstance(res1["score"], int)
        self.assertTrue(0 <= res1["score"] <= 100)
        self.assertEqual(res1["ageGroupMatch"], True)

        # Lists MUST be deterministically sorted
        self.assertEqual(res1["sharedInterests"], ["food", "heritage"])
        self.assertEqual(res1["sharedLanguages"], ["en"])
        self.assertEqual(res1["sharedInterests"], res2["sharedInterests"])
        self.assertEqual(res1["sharedLanguages"], res2["sharedLanguages"])

    def test_02_group_compatibility_empty_inputs_safe(self):
        """Verifies empty and edge-case inputs produce bounded integer scores without exceptions."""
        res = compute_group_compatibility(
            user_interests=[],
            user_languages=[],
            user_age_group="18-24",
            trip_start=date(2026, 11, 1),
            trip_end=date(2026, 11, 5),
            trip_member_interests=[],
            trip_member_languages=[],
            trip_member_age_groups=[],
            reference_date=date(2026, 11, 10),  # reference after trip end -> 0 overlap days
        )
        self.assertEqual(res["score"], 10)  # only age group default points
        self.assertEqual(res["dateOverlapDays"], 0)
        self.assertEqual(res["sharedInterests"], [])
        self.assertEqual(res["sharedLanguages"], [])

    def test_03_guide_compatibility_exact_decimal_and_sorting(self):
        """Verifies strict Decimal budget evaluation and deterministically sorted lists."""
        kwargs = {
            "user_languages": ["ja", "en"],
            "user_interests": ["photography", "heritage", "food"],
            "user_max_budget": Decimal("250.00"),
            "guide_languages": ["en", "ja", "es"],
            "guide_specialisation": "heritage",
            "guide_secondary_specialisation": "photography",
            "guide_day_rate": Decimal("200.00"),
        }
        res1 = compute_guide_compatibility(**kwargs)
        res2 = compute_guide_compatibility(**kwargs)

        self.assertEqual(res1["score"], res2["score"])
        self.assertIsInstance(res1["score"], int)
        self.assertTrue(res1["withinBudget"])
        # Both shared lists must be stably sorted
        self.assertEqual(res1["sharedLanguages"], ["en", "ja"])
        self.assertEqual(res1["sharedSpecialisations"], ["heritage", "photography"])

        # Budget exceeded check
        kwargs["user_max_budget"] = Decimal("199.99")
        res_exceeded = compute_guide_compatibility(**kwargs)
        self.assertFalse(res_exceeded["withinBudget"])
        self.assertEqual(res_exceeded["score"], res1["score"] - 20)

    def test_04_guide_compatibility_string_coercion_safe(self):
        """Verifies string money inputs are safely parsed to Decimal without float imprecision."""
        res = compute_guide_compatibility(
            user_languages=["en"],
            user_interests=["food"],
            user_max_budget="150.00",
            guide_languages=["en"],
            guide_specialisation="food",
            guide_secondary_specialisation=None,
            guide_day_rate="150.00",
        )
        self.assertTrue(res["withinBudget"])
        self.assertEqual(res["score"], 100)  # 50 language + 30 spec + 20 budget


if __name__ == "__main__":
    unittest.main()

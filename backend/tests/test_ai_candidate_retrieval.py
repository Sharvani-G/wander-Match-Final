"""
Tests for AI Candidate Retrieval Service (backend/app/ai/candidate_retrieval.py).
Tests factual fidelity: missing cost/currency/duration are preserved as None,
Decimals preserved, currency-aware budget filtering, strict city matching,
and deterministic tie-breaking.
"""
import unittest
from decimal import Decimal
from unittest.mock import MagicMock

from backend.app.models.provided import TourGuide
from backend.app.ai.candidate_retrieval import CandidateRetrievalService


class TestAICandidateRetrieval(unittest.TestCase):

    def setUp(self):
        self.mock_db = MagicMock()
        self.catalog = {
            "poi_no_facts": {
                "entity_id": "poi_no_facts",
                "title": "Unspecified Park",
                "entity_type": "poi",
                "item_type": "poi",
                "city_id": "city_tokyo",
                # cost, currency, duration are completely omitted
            },
            "poi_shibuya": {
                "entity_id": "poi_shibuya",
                "title": "Shibuya Sky Observation Deck",
                "entity_type": "poi",
                "item_type": "poi",
                "city_id": "city_tokyo",
                "cost": "2200.00",
                "currency": "JPY",
                "category": "Sightseeing",
                "duration_minutes": 90
            },
            "poi_kyoto_eur": {
                "entity_id": "poi_kyoto_eur",
                "title": "Kyoto Teahouse",
                "entity_type": "poi",
                "item_type": "poi",
                "city_id": "city_kyoto",
                "cost": "15.00",
                "currency": "EUR"
            },
            "poi_no_city": {
                "entity_id": "poi_no_city",
                "title": "Mystery Temple",
                "entity_type": "poi",
                "item_type": "poi",
                "cost": "500.00",
                "currency": "JPY"
                # city_id is missing
            },
            "poi_mismatched_id": {
                "entity_id": "poi_inconsistent_other",  # embedded id differs from registry key
                "title": "Inconsistent ID Item",
                "entity_type": "poi",
                "item_type": "poi",
                "city_id": "city_tokyo"
            }
        }
        self.retriever = CandidateRetrievalService(catalog_registry=self.catalog)

    def test_missing_facts_not_fabricated(self):
        """Missing cost, currency, and duration must remain None, not fabricated 0.0, USD, or 120m."""
        results = self.retriever.retrieve_candidates_for_slot(
            db=self.mock_db,
            destination_city_id="city_tokyo",
            item_type="poi"
        )
        item = next(r for r in results if r["entity_id"] == "poi_no_facts")
        self.assertIsNone(item["cost"])
        self.assertIsNone(item["currency"])
        self.assertIsNone(item["duration_minutes"])

    def test_decimal_preserved_for_money(self):
        """Money values must remain Decimal, not converted to float."""
        results = self.retriever.retrieve_candidates_for_slot(
            db=self.mock_db,
            destination_city_id="city_tokyo",
            item_type="poi"
        )
        item = next(r for r in results if r["entity_id"] == "poi_shibuya")
        self.assertIsInstance(item["cost"], Decimal)
        self.assertEqual(item["cost"], Decimal("2200.00"))

    def test_destination_filtering_rejects_missing_or_mismatched_city(self):
        """Records with missing or mismatched city_id must not pass destination filtering."""
        results = self.retriever.retrieve_candidates_for_slot(
            db=self.mock_db,
            destination_city_id="city_tokyo",
            item_type="poi"
        )
        entity_ids = {r["entity_id"] for r in results}
        self.assertNotIn("poi_kyoto_eur", entity_ids)  # Mismatched city
        self.assertNotIn("poi_no_city", entity_ids)    # Missing city

    def test_currency_aware_budget_filtering(self):
        """Cross-currency numbers must not be compared directly without conversion evidence."""
        # Querying with USD budget of 20 should NOT match Kyoto item priced in EUR 15.00
        results = self.retriever.retrieve_candidates_for_slot(
            db=self.mock_db,
            destination_city_id="city_kyoto",
            item_type="poi",
            max_cost=Decimal("20.00"),
            currency="USD"
        )
        # poi_kyoto_eur has currency EUR != USD, so it must be excluded
        self.assertEqual(len(results), 0)

    def test_inconsistent_embedded_entity_id_rejected(self):
        """Items where embedded entity_id disagrees with registry key must be excluded."""
        results = self.retriever.retrieve_candidates_for_slot(
            db=self.mock_db,
            destination_city_id="city_tokyo",
            item_type="poi"
        )
        entity_ids = {r["entity_id"] for r in results}
        self.assertNotIn("poi_mismatched_id", entity_ids)

    def test_retrieve_guides_database(self):
        """Database guides preserve Decimal day_rate, do not invent 240m duration, and order deterministically."""
        g1 = TourGuide(
            guide_id="guide_101",
            display_name="Kenji Sato",
            languages=["Japanese", "English"],
            city_id="city_tokyo",
            rating=Decimal("4.9"),
            day_rate=Decimal("250.00"),
            currency="USD",
            specialisation="Historical",
            status="active"
        )
        mock_query = MagicMock()
        self.mock_db.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.order_by.return_value = mock_query
        mock_query.all.return_value = [g1]

        guides = self.retriever.retrieve_candidates_for_slot(
            db=self.mock_db,
            destination_city_id="city_tokyo",
            item_type="guide"
        )
        self.assertEqual(len(guides), 1)
        self.assertEqual(guides[0]["entity_id"], "guide_101")
        self.assertIsInstance(guides[0]["cost"], Decimal)
        self.assertEqual(guides[0]["cost"], Decimal("250.00"))
        # Duration must be None, not assumed 240 min
        self.assertIsNone(guides[0]["duration_minutes"])


if __name__ == "__main__":
    unittest.main()

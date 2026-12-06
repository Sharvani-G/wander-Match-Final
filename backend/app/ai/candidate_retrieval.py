"""
Grounded Candidate Retrieval Interface.
Queries authoritative database tables and registered catalog records to retrieve
candidate activities and guides matching trip context, budget, and constraints.
Does not fabricate missing prices, currencies, durations, or location matches.
"""
from typing import List, Dict, Any, Optional
from decimal import Decimal, InvalidOperation
from sqlalchemy.orm import Session
from backend.app.models.provided import TourGuide
from backend.app.ai.schemas import (
    CandidateActivity,
    LEGAL_ITEM_TYPES,
    LEGAL_CATALOG_ENTITY_TYPES
)


class CandidateRetrievalService:
    """
    Retrieves eligible candidates for slot proposals and compromise blending.
    Provides parameterized SQL/ORM filtering and support for trusted catalog registries.
    Never fabricates missing factual attributes (cost, currency, duration).
    """
    def __init__(self, catalog_registry: Optional[Dict[str, Dict[str, Any]]] = None):
        # In-memory registry maps entity_id -> item_data dict
        self.catalog_registry = catalog_registry or {}

    def register_catalog_item(self, entity_id: str, item_data: Dict[str, Any]):
        """
        Registers a catalog entity into the in-memory registry.
        Note: Registration establishes registry identity; it does NOT establish external
        price accuracy, inventory availability, opening hours, or routing feasibility.
        """
        self.catalog_registry[entity_id] = item_data

    def retrieve_candidates_for_slot(
        self,
        db: Optional[Session],
        destination_city_id: Optional[str],
        item_type: str = "poi",
        max_cost: Optional[Decimal] = None,
        currency: Optional[str] = None,
        excluded_categories: Optional[List[str]] = None,
        limit: int = 8
    ) -> List[Dict[str, Any]]:
        """
        Retrieves catalog candidates matching constraints.
        Enforces item_type and entity_type validation.
        Preserves missing facts as None rather than synthesizing zeroes or default durations.
        Applies currency-aware budget filtering without cross-currency numerical comparisons.
        Returns candidates in a deterministic order using declared tie-breakers.
        """
        if item_type not in LEGAL_ITEM_TYPES:
            raise ValueError(f"Invalid item_type '{item_type}'. Must be one of {sorted(LEGAL_ITEM_TYPES)}")

        results: List[Dict[str, Any]] = []
        excluded_set = set(excluded_categories or [])

        # 1. Guide retrieval from database
        if item_type == "guide" and db is not None:
            query = db.query(TourGuide).filter(TourGuide.status == "active")
            if destination_city_id:
                query = query.filter(TourGuide.city_id == destination_city_id)
            if max_cost is not None and currency:
                query = query.filter(TourGuide.currency == currency, TourGuide.day_rate <= max_cost)

            # Deterministic ordering by rating (descending), then guide_id
            guides = query.order_by(TourGuide.rating.desc().nullslast(), TourGuide.guide_id.asc()).all()
            for g in guides:
                cost_dec = None
                if g.day_rate is not None:
                    try:
                        cost_dec = Decimal(str(g.day_rate))
                    except (InvalidOperation, ValueError):
                        cost_dec = None

                results.append({
                    "entity_id": g.guide_id,
                    "title": f"Tour Guide: {g.display_name}",
                    "candidate_title": f"Tour Guide: {g.display_name}",
                    "entity_type": "guide",
                    "item_type": "guide",
                    "category": g.specialisation or "General Guide",
                    "cost": cost_dec,
                    "currency": g.currency,
                    "duration_minutes": None,  # Guides are full-day sessions, no assumed half-day
                    "rating": float(g.rating) if g.rating is not None else None,
                    "city_id": g.city_id,
                    "provenance": "database:tour_guides",
                    "evidence_status": "DATABASE_RECORD_MATCHED"
                })

        # 2. Registered catalog records
        for entity_id, data in self.catalog_registry.items():
            # Identity consistency check
            embedded_id = data.get("entity_id")
            if embedded_id and embedded_id != entity_id:
                # Reject inconsistent entity_id
                continue

            cat_item_type = data.get("item_type", "poi")
            if cat_item_type != item_type:
                continue

            entity_type = data.get("entity_type", "poi")
            if entity_type not in LEGAL_CATALOG_ENTITY_TYPES:
                continue

            # Strict destination location check: if destination_city_id is required,
            # records with missing or mismatched city_id must not pass silently
            if destination_city_id:
                rec_city = data.get("city_id")
                if not rec_city or rec_city != destination_city_id:
                    continue

            # Parse cost as Decimal without converting to float or defaulting to zero
            cost_raw = data.get("cost")
            cost_dec = None
            if cost_raw is not None:
                try:
                    cost_dec = Decimal(str(cost_raw))
                except (InvalidOperation, ValueError):
                    cost_dec = None

            rec_currency = data.get("currency")

            # Currency-aware budget filtering
            if max_cost is not None:
                if cost_dec is None:
                    # Missing cost cannot prove budget satisfaction
                    continue
                if currency and rec_currency and rec_currency != currency:
                    # Incompatible currencies without exchange rate evidence cannot be compared
                    continue
                if cost_dec > max_cost:
                    continue

            category = data.get("category", "General")
            if category in excluded_set:
                continue

            # Duration: preserve None if missing, do not synthesize 120 minutes
            duration_raw = data.get("duration_minutes")
            dur_mins = int(duration_raw) if (duration_raw is not None and isinstance(duration_raw, (int, str)) and str(duration_raw).isdigit()) else None

            results.append({
                "entity_id": entity_id,
                "title": data.get("title") or data.get("name") or "Unnamed",
                "candidate_title": data.get("title") or data.get("name") or "Unnamed",
                "entity_type": entity_type,
                "item_type": cat_item_type,
                "category": category,
                "cost": cost_dec,
                "currency": rec_currency,
                "duration_minutes": dur_mins,
                "latitude": data.get("latitude"),
                "longitude": data.get("longitude"),
                "city_id": data.get("city_id"),
                "dietary_tags": data.get("dietary_tags", []),
                "accessibility_tags": data.get("accessibility_tags", []),
                "provenance": data.get("provenance", "catalog_registry"),
                "evidence_status": "REGISTRY_IDENTITY_CONFIRMED"
            })

        # Deterministic sorting tie-breaker:
        # Sort by: (cost is None, cost, entity_id)
        results.sort(key=lambda x: (x["cost"] is None, x["cost"] if x["cost"] is not None else Decimal(0), x["entity_id"]))
        return results[:limit]

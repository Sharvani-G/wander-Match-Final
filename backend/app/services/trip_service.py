"""
Sharvani Trip & Itinerary Domain Service.
Implements authorized trip retrieval, membership verification, and atomic CAS itinerary updates.
Enforces actor context on private reads, role governance (owner/editor vs viewer),
Mode A admin-only direct edits, finite non-negative monetary Decimal validation,
and single transaction atomicity.
"""
from typing import Dict, Any, Optional
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone, timedelta
import math
from sqlalchemy.orm import Session
from backend.app.models.provided import Trip, TripMember, Itinerary, ItineraryItem, User, City
from backend.app.models.additive import RevisionHistory, Branch, SlotConsensus
from backend.app.services.contracts import (
    EntityNotFoundError,
    UnauthorizedDomainActionError,
    VersionConflictError,
    InvalidStateTransitionError,
    MalformedPayloadError,
    IncompletePricingExportError,
    MixedCurrencyExportError,
    UnconfirmedSlotsExportError,
    AmbiguousActiveItineraryError,
    SUPPORTED_CANONICAL_CURRENCIES,
    DomainError
)

class TripDomainService:
    def verify_trip_membership(self, db: Session, trip_id: str, user_id: str) -> bool:
        """Pure query: Checks whether user_id is an active member of trip_id."""
        if not trip_id or not user_id:
            return False
        member = db.query(TripMember).filter(
            TripMember.trip_id == trip_id,
            TripMember.user_id == user_id,
            TripMember.status == "active"
        ).first()
        return member is not None

    def get_trip(self, db: Session, trip_id: str, actor_user_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Retrieves trip attributes.
        Requires actor_user_id context to access private / unpublished trips.
        """
        if not trip_id:
            raise EntityNotFoundError("Trip ID must not be empty")

        trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
        if not trip:
            raise EntityNotFoundError(f"Trip '{trip_id}' not found")

        # Unless trip is explicitly published for public discovery, require active membership
        is_public = (trip.status == "published")
        if not is_public:
            if not actor_user_id or not self.verify_trip_membership(db, trip_id, actor_user_id):
                raise UnauthorizedDomainActionError(
                    f"Actor '{actor_user_id}' is not authorized to access private trip '{trip_id}'"
                )

        return {
            "trip_id": trip.trip_id,
            "owner_user_id": trip.owner_user_id,
            "title": trip.title,
            "status": trip.status,
            "mode": trip.mode,
            "is_group_trip": trip.is_group_trip,
            "destination_city_id": trip.destination_city_id
        }

    def get_itinerary_with_items(self, db: Session, itinerary_id: str, actor_user_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Retrieves active itinerary and items.
        Requires actor_user_id to be an active member of parent trip.
        Monetary amounts are represented as exact formatted strings.
        """
        if not itinerary_id:
            raise EntityNotFoundError("Itinerary ID must not be empty")

        itinerary = db.query(Itinerary).filter(Itinerary.itinerary_id == itinerary_id).first()
        if not itinerary:
            raise EntityNotFoundError(f"Itinerary '{itinerary_id}' not found")

        if not actor_user_id or not self.verify_trip_membership(db, itinerary.trip_id, actor_user_id):
            raise UnauthorizedDomainActionError(
                f"Actor '{actor_user_id}' is not authorized to view itinerary '{itinerary_id}'"
            )

        items = db.query(ItineraryItem).filter(
            ItineraryItem.itinerary_id == itinerary_id
        ).order_by(ItineraryItem.day_index, ItineraryItem.sort_order).all()

        return {
            "itinerary_id": itinerary.itinerary_id,
            "trip_id": itinerary.trip_id,
            "version": itinerary.version,
            "is_active": itinerary.is_active,
            "items": [
                {
                    "item_id": itm.item_id,
                    "title": itm.title,
                    "cost": f"{Decimal(str(itm.cost)):.2f}" if itm.cost is not None else None,
                    "currency": itm.currency,
                    "day_index": itm.day_index,
                    "sort_order": itm.sort_order,
                    "locked": itm.locked,
                    "status": itm.status
                }
                for itm in items
            ]
        }

    def update_itinerary_version_cas(self, db: Session, itinerary_id: str, expected_version: int, commit: bool = True) -> int:
        """
        Internal CAS update helper:
        UPDATE itineraries SET version = version + 1 WHERE itinerary_id = :id AND version = :expected;
        Raises VersionConflictError if 0 rows affected.
        """
        result = db.query(Itinerary).filter(
            Itinerary.itinerary_id == itinerary_id,
            Itinerary.version == expected_version
        ).update(
            {"version": Itinerary.version + 1, "updated_at": datetime.now(timezone.utc)},
            synchronize_session="fetch"
        )
        if result == 0:
            if commit:
                db.rollback()
            raise VersionConflictError(
                f"Concurrent modification detected on itinerary '{itinerary_id}'. Expected version {expected_version}."
            )
        if commit:
            db.commit()
        return expected_version + 1

    def update_itinerary_item_atomically(
        self,
        db: Session,
        item_id: str,
        expected_version: int,
        actor_user_id: str,
        title: Optional[str] = None,
        cost: Optional[Decimal] = None,
        currency: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Updates master itinerary item fields and atomically increments itinerary version via CAS.
        Enforces:
        1. Item exists and belongs to active itinerary
        2. Item is not locked
        3. Actor is active trip member with editor or owner role (viewers rejected)
        4. In Mode A, direct editing is restricted to trip owner/admin
        5. Monetary values validated (finite, non-negative Decimal)
        6. Single atomic transaction with RevisionHistory snapshot
        """
        try:
            # 1. Query item
            item = db.query(ItineraryItem).filter(ItineraryItem.item_id == item_id).first()
            if not item:
                raise EntityNotFoundError(f"ItineraryItem '{item_id}' not found")

            # 2. Query itinerary
            itinerary = db.query(Itinerary).filter(Itinerary.itinerary_id == item.itinerary_id).first()
            if not itinerary:
                raise EntityNotFoundError(f"Parent itinerary '{item.itinerary_id}' not found")

            if not itinerary.is_active:
                raise InvalidStateTransitionError(f"Cannot edit item on inactive itinerary '{itinerary.itinerary_id}'")

            if item.locked:
                raise InvalidStateTransitionError(f"ItineraryItem '{item_id}' is locked and cannot be edited directly")

            # 3. Check membership & role
            member = db.query(TripMember).filter(
                TripMember.trip_id == itinerary.trip_id,
                TripMember.user_id == actor_user_id,
                TripMember.status == "active"
            ).first()
            if not member:
                raise UnauthorizedDomainActionError(
                    f"User '{actor_user_id}' is not an active member of trip '{itinerary.trip_id}'"
                )

            if member.role == "viewer":
                raise UnauthorizedDomainActionError(
                    f"User '{actor_user_id}' has role 'viewer' and is not authorized to edit itinerary items"
                )

            # 4. Mode A check
            trip = db.query(Trip).filter(Trip.trip_id == itinerary.trip_id).first()
            if not trip:
                raise EntityNotFoundError(f"Parent trip '{itinerary.trip_id}' not found")

            if trip.mode == "Mode A":
                if actor_user_id != trip.owner_user_id and member.role != "owner":
                    raise UnauthorizedDomainActionError(
                        f"In Mode A, only trip owner/admin can directly mutate master itinerary items"
                    )

            # 5. Input Validation
            clean_title = None
            if title is not None:
                clean_title = title.strip()
                if not clean_title:
                    raise MalformedPayloadError("Title cannot be empty")

            validated_cost = None
            if cost is not None:
                if isinstance(cost, bool):
                    raise MalformedPayloadError("Cost cannot be a boolean")
                if isinstance(cost, str) and ("e" in cost.lower()):
                    raise MalformedPayloadError("Cost cannot use scientific notation")
                try:
                    dec_cost = Decimal(str(cost))
                except (InvalidOperation, TypeError, ValueError):
                    raise MalformedPayloadError(f"Invalid monetary cost: '{cost}'")

                if dec_cost.is_nan() or dec_cost.is_infinite():
                    raise MalformedPayloadError("Cost must be a finite number")
                if dec_cost < Decimal("0.00"):
                    raise MalformedPayloadError("Item cost cannot be negative")
                if dec_cost.as_tuple().exponent < -2:
                    raise MalformedPayloadError("Item cost cannot have more than 2 decimal places")
                if abs(dec_cost) >= Decimal("10000000000"):
                    raise MalformedPayloadError("Item cost exceeds maximum permitted scale")
                validated_cost = dec_cost

            clean_currency = None
            if currency is not None:
                clean_currency = currency.strip().upper()
                if clean_currency not in SUPPORTED_CANONICAL_CURRENCIES:
                    raise MalformedPayloadError(f"Unsupported canonical currency code: '{currency}'")

            # 6. Execute atomic CAS update on itinerary version without early commit
            new_version = self.update_itinerary_version_cas(db, itinerary.itinerary_id, expected_version, commit=False)

            # 7. Mutate item fields
            if clean_title is not None:
                item.title = clean_title
            if validated_cost is not None:
                item.cost = validated_cost
            if clean_currency is not None:
                item.currency = clean_currency
            item.updated_at = datetime.now(timezone.utc)

            # 8. Record audit snapshot
            rev = RevisionHistory(
                revision_id=f"rev_{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S%f')[:18]}",
                item_id=item_id,
                version_number=new_version,
                snapshot_data={
                    "event": "ITEM_UPDATED",
                    "title": item.title,
                    "cost": f"{Decimal(str(item.cost)):.2f}" if item.cost is not None else None,
                    "currency": item.currency,
                    "updated_by": actor_user_id
                },
                created_by=actor_user_id
            )
            db.add(rev)
            db.commit()

            return {
                "item_id": item.item_id,
                "itinerary_id": item.itinerary_id,
                "title": item.title,
                "cost": f"{Decimal(str(item.cost)):.2f}" if item.cost is not None else None,
                "currency": item.currency,
                "version": new_version
            }
        except Exception:
            db.rollback()
            raise

    def get_itinerary_export_payload(
        self,
        db: Session,
        trip_id: str,
        actor_user_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Builds the authoritative ItineraryExportPayload conforming to docs/NIKITHA.md §11 (FR-EXP-01).
        Enforces:
        - Active trip membership for actor_user_id.
        - Strict active itinerary selection (rejects missing or ambiguous active state fail-closed).
        - Export eligibility: all slots must be confirmed (rejects IN_CONSENSUS, EMPTY, BRANCHED, proposed).
        - Authoritative pricing: preserves distinction between known zero and unknown cost (rejects incomplete pricing).
        - Single currency enforcement: rejects mixed currencies fail-closed without authorized conversion.
        - Per-person cost: marked 'UNAVAILABLE' to prevent unapproved financial assumption that all costs divide evenly.
        - Reconciliation truthfulness: branchesReconverged is 0 pending Decision #25 rejoining policy.
        - Strict omission of internal private attributes (no biometrics, password hashes, or email addresses).
        """
        if not trip_id:
            raise EntityNotFoundError("Trip ID must not be empty")

        trip = db.query(Trip).filter(Trip.trip_id == trip_id).first()
        if not trip:
            raise EntityNotFoundError(f"Trip '{trip_id}' not found")

        # Authorization: Require active membership
        if not actor_user_id or not self.verify_trip_membership(db, trip_id, actor_user_id):
            raise UnauthorizedDomainActionError(
                f"Actor '{actor_user_id}' is not authorized to export itinerary for trip '{trip_id}'"
            )

        # Retrieve active itinerary strictly (no silent arbitrary fallback)
        active_itineraries = db.query(Itinerary).filter(
            Itinerary.trip_id == trip_id,
            Itinerary.is_active == True
        ).all()

        if len(active_itineraries) == 0:
            raise EntityNotFoundError(f"No active itinerary found for trip '{trip_id}'")
        if len(active_itineraries) > 1:
            raise AmbiguousActiveItineraryError(
                f"Ambiguous active itinerary state: found {len(active_itineraries)} active itineraries for trip '{trip_id}'"
            )

        itinerary = active_itineraries[0]

        # Destination city name
        destination_name = ""
        if trip.destination_city_id:
            city = db.query(City).filter(City.city_id == trip.destination_city_id).first()
            if city and city.name:
                destination_name = city.name

        # Date range
        date_range = {
            "startDate": trip.start_date.isoformat() if trip.start_date else "",
            "endDate": trip.end_date.isoformat() if trip.end_date else ""
        }

        # Active members (strictly excluding emails, phone numbers, or private hashes)
        trip_members = db.query(TripMember).filter(
            TripMember.trip_id == trip_id,
            TripMember.status == "active"
        ).all()
        user_ids = [m.user_id for m in trip_members]
        user_map = {}
        if user_ids:
            users = db.query(User).filter(User.user_id.in_(user_ids)).all()
            user_map = {u.user_id: u for u in users}

        member_roster = [
            {
                "userId": m.user_id,
                "displayName": (user_map.get(m.user_id).display_name if user_map.get(m.user_id) else m.user_id) or m.user_id,
                "role": m.role or "viewer"
            }
            for m in trip_members
        ]

        # Items sorted by day_index, sort_order
        items = db.query(ItineraryItem).filter(
            ItineraryItem.itinerary_id == itinerary.itinerary_id
        ).order_by(ItineraryItem.day_index, ItineraryItem.sort_order).all()

        # Enforce export eligibility and status model:
        # All slots must be confirmed. Reject unconfirmed, proposed, in-consensus, or branched items fail-closed.
        for itm in items:
            itm_status = (itm.status or "").lower()
            if itm_status != "confirmed":
                raise UnconfirmedSlotsExportError(
                    f"Cannot export itinerary while slot '{itm.item_id}' has status '{itm.status}' (expected 'confirmed')"
                )

            # Check SlotConsensus if present
            sc = db.query(SlotConsensus).filter(SlotConsensus.item_id == itm.item_id).first()
            if sc:
                sc_status = (sc.slot_status or "").upper()
                if sc_status != "CONFIRMED":
                    raise UnconfirmedSlotsExportError(
                        f"Cannot export itinerary while slot '{itm.item_id}' has consensus status '{sc.slot_status}' (expected 'CONFIRMED')"
                    )

            # Check for unresolved open branches
            open_branch = db.query(Branch).filter(
                Branch.item_id == itm.item_id,
                Branch.status == "OPEN"
            ).first()
            if open_branch:
                raise UnconfirmedSlotsExportError(
                    f"Cannot export itinerary while slot '{itm.item_id}' has an unresolved open branch '{open_branch.branch_id}'"
                )

        # Enforce monetary validity, distinguish known zero from unknown/missing, and validate single currency
        observed_currencies = set()
        slot_costs = []

        for itm in items:
            # 1. Currency validation
            if not itm.currency or not isinstance(itm.currency, str):
                raise MalformedPayloadError(f"Slot '{itm.item_id}' is missing a required currency code")
            itm_curr = itm.currency.strip().upper()
            if itm_curr not in SUPPORTED_CANONICAL_CURRENCIES:
                raise MalformedPayloadError(f"Slot '{itm.item_id}' has unsupported currency code '{itm.currency}'")
            observed_currencies.add(itm_curr)

            # 2. Cost validation (must not be None, must be finite, non-negative Decimal)
            if itm.cost is None:
                raise IncompletePricingExportError(
                    f"Cannot export itinerary: slot '{itm.item_id}' has missing or unknown cost, preventing truthful total cost calculation"
                )
            if isinstance(itm.cost, bool):
                raise MalformedPayloadError(f"Slot '{itm.item_id}' cost cannot be a boolean")

            try:
                dec_cost = Decimal(str(itm.cost))
            except (InvalidOperation, TypeError, ValueError):
                raise MalformedPayloadError(f"Slot '{itm.item_id}' has invalid monetary cost: '{itm.cost}'")

            if not dec_cost.is_finite():
                raise MalformedPayloadError(f"Slot '{itm.item_id}' cost must be a finite number")
            if dec_cost < Decimal("0.00"):
                raise MalformedPayloadError(f"Slot '{itm.item_id}' cost cannot be negative: '{dec_cost}'")
            if dec_cost.as_tuple().exponent < -2:
                raise MalformedPayloadError(f"Slot '{itm.item_id}' cost cannot have more than 2 decimal places")

            slot_costs.append((itm, dec_cost, itm_curr))

        # Check for mixed currencies across items
        if len(observed_currencies) > 1:
            raise MixedCurrencyExportError(
                f"Cannot export itinerary with mixed currencies ({sorted(observed_currencies)}): wire contract requires single currency and cross-currency conversion is not authorized"
            )

        if observed_currencies:
            export_currency = list(observed_currencies)[0]
        else:
            export_currency = (itinerary.currency or trip.home_currency or "USD").strip().upper()
            if export_currency not in SUPPORTED_CANONICAL_CURRENCIES:
                raise MalformedPayloadError(f"Invalid export currency code: '{export_currency}'")

        if itinerary.currency:
            itin_curr = itinerary.currency.strip().upper()
            if observed_currencies and itin_curr not in observed_currencies:
                raise MixedCurrencyExportError(
                    f"Itinerary currency '{itin_curr}' does not match slot currency '{export_currency}'"
                )

        # Sum total cost
        total_cost_dec = Decimal("0.00")
        for _, cost_val, _ in slot_costs:
            total_cost_dec += cost_val

        # Per-person cost:
        # In WanderMatch, cost division across members is an unapproved financial assumption (some costs are per-room,
        # others per-group or per-person, and expense splitting policy is pending).
        # We truthfully report 'UNAVAILABLE' to indicate the calculation is pending an approved expense-sharing model.
        per_person_cost_str = "UNAVAILABLE"

        # Group items by day_index
        days_dict: Dict[int, List[Dict[str, Any]]] = {}
        for itm, dec_cost, _ in slot_costs:
            day_idx = int(itm.day_index) if itm.day_index is not None else 1
            if day_idx not in days_dict:
                days_dict[day_idx] = []

            t_start = itm.starts_at.isoformat() if itm.starts_at else ""
            t_end = itm.ends_at.isoformat() if itm.ends_at else ""

            # entityName is entity_id or title, not claiming to be a resolved venue name
            slot_data = {
                "slotId": itm.item_id,
                "title": itm.title,
                "timeWindow": {"startTime": t_start, "endTime": t_end},
                "entityName": itm.entity_id or "",
                "cost": f"{dec_cost:.2f}",
                "location": destination_name,
                "notes": itm.explanation if itm.explanation else None
            }
            days_dict[day_idx].append(slot_data)

        # Build days array
        days_array = []
        for d_num in sorted(days_dict.keys()):
            d_date_str = ""
            if trip.start_date:
                try:
                    d_date = trip.start_date + timedelta(days=d_num - 1)
                    d_date_str = d_date.isoformat()
                except Exception:
                    d_date_str = ""

            days_array.append({
                "dayNumber": d_num,
                "date": d_date_str,
                "slots": days_dict[d_num]
            })

        # Reconvergence count:
        # Decision #25 (Governance Rejoining Policy) is PENDING.
        # The schema lacks a reconvergence event table or column indicating branches rejoined the master schedule.
        # Truthful count is 0 (branch existence != reconvergence).
        reconverged_count = 0

        return {
            "tripId": trip.trip_id,
            "title": trip.title,
            "destination": destination_name,
            "dateRange": date_range,
            "mode": trip.mode,
            "currency": export_currency,
            "totalCost": f"{total_cost_dec:.2f}",
            "perPersonCost": per_person_cost_str,
            "members": member_roster,
            "days": days_array,
            "reconciliationSummary": {
                "totalSlots": len(items),
                "confirmedSlots": len(items),
                "branchesReconverged": reconverged_count
            }
        }


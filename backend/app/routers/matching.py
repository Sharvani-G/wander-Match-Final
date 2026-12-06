from decimal import Decimal
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from ..database import get_db
from ..dependencies import ACTIVE_MEMBER_STATUSES
from ..errors import RFC7807ValidationRoute
from ..models import User, UserPreference, Trip, TripMember, TourGuide, City
from ..schemas.matching import GuideMatchInput
from ..services.clerk_auth import get_current_user
from ..ai.matching.group_compatibility_scorer import compute_group_compatibility
from ..ai.matching.guide_compatibility_scorer import compute_guide_compatibility

router = APIRouter(route_class=RFC7807ValidationRoute)


def _split_tokens(raw: str | None, fallback: list[str]) -> list[str]:
    if not raw:
        return list(fallback)
    tokens = [part.strip() for part in raw.split(",") if part.strip()]
    return tokens or list(fallback)


@router.post("/api/solo-matching/groups")
async def match_groups(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Scores all open planning group trips against the current user's preferences.
    Returns ranked list of matches with deterministic tie-breaking.
    Excludes trips owned by the user or where the user holds active/accepted membership.
    """
    prefs = db.query(UserPreference).filter(UserPreference.user_id == current_user.user_id).first()

    user_interests = _split_tokens(prefs.interests if prefs else None, ["explorer", "beach"])
    user_languages = _split_tokens(prefs.preferred_languages if prefs else None, ["en"])
    user_age_group = prefs.age_group if prefs and prefs.age_group else "25-30"

    active_member_trip_ids = db.query(TripMember.trip_id).filter(
        TripMember.user_id == current_user.user_id,
        TripMember.status.in_(ACTIVE_MEMBER_STATUSES),
    )
    open_trips = (
        db.query(Trip)
        .filter(
            Trip.status.in_(["planning", "ACTIVE"]),
            Trip.is_group_trip == True,
            Trip.owner_user_id != current_user.user_id,
            ~Trip.trip_id.in_(active_member_trip_ids),
        )
        .order_by(Trip.trip_id.asc())
        .all()
    )

    results = []
    for trip in open_trips:
        members = (
            db.query(TripMember)
            .filter(
                TripMember.trip_id == trip.trip_id,
                TripMember.status.in_(ACTIVE_MEMBER_STATUSES),
            )
            .all()
        )
        member_prefs = [
            db.query(UserPreference).filter(UserPreference.user_id == m.user_id).first()
            for m in members
        ]

        trip_interests = sorted(
            {
                token
                for p in member_prefs
                if p and p.interests
                for token in _split_tokens(p.interests, [])
            }
        )
        trip_languages = sorted(
            {
                token
                for p in member_prefs
                if p and p.preferred_languages
                for token in _split_tokens(p.preferred_languages, [])
            }
        )
        trip_age_groups = sorted({p.age_group for p in member_prefs if p and p.age_group})

        match_result = compute_group_compatibility(
            user_interests,
            user_languages,
            user_age_group,
            trip.start_date,
            trip.end_date,
            trip_interests,
            trip_languages,
            trip_age_groups,
        )

        city = db.query(City).filter(City.city_id == trip.destination_city_id).first()
        results.append(
            {
                "trip": {
                    "trpId": trip.trip_id,
                    "title": trip.title,
                    "destinationCity": city.name if city else trip.destination_city_id,
                    "startDate": str(trip.start_date),
                    "endDate": str(trip.end_date),
                    "mode": trip.mode or "Mode NA",
                    "partySize": trip.party_size,
                    "memberCount": len({m.user_id for m in members}),
                },
                "compatibilityScore": match_result["score"],
                "ageGroupMatch": match_result["ageGroupMatch"],
                "sharedLanguages": match_result["sharedLanguages"],
                "sharedInterests": match_result["sharedInterests"],
                "dateOverlapDays": match_result["dateOverlapDays"],
            }
        )

    results.sort(
        key=lambda x: (-x["compatibilityScore"], x["trip"]["startDate"], x["trip"]["trpId"])
    )
    return results[:20]


@router.post("/api/solo-matching/guides")
async def match_guides(
    body: GuideMatchInput,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Scores active tour guides in the requested city against the user's preferences.
    Returns [] when the city or active guides in that city do not exist.
    """
    prefs = db.query(UserPreference).filter(UserPreference.user_id == current_user.user_id).first()
    user_languages = _split_tokens(prefs.preferred_languages if prefs else None, ["en"])
    user_interests = _split_tokens(prefs.interests if prefs else None, ["culture", "food"])

    city = db.query(City).filter(City.name.ilike(f"%{body.city}%")).order_by(City.city_id.asc()).first()
    if not city:
        return []

    guides = (
        db.query(TourGuide)
        .filter(
            TourGuide.city_id == city.city_id,
            TourGuide.status == "active",
        )
        .order_by(TourGuide.guide_id.asc())
        .all()
    )
    if not guides:
        return []

    max_budget = Decimal(body.maxBudget) if body.maxBudget is not None else None

    results = []
    for guide in guides:
        guide_langs = _split_tokens(guide.languages, [])
        day_rate = guide.day_rate if guide.day_rate is not None else Decimal("100.00")
        half_day_rate = guide.half_day_rate if guide.half_day_rate is not None else Decimal("60.00")
        match_result = compute_guide_compatibility(
            user_languages,
            user_interests,
            max_budget,
            guide_langs,
            guide.specialisation,
            guide.secondary_specialisation,
            day_rate,
        )
        results.append(
            {
                "guide": {
                    "gidId": guide.guide_id,
                    "displayName": guide.display_name,
                    "cityId": guide.city_id,
                    "cityName": city.name,
                    "specialisation": guide.specialisation,
                    "languages": guide_langs,
                    "dayRate": f"{Decimal(str(day_rate)):.2f}",
                    "halfDayRate": f"{Decimal(str(half_day_rate)):.2f}",
                    "currency": guide.currency or "USD",
                    "rating": float(guide.rating) if guide.rating is not None else 4.8,
                    "reviewCount": guide.review_count if guide.review_count is not None else 12,
                    "certified": guide.certified if guide.certified is not None else True,
                    "bio": guide.bio,
                },
                "compatibilityScore": match_result["score"],
                "sharedLanguages": match_result["sharedLanguages"],
                "sharedSpecialisations": match_result["sharedSpecialisations"],
                "withinBudget": match_result["withinBudget"],
            }
        )

    results.sort(key=lambda x: (-x["compatibilityScore"], x["guide"]["gidId"]))
    return results[:15]

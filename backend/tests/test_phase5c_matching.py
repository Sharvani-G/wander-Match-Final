"""Phase 5C tests: Solo group matching and tour guide matching hardening."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.ai.matching.group_compatibility_scorer import compute_group_compatibility
from backend.app.ai.matching.guide_compatibility_scorer import compute_guide_compatibility
from backend.app.database import Base, get_db
from backend.app.errors import request_validation_error_to_problem_response
from backend.app.models.provided import City, TourGuide, Trip, TripMember, User, UserPreference
from backend.app.routers import matching
from backend.app.services.clerk_auth import get_current_user


def _build_matching_client(user_id: str = "usr_solo"):
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    db = SessionLocal()

    app = FastAPI()
    app.add_exception_handler(
        RequestValidationError,
        lambda request, exc: request_validation_error_to_problem_response(exc, instance=request.url.path),
    )
    app.include_router(matching.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id=user_id)
    client = TestClient(app)
    return engine, db, client


def test_solo_group_matching_empty_results():
    engine, db, client = _build_matching_client("usr_solo")
    try:
        db.add(User(user_id="usr_solo", display_name="Solo", email="solo@example.com"))
        db.commit()

        res = client.post("/api/solo-matching/groups", json={})
        assert res.status_code == 200
        assert res.json() == []
    finally:
        db.close()
        engine.dispose()


def test_solo_group_matching_eligibility_pending_rejected_and_duplicates():
    engine, db, client = _build_matching_client("usr_solo")
    try:
        city = City(city_id="cty_kyoto", name="Kyoto", country_code="JP")
        solo = User(user_id="usr_solo", display_name="Solo", email="solo@example.com")
        owner_a = User(user_id="usr_owner_a", display_name="OwnerA", email="oa@example.com")
        pending_u = User(user_id="usr_pend", display_name="Pend", email="pend@example.com")
        rejected_u = User(user_id="usr_rej", display_name="Rej", email="rej@example.com")
        db.add_all([city, solo, owner_a, pending_u, rejected_u])

        db.add_all([
            UserPreference(
                preference_id="pref_solo",
                user_id="usr_solo",
                interests="food, temples, hiking",
                preferred_languages="en, ja",
                age_group="25-30",
            ),
            UserPreference(
                preference_id="pref_oa",
                user_id="usr_owner_a",
                interests="temples, food",
                preferred_languages="ja, en",
                age_group="25-30",
            ),
            UserPreference(
                preference_id="pref_pend",
                user_id="usr_pend",
                interests="hiking",
                preferred_languages="es",
                age_group="40-50",
            ),
            UserPreference(
                preference_id="pref_rej",
                user_id="usr_rej",
                interests="hiking",
                preferred_languages="fr",
                age_group="40-50",
            ),
        ])

        db.add_all([
            Trip(
                trip_id="trp_open_pend",
                owner_user_id="usr_owner_a",
                title="Kyoto Open Pending",
                destination_city_id="cty_kyoto",
                start_date=date(2027, 1, 1),
                end_date=date(2027, 1, 5),
                party_size=4,
                mode="Mode NA",
                status="planning",
                is_group_trip=True,
            ),
            Trip(
                trip_id="trp_open_rej",
                owner_user_id="usr_owner_a",
                title="Kyoto Open Rejected",
                destination_city_id="cty_kyoto",
                start_date=date(2027, 1, 10),
                end_date=date(2027, 1, 15),
                party_size=4,
                mode="Mode NA",
                status="planning",
                is_group_trip=True,
            ),
            Trip(
                trip_id="trp_owned",
                owner_user_id="usr_solo",
                title="Owned",
                destination_city_id="cty_kyoto",
                start_date=date(2027, 1, 1),
                end_date=date(2027, 1, 5),
                party_size=2,
                mode="Mode NA",
                status="planning",
                is_group_trip=True,
            ),
            Trip(
                trip_id="trp_draft",
                owner_user_id="usr_owner_a",
                title="Draft",
                destination_city_id="cty_kyoto",
                start_date=date(2027, 1, 1),
                end_date=date(2027, 1, 5),
                party_size=2,
                mode="Mode NA",
                status="draft",
                is_group_trip=True,
            ),
            Trip(
                trip_id="trp_solo_only",
                owner_user_id="usr_owner_a",
                title="Solo Only",
                destination_city_id="cty_kyoto",
                start_date=date(2027, 1, 1),
                end_date=date(2027, 1, 5),
                party_size=1,
                mode="Mode NA",
                status="planning",
                is_group_trip=False,
            ),
            Trip(
                trip_id="trp_active_member",
                owner_user_id="usr_owner_a",
                title="Active Member",
                destination_city_id="cty_kyoto",
                start_date=date(2027, 1, 1),
                end_date=date(2027, 1, 5),
                party_size=3,
                mode="Mode NA",
                status="planning",
                is_group_trip=True,
            ),
        ])

        db.add_all([
            TripMember(member_id="mem_1", trip_id="trp_open_pend", user_id="usr_owner_a", role="owner", status="active"),
            TripMember(member_id="mem_2", trip_id="trp_open_rej", user_id="usr_owner_a", role="owner", status="active"),
            # Pending and rejected rows for solo user -> must NOT exclude
            TripMember(member_id="mem_solo_pend", trip_id="trp_open_pend", user_id="usr_solo", role="member", status="pending"),
            TripMember(member_id="mem_solo_rej", trip_id="trp_open_rej", user_id="usr_solo", role="member", status="rejected"),
            # Pending/rejected other users' preferences must NOT leak into aggregation
            TripMember(member_id="mem_other_pend", trip_id="trp_open_pend", user_id="usr_pend", role="member", status="pending"),
            TripMember(member_id="mem_other_rej", trip_id="trp_open_rej", user_id="usr_rej", role="member", status="rejected"),
            # Accepted membership for solo user -> MUST exclude
            TripMember(member_id="mem_solo_acc", trip_id="trp_active_member", user_id="usr_solo", role="member", status="accepted"),
        ])
        db.commit()

        res = client.post("/api/solo-matching/groups", json={})
        assert res.status_code == 200
        rows = res.json()
        assert [r["trip"]["trpId"] for r in rows] == ["trp_open_pend", "trp_open_rej"]

        item = rows[0]
        assert set(item.keys()) == {
            "trip",
            "compatibilityScore",
            "ageGroupMatch",
            "sharedLanguages",
            "sharedInterests",
            "dateOverlapDays",
        }
        assert set(item["trip"].keys()) == {
            "trpId",
            "title",
            "destinationCity",
            "startDate",
            "endDate",
            "mode",
            "partySize",
            "memberCount",
        }
        assert item["trip"]["memberCount"] == 1
        assert item["trip"]["destinationCity"] == "Kyoto"
        assert item["sharedInterests"] == ["food", "temples"]
        assert item["sharedLanguages"] == ["en", "ja"]
        assert item["ageGroupMatch"] is True
        assert 0 <= item["compatibilityScore"] <= 100
    finally:
        db.close()
        engine.dispose()


def test_solo_group_matching_deterministic_tie_breaking():
    engine, db, client = _build_matching_client("usr_solo")
    try:
        city = City(city_id="cty_kyoto", name="Kyoto", country_code="JP")
        solo = User(user_id="usr_solo", display_name="Solo", email="solo@example.com")
        owner = User(user_id="usr_owner", display_name="Owner", email="owner@example.com")
        db.add_all([city, solo, owner])
        db.add_all([
            UserPreference(preference_id="p_s", user_id="usr_solo", interests="food", preferred_languages="en", age_group="25-30"),
            UserPreference(preference_id="p_o", user_id="usr_owner", interests="food", preferred_languages="en", age_group="25-30"),
        ])
        db.add_all([
            Trip(
                trip_id="trp_later",
                owner_user_id="usr_owner",
                title="Later",
                destination_city_id="cty_kyoto",
                start_date=date(2027, 2, 10),
                end_date=date(2027, 2, 12),
                party_size=2,
                mode="Mode NA",
                status="planning",
                is_group_trip=True,
            ),
            Trip(
                trip_id="trp_z",
                owner_user_id="usr_owner",
                title="Same Date Z",
                destination_city_id="cty_kyoto",
                start_date=date(2027, 1, 1),
                end_date=date(2027, 1, 3),
                party_size=2,
                mode="Mode NA",
                status="planning",
                is_group_trip=True,
            ),
            Trip(
                trip_id="trp_a",
                owner_user_id="usr_owner",
                title="Same Date A",
                destination_city_id="cty_kyoto",
                start_date=date(2027, 1, 1),
                end_date=date(2027, 1, 3),
                party_size=2,
                mode="Mode NA",
                status="planning",
                is_group_trip=True,
            ),
        ])
        db.add_all([
            TripMember(member_id="m1", trip_id="trp_later", user_id="usr_owner", role="owner", status="active"),
            TripMember(member_id="m2", trip_id="trp_z", user_id="usr_owner", role="owner", status="active"),
            TripMember(member_id="m3", trip_id="trp_a", user_id="usr_owner", role="owner", status="active"),
        ])
        db.commit()

        res = client.post("/api/solo-matching/groups", json={})
        assert res.status_code == 200
        assert [r["trip"]["trpId"] for r in res.json()] == ["trp_a", "trp_z", "trp_later"]
    finally:
        db.close()
        engine.dispose()


@pytest.mark.parametrize(
    "payload",
    [
        {"city": ""},
        {"city": "   "},
        {"city": "Kyoto", "maxBudget": "-0.01"},
        {"city": "Kyoto", "maxBudget": "-10"},
        {"city": "Kyoto", "maxBudget": "NaN"},
        {"city": "Kyoto", "maxBudget": "Infinity"},
        {"city": "Kyoto", "maxBudget": "-Infinity"},
        {"city": "Kyoto", "maxBudget": "abc"},
        {"city": "Kyoto", "maxBudget": ""},
    ],
)
def test_guide_matching_rejects_invalid_city_and_budgets_with_rfc7807(payload):
    engine, db, client = _build_matching_client("usr_solo")
    try:
        res = client.post("/api/solo-matching/guides", json=payload)
        assert res.status_code == 422
        assert res.headers["content-type"].startswith("application/problem+json")
    finally:
        db.close()
        engine.dispose()


def test_guide_matching_city_normalization_unknown_and_no_active_guides():
    engine, db, client = _build_matching_client("usr_solo")
    try:
        kyoto = City(city_id="cty_kyoto", name="Kyoto", country_code="JP")
        osaka = City(city_id="cty_osaka", name="Osaka", country_code="JP")
        solo = User(user_id="usr_solo", display_name="Solo", email="solo@example.com")
        db.add_all([kyoto, osaka, solo])
        db.add_all([
            TourGuide(
                guide_id="gid_kyoto",
                city_id="cty_kyoto",
                display_name="Aoi",
                languages="en",
                specialisation="history",
                day_rate=Decimal("80.00"),
                currency="USD",
                status="active",
            ),
            TourGuide(
                guide_id="gid_osaka_inactive",
                city_id="cty_osaka",
                display_name="Inactive Osaka",
                languages="en",
                specialisation="history",
                day_rate=Decimal("50.00"),
                currency="USD",
                status="inactive",
            ),
        ])
        db.commit()

        # Case + surrounding whitespace matches Kyoto
        hit = client.post("/api/solo-matching/guides", json={"city": "  kYoTo  "})
        assert hit.status_code == 200
        assert [g["guide"]["gidId"] for g in hit.json()] == ["gid_kyoto"]

        # Unknown city -> empty list (no fallback)
        unknown = client.post("/api/solo-matching/guides", json={"city": "Atlantis"})
        assert unknown.status_code == 200
        assert unknown.json() == []

        # Known city with only inactive guides -> empty list (no cross-city fallback)
        inactive = client.post("/api/solo-matching/guides", json={"city": "Osaka"})
        assert inactive.status_code == 200
        assert inactive.json() == []
    finally:
        db.close()
        engine.dispose()


def test_guide_matching_budget_boundaries_zero_semantics_tiebreak_and_contract():
    engine, db, client = _build_matching_client("usr_solo")
    try:
        kyoto = City(city_id="cty_kyoto", name="Kyoto", country_code="JP")
        solo = User(user_id="usr_solo", display_name="Solo", email="solo@example.com")
        db.add_all([kyoto, solo])
        db.add(
            UserPreference(
                preference_id="pref_solo",
                user_id="usr_solo",
                interests="history, food",
                preferred_languages="en, ja",
            )
        )
        db.add_all([
            TourGuide(
                guide_id="gid_b",
                city_id="cty_kyoto",
                display_name="Kenji",
                languages="ja, en",
                specialisation="history",
                secondary_specialisation="food",
                day_rate=Decimal("100.00"),
                half_day_rate=Decimal("60.00"),
                currency="USD",
                status="active",
            ),
            TourGuide(
                guide_id="gid_a",
                city_id="cty_kyoto",
                display_name="Aoi",
                languages="en, ja",
                specialisation="history",
                secondary_specialisation="food",
                day_rate=Decimal("0.00"),
                half_day_rate=None,
                currency="USD",
                status="active",
            ),
            TourGuide(
                guide_id="gid_c_over",
                city_id="cty_kyoto",
                display_name="Expensive",
                languages="en, ja",
                specialisation="history",
                secondary_specialisation="food",
                day_rate=Decimal("100.01"),
                half_day_rate=Decimal("70.00"),
                currency="USD",
                status="active",
            ),
        ])
        db.commit()

        # Zero budget: only 0.00 rate is withinBudget=True
        zero_res = client.post("/api/solo-matching/guides", json={"city": "Kyoto", "maxBudget": "0"})
        assert zero_res.status_code == 200
        assert {g["guide"]["gidId"]: g["withinBudget"] for g in zero_res.json()} == {
            "gid_a": True,
            "gid_b": False,
            "gid_c_over": False,
        }

        # Exact boundary 100.00: 100.00 is withinBudget=True, 100.01 is False; gid_a ties gid_b -> gidId asc
        exact_res = client.post("/api/solo-matching/guides", json={"city": "Kyoto", "maxBudget": "100.00"})
        assert exact_res.status_code == 200
        rows = exact_res.json()
        assert [g["guide"]["gidId"] for g in rows] == ["gid_a", "gid_b", "gid_c_over"]
        assert rows[0]["withinBudget"] is True
        assert rows[1]["withinBudget"] is True
        assert rows[2]["withinBudget"] is False

        first = rows[0]
        assert set(first.keys()) == {
            "guide",
            "compatibilityScore",
            "sharedLanguages",
            "sharedSpecialisations",
            "withinBudget",
        }
        assert set(first["guide"].keys()) == {
            "gidId",
            "displayName",
            "cityId",
            "cityName",
            "specialisation",
            "languages",
            "dayRate",
            "halfDayRate",
            "currency",
            "rating",
            "reviewCount",
            "certified",
            "bio",
        }
        assert first["guide"]["dayRate"] == "0.00"
        assert first["guide"]["halfDayRate"] == "60.00"
        assert first["sharedLanguages"] == ["en", "ja"]
        assert first["sharedSpecialisations"] == ["food", "history"]
        assert 0 <= first["compatibilityScore"] <= 100
    finally:
        db.close()
        engine.dispose()


def test_deterministic_scorers_bounds_and_empty_profiles():
    low_group = compute_group_compatibility([], [], "25-30", None, None, [], [], ["40-50"])
    assert 0 <= low_group["score"] <= 100
    assert low_group["sharedInterests"] == []
    assert low_group["sharedLanguages"] == []

    high_group = compute_group_compatibility(
        ["b", "a"], ["ja", "en"], "25-30", date(2027, 1, 1), date(2027, 1, 5), ["a", "b"], ["en", "ja"], ["25-30"]
    )
    assert high_group["score"] == 100
    assert high_group["sharedInterests"] == ["a", "b"]
    assert high_group["sharedLanguages"] == ["en", "ja"]

    low_guide = compute_guide_compatibility([], [], Decimal("0.00"), ["fr"], "art", None, Decimal("50.00"))
    assert low_guide["score"] == 0
    assert low_guide["withinBudget"] is False

    high_guide = compute_guide_compatibility(
        ["ja", "en"], ["food", "art"], Decimal("100.00"), ["en", "ja"], "food", "art", Decimal("100.00")
    )
    assert high_guide["score"] == 100
    assert high_guide["sharedLanguages"] == ["en", "ja"]
    assert high_guide["sharedSpecialisations"] == ["art", "food"]
    assert high_guide["withinBudget"] is True

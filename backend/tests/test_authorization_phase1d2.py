"""Level 1 tests for Phase 1D.2 resource authorization and batch voting hardening."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.database import Base, get_db
from backend.app.models.additive import FaceProfile, Photo, PhotoPerson, SlotConsensus
from backend.app.models.provided import Itinerary, ItineraryItem, Proposal, Trip, TripMember, User, Vote
from backend.app.routers import consensus, face, photos, trips
from backend.app.services.clerk_auth import get_current_user


class _FakeQuery:
    def __init__(self, items):
        self._items = items

    def filter(self, *_args, **_kwargs):
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def first(self):
        return self._items[0] if self._items else None

    def all(self):
        return list(self._items)


class _FakeAuthzDB:
    def __init__(self, mapping=None):
        self.mapping = mapping or {}
        self.added = []

    def query(self, model):
        return _FakeQuery(self.mapping.get(model, []))

    def add(self, obj):
        self.added.append(obj)

    def commit(self):
        return None

    def refresh(self, _obj):
        return None


def _outsider():
    return SimpleNamespace(user_id="usr_outsider", email="o@example.com", display_name="Outsider")


def test_batch_vote_rejects_spoofed_user_and_non_member_and_allows_self(mock_user, monkeypatch):
    trip = SimpleNamespace(trip_id="trp_1", owner_user_id=mock_user.user_id, mode="Mode NA")
    itinerary = SimpleNamespace(itinerary_id="itn_1", trip_id="trp_1")
    item = SimpleNamespace(item_id="itm_1", itinerary_id="itn_1", title="Old", cost=None, status="in_consensus")
    proposal = SimpleNamespace(
        proposal_id="prp_1",
        target_item_id="itm_1",
        title="Hike",
        cost_delta=None,
        status="open",
        closes_at=None,
        updated_at=None,
    )
    cns = SimpleNamespace(item_id="itm_1", slot_status="in_consensus", current_round=1, first_no_at=None, updated_at=None)

    async def _noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(consensus.ws_manager, "broadcast_to_trip", _noop)
    db = _FakeAuthzDB(
        {
            Trip: [trip],
            Itinerary: [itinerary],
            ItineraryItem: [item],
            TripMember: [],
            SlotConsensus: [cns],
            Proposal: [proposal],
            Vote: [],
        }
    )

    from backend.app.dependencies import get_voting_service
    from backend.tests.fakes import FakeVotingService

    fake_voting_svc = FakeVotingService()
    fake_voting_svc.proposal_slots["prp_1"] = "itm_1"

    app = FastAPI()
    app.include_router(consensus.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_voting_service] = lambda: fake_voting_svc
    try:
        client = TestClient(app)

        # Spoofed user_id in batch -> 403
        app.dependency_overrides[get_current_user] = lambda: mock_user
        spoof = client.post(
            "/api/votes/batch",
            json={
                "itm_id": "itm_1",
                "prp_id": "prp_1",
                "votes": [{"user_id": "usr_victim", "value": "yes"}],
            },
        )
        assert spoof.status_code == 403

        # Non-member self batch -> 403
        app.dependency_overrides[get_current_user] = _outsider
        non_member = client.post(
            "/api/votes/batch",
            json={
                "itm_id": "itm_1",
                "prp_id": "prp_1",
                "votes": [{"user_id": "usr_outsider", "value": "yes"}],
            },
        )
        assert non_member.status_code == 403

        # Legitimate self batch by trip member/owner -> 200
        app.dependency_overrides[get_current_user] = lambda: mock_user
        ok = client.post(
            "/api/votes/batch",
            json={
                "itm_id": "itm_1",
                "prp_id": "prp_1",
                "votes": [{"user_id": mock_user.user_id, "value": "yes"}],
            },
        )
        assert ok.status_code == 200
        assert ok.json()["status"] == "success"
    finally:
        app.dependency_overrides.clear()


def test_photos_and_memories_require_trip_membership(mock_user):
    trip = SimpleNamespace(trip_id="trp_1", owner_user_id=mock_user.user_id)
    photo = SimpleNamespace(
        photo_id="pho_1",
        trip_id="trp_1",
        photo_url="/static/uploads/pho_1.jpg",
        processing_status="completed",
        uploader_id=mock_user.user_id,
        created_at=datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc),
    )
    db = _FakeAuthzDB({Trip: [trip], TripMember: [], Photo: [photo], User: [], PhotoPerson: []})

    app = FastAPI()
    app.include_router(photos.router)
    app.include_router(trips.router)
    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)

        app.dependency_overrides[get_current_user] = _outsider
        assert client.get("/api/photos/trp_1").status_code == 403
        assert client.get("/api/photos/memories/trp_1").status_code == 403
        assert client.get("/api/trips/trp_1/photos").status_code == 403

        app.dependency_overrides[get_current_user] = lambda: mock_user
        p1 = client.get("/api/photos/trp_1")
        assert p1.status_code == 200
        assert p1.json()[0]["photo_id"] == "pho_1"

        p2 = client.get("/api/photos/memories/trp_1")
        assert p2.status_code == 200
        assert p2.json()["trpId"] == "trp_1"

        p3 = client.get("/api/trips/trp_1/photos")
        assert p3.status_code == 200
        assert p3.json()[0]["photoId"] == "pho_1"
    finally:
        app.dependency_overrides.clear()


def test_face_status_requires_self(mock_user):
    profile = SimpleNamespace(user_id=mock_user.user_id, registered_at=None)
    db = _FakeAuthzDB({FaceProfile: [profile]})

    app = FastAPI()
    app.include_router(face.router)
    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)
        app.dependency_overrides[get_current_user] = lambda: mock_user
        assert client.get(f"/api/face/status/{mock_user.user_id}").status_code == 200
        assert client.get("/api/face/status/usr_other").status_code == 403
    finally:
        app.dependency_overrides.clear()


def test_consensus_endpoints_require_trip_membership(mock_user, monkeypatch):
    past = datetime.now(timezone.utc) - timedelta(minutes=2)
    trip = SimpleNamespace(trip_id="trp_1", owner_user_id=mock_user.user_id, mode="Mode NA")
    itinerary = SimpleNamespace(itinerary_id="itn_1", trip_id="trp_1")
    item = SimpleNamespace(item_id="itm_1", itinerary_id="itn_1", title="Old", status="in_consensus")
    proposal = SimpleNamespace(
        proposal_id="prp_1",
        target_item_id="itm_1",
        proposed_by_user_id=mock_user.user_id,
        title="Hike",
        rationale="Morning hike",
        cost_delta=None,
        currency="USD",
        status="open",
        closes_at=past,
        created_at=past,
    )
    cns = SimpleNamespace(item_id="itm_1", slot_status="in_consensus", current_round=1, updated_at=None)

    async def _noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(consensus.ws_manager, "broadcast_to_trip", _noop)
    db = _FakeAuthzDB(
        {
            Trip: [trip],
            TripMember: [],
            Itinerary: [itinerary],
            ItineraryItem: [item],
            SlotConsensus: [cns],
            Proposal: [proposal],
            Vote: [],
        }
    )

    from backend.app.dependencies import get_consensus_service
    from backend.tests.fakes import FakeConsensusService

    fake_consensus_svc = FakeConsensusService()
    fake_consensus_svc.timer_responses["itm_1"] = {
        "status": "AUTO_CONFIRMED",
        "proposal_id": "prp_1",
        "itinerary_version": 2,
    }

    app = FastAPI()
    app.include_router(consensus.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_consensus_service] = lambda: fake_consensus_svc
    try:
        client = TestClient(app)

        # Non-member rejected with 403 on all 4 consensus endpoints
        app.dependency_overrides[get_current_user] = _outsider
        assert client.get("/api/slots/itm_1/active-proposal").status_code == 403
        assert client.get("/api/slots/itm_1/history").status_code == 403
        assert client.post("/api/consensus/reconcile", json={"prp_id": "prp_1"}).status_code == 403
        assert client.post("/api/proposals/check-timer", json={"prpId": "prp_1"}).status_code == 403
        assert proposal.status == "open"  # Non-member did not trigger auto-confirmation

        # Authorized member/owner succeeds
        app.dependency_overrides[get_current_user] = lambda: mock_user
        assert client.get("/api/slots/itm_1/active-proposal").status_code == 200
        assert client.get("/api/slots/itm_1/history").status_code == 200
        assert client.post("/api/consensus/reconcile", json={"prp_id": "prp_1"}).status_code == 200
        timer = client.post("/api/proposals/check-timer", json={"prpId": "prp_1"})
        assert timer.status_code == 200
        assert timer.json()["auto_confirmed"] is True
    finally:
        app.dependency_overrides.clear()


def test_add_trip_photo_and_membership_statuses_with_real_sqlite_queries():
    """Use an in-memory SQLite session so SQLAlchemy WHERE clauses genuinely evaluate membership status."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    db = TestingSession()

    try:
        owner = User(user_id="usr_owner", display_name="Owner", email="owner@example.com")
        accepted = User(user_id="usr_accepted", display_name="Accepted", email="acc@example.com")
        active = User(user_id="usr_active", display_name="Active", email="act@example.com")
        pending = User(user_id="usr_pending", display_name="Pending", email="pend@example.com")
        rejected = User(user_id="usr_rejected", display_name="Rejected", email="rej@example.com")
        outsider = User(user_id="usr_outsider", display_name="Outsider", email="out@example.com")
        trip = Trip(trip_id="trp_real_1", owner_user_id="usr_owner", title="Kyoto")

        db.add_all([owner, accepted, active, pending, rejected, outsider, trip])
        db.add_all(
            [
                TripMember(member_id="tmb_1", trip_id="trp_real_1", user_id="usr_accepted", role="editor", status="accepted"),
                TripMember(member_id="tmb_1b", trip_id="trp_real_1", user_id="usr_active", role="editor", status="active"),
                TripMember(member_id="tmb_2", trip_id="trp_real_1", user_id="usr_pending", role="editor", status="pending"),
                TripMember(member_id="tmb_3", trip_id="trp_real_1", user_id="usr_rejected", role="editor", status="rejected"),
            ]
        )
        db.commit()

        app = FastAPI()
        app.include_router(trips.router)
        app.dependency_overrides[get_db] = lambda: db
        client = TestClient(app)

        payload = {"photoUrl": "https://example.com/photo.jpg", "caption": "Sunset"}

        # Owner -> 200
        app.dependency_overrides[get_current_user] = lambda: owner
        res_owner = client.post("/api/trips/trp_real_1/photos", json=payload)
        assert res_owner.status_code == 200
        assert res_owner.json()["uploaderId"] == "usr_owner"
        assert res_owner.json()["photoUrl"] == "https://example.com/photo.jpg"

        # Accepted and active members -> 200
        for member in (accepted, active):
            app.dependency_overrides[get_current_user] = lambda u=member: u
            res_mem = client.post("/api/trips/trp_real_1/photos", json=payload)
            assert res_mem.status_code == 200
            assert res_mem.json()["uploaderId"] == member.user_id

        # Pending, rejected, and non-member -> 403
        for user in (pending, rejected, outsider):
            app.dependency_overrides[get_current_user] = lambda u=user: u
            res = client.post("/api/trips/trp_real_1/photos", json=payload)
            assert res.status_code == 403

        # Nonexistent trip -> 404
        app.dependency_overrides[get_current_user] = lambda: owner
        res_404 = client.post("/api/trips/trp_nonexistent/photos", json=payload)
        assert res_404.status_code == 404
    finally:
        app.dependency_overrides.clear()
        db.close()
        engine.dispose()

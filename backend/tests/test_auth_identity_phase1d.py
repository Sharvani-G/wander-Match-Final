"""Level 1 tests for Phase 1D authentication dependencies and caller identity precedence."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend.app.database import get_db
from backend.app.models.additive import FaceProfile, Photo, PhotoPerson, SlotConsensus
from backend.app.models.provided import Itinerary, ItineraryItem, Proposal, Trip, TripMember, User, Vote
from backend.app.routers import consensus, face, photos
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


class _FakeIdentityDB:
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


def _reject_unauthenticated():
    raise HTTPException(status_code=401, detail="Unauthorized")


def test_face_register_uses_authenticated_user_not_spoofed_form_id(mock_user):
    db = _FakeIdentityDB({FaceProfile: []})
    app = FastAPI()
    app.include_router(face.router)
    app.dependency_overrides[get_current_user] = lambda: mock_user
    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)
        files = {
            "straight": ("s.jpg", b"abc", "image/jpeg"),
            "left": ("l.jpg", b"abc", "image/jpeg"),
            "right": ("r.jpg", b"abc", "image/jpeg"),
        }
        res = client.post(
            "/api/face/register",
            files=files,
            data={"usrId": "usr_spoofed_victim", "user_id": "usr_spoofed_victim"},
        )
        assert res.status_code == 200
        assert res.json()["usrId"] == mock_user.user_id
        assert db.added[0].user_id == mock_user.user_id
    finally:
        app.dependency_overrides.clear()


def test_face_status_allows_self_and_rejects_other_user(mock_user):
    self_profile = SimpleNamespace(
        user_id=mock_user.user_id,
        registered_at=datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc),
    )
    db = _FakeIdentityDB({FaceProfile: [self_profile]})
    app = FastAPI()
    app.include_router(face.router)
    app.dependency_overrides[get_current_user] = lambda: mock_user
    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)
        ok = client.get(f"/api/face/status/{mock_user.user_id}")
        assert ok.status_code == 200
        assert ok.json()["usrId"] == mock_user.user_id
        assert ok.json()["registered"] is True

        forbidden = client.get("/api/face/status/usr_target_bob")
        assert forbidden.status_code == 403
    finally:
        app.dependency_overrides.clear()


def test_photos_upload_uses_authenticated_user_not_spoofed_uploader_id(mock_user, tmp_path, monkeypatch):
    trip = SimpleNamespace(trip_id="trp_1", owner_user_id=mock_user.user_id)
    db = _FakeIdentityDB({Trip: [trip], TripMember: []})
    monkeypatch.setattr(photos, "UPLOAD_DIR", str(tmp_path))

    from backend.app.dependencies import get_face_recognition_adapter, get_photo_service
    from backend.tests.fakes import FakeFaceRecognitionAdapter, FakePhotoService

    fake_photo_svc = FakePhotoService()
    fake_face_adapter = FakeFaceRecognitionAdapter()

    app = FastAPI()
    app.include_router(photos.router)
    app.dependency_overrides[get_current_user] = lambda: mock_user
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_photo_service] = lambda: fake_photo_svc
    app.dependency_overrides[get_face_recognition_adapter] = lambda: fake_face_adapter
    import io
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (4, 4), color=(10, 20, 30)).save(buf, format="JPEG")
    jpeg_bytes = buf.getvalue()

    try:
        client = TestClient(app)
        res = client.post(
            "/api/photos",
            files={"file": ("beach.jpg", jpeg_bytes, "image/jpeg")},
            data={"trpId": "trp_1", "uploaderId": "usr_spoofed", "uploader_id": "usr_spoofed"},
        )
        assert res.status_code == 200
        assert res.json()["uploader_id"] == mock_user.user_id
    finally:
        app.dependency_overrides.clear()


def test_photos_get_preserves_tagged_user_id_filter(mock_user):
    trip = SimpleNamespace(trip_id="trp_1", owner_user_id=mock_user.user_id)
    photo = SimpleNamespace(
        photo_id="pho_1",
        trip_id="trp_1",
        photo_url="/static/uploads/pho_1.jpg",
        processing_status="completed",
        uploader_id=mock_user.user_id,
        created_at=datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc),
    )
    tag = SimpleNamespace(photo_id="pho_1", user_id="usr_target_bob", confidence=0.96)
    db = _FakeIdentityDB({Trip: [trip], Photo: [photo], User: [], PhotoPerson: [tag]})

    from backend.app.dependencies import get_face_recognition_adapter, get_photo_service
    from backend.tests.fakes import FakeFaceRecognitionAdapter, FakePhotoService

    fake_photo_svc = FakePhotoService()
    fake_face_adapter = FakeFaceRecognitionAdapter()

    app = FastAPI()
    app.include_router(photos.router)
    app.dependency_overrides[get_current_user] = lambda: mock_user
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_photo_service] = lambda: fake_photo_svc
    app.dependency_overrides[get_face_recognition_adapter] = lambda: fake_face_adapter
    try:
        client = TestClient(app)
        res = client.get("/api/photos/trp_1?taggedUserId=usr_target_bob")
        assert res.status_code == 200
        assert len(res.json()) == 1
        assert res.json()[0]["tagged_users"][0]["user_id"] == "usr_target_bob"
    finally:
        app.dependency_overrides.clear()


def test_consensus_proposal_and_vote_ignore_spoofed_actor_ids(mock_user, monkeypatch):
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

    async def _noop_broadcast(*_args, **_kwargs):
        return None

    monkeypatch.setattr(consensus.ws_manager, "broadcast_to_trip", _noop_broadcast)
    db = _FakeIdentityDB(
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

    from backend.app.dependencies import get_proposal_service, get_voting_service
    from backend.tests.fakes import FakeProposalService, FakeVotingService

    fake_proposal_svc = FakeProposalService()
    fake_voting_svc = FakeVotingService()
    fake_voting_svc.proposal_slots["prp_1"] = "itm_1"

    app = FastAPI()
    app.include_router(consensus.router)
    app.dependency_overrides[get_current_user] = lambda: mock_user
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_proposal_service] = lambda: fake_proposal_svc
    app.dependency_overrides[get_voting_service] = lambda: fake_voting_svc
    try:
        client = TestClient(app)
        p_res = client.post(
            "/api/proposals",
            json={
                "itmId": "itm_1",
                "proposed_by_user_id": "usr_spoofed",
                "title": "Sunrise Hike",
                "rationale": "Scenic sunrise trail overlooking the valley",
                "entityType": "poi",
            },
        )
        assert p_res.status_code == 200
        assert p_res.json()["proposal"]["proposed_by_user_id"] == mock_user.user_id
        assert fake_proposal_svc.calls[-1]["proposing_user_id"] == mock_user.user_id

        v_res = client.post(
            "/api/votes",
            json={"prpId": "prp_1", "user_id": "usr_spoofed", "value": "yes"},
        )
        assert v_res.status_code == 200
        assert fake_voting_svc.calls[-1]["user_id"] == mock_user.user_id
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/face/status/usr_target"),
        ("POST", "/api/face/register"),
        ("POST", "/api/photos"),
        ("GET", "/api/photos/trp_1"),
        ("POST", "/api/proposals"),
        ("POST", "/api/votes"),
        ("POST", "/api/proposals/check-timer"),
    ],
)
def test_protected_endpoints_reject_unauthenticated_requests(method, path):
    app = FastAPI()
    app.include_router(face.router)
    app.include_router(photos.router)
    app.include_router(consensus.router)
    app.dependency_overrides[get_current_user] = _reject_unauthenticated
    app.dependency_overrides[get_db] = lambda: _FakeIdentityDB()
    try:
        client = TestClient(app)
        res = client.request(method, path)
        assert res.status_code == 401
    finally:
        app.dependency_overrides.clear()

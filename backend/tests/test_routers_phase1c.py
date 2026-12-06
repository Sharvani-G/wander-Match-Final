"""Level 1 zero-dependency tests for Phase 1C.1 DI seams, RFC 7807 helper, timer contract, and webhook audit."""

import inspect
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend.app.database import get_db
from backend.app.dependencies import (
    get_consensus_service,
    get_photo_service,
    get_proposal_service,
    get_security_service,
    get_trip_service,
    get_voting_service,
)
from backend.app.errors import RFC7807ValidationRoute, build_problem_detail, problem_detail_response
from backend.app.models.additive import SlotConsensus
from backend.app.models.provided import Itinerary, ItineraryItem, Proposal, Trip, TripMember, Vote
from backend.app.routers import auth, consensus, face, matching, photos, trips
from backend.app.routers.consensus import _is_deadline_expired
from backend.app.schemas.proposal import ProposalCreate
from backend.app.schemas.vote import VoteCreate
from backend.app.services.clerk_auth import get_current_user


def test_build_problem_detail_matches_spec_format():
    payload = build_problem_detail(
        error_type="val-empty-no-comment",
        title="Validation Error",
        status=400,
        detail="A non-empty comment explaining the objection is required when voting NO.",
        instance="/api/votes",
        code="VAL_EMPTY_NO_COMMENT",
        invalid_params=[
            {
                "name": "comment",
                "reason": "Must contain at least 1 non-whitespace character",
            }
        ],
    )
    assert payload == {
        "type": "https://wandermatch.app/errors/val-empty-no-comment",
        "title": "Validation Error",
        "status": 400,
        "detail": "A non-empty comment explaining the objection is required when voting NO.",
        "instance": "/api/votes",
        "code": "VAL_EMPTY_NO_COMMENT",
        "invalidParams": [
            {
                "name": "comment",
                "reason": "Must contain at least 1 non-whitespace character",
            }
        ],
    }


def test_problem_detail_response_sets_status_and_media_type():
    resp = problem_detail_response(
        error_type="https://wandermatch.app/errors/val-invalid-entity-type",
        title="Validation Error",
        status=400,
        detail="Unsupported entityType",
        instance="/api/proposals",
        code="VAL_INVALID_ENTITY_TYPE",
    )
    assert resp.status_code == 400
    assert resp.media_type == "application/problem+json"


@pytest.mark.parametrize(
    ("provider", "expected_name"),
    [
        (get_consensus_service, "consensus_service"),
        (get_proposal_service, "proposal_service"),
        (get_voting_service, "voting_service"),
        (get_trip_service, "trip_service"),
        (get_photo_service, "photo_service"),
        (get_security_service, "security_service"),
    ],
)
def test_missing_domain_service_raises_deliberate_503(provider, expected_name):
    with pytest.raises(HTTPException) as exc_info:
        provider(db=None)
    assert exc_info.value.status_code == 503
    assert expected_name in exc_info.value.detail


def test_dependency_override_with_fake_consensus_service(fake_consensus_service):
    test_app = FastAPI()

    @test_app.post("/api/proposals/check-timer")
    def _check_timer(svc=Depends(get_consensus_service)):
        return svc.check_and_expire_timer(None, "prp_test_1")

    test_app.dependency_overrides[get_consensus_service] = lambda: fake_consensus_service
    try:
        client = TestClient(test_app)
        res = client.post("/api/proposals/check-timer")
        assert res.status_code == 200
        assert res.json()["status"] == "CONFIRMED"
    finally:
        test_app.dependency_overrides.clear()


class _FakeQuery:
    def __init__(self, items):
        self._items = items

    def filter(self, *_args, **_kwargs):
        return self

    def first(self):
        return self._items[0] if self._items else None

    def all(self):
        return list(self._items)


class _FakeTimerDB:
    def __init__(self, proposal=None, item=None, itinerary=None, trip=None, consensus_obj=None, votes=None):
        self.mapping = {
            Proposal: [proposal] if proposal is not None else [],
            ItineraryItem: [item] if item is not None else [],
            Itinerary: [itinerary] if itinerary is not None else [],
            Trip: [trip] if trip is not None else [],
            TripMember: [],
            SlotConsensus: [consensus_obj] if consensus_obj is not None else [],
            Vote: votes or [],
        }
        self.committed = False

    def query(self, model):
        return _FakeQuery(self.mapping.get(model, []))

    def commit(self):
        self.committed = True


def test_is_deadline_expired_handles_none_and_timezones():
    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    assert _is_deadline_expired(None, now) is False
    assert _is_deadline_expired(datetime(2026, 12, 6, 11, 59), now) is True
    assert _is_deadline_expired(datetime(2026, 12, 6, 12, 1), now) is False
    assert _is_deadline_expired(datetime(2026, 12, 6, 11, 59, tzinfo=timezone.utc), now) is True
    assert _is_deadline_expired(datetime(2026, 12, 6, 12, 1, tzinfo=timezone.utc), now) is False


def test_check_timer_rejects_advance_minutes_and_invalid_prp_id(mock_user, fake_consensus_service):
    app = FastAPI()
    app.include_router(consensus.router)
    app.dependency_overrides[get_db] = lambda: _FakeTimerDB()
    app.dependency_overrides[get_current_user] = lambda: mock_user
    app.dependency_overrides[get_consensus_service] = lambda: fake_consensus_service
    try:
        client = TestClient(app)
        assert client.post("/api/proposals/check-timer", json={"prpId": "prp_1", "advance_minutes": 10}).status_code == 422
        assert client.post("/api/proposals/check-timer", json={"prpId": "prp_1", "advanceMinutes": 10}).status_code == 422
        assert client.post("/api/proposals/check-timer", json={"prpId": ""}).status_code == 422
        assert client.post("/api/proposals/check-timer", json={}).status_code == 422
        assert client.post("/api/proposals/check-timer", json={"prpId": "prp_missing"}).status_code == 404
    finally:
        app.dependency_overrides.clear()


def test_check_timer_closes_at_none_does_not_crash(mock_user, fake_consensus_service):
    proposal = SimpleNamespace(
        proposal_id="prp_none_1",
        target_item_id="itm_1",
        title="Hike",
        status="open",
        closes_at=None,
    )
    item = SimpleNamespace(item_id="itm_1", itinerary_id="itn_1", title="Old", status="in_consensus")
    itinerary = SimpleNamespace(itinerary_id="itn_1", trip_id="trp_1")
    trip = SimpleNamespace(trip_id="trp_1", owner_user_id=mock_user.user_id)
    cns = SimpleNamespace(item_id="itm_1", slot_status="in_consensus", closes_at=None, updated_at=None)
    fake_consensus_service.timer_responses["itm_1"] = {
        "status": "TERMINAL_OR_NO_ACTIVE_WINDOW",
        "slot_status": "in_consensus",
    }

    app = FastAPI()
    app.include_router(consensus.router)
    app.dependency_overrides[get_db] = lambda: _FakeTimerDB(proposal, item, itinerary, trip, cns, votes=[])
    app.dependency_overrides[get_current_user] = lambda: mock_user
    app.dependency_overrides[get_consensus_service] = lambda: fake_consensus_service
    try:
        client = TestClient(app)
        res = client.post("/api/proposals/check-timer", json={"prpId": "prp_none_1"})
        assert res.status_code == 200
        body = res.json()
        assert body["proposal_id"] == "prp_none_1"
        assert body["closes_at"] is None
        assert body["expired"] is False
        assert body["auto_confirmed"] is False
    finally:
        app.dependency_overrides.clear()


def test_check_timer_expired_valid_timestamp_auto_confirms(monkeypatch, mock_user, fake_consensus_service):
    past = datetime.now(timezone.utc) - timedelta(minutes=2)
    proposal = SimpleNamespace(
        proposal_id="prp_exp_1",
        target_item_id="itm_1",
        title="Confirmed Hike",
        status="open",
        closes_at=past,
    )
    item = SimpleNamespace(item_id="itm_1", itinerary_id="itn_1", title="Old", status="in_consensus")
    itinerary = SimpleNamespace(itinerary_id="itn_1", trip_id="trp_1")
    trip = SimpleNamespace(trip_id="trp_1", owner_user_id=mock_user.user_id)
    cns = SimpleNamespace(item_id="itm_1", slot_status="in_consensus", closes_at=past, updated_at=None)
    fake_consensus_service.timer_responses["itm_1"] = {
        "status": "AUTO_CONFIRMED",
        "proposal_id": "prp_exp_1",
        "itinerary_version": 2,
    }

    async def _noop_broadcast(*_args, **_kwargs):
        return None

    monkeypatch.setattr(consensus.ws_manager, "broadcast_to_trip", _noop_broadcast)

    app = FastAPI()
    app.include_router(consensus.router)
    app.dependency_overrides[get_db] = lambda: _FakeTimerDB(proposal, item, itinerary, trip, cns, votes=[])
    app.dependency_overrides[get_current_user] = lambda: mock_user
    app.dependency_overrides[get_consensus_service] = lambda: fake_consensus_service
    try:
        client = TestClient(app)
        res = client.post("/api/proposals/check-timer", json={"prpId": "prp_exp_1"})
        assert res.status_code == 200
        body = res.json()
        assert body["expired"] is True
        assert body["auto_confirmed"] is True
        assert body["closes_at"] == past.isoformat()
        assert body["slot_status"] == "confirmed"
    finally:
        app.dependency_overrides.clear()


def test_webhook_declares_exact_svix_header_parameters():
    sig = inspect.signature(auth.clerk_webhook)
    assert list(sig.parameters.keys()) == [
        "request",
        "db",
        "svix_id",
        "svix_timestamp",
        "svix_signature",
    ]


@pytest.mark.parametrize(
    "router_module",
    [auth, consensus, face, matching, photos, trips],
)
def test_panchami_routers_use_rfc7807_validation_route(router_module):
    assert router_module.router.route_class is RFC7807ValidationRoute


def test_rfc7807_validation_route_preserves_valid_and_formats_invalid():
    rfc_router = APIRouter(route_class=RFC7807ValidationRoute)
    plain_router = APIRouter()

    @rfc_router.post("/rfc/votes")
    def _rfc_vote(payload: VoteCreate):
        return {"ok": True, "prpId": payload.prp_id}

    @rfc_router.post("/rfc/proposals")
    def _rfc_proposal(payload: ProposalCreate):
        return {"ok": True, "itmId": payload.itm_id}

    @rfc_router.get("/rfc/not-found")
    def _rfc_not_found():
        raise HTTPException(status_code=404, detail="Not here")

    @plain_router.post("/plain/votes")
    def _plain_vote(payload: VoteCreate):
        return {"ok": True}

    app = FastAPI()
    app.include_router(rfc_router)
    app.include_router(plain_router)
    client = TestClient(app)

    # Valid request remains unchanged
    ok = client.post("/rfc/votes", json={"prpId": "prp_1", "value": "yes"})
    assert ok.status_code == 200
    assert ok.json() == {"ok": True, "prpId": "prp_1"}

    # Non-validation HTTPException remains unchanged
    nf = client.get("/rfc/not-found")
    assert nf.status_code == 404
    assert nf.json() == {"detail": "Not here"}

    # Empty NO comment -> 400 VAL_EMPTY_NO_COMMENT
    bad_no = client.post("/rfc/votes", json={"prpId": "prp_1", "value": "no", "comment": "   "})
    assert bad_no.status_code == 400
    assert bad_no.headers["content-type"].startswith("application/problem+json")
    body = bad_no.json()
    assert set(body.keys()) == {"type", "title", "status", "detail", "instance", "code", "invalidParams"}
    assert body["code"] == "VAL_EMPTY_NO_COMMENT"
    assert body["instance"] == "/rfc/votes"

    # Abstain vote -> 400 VAL_INVALID_VOTE_VALUE
    bad_val = client.post("/rfc/votes", json={"prpId": "prp_1", "value": "abstain"})
    assert bad_val.status_code == 400
    assert bad_val.json()["code"] == "VAL_INVALID_VOTE_VALUE"

    # Invalid entityType -> 400 VAL_INVALID_ENTITY_TYPE
    bad_ent = client.post(
        "/rfc/proposals",
        json={
            "itmId": "itm_1",
            "title": "Valid Title",
            "rationale": "Valid rationale with enough length",
            "entityType": "spaceship",
        },
    )
    assert bad_ent.status_code == 400
    assert bad_ent.json()["code"] == "VAL_INVALID_ENTITY_TYPE"

    # Missing required field -> 422 ERR_VALIDATION RFC 7807
    missing = client.post("/rfc/votes", json={})
    assert missing.status_code == 422
    assert missing.json()["code"] == "ERR_VALIDATION"
    assert len(missing.json()["invalidParams"]) >= 1

    # Plain router without RFC7807ValidationRoute remains isolated (default FastAPI 422)
    plain_bad = client.post("/plain/votes", json={})
    assert plain_bad.status_code == 422
    assert "detail" in plain_bad.json()


def test_check_timer_validation_error_returns_rfc7807_problem_json(mock_user, fake_consensus_service):
    app = FastAPI()
    app.include_router(consensus.router)
    app.dependency_overrides[get_db] = lambda: _FakeTimerDB()
    app.dependency_overrides[get_current_user] = lambda: mock_user
    app.dependency_overrides[get_consensus_service] = lambda: fake_consensus_service
    try:
        client = TestClient(app)
        res = client.post("/api/proposals/check-timer", json={"prpId": "prp_1", "advance_minutes": 5})
        assert res.status_code == 422
        assert res.headers["content-type"].startswith("application/problem+json")
        body = res.json()
        assert body["status"] == 422
        assert body["code"] == "ERR_VALIDATION"
        assert body["instance"] == "/api/proposals/check-timer"
    finally:
        app.dependency_overrides.clear()

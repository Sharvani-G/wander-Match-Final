"""Level 1 transport contract tests for Phase 1E (proposals, voting, reconciliation, and RFC 7807 errors).

Note on service-delegation blockers (docs/INTEGRATION_DECISIONS.md §1, §2, §5):
- `consensus.create_proposal`, `consensus.cast_vote`, and `consensus.consensus_reconcile`
  do not yet inject `get_trip_service`, `get_voting_service`, or `get_consensus_service`
  because `submit_proposal` return shape, `POST /api/votes` response shape, and
  `reconcile` contract alignment with `origin/niki-ui` remain unresolved with Sharvani.
- These tests verify every currently implemented router boundary (auth, membership,
  caller identity precedence, RFC 7807 validation, and 503 missing-service seams)
  without inventing unconfirmed service return structures.
"""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient

from backend.app.database import get_db
from backend.app.dependencies import (
    get_consensus_service,
    get_trip_service,
    get_voting_service,
)
from backend.app.errors import RFC7807ValidationRoute
from backend.app.models.additive import SlotConsensus
from backend.app.models.provided import Itinerary, ItineraryItem, Proposal, Trip, TripMember, Vote
from backend.app.routers import consensus
from backend.app.schemas.proposal import ProposalCreate, ReconcileRequest
from backend.app.schemas.vote import VoteCreate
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


class _FakeContractDB:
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
    return SimpleNamespace(user_id="usr_outsider", email="out@example.com", display_name="Outsider")


def test_proposal_wire_contract_validation_and_rfc7807_errors():
    """Verify §11 ProposalCreate contract (aliases, entityType, Decimal costDelta, rationale) via RFC7807ValidationRoute."""
    r = APIRouter(route_class=RFC7807ValidationRoute)

    @r.post("/contract/proposals")
    def _submit(payload: ProposalCreate):
        return payload.model_dump(by_alias=True)

    app = FastAPI()
    app.include_router(r)
    client = TestClient(app)

    ok = client.post(
        "/contract/proposals",
        json={
            "itmId": "itm_1",
            "title": "Morning Walk",
            "rationale": "Avoid afternoon heat and crowds",
            "entityType": "poi",
            "costDelta": "15",
            "currency": "USD",
        },
    )
    assert ok.status_code == 200
    assert ok.json()["costDelta"] == "15.00"
    assert ok.json()["itmId"] == "itm_1"

    bad_ent = client.post(
        "/contract/proposals",
        json={
            "itmId": "itm_1",
            "title": "Morning Walk",
            "rationale": "Avoid afternoon heat and crowds",
            "entityType": "invalid_kind",
        },
    )
    assert bad_ent.status_code == 400
    assert bad_ent.headers["content-type"].startswith("application/problem+json")
    assert bad_ent.json()["code"] == "VAL_INVALID_ENTITY_TYPE"

    short_rationale = client.post(
        "/contract/proposals",
        json={
            "itmId": "itm_1",
            "title": "Morning Walk",
            "rationale": "short",
            "entityType": "poi",
        },
    )
    assert short_rationale.status_code == 422
    assert short_rationale.json()["code"] == "ERR_VALIDATION"


def test_vote_wire_contract_validation_and_rfc7807_errors():
    """Verify §11 VoteCreate contract (yes/no only, trimmed NO comment) via RFC7807ValidationRoute."""
    r = APIRouter(route_class=RFC7807ValidationRoute)

    @r.post("/contract/votes")
    def _vote(payload: VoteCreate):
        return payload.model_dump(by_alias=True)

    app = FastAPI()
    app.include_router(r)
    client = TestClient(app)

    ok_no = client.post("/contract/votes", json={"prpId": "prp_1", "value": "no", "comment": "  Too early  "})
    assert ok_no.status_code == 200
    assert ok_no.json()["comment"] == "Too early"

    bad_val = client.post("/contract/votes", json={"prpId": "prp_1", "value": "abstain"})
    assert bad_val.status_code == 400
    assert bad_val.json()["code"] == "VAL_INVALID_VOTE_VALUE"

    bad_no = client.post("/contract/votes", json={"prpId": "prp_1", "value": "no", "comment": "   "})
    assert bad_no.status_code == 400
    assert bad_no.json()["code"] == "VAL_EMPTY_NO_COMMENT"


def test_consensus_router_proposal_vote_and_reconcile_boundaries(mock_user, monkeypatch):
    """Verify actual consensus.router endpoints enforce auth, membership, and caller identity."""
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
    db = _FakeContractDB(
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

    from backend.app.dependencies import get_proposal_service, get_voting_service
    from backend.tests.fakes import FakeProposalService, FakeVotingService

    fake_proposal_svc = FakeProposalService()
    fake_voting_svc = FakeVotingService()
    fake_voting_svc.proposal_slots["prp_1"] = "itm_1"

    app = FastAPI()
    app.include_router(consensus.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_proposal_service] = lambda: fake_proposal_svc
    app.dependency_overrides[get_voting_service] = lambda: fake_voting_svc
    try:
        client = TestClient(app)

        # Non-member rejected with 403 across proposals, votes, reconcile
        app.dependency_overrides[get_current_user] = _outsider
        assert (
            client.post(
                "/api/proposals",
                json={
                    "itmId": "itm_1",
                    "title": "New Hike",
                    "rationale": "Scenic mountain trail for the morning slot",
                    "entityType": "poi",
                },
            ).status_code
            == 403
        )
        assert client.post("/api/votes", json={"prpId": "prp_1", "value": "yes"}).status_code == 403
        assert client.post("/api/consensus/reconcile", json={"prp_id": "prp_1"}).status_code == 403

        # Authorized caller identity overrides spoofed body IDs
        app.dependency_overrides[get_current_user] = lambda: mock_user
        p_res = client.post(
            "/api/proposals",
            json={
                "itmId": "itm_1",
                "proposed_by_user_id": "usr_spoofed",
                "title": "Sunrise Hike",
                "rationale": "Scenic mountain trail for the morning slot",
                "entityType": "poi",
            },
        )
        assert p_res.status_code == 200
        assert p_res.json()["proposal"]["proposed_by_user_id"] == mock_user.user_id

        v_res = client.post(
            "/api/votes",
            json={"prpId": "prp_1", "user_id": "usr_spoofed", "value": "yes"},
        )
        assert v_res.status_code == 200
        assert v_res.json()["status"] == "success"

        r_res = client.post("/api/consensus/reconcile", json={"prp_id": "prp_1", "user_id": "usr_spoofed"})
        assert r_res.status_code == 200
    finally:
        app.dependency_overrides.clear()


def test_reconcile_wire_schema_and_missing_services_return_503():
    """Verify ReconcileRequest wire contract and 503 behaviour when domain services are absent."""
    req = ReconcileRequest(prpId="prp_1")
    assert req.prp_id == "prp_1"

    app = FastAPI()

    @app.get("/seam/trip")
    def _trip(svc=Depends(get_trip_service)):
        return svc

    @app.get("/seam/voting")
    def _vote(svc=Depends(get_voting_service)):
        return svc

    @app.get("/seam/consensus")
    def _cons(svc=Depends(get_consensus_service)):
        return svc

    app.dependency_overrides[get_db] = lambda: None
    try:
        client = TestClient(app)
        for path in ("/seam/trip", "/seam/voting", "/seam/consensus"):
            res = client.get(path)
            assert res.status_code == 503
            assert "not available" in res.json()["detail"]
    finally:
        app.dependency_overrides.clear()

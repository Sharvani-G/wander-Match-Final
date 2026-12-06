"""Phase 3 tests: Proposal, Voting (AC-VOT-02), and Mode NA Countdown DI wiring + RFC 7807 + WS post-commit."""

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from backend.app.database import get_db
from backend.app.dependencies import (
    get_consensus_service,
    get_proposal_service,
    get_voting_service,
)
from backend.app.models.additive import SlotConsensus
from backend.app.models.provided import Itinerary, ItineraryItem, Proposal, Trip, TripMember
from backend.app.routers import consensus
from backend.app.services.clerk_auth import get_current_user
from backend.tests.fakes import (
    EntityNotFoundError,
    FakeConsensusService,
    FakeProposalService,
    FakeVotingService,
    InvalidStateTransitionError,
    MandatoryCommentMissingError,
    UnauthorizedDomainActionError,
)


class _FakeQuery:
    def __init__(self, rows):
        self._rows = list(rows)

    def filter(self, *_args, **_kwargs):
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def first(self):
        return self._rows[0] if self._rows else None

    def all(self):
        return list(self._rows)


class _FakePhase3DB:
    def __init__(self, data_by_model):
        self._data = data_by_model

    def query(self, model):
        return _FakeQuery(self._data.get(model, []))


def _build_base_db(closes_at=None, slot_status="in_consensus", mode="Mode NA"):
    trip = SimpleNamespace(trip_id="trp_p3", owner_user_id="usr_owner", mode=mode)
    itinerary = SimpleNamespace(itinerary_id="itn_p3", trip_id="trp_p3")
    item = SimpleNamespace(item_id="itm_p3", itinerary_id="itn_p3", title="Kyoto Shrine", status="in_consensus")
    prp1 = SimpleNamespace(
        proposal_id="prp_1",
        itinerary_id="itn_p3",
        target_item_id="itm_p3",
        title="Fushimi Inari",
        status="open",
        closes_at=closes_at,
    )
    prp2 = SimpleNamespace(
        proposal_id="prp_2",
        itinerary_id="itn_p3",
        target_item_id="itm_p3",
        title="Arashiyama Bamboo",
        status="open",
        closes_at=closes_at,
    )
    cns = SimpleNamespace(
        item_id="itm_p3",
        slot_status=slot_status,
        current_round=1,
        consensus_cycle=1,
        closes_at=closes_at,
    )
    return _FakePhase3DB(
        {
            Trip: [trip],
            Itinerary: [itinerary],
            ItineraryItem: [item],
            TripMember: [SimpleNamespace(trip_id="trp_p3", user_id="usr_member", status="active")],
            Proposal: [prp1, prp2],
            SlotConsensus: [cns],
        }
    )


def test_create_proposal_delegates_to_service_and_broadcasts_post_commit(monkeypatch, mock_user):
    db = _build_base_db()
    fake_proposal_svc = FakeProposalService()
    ws_events = []

    async def _capture(trip_id, message, exclude_user_id=None):
        ws_events.append((trip_id, message))

    monkeypatch.setattr(consensus.ws_manager, "broadcast_to_trip", _capture)

    app = FastAPI()
    app.include_router(consensus.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_member")
    app.dependency_overrides[get_proposal_service] = lambda: fake_proposal_svc
    try:
        client = TestClient(app)
        res = client.post(
            "/api/proposals",
            json={
                "itmId": "itm_p3",
                "title": "Fushimi Inari Dawn Walk",
                "rationale": "Avoids midday crowds and captures sunrise light.",
                "entityType": "poi",
                "entityId": "poi_fushimi",
                "costDelta": "15.5",
                "currency": "USD",
            },
        )
        assert res.status_code == 200
        call = fake_proposal_svc.calls[-1]
        assert call["itinerary_id"] == "itn_p3"
        assert call["target_item_id"] == "itm_p3"
        assert call["proposing_user_id"] == "usr_member"
        assert call["cost_delta"] == Decimal("15.50")
        assert call["entity_type"] == "poi"
        assert call["entity_id"] == "poi_fushimi"

        assert len(ws_events) == 1
        assert ws_events[0][0] == "trp_p3"
        assert ws_events[0][1]["type"] == "proposalCreated"
        assert ws_events[0][1]["proposal"]["costDelta"] == "15.50"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize(
    ("exc", "expected_status", "expected_code"),
    [
        (EntityNotFoundError("Slot not found"), 404, "ERR_ENTITY_NOT_FOUND"),
        (UnauthorizedDomainActionError("Not an active member"), 403, "ERR_UNAUTHORIZED_DOMAIN_ACTION"),
        (InvalidStateTransitionError("Slot already confirmed"), 409, "ERR_INVALID_STATE_TRANSITION"),
    ],
)
def test_create_proposal_maps_domain_errors_and_never_broadcasts(
    monkeypatch, exc, expected_status, expected_code
):
    db = _build_base_db()
    fake_proposal_svc = FakeProposalService()
    fake_proposal_svc.raise_on_create = exc
    ws_events = []

    async def _capture(trip_id, message, exclude_user_id=None):
        ws_events.append((trip_id, message))

    monkeypatch.setattr(consensus.ws_manager, "broadcast_to_trip", _capture)

    app = FastAPI()
    app.include_router(consensus.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_member")
    app.dependency_overrides[get_proposal_service] = lambda: fake_proposal_svc
    try:
        client = TestClient(app)
        res = client.post(
            "/api/proposals",
            json={
                "itmId": "itm_p3",
                "title": "Fushimi Inari Dawn Walk",
                "rationale": "Avoids midday crowds and captures sunrise light.",
                "entityType": "poi",
            },
        )
        assert res.status_code == expected_status
        assert res.headers["content-type"].startswith("application/problem+json")
        assert res.json()["code"] == expected_code
        assert ws_events == []
    finally:
        app.dependency_overrides.clear()


def test_vote_enforces_ac_vot_02_competing_yes_retraction(monkeypatch):
    db = _build_base_db()
    fake_voting_svc = FakeVotingService()
    fake_voting_svc.proposal_slots = {"prp_1": "itm_p3", "prp_2": "itm_p3"}
    ws_events = []

    async def _capture(trip_id, message, exclude_user_id=None):
        ws_events.append((trip_id, message))

    monkeypatch.setattr(consensus.ws_manager, "broadcast_to_trip", _capture)

    app = FastAPI()
    app.include_router(consensus.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_member")
    app.dependency_overrides[get_voting_service] = lambda: fake_voting_svc
    try:
        client = TestClient(app)

        # Vote YES on prp_1
        r1 = client.post("/api/votes", json={"prpId": "prp_1", "value": "yes"})
        assert r1.status_code == 200
        assert r1.json()["yes_count"] == 1
        assert r1.json()["retracted_competing_yes"] is False

        # Vote YES on competing prp_2 in same slot -> retracts YES on prp_1
        r2 = client.post("/api/votes", json={"prpId": "prp_2", "value": "yes"})
        assert r2.status_code == 200
        body2 = r2.json()
        assert body2["retracted_competing_yes"] is True
        assert body2["yes_count"] == 1

        summary = fake_voting_svc.get_slot_votes_summary(db, "itm_p3", "usr_member")
        assert summary["proposals"]["prp_1"]["yes_votes"] == 0
        assert summary["proposals"]["prp_2"]["yes_votes"] == 1
        assert ws_events[-1][1]["type"] == "voteCast"
        assert ws_events[-1][1]["retractedCompetingYes"] is True
    finally:
        app.dependency_overrides.clear()


def test_vote_rejects_empty_no_comment_and_maps_domain_error_without_ws(monkeypatch):
    db = _build_base_db()
    fake_voting_svc = FakeVotingService()
    ws_events = []

    async def _capture(trip_id, message, exclude_user_id=None):
        ws_events.append((trip_id, message))

    monkeypatch.setattr(consensus.ws_manager, "broadcast_to_trip", _capture)

    app = FastAPI()
    app.include_router(consensus.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_member")
    app.dependency_overrides[get_voting_service] = lambda: fake_voting_svc
    try:
        client = TestClient(app)
        bad_no = client.post("/api/votes", json={"prpId": "prp_1", "value": "no", "comment": "   "})
        assert bad_no.status_code == 400
        assert bad_no.json()["code"] == "VAL_EMPTY_NO_COMMENT"
        assert ws_events == []

        fake_voting_svc.raise_on_vote = MandatoryCommentMissingError("Comment required")
        svc_err = client.post("/api/votes", json={"prpId": "prp_1", "value": "yes"})
        assert svc_err.status_code == 400
        assert svc_err.json()["code"] == "VAL_EMPTY_NO_COMMENT"
        assert ws_events == []
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize(
    ("service_result", "expected_auto", "expected_ws_status"),
    [
        (
            {
                "status": "WINDOW_ACTIVE",
                "item_id": "itm_p3",
                "closes_at": "2026-10-29T12:10:00+00:00",
                "current_round": 1,
            },
            False,
            None,
        ),
        (
            {
                "status": "WINDOW_CLOSED_ADVISORY",
                "item_id": "itm_p3",
                "closes_at": "2026-10-29T12:00:00+00:00",
                "current_round": 1,
                "message": "Voting window closed in Mode A; pending admin decision",
            },
            False,
            None,
        ),
        (
            {
                "status": "AUTO_CONFIRMED",
                "proposal_id": "prp_1",
                "itinerary_version": 2,
            },
            True,
            "CONFIRMED",
        ),
        (
            {
                "status": "RECONCILIATION_REQUIRED",
                "current_round": 2,
            },
            False,
            "IN_CONSENSUS",
        ),
        (
            {
                "status": "ROUND_CAP_BRANCHED",
                "itinerary_version": 3,
            },
            False,
            "BRANCHED",
        ),
        (
            {
                "status": "NO_OPEN_PROPOSAL",
                "item_id": "itm_p3",
            },
            False,
            None,
        ),
        (
            {
                "status": "CONFIRMED",
                "item_id": "itm_p3",
            },
            False,
            None,
        ),
        (
            {
                "status": "BRANCHED",
                "item_id": "itm_p3",
            },
            False,
            None,
        ),
    ],
)
def test_check_timer_delegates_to_consensus_service_outcomes(
    monkeypatch, service_result, expected_auto, expected_ws_status
):
    closes_dt = datetime(2026, 10, 29, 12, 10, 0, tzinfo=timezone.utc)
    db = _build_base_db(closes_at=closes_dt)
    fake_consensus_svc = FakeConsensusService()
    fake_consensus_svc.timer_responses["itm_p3"] = service_result
    ws_events = []

    async def _capture(trip_id, message, exclude_user_id=None):
        ws_events.append((trip_id, message))

    monkeypatch.setattr(consensus.ws_manager, "broadcast_to_trip", _capture)

    app = FastAPI()
    app.include_router(consensus.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_member")
    app.dependency_overrides[get_consensus_service] = lambda: fake_consensus_svc
    try:
        client = TestClient(app)
        res = client.post("/api/proposals/check-timer", json={"prpId": "prp_1"})
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == service_result["status"]
        assert body["auto_confirmed"] is expected_auto
        assert "remaining_seconds" not in body
        assert fake_consensus_svc.timer_calls[-1] == {
            "item_id": "itm_p3",
            "caller_user_id": "usr_member",
        }
        if expected_ws_status is None:
            assert ws_events == []
        else:
            assert len(ws_events) == 1
            assert ws_events[0][1]["type"] == "slotStatusChanged"
            assert ws_events[0][1]["slotStatus"] == expected_ws_status
    finally:
        app.dependency_overrides.clear()


def test_batch_vote_validation_returns_rfc7807_400_and_supports_valid_votes(monkeypatch):
    db = _build_base_db()
    fake_voting_svc = FakeVotingService()
    fake_voting_svc.proposal_slots = {"prp_1": "itm_p3"}
    ws_events = []

    async def _capture(trip_id, message, exclude_user_id=None):
        ws_events.append((trip_id, message))

    monkeypatch.setattr(consensus.ws_manager, "broadcast_to_trip", _capture)

    app = FastAPI()
    app.include_router(consensus.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_member")
    app.dependency_overrides[get_voting_service] = lambda: fake_voting_svc
    try:
        client = TestClient(app)

        # Invalid vote value -> 400 RFC 7807 (not 500)
        bad_val = client.post(
            "/api/votes/batch",
            json={
                "itm_id": "itm_p3",
                "prp_id": "prp_1",
                "votes": [{"user_id": "usr_member", "value": "abstain"}],
            },
        )
        assert bad_val.status_code == 400
        assert bad_val.headers["content-type"].startswith("application/problem+json")
        assert bad_val.json()["code"] == "VAL_INVALID_VOTE_VALUE"
        assert ws_events == []

        # NO vote with blank comment -> 400 RFC 7807 (not 500)
        blank_no = client.post(
            "/api/votes/batch",
            json={
                "itm_id": "itm_p3",
                "prp_id": "prp_1",
                "votes": [{"user_id": "usr_member", "value": "no", "comment": "   "}],
            },
        )
        assert blank_no.status_code == 400
        assert blank_no.headers["content-type"].startswith("application/problem+json")
        assert blank_no.json()["code"] == "VAL_EMPTY_NO_COMMENT"
        assert ws_events == []

        # Valid YES vote -> 200
        ok_yes = client.post(
            "/api/votes/batch",
            json={
                "itm_id": "itm_p3",
                "prp_id": "prp_1",
                "votes": [{"user_id": "usr_member", "value": "yes"}],
            },
        )
        assert ok_yes.status_code == 200
        assert ok_yes.json()["value"] == "yes"

        # Valid NO vote with trimmed comment -> 200
        ok_no = client.post(
            "/api/votes/batch",
            json={
                "itm_id": "itm_p3",
                "prp_id": "prp_1",
                "votes": [{"user_id": "usr_member", "value": "no", "comment": "  Too crowded  "}],
            },
        )
        assert ok_no.status_code == 200
        assert ok_no.json()["value"] == "no"
        assert ok_no.json()["comment"] == "Too crowded"
    finally:
        app.dependency_overrides.clear()


def test_vote_same_proposal_revote_and_role_membership_window_guards(monkeypatch):
    db = _build_base_db()
    fake_voting_svc = FakeVotingService()
    fake_voting_svc.proposal_slots = {"prp_1": "itm_p3", "prp_2": "itm_p3"}
    fake_voting_svc.members = {
        "usr_member": {"status": "active", "role": "member"},
        "usr_viewer": {"status": "active", "role": "viewer"},
        "usr_accepted": {"status": "accepted", "role": "member"},
    }
    db._data[TripMember].extend(
        [
            SimpleNamespace(trip_id="trp_p3", user_id="usr_viewer", status="active"),
            SimpleNamespace(trip_id="trp_p3", user_id="usr_accepted", status="accepted"),
        ]
    )
    ws_events = []

    async def _capture(trip_id, message, exclude_user_id=None):
        ws_events.append((trip_id, message))

    monkeypatch.setattr(consensus.ws_manager, "broadcast_to_trip", _capture)

    app = FastAPI()
    app.include_router(consensus.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_voting_service] = lambda: fake_voting_svc
    try:
        client = TestClient(app)

        # Active member can vote; same-proposal re-voting does not report competing retraction
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_member")
        v1 = client.post("/api/votes", json={"prpId": "prp_1", "value": "yes"}).json()
        assert v1["retracted_prior_yes"] is False
        assert v1["retracted_competing_yes"] is False

        v1_repeat = client.post("/api/votes", json={"prpId": "prp_1", "value": "yes"}).json()
        assert v1_repeat["retracted_prior_yes"] is False
        assert v1_repeat["retracted_competing_yes"] is False

        # Competing YES sets both retracted_prior_yes and retracted_competing_yes True
        v2 = client.post("/api/votes", json={"prpId": "prp_2", "value": "yes"}).json()
        assert v2["retracted_prior_yes"] is True
        assert v2["retracted_competing_yes"] is True

        # Viewer role cannot vote -> 403
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_viewer")
        viewer_res = client.post("/api/votes", json={"prpId": "prp_1", "value": "yes"})
        assert viewer_res.status_code == 403
        assert viewer_res.json()["code"] == "ERR_UNAUTHORIZED_DOMAIN_ACTION"

        # 'accepted' status (non-'active') rejected by VotingDomainService -> 403
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_accepted")
        acc_res = client.post("/api/votes", json={"prpId": "prp_1", "value": "yes"})
        assert acc_res.status_code == 403
        assert acc_res.json()["code"] == "ERR_UNAUTHORIZED_DOMAIN_ACTION"

        # Closed voting window rejected -> 409
        fake_voting_svc.closed_slots.add("itm_p3")
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_member")
        closed_res = client.post("/api/votes", json={"prpId": "prp_1", "value": "yes"})
        assert closed_res.status_code == 409
        assert closed_res.json()["code"] == "ERR_INVALID_STATE_TRANSITION"
    finally:
        app.dependency_overrides.clear()

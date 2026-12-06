"""Phase 5A.2 tests: Chat-to-Proposal integration (/api/chat/{msg_id}/propose & /api/messages/{msg_id}/propose)."""

from datetime import datetime, timezone
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.database import Base, get_db
from backend.app.dependencies import get_consensus_service
from backend.app.models.additive import SlotConsensus, TripChatMessage
from backend.app.models.provided import Itinerary, ItineraryItem, Proposal, Trip, TripMember, User
from backend.app.routers import consensus
from backend.app.services.clerk_auth import get_current_user
from backend.tests.fakes import (
    ConsensusNotReachedError,
    FakeConsensusService,
    IneligibleCandidateError,
    VersionConflictError,
)


def _build_sqlite_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    db = SessionLocal()

    owner = User(user_id="usr_owner", display_name="Owner", email="owner@example.com")
    member = User(user_id="usr_member", display_name="Member", email="member@example.com")
    outsider = User(user_id="usr_outsider", display_name="Outsider", email="outsider@example.com")

    trip = Trip(
        trip_id="trp_1",
        owner_user_id="usr_owner",
        title="Kyoto",
        destination_city_id="cty_kyoto",
        start_date=datetime(2026, 11, 1, tzinfo=timezone.utc).date(),
        end_date=datetime(2026, 11, 5, tzinfo=timezone.utc).date(),
        party_size=2,
        mode="Mode NA",
        status="planning",
    )
    other_trip = Trip(
        trip_id="trp_other",
        owner_user_id="usr_outsider",
        title="Osaka",
        destination_city_id="cty_osaka",
        start_date=datetime(2026, 11, 1, tzinfo=timezone.utc).date(),
        end_date=datetime(2026, 11, 5, tzinfo=timezone.utc).date(),
        party_size=2,
        mode="Mode NA",
        status="planning",
    )
    itn = Itinerary(itinerary_id="itn_1", trip_id="trp_1", name="Main", version=3, is_active=True)
    other_itn = Itinerary(itinerary_id="itn_other", trip_id="trp_other", name="Other", version=1, is_active=True)
    itm = ItineraryItem(item_id="itm_1", itinerary_id="itn_1", day_index=1, sort_order=1, item_type="poi", title="Old Shrine")
    other_itm = ItineraryItem(item_id="itm_other", itinerary_id="itn_other", day_index=1, sort_order=1, item_type="poi", title="Osaka Castle")
    cns = SlotConsensus(consensus_id="cns_1", item_id="itm_1", slot_status="IN_CONSENSUS", current_round=1, consensus_cycle=1)

    prp = Proposal(
        proposal_id="prp_ref_1",
        itinerary_id="itn_1",
        proposed_by_user_id="usr_member",
        action="replace",
        target_item_id="itm_1",
        title="Gion Evening Walk",
        rationale="Great evening atmosphere",
        status="open",
    )
    other_prp = Proposal(
        proposal_id="prp_other",
        itinerary_id="itn_other",
        proposed_by_user_id="usr_outsider",
        action="replace",
        target_item_id="itm_other",
        title="Osaka Food Tour",
        rationale="Street food",
        status="open",
    )

    msg_with_ref = TripChatMessage(
        message_id="msg_ref",
        trip_id="trp_1",
        user_id="usr_member",
        content="Let's do Gion Evening Walk!",
        is_proposal=True,
        proposal_ref_id="prp_ref_1",
    )
    msg_plain = TripChatMessage(
        message_id="msg_plain",
        trip_id="trp_1",
        user_id="usr_member",
        content="How about visiting Arashiyama Bamboo Grove?",
        is_proposal=False,
        proposal_ref_id=None,
    )
    msg_cross_trip = TripChatMessage(
        message_id="msg_cross",
        trip_id="trp_1",
        user_id="usr_member",
        content="Cross trip ref",
        is_proposal=True,
        proposal_ref_id="prp_other",
    )

    db.add_all(
        [
            owner,
            member,
            outsider,
            trip,
            other_trip,
            itn,
            other_itn,
            itm,
            other_itm,
            cns,
            prp,
            other_prp,
            msg_with_ref,
            msg_plain,
            msg_cross_trip,
        ]
    )
    db.add(TripMember(member_id="mem_1", trip_id="trp_1", user_id="usr_member", role="member", status="active"))
    db.commit()
    return engine, db


@pytest.mark.parametrize("route_prefix", ["/api/chat", "/api/messages"])
def test_chat_propose_aliases_unanimous_confirmed_and_queued(monkeypatch, route_prefix):
    engine, db = _build_sqlite_db()
    fake_svc = FakeConsensusService()
    fake_svc.chat_override_responses["itm_1"] = {
        "status": "CONFIRMED",
        "slot_id": "itm_1",
        "proposal_id": "prp_ref_1",
        "itinerary_version": 4,
        "confirmed_by": "usr_member",
        "mode": "Mode NA",
    }
    ws_events = []

    async def _capture(trip_id, message, exclude_user_id=None):
        ws_events.append((trip_id, message))

    monkeypatch.setattr(consensus.ws_manager, "broadcast_to_trip", _capture)

    app = FastAPI()
    app.include_router(consensus.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_member")
    app.dependency_overrides[get_consensus_service] = lambda: fake_svc
    try:
        client = TestClient(app)

        # 1. Empty-body call with proposal_ref_id -> CONFIRMED + slotStatusChanged WS broadcast
        res = client.post(f"{route_prefix}/msg_ref/propose")
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "CONFIRMED"
        assert body["proposalId"] == "prp_ref_1"
        assert body["itineraryVersion"] == 4

        call = fake_svc.chat_override_calls[-1]
        assert call["item_id"] == "itm_1"
        assert call["expected_version"] == 3
        assert call["agreeing_user_ids"] is None
        assert call["actor_user_id"] == "usr_member"
        assert call["proposed_item_data"] == {"proposal_id": "prp_ref_1", "title": "Gion Evening Walk"}

        assert len(ws_events) == 1
        assert ws_events[0][0] == "trp_1"
        assert ws_events[0][1]["type"] == "slotStatusChanged"
        assert ws_events[0][1]["slotStatus"] == "CONFIRMED"
        assert ws_events[0][1]["acceptedProposalId"] == "prp_ref_1"

        # 2. Non-unanimous queued path with explicit itemId on plain chat message (spoofed agreeingUserIds ignored)
        ws_events.clear()
        fake_svc.chat_override_responses.clear()
        q_res = client.post(
            f"{route_prefix}/msg_plain/propose",
            json={
                "itemId": "itm_1",
                "expectedVersion": 3,
                "agreeingUserIds": ["usr_owner", "usr_member"],
                "userId": "usr_owner",
            },
        )
        assert q_res.status_code == 200
        q_body = q_res.json()
        assert q_body["status"] == "QUEUED_AS_PROPOSAL"
        q_call = fake_svc.chat_override_calls[-1]
        assert q_call["agreeing_user_ids"] is None  # client-supplied agreeingUserIds never trusted
        assert q_call["actor_user_id"] == "usr_member"
        assert len(ws_events) == 1
        assert ws_events[0][1]["type"] == "proposalCreated"
        assert ws_events[0][1]["itmId"] == "itm_1"
    finally:
        app.dependency_overrides.clear()
        db.close()
        engine.dispose()


def test_chat_propose_guards_missing_non_member_cross_trip_empty_body_and_conflict(monkeypatch):
    engine, db = _build_sqlite_db()
    fake_svc = FakeConsensusService()
    ws_events = []

    async def _capture(trip_id, message, exclude_user_id=None):
        ws_events.append((trip_id, message))

    monkeypatch.setattr(consensus.ws_manager, "broadcast_to_trip", _capture)

    app = FastAPI()
    app.include_router(consensus.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_consensus_service] = lambda: fake_svc
    try:
        client = TestClient(app)

        # Missing message -> 404
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_member")
        r_404 = client.post("/api/chat/msg_missing/propose")
        assert r_404.status_code == 404
        assert r_404.json()["code"] == "ERR_CHAT_MESSAGE_NOT_FOUND"

        # Non-member -> 403
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_outsider")
        r_403 = client.post("/api/messages/msg_ref/propose")
        assert r_403.status_code == 403

        # Authorized member error paths
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_member")

        # Cross-trip proposal_ref_id -> 409
        r_cross = client.post("/api/chat/msg_cross/propose")
        assert r_cross.status_code == 409
        assert r_cross.json()["code"] == "ERR_PROPOSAL_SCOPE_MISMATCH"

        # Empty body with no proposal_ref_id -> 400 ERR_CHAT_PROPOSE_TARGET_REQUIRED
        r_empty = client.post("/api/messages/msg_plain/propose")
        assert r_empty.status_code == 400
        assert r_empty.json()["code"] == "ERR_CHAT_PROPOSE_TARGET_REQUIRED"

        # Conflicting caller itemId when proposal_ref_id exists -> 409
        r_conflict = client.post("/api/chat/msg_ref/propose", json={"itemId": "itm_other"})
        assert r_conflict.status_code == 409
        assert r_conflict.json()["code"] == "ERR_CHAT_PROPOSE_ITEM_CONFLICT"

        assert fake_svc.chat_override_calls == []
        assert ws_events == []
    finally:
        app.dependency_overrides.clear()
        db.close()
        engine.dispose()


def test_chat_propose_domain_errors_and_already_confirmed_idempotency(monkeypatch):
    engine, db = _build_sqlite_db()
    fake_svc = FakeConsensusService()
    ws_events = []

    async def _capture(trip_id, message, exclude_user_id=None):
        ws_events.append((trip_id, message))

    monkeypatch.setattr(consensus.ws_manager, "broadcast_to_trip", _capture)

    app = FastAPI()
    app.include_router(consensus.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_member")
    app.dependency_overrides[get_consensus_service] = lambda: fake_svc
    try:
        client = TestClient(app)

        # 1. Closed / ineligible proposal -> 409 RFC 7807, no broadcast
        fake_svc.raise_on_chat_override = IneligibleCandidateError("Proposal is not open")
        r_closed = client.post("/api/chat/msg_ref/propose")
        assert r_closed.status_code == 409
        assert r_closed.json()["code"] == "ERR_INELIGIBLE_CANDIDATE"
        assert ws_events == []

        # 2. Stale expected version -> 409 RFC 7807, no broadcast
        fake_svc.raise_on_chat_override = VersionConflictError("Itinerary version mismatch")
        r_stale = client.post("/api/chat/msg_ref/propose", json={"expectedVersion": 1})
        assert r_stale.status_code == 409
        assert r_stale.json()["code"] == "ERR_VERSION_CONFLICT"
        assert ws_events == []

        # 3. ALREADY_CONFIRMED -> 200 idempotent, no duplicate WS broadcast
        fake_svc.raise_on_chat_override = None
        fake_svc.chat_override_responses["itm_1"] = {
            "status": "ALREADY_CONFIRMED",
            "slot_id": "itm_1",
            "proposal_id": "prp_ref_1",
            "itinerary_version": 4,
            "idempotent": True,
        }
        r_idem = client.post("/api/messages/msg_ref/propose")
        assert r_idem.status_code == 200
        assert r_idem.json()["status"] == "ALREADY_CONFIRMED"
        assert r_idem.json()["idempotent"] is True
        assert ws_events == []

        # 4. ConsensusNotReachedError -> 409 RFC 7807 ERR_CONSENSUS_NOT_REACHED, no broadcast
        fake_svc.raise_on_chat_override = ConsensusNotReachedError("Unanimity not verified")
        r_cnr = client.post("/api/chat/msg_ref/propose")
        assert r_cnr.status_code == 409
        assert r_cnr.json()["code"] == "ERR_CONSENSUS_NOT_REACHED"
        assert ws_events == []
    finally:
        app.dependency_overrides.clear()
        db.close()
        engine.dispose()


def test_chat_propose_proposal_created_fields_and_ws_failure_resilience(monkeypatch):
    engine, db = _build_sqlite_db()
    fake_svc = FakeConsensusService()
    ws_events = []

    async def _capture(trip_id, message, exclude_user_id=None):
        ws_events.append((trip_id, message))

    monkeypatch.setattr(consensus.ws_manager, "broadcast_to_trip", _capture)

    app = FastAPI()
    app.include_router(consensus.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_member")
    app.dependency_overrides[get_consensus_service] = lambda: fake_svc
    try:
        client = TestClient(app)

        # 1. Plain message QUEUED_AS_PROPOSAL includes rationale, costDelta, currency when available
        r_full = client.post(
            "/api/chat/msg_plain/propose",
            json={
                "itemId": "itm_1",
                "title": "Bamboo Walk",
                "rationale": "Morning quiet walk through Arashiyama",
                "costDelta": "12.5",
                "currency": "USD",
            },
        )
        assert r_full.status_code == 200
        prop_evt = ws_events[-1][1]["proposal"]
        assert prop_evt["rationale"] == "Morning quiet walk through Arashiyama"
        assert prop_evt["costDelta"] == "12.50"
        assert prop_evt["currency"] == "USD"

        # 2. Referenced proposal QUEUED_AS_PROPOSAL omits missing optional fields safely
        ws_events.clear()
        r_min = client.post("/api/chat/msg_ref/propose")
        assert r_min.status_code == 200
        min_evt = ws_events[-1][1]["proposal"]
        assert min_evt["title"] == "Gion Evening Walk"
        assert "costDelta" not in min_evt
        assert "currency" not in min_evt

        # 3. Unexpected WS broadcast failure does not invalidate committed CONFIRMED or QUEUED result
        async def _failing_ws(*_args, **_kwargs):
            raise ConnectionError("WS down")

        monkeypatch.setattr(consensus.ws_manager, "broadcast_event", _failing_ws)
        fake_svc.chat_override_responses["itm_1"] = {
            "status": "CONFIRMED",
            "slot_id": "itm_1",
            "proposal_id": "prp_ref_1",
            "itinerary_version": 4,
        }
        r_ws_conf = client.post("/api/chat/msg_ref/propose")
        assert r_ws_conf.status_code == 200
        assert r_ws_conf.json()["status"] == "CONFIRMED"

        fake_svc.chat_override_responses.clear()
        r_ws_q = client.post("/api/chat/msg_ref/propose")
        assert r_ws_q.status_code == 200
        assert r_ws_q.json()["status"] == "QUEUED_AS_PROPOSAL"
    finally:
        app.dependency_overrides.clear()
        db.close()
        engine.dispose()

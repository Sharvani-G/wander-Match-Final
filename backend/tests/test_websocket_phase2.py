"""Level 1 & in-memory SQLite tests for Phase 2 WebSocket hardening, resyncSnapshot, and broadcasts."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional

import jwt
import pytest
from fastapi import FastAPI, Query, WebSocket, WebSocketDisconnect
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.websockets import WebSocketDisconnect as StarletteWSDisconnect

from backend.app.database import Base
from backend.app.models.additive import Branch, BranchMember, SlotConsensus
from backend.app.models.provided import Itinerary, ItineraryItem, Proposal, Trip, TripMember, User, Vote
from backend.app.websocket_manager import ConnectionManager, verify_websocket_token

TEST_HS256_SECRET = "test-only-hs256-signing-secret-32bytes"


def _make_jwt(sub: str, exp_delta_seconds: int = 300, secret: str = TEST_HS256_SECRET) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": sub,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=exp_delta_seconds)).timestamp()),
    }
    return jwt.encode(payload, secret, algorithm="HS256")


def _build_sqlite_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    db = Session()

    owner = User(user_id="usr_owner", display_name="Owner", email="owner@example.com")
    accepted = User(user_id="usr_member", display_name="Member", email="member@example.com")
    active = User(user_id="usr_active", display_name="Active", email="active@example.com")
    pending = User(user_id="usr_pending", display_name="Pending", email="pending@example.com")
    rejected = User(user_id="usr_rejected", display_name="Rejected", email="rejected@example.com")
    outsider = User(user_id="usr_outsider", display_name="Outsider", email="out@example.com")

    trip_a = Trip(trip_id="trp_a", owner_user_id="usr_owner", title="Kyoto Trip", mode="Mode NA", status="planning")
    trip_b = Trip(trip_id="trp_b", owner_user_id="usr_owner", title="Osaka Trip", mode="Mode A", status="planning")
    itn_a = Itinerary(itinerary_id="itn_a", trip_id="trp_a", version=1, is_active=True, currency="USD")
    item_a = ItineraryItem(
        item_id="itm_a1",
        itinerary_id="itn_a",
        day_index=1,
        sort_order=1,
        title="Fushimi Inari",
        cost=Decimal("0.00"),
        currency="USD",
    )
    cns_a = SlotConsensus(consensus_id="cns_a1", item_id="itm_a1", slot_status="IN_CONSENSUS", current_round=1)
    prp_a = Proposal(
        proposal_id="prp_a1",
        itinerary_id="itn_a",
        proposed_by_user_id="usr_owner",
        action="replace",
        target_item_id="itm_a1",
        title="Early Hike",
        rationale="Avoid crowds",
        cost_delta=Decimal("15.50"),
        currency="USD",
        status="open",
    )
    vot_a = Vote(vote_id="vot_a1", proposal_id="prp_a1", user_id="usr_member", value="yes")
    brc_a = Branch(branch_id="brc_a1", item_id="itm_a1", title="Track A", status="OPEN")
    bm_a = BranchMember(member_id="bmb_a1", branch_id="brc_a1", user_id="usr_member", confirmed=False)

    db.add_all([owner, accepted, active, pending, rejected, outsider, trip_a, trip_b, itn_a, item_a, cns_a, prp_a, vot_a, brc_a, bm_a])
    db.add_all(
        [
            TripMember(member_id="tmb_1", trip_id="trp_a", user_id="usr_member", role="editor", status="accepted"),
            TripMember(member_id="tmb_1b", trip_id="trp_a", user_id="usr_active", role="editor", status="active"),
            TripMember(member_id="tmb_2", trip_id="trp_a", user_id="usr_pending", role="editor", status="pending"),
            TripMember(member_id="tmb_3", trip_id="trp_a", user_id="usr_rejected", role="editor", status="rejected"),
        ]
    )
    db.commit()
    return engine, db


def _make_ws_app(manager: ConnectionManager, db):
    app = FastAPI()

    @app.websocket("/ws/trips/{trip_id}/{user_id}")
    @app.websocket("/ws/trips/{trip_id}")
    async def _ws_endpoint(
        websocket: WebSocket,
        trip_id: str,
        user_id: Optional[str] = None,
        token: Optional[str] = Query(None),
    ):
        auth_uid = await manager.authenticate_and_connect(
            websocket=websocket,
            trip_id=trip_id,
            path_user_id=user_id,
            token=token,
            db=db,
        )
        if not auth_uid:
            return
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            manager.disconnect(trip_id, auth_uid)

    return app


def test_verify_websocket_token_rejects_missing_invalid_expired_and_accepts_valid(monkeypatch):
    monkeypatch.setenv("CLERK_SECRET_KEY", TEST_HS256_SECRET)

    assert verify_websocket_token(None) is None
    assert verify_websocket_token("") is None
    assert verify_websocket_token("null") is None
    assert verify_websocket_token("undefined") is None
    assert verify_websocket_token("not.a.jwt") is None
    assert verify_websocket_token(_make_jwt("usr_owner", exp_delta_seconds=-60)) is None
    assert verify_websocket_token(_make_jwt("usr_owner", secret="wrong-secret-key-32-bytes-long!")) is None
    assert verify_websocket_token(_make_jwt("usr_owner")) == "usr_owner"
    assert verify_websocket_token(f"Bearer {_make_jwt('usr_member')}") == "usr_member"


def test_websocket_auth_close_codes_4401_and_4403(monkeypatch):
    monkeypatch.setenv("CLERK_SECRET_KEY", TEST_HS256_SECRET)
    engine, db = _build_sqlite_db()
    manager = ConnectionManager()
    app = _make_ws_app(manager, db)
    client = TestClient(app)

    try:
        # 1. Missing token -> 4401
        with pytest.raises(StarletteWSDisconnect) as exc_missing:
            with client.websocket_connect("/ws/trips/trp_a"):
                pass
        assert exc_missing.value.code == 4401

        # 2. Malformed / invalid token -> 4401
        with pytest.raises(StarletteWSDisconnect) as exc_bad:
            with client.websocket_connect("/ws/trips/trp_a?token=malformed-token"):
                pass
        assert exc_bad.value.code == 4401

        # 3. Expired token -> 4401
        expired = _make_jwt("usr_owner", exp_delta_seconds=-10)
        with pytest.raises(StarletteWSDisconnect) as exc_exp:
            with client.websocket_connect(f"/ws/trips/trp_a?token={expired}"):
                pass
        assert exc_exp.value.code == 4401

        # 4. Non-member -> 4403
        outsider_tok = _make_jwt("usr_outsider")
        with pytest.raises(StarletteWSDisconnect) as exc_out:
            with client.websocket_connect(f"/ws/trips/trp_a?token={outsider_tok}"):
                pass
        assert exc_out.value.code == 4403

        # 5. Pending & rejected members -> 4403
        for blocked_uid in ("usr_pending", "usr_rejected"):
            blocked_tok = _make_jwt(blocked_uid)
            with pytest.raises(StarletteWSDisconnect) as exc_blk:
                with client.websocket_connect(f"/ws/trips/trp_a?token={blocked_tok}"):
                    pass
            assert exc_blk.value.code == 4403

        # 5b. Nonexistent trip -> 4403
        owner_tok = _make_jwt("usr_owner")
        with pytest.raises(StarletteWSDisconnect) as exc_notrip:
            with client.websocket_connect(f"/ws/trips/trp_missing?token={owner_tok}"):
                pass
        assert exc_notrip.value.code == 4403

        # 6. Forged path user_id != token sub -> 4403
        member_tok = _make_jwt("usr_member")
        with pytest.raises(StarletteWSDisconnect) as exc_forge:
            with client.websocket_connect(f"/ws/trips/trp_a/usr_owner?token={member_tok}"):
                pass
        assert exc_forge.value.code == 4403
    finally:
        db.close()
        engine.dispose()


def test_websocket_owner_and_member_connect_resync_camelcase_and_disconnect(monkeypatch):
    monkeypatch.setenv("CLERK_SECRET_KEY", TEST_HS256_SECRET)
    engine, db = _build_sqlite_db()
    manager = ConnectionManager()
    app = _make_ws_app(manager, db)
    client = TestClient(app)

    try:
        owner_tok = _make_jwt("usr_owner")
        member_tok = _make_jwt("usr_member")

        with client.websocket_connect(f"/ws/trips/trp_a?token={owner_tok}") as ws_owner:
            msg = ws_owner.receive_json()
            assert msg["type"] == "resyncSnapshot"
            assert msg["tripId"] == "trp_a"
            assert msg["userId"] == "usr_owner"

            snap = msg["snapshot"]
            assert snap["tripId"] == "trp_a"
            assert snap["title"] == "Kyoto Trip"
            assert len(snap["slots"]) == 1
            slot = snap["slots"][0]
            assert slot["itemId"] == "itm_a1"
            assert slot["slotStatus"] == "IN_CONSENSUS"
            assert slot["proposals"][0]["proposalId"] == "prp_a1"
            assert slot["proposals"][0]["costDelta"] == "15.50"
            assert isinstance(slot["proposals"][0]["costDelta"], str)
            assert slot["proposals"][0]["votes"][0]["userId"] == "usr_member"
            assert slot["branches"][0]["branchId"] == "brc_a1"
            assert "embedding_data" not in str(snap)

            assert "usr_owner" in manager.active_rooms["trp_a"]

            with client.websocket_connect(f"/ws/trips/trp_a?token={member_tok}") as ws_member:
                m_msg = ws_member.receive_json()
                assert m_msg["type"] == "resyncSnapshot"
                assert m_msg["userId"] == "usr_member"
                active_tok = _make_jwt("usr_active")
                with client.websocket_connect(f"/ws/trips/trp_a?token={active_tok}") as ws_active:
                    a_msg = ws_active.receive_json()
                    assert a_msg["type"] == "resyncSnapshot"
                    assert a_msg["userId"] == "usr_active"
                    assert set(manager.active_rooms["trp_a"].keys()) == {"usr_owner", "usr_member", "usr_active"}

        # After context exits, both disconnects clean up the room
        assert "trp_a" not in manager.active_rooms
    finally:
        db.close()
        engine.dispose()


def test_websocket_event_envelopes_isolation_and_dead_client_resilience():
    class _FakeWS:
        def __init__(self, fail: bool = False):
            self.fail = fail
            self.sent = []

        async def send_json(self, data):
            if self.fail:
                raise RuntimeError("socket closed")
            self.sent.append(data)

    manager = ConnectionManager()
    ws_a1 = _FakeWS()
    ws_a2 = _FakeWS()
    ws_a_dead = _FakeWS(fail=True)
    ws_b1 = _FakeWS()

    manager.active_rooms["trp_a"] = {
        "usr_1": ws_a1,
        "usr_2": ws_a2,
        "usr_dead": ws_a_dead,
    }
    manager.active_rooms["trp_b"] = {"usr_3": ws_b1}

    async def _run():
        await manager.broadcast_event("trp_a", "voteCast", {"prpId": "prp_1", "value": "yes"})
        await manager.broadcast_event("trp_a", "proposalCreated", {"prpId": "prp_2"})
        await manager.broadcast_event("trp_a", "slotStatusChanged", {"itmId": "itm_1", "slotStatus": "CONFIRMED"})
        await manager.broadcast_ai_plan("trp_a", {"itmId": "itm_1", "title": "Compromise"})

    asyncio.run(_run())

    # Dead client removed automatically without blocking healthy clients
    assert "usr_dead" not in manager.active_rooms["trp_a"]
    assert set(manager.active_rooms["trp_a"].keys()) == {"usr_1", "usr_2"}

    # Trip B isolated from Trip A broadcasts
    assert ws_b1.sent == []

    # Both Trip A healthy clients received all 5 canonical events
    expected_types = [
        "voteCast",
        "proposalCreated",
        "slotStatusChanged",
        "aiRecommendationReady",
        "aiPlanGenerated",
    ]
    for ws in (ws_a1, ws_a2):
        assert [m["type"] for m in ws.sent] == expected_types
        assert all(m["tripId"] == "trp_a" for m in ws.sent)

    # Explicit disconnect cleanup
    manager.disconnect("trp_a", "usr_1")
    manager.disconnect("trp_a", "usr_2")
    assert "trp_a" not in manager.active_rooms


def test_consensus_router_emits_camelcase_events_only_after_commit(monkeypatch):
    """Verify consensus.py broadcasts camelCase envelopes and dual AI aliases strictly after db.commit()."""
    from types import SimpleNamespace
    from backend.app.database import get_db
    from backend.app.routers import consensus
    from backend.app.services.clerk_auth import get_current_user

    engine, db = _build_sqlite_db()
    events = []
    call_order = []

    orig_commit = db.commit

    def _tracked_commit():
        call_order.append("commit")
        orig_commit()

    db.commit = _tracked_commit

    async def _capture_send(trip_id, message, exclude_user_id=None):
        call_order.append(f"ws:{message['type']}")
        events.append((trip_id, message))

    monkeypatch.setattr(consensus.ws_manager, "broadcast_to_trip", _capture_send)

    from backend.app.dependencies import get_proposal_service, get_voting_service
    from backend.tests.fakes import FakeProposalService, FakeVotingService

    class _CommitTrackingProposalService(FakeProposalService):
        def create_slot_proposal(self, db, **kwargs):
            res = super().create_slot_proposal(db, **kwargs)
            db.commit()
            return res

    class _CommitTrackingVotingService(FakeVotingService):
        def cast_vote(self, db, **kwargs):
            res = super().cast_vote(db, **kwargs)
            db.commit()
            return res

    fake_proposal_svc = _CommitTrackingProposalService()
    fake_voting_svc = _CommitTrackingVotingService()
    fake_voting_svc.proposal_slots["prp_a1"] = "itm_a1"

    app = FastAPI()
    app.include_router(consensus.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_owner")
    app.dependency_overrides[get_proposal_service] = lambda: fake_proposal_svc
    app.dependency_overrides[get_voting_service] = lambda: fake_voting_svc
    try:
        client = TestClient(app)

        p_res = client.post(
            "/api/proposals",
            json={
                "itmId": "itm_a1",
                "title": "Sunset Walk",
                "rationale": "Evening walk along the riverfront",
                "entityType": "poi",
            },
        )
        assert p_res.status_code == 200
        assert call_order[-2:] == ["commit", "ws:proposalCreated"]
        prop_evt = events[-1][1]
        assert prop_evt["tripId"] == "trp_a"
        assert prop_evt["itmId"] == "itm_a1"
        assert prop_evt["proposal"]["itnId"] == "itm_a1"
        assert prop_evt["proposal"]["costDelta"] == "0.00"

        v_res = client.post("/api/votes", json={"prpId": "prp_a1", "value": "no", "comment": "Too early"})
        assert v_res.status_code == 200
        vote_evt = events[-1][1]
        assert vote_evt["type"] == "voteCast"
        assert vote_evt["tripId"] == "trp_a"
        assert vote_evt["prpId"] == "prp_a1"
        assert vote_evt["usrId"] == "usr_owner"
        assert vote_evt["value"] == "no"
        assert vote_evt["comment"] == "Too early"

        ai_res = client.post("/api/consensus/reconcile", json={"prp_id": "prp_a1"})
        assert ai_res.status_code == 200
        assert [e[1]["type"] for e in events[-2:]] == ["aiRecommendationReady", "aiPlanGenerated"]
        assert all(e[1]["tripId"] == "trp_a" and e[1]["itmId"] == "itm_a1" for e in events[-2:])
    finally:
        app.dependency_overrides.clear()
        db.close()
        engine.dispose()

"""Phase 5A.1 tests: Trip chat membership hardening, validation, and post-commit newChatMessage WS broadcast."""

from datetime import datetime, timezone
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.database import Base, get_db
from backend.app.models.additive import TripChatMessage
from backend.app.models.provided import Trip, TripMember, User
from backend.app.routers import trips
from backend.app.schemas.trip import MAX_CHAT_CONTENT_LENGTH
from backend.app.services.clerk_auth import get_current_user


def _build_sqlite_chat_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    db = SessionLocal()

    owner = User(user_id="usr_owner", display_name="Owner Alice", email="owner@example.com")
    member_active = User(user_id="usr_active", display_name="Active Bob", email="bob@example.com")
    member_accepted = User(user_id="usr_accepted", display_name="Accepted Carol", email="carol@example.com")
    outsider = User(user_id="usr_outsider", display_name="Outsider Eve", email="eve@example.com")
    trip = Trip(
        trip_id="trp_chat",
        owner_user_id="usr_owner",
        title="Kyoto Chat Trip",
        destination_city_id="cty_kyoto",
        start_date=datetime(2026, 11, 1, tzinfo=timezone.utc).date(),
        end_date=datetime(2026, 11, 5, tzinfo=timezone.utc).date(),
        party_size=3,
        mode="Mode NA",
        status="planning",
    )
    db.add_all([owner, member_active, member_accepted, outsider, trip])
    db.add_all(
        [
            TripMember(member_id="mem_1", trip_id="trp_chat", user_id="usr_active", role="member", status="active"),
            TripMember(member_id="mem_2", trip_id="trp_chat", user_id="usr_accepted", role="member", status="accepted"),
            TripMember(member_id="mem_3", trip_id="trp_chat", user_id="usr_outsider", role="member", status="pending"),
        ]
    )
    db.commit()
    return engine, db


def test_chat_history_requires_membership_and_preserves_chronological_order():
    engine, db = _build_sqlite_chat_db()
    t1 = datetime(2026, 12, 7, 1, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 7, 1, 5, tzinfo=timezone.utc)
    db.add_all(
        [
            TripChatMessage(message_id="msg_2", trip_id="trp_chat", user_id="usr_active", content="Second", created_at=t2),
            TripChatMessage(message_id="msg_1", trip_id="trp_chat", user_id="usr_owner", content="First", created_at=t1),
        ]
    )
    db.commit()

    app = FastAPI()
    app.include_router(trips.router)
    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)

        # Non-member (pending) rejected with 403
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_outsider")
        assert client.get("/api/trips/trp_chat/chat").status_code == 403

        # Missing trip returns 404
        assert client.get("/api/trips/trp_missing/chat").status_code == 404

        # Active & accepted members can retrieve chat ordered by created_at ASC
        for uid in ("usr_active", "usr_accepted"):
            app.dependency_overrides[get_current_user] = lambda u=uid: SimpleNamespace(user_id=u)
            res = client.get("/api/trips/trp_chat/chat")
            assert res.status_code == 200
            rows = res.json()
            assert [r["messageId"] for r in rows] == ["msg_1", "msg_2"]
            assert [r["content"] for r in rows] == ["First", "Second"]
            assert rows[0]["senderName"] == "Owner Alice"
    finally:
        app.dependency_overrides.clear()
        db.close()
        engine.dispose()


def test_post_chat_enforces_membership_anti_spoofing_and_content_validation(monkeypatch):
    engine, db = _build_sqlite_chat_db()
    ws_events = []

    async def _capture(trip_id, message, exclude_user_id=None):
        ws_events.append((trip_id, message))

    monkeypatch.setattr(trips.ws_manager, "broadcast_to_trip", _capture)

    app = FastAPI()
    app.include_router(trips.router)
    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)

        # Non-member cannot post -> 403 and no broadcast
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
            user_id="usr_outsider", display_name="Eve", avatar_url=None
        )
        r_403 = client.post("/api/trips/trp_chat/chat", json={"content": "Let me in"})
        assert r_403.status_code == 403
        assert ws_events == []

        # Authorized member: empty/whitespace and >MAX_CHAT_CONTENT_LENGTH rejected with 422 RFC 7807
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
            user_id="usr_active", display_name="Active Bob", avatar_url="https://img/bob.png"
        )
        r_empty = client.post("/api/trips/trp_chat/chat", json={"content": "   "})
        assert r_empty.status_code == 422
        assert r_empty.headers["content-type"].startswith("application/problem+json")
        assert ws_events == []

        r_long = client.post("/api/trips/trp_chat/chat", json={"content": "x" * (MAX_CHAT_CONTENT_LENGTH + 1)})
        assert r_long.status_code == 422
        assert ws_events == []

        # Spoofed userId/senderId and unsupported frontend attachment fields are ignored; trimmed content persisted
        r_ok = client.post(
            "/api/trips/trp_chat/chat",
            json={
                "userId": "usr_owner",
                "senderId": "usr_owner",
                "content": "  Tea ceremony at 4pm?  ",
                "isProposal": False,
                "attachment": {"url": "/static/uploads/fake.png"},
            },
        )
        assert r_ok.status_code == 200
        body = r_ok.json()
        assert body["userId"] == "usr_active"
        assert body["senderName"] == "Active Bob"
        assert body["content"] == "Tea ceremony at 4pm?"
        assert "attachment" not in body
    finally:
        app.dependency_overrides.clear()
        db.close()
        engine.dispose()


def test_post_chat_broadcasts_after_commit_and_handles_persistence_and_ws_failures(monkeypatch):
    engine, db = _build_sqlite_chat_db()
    call_order = []
    ws_events = []
    orig_commit = db.commit

    def _tracked_commit():
        call_order.append("commit")
        orig_commit()

    db.commit = _tracked_commit

    async def _capture(trip_id, message, exclude_user_id=None):
        call_order.append(f"ws:{message['type']}")
        ws_events.append((trip_id, message))

    monkeypatch.setattr(trips.ws_manager, "broadcast_to_trip", _capture)

    app = FastAPI()
    app.include_router(trips.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        user_id="usr_active", display_name="Active Bob", avatar_url="https://img/bob.png"
    )
    try:
        client = TestClient(app)

        # 1. Successful commit triggers newChatMessage broadcast with frontend-expected fields
        res = client.post("/api/trips/trp_chat/chat", json={"content": "Book Gion tour"})
        assert res.status_code == 200
        assert call_order == ["commit", "ws:newChatMessage"]
        trip_id, evt = ws_events[-1]
        assert trip_id == "trp_chat"
        assert evt["type"] == "newChatMessage"
        assert evt["tripId"] == "trp_chat"
        assert evt["messageId"] == evt["msgId"]
        assert evt["userId"] == evt["usrId"] == "usr_active"
        assert evt["senderName"] == evt["displayName"] == "Active Bob"
        assert evt["content"] == evt["text"] == "Book Gion tour"
        assert evt["createdAt"] == evt["sentAt"]

        # 2. Failed DB commit must NOT broadcast
        ws_events.clear()

        def _failing_commit():
            raise RuntimeError("DB write failed")

        db.commit = _failing_commit
        with pytest.raises(RuntimeError, match="DB write failed"):
            client.post("/api/trips/trp_chat/chat", json={"content": "Should not broadcast"})
        assert ws_events == []

        # 3. WS failure after commit must still return persisted 200 response
        db.commit = orig_commit

        async def _failing_ws(*_args, **_kwargs):
            raise ConnectionError("WS down")

        monkeypatch.setattr(trips.ws_manager, "broadcast_to_trip", _failing_ws)
        res_ws_fail = client.post("/api/trips/trp_chat/chat", json={"content": "Persisted despite WS error"})
        assert res_ws_fail.status_code == 200
        assert res_ws_fail.json()["content"] == "Persisted despite WS error"
    finally:
        app.dependency_overrides.clear()
        db.close()
        engine.dispose()

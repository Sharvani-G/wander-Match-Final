"""Phase 5B tests: Branch listing, confirmation, idempotency, WS broadcasts, and modification."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.database import Base, get_db
from backend.app.models.additive import Branch, BranchMember, RevisionHistory, SlotConsensus
from backend.app.models.provided import Itinerary, ItineraryItem, Trip, TripMember, User
from backend.app.routers import consensus
from backend.app.services.clerk_auth import get_current_user


def _build_branch_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    db = SessionLocal()

    alice = User(user_id="usr_alice", display_name="Alice", email="alice@example.com")
    bob = User(user_id="usr_bob", display_name="Bob", email="bob@example.com")
    carol = User(user_id="usr_carol", display_name="Carol", email="carol@example.com")
    outsider = User(user_id="usr_outsider", display_name="Outsider", email="out@example.com")

    trip = Trip(
        trip_id="trp_b1",
        owner_user_id="usr_alice",
        title="Kyoto Branch Trip",
        destination_city_id="cty_kyoto",
        start_date=datetime(2026, 11, 1, tzinfo=timezone.utc).date(),
        end_date=datetime(2026, 11, 5, tzinfo=timezone.utc).date(),
        party_size=3,
        mode="Mode NA",
        status="planning",
    )
    itn = Itinerary(itinerary_id="itn_b1", trip_id="trp_b1", name="Main", version=2, is_active=True)
    itm = ItineraryItem(item_id="itm_b1", itinerary_id="itn_b1", day_index=1, sort_order=1, item_type="poi", title="Shrine")
    other_itm = ItineraryItem(item_id="itm_other", itinerary_id="itn_b1", day_index=1, sort_order=2, item_type="poi", title="Dinner")
    cns = SlotConsensus(consensus_id="cns_b1", item_id="itm_b1", slot_status="BRANCHED", current_round=3, consensus_cycle=1)

    t0 = datetime(2026, 12, 7, 1, 0, tzinfo=timezone.utc)
    b1 = Branch(
        branch_id="brc_a",
        item_id="itm_b1",
        parent_branch_id=None,
        title="Track A",
        rationale="Morning temple route",
        entity_type="poi",
        cost_delta=Decimal("12.50"),
        currency="USD",
        status="OPEN",
        created_at=t0,
    )
    b2 = Branch(
        branch_id="brc_b",
        item_id="itm_b1",
        parent_branch_id=None,
        title="Track B",
        rationale="Coffee & market",
        entity_type="poi",
        cost_delta=Decimal("0.00"),
        currency="USD",
        status="OPEN",
        created_at=t0 + timedelta(seconds=1),
    )
    b_child = Branch(
        branch_id="brc_child",
        item_id="itm_b1",
        parent_branch_id="brc_a",
        title="Track A Nested",
        rationale="Optional add-on",
        status="OPEN",
        created_at=t0 + timedelta(seconds=2),
    )
    b_other = Branch(
        branch_id="brc_other",
        item_id="itm_other",
        parent_branch_id=None,
        title="Other Slot Branch",
        rationale="Should not leak",
        status="OPEN",
        created_at=t0,
    )

    db.add_all([alice, bob, carol, outsider, trip, itn, itm, other_itm, cns, b1, b2, b_child, b_other])
    db.add_all(
        [
            TripMember(member_id="tm_1", trip_id="trp_b1", user_id="usr_bob", role="member", status="active"),
            TripMember(member_id="tm_2", trip_id="trp_b1", user_id="usr_carol", role="member", status="active"),
            BranchMember(member_id="bmb_1", branch_id="brc_a", user_id="usr_alice", confirmed=False, created_at=t0),
            BranchMember(member_id="bmb_2", branch_id="brc_a", user_id="usr_bob", confirmed=False, created_at=t0 + timedelta(seconds=1)),
            BranchMember(member_id="bmb_3", branch_id="brc_b", user_id="usr_carol", confirmed=False, created_at=t0),
        ]
    )
    db.commit()
    return engine, db


@pytest.mark.parametrize("path_tpl", ["/api/branches/{itm_id}", "/api/items/{itm_id}/branches"])
def test_branch_listing_aliases_auth_and_contract(path_tpl):
    engine, db = _build_branch_db()
    app = FastAPI()
    app.include_router(consensus.router)
    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)

        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_outsider")
        assert client.get(path_tpl.format(itm_id="itm_b1")).status_code == 403

        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_bob")
        assert client.get(path_tpl.format(itm_id="itm_missing")).status_code == 404

        res = client.get(path_tpl.format(itm_id="itm_b1"))
        assert res.status_code == 200
        rows = res.json()
        assert [r["brcId"] for r in rows] == ["brc_a", "brc_b", "brc_child"]
        assert rows[0]["costDelta"] == "12.50"
        assert rows[0]["status"] == "OPEN"
        assert [m["usrId"] for m in rows[0]["members"]] == ["usr_alice", "usr_bob"]
        assert rows[0]["members"][0]["displayName"] == "Alice"
        assert rows[2]["parentBranchId"] == "brc_a"
    finally:
        app.dependency_overrides.clear()
        db.close()
        engine.dispose()


def test_branch_confirm_lifecycle_idempotency_and_ws_broadcasts(monkeypatch):
    engine, db = _build_branch_db()
    ws_events = []

    async def _capture(trip_id, message, exclude_user_id=None):
        ws_events.append((trip_id, message))

    monkeypatch.setattr(consensus.ws_manager, "broadcast_to_trip", _capture)

    app = FastAPI()
    app.include_router(consensus.router)
    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)

        # Missing branch -> 404; non-member -> 403; trip member not in branch -> 403
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_alice")
        assert client.post("/api/branches/brc_missing/confirm").status_code == 404

        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_outsider")
        assert client.post("/api/branches/brc_a/confirm").status_code == 403

        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_carol")
        not_in_brc = client.post("/api/branches/brc_a/confirm")
        assert not_in_brc.status_code == 403
        assert not_in_brc.json()["code"] == "ERR_BRANCH_MEMBER_REQUIRED"

        # 1. Alice confirms brc_a (Bob not yet confirmed) -> branch stays OPEN, 0 WS events
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_alice")
        r_a1 = client.post("/api/branches/brc_a/confirm")
        assert r_a1.status_code == 200
        assert r_a1.json()["status"] == "OPEN"
        assert r_a1.json()["branchFinalized"] is False
        assert ws_events == []

        # Retry by Alice is idempotent with 0 duplicate WS events
        r_a1_retry = client.post("/api/branches/brc_a/confirm")
        assert r_a1_retry.status_code == 200
        assert r_a1_retry.json()["alreadyConfirmed"] is True
        assert ws_events == []

        # 2. Bob confirms brc_a -> brc_a FINALIZED, branchConfirmed broadcast (brc_b still OPEN)
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_bob")
        r_a2 = client.post("/api/branches/brc_a/confirm")
        assert r_a2.status_code == 200
        assert r_a2.json()["status"] == "FINALIZED"
        assert r_a2.json()["branchFinalized"] is True
        assert r_a2.json()["slotConfirmed"] is False
        assert [e[1]["type"] for e in ws_events] == ["branchConfirmed"]
        assert ws_events[0][1]["brcId"] == "brc_a"

        # Retry by Bob on FINALIZED branch -> idempotent, no duplicate broadcast
        ws_events.clear()
        r_a2_retry = client.post("/api/branches/brc_a/confirm")
        assert r_a2_retry.status_code == 200
        assert r_a2_retry.json()["alreadyConfirmed"] is True
        assert ws_events == []

        # 3. Carol confirms brc_b -> brc_b FINALIZED AND all top-level branches finalized -> slot CONFIRMED!
        # (brc_child has parent_branch_id="brc_a" and stays OPEN without blocking top-level slot confirmation)
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_carol")
        r_b = client.post("/api/branches/brc_b/confirm")
        assert r_b.status_code == 200
        assert r_b.json()["status"] == "FINALIZED"
        assert r_b.json()["branchFinalized"] is True
        assert r_b.json()["slotConfirmed"] is True
        assert r_b.json()["slotStatus"] == "CONFIRMED"
        assert [e[1]["type"] for e in ws_events] == ["branchConfirmed", "slotStatusChanged"]
        assert ws_events[1][1]["slotStatus"] == "CONFIRMED"
    finally:
        app.dependency_overrides.clear()
        db.close()
        engine.dispose()


def test_branch_modify_validation_auth_and_revision_note():
    engine, db = _build_branch_db()
    app = FastAPI()
    app.include_router(consensus.router)
    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)

        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_outsider")
        assert client.post("/api/branches/brc_a/modify", json={"comment": "Change time"}).status_code == 403

        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_carol")
        assert client.post("/api/branches/brc_a/modify", json={"comment": "Not my branch"}).status_code == 403

        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_alice")
        assert client.post("/api/branches/brc_missing/modify", json={"comment": "Missing"}).status_code == 404
        assert client.post("/api/branches/brc_a/modify", json={"comment": "   "}).status_code == 422

        res = client.post("/api/branches/brc_a/modify", json={"comment": "  Move to 10am instead  "})
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "MODIFICATION_RECORDED"
        assert body["comment"] == "Move to 10am instead"

        rev = db.query(RevisionHistory).filter(RevisionHistory.revision_id == body["revisionId"]).first()
        assert rev is not None
        assert rev.snapshot_data["snapshot_type"] == "BRANCH_MODIFICATION_NOTE"
        assert rev.snapshot_data["branch_id"] == "brc_a"
        assert rev.snapshot_data["comment"] == "Move to 10am instead"

        # Finalized branch cannot be modified -> 409
        db.query(Branch).filter(Branch.branch_id == "brc_a").update({"status": "FINALIZED"})
        db.commit()
        r_fin = client.post("/api/branches/brc_a/modify", json={"comment": "Too late"})
        assert r_fin.status_code == 409
        assert r_fin.json()["code"] == "ERR_INVALID_STATE_TRANSITION"
    finally:
        app.dependency_overrides.clear()
        db.close()
        engine.dispose()


def test_branch_confirm_zero_top_level_and_ws_commit_resilience(monkeypatch):
    engine, db = _build_branch_db()
    # Replace item branches with only a nested child branch (zero top-level branches)
    db.query(Branch).filter(Branch.branch_id.in_(["brc_a", "brc_b"])).update({"parent_branch_id": "brc_parent_missing"})
    db.add(BranchMember(member_id="bmb_child", branch_id="brc_child", user_id="usr_alice", confirmed=False))
    db.commit()

    ws_events = []

    async def _capture(trip_id, message, exclude_user_id=None):
        ws_events.append((trip_id, message))

    monkeypatch.setattr(consensus.ws_manager, "broadcast_to_trip", _capture)

    app = FastAPI()
    app.include_router(consensus.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_alice")
    try:
        client = TestClient(app)

        # 1. Confirming nested-only branch finalizes branch, but zero top-level branches -> slot stays BRANCHED
        r_child = client.post("/api/branches/brc_child/confirm")
        assert r_child.status_code == 200
        assert r_child.json()["branchFinalized"] is True
        assert r_child.json()["slotConfirmed"] is False
        assert r_child.json()["slotStatus"] == "BRANCHED"
        assert [e[1]["type"] for e in ws_events] == ["branchConfirmed"]

        # 2. Failed DB commit emits zero WS broadcasts
        ws_events.clear()
        db.add(BranchMember(member_id="bmb_a_fail", branch_id="brc_a", user_id="usr_carol", confirmed=False))
        db.commit()
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="usr_carol")

        orig_commit = db.commit

        def _fail_commit():
            raise RuntimeError("DB failure")

        db.commit = _fail_commit
        with pytest.raises(RuntimeError, match="DB failure"):
            client.post("/api/branches/brc_a/confirm")
        assert ws_events == []

        # 3. WS failure after commit still returns persisted 200
        db.commit = orig_commit

        async def _fail_ws(*_args, **_kwargs):
            raise ConnectionError("WS down")

        monkeypatch.setattr(consensus.ws_manager, "broadcast_event", _fail_ws)
        r_ws_fail = client.post("/api/branches/brc_a/confirm")
        assert r_ws_fail.status_code == 200
        assert r_ws_fail.json()["confirmed"] is True
    finally:
        app.dependency_overrides.clear()
        db.close()
        engine.dispose()

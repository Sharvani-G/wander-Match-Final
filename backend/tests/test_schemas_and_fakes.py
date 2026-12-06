"""Level 1 zero-dependency unit tests for Phase 1A Pydantic wire schemas and fake service seams."""

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.app.schemas import to_camel
from backend.app.schemas.proposal import ProposalCreate
from backend.app.schemas.vote import VoteCreate, VoteResponse


def test_to_camel_conversion():
    assert to_camel("user_id") == "userId"
    assert to_camel("cost_delta") == "costDelta"
    assert to_camel("title") == "title"


def test_proposal_create_camel_and_snake_aliases():
    payload = {
        "itmId": "itm_7a2b9c",
        "title": "Fushimi Inari Early Morning Hike",
        "rationale": "Avoid crowds and catch sunrise over torii gates",
        "entityType": "poi",
        "entityId": "poi_fushimi_01",
        "costDelta": "15",
        "currency": "USD",
    }
    model = ProposalCreate(**payload)
    assert model.itm_id == "itm_7a2b9c"
    assert model.entity_type == "poi"
    assert model.cost_delta == "15.00"

    dumped = model.model_dump(by_alias=True)
    assert dumped["itmId"] == "itm_7a2b9c"
    assert dumped["costDelta"] == "15.00"
    assert "itm_id" not in dumped


def test_proposal_create_rejects_invalid_cost_delta():
    base = {
        "itmId": "itm_1",
        "title": "Valid Title",
        "rationale": "Valid rationale with enough characters",
        "entityType": "poi",
    }
    for bad_cost in ["not-a-number", "NaN", "Infinity"]:
        with pytest.raises(ValidationError):
            ProposalCreate(**base, costDelta=bad_cost)


def test_proposal_create_defaults_snake_case_and_length_bounds():
    model = ProposalCreate(
        itm_id="itm_2",
        title="Tea Ceremony",
        rationale="Quiet afternoon cultural activity",
        entity_type="poi",
    )
    assert model.cost_delta == "0.00"
    assert model.currency == "USD"
    assert model.entity_id is None

    with pytest.raises(ValidationError):
        ProposalCreate(itmId="itm_2", title="ab", rationale="Valid rationale text", entityType="poi")

    with pytest.raises(ValidationError):
        ProposalCreate(itmId="itm_2", title="Valid", rationale="short", entityType="poi")

    with pytest.raises(ValidationError):
        ProposalCreate(
            itmId="itm_2",
            title="Valid",
            rationale="Valid rationale text",
            entityType="poi",
            currency="US",
        )


def test_vote_create_binary_only():
    yes_vote = VoteCreate(prpId="prp_1", value="yes")
    assert yes_vote.prp_id == "prp_1"
    assert yes_vote.value == "yes"

    snake_vote = VoteCreate(prp_id="prp_2", value="no", comment="Too expensive")
    assert snake_vote.prp_id == "prp_2"
    assert snake_vote.comment == "Too expensive"

    with pytest.raises(ValidationError):
        VoteCreate(prpId="prp_1", value="abstain")


def test_vote_response_serializes_camelcase():
    resp = VoteResponse(
        vot_id="vot_1",
        prp_id="prp_1",
        user_id="usr_alice",
        value="no",
        comment="Too early",
        cast_at="2026-10-29T10:00:00Z",
    )
    dumped = resp.model_dump(by_alias=True)
    assert dumped == {
        "votId": "vot_1",
        "prpId": "prp_1",
        "userId": "usr_alice",
        "value": "no",
        "comment": "Too early",
        "castAt": "2026-10-29T10:00:00Z",
    }


def test_fake_services_and_dependency_override_pattern(
    mock_user, fake_consensus_service, fake_trip_service, fake_photo_service, fake_voting_service
):
    assert fake_trip_service.is_user_authorized_member(None, "trp_test_1", mock_user.user_id) is True

    with pytest.raises(PermissionError):
        fake_trip_service.get_trip_detail(None, "trp_test_1", "usr_outsider")

    with pytest.raises(KeyError):
        fake_consensus_service.check_and_expire_timer(None, "prp_missing")

    with pytest.raises(ValueError, match="ERR_STALE_VERSION"):
        fake_consensus_service.submit_clarification(
            None, "slt_1", "com_1", mock_user.user_id, "Need wheelchair access", version=2, token="tok"
        )

    vote = fake_voting_service.cast_vote(None, "prp_test_1", mock_user.user_id, "yes")
    assert vote["value"] == "yes"
    with pytest.raises(ValueError, match="VAL_EMPTY_NO_COMMENT"):
        fake_voting_service.cast_vote(None, "prp_test_1", mock_user.user_id, "no", comment="   ")

    photo = fake_photo_service.save_uploaded_photo_record(
        None,
        photo_id="pho_1",
        trip_id="trp_test_1",
        uploader_id=mock_user.user_id,
        photo_url="/static/uploads/pho_1.jpg",
    )
    assert photo["processing_status"] == "pending"

    def get_consensus_dep():
        raise RuntimeError("Should be overridden in Level 1 test")

    test_app = FastAPI()

    @test_app.post("/test-timer/{prp_id}")
    def _timer(prp_id: str, svc=Depends(get_consensus_dep)):
        return svc.check_and_expire_timer(None, prp_id)

    test_app.dependency_overrides[get_consensus_dep] = lambda: fake_consensus_service
    try:
        client = TestClient(test_app)
        res = client.post("/test-timer/prp_test_1")
        assert res.status_code == 200
        assert res.json()["status"] == "CONFIRMED"
    finally:
        test_app.dependency_overrides.clear()

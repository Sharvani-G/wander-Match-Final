"""Level 1 zero-dependency tests for Phase 1B Pydantic wire schemas."""

from datetime import date

import pytest
from pydantic import ValidationError

from backend.app.schemas.matching import GuideMatchInput
from backend.app.schemas.proposal import (
    LEGAL_ENTITY_TYPES,
    CheckTimerRequest,
    ProposalCreate,
    ProposalResponse,
    ReconcileRequest,
)
from backend.app.schemas.trip import CreateTripPhase1Input, ItineraryItemInput
from backend.app.schemas.user import LoginInput, RegisterInput
from backend.app.schemas.vote import VoteCreate, VoteResponse


@pytest.mark.parametrize("entity_type", sorted(LEGAL_ENTITY_TYPES))
def test_proposal_create_accepts_all_legal_entity_types(entity_type: str):
    model = ProposalCreate(
        itmId="itm_1",
        title="Legal Entity Test",
        rationale="Testing every legal entity_type from enums.json",
        entityType=entity_type,
    )
    assert model.entity_type == entity_type


def test_proposal_create_rejects_illegal_entity_type():
    with pytest.raises(ValidationError, match="VAL_INVALID_ENTITY_TYPE"):
        ProposalCreate(
            itmId="itm_1",
            title="Illegal Entity",
            rationale="Testing an unsupported entity type",
            entityType="spaceship",
        )


def test_proposal_create_missing_required_fields():
    with pytest.raises(ValidationError):
        ProposalCreate(title="Missing itmId and entityType", rationale="Long enough rationale")


def test_proposal_response_camel_serialization():
    resp = ProposalResponse(
        prp_id="prp_1",
        itm_id="itm_1",
        title="Mid-Morning Walk",
        rationale="Compromise start at 09:30",
        cost_delta="0.00",
        currency="USD",
        closes_at=None,
        status="open",
        current_round=1,
    )
    dumped = resp.model_dump(by_alias=True)
    assert dumped["prpId"] == "prp_1"
    assert dumped["itmId"] == "itm_1"
    assert dumped["costDelta"] == "0.00"
    assert dumped["closesAt"] is None
    assert dumped["currentRound"] == 1


def test_check_timer_and_reconcile_requests():
    timer_req = CheckTimerRequest(prpId="prp_1")
    assert timer_req.prp_id == "prp_1"
    assert timer_req.model_dump(by_alias=True) == {"prpId": "prp_1"}

    for bad_payload in [
        {"prpId": "prp_1", "advance_minutes": 10},
        {"prpId": "prp_1", "advanceMinutes": 10},
        {"prpId": ""},
        {},
    ]:
        with pytest.raises(ValidationError):
            CheckTimerRequest(**bad_payload)

    rec_req = ReconcileRequest(prp_id="prp_2")
    assert rec_req.model_dump(by_alias=True) == {"prpId": "prp_2"}


def test_vote_create_no_vote_requires_non_empty_trimmed_comment():
    valid_no = VoteCreate(prpId="prp_1", value="no", comment="  Prefer afternoon  ")
    assert valid_no.value == "no"
    assert valid_no.comment == "Prefer afternoon"

    trimmed_no = VoteCreate(prpId="prp_1", value="no", comment="  I disagree  ")
    assert trimmed_no.comment == "I disagree"

    for bad_comment in [None, "", "   ", "\t\n"]:
        with pytest.raises(ValidationError, match="VAL_EMPTY_NO_COMMENT"):
            VoteCreate(prpId="prp_1", value="no", comment=bad_comment)


def test_vote_create_yes_allows_missing_or_empty_comment():
    v1 = VoteCreate(prpId="prp_1", value="yes")
    v2 = VoteCreate(prpId="prp_1", value="yes", comment=None)
    assert v1.comment is None
    assert v2.comment is None


def test_vote_create_rejects_abstain_and_missing_fields():
    with pytest.raises(ValidationError):
        VoteCreate(prpId="prp_1", value="abstain", comment="Undecided")
    with pytest.raises(ValidationError):
        VoteCreate(value="yes")


def test_vote_response_optional_comment():
    resp = VoteResponse(
        vot_id="vot_2",
        prp_id="prp_2",
        user_id="usr_bob",
        value="yes",
        cast_at="2026-10-29T11:00:00Z",
    )
    assert resp.model_dump(by_alias=True)["comment"] is None


def test_trip_create_validates_dates_and_party_size():
    valid = CreateTripPhase1Input(
        title="Kyoto",
        destinationCityId="cty_kyoto",
        startDate=date(2026, 11, 1),
        endDate=date(2026, 11, 7),
        partySize=2,
        mode="Mode NA",
    )
    assert valid.partySize == 2

    with pytest.raises(ValidationError):
        CreateTripPhase1Input(
            title="Bad Dates",
            destinationCityId="cty_kyoto",
            startDate=date(2026, 11, 7),
            endDate=date(2026, 11, 1),
            partySize=2,
            mode="Mode NA",
        )

    with pytest.raises(ValidationError):
        CreateTripPhase1Input(
            title="Too Small",
            destinationCityId="cty_kyoto",
            startDate=date(2026, 11, 1),
            endDate=date(2026, 11, 2),
            partySize=1,
            mode="Mode NA",
        )


def test_itinerary_item_and_guide_match_monetary_validation():
    item = ItineraryItemInput(
        dayIndex=1,
        sortOrder=1,
        title="Louvre",
        cost="30",
        currency="USD",
    )
    assert item.cost == "30.00"

    with pytest.raises(ValidationError):
        ItineraryItemInput(dayIndex=1, sortOrder=1, title="Louvre", cost="abc", currency="USD")

    g1 = GuideMatchInput(city="Kyoto")
    assert g1.maxBudget is None
    g2 = GuideMatchInput(city="Kyoto", maxBudget="120.5")
    assert g2.maxBudget == "120.50"
    with pytest.raises(ValidationError):
        GuideMatchInput(city="Kyoto", maxBudget="NaN")


def test_user_schemas_inherit_camel_model():
    reg = RegisterInput(displayName="Panchami", email="p@example.com")
    assert reg.model_dump(by_alias=True)["displayName"] == "Panchami"
    login = LoginInput(email="p@example.com")
    assert login.password is None

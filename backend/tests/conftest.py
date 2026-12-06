"""Pytest configuration and shared Level 1 transport fixtures (zero DB, zero LLM, zero worker)."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

# Ensure repository root is importable for `from backend.app...` imports
REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.tests.fakes import (
    FakeConsensusService,
    FakePhotoService,
    FakeTripService,
    FakeVotingService,
)


@pytest.fixture
def mock_user() -> SimpleNamespace:
    """Trusted mock caller with attribute access matching User ORM model (docs/PANCHAMI.md §10.4)."""
    return SimpleNamespace(
        user_id="usr_test_panchami",
        clerk_user_id="user_clerk_panchami",
        email="panchami@example.com",
        display_name="Panchami",
        status="active",
    )


@pytest.fixture
def fake_consensus_service() -> FakeConsensusService:
    return FakeConsensusService()


@pytest.fixture
def fake_trip_service() -> FakeTripService:
    return FakeTripService()


@pytest.fixture
def fake_photo_service() -> FakePhotoService:
    return FakePhotoService()


@pytest.fixture
def fake_voting_service() -> FakeVotingService:
    return FakeVotingService()

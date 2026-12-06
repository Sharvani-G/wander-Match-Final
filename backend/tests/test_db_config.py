"""
Sharvani Phase 1 Test Database Configuration & Isolated Fixture.
Provides in-memory SQLite engine with PRAGMA foreign_keys=ON.
Completely isolated from development, test, or production DATABASE_URL.
"""
import os
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker, Session
from backend.app.models.base import Base
from backend.app.models.provided import User, Trip, TripMember, Itinerary, ItineraryItem, Proposal, Vote
from backend.app.models.additive import (
    JoinRequest, SlotConsensus, Branch, BranchMember, RevisionHistory,
    TripChatMessage, FaceProfile, Photo, PhotoPerson, TripInviteCode
)

# Explicit target guard: Never allow production or development URLs in test engine
TEST_DB_URL = "sqlite:///:memory:"

def get_test_engine():
    """Creates a new in-memory SQLite engine with foreign key enforcement."""
    engine = create_engine(
        TEST_DB_URL,
        connect_args={"check_same_thread": False},
        echo=False
    )

    @event.listens_for(engine, "connect")
    def set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    return engine

def get_test_session_factory(engine=None):
    """Returns a sessionmaker bound to the isolated in-memory engine."""
    eng = engine or get_test_engine()
    return sessionmaker(autocommit=False, autoflush=False, bind=eng)


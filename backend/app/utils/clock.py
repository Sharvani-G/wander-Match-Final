"""
Authoritative Clock Abstraction for WanderMatch.
Provides injectable time sources for deterministic testing of consensus deadlines,
lease TTLs, and time-dependent scorers without test-only client advance flags.
"""
from abc import ABC, abstractmethod
from datetime import datetime, timezone, timedelta
from typing import Optional


class IClock(ABC):
    """Abstract interface for server time provider."""

    @abstractmethod
    def now(self) -> datetime:
        """Returns the current timezone-aware UTC datetime."""
        pass


class SystemClock(IClock):
    """Authoritative real-time production clock returning current UTC time."""

    def now(self) -> datetime:
        return datetime.now(timezone.utc)


class FrozenClock(IClock):
    """
    Deterministic controllable clock for unit and concurrency tests.
    Initialized with a fixed UTC datetime, with methods to advance time manually.
    """

    def __init__(self, initial_time: Optional[datetime] = None):
        if initial_time is None:
            self._current_time = datetime(2026, 11, 1, 12, 0, 0, tzinfo=timezone.utc)
        elif initial_time.tzinfo is None:
            self._current_time = initial_time.replace(tzinfo=timezone.utc)
        else:
            self._current_time = initial_time.astimezone(timezone.utc)

    def now(self) -> datetime:
        return self._current_time

    def advance(self, delta: timedelta) -> datetime:
        """Advances current clock time by delta and returns the new time."""
        self._current_time += delta
        return self._current_time

    def advance_seconds(self, seconds: float) -> datetime:
        """Advances current clock time by seconds."""
        return self.advance(timedelta(seconds=seconds))

    def advance_minutes(self, minutes: float) -> datetime:
        """Advances current clock time by minutes."""
        return self.advance(timedelta(minutes=minutes))

    def set_time(self, new_time: datetime) -> None:
        """Sets clock to an exact datetime."""
        if new_time.tzinfo is None:
            self._current_time = new_time.replace(tzinfo=timezone.utc)
        else:
            self._current_time = new_time.astimezone(timezone.utc)


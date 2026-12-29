"""Cancellation token and deadline helpers for background diff jobs."""

import threading
import time
from typing import Callable, Optional


class CancelledError(Exception):
    """Raised when a diff computation is cancelled by a newer generation."""


class TimeoutExceeded(Exception):
    """Raised when a diff computation exceeds its allocated time deadline."""


class CancelToken:
    """Thread-safe cancellation and monotonic deadline token."""

    def __init__(
        self,
        generation: int = 0,
        deadline: Optional[float] = None,
        event: Optional[threading.Event] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.generation = generation
        self.deadline = deadline
        self.event = event if event is not None else threading.Event()
        self._clock = clock

    @classmethod
    def with_budget(
        cls,
        generation: int,
        budget_ms: int,
        event: Optional[threading.Event] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> "CancelToken":
        """Create a token with a millisecond budget (0 disables timeout)."""
        deadline = None if budget_ms <= 0 else clock() + (budget_ms / 1000.0)
        return cls(generation=generation, deadline=deadline, event=event, clock=clock)

    def now(self) -> float:
        """Return the current timestamp from the token's monotonic clock."""
        return self._clock()

    def cancel(self) -> None:
        """Signal cooperative cancellation."""
        self.event.set()

    def is_cancelled(self) -> bool:
        """Return True if cancellation was requested."""
        return self.event.is_set()

    def is_timed_out(self) -> bool:
        """Return True if the deadline has expired."""
        return self.deadline is not None and self._clock() >= self.deadline

    def check(self) -> None:
        """Raise CancelledError or TimeoutExceeded if work must stop."""
        if self.event.is_set():
            raise CancelledError(f"Diff generation {self.generation} cancelled")
        if self.deadline is not None and self._clock() >= self.deadline:
            raise TimeoutExceeded(f"Diff generation {self.generation} timed out")

    def remaining_ms(self) -> Optional[float]:
        """Return remaining budget in milliseconds, or None if unbounded."""
        if self.deadline is None:
            return None
        return max(0.0, (self.deadline - self._clock()) * 1000.0)

    def sub_deadline(self, fraction: float) -> Optional[float]:
        """Compute an intermediate deadline covering a fraction of remaining time."""
        if self.deadline is None:
            return None
        now = self._clock()
        rem = max(0.0, self.deadline - now)
        return now + rem * max(0.0, min(1.0, fraction))

    def with_deadline(self, deadline: Optional[float]) -> "CancelToken":
        """Return a derived token sharing generation, event, and clock with a new deadline."""
        if deadline is None:
            effective = self.deadline
        elif self.deadline is None:
            effective = deadline
        else:
            effective = min(self.deadline, deadline)
        return CancelToken(
            generation=self.generation,
            deadline=effective,
            event=self.event,
            clock=self._clock,
        )

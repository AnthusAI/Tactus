"""An inbox that moves a manual clock instead of sleeping, for deterministic schedule tests."""

import threading
from typing import Any, Callable, Optional

from tactus.reactive.event_inbox import MemoryInbox

LOOP_SETTLE_TIMEOUT_SECONDS = 10.0


class SimulatedTimeInbox(MemoryInbox):
    """Time only moves when the test grants it, and never faster than the schedule asks.

    The loop's `next(timeout)` jumps the clock to the earlier of its deadline and the granted
    ceiling, so a day of simulated time passes in microseconds with no real waiting.
    """

    def __init__(
        self, move_clock_to: Callable[[float], None], read_clock: Callable[[], float], **options
    ):
        super().__init__(clock=read_clock, **options)
        self._move_clock_to = move_clock_to
        self._read_clock = read_clock
        self._granted_ceiling_epoch_seconds = read_clock()
        self._waiting_at_ceiling = threading.Event()
        self._wait_generation = 0

    def grant_simulated_seconds(self, seconds: float) -> None:
        with self._condition:
            self._granted_ceiling_epoch_seconds += seconds
            self._waiting_at_ceiling.clear()
            self._wait_generation += 1
            self._condition.notify_all()

    def put(self, event: dict[str, Any]) -> bool:
        with self._condition:
            self._waiting_at_ceiling.clear()
            return super().put(event)

    def wait_until_loop_is_idle(self) -> bool:
        """True once the loop has used all granted time and is blocked waiting for more."""
        return self._waiting_at_ceiling.wait(timeout=LOOP_SETTLE_TIMEOUT_SECONDS)

    def next(self, timeout_seconds: Optional[float]) -> Optional[dict[str, Any]]:
        with self._condition:
            while True:
                if self._pending_events and not self._closed:
                    self._waiting_at_ceiling.clear()
                    return self._take_pending_event()
                if self._closed:
                    return None
                now = self._read_clock()
                deadline = None if timeout_seconds is None else now + timeout_seconds
                if deadline is not None and deadline <= self._granted_ceiling_epoch_seconds:
                    self._move_clock_to(deadline)
                    return None
                if now < self._granted_ceiling_epoch_seconds:
                    self._move_clock_to(self._granted_ceiling_epoch_seconds)
                self._waiting_at_ceiling.set()
                self._condition.wait()

    def _take_pending_event(self) -> dict[str, Any]:
        sequence, event = self._pending_events.popleft()
        self._in_flight_events[id(event)] = (sequence, event)
        return event

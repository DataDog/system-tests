"""Pacing of the polling loops that wait for the test agent and the test clients."""

from collections.abc import Iterator
import time

POLL_INTERVAL_SECONDS = 0.5


def poll_attempts(wait_loops: int) -> Iterator[None]:
    """Yield once per poll of a wait that lasts `wait_loops` poll intervals.

    The first poll happens immediately and each later poll follows a sleep of
    POLL_INTERVAL_SECONDS, so the caller polls `wait_loops + 1` times and the
    last poll happens when the wait budget ends.
    """
    for attempt in range(wait_loops + 1):
        if attempt:
            time.sleep(POLL_INTERVAL_SECONDS)
        yield

import contextlib
from types import SimpleNamespace

from tests.test_the_test.utils import FakeClock, install_fake_clock
from utils import pytest, scenarios
from utils.onboarding import wait_for_tcp_port

_TIMEOUT_SECONDS = 5.0


def _port_opening_at(monkeypatch: pytest.MonkeyPatch, clock: FakeClock, open_at_seconds: float) -> list[float]:
    """Refuse connections until the fake clock reaches `open_at_seconds`, and return the connection attempt times."""
    attempt_times: list[float] = []

    def create_connection(_address: tuple[str, int], timeout: float) -> contextlib.nullcontext[None]:  # noqa: ARG001
        attempt_times.append(clock.now)
        if clock.now < open_at_seconds:
            raise ConnectionRefusedError
        return contextlib.nullcontext()

    monkeypatch.setattr(wait_for_tcp_port, "socket", SimpleNamespace(create_connection=create_connection))
    return attempt_times


@scenarios.test_the_test
def test_wait_for_port_returns_true_when_the_port_opens_during_the_last_retry_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = install_fake_clock(monkeypatch, wait_for_tcp_port)
    attempt_times = _port_opening_at(monkeypatch, clock, open_at_seconds=_TIMEOUT_SECONDS - 0.25)

    assert wait_for_tcp_port.wait_for_port(8126, timeout=_TIMEOUT_SECONDS) is True
    assert attempt_times[-1] == _TIMEOUT_SECONDS


@scenarios.test_the_test
def test_wait_for_port_returns_false_after_an_attempt_at_the_timeout_when_the_port_stays_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = install_fake_clock(monkeypatch, wait_for_tcp_port)
    attempt_times = _port_opening_at(monkeypatch, clock, open_at_seconds=float("inf"))

    assert wait_for_tcp_port.wait_for_port(8126, timeout=_TIMEOUT_SECONDS) is False
    assert attempt_times[-1] == _TIMEOUT_SECONDS

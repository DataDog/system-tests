from unittest.mock import MagicMock

from tests.test_the_test.utils import FakeClock, install_fake_clock
from utils import pytest, scenarios
from utils.docker_fixtures import _polling
from utils.docker_fixtures._test_clients import _core as test_clients_core

_STARTUP_TIMEOUT_SECONDS = 1


class _ClientApiWithServerReadyAt(test_clients_core.TestClientApi):
    """TestClientApi whose HTTP server starts answering when the fake clock reaches `ready_at_seconds`.

    The container always reports the running status.
    """

    def __init__(self, clock: FakeClock, ready_at_seconds: float) -> None:
        self.clock = clock
        self.ready_at_seconds = ready_at_seconds
        super().__init__("http://localhost:1", _STARTUP_TIMEOUT_SECONDS, MagicMock(status="running"))

    def _is_alive(self) -> bool:
        return self.clock.now >= self.ready_at_seconds


@scenarios.test_the_test
def test_client_api_startup_accepts_a_server_that_becomes_ready_during_the_last_poll_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = install_fake_clock(monkeypatch, _polling)

    _ClientApiWithServerReadyAt(clock, ready_at_seconds=_STARTUP_TIMEOUT_SECONDS - _polling.POLL_INTERVAL_SECONDS / 2)

    assert clock.now == _STARTUP_TIMEOUT_SECONDS


@scenarios.test_the_test
def test_client_api_startup_fails_when_the_server_becomes_ready_after_the_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = install_fake_clock(monkeypatch, _polling)

    with pytest.raises(pytest.fail.Exception, match="Timeout of 1 seconds exceeded"):
        _ClientApiWithServerReadyAt(
            clock, ready_at_seconds=_STARTUP_TIMEOUT_SECONDS + _polling.POLL_INTERVAL_SECONDS / 2
        )
    assert clock.now == _STARTUP_TIMEOUT_SECONDS

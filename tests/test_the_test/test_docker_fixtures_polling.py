from tests.test_the_test.utils import install_fake_clock
from utils import pytest, scenarios
from utils.docker_fixtures import _polling, poll_attempts


@scenarios.test_the_test
def test_poll_attempts_polls_at_the_start_after_each_interval_and_stops_at_the_end_of_the_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = install_fake_clock(monkeypatch, _polling)

    poll_times = [clock.now for _ in poll_attempts(2)]

    assert poll_times == [0.0, 0.5, 1.0]
    assert clock.now == 1.0

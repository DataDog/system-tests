"""Test turning the profiler on and off through the APM_PROFILING Remote Config product.

The profiling-remote-config service delivers one of a few preset configurations to the scope (service, env, tags) a
user enables or disables profiling for. These tests deliver the same configurations through the test agent, and check
that the tracer acknowledges them and that its profile uploads start and stop accordingly.
"""

import time
import urllib.parse
from typing import Any

from utils import context, features, pytest, remote_config, scenarios
from .conftest import APMLibrary, TestAgentAPI

TEST_SERVICE = "test_service"
TEST_ENV = "test_env"

PROFILE_PATH = "/profiling/v1/input"

# Requested upload period. Ruby uploads at most once a minute, whatever is requested.
UPLOAD_PERIOD_SECONDS = 10
MIN_UPLOAD_PERIOD_SECONDS = {"ruby": 60}

# The configurations profiling-remote-config delivers for the default and disabled presets.
ENABLED_CONFIG_ID = "preset-default"
ENABLED_PROFILERS = {"cpuTime": True, "wallTime": True, "heapObjects": True, "heapSize": True, "allocations": True}
DISABLED_CONFIG_ID = "preset-disabled"
DISABLED_PROFILERS = {
    "cpuTime": False,
    "wallTime": False,
    "heapObjects": False,
    "heapSize": False,
    "allocations": False,
    "locks": False,
    "exceptions": False,
}


@pytest.fixture
def library_env() -> dict[str, str]:
    env = {
        "DD_SERVICE": TEST_SERVICE,
        "DD_ENV": TEST_ENV,
        "DD_REMOTE_CONFIG_POLL_INTERVAL_SECONDS": "0.2",
        "DD_PROFILING_UPLOAD_PERIOD": str(UPLOAD_PERIOD_SECONDS),
        # Python's name for the upload period
        "DD_PROFILING_UPLOAD_INTERVAL": str(UPLOAD_PERIOD_SECONDS),
        # Python 4.17 only applies APM_PROFILING with this set; later versions do by default.
        "_DD_PROFILING_REMOTE_CONFIG_EXPERIMENT": "1",
    }
    # Java applies APM_PROFILING only to a profiler armed for it. Elsewhere, profiling stays off locally, so only
    # Remote Config can turn it on.
    if context.library.name == "java":
        env["DD_PROFILING_ENABLED"] = "armed"
        # Java also delays the profiler's start, by this much plus up to an upload period.
        env["DD_PROFILING_START_DELAY"] = "0"
    return env


def _upload_period() -> int:
    return max(UPLOAD_PERIOD_SECONDS, MIN_UPLOAD_PERIOD_SECONDS.get(context.library.name, 0))


def _first_upload_timeout() -> int:
    # The first upload follows an upload period after the profiler starts, which Java delays by up to another one.
    return _upload_period() * 3


def _set_profiling_config(test_agent: TestAgentAPI, config_id: str, profilers: dict[str, bool]) -> None:
    """Delivers a profiling configuration targeting the test service and env, in place of any previous one."""
    payload: dict[str, Any] = {
        "profilers": profilers,
        "settings": {},
        "targets": [{"service": TEST_SERVICE, "env": TEST_ENV}],
    }
    test_agent.set_remote_config(path=f"datadog/2/APM_PROFILING/{config_id}/config", payload=payload)


def _profile_count(test_agent: TestAgentAPI) -> int:
    return sum(1 for r in test_agent.requests() if urllib.parse.urlsplit(r["url"]).path == PROFILE_PATH)


def _wait_for_profiles(test_agent: TestAgentAPI, count: int, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while _profile_count(test_agent) < count:
        assert time.monotonic() < deadline, f"Expected {count} profile uploads within {timeout} s"
        time.sleep(1)


def _enable(test_agent: TestAgentAPI) -> None:
    _set_profiling_config(test_agent, ENABLED_CONFIG_ID, ENABLED_PROFILERS)
    test_agent.wait_for_rc_apply_state(
        "APM_PROFILING", state=remote_config.ApplyState.ACKNOWLEDGED, config_id=ENABLED_CONFIG_ID
    )


@scenarios.parametric
@features.profiling
class Test_ProfilingRemoteConfig:
    """The profiler starts and stops as APM_PROFILING configurations request."""

    def test_enable(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        """A profiler that is off locally starts uploading profiles once a configuration enables it."""
        assert test_library.is_alive(), "library container is not alive"
        assert _profile_count(test_agent) == 0, "profiling must be off before Remote Config enables it"

        _enable(test_agent)

        _wait_for_profiles(test_agent, 1, timeout=_first_upload_timeout())

    def test_disable(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        """A profiler that Remote Config enabled stops uploading profiles once a configuration disables it."""
        assert test_library.is_alive(), "library container is not alive"
        _enable(test_agent)
        _wait_for_profiles(test_agent, 1, timeout=_first_upload_timeout())

        _set_profiling_config(test_agent, DISABLED_CONFIG_ID, DISABLED_PROFILERS)
        test_agent.wait_for_rc_apply_state(
            "APM_PROFILING", state=remote_config.ApplyState.ACKNOWLEDGED, config_id=DISABLED_CONFIG_ID
        )

        # A stopping profiler may still upload a final profile. After that, a profiler that kept running would
        # upload again within an upload period.
        time.sleep(10)
        count = _profile_count(test_agent)
        time.sleep(_upload_period() * 1.5)
        assert _profile_count(test_agent) == count, "the profiler kept uploading profiles after it was disabled"

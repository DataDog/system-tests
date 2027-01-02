import base64
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock

import requests

from tests.parametric.conftest import APMLibrary, assert_nodejs_telemetry_config, restart_and_get_runtime_id
from tests.parametric.otel_env_vars.conftest import _observe_default_protocol
from tests.test_the_test.utils import FakeClock, install_fake_clock
from utils import pytest, scenarios
from utils.dd_constants import Capabilities, RemoteConfigApplyState
from utils.docker_fixtures import TestAgentAPI, _polling
from utils.docker_fixtures._test_agent import AgentRequest


def _configuration_event(
    *, runtime_id: str, tracer_time: int, configurations: list[dict[str, object]]
) -> dict[str, object]:
    return {
        "request_type": "app-started",
        "runtime_id": runtime_id,
        "tracer_time": tracer_time,
        "payload": {"configuration": configurations},
    }


def _config(name: str, value: str, *, seq_id: int | None = None) -> dict[str, object]:
    config: dict[str, object] = {"name": name, "value": value}
    if seq_id is not None:
        config["seq_id"] = seq_id
    return config


def _test_agent(monkeypatch: pytest.MonkeyPatch, responses: list[list[dict[str, object]]]) -> TestAgentAPI:
    test_agent = object.__new__(TestAgentAPI)

    def telemetry(*, clear: bool = False) -> list[dict[str, object]]:
        assert clear is False
        return responses.pop(0) if len(responses) > 1 else responses[0]

    monkeypatch.setattr(test_agent, "telemetry", telemetry)
    monkeypatch.setattr("utils.docker_fixtures._test_agent.time.sleep", lambda _seconds: None)
    return test_agent


@scenarios.test_the_test
def test_wait_for_telemetry_runtime_id_uses_app_started_wait_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    stale_event = _configuration_event(runtime_id="before-restart", tracer_time=1, configurations=[])
    current_event = _configuration_event(runtime_id="after-restart", tracer_time=2, configurations=[])
    responses = [[stale_event] for _ in range(201)] + [[stale_event, current_event]]
    test_agent = _test_agent(monkeypatch, responses)

    assert test_agent.wait_for_telemetry_runtime_id(exclude="before-restart") == "after-restart"


@scenarios.test_the_test
def test_restart_and_get_runtime_id_waits_for_new_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str | None]] = []
    test_agent = object.__new__(TestAgentAPI)
    test_library = object.__new__(APMLibrary)
    test_library.lang = "nodejs"

    def wait_for_runtime_id(*, exclude: str | None = None) -> str:
        calls.append(("wait", exclude))
        return "before-restart" if exclude is None else "after-restart"

    def restart() -> None:
        calls.append(("restart", None))

    monkeypatch.setattr(test_agent, "wait_for_telemetry_runtime_id", wait_for_runtime_id)
    monkeypatch.setattr(test_library, "container_restart", restart)

    assert restart_and_get_runtime_id(test_agent, test_library) == "after-restart"
    assert calls == [("wait", None), ("restart", None), ("wait", "before-restart")]


@scenarios.test_the_test
def test_nodejs_telemetry_assertion_uses_requested_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    stale_event = _configuration_event(
        runtime_id="before-restart",
        tracer_time=1,
        configurations=[_config("DD_TRACE_PROPAGATION_STYLE", "datadog,tracecontext,baggage")],
    )
    current_event = _configuration_event(
        runtime_id="after-restart",
        tracer_time=2,
        configurations=[_config("DD_TRACE_PROPAGATION_STYLE", "tracecontext")],
    )
    test_agent = _test_agent(monkeypatch, [[stale_event, current_event]])

    assert_nodejs_telemetry_config(
        test_agent,
        {"dd_trace_propagation_style": "tracecontext"},
        runtime_id="after-restart",
    )


@scenarios.test_the_test
@pytest.mark.parametrize(
    ("events", "expected"),
    [
        (
            [
                _configuration_event(
                    runtime_id="before-restart",
                    tracer_time=1,
                    configurations=[_config("DD_TRACE_PROPAGATION_STYLE", "tracecontext")],
                ),
                _configuration_event(
                    runtime_id="after-restart",
                    tracer_time=2,
                    configurations=[_config("DD_TRACE_PROPAGATION_STYLE", "datadog")],
                ),
            ],
            {"dd_trace_propagation_style": "tracecontext"},
        ),
        (
            [
                _configuration_event(
                    runtime_id="after-restart",
                    tracer_time=2,
                    configurations=[
                        _config("DD_SERVICE", "expected"),
                        _config("DD_SERVICE", "wrong", seq_id=1),
                    ],
                )
            ],
            {"dd_service": "expected"},
        ),
    ],
    ids=["stale-match", "superseded-sequence"],
)
def test_nodejs_telemetry_assertion_rejects_invalid_runtime_snapshot(
    monkeypatch: pytest.MonkeyPatch,
    events: list[dict[str, object]],
    expected: dict[str, object],
) -> None:
    test_agent = _test_agent(monkeypatch, [events])

    with pytest.raises(AssertionError):
        assert_nodejs_telemetry_config(test_agent, expected, runtime_id="after-restart")


@pytest.fixture
def otlp_test_agent(request: pytest.FixtureRequest, tmp_path: Path) -> TestAgentAPI:
    return TestAgentAPI("test-agent", 8126, str(tmp_path), 8126, 4318, request, "test-network")


def _request_history(*entries: AgentRequest) -> requests.Response:
    response = requests.Response()
    response.status_code = 200
    response.raw = BytesIO(json.dumps(entries).encode("utf-8"))
    return response


@scenarios.test_the_test
@pytest.mark.parametrize("path", ["/v1/traces", "/v1/metrics", "/v1/logs"])
def test_wait_for_otlp_requests_until_path_arrives(
    otlp_test_agent: TestAgentAPI, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    other: AgentRequest = {
        "method": "POST",
        "url": f"http://localhost:8126/v0.7/config?forward={path}",
        "headers": {},
        "body": "",
    }
    expected: AgentRequest = {
        "method": "POST",
        "url": f"http://localhost:4318{path}?probe=1",
        "headers": {"content-type": "application/x-protobuf"},
        "body": "dGVzdA==",
    }
    get = Mock(side_effect=[_request_history(other), _request_history(other, expected)])
    monkeypatch.setattr(requests.Session, "get", get)
    monkeypatch.setattr("utils.docker_fixtures._test_agent.time", SimpleNamespace(monotonic=lambda: 0, sleep=Mock()))

    assert otlp_test_agent.wait_for_otlp_requests(path) == [expected]
    assert get.call_count == 2
    get.assert_called_with("http://localhost:4318/test/session/requests")


@scenarios.test_the_test
@pytest.mark.parametrize(("timeout", "clock", "reads"), [(0, [0, 0], 1), (5, [0, 0, 5], 2)])
def test_wait_for_otlp_requests_returns_empty_at_deadline(
    otlp_test_agent: TestAgentAPI,
    monkeypatch: pytest.MonkeyPatch,
    timeout: float,
    clock: list[float],
    reads: int,
) -> None:
    other: AgentRequest = {"method": "POST", "url": "http://localhost:8126/v1.0/traces", "headers": {}, "body": ""}
    get = Mock(return_value=_request_history(other))
    monkeypatch.setattr(requests.Session, "get", get)
    now = iter(clock)
    sleep = Mock()
    monkeypatch.setattr(
        "utils.docker_fixtures._test_agent.time", SimpleNamespace(monotonic=lambda: next(now), sleep=sleep)
    )

    assert otlp_test_agent.wait_for_otlp_requests("/v1/traces", timeout=timeout) == []
    assert get.call_count == reads
    assert sleep.call_count == reads - 1


@scenarios.test_the_test
def test_wait_for_otlp_requests_propagates_agent_errors(
    otlp_test_agent: TestAgentAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    response = requests.Response()
    response.status_code = 503
    monkeypatch.setattr(requests.Session, "get", Mock(return_value=response))

    with pytest.raises(requests.HTTPError, match="503"):
        otlp_test_agent.wait_for_otlp_requests("/v1/traces")


@scenarios.test_the_test
@pytest.mark.parametrize(
    ("signal", "flush_method"),
    [
        ("logs", "otel_logs_flush"),
        ("traces", "dd_flush"),
        ("metrics", "otel_metrics_force_flush"),
    ],
)
def test_observe_default_protocol_flushes_and_waits_before_teardown(
    monkeypatch: pytest.MonkeyPatch, signal: str, flush_method: str
) -> None:
    events: list[str] = []
    library = MagicMock(spec=APMLibrary)
    setattr(library, flush_method, Mock(side_effect=lambda *_args, **_kwargs: events.append("flush")))

    @contextmanager
    def factory(env: dict[str, str | None]) -> Generator[APMLibrary, None, None]:
        events.append(f"enter:{env['OTEL_EXPORTER_OTLP_ENDPOINT']}")
        try:
            yield library
        finally:
            events.append("exit")

    test_agent = object.__new__(TestAgentAPI)
    test_agent.container_name = "test-agent"

    def wait_for_otlp_requests(path: str) -> list[AgentRequest]:
        events.append(f"wait:{path}")
        return [
            {
                "method": "POST",
                "url": f"http://test-agent:4318{path}",
                "headers": {"Content-Type": "application/x-protobuf"},
                "body": "",
            }
        ]

    monkeypatch.setattr(test_agent, "wait_for_otlp_requests", wait_for_otlp_requests)

    assert _observe_default_protocol(signal, test_agent, 4318, 4317, factory) == "http/protobuf"
    assert events[0] == "enter:http://test-agent:4318"
    assert events[-2:] == [f"wait:/v1/{signal}", "exit"]
    assert "flush" in events[1:-2]


@scenarios.test_the_test
def test_observe_default_protocol_grpc_fallback_waits_before_teardown(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []
    library = MagicMock(spec=APMLibrary)
    library.otel_logs_flush = Mock(side_effect=lambda: events.append("flush"))

    @contextmanager
    def factory(env: dict[str, str | None]) -> Generator[APMLibrary, None, None]:
        events.append(f"enter:{env['OTEL_EXPORTER_OTLP_ENDPOINT']}")
        try:
            yield library
        finally:
            events.append("exit")

    test_agent = object.__new__(TestAgentAPI)
    test_agent.container_name = "test-agent"
    responses: list[list[AgentRequest]] = [
        [],
        [
            {
                "method": "POST",
                "url": "http://test-agent:4318/v1/logs",
                "headers": {"Content-Type": "application/x-protobuf"},
                "body": "",
            }
        ],
    ]

    def wait_for_otlp_requests(path: str) -> list[AgentRequest]:
        events.append(f"wait:{path}")
        return responses.pop(0)

    monkeypatch.setattr(test_agent, "wait_for_otlp_requests", wait_for_otlp_requests)

    assert _observe_default_protocol("logs", test_agent, 4318, 4317, factory) == "grpc"
    assert events == [
        "enter:http://test-agent:4318",
        "flush",
        "wait:/v1/logs",
        "exit",
        "enter:http://test-agent:4317",
        "flush",
        "wait:/v1/logs",
        "exit",
    ]


_TELEMETRY_EVENT = {"request_type": "app-started", "application": {}}
_METRIC_SERIES = {"metric": "test.metric", "tags": []}
_METRICS_EVENT = {"request_type": "generate-metrics", "application": {}, "payload": {"series": [_METRIC_SERIES]}}
_CONFIG_STATE = {"product": "APM_TRACING", "apply_state": RemoteConfigApplyState.ACKNOWLEDGED.value, "id": "test-id"}
_RC_REQUEST_WITH_CONFIG_STATE = {"body": {"client": {"state": {"config_states": [_CONFIG_STATE]}}}}
_RC_REQUEST_WITH_CAPABILITIES = {
    "body": {"client": {"capabilities": base64.b64encode(bytes([1 << Capabilities.ASM_ACTIVATION])).decode()}}
}
_TRACER_FLARE = {"case_id": "test-case"}


@dataclass(frozen=True)
class _WaitHelperCase:
    """A TestAgentAPI wait helper, the request reader it polls, the data it waits for, and its result."""

    call: Callable[[TestAgentAPI], object]
    polled_method: str
    response: list[dict[str, Any]]
    expected: object
    budget_seconds: float


_RAISING_WAIT_HELPERS = {
    "wait_for_telemetry_event": _WaitHelperCase(
        call=lambda agent: agent.wait_for_telemetry_event("app-started"),
        polled_method="telemetry",
        response=[_TELEMETRY_EVENT],
        expected=_TELEMETRY_EVENT,
        budget_seconds=2.0,
    ),
    "wait_for_rc_apply_state": _WaitHelperCase(
        call=lambda agent: agent.wait_for_rc_apply_state("APM_TRACING", RemoteConfigApplyState.ACKNOWLEDGED),
        polled_method="rc_requests",
        response=[_RC_REQUEST_WITH_CONFIG_STATE],
        expected=_CONFIG_STATE,
        budget_seconds=1.0,
    ),
    "wait_for_rc_capabilities": _WaitHelperCase(
        call=lambda agent: agent.wait_for_rc_capabilities(),
        polled_method="rc_requests",
        response=[_RC_REQUEST_WITH_CAPABILITIES],
        expected={Capabilities.ASM_ACTIVATION},
        budget_seconds=1.0,
    ),
    "wait_for_tracer_flare": _WaitHelperCase(
        call=lambda agent: agent.wait_for_tracer_flare(),
        polled_method="get_tracer_flares",
        response=[_TRACER_FLARE],
        expected=_TRACER_FLARE,
        budget_seconds=1.0,
    ),
}

_WAIT_HELPERS = {
    **_RAISING_WAIT_HELPERS,
    "wait_for_telemetry_metrics": _WaitHelperCase(
        call=lambda agent: agent.wait_for_telemetry_metrics("test.metric"),
        polled_method="telemetry",
        response=[_METRICS_EVENT],
        expected=[_METRIC_SERIES],
        budget_seconds=1.0,
    ),
}


def _test_agent_receiving_data_at(
    monkeypatch: pytest.MonkeyPatch, case: _WaitHelperCase, arrival_seconds: float
) -> tuple[TestAgentAPI, FakeClock]:
    """Build a TestAgentAPI whose polled request reader returns the case's data from `arrival_seconds` on."""
    clock = install_fake_clock(monkeypatch, _polling)
    test_agent = object.__new__(TestAgentAPI)

    def read_requests(**_kwargs: object) -> list[dict[str, Any]]:
        return case.response if clock.now >= arrival_seconds else []

    monkeypatch.setattr(test_agent, case.polled_method, read_requests)
    return test_agent, clock


@scenarios.test_the_test
@pytest.mark.parametrize("helper_name", list(_WAIT_HELPERS))
def test_wait_helper_returns_data_that_arrives_during_the_last_poll_interval_of_its_default_budget(
    monkeypatch: pytest.MonkeyPatch, helper_name: str
) -> None:
    case = _WAIT_HELPERS[helper_name]
    arrival_seconds = case.budget_seconds - _polling.POLL_INTERVAL_SECONDS / 2
    test_agent, clock = _test_agent_receiving_data_at(monkeypatch, case, arrival_seconds)

    assert case.call(test_agent) == case.expected
    assert clock.now == case.budget_seconds


@scenarios.test_the_test
@pytest.mark.parametrize("helper_name", list(_RAISING_WAIT_HELPERS))
def test_wait_helper_raises_when_data_arrives_after_its_default_budget(
    monkeypatch: pytest.MonkeyPatch, helper_name: str
) -> None:
    case = _RAISING_WAIT_HELPERS[helper_name]
    arrival_seconds = case.budget_seconds + _polling.POLL_INTERVAL_SECONDS / 2
    test_agent, clock = _test_agent_receiving_data_at(monkeypatch, case, arrival_seconds)

    with pytest.raises(AssertionError):
        case.call(test_agent)
    assert clock.now == case.budget_seconds

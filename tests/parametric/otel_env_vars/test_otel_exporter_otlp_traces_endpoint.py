import time

from tests.parametric.conftest import APMLibrary
from tests.parametric.otel_env_vars.utils import emit_datadog_span, emit_otel_span
from utils import features, pytest, scenarios
from utils.docker_fixtures import TestAgentAPI


VARIABLE_NAME = "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"
DEFAULT_PATH = "/v1/traces"
SPAN_NAME = "otel-exporter-otlp-traces-endpoint"

TRACES_ENVIRONMENT = {
    "DD_TRACE_AGENT_PROTOCOL_VERSION": None,
    "DD_TRACE_DEBUG": "false",
    "DD_TRACE_ENABLED": None,
    "OTEL_EXPORTER_OTLP_ENDPOINT": None,
    "OTEL_EXPORTER_OTLP_TRACES_PROTOCOL": "http/protobuf",
    "OTEL_TRACES_EXPORTER": "otlp",
}


@pytest.fixture(autouse=True)
def _configure_endpoint(
    library_env: dict[str, str | None],
    endpoint_value: str,
    test_agent: TestAgentAPI,
    test_agent_otlp_http_port: int,
) -> None:
    library_env.update(TRACES_ENVIRONMENT)

    if endpoint_value == "routed":
        library_env[VARIABLE_NAME] = f"http://{test_agent.container_name}:{test_agent_otlp_http_port}{DEFAULT_PATH}"
    elif endpoint_value == "unset":
        library_env["OTEL_EXPORTER_OTLP_ENDPOINT"] = f"http://{test_agent.container_name}:{test_agent_otlp_http_port}"
        library_env[VARIABLE_NAME] = None
    elif endpoint_value == "empty":
        library_env["OTEL_EXPORTER_OTLP_ENDPOINT"] = f"http://{test_agent.container_name}:{test_agent_otlp_http_port}"
        library_env[VARIABLE_NAME] = ""
    else:
        raise ValueError(f"Unexpected endpoint value: {endpoint_value}")


@scenarios.parametric
@features.otel_exporter_otlp_traces_endpoint
class Test_OTEL_EXPORTER_OTLP_TRACES_ENDPOINT:
    emit_span = staticmethod(emit_datadog_span)

    @pytest.mark.parametrize(
        ("endpoint_value", "expected_path"), [pytest.param("routed", DEFAULT_PATH, id="routed-signal-url")]
    )
    @pytest.mark.parametrize("test_agent_otlp_http_port", [4320])
    def test_endpoint_is_used_as_is(
        self,
        endpoint_value: str,  # noqa: ARG002
        expected_path: str,
        test_agent: TestAgentAPI,
        test_agent_otlp_http_port: int,  # noqa: ARG002
        test_library: APMLibrary,
    ) -> None:
        with test_library as library:
            self.emit_span(library, SPAN_NAME)

        requests = test_agent.otlp_requests()
        assert any(request["url"].endswith(expected_path) for request in requests), requests

    @pytest.mark.parametrize(("endpoint_value", "expected_path"), [pytest.param("unset", DEFAULT_PATH, id="unset")])
    def test_unset_falls_back_to_global_endpoint(
        self,
        endpoint_value: str,  # noqa: ARG002
        expected_path: str,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
    ) -> None:
        with test_library as library:
            self.emit_span(library, SPAN_NAME)

        requests = test_agent.otlp_requests()
        assert any(request["url"].endswith(expected_path) for request in requests), requests

    @pytest.mark.parametrize(("endpoint_value", "expected_path"), [pytest.param("empty", DEFAULT_PATH, id="empty")])
    def test_empty_falls_back_to_global_endpoint(
        self,
        endpoint_value: str,  # noqa: ARG002
        expected_path: str,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
    ) -> None:
        with test_library as library:
            self.emit_span(library, SPAN_NAME)

        requests = test_agent.otlp_requests()
        assert any(request["url"].endswith(expected_path) for request in requests), requests

    @pytest.mark.parametrize("otlp_signal", ["traces"])
    @pytest.mark.parametrize(
        "base_path", ["/mycollector", "/mycollector/"], ids=["no_trailing_slash", "trailing_slash"]
    )
    @pytest.mark.parametrize("endpoint_value", [pytest.param("unset", id="unset")])
    def test_generic_endpoint_with_base_path(
        self,
        base_path: str,  # noqa: ARG002
        otlp_base_path_library_env: dict[str, str | None],  # noqa: ARG002
        endpoint_value: str,  # noqa: ARG002
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
    ) -> None:
        """The base path of OTEL_EXPORTER_OTLP_ENDPOINT is kept: traces go to <base path>/v1/traces."""
        with test_library as library:
            self.emit_span(library, SPAN_NAME)

        # The proxy only forwards requests received on <base path>/v1/traces, so any trace request here proves it.
        # The test agent also lists other requests (e.g. telemetry), so wait for a trace request specifically.
        requests: list[dict] = []
        for _ in range(30):
            requests = test_agent.otlp_requests()
            if any(request["url"].endswith(DEFAULT_PATH) for request in requests):
                break
            time.sleep(0.1)
        assert any(request["url"].endswith(DEFAULT_PATH) for request in requests), requests


@scenarios.parametric
@features.otel_exporter_otlp_traces_endpoint
class Test_OTEL_EXPORTER_OTLP_TRACES_ENDPOINT_Otel_API(Test_OTEL_EXPORTER_OTLP_TRACES_ENDPOINT):
    """The same checks, on a span created with the OpenTelemetry API."""

    emit_span = staticmethod(emit_otel_span)

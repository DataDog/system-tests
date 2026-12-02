from copy import deepcopy
from typing import Any
import uuid

from utils import pytest

from tests.parametric.conftest import APMLibrary
from tests.parametric.otel_env_vars.utils import (
    generate_default_counter_data_point,
    otlp_traces_environment,
    wait_for_otlp_span,
)
from tests.parametric.utils import find_log_components
from utils import features, scenarios
from utils.docker_fixtures import TestAgentAPI
from utils.docker_fixtures.parametric import LogLevel
from utils.docker_fixtures.spec.trace import find_span_in_traces


def _service_name(test_agent: TestAgentAPI, test_library: APMLibrary) -> str:
    with test_library, test_library.dd_start_span("operation") as root:
        pass

    traces = test_agent.wait_for_num_traces(1, sort_by_start=False)
    span = find_span_in_traces(traces, root.trace_id, root.span_id)
    value = span["service"]
    assert isinstance(value, str)
    return value


OTEL_API_SPAN = "otel_service_name"


@pytest.fixture
def otlp_traces_export(
    library_env: dict[str, str | None], test_agent: TestAgentAPI, test_agent_otlp_http_port: int
) -> None:
    # This writes to the parametrized library_env, so the tests using it take deep copies of the shared cases.
    library_env.update(otlp_traces_environment(test_agent, test_agent_otlp_http_port))


def _otel_api_service_name(test_agent: TestAgentAPI, test_library: APMLibrary) -> str:
    """service.name of the OTLP resource of a span created with the OpenTelemetry API"""
    # A pooled test agent clears its OTLP requests on a best-effort basis: a unique name skips earlier tests' spans.
    name = f"{OTEL_API_SPAN}.{uuid.uuid4().hex}"
    with test_library, test_library.otel_start_span(name):
        pass

    exported = wait_for_otlp_span(test_agent, name)
    assert exported is not None, f"The {name} span was not exported over OTLP"
    resource, _ = exported
    value = resource.get("service.name")
    assert isinstance(value, str), resource
    return value


def _signal_service_name_cases(
    signal: str, *, resource_precedence: bool | None = None, datadog: bool | None = None
) -> pytest.MarkDecorator:
    """resource_precedence and datadog select the case of OTEL_RESOURCE_ATTRIBUTES precedence, or the Datadog one.

    The Datadog case gets its own tests: manifests can't disable a single case, and libraries without Datadog
    configuration must still run the OpenTelemetry ones.
    """
    environment = {
        "DD_TRACE_DEBUG": None,
        "DD_LOGS_OTEL_ENABLED": "true" if signal == "logs" else "false",
        "DD_METRICS_OTEL_ENABLED": "true" if signal == "metrics" else "false",
        "DD_RUNTIME_METRICS_ENABLED": "false",
        "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
        "OTEL_METRIC_EXPORT_INTERVAL": "60000",
        "OTEL_SERVICE_NAME": "otel-service",
    }
    cases = [
        pytest.param(
            {**environment, "DD_SERVICE": None, "OTEL_RESOURCE_ATTRIBUTES": None},
            "otel-service",
            id="otel-only",
        ),
        pytest.param(
            {**environment, "DD_SERVICE": None, "OTEL_RESOURCE_ATTRIBUTES": "service.name=resource-service"},
            "otel-service",
            id="otel-over-resource",
        ),
        pytest.param(
            {
                **environment,
                "DD_SERVICE": "datadog-service",
                "OTEL_RESOURCE_ATTRIBUTES": "service.name=resource-service",
            },
            "datadog-service",
            id="datadog-over-otel-and-resource",
        ),
    ]
    if resource_precedence is not None:
        cases = [case for case in cases if (case.id == "otel-over-resource") == resource_precedence]
    if datadog is not None:
        cases = [case for case in cases if (case.id == "datadog-over-otel-and-resource") == datadog]
    return pytest.mark.parametrize(("library_env", "expected"), cases)


def _assert_resource_service_name(resource: dict[str, Any], expected: str) -> None:
    attributes = {attribute["key"]: attribute["value"] for attribute in resource.get("attributes", [])}
    assert attributes.get("service.name") == {"string_value": expected}, attributes


def _assert_log_service_name(test_agent: TestAgentAPI, test_library: APMLibrary, expected: str) -> None:
    name = "otel_service_name"
    with test_library as library:
        library.create_logger(name, LogLevel.INFO)
        library.write_log(name, LogLevel.INFO, name)

    record, _, resource_log = find_log_components(test_agent.wait_for_num_log_payloads(1), name, name)
    assert record is not None, "The test log record was not exported"
    assert resource_log is not None
    _assert_resource_service_name(resource_log["resource"], expected)


def _assert_metric_service_name(test_agent: TestAgentAPI, test_library: APMLibrary, expected: str) -> None:
    name = "otel_service_name"
    with test_library as library:
        generate_default_counter_data_point(library, name)

    resources = [
        resource_metric["resource"]
        for payload in test_agent.wait_for_num_otlp_metrics(1)
        for resource_metric in payload["resource_metrics"]
        if any(
            metric["name"] == name
            for scope_metric in resource_metric.get("scope_metrics", [])
            for metric in scope_metric.get("metrics", [])
        )
    ]
    assert resources, "The test metric was not exported"
    for resource in resources:
        _assert_resource_service_name(resource, expected)


SERVICE_NAMES = [
    pytest.param(
        {
            "DD_SERVICE": None,
            "OTEL_RESOURCE_ATTRIBUTES": None,
            "OTEL_SERVICE_NAME": "checkout-service",
        },
        "checkout-service",
        id="checkout-service",
    ),
    pytest.param(
        {
            "DD_SERVICE": None,
            "OTEL_RESOURCE_ATTRIBUTES": None,
            "OTEL_SERVICE_NAME": "checkout.worker/v2",
        },
        "checkout.worker/v2",
        id="punctuation",
    ),
]

UNSET_VALUE = [
    pytest.param(
        {
            "DD_SERVICE": None,
            "OTEL_RESOURCE_ATTRIBUTES": "service.name=resource-service",
            "OTEL_SERVICE_NAME": None,
        },
        id="unset",
    )
]

EMPTY_VALUE = [
    pytest.param(
        {
            "DD_SERVICE": None,
            "OTEL_RESOURCE_ATTRIBUTES": "service.name=resource-service",
            "OTEL_SERVICE_NAME": "",
        },
        id="empty",
    ),
]

DEFAULT_VALUE = [
    pytest.param(
        {
            "DD_SERVICE": None,
            "OTEL_RESOURCE_ATTRIBUTES": None,
            "OTEL_SERVICE_NAME": None,
        },
        id="default",
    ),
]

PRECEDENCE_VALUE = [
    pytest.param(
        {
            "DD_SERVICE": None,
            "OTEL_RESOURCE_ATTRIBUTES": "service.name=resource-service",
            "OTEL_SERVICE_NAME": "otel-service",
        },
        id="otel-over-resource",
    )
]


@scenarios.parametric
@features.otel_service_name
class Test_OTEL_SERVICE_NAME:
    @_signal_service_name_cases("logs", resource_precedence=False, datadog=False)
    def test_logs_service_name(self, test_agent: TestAgentAPI, test_library: APMLibrary, *, expected: str) -> None:
        """OTEL_SERVICE_NAME sets log resource service.name."""
        _assert_log_service_name(test_agent, test_library, expected)

    @_signal_service_name_cases("logs", datadog=True)
    def test_logs_datadog_configuration_takes_precedence(
        self, test_agent: TestAgentAPI, test_library: APMLibrary, *, expected: str
    ) -> None:
        """DD_SERVICE takes precedence over OTEL_SERVICE_NAME and OTEL_RESOURCE_ATTRIBUTES for logs."""
        _assert_log_service_name(test_agent, test_library, expected)

    @_signal_service_name_cases("logs", resource_precedence=True)
    def test_logs_service_name_takes_precedence(
        self, test_agent: TestAgentAPI, test_library: APMLibrary, *, expected: str
    ) -> None:
        """OTEL_SERVICE_NAME overrides service.name in OTEL_RESOURCE_ATTRIBUTES for logs."""
        _assert_log_service_name(test_agent, test_library, expected)

    @_signal_service_name_cases("traces")
    def test_traces_service_name(self, test_agent: TestAgentAPI, test_library: APMLibrary, *, expected: str) -> None:
        """OTEL_SERVICE_NAME applies to spans created through the OpenTelemetry API."""
        with test_library, test_library.otel_start_span("otel_service_name") as root:
            pass

        traces = test_agent.wait_for_num_traces(1, sort_by_start=False)
        span = find_span_in_traces(traces, root.trace_id, root.span_id)
        assert span["service"] == expected

    @_signal_service_name_cases("metrics", datadog=False)
    def test_metrics_service_name(self, test_agent: TestAgentAPI, test_library: APMLibrary, *, expected: str) -> None:
        """OTEL_SERVICE_NAME sets metric resource service.name and overrides resource attributes."""
        _assert_metric_service_name(test_agent, test_library, expected)

    @_signal_service_name_cases("metrics", datadog=True)
    def test_metrics_datadog_configuration_takes_precedence(
        self, test_agent: TestAgentAPI, test_library: APMLibrary, *, expected: str
    ) -> None:
        """DD_SERVICE takes precedence over OTEL_SERVICE_NAME and OTEL_RESOURCE_ATTRIBUTES for metrics."""
        _assert_metric_service_name(test_agent, test_library, expected)

    @pytest.mark.parametrize(("library_env", "expected"), SERVICE_NAMES)
    def test_stable_values(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
        *,
        expected: str,
    ) -> None:
        assert _service_name(test_agent, test_library) == expected

    @pytest.mark.parametrize("library_env", UNSET_VALUE)
    def test_default_matches_specification(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
    ) -> None:
        assert _service_name(test_agent, test_library) == "resource-service"

    @pytest.mark.parametrize("library_env", EMPTY_VALUE)
    def test_empty_is_treated_as_unset(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
    ) -> None:
        assert _service_name(test_agent, test_library) == "resource-service"

    @pytest.mark.parametrize("library_env", DEFAULT_VALUE)
    def test_default_follows_otel_spec(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
    ) -> None:
        assert _service_name(test_agent, test_library).startswith("unknown_service")

    @pytest.mark.parametrize("library_env", PRECEDENCE_VALUE)
    def test_otel_service_name_takes_precedence(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
    ) -> None:
        assert _service_name(test_agent, test_library) == "otel-service"

    @pytest.mark.parametrize(
        "library_env",
        [
            pytest.param(
                {
                    "DD_SERVICE": "datadog-service",
                    "OTEL_SERVICE_NAME": "otel-service",
                },
                id="datadog-over-otel",
            )
        ],
    )
    def test_datadog_configuration_takes_precedence(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
    ) -> None:
        assert _service_name(test_agent, test_library) == "datadog-service"


@scenarios.parametric
@features.otel_service_name
@pytest.mark.usefixtures("otlp_traces_export")
class Test_OTEL_SERVICE_NAME_Otel_API:
    """OTEL_SERVICE_NAME applied to spans created with the OpenTelemetry API, read from their OTLP resource.

    Test_OTEL_SERVICE_NAME covers the same values with Datadog API spans and Datadog-format traces.
    """

    @pytest.mark.parametrize(("library_env", "expected"), deepcopy(SERVICE_NAMES))
    def test_stable_values(self, test_agent: TestAgentAPI, test_library: APMLibrary, *, expected: str) -> None:
        assert _otel_api_service_name(test_agent, test_library) == expected

    @pytest.mark.parametrize("library_env", deepcopy(UNSET_VALUE))
    def test_default_matches_specification(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        assert _otel_api_service_name(test_agent, test_library) == "resource-service"

    @pytest.mark.parametrize("library_env", deepcopy(EMPTY_VALUE))
    def test_empty_is_treated_as_unset(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        assert _otel_api_service_name(test_agent, test_library) == "resource-service"

    @pytest.mark.parametrize("library_env", deepcopy(DEFAULT_VALUE))
    def test_default_follows_otel_spec(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        assert _otel_api_service_name(test_agent, test_library).startswith("unknown_service")

    @pytest.mark.parametrize("library_env", deepcopy(PRECEDENCE_VALUE))
    def test_otel_service_name_takes_precedence(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        assert _otel_api_service_name(test_agent, test_library) == "otel-service"

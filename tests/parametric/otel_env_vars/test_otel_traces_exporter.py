from utils import pytest

from tests.parametric.conftest import APMLibrary
from tests.parametric.otel_env_vars.utils import SpanEmitter, emit_datadog_span, emit_otel_span
from utils import features, scenarios
from utils.docker_fixtures import TestAgentAPI


SPAN_NAME = "otel-traces-exporter-span"
OTLP_TRACE_PATH = "/v1/traces"
ZIPKIN_TRACE_PATH = "/api/v2/spans"

OTLP_EXPORTER = "otlp"
ZIPKIN_EXPORTER = "zipkin"
CONSOLE_EXPORTER = "console"
NONE_EXPORTER = "none"
LOGGING_EXPORTER = "logging"
OTLP_STDOUT_EXPORTER = "otlp/stdout"

BASE_ENV = {
    "DD_TRACE_AGENT_PROTOCOL_VERSION": None,
    "DD_TRACE_DEBUG": "false",
    "DD_TRACE_ENABLED": None,
    "DD_TRACE_OTEL_ENABLED": "true",
    "OTEL_EXPORTER_OTLP_TRACES_PROTOCOL": "http/protobuf",
}

OTLP_VALUE = [
    pytest.param(
        {**BASE_ENV, "OTEL_TRACES_EXPORTER": OTLP_EXPORTER},
        OTLP_EXPORTER,
        id=OTLP_EXPORTER,
    ),
]

ZIPKIN_VALUE = [
    pytest.param(
        {**BASE_ENV, "OTEL_TRACES_EXPORTER": ZIPKIN_EXPORTER},
        ZIPKIN_EXPORTER,
        id=ZIPKIN_EXPORTER,
    ),
]

CONSOLE_VALUE = [
    pytest.param(
        {**BASE_ENV, "OTEL_TRACES_EXPORTER": CONSOLE_EXPORTER},
        CONSOLE_EXPORTER,
        id=CONSOLE_EXPORTER,
    ),
]

NONE_VALUE = [
    pytest.param(
        {**BASE_ENV, "OTEL_TRACES_EXPORTER": NONE_EXPORTER},
        NONE_EXPORTER,
        id=NONE_EXPORTER,
    ),
]

DEPRECATED_VALUES = [
    pytest.param(
        {**BASE_ENV, "OTEL_TRACES_EXPORTER": LOGGING_EXPORTER},
        id=LOGGING_EXPORTER,
    ),
]

DEVELOPMENT_VALUES = [
    pytest.param(
        {**BASE_ENV, "OTEL_TRACES_EXPORTER": OTLP_STDOUT_EXPORTER},
        id=OTLP_STDOUT_EXPORTER,
    ),
]

UNSET_VALUE = [
    pytest.param(
        {**BASE_ENV, "OTEL_TRACES_EXPORTER": None},
        id="unset",
    ),
]

EMPTY_VALUE = [
    pytest.param(
        {**BASE_ENV, "OTEL_TRACES_EXPORTER": ""},
        id="empty",
    ),
]

INVALID_VALUE = [
    pytest.param(
        {**BASE_ENV, "OTEL_TRACES_EXPORTER": "invalid"},
        id="invalid",
    ),
]

OTLP_IN_LIST_VALUE = [
    pytest.param(
        {**BASE_ENV, "OTEL_TRACES_EXPORTER": f"{CONSOLE_EXPORTER},{OTLP_EXPORTER}"},
        id="console-otlp",
    ),
]


@pytest.fixture(autouse=True)
def _exporter_endpoints(
    library_env: dict[str, str],
    test_agent: TestAgentAPI,
    test_agent_otlp_http_port: int,
) -> None:
    library_env["OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"] = (
        f"http://{test_agent.container_name}:{test_agent_otlp_http_port}{OTLP_TRACE_PATH}"
    )
    library_env["OTEL_EXPORTER_ZIPKIN_ENDPOINT"] = (
        f"http://{test_agent.container_name}:{test_agent.container_port}{ZIPKIN_TRACE_PATH}"
    )


def _emit_span(library: APMLibrary, emit_span: SpanEmitter) -> str:
    emit_span(library, SPAN_NAME)
    return library.get_logs()


def _assert_no_native_trace(test_agent: TestAgentAPI) -> None:
    with pytest.raises(ValueError):
        test_agent.wait_for_num_traces(num=1)


def _assert_otlp_export(test_agent: TestAgentAPI, test_library: APMLibrary, emit_span: SpanEmitter) -> None:
    with test_library as library:
        assert emit_span(library, SPAN_NAME)

    requests = test_agent.wait_for_num_otlp_requests(1)
    assert any(request["url"].endswith(OTLP_TRACE_PATH) for request in requests)
    _assert_no_native_trace(test_agent)


def _assert_zipkin_export(test_agent: TestAgentAPI, test_library: APMLibrary, emit_span: SpanEmitter) -> None:
    with test_library as library:
        _emit_span(library, emit_span)

    requests = test_agent.requests()
    assert any(request["url"].endswith(ZIPKIN_TRACE_PATH) for request in requests)
    _assert_no_native_trace(test_agent)


def _assert_stdout_export(test_agent: TestAgentAPI, test_library: APMLibrary, emit_span: SpanEmitter) -> None:
    with test_library as library:
        logs = _emit_span(library, emit_span)

    assert SPAN_NAME in logs
    assert not any(request["url"].endswith(OTLP_TRACE_PATH) for request in test_agent.otlp_requests())
    _assert_no_native_trace(test_agent)


def _assert_no_export(test_agent: TestAgentAPI, test_library: APMLibrary, emit_span: SpanEmitter) -> None:
    if emit_span is emit_otel_span:
        # Checked on the export, as Datadog configuration keys are not part of the OpenTelemetry API. Like the
        # OTLP export of _assert_otlp_export, it is read once the library stopped, and after a wait.
        with test_library as library:
            _emit_span(library, emit_span)
        _assert_no_native_trace(test_agent)
        assert not any(request["url"].endswith(OTLP_TRACE_PATH) for request in test_agent.otlp_requests())
        return

    with test_library as library:
        if library.lang == "nodejs":
            _emit_span(library, emit_span)
            _assert_no_native_trace(test_agent)
            return

        config = library.config()

    assert config["dd_trace_enabled"] == "false"


def _assert_exporter(exporter: str, test_agent: TestAgentAPI, test_library: APMLibrary, emit_span: SpanEmitter) -> None:
    if exporter == OTLP_EXPORTER:
        _assert_otlp_export(test_agent, test_library, emit_span)
        return

    if exporter == ZIPKIN_EXPORTER:
        _assert_zipkin_export(test_agent, test_library, emit_span)
        return

    if exporter == CONSOLE_EXPORTER:
        _assert_stdout_export(test_agent, test_library, emit_span)
        return

    if exporter == NONE_EXPORTER:
        _assert_no_export(test_agent, test_library, emit_span)
        return

    raise AssertionError(f"Unknown exporter: {exporter}")


@scenarios.parametric
@features.otel_traces_exporter
class Test_OTEL_TRACES_EXPORTER:
    emit_span = staticmethod(emit_datadog_span)

    @pytest.mark.parametrize(("library_env", "exporter"), OTLP_VALUE)
    def test_otlp_exporter(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
        *,
        exporter: str,
    ) -> None:
        _assert_exporter(exporter, test_agent, test_library, self.emit_span)

    @pytest.mark.parametrize(("library_env", "exporter"), ZIPKIN_VALUE)
    def test_zipkin_exporter(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
        *,
        exporter: str,
    ) -> None:
        _assert_exporter(exporter, test_agent, test_library, self.emit_span)

    @pytest.mark.parametrize(("library_env", "exporter"), CONSOLE_VALUE)
    def test_console_exporter(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
        *,
        exporter: str,
    ) -> None:
        _assert_exporter(exporter, test_agent, test_library, self.emit_span)

    @pytest.mark.parametrize(("library_env", "exporter"), NONE_VALUE)
    def test_none_exporter(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
        *,
        exporter: str,
    ) -> None:
        _assert_exporter(exporter, test_agent, test_library, self.emit_span)

    @pytest.mark.parametrize("library_env", DEPRECATED_VALUES)
    def test_deprecated_values(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        _assert_stdout_export(test_agent, test_library, self.emit_span)

    @pytest.mark.parametrize("library_env", DEVELOPMENT_VALUES)
    def test_development_values(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        _assert_stdout_export(test_agent, test_library, self.emit_span)

    @pytest.mark.parametrize("library_env", UNSET_VALUE)
    def test_default_matches_specification(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        _assert_otlp_export(test_agent, test_library, self.emit_span)

    @pytest.mark.parametrize("library_env", EMPTY_VALUE)
    def test_empty_is_treated_as_unset(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        _assert_otlp_export(test_agent, test_library, self.emit_span)

    @pytest.mark.parametrize("library_env", INVALID_VALUE)
    def test_invalid_is_ignored(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        _assert_otlp_export(test_agent, test_library, self.emit_span)

    # The spec defines the value as a list: unsupported entries are ignored, so otlp still exports.
    @pytest.mark.parametrize("library_env", OTLP_IN_LIST_VALUE)
    def test_otlp_in_list(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        _assert_otlp_export(test_agent, test_library, self.emit_span)

    @pytest.mark.parametrize(
        "library_env",
        [
            pytest.param(
                {
                    **BASE_ENV,
                    "DD_TRACE_ENABLED": "true",
                    "OTEL_TRACES_EXPORTER": NONE_EXPORTER,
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
        with test_library as library:
            _emit_span(library, self.emit_span)

        assert test_agent.wait_for_num_traces(num=1)


@scenarios.parametric
@features.otel_traces_exporter
class Test_OTEL_TRACES_EXPORTER_Otel_API(Test_OTEL_TRACES_EXPORTER):
    """The same checks, on a span created with the OpenTelemetry API."""

    emit_span = staticmethod(emit_otel_span)

    # Datadog-only configuration, not part of the OpenTelemetry API
    test_datadog_configuration_takes_precedence = None  # type: ignore[assignment]

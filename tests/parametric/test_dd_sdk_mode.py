"""DD_SDK_MODE selects how a Datadog SDK runs: "datadog" (the default) or "otel" ("opentelemetry" is an alias).

DD_SDK_MODE=otel replaces the settings that enable OpenTelemetry mode: it makes "otlp" the default of
OTEL_TRACES_EXPORTER, and true the default of DD_TRACE_OTEL_ENABLED, DD_TRACE_OTEL_SEMANTICS_ENABLED,
DD_METRICS_OTEL_ENABLED and DD_LOGS_OTEL_ENABLED. These settings still win when they're set explicitly, and
OTEL_SDK_DISABLED=true still turns off OpenTelemetry mode. Adding DD_TRACE_ENABLED=true turns tracing back on, with the
trace exporter and semantics of the mode: a misconfiguration, which the SDK logs. Other DD_SDK_MODE values are invalid:
the SDK logs a warning that lists the valid values, and uses "datadog". DD_SDK_MODE=otel takes precedence over
DD_TRACE_AGENT_PROTOCOL_VERSION: setting both is a misconfiguration, which the SDK logs and reports in its configuration
telemetry. Configuration telemetry reports the values that the mode sets with the default origin, as they're defaults.
"""

import base64
import json
import re
import time
from typing import Any, Final

from google.protobuf.json_format import MessageToDict
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from utils import LogLevel, TestAgentAPI, features, pytest, scenarios

from tests.parametric.conftest import APMLibrary
from tests.parametric.otel_env_vars.utils import (
    find_metric_by_name,
    generate_default_counter_data_point,
    has_warning_for_value,
)
from tests.parametric.utils import find_log_record, get_tracer_logs


COUNTER: Final = "dd_sdk_mode_probe"
LOGGER: Final = "dd_sdk_mode_probe"
LOG_MESSAGE: Final = "Test log for DD_SDK_MODE"
SPAN_NAME: Final = "dd-sdk-mode-span"
# Set on each span to the API that created it: "datadog" or "otel"
API_ATTRIBUTE: Final = "dd_sdk_mode.api"
# The resource attribute where the SDK records the semantics it applied to exported traces: "otel" or "datadog"
SEMANTICS_ATTRIBUTE: Final = "datadog.sdk.semantics"

# The test client sets DD_TRACE_OTEL_ENABLED=true by default. Unset it, and the other settings that DD_SDK_MODE
# replaces, so that the mode decides their values. Some test apps still enable the OpenTelemetry tracing API themselves.
MODE_SETTINGS_UNSET: Final[dict[str, str | None]] = {
    "DD_TRACE_OTEL_ENABLED": None,
    "DD_TRACE_OTEL_SEMANTICS_ENABLED": None,
    "DD_METRICS_OTEL_ENABLED": None,
    "DD_LOGS_OTEL_ENABLED": None,
    "OTEL_TRACES_EXPORTER": None,
}
OTEL_MODE_ENV: Final[dict[str, str | None]] = {**MODE_SETTINGS_UNSET, "DD_SDK_MODE": "otel"}
# "opentelemetry" is an alias of "otel"
OPENTELEMETRY_MODE_ENV: Final[dict[str, str | None]] = {**MODE_SETTINGS_UNSET, "DD_SDK_MODE": "opentelemetry"}

# An invalid value that doesn't contain the valid values, so that echoing it doesn't list them
INVALID_SDK_MODE: Final = "not-an-sdk-mode"
# Keeps the .NET diagnostic logs in a known location
LOG_DIRECTORY: Final = "/tmp/dd-sdk-mode"
# The valid values, as words: "datadog.trace" in a logger name, or "DD_TRACE_OTEL_ENABLED", don't list them
VALID_SDK_MODES: Final = (
    re.compile(r"(?<![\w./])datadog(?!\w|\.\w)", re.IGNORECASE),
    re.compile(r"(?<![\w./])otel(?!\w|\.\w)", re.IGNORECASE),
)
# OTEL_SDK_DISABLED=true turns off OpenTelemetry mode, and DD_TRACE_ENABLED=true turns tracing back on
OTEL_SDK_DISABLED_TRACE_ENABLED_ENV: Final[dict[str, str | None]] = {
    **OTEL_MODE_ENV,
    "OTEL_SDK_DISABLED": "true",
    "DD_TRACE_ENABLED": "true",
}
# What the warning about OTEL_SDK_DISABLED=true and DD_TRACE_ENABLED=true mentions, besides OTEL_SDK_DISABLED:
# DD_TRACE_ENABLED, and the OTLP export and OpenTelemetry semantics of the traces
TRACE_ENABLED_WARNING_TERMS: Final = (
    re.compile(r"\bDD_TRACE_ENABLED\b"),
    re.compile(r"\bOTLP\b", re.IGNORECASE),
    re.compile(r"\bsemantic", re.IGNORECASE),
)


@pytest.fixture
def otlp_endpoints(
    library_env: dict[str, str | None], test_agent: TestAgentAPI, test_agent_otlp_http_port: int
) -> None:
    # A reachable collector keeps an ignored DD_SDK_MODE from passing as a failed export.
    collector = f"http://{test_agent.container_name}:{test_agent_otlp_http_port}"
    library_env["OTEL_EXPORTER_OTLP_PROTOCOL"] = "http/protobuf"
    for signal in ("traces", "metrics", "logs"):
        library_env[f"OTEL_EXPORTER_OTLP_{signal.upper()}_ENDPOINT"] = f"{collector}/v1/{signal}"


def _emit_span(library: APMLibrary) -> None:
    with library.dd_start_span(name=SPAN_NAME, tags=[(API_ATTRIBUTE, "datadog")]):
        pass
    library.dd_flush()


def _emit_otel_span(library: APMLibrary) -> None:
    with library.otel_start_span(SPAN_NAME, attributes={API_ATTRIBUTE: "otel"}):
        pass
    library.otel_flush(1)


def _emit_log(library: APMLibrary) -> None:
    assert library.create_logger(LOGGER, LogLevel.INFO)
    assert library.write_log(LOGGER, LogLevel.INFO, LOG_MESSAGE)
    # A disabled SDK may have no logger provider to flush
    library.otel_logs_flush()


def _has_invalid_sdk_mode_warning(language: str, logs: str) -> bool:
    """Whether a warning about DD_SDK_MODE lists the valid values "datadog" and "otel"."""
    lines = [line for line in logs.splitlines() if all(value.search(line) for value in VALID_SDK_MODES)]
    return has_warning_for_value(language, "\n".join(lines), "DD_SDK_MODE")


def _has_trace_enabled_misconfiguration_warning(language: str, logs: str) -> bool:
    """Whether a warning that OTEL_SDK_DISABLED=true and DD_TRACE_ENABLED=true are set together says that traces are
    exported over OTLP with OpenTelemetry semantics.
    """
    lines = [line for line in logs.splitlines() if all(term.search(line) for term in TRACE_ENABLED_WARNING_TERMS)]
    return has_warning_for_value(language, "\n".join(lines), "OTEL_SDK_DISABLED")


def _has_agent_protocol_version_warning(language: str, logs: str) -> bool:
    """Whether a warning about DD_TRACE_AGENT_PROTOCOL_VERSION names DD_SDK_MODE, the setting it conflicts with."""
    lines = [line for line in logs.splitlines() if "DD_SDK_MODE" in line]
    return has_warning_for_value(language, "\n".join(lines), "DD_TRACE_AGENT_PROTOCOL_VERSION")


def _has_configuration_error(entry: dict[str, Any]) -> bool:
    """Whether a configuration telemetry entry reports an error. Some SDKs only set its message."""
    error = entry.get("error") or {}
    return bool(error.get("code") or error.get("message"))


def _otlp_resource_spans(test_agent: TestAgentAPI) -> list[dict[str, Any]]:
    """The resource spans exported over OTLP, waiting for the first export."""
    requests = test_agent.wait_for_otlp_requests("/v1/traces")
    assert requests, "DD_SDK_MODE=otel didn't export traces over OTLP"
    resource_spans: list[dict[str, Any]] = []
    for request in requests:
        body = base64.b64decode(request["body"])
        headers = {name.lower(): value for name, value in request["headers"].items()}
        if "json" in headers.get("content-type", ""):
            payload = json.loads(body)
        else:
            payload = MessageToDict(ExportTraceServiceRequest.FromString(body))
        resource_spans.extend(payload.get("resourceSpans", []))
    return resource_spans


def _string_attributes(item: dict[str, Any]) -> dict[str, str | None]:
    """The string attributes of an OTLP resource or span."""
    return {attribute["key"]: attribute["value"].get("stringValue") for attribute in item.get("attributes", [])}


def _exported_semantics(test_agent: TestAgentAPI) -> set[str | None]:
    """The semantics the SDK applied to the traces it exported over OTLP."""
    return {
        _string_attributes(resource_spans.get("resource", {})).get(SEMANTICS_ATTRIBUTE)
        for resource_spans in _otlp_resource_spans(test_agent)
    }


def _exported_span_apis(test_agent: TestAgentAPI) -> set[str | None]:
    """The API that created each span exported over OTLP."""
    return {
        _string_attributes(span).get(API_ATTRIBUTE)
        for resource_spans in _otlp_resource_spans(test_agent)
        for scope_spans in resource_spans.get("scopeSpans", [])
        for span in scope_spans.get("spans", [])
    }


def _telemetry_configurations(test_agent: TestAgentAPI) -> dict[str, list[dict[str, Any]]]:
    """The configurations reported in telemetry, each with the last reported entry first."""
    runtime_id = test_agent.wait_for_telemetry_runtime_id()
    return test_agent.wait_for_telemetry_configurations(runtime_id=runtime_id)


def _assert_reported(configurations: dict[str, list[dict[str, Any]]], name: str, value: str, origin: str) -> None:
    entries = configurations.get(name)
    assert entries, f"{name} isn't in the configuration telemetry"
    effective = entries[0]
    assert str(effective.get("value")).lower() == value, f"{name}: expected {value!r}, got {effective}"
    assert effective.get("origin") == origin, f"{name}: expected the {origin} origin, got {effective}"


def _assert_sdk_mode_supported(test_agent: TestAgentAPI) -> None:
    """Fail unless the SDK supports DD_SDK_MODE, which it then reports in its configuration telemetry, set or not.

    Tests that check what the mode doesn't change would otherwise pass with an SDK that ignores DD_SDK_MODE.
    """
    assert _telemetry_configurations(test_agent).get("DD_SDK_MODE"), (
        "DD_SDK_MODE isn't in the configuration telemetry: the SDK doesn't support it"
    )


def _assert_agent_protocol_version_supported(test_agent: TestAgentAPI) -> None:
    """Fail unless the SDK supports DD_TRACE_AGENT_PROTOCOL_VERSION, which it then reports in its configuration telemetry.

    The precedence of DD_SDK_MODE=otel over it would otherwise pass with an SDK that ignores DD_TRACE_AGENT_PROTOCOL_VERSION.
    """
    assert _telemetry_configurations(test_agent).get("DD_TRACE_AGENT_PROTOCOL_VERSION"), (
        "DD_TRACE_AGENT_PROTOCOL_VERSION isn't in the configuration telemetry: the SDK doesn't support it"
    )


@scenarios.parametric
@features.not_reported  # TODO: use the DD_SDK_MODE feature once it exists in the Feature Parity Dashboard
class Test_DD_SDK_MODE:
    @pytest.mark.parametrize(
        "library_env",
        [
            pytest.param({**OTEL_MODE_ENV}, id="otel"),
            pytest.param({**OTEL_MODE_ENV, "DD_SDK_MODE": "OTEL"}, id="otel-uppercase"),
            pytest.param({**OTEL_MODE_ENV, "DD_SDK_MODE": " otel "}, id="otel-whitespace"),
            pytest.param({**OPENTELEMETRY_MODE_ENV}, id="opentelemetry"),
            pytest.param({**OPENTELEMETRY_MODE_ENV, "DD_SDK_MODE": "OpenTelemetry"}, id="opentelemetry-mixed-case"),
            pytest.param({**OPENTELEMETRY_MODE_ENV, "DD_SDK_MODE": " opentelemetry "}, id="opentelemetry-whitespace"),
        ],
    )
    @pytest.mark.usefixtures("otlp_endpoints")
    def test_otel_exports_traces_over_otlp(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        with test_library as library:
            _emit_span(library)

        assert test_agent.wait_for_otlp_requests("/v1/traces"), "DD_SDK_MODE=otel didn't export traces over OTLP"

    @pytest.mark.parametrize("library_env", [{**OTEL_MODE_ENV}])
    @pytest.mark.usefixtures("otlp_endpoints")
    def test_otel_enables_otel_tracing_api(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        # Without DD_TRACE_OTEL_ENABLED, spans created with the OpenTelemetry tracing API are dropped, unless the
        # test app enables that API itself (see the manifests)
        with test_library as library:
            _emit_otel_span(library)

        assert test_agent.wait_for_otlp_requests("/v1/traces"), "DD_SDK_MODE=otel didn't capture OpenTelemetry spans"

    @pytest.mark.parametrize("library_env", [{**OTEL_MODE_ENV}])
    @pytest.mark.usefixtures("otlp_endpoints")
    def test_otel_enables_otel_semantics(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        with test_library as library:
            _emit_span(library)

        assert _exported_semantics(test_agent) == {"otel"}, "DD_SDK_MODE=otel didn't apply OpenTelemetry semantics"

    @pytest.mark.parametrize(
        "library_env",
        # Keep runtime metrics out, and leave the exports to the explicit flushes, as other OTel metrics tests do
        [{**OTEL_MODE_ENV, "DD_RUNTIME_METRICS_ENABLED": "false", "OTEL_METRIC_EXPORT_INTERVAL": "60000"}],
    )
    @pytest.mark.usefixtures("otlp_endpoints")
    def test_otel_enables_otel_metrics_api(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        with test_library as library:
            generate_default_counter_data_point(library, COUNTER)

        metrics = test_agent.wait_for_num_otlp_metrics(num=1)
        find_metric_by_name(metrics[0]["resource_metrics"][0]["scope_metrics"][0], COUNTER)

    @pytest.mark.parametrize("library_env", [{**OTEL_MODE_ENV}])
    @pytest.mark.usefixtures("otlp_endpoints")
    def test_otel_enables_otel_logs_api(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        with test_library as library:
            _emit_log(library)

        log_payloads = test_agent.wait_for_num_log_payloads(1)
        assert find_log_record(log_payloads, LOGGER, LOG_MESSAGE) is not None

    @pytest.mark.parametrize(
        "library_env",
        [
            pytest.param({**OTEL_MODE_ENV}, id="otel"),
            pytest.param({**OPENTELEMETRY_MODE_ENV}, id="opentelemetry"),
        ],
    )
    def test_otel_mode_defaults_are_reported_with_default_origin(
        self, test_agent: TestAgentAPI, test_library: APMLibrary
    ) -> None:
        # The mode changes the defaults, so the values it sets have the default origin
        with test_library:
            configurations = _telemetry_configurations(test_agent)

        _assert_reported(configurations, "OTEL_TRACES_EXPORTER", "otlp", "default")
        _assert_reported(configurations, "DD_TRACE_OTEL_ENABLED", "true", "default")
        _assert_reported(configurations, "DD_TRACE_OTEL_SEMANTICS_ENABLED", "true", "default")
        _assert_reported(configurations, "DD_METRICS_OTEL_ENABLED", "true", "default")
        _assert_reported(configurations, "DD_LOGS_OTEL_ENABLED", "true", "default")

    @pytest.mark.parametrize(
        "library_env",
        [
            {
                **OTEL_MODE_ENV,
                "OTEL_TRACES_EXPORTER": "otlp",
                "DD_TRACE_OTEL_ENABLED": "true",
                "DD_TRACE_OTEL_SEMANTICS_ENABLED": "true",
                "DD_METRICS_OTEL_ENABLED": "true",
                "DD_LOGS_OTEL_ENABLED": "true",
            }
        ],
    )
    def test_explicit_settings_keep_their_origin(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        # The same values as the mode's defaults, so only the origin shows that the explicit values are used. An SDK that
        # ignores DD_SDK_MODE would report the same origins, so the test first checks that the SDK supports it.
        with test_library:
            _assert_sdk_mode_supported(test_agent)
            configurations = _telemetry_configurations(test_agent)

        _assert_reported(configurations, "OTEL_TRACES_EXPORTER", "otlp", "env_var")
        _assert_reported(configurations, "DD_TRACE_OTEL_ENABLED", "true", "env_var")
        _assert_reported(configurations, "DD_TRACE_OTEL_SEMANTICS_ENABLED", "true", "env_var")
        _assert_reported(configurations, "DD_METRICS_OTEL_ENABLED", "true", "env_var")
        _assert_reported(configurations, "DD_LOGS_OTEL_ENABLED", "true", "env_var")

    @pytest.mark.parametrize(
        "library_env",
        [
            pytest.param({**MODE_SETTINGS_UNSET}, id="unset"),
            pytest.param({**MODE_SETTINGS_UNSET, "DD_SDK_MODE": ""}, id="empty"),
            pytest.param({**MODE_SETTINGS_UNSET, "DD_SDK_MODE": "datadog"}, id="datadog"),
            pytest.param({**MODE_SETTINGS_UNSET, "DD_SDK_MODE": "DATADOG"}, id="datadog-uppercase"),
            pytest.param({**MODE_SETTINGS_UNSET, "DD_SDK_MODE": "invalid"}, id="invalid"),
        ],
    )
    @pytest.mark.usefixtures("otlp_endpoints")
    def test_datadog_mode_keeps_datadog_protocol(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        with test_library as library:
            _assert_sdk_mode_supported(test_agent)
            _emit_span(library)

        assert test_agent.wait_for_num_traces(num=1)
        assert not test_agent.wait_for_otlp_requests("/v1/traces", timeout=1)

    @pytest.mark.parametrize(
        "library_env",
        [{**MODE_SETTINGS_UNSET, "DD_SDK_MODE": INVALID_SDK_MODE, "DD_TRACE_LOG_DIRECTORY": LOG_DIRECTORY}],
    )
    def test_invalid_value_logs_warning(self, test_library: APMLibrary) -> None:
        with test_library as library:
            # Startup diagnostics can follow an asynchronous agent ping. One flushed span and a bounded wait allow
            # the warning to arrive.
            _emit_span(library)
            deadline = time.monotonic() + 5
            while True:
                logs = get_tracer_logs(library, dotnet_log_directory=LOG_DIRECTORY)
                if _has_invalid_sdk_mode_warning(library.lang, logs):
                    return
                assert time.monotonic() < deadline, (
                    f"No warning about the invalid DD_SDK_MODE value that lists the valid values datadog and otel:\n"
                    f"{logs}"
                )
                time.sleep(0.1)

    @pytest.mark.parametrize("library_env", [{**OTEL_MODE_ENV, "DD_TRACE_OTEL_ENABLED": "false"}])
    @pytest.mark.usefixtures("otlp_endpoints")
    def test_explicit_tracing_api_setting_takes_precedence(
        self, test_agent: TestAgentAPI, test_library: APMLibrary
    ) -> None:
        # The Datadog span comes last, so an OpenTelemetry span would be exported with it or before it
        with test_library as library:
            _emit_otel_span(library)
            _emit_span(library)

        apis = _exported_span_apis(test_agent)
        # Control: the mode still exports Datadog spans over OTLP, so it isn't ignored
        assert "datadog" in apis, "DD_SDK_MODE=otel didn't export the Datadog span over OTLP"
        assert "otel" not in apis, "DD_TRACE_OTEL_ENABLED=false didn't turn off the OpenTelemetry tracing API"

    @pytest.mark.parametrize("library_env", [{**OTEL_MODE_ENV, "DD_TRACE_OTEL_SEMANTICS_ENABLED": "false"}])
    @pytest.mark.usefixtures("otlp_endpoints")
    def test_explicit_semantics_setting_takes_precedence(
        self, test_agent: TestAgentAPI, test_library: APMLibrary
    ) -> None:
        with test_library as library:
            _emit_span(library)

        # The mode still exports traces over OTLP, so it isn't ignored, but with Datadog semantics
        assert _exported_semantics(test_agent) == {"datadog"}, (
            "DD_TRACE_OTEL_SEMANTICS_ENABLED=false didn't turn off OpenTelemetry semantics"
        )

    @pytest.mark.parametrize("library_env", [{**OTEL_MODE_ENV, "DD_METRICS_OTEL_ENABLED": "false"}])
    @pytest.mark.usefixtures("otlp_endpoints")
    def test_explicit_metrics_setting_takes_precedence(
        self, test_agent: TestAgentAPI, test_library: APMLibrary
    ) -> None:
        with test_library as library:
            generate_default_counter_data_point(library, COUNTER)
            _emit_span(library)

        # Control: the mode still exports traces over OTLP, so it isn't ignored
        assert test_agent.wait_for_otlp_requests("/v1/traces"), "DD_SDK_MODE=otel didn't export traces over OTLP"
        with pytest.raises(ValueError):
            test_agent.wait_for_num_otlp_metrics(num=1)

    @pytest.mark.parametrize("library_env", [{**OTEL_MODE_ENV, "DD_LOGS_OTEL_ENABLED": "false"}])
    @pytest.mark.usefixtures("otlp_endpoints")
    def test_explicit_logs_setting_takes_precedence(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        with test_library as library:
            assert library.create_logger(LOGGER, LogLevel.INFO)
            assert library.write_log(LOGGER, LogLevel.INFO, LOG_MESSAGE)
            _emit_span(library)

        # Control: the mode still exports traces over OTLP, so it isn't ignored
        assert test_agent.wait_for_otlp_requests("/v1/traces"), "DD_SDK_MODE=otel didn't export traces over OTLP"
        with pytest.raises(ValueError):
            test_agent.wait_for_num_log_payloads(1)

    @pytest.mark.parametrize("library_env", [{**OTEL_MODE_ENV, "OTEL_TRACES_EXPORTER": "none"}])
    @pytest.mark.usefixtures("otlp_endpoints")
    def test_explicit_traces_exporter_takes_precedence(
        self, test_agent: TestAgentAPI, test_library: APMLibrary
    ) -> None:
        # OTEL_TRACES_EXPORTER=none disables trace export, so neither protocol sends the span
        with test_library as library:
            _emit_span(library)
            _emit_log(library)

        # Control: the mode still exports OpenTelemetry logs, so it isn't ignored
        assert find_log_record(test_agent.wait_for_num_log_payloads(1), LOGGER, LOG_MESSAGE) is not None
        with pytest.raises(ValueError):
            test_agent.wait_for_num_traces(num=1)
        assert not test_agent.wait_for_otlp_requests("/v1/traces", timeout=1)

    # OTEL_SDK_DISABLED=true turns off OpenTelemetry mode for every signal, and maps to DD_TRACE_ENABLED=false.
    # DD_SDK_MODE=otel doesn't turn them back on. An SDK that ignores DD_SDK_MODE would pass these tests, so they first
    # check that the SDK supports it.
    @pytest.mark.parametrize("library_env", [{**OTEL_MODE_ENV, "OTEL_SDK_DISABLED": "true", "DD_TRACE_ENABLED": None}])
    @pytest.mark.usefixtures("otlp_endpoints")
    def test_otel_sdk_disabled_disables_tracing(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        with test_library as library:
            _assert_sdk_mode_supported(test_agent)
            _emit_span(library)

        with pytest.raises(ValueError):
            test_agent.wait_for_num_traces(num=1)
        assert not test_agent.wait_for_otlp_requests("/v1/traces", timeout=1)

    @pytest.mark.parametrize("library_env", [{**OTEL_MODE_ENV, "OTEL_SDK_DISABLED": "true"}])
    @pytest.mark.usefixtures("otlp_endpoints")
    def test_otel_sdk_disabled_disables_otel_metrics(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        with test_library as library:
            _assert_sdk_mode_supported(test_agent)
            generate_default_counter_data_point(library, COUNTER)

        with pytest.raises(ValueError):
            test_agent.wait_for_num_otlp_metrics(num=1)

    @pytest.mark.parametrize("library_env", [{**OTEL_MODE_ENV, "OTEL_SDK_DISABLED": "true"}])
    @pytest.mark.usefixtures("otlp_endpoints")
    def test_otel_sdk_disabled_disables_otel_logs(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        with test_library as library:
            _assert_sdk_mode_supported(test_agent)
            _emit_log(library)

        with pytest.raises(ValueError):
            test_agent.wait_for_num_log_payloads(1)

    # DD_TRACE_ENABLED=true turns tracing back on after OTEL_SDK_DISABLED=true, but not the OpenTelemetry tracing API,
    # metrics and logs. The mode still sets the defaults of the trace exporter and semantics.
    @pytest.mark.parametrize("library_env", [{**OTEL_SDK_DISABLED_TRACE_ENABLED_ENV}])
    @pytest.mark.usefixtures("otlp_endpoints")
    def test_otel_sdk_disabled_with_trace_enabled_exports_otel_traces(
        self, test_agent: TestAgentAPI, test_library: APMLibrary
    ) -> None:
        with test_library as library:
            _emit_span(library)

        assert _exported_semantics(test_agent) == {"otel"}, (
            "DD_SDK_MODE=otel didn't apply OpenTelemetry semantics with OTEL_SDK_DISABLED=true and DD_TRACE_ENABLED=true"
        )

    @pytest.mark.parametrize("library_env", [{**OTEL_SDK_DISABLED_TRACE_ENABLED_ENV}])
    @pytest.mark.usefixtures("otlp_endpoints")
    def test_otel_sdk_disabled_with_trace_enabled_disables_otel_tracing_api(
        self, test_agent: TestAgentAPI, test_library: APMLibrary
    ) -> None:
        # The Datadog span comes last, so an OpenTelemetry span would be exported with it or before it
        with test_library as library:
            _emit_otel_span(library)
            _emit_span(library)

        apis = _exported_span_apis(test_agent)
        # Control: tracing is back on, over OTLP
        assert "datadog" in apis, "DD_TRACE_ENABLED=true didn't export the Datadog span over OTLP"
        assert "otel" not in apis, "DD_TRACE_ENABLED=true turned the OpenTelemetry tracing API back on"

    @pytest.mark.parametrize("library_env", [{**OTEL_SDK_DISABLED_TRACE_ENABLED_ENV}])
    @pytest.mark.usefixtures("otlp_endpoints")
    def test_otel_sdk_disabled_with_trace_enabled_disables_otel_metrics_and_logs(
        self, test_agent: TestAgentAPI, test_library: APMLibrary
    ) -> None:
        with test_library as library:
            generate_default_counter_data_point(library, COUNTER)
            _emit_log(library)
            _emit_span(library)

        # Control: tracing is back on, over OTLP
        assert test_agent.wait_for_otlp_requests("/v1/traces"), "DD_TRACE_ENABLED=true didn't export traces over OTLP"
        with pytest.raises(ValueError):
            test_agent.wait_for_num_otlp_metrics(num=1)
        with pytest.raises(ValueError):
            test_agent.wait_for_num_log_payloads(1)

    @pytest.mark.parametrize(
        "library_env", [{**OTEL_SDK_DISABLED_TRACE_ENABLED_ENV, "DD_TRACE_LOG_DIRECTORY": LOG_DIRECTORY}]
    )
    @pytest.mark.usefixtures("otlp_endpoints")
    def test_otel_sdk_disabled_with_trace_enabled_logs_misconfiguration_warning(self, test_library: APMLibrary) -> None:
        with test_library as library:
            # Startup diagnostics can follow an asynchronous agent ping. One flushed span and a bounded wait allow
            # the warning to arrive.
            _emit_span(library)
            deadline = time.monotonic() + 5
            while True:
                logs = get_tracer_logs(library, dotnet_log_directory=LOG_DIRECTORY)
                if _has_trace_enabled_misconfiguration_warning(library.lang, logs):
                    return
                assert time.monotonic() < deadline, (
                    "No warning that OTEL_SDK_DISABLED=true and DD_TRACE_ENABLED=true are set together, which says that"
                    f" traces are exported over OTLP with OpenTelemetry semantics:\n{logs}"
                )
                time.sleep(0.1)

    @pytest.mark.parametrize("library_env", [{**OTEL_MODE_ENV, "DD_TRACE_AGENT_PROTOCOL_VERSION": "0.4"}])
    @pytest.mark.usefixtures("otlp_endpoints")
    def test_otel_mode_takes_precedence_over_agent_protocol_version(
        self, test_agent: TestAgentAPI, test_library: APMLibrary
    ) -> None:
        with test_library as library:
            _assert_agent_protocol_version_supported(test_agent)
            _emit_span(library)

        assert test_agent.wait_for_otlp_requests("/v1/traces"), (
            "DD_TRACE_AGENT_PROTOCOL_VERSION turned off the OTLP export that DD_SDK_MODE=otel enables"
        )

    @pytest.mark.parametrize(
        "library_env",
        [{**OTEL_MODE_ENV, "DD_TRACE_AGENT_PROTOCOL_VERSION": "0.4", "DD_TRACE_LOG_DIRECTORY": LOG_DIRECTORY}],
    )
    @pytest.mark.usefixtures("otlp_endpoints")
    def test_agent_protocol_version_logs_misconfiguration_warning(self, test_library: APMLibrary) -> None:
        with test_library as library:
            # Startup diagnostics can follow an asynchronous agent ping. One flushed span and a bounded wait allow
            # the warning to arrive.
            _emit_span(library)
            deadline = time.monotonic() + 5
            while True:
                logs = get_tracer_logs(library, dotnet_log_directory=LOG_DIRECTORY)
                if _has_agent_protocol_version_warning(library.lang, logs):
                    return
                assert time.monotonic() < deadline, (
                    f"No warning that DD_SDK_MODE=otel and DD_TRACE_AGENT_PROTOCOL_VERSION are set together:\n{logs}"
                )
                time.sleep(0.1)

    @pytest.mark.parametrize("library_env", [{**OTEL_MODE_ENV, "DD_TRACE_AGENT_PROTOCOL_VERSION": "0.4"}])
    @pytest.mark.usefixtures("otlp_endpoints")
    def test_agent_protocol_version_reports_configuration_error(
        self, test_agent: TestAgentAPI, test_library: APMLibrary
    ) -> None:
        with test_library:
            configurations = _telemetry_configurations(test_agent)

        entries = configurations.get("DD_TRACE_AGENT_PROTOCOL_VERSION")
        assert entries, "DD_TRACE_AGENT_PROTOCOL_VERSION isn't in the configuration telemetry"
        assert _has_configuration_error(entries[0]), (
            f"DD_TRACE_AGENT_PROTOCOL_VERSION is reported without an error while DD_SDK_MODE=otel: {entries[0]}"
        )

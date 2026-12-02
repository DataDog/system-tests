import base64
from collections.abc import Callable
import json
import re
import time
from typing import Any, Final

from google.protobuf.json_format import MessageToDict
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from utils import pytest

from utils import context

from tests.parametric.conftest import APMLibrary
from utils.docker_fixtures import TestAgentAPI
from utils.docker_fixtures._test_agent import AgentRequest
from utils.docker_fixtures.parametric import LogLevel


BLRP_LIBRARY_ENV: Final = {
    "DD_LOGS_OTEL_ENABLED": "true",
    "DD_LOGS_OTEL_INTERVAL": None,
    "DD_LOGS_OTEL_TIMEOUT": None,
    "DD_LOGS_OTEL_QUEUE_SIZE": None,
    "DD_LOGS_OTEL_BATCH_SIZE": None,
    "OTEL_BLRP_SCHEDULE_DELAY": None,
    "OTEL_BLRP_EXPORT_TIMEOUT": None,
    "OTEL_BLRP_MAX_QUEUE_SIZE": None,
    "OTEL_BLRP_MAX_EXPORT_BATCH_SIZE": None,
}

# Telemetry reports configured values, including rejected ones. These keys
# expose the values the logs batch processor actually uses.
BLRP_EFFECTIVE_CONFIG_KEYS: Final = {
    "OTEL_BLRP_SCHEDULE_DELAY": "otel_blrp_schedule_delay_ms",
    "OTEL_BLRP_EXPORT_TIMEOUT": "otel_blrp_export_timeout_ms",
    "OTEL_BLRP_MAX_QUEUE_SIZE": "otel_blrp_max_queue_size",
    "OTEL_BLRP_MAX_EXPORT_BATCH_SIZE": "otel_blrp_max_export_batch_size",
}

TEST_LOGGER_NAME: Final = "blrp_configuration"
TEST_LOG_MESSAGE: Final = "blrp_configuration"


# Trace export tests create their span with one of these, set as the `emit_span` of the test class: the Datadog API,
# or the OpenTelemetry API in their `_Otel_API` subclass. Both return whether the flush succeeded.
SpanEmitter = Callable[[APMLibrary, str], bool]


def emit_datadog_span(library: APMLibrary, name: str) -> bool:
    with library.dd_start_span(name=name):
        pass
    return library.dd_flush()


def emit_otel_span(library: APMLibrary, name: str) -> bool:
    with library.otel_start_span(name):
        pass
    return library.otel_flush(1)


def has_warning_for_value(language: str, logs: str, value: str) -> bool:
    for raw_line in logs.splitlines():
        line = re.sub(r"\x1b\[[0-9;]*m", "", raw_line).strip()
        if value not in line:
            continue
        json_start = re.search(r'[\[{]\s*"', line)
        levels = r"WARN(?:ING)?|WRN|DEBUG|DBG|INFO|INF|ERROR|ERR|TRACE|TRC|FATAL|CRITICAL"
        level = re.search(
            rf"(?<![\w.])(?:{levels})(?=[\s:\]])|(?<=\[)(?i:{levels})(?=\])|^(?i:{levels})(?=[:\s])",
            line,
        )
        if level is not None:
            # Ignore levels inside JSON echoes. Real warning messages may contain JSON.
            if json_start is not None and json_start.start() < level.start():
                continue
            # The first level wins, so an INFO/DEBUG echo of a warning cannot pass.
            if level.group().lower() in {"warn", "warning", "wrn"} and value in line[level.end() :]:
                return True
        elif (
            language in {"nodejs", "python"}
            and json_start is None
            and re.search(
                r"\b(?:invalid|unknown|unsupported|not supported|not registered|warning)\b", line, re.IGNORECASE
            )
        ):
            # These SDKs can print warnings without a level prefix. Require a
            # diagnostic containing the test value without fixing its wording.
            return True
    return False


def assert_blrp_configuration(test_library: APMLibrary, variable_name: str, expected_value: int) -> None:
    with test_library as library:
        library.create_logger(TEST_LOGGER_NAME, LogLevel.INFO)
        library.write_log(TEST_LOGGER_NAME, LogLevel.INFO, TEST_LOG_MESSAGE)
        config = library.config()

    key = BLRP_EFFECTIVE_CONFIG_KEYS[variable_name]
    value = config[key]
    assert value is not None, f"No effective BLRP configuration '{key}'"
    assert int(value) == expected_value


def wait_for_otlp_export_requests(test_agent: TestAgentAPI, signal: str, timeout: float = 5) -> list[AgentRequest]:
    """OTLP export requests for a signal, waiting up to `timeout` seconds for the first one.

    A flush can return before the exporter delivers its request, so a single read is racy.
    An empty list means nothing was exported within the timeout.
    """
    deadline = time.monotonic() + timeout
    while True:
        requests = [request for request in test_agent.requests() if request["url"].endswith(f"/v1/{signal}")]
        if requests or time.monotonic() > deadline:
            return requests
        time.sleep(0.1)


# A protocol test input: a literal value, or a function of (signal, SDK default)
# for inputs that depend on the default, which is only known once observed.
ProtocolInput = str | Callable[[str, str], str] | None


def sdk_default(signal: str, default: str) -> str:  # noqa: ARG001
    return default


def sdk_non_default(signal: str, default: str) -> str:
    """A transport supported by this SDK and distinguishable from its default."""
    if default == "grpc":
        return "http/protobuf"
    # These SDKs do not implement a gRPC exporter for the signal.
    if context.library == "nodejs" or (context.library == "php" and signal == "logs"):
        return "http/json"
    return "grpc"


def resolve_protocol(value: ProtocolInput, signal: str, default_protocol: Callable[[str], str]) -> str | None:
    return value(signal, default_protocol(signal)) if callable(value) else value


def expected_protocol(
    generic_protocol: ProtocolInput, protocol: ProtocolInput, signal: str, default_protocol: Callable[[str], str]
) -> str:
    generic_protocol = resolve_protocol(generic_protocol, signal, default_protocol)
    protocol = resolve_protocol(protocol, signal, default_protocol)
    if generic_protocol and not protocol:
        return generic_protocol
    if protocol and protocol != "unsupported":
        return protocol.lower()
    return default_protocol(signal)


# OTEP 235 consistent probability sampling: the `ot` member of the W3C tracestate records the rejection threshold
# (`th`) of a probability sampling decision and, optionally, its randomness (`rv`), both on 56 bits.
OTEP_235_THRESHOLD_RANGE: Final = 1 << 56


def otel_tracestate_fields(trace_state: str) -> dict[str, str]:
    """The fields of the `ot` member of a tracestate header value: "ot=rv:...;th:c,dd=..." gives {"rv": ..., "th": "c"}"""
    for member in trace_state.split(","):
        key, _, value = member.strip().partition("=")
        if key == "ot":
            return {name: field for name, _, field in (item.partition(":") for item in value.split(";") if item)}
    return {}


def assert_probability_recorded(
    library: APMLibrary, span_name: str, expected_ratio: float, max_spans: int = 100
) -> None:
    """Check the `ot.th` recorded on a root span created with the OpenTelemetry API.

    `th` must encode (1 - ratio) * 2**56, to the precision it is written with (up to 14 hex digits, trailing zeros
    removed), and the decision must match it: sampled when the randomness (`rv`, or the lower 56 bits of the trace id)
    is at least `th`. The specification only requires `th` on sampled spans, so root spans are created until one has
    `th` or is sampled, up to max_spans of them. Datadog libraries record `th` on every probabilistic decision, sampled
    or not, so their first span is enough.
    """
    for _ in range(max_spans):
        with library.otel_start_span(span_name) as span:
            pass
        context = span.span_context()
        fields = otel_tracestate_fields(context["trace_state"])
        sampled = bool(int(context["trace_flags"], 16) & 0x01)
        if "th" in fields or sampled:
            break
    assert "th" in fields or sampled, f"None of {max_spans} root spans was sampled or had ot.th"
    assert "th" in fields, f"No ot.th on the sampled span, tracestate: {context['trace_state']!r}"

    threshold = int(fields["th"].ljust(14, "0"), 16)
    probability = 1 - threshold / OTEP_235_THRESHOLD_RANGE
    # Half a unit of the last written hex digit, plus a margin for the float arithmetic
    tolerance = 16 ** -len(fields["th"]) / 2 + 1e-12
    assert abs(probability - expected_ratio) <= tolerance, (
        f"th:{fields['th']} encodes a probability of {probability}, expected {expected_ratio}"
    )

    if "rv" in fields:
        randomness = int(fields["rv"], 16)
    else:
        randomness = int(context["trace_id"], 16) & (OTEP_235_THRESHOLD_RANGE - 1)
    assert sampled == (randomness >= threshold), f"sampled={sampled} does not match ot fields {fields}"


# Shared OTLP metric payload assertions and instrument defaults.
EXPECTED_TAGS = [("foo", "bar1"), ("baz", "qux1")]

DEFAULT_METER_NAME = "parametric-api"
DEFAULT_METER_VERSION = "1.0.0"
# schema_url is not supported by .NET's System.Diagnostics.Metrics API
DEFAULT_SCHEMA_URL = "https://opentelemetry.io/schemas/1.21.0"

DEFAULT_INSTRUMENT_UNIT = "triggers"
DEFAULT_INSTRUMENT_DESCRIPTION = "test_description"
DEFAULT_EXPLICIT_BUCKET_BOUNDARIES = [
    0.0,
    5.0,
    10.0,
    25.0,
    50.0,
    75.0,
    100.0,
    250.0,
    500.0,
    750.0,
    1000.0,
    2500.0,
    5000.0,
    7500.0,
    10000.0,
]

DEFAULT_SCOPE_ATTRIBUTES = {"scope.attr": "scope.value"}
DEFAULT_MEASUREMENT_ATTRIBUTES = {"test_attr": "test_value"}
NON_DEFAULT_MEASUREMENT_ATTRIBUTES = {"test_attr": "non_default_value"}

# Define common default environment variables to support the OpenTelemetry Metrics API feature:
#   DD_METRICS_OTEL_ENABLED=true is required in some tracers (.NET, Python?)
#   CORECLR_ENABLE_PROFILING=1 is required in .NET to enable auto-instrumentation
DEFAULT_ENVVARS = {
    "DD_METRICS_OTEL_ENABLED": "true",
    "DD_RUNTIME_METRICS_ENABLED": "false",  # Prevent runtime metrics (System.Runtime, Microsoft.AspNetCore.*) from leaking into custom metric tests
    "OTEL_METRIC_EXPORT_INTERVAL": "60000",  # Mitigate test flake by increasing the interval so that the only time new metrics are exported are when we manually flush them
    "CORECLR_ENABLE_PROFILING": "1",
}


def generate_default_counter_data_point(test_library: APMLibrary, instrument_name: str) -> None:
    test_library.otel_get_meter(DEFAULT_METER_NAME, DEFAULT_METER_VERSION, DEFAULT_SCHEMA_URL, DEFAULT_SCOPE_ATTRIBUTES)
    test_library.otel_metrics_force_flush()
    test_library.otel_create_counter(
        DEFAULT_METER_NAME, instrument_name, DEFAULT_INSTRUMENT_UNIT, DEFAULT_INSTRUMENT_DESCRIPTION
    )
    test_library.otel_counter_add(
        DEFAULT_METER_NAME,
        instrument_name,
        DEFAULT_INSTRUMENT_UNIT,
        DEFAULT_INSTRUMENT_DESCRIPTION,
        42,
        DEFAULT_MEASUREMENT_ATTRIBUTES,
    )
    test_library.otel_metrics_force_flush()


def assert_metric_info(metric: dict[str, Any], name: str, unit: str, description: str) -> None:
    assert metric["name"] == name
    assert metric["unit"] == unit
    assert metric["description"] == description


def assert_sum_aggregation(
    sum_aggregation: dict[str, Any],
    aggregation_temporality: str,
    *,
    is_monotonic: bool,
    value: int,
    attributes: dict[str, str],
) -> None:
    assert sum_aggregation["aggregation_temporality"].casefold() == aggregation_temporality.casefold()
    assert sum_aggregation["is_monotonic"] if is_monotonic else not sum_aggregation.get("is_monotonic")

    for sum_data_point in sum_aggregation["data_points"]:
        if attributes == {item["key"]: item["value"]["string_value"] for item in sum_data_point["attributes"]}:
            if "as_double" in sum_data_point:
                actual_value = sum_data_point["as_double"]
            elif "as_int" in sum_data_point:
                actual_value = int(sum_data_point["as_int"])
            else:
                actual_value = None
            assert actual_value == value
            assert (
                attributes.items()
                == {item["key"]: item["value"]["string_value"] for item in sum_data_point["attributes"]}.items()
            )
            assert "time_unix_nano" in sum_data_point
            return

    pytest.fail(f"Sum data point with attributes {attributes} not found in {sum_aggregation['data_points']}")


def assert_gauge_aggregation(gauge_aggregation: dict[str, Any], value: int, attributes: dict[str, str]) -> None:
    for gauge_data_point in gauge_aggregation["data_points"]:
        if attributes == {item["key"]: item["value"]["string_value"] for item in gauge_data_point["attributes"]}:
            if "as_double" in gauge_data_point:
                actual_value = gauge_data_point["as_double"]
            elif "as_int" in gauge_data_point:
                actual_value = int(gauge_data_point["as_int"])
            else:
                actual_value = None
            assert actual_value == value
            assert "time_unix_nano" in gauge_data_point
            return

    pytest.fail(f"Sum data point with attributes {attributes} not found in {gauge_aggregation['data_points']}")


def assert_histogram_aggregation(
    histogram_aggregation: dict[str, Any],
    histogram_temporality: str,
    count: int,
    sum_value: int,
    min_value: int,
    max_value: int,
    bucket_boundaries: list[float],
    bucket_counts: list[int],
    attributes: dict[str, str],
) -> None:
    aggregation_temporality = str(histogram_aggregation["aggregation_temporality"])
    assert aggregation_temporality.casefold() == histogram_temporality.casefold()

    assert isinstance(histogram_aggregation["data_points"], list)
    data_points: list[dict[str, Any]] = histogram_aggregation["data_points"]
    for histogram_data_point in data_points:
        if attributes == {item["key"]: item["value"]["string_value"] for item in histogram_data_point["attributes"]}:
            assert int(histogram_data_point["count"]) == count
            assert histogram_data_point["sum"] == sum_value
            assert histogram_data_point["min"] == min_value
            assert histogram_data_point["max"] == max_value
            assert_histogram_buckets(histogram_data_point, bucket_boundaries, bucket_counts)
            assert "time_unix_nano" in histogram_data_point
            return

    pytest.fail(f"Sum data point with attributes {attributes} not found in {histogram_aggregation['data_points']}")


def assert_histogram_buckets(
    histogram_data_point: dict[str, Any],
    bucket_bounds: list[float],
    bucket_counts: list[int],
) -> None:
    actual_bounds = histogram_data_point["explicit_bounds"]
    actual_counts = [int(c) for c in histogram_data_point["bucket_counts"]]
    if len(bucket_bounds) == 0:
        # only time we expect boundaries and counts to have the same length
        assert bucket_counts == []
        assert actual_bounds == []
        assert actual_counts == []
        return
    # otherwise we expect counts for every boundary plus an overflow count
    # (some empty buckets may be collapsed into one on languages like Java)
    assert len(bucket_counts) == len(bucket_bounds) + 1
    assert len(actual_counts) == len(actual_bounds) + 1
    idx = 0
    last_collapsed_bound = None
    for expected_bound, expected_count in zip(bucket_bounds, bucket_counts, strict=False):
        if idx < len(actual_bounds) and actual_bounds[idx] == expected_bound and actual_counts[idx] == expected_count:
            # actual boundary and count are aligned with expectations
            last_collapsed_bound = None
            idx += 1
        elif expected_count == 0:
            # tolerate collapsing series of empty buckets into one (using the last boundary)
            last_collapsed_bound = expected_bound
        else:
            if last_collapsed_bound is not None:
                # preceding empty buckets collapsed before non-empty bucket
                assert actual_bounds[idx] == last_collapsed_bound
                assert actual_counts[idx] == 0
                idx += 1
            last_collapsed_bound = None
            assert actual_bounds[idx] == expected_bound
            assert actual_counts[idx] == expected_count
            idx += 1
    if last_collapsed_bound is not None:
        if bucket_counts[-1] == 0:
            # expect trailing empty buckets to be collapsed into overflow bucket
            assert actual_counts[-1] == 0
        else:
            # preceding empty buckets collapsed before non-empty overflow bucket
            assert actual_bounds[idx] == last_collapsed_bound
            assert actual_counts[idx] == 0
            idx += 1
    assert idx == len(actual_bounds), f"unexpected extra buckets: {actual_bounds[idx:]}"
    # check the overflow bucket count matches (its boundary is never exported)
    assert actual_counts[-1] == bucket_counts[-1]


def find_metric_by_name(scope_metric: dict[str, Any], name: str) -> dict[str, Any]:
    for metric in scope_metric["metrics"]:
        if metric["name"] == name:
            return metric
    raise ValueError(f"Metric with name {name} not found")


def get_expected_bucket_counts(entries: list[int], bucket_boundaries: list[float]) -> list[int]:
    bucket_counts = [0] * (len(bucket_boundaries) + 1)
    for entry in entries:
        for i in range(len(bucket_boundaries)):
            if entry <= bucket_boundaries[i]:
                bucket_counts[i] += 1
                break
        else:
            bucket_counts[-1] += 1
    return bucket_counts


# Spans exported over OTLP to the test agent, for the tests that create them with the OpenTelemetry API. They read the
# exported OTLP spans, not Datadog-format traces, so that they also run against libraries that only export OTLP.

OTLP_TRACES_ENVIRONMENT: Final = {
    # Datadog libraries export OpenTelemetry API spans over OTLP only with these. The upstream SDK ignores them.
    "DD_TRACE_OTEL_ENABLED": "true",
    "DD_TRACE_OTEL_SEMANTICS_ENABLED": "true",
    "OTEL_TRACES_EXPORTER": "otlp",
    "OTEL_EXPORTER_OTLP_TRACES_PROTOCOL": "http/protobuf",
}


def otlp_traces_environment(test_agent: TestAgentAPI, otlp_http_port: int) -> dict[str, str]:
    """The environment exporting spans over OTLP to the test agent (otlp_http_port: test_agent_otlp_http_port)"""
    endpoint = f"http://{test_agent.container_name}:{otlp_http_port}/v1/traces"
    return {**OTLP_TRACES_ENVIRONMENT, "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": endpoint}


def otlp_trace_payloads(test_agent: TestAgentAPI) -> list[dict[str, Any]]:
    """Decoded bodies of the OTLP trace requests (/v1/traces) received by the test agent.

    http/json and http/protobuf bodies are decoded to the same camelCase shape (resourceSpans, scopeSpans...).
    """
    payloads: list[dict[str, Any]] = []
    for request in test_agent.otlp_requests():
        if not request["url"].endswith("/v1/traces"):
            continue
        body = base64.b64decode(request["body"])
        headers = {name.lower(): value for name, value in request["headers"].items()}
        if "json" in headers.get("content-type", ""):
            payloads.append(json.loads(body))
        else:
            payloads.append(MessageToDict(ExportTraceServiceRequest.FromString(body)))
    return payloads


def otlp_attributes(attributes: list[dict[str, Any]]) -> dict[str, Any]:
    """OTLP key/value attributes as a dict of their values ({"stringValue": "x"} becomes "x")"""
    return {attribute["key"]: next(iter(attribute.get("value", {}).values()), None) for attribute in attributes}


def otlp_exported_spans(test_agent: TestAgentAPI) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Every exported span, with the attributes of its resource: [(resource attributes, span), ...]"""
    spans: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for payload in otlp_trace_payloads(test_agent):
        for resource_spans in payload.get("resourceSpans", []):
            resource = otlp_attributes(resource_spans.get("resource", {}).get("attributes", []))
            for scope_spans in resource_spans.get("scopeSpans", []):
                spans.extend((resource, span) for span in scope_spans.get("spans", []))
    return spans


def wait_for_otlp_span(
    test_agent: TestAgentAPI, name: str, timeout: float = 5
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """The first exported span with this name, with its resource attributes, waiting up to timeout seconds.

    None means that no such span was exported within the timeout.
    """
    deadline = time.monotonic() + timeout
    while True:
        for resource, span in otlp_exported_spans(test_agent):
            if span.get("name") == name:
                return resource, span
        if time.monotonic() > deadline:
            return None
        time.sleep(0.1)

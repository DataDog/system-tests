from typing import TYPE_CHECKING, Literal

from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsPartialSuccess,
    ExportLogsServiceRequest,
    ExportLogsServiceResponse,
)
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsPartialSuccess,
    ExportMetricsServiceRequest,
    ExportMetricsServiceResponse,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTracePartialSuccess,
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
from opentelemetry.proto.logs.v1.logs_pb2 import LogRecord, ResourceLogs, ScopeLogs
from opentelemetry.proto.metrics.v1.metrics_pb2 import Metric, ResourceMetrics, ScopeMetrics
from opentelemetry.proto.trace.v1.trace_pb2 import ResourceSpans, ScopeSpans, Span

from utils import scenarios
from utils.proxy._deserializer import deserialize_http_message

if TYPE_CHECKING:
    from utils.proxy._deserializer import Interface

PROTOBUF = [("Content-Type", "application/x-protobuf")]


def _deserialize(
    path: str, content: bytes, interface: "Interface", key: Literal["request", "response"] = "request"
) -> object:
    message = {"headers": PROTOBUF, "status_code": 200}
    return deserialize_http_message(path, message, content, interface, key, None)


def _trace_request() -> bytes:
    span = Span(name="GET /", attributes=[KeyValue(key="http.method", value=AnyValue(string_value="GET"))])
    return ExportTraceServiceRequest(
        resource_spans=[ResourceSpans(scope_spans=[ScopeSpans(spans=[span])])]
    ).SerializeToString()


@scenarios.test_the_test
def test_otlp_requests_are_recognised_by_interface_without_any_header():
    # as in production, OTLP exporters send no header telling it's OTLP: every proxy OTLP port records it as
    # open_telemetry, whatever the path an exporter is configured with
    for path in ("/v1/traces", "/custom/prefix/v1/traces"):
        result = _deserialize(path, _trace_request(), "open_telemetry")
        assert isinstance(result, dict)
        (span,) = result["resourceSpans"][0]["scopeSpans"][0]["spans"]
        # traces are flattened, like the JSON ones
        assert span["attributes"] == {"http.method": "GET"}

    metrics = ExportMetricsServiceRequest(
        resource_metrics=[ResourceMetrics(scope_metrics=[ScopeMetrics(metrics=[Metric(name="requests")])])]
    )
    result = _deserialize("/v1/metrics", metrics.SerializeToString(), "open_telemetry")
    assert result == {"resourceMetrics": [{"scopeMetrics": [{"metrics": [{"name": "requests"}]}]}]}

    logs = ExportLogsServiceRequest(
        resource_logs=[ResourceLogs(scope_logs=[ScopeLogs(log_records=[LogRecord(severity_text="INFO")])])]
    )
    result = _deserialize("/v1/logs", logs.SerializeToString(), "open_telemetry")
    assert result == {"resourceLogs": [{"scopeLogs": [{"logRecords": [{"severityText": "INFO"}]}]}]}


@scenarios.test_the_test
def test_otlp_responses_are_deserialized_as_responses():
    partial = ExportTraceServiceResponse(partial_success=ExportTracePartialSuccess(rejected_spans=2))
    result = _deserialize("/v1/traces", partial.SerializeToString(), "open_telemetry", key="response")
    assert result == {"partialSuccess": {"rejectedSpans": "2"}}

    # a non-empty body: an empty message serializes to no content, which is never deserialized
    metrics = ExportMetricsServiceResponse(partial_success=ExportMetricsPartialSuccess(rejected_data_points=3))
    result = _deserialize("/v1/metrics", metrics.SerializeToString(), "open_telemetry", key="response")
    assert result == {"partialSuccess": {"rejectedDataPoints": "3"}}

    logs = ExportLogsServiceResponse(partial_success=ExportLogsPartialSuccess(rejected_log_records=4))
    result = _deserialize("/v1/logs", logs.SerializeToString(), "open_telemetry", key="response")
    assert result == {"partialSuccess": {"rejectedLogRecords": "4"}}


@scenarios.test_the_test
def test_the_mocked_backend_deserializes_the_agentless_otlp_intake():
    # the mocked backend records as agent: only the standard OTLP paths of the intake are OTLP there
    result = _deserialize("/v1/traces", _trace_request(), "agent")
    assert isinstance(result, dict)
    assert result["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["name"] == "GET /"

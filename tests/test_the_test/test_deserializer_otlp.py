from typing import Literal

from google.protobuf.message import Message
from opentelemetry.proto.collector.logs.v1 import logs_service_pb2 as logs
from opentelemetry.proto.collector.metrics.v1 import metrics_service_pb2 as metrics
from opentelemetry.proto.collector.trace.v1 import trace_service_pb2 as traces
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
from opentelemetry.proto.trace.v1.trace_pb2 import ResourceSpans, ScopeSpans, Span

from utils import pytest, scenarios
from utils.proxy._deserializer import deserialize_http_message

SPAN = Span(name="GET /", attributes=[KeyValue(key="http.method", value=AnyValue(string_value="GET"))])
ONE_EMPTY_RESOURCE = b"\n\x00"
"""An Export*ServiceRequest with one empty resource: an empty message has no content, and is never deserialized"""


@scenarios.test_the_test
@pytest.mark.parametrize(
    ("path", "key", "message", "expected"),
    [
        # any path an exporter is configured with; traces are flattened, like the JSON ones
        (
            "/prefix/v1/traces",
            "request",
            traces.ExportTraceServiceRequest(resource_spans=[ResourceSpans(scope_spans=[ScopeSpans(spans=[SPAN])])]),
            {"resourceSpans": [{"scopeSpans": [{"spans": [{"name": "GET /", "attributes": {"http.method": "GET"}}]}]}]},
        ),
        (
            "/v1/metrics",
            "request",
            metrics.ExportMetricsServiceRequest.FromString(ONE_EMPTY_RESOURCE),
            {"resourceMetrics": [{}]},
        ),
        ("/v1/logs", "request", logs.ExportLogsServiceRequest.FromString(ONE_EMPTY_RESOURCE), {"resourceLogs": [{}]}),
        (
            "/v1/traces",
            "response",
            traces.ExportTraceServiceResponse(partial_success=traces.ExportTracePartialSuccess(rejected_spans=2)),
            {"partialSuccess": {"rejectedSpans": "2"}},
        ),
        (
            "/v1/metrics",
            "response",
            metrics.ExportMetricsServiceResponse(
                partial_success=metrics.ExportMetricsPartialSuccess(rejected_data_points=3)
            ),
            {"partialSuccess": {"rejectedDataPoints": "3"}},
        ),
    ],
)
def test_otlp_is_decoded_by_interface_without_any_header(
    path: str, key: Literal["request", "response"], message: Message, expected: dict
):
    # as in production, nothing in an OTLP request says it is one: every proxy OTLP port records as open_telemetry
    data = {"headers": [("Content-Type", "application/x-protobuf")], "status_code": 200}

    assert deserialize_http_message(path, data, message.SerializeToString(), "open_telemetry", key, None) == expected


@scenarios.test_the_test
def test_otlp_trace_preserves_bytes_value_carrier_distinct_from_string_value() -> None:
    span = Span(
        name="GET /waf",
        attributes=[
            KeyValue(key="appsec", value=AnyValue(bytes_value=b"\x80")),
            KeyValue(key="appsec_as_string", value=AnyValue(string_value="gA==")),
        ],
    )
    message = traces.ExportTraceServiceRequest(resource_spans=[ResourceSpans(scope_spans=[ScopeSpans(spans=[span])])])
    data = {"headers": [("Content-Type", "application/x-protobuf")], "status_code": 200}

    decoded = deserialize_http_message("/v1/traces", data, message.SerializeToString(), "agent", "request", None)
    attrs = decoded["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["attributes"]
    assert attrs["appsec"] == {"bytesValue": "gA=="}
    assert attrs["appsec_as_string"] == "gA=="

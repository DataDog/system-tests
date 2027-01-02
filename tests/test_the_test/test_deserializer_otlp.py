import json
from typing import Any, Literal

from google.protobuf.internal import wire_format
from google.protobuf.message import Message
from opentelemetry.proto.collector.logs.v1 import logs_service_pb2 as logs
from opentelemetry.proto.collector.metrics.v1 import metrics_service_pb2 as metrics
from opentelemetry.proto.collector.trace.v1 import trace_service_pb2 as traces
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
from opentelemetry.proto.trace.v1.trace_pb2 import ResourceSpans, ScopeSpans, Span

from utils import pytest, scenarios
from utils.proxy._deserializer import deserialize_http_message
from utils.proxy.traces.otlp_v1 import preserve_otlp_span_type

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


def _encode_varint(value: int) -> bytes:
    out = bytearray()
    while value >= 0x80:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def _encode_span_type_field(value: bytes) -> bytes:
    """Encode opentelemetry.proto.trace.v1.Span.type (field 17, wire type 2) in protobuf wire format."""
    tag = wire_format.PackTag(17, wire_format.WIRETYPE_LENGTH_DELIMITED)
    return _encode_varint(tag) + _encode_varint(len(value)) + value


def _span_with_type(span: Span, *span_types: bytes) -> Span:
    raw = span.SerializeToString() + b"".join(_encode_span_type_field(t) for t in span_types)
    return Span.FromString(raw)


@scenarios.test_the_test
def test_otlp_protobuf_preserves_span_type_field_17():
    server_span = _span_with_type(
        Span(
            name="GET /",
            kind=Span.SPAN_KIND_SERVER,
            attributes=[KeyValue(key="http.request.method", value=AnyValue(string_value="GET"))],
        ),
        b"http.server.request",
    )
    client_span = _span_with_type(Span(name="GET", kind=Span.SPAN_KIND_CLIENT), b"http.client.request")
    untyped_span = Span(name="internal", kind=Span.SPAN_KIND_INTERNAL)
    empty_type_span = _span_with_type(Span(name="empty-type"), b"")
    repeated_type_span = _span_with_type(Span(name="repeated"), b"http.client.request", b"http.server.request")

    message = traces.ExportTraceServiceRequest(
        resource_spans=[
            ResourceSpans(
                scope_spans=[
                    ScopeSpans(spans=[server_span, client_span, untyped_span, empty_type_span, repeated_type_span])
                ]
            )
        ]
    )
    data = {"headers": [("Content-Type", "application/x-protobuf")], "status_code": 200}

    decoded = deserialize_http_message(
        "/v1/traces", data, message.SerializeToString(), "open_telemetry", "request", None
    )
    spans = decoded["resourceSpans"][0]["scopeSpans"][0]["spans"]

    assert spans[0] == {
        "name": "GET /",
        "kind": Span.SPAN_KIND_SERVER,
        "attributes": {"http.request.method": "GET"},
        "type": "http.server.request",
    }
    assert spans[1] == {
        "name": "GET",
        "kind": Span.SPAN_KIND_CLIENT,
        "type": "http.client.request",
    }
    assert "type" not in spans[2]
    assert "type" not in spans[3]
    assert spans[4]["type"] == "http.server.request"


@scenarios.test_the_test
def test_otlp_protobuf_does_not_overwrite_existing_span_type():
    span = _span_with_type(Span(name="GET /"), b"http.client.request")
    message = traces.ExportTraceServiceRequest(resource_spans=[ResourceSpans(scope_spans=[ScopeSpans(spans=[span])])])
    content: dict[str, Any] = {
        "resourceSpans": [{"scopeSpans": [{"spans": [{"name": "GET /", "type": "http.server.request"}]}]}]
    }

    preserve_otlp_span_type(message, content)

    assert content["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["type"] == "http.server.request"


@scenarios.test_the_test
def test_otlp_json_preserves_span_type():
    payload = {
        "resourceSpans": [
            {
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "name": "GET /",
                                "kind": 2,
                                "type": "http.server.request",
                                "attributes": [{"key": "http.request.method", "value": {"stringValue": "GET"}}],
                            },
                            {
                                "name": "internal",
                                "kind": 1,
                            },
                        ]
                    }
                ]
            }
        ]
    }
    data = {"headers": [("Content-Type", "application/json")], "status_code": 200}

    decoded = deserialize_http_message(
        "/v1/traces", data, json.dumps(payload).encode("utf-8"), "open_telemetry", "request", None
    )
    spans = decoded["resourceSpans"][0]["scopeSpans"][0]["spans"]

    assert spans[0] == {
        "name": "GET /",
        "kind": 2,
        "type": "http.server.request",
        "attributes": {"http.request.method": "GET"},
    }
    assert "type" not in spans[1]

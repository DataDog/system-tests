# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2024 Datadog, Inc.

import re
from typing import Any

from tests.otel.utils import (
    FORWARD_RV,
    FORWARD_TH,
    FORWARD_TRACE_ID,
)
from utils import context, features, interfaces, scenarios, weblog
from utils._context._scenarios import EndToEndScenario
from utils.dd_constants import SpanKind, StatusCode
from utils.docker_fixtures.spec.tracecontext import Tracestate
from utils.interfaces._open_telemetry import is_otel_span_for_request, otlp_trace_id_to_hex


type OtelSpanRecord = tuple[Any, Any, Any]

# Must match DD_GIT_REPOSITORY_URL / DD_GIT_COMMIT_SHA in the APM_TRACING_OTLP scenario
GIT_REPOSITORY_URL = "https://github.com/DataDog/system-tests"
GIT_COMMIT_SHA = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"


def _server_span_by_request_id(data: list[OtelSpanRecord], request_id: str) -> OtelSpanRecord:
    matching_server_spans = []
    for entry in data:
        span = entry[2]
        if span.get("kind") == SpanKind.SERVER.value and is_otel_span_for_request(span, request_id):
            matching_server_spans.append(entry)

    assert len(matching_server_spans) == 1, (
        f"expected exactly one SERVER span correlated to request {request_id}, found {len(matching_server_spans)}"
    )
    return matching_server_spans[0]


def _has_git_attribute(resource_attributes: dict, chunk_spans: list[dict], name: str, expected: str) -> bool:
    """Tell if a git value is set on a trace chunk in one of the layouts the backend reads:
    `_dd.git.<name>` on the first span, `git.<name>` on every span, or `git.<name>` on the resource.
    """
    if resource_attributes.get(f"git.{name}") == expected:
        return True
    if chunk_spans[0].get("attributes", {}).get(f"_dd.git.{name}") == expected:
        return True
    return all(span.get("attributes", {}).get(f"git.{name}") == expected for span in chunk_spans)


# @scenarios.apm_tracing_e2e_otel
@features.otel_api
@scenarios.apm_tracing_otlp
class Test_Otel_Tracing_OTLP:
    def setup_single_server_trace(self):
        # Get the start time of the weblog container in nanoseconds
        assert isinstance(context.scenario, EndToEndScenario)
        exit_code, output = context.scenario.weblog_container.execute_command("date -u +%s%N")
        assert exit_code == 0, f"self.start_time_ns: date -u +%s%N in weblog container failed: {output!r}"
        stripped = output.strip()
        assert stripped, f"empty output from date -u +%s%N in weblog container: {output!r}"

        self.start_time_ns = int(stripped)
        self.req = weblog.get("/")

    def setup_git_span_attributes(self):
        self.req = weblog.get("/")

    def test_git_span_attributes(self):
        """DD_GIT_REPOSITORY_URL and DD_GIT_COMMIT_SHA are exported so that the backend can link spans to the source
        code, as with the Datadog trace protocol (see tests/parametric/test_tracer.py::Test_TracerSCITagging).

        For each value, these layouts are equivalent for the backend, and any of them is accepted:
        - `_dd.git.<name>` on the first span of each trace chunk;
        - `git.<name>` on every span of the trace chunk;
        - `git.<name>` as a resource attribute, which the Agent copies to every span.

        OTLP has no trace chunks. The Agent builds them when converting OTLP to Datadog spans: each resourceSpans
        of an export request becomes one payload, whose chunks group spans by trace ID in payload order. So the first
        span of a chunk is the first span of the trace in each resourceSpans.
        """
        data = list(interfaces.open_telemetry.get_otel_spans(self.req))
        _, _, server_span = _server_span_by_request_id(data, self.req.get_rid())
        trace_id = otlp_trace_id_to_hex(server_span.get("traceId"))
        assert trace_id, f"invalid traceId on server span: {server_span.get('traceId')}"

        chunk_count = 0
        for export in interfaces.open_telemetry.get_data(path_filters=["/v1/traces"]):
            content = export["request"]["content"]
            for resource_span in content.get("resourceSpans") or []:
                trace_spans = [
                    span
                    for scope_span in resource_span.get("scopeSpans") or []
                    for span in scope_span.get("spans") or []
                    if otlp_trace_id_to_hex(span.get("traceId")) == trace_id
                ]
                if not trace_spans:
                    continue

                chunk_count += 1
                resource_attributes = resource_span.get("resource", {}).get("attributes", {})
                for name, expected in (("repository_url", GIT_REPOSITORY_URL), ("commit.sha", GIT_COMMIT_SHA)):
                    assert _has_git_attribute(resource_attributes, trace_spans, name, expected), (
                        f"git.{name}={expected!r} not found in {export['log_filename']}: "
                        f"resource attributes: {resource_attributes}, "
                        f"span attributes: {[span.get('attributes', {}) for span in trace_spans]}"
                    )

        assert chunk_count > 0, f"no OTLP export request contains trace {trace_id}"

    def test_single_server_trace(self):
        """Validates the required elements of the OTLP payload for a single trace"""
        data = list(interfaces.open_telemetry.get_otel_spans(self.req))
        request, content, span = _server_span_by_request_id(data, self.req.get_rid())

        # Determine if JSON Protobuf Encoding was used for the OTLP request (rather than Binary Protobuf)
        # We need to assert that we match the OTLP specification, which has some odd encoding rules when using JSON: https://opentelemetry.io/docs/specs/otlp/#json-protobuf-encoding
        request_headers = {key.lower(): value for key, value in request.get("headers")}
        is_json = request_headers.get("content-type") == "application/json"

        # Assert that there is only one resource span (i.e. SDK) in the OTLP request
        resource_spans = content["resourceSpans"]
        assert resource_spans is not None, f"missing 'resourceSpans' on content: {content}"
        assert len(resource_spans) == 1, f"expected 1 resource span, got {len(resource_spans)}"
        resource_span = resource_spans[0]

        attributes = resource_span.get("resource", {}).get("attributes", {})

        # Assert that the resource attributes contain the service-level attributes and tracer-level attributes we expect
        # TODO: Assert the following attributes: runtime-id
        assert attributes.get("service.name") == "weblog"
        assert attributes.get("service.version") == "1.0.0"
        assert attributes.get("deployment.environment.name") == "system-tests"
        assert attributes.get("telemetry.sdk.name") == "datadog"
        assert "telemetry.sdk.language" in attributes
        # assert "telemetry.sdk.version" in attributes

        # Assert that the `traceId` and `spanId` JSON fields are valid case-insensitive hexadecimal strings, not base64-encoded strings as defined in the standard Protobuf JSON Mapping.
        # See https://opentelemetry.io/docs/specs/otlp/#json-protobuf-encoding
        # TODO: Assert against trace_id and span_id fields in the protobuf encoding as well
        if is_json:
            assert re.match(r"^[0-9a-fA-F]{32}$", span.get("traceId")), (
                f"traceId is not a valid case-insensitive hexadecimal string, got {span.get('traceId')}"
            )
            assert re.match(r"^[0-9a-fA-F]{16}$", span.get("spanId")), (
                f"spanId is not a valid case-insensitive hexadecimal string, got {span.get('spanId')}"
            )

        # Assert that the span fields match the expected values
        span_start_time_ns = int(span["startTimeUnixNano"])
        span_end_time_ns = int(span["endTimeUnixNano"])
        assert span_start_time_ns >= self.start_time_ns
        assert span_end_time_ns >= span_start_time_ns

        assert span["name"]
        assert span["kind"] == SpanKind.SERVER.value
        status = span.get("status", {})
        # An absent or empty status dict both mean STATUS_CODE_UNSET (protobuf default = 0).
        assert (
            not status or status.get("code", StatusCode.STATUS_CODE_UNSET.value) == StatusCode.STATUS_CODE_UNSET.value
        )

        # Assert core span attributes
        assert span["attributes"] is not None
        span_attributes = span["attributes"]
        assert span_attributes.get("service.name") == "weblog" or span_attributes.get("service.name") is None
        assert span_attributes["resource.name"] == span["name"]
        assert span_attributes["span.type"] == "web"
        assert span_attributes["operation.name"] is not None

        # Assert HTTP tags
        # Convert attributes list to a dictionary, but for now only handle key_value objects with stringValue
        method = span_attributes.get("http.method") or span_attributes.get("http.request.method")
        status_code = span_attributes.get("http.status_code") or span_attributes.get("http.response.status_code")
        assert method == "GET", f"HTTP method is not GET, got {method}"
        assert status_code is not None
        assert int(status_code) == 200, f"HTTP status code is not 200, got {int(status_code)}"

    def setup_unsampled_trace(self):
        self.req = weblog.get("/", headers={"traceparent": "00-11111111111111110000000000000001-0000000000000001-00"})

    def test_unsampled_trace(self):
        """Validates that the spans from a non-sampled trace are not exported."""
        data = list(interfaces.open_telemetry.get_otel_spans(self.req))

        # Assert that the span from this test case was not exported
        assert len(data) == 0, f"Expected no weblog spans in the OTLP trace payload, got {data}"

    def setup_128bit_trace_id_consistent_across_spans(self):
        self.req = weblog.get("/make_distant_call", params={"url": "http://weblog:7777/"})

    def test_128bit_trace_id_consistent_across_spans(self):
        """Validates that every span in a trace carries the same full 128-bit OTLP traceId.

        DD tracers emit 128-bit trace IDs by default but the v04/v05 msgpack wire format only
        carries the lower 64 bits per span; the upper 64 bits live in the `_dd.p.tid` meta tag,
        which RFC #85 sets on the chunk root only. The OTLP exporter must apply that value to
        every span in the chunk, otherwise child spans are exported with the upper 64 bits zeroed,
        resulting in two distinct trace IDs in the OTLP backend. The /make_distant_call endpoint
        produces a multi-span trace (server + client + nested server) so we can verify this
        propagation.
        """
        data = list(interfaces.open_telemetry.get_otel_spans(self.req))

        _, _, server_span = _server_span_by_request_id(data, self.req.get_rid())

        root_span_tid = server_span.get("traceId")
        root_span_hex_id = otlp_trace_id_to_hex(root_span_tid)
        assert root_span_hex_id, (
            f"server span has unrecognized traceId encoding (expected hex or base64-bytes): {root_span_tid!r}"
        )

        # The upper 64 bits must be non-zero — if they're zero the tracer is either emitting
        # 64-bit-only IDs (misconfiguration for this scenario) or, more importantly, the OTLP
        # exporter dropped the high bits on the root span itself.
        upper_hex = root_span_hex_id[:16]
        assert upper_hex != "0" * 16, (
            f"server traceId upper 64 bits are zero (expected a 128-bit ID): {root_span_tid!r}"
        )

        # Group every correlated span by the lower 64 bits of its traceId. Correlated descendants
        # can be exported in separate OTLP payloads, so inspect every span yielded by the interface.
        # If spans have matching lower 64 bits, they must have matching full 128-bit trace IDs.
        anchor_lower_hex = root_span_hex_id[16:]
        single_trace_spans = []
        for _, _, span in data:
            hex_tid = otlp_trace_id_to_hex(span.get("traceId"))
            if hex_tid and hex_tid[16:] == anchor_lower_hex:
                single_trace_spans.append((span, hex_tid))

        # The /make_distant_call trace produces a server entry span plus at least one child span.
        # (the outbound HTTP client span).
        assert len(single_trace_spans) >= 2, (
            f"Expected at least two spans in the same trace for the OTLP payload, found "
            f"{len(single_trace_spans)}. The /make_distant_call endpoint must produce a multi-span trace "
            f"for this test to exercise _dd.p.tid propagation."
        )

        mismatched = [(s.get("spanId"), hex_tid) for s, hex_tid in single_trace_spans if hex_tid != root_span_hex_id]
        assert not mismatched, (
            f"Found {len(mismatched)} span(s) in the same logical trace with a different "
            f"128-bit traceId than the server span (server traceId={root_span_hex_id}). "
            f"Mismatched (span_id, trace_id_hex): {mismatched}. This indicates the OTLP "
            f"exporter is not propagating _dd.p.tid (high 64 bits) from the chunk root to "
            f"the remaining chunk spans."
        )


def _parse_ot_from_trace_state(trace_state: str) -> dict[str, str]:
    """Split an OTLP span's traceState ot= list-member into its rv/th sub-keys."""
    tracestate = Tracestate(trace_state) if trace_state else Tracestate()
    if "ot" not in tracestate:
        return {}

    parsed = {}
    for item in tracestate["ot"].split(";"):
        if ":" not in item:
            continue
        key, _, value = item.partition(":")
        parsed[key] = value
    return parsed


# Trace ID, rv and th match the RFC's own verified worked example (rate 0.1, trace ID 0xfff972474538efff),
# also used in tests/test_otel_tracestate_sampling.py. rv only depends on the trace ID, not the sample rate.
@features.otel_api
@scenarios.apm_tracing_otlp
class Test_Otlp_Carries_Ot:
    """B1: a probability sampling decision is carried on the exported OTLP span's tracestate as ot=rv:...;th:...

    See APMAPI-2172.
    """

    def setup_otlp_carries_ot(self):
        self.req = weblog.get(
            "/", headers={"x-datadog-trace-id": str(FORWARD_TRACE_ID), "x-datadog-parent-id": str(FORWARD_TRACE_ID)}
        )

    def test_otlp_carries_ot(self):
        data = list(interfaces.open_telemetry.get_otel_spans(self.req))
        assert len(data) >= 1, f"Expected at least one matching OTLP span, got {data}"
        _, _, span = data[0]

        ot = _parse_ot_from_trace_state(span.get("traceState", ""))
        assert ot.get("rv") == FORWARD_RV, f"rv={ot.get('rv')!r}, expected {FORWARD_RV!r}"
        assert "th" in ot, "no th on the exported span's tracestate for a probability sampling decision"


@features.otel_api
@scenarios.apm_tracing_otlp
class Test_Otlp_Forwards_Inherited_Ot:
    """B2: an inherited ot=rv:...;th:... is forwarded unchanged onto the exported OTLP span's tracestate.

    See APMAPI-2172.
    """

    def setup_otlp_forwards_inherited_ot(self):
        self.req = weblog.get(
            "/",
            headers={
                "traceparent": f"00-{FORWARD_TRACE_ID:032x}-0000000000000001-01",
                "tracestate": f"dd=s:2;t.dm:-3,ot=rv:{FORWARD_RV};th:{FORWARD_TH}",
            },
        )

    def test_otlp_forwards_inherited_ot(self):
        data = list(interfaces.open_telemetry.get_otel_spans(self.req))
        assert len(data) >= 1, f"Expected at least one matching OTLP span, got {data}"
        _, _, span = data[0]

        ot = _parse_ot_from_trace_state(span.get("traceState", ""))
        assert ot.get("rv") == FORWARD_RV, "inherited rv was not forwarded unchanged onto the exported OTLP span"
        assert ot.get("th") == FORWARD_TH, "inherited th was not forwarded unchanged onto the exported OTLP span"


def _is_distant_call_client_span(span: dict[str, Any]) -> bool:
    if span.get("kind") != SpanKind.CLIENT.value:
        return False
    attributes = span.get("attributes", {})
    if not isinstance(attributes, dict):
        return False
    return (
        attributes.get("server.address") == "weblog"
        or attributes.get("net.peer.name") == "weblog"
        or attributes.get("peer.hostname") == "weblog"
        or attributes.get("out.host") == "weblog"
        or any("weblog:7777" in str(attributes.get(key, "")) for key in ("url.full", "http.url", "http.host"))
    )


@features.otel_api
@scenarios.apm_tracing_otlp
class Test_Otlp_Span_Type:
    """Validates that OTLP spans populate the protobuf Span.type field (opentelemetry-proto v1.12.0, field 17)
    per OpenTelemetry semantic conventions (docs/general/naming.md#span-types).
    """

    def setup_http_server_span_type(self):
        self.req = weblog.get("/")

    def test_http_server_span_type(self):
        """HTTP server spans populate OTLP Span.type with 'http.server.request'."""
        data = list(interfaces.open_telemetry.get_otel_spans(self.req))
        _, _, server_span = _server_span_by_request_id(data, self.req.get_rid())

        assert server_span.get("type") == "http.server.request", (
            f"Expected OTLP Span.type='http.server.request' on HTTP server span, got {server_span.get('type')!r}"
        )

    def setup_http_client_span_type(self):
        self.req = weblog.get("/make_distant_call", params={"url": "http://weblog:7777/"})

    def test_http_client_span_type(self):
        """HTTP server and outbound client spans populate OTLP Span.type with their semantic convention types."""
        data = list(interfaces.open_telemetry.get_otel_spans(self.req))
        _, _, server_span = _server_span_by_request_id(data, self.req.get_rid())

        assert server_span.get("type") == "http.server.request", (
            f"Expected OTLP Span.type='http.server.request' on HTTP server span, got {server_span.get('type')!r}"
        )

        trace_id = otlp_trace_id_to_hex(server_span.get("traceId"))
        assert trace_id, f"invalid traceId on server span: {server_span.get('traceId')!r}"

        client_spans = [
            span
            for _, _, span in data
            if otlp_trace_id_to_hex(span.get("traceId")) == trace_id and _is_distant_call_client_span(span)
        ]
        assert client_spans, (
            f"Expected at least one outbound HTTP CLIENT span to weblog:7777 in trace {trace_id}, found none"
        )
        for client_span in client_spans:
            assert client_span.get("type") == "http.client.request", (
                f"Expected OTLP Span.type='http.client.request' on outbound HTTP CLIENT span "
                f"(spanId={client_span.get('spanId')!r}), got {client_span.get('type')!r}"
            )

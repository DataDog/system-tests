# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2022 Datadog, Inc.

import json
from tests.integrations.crossed_integrations import utils as cp
from utils import features, interfaces, scenarios, slow, weblog
from utils.dd_types import DataDogSpanLink


@scenarios.trace_propagation_style_w3c
@features.w3c_headers_injection_and_extraction
class Test_DistributedHttp:
    """Verify behavior of http clients and distributed traces"""

    def setup_main(self):
        self.r = weblog.get("/make_distant_call", params={"url": "http://weblog:7777"})

    def test_main(self):
        interfaces.library.assert_trace_exists(self.r)

        assert self.r.status_code == 200
        data = json.loads(self.r.text)
        assert "traceparent" in data["request_headers"]
        assert "x-datadog-parent-id" not in data["request_headers"]
        assert "x-datadog-sampling-priority" not in data["request_headers"]
        assert "x-datadog-tags" not in data["request_headers"]
        assert "x-datadog-trace-id" not in data["request_headers"]


@scenarios.default
@features.w3c_headers_injection_and_extraction
@slow
class Test_Span_Links_From_Conflicting_Contexts:
    """Verify headers containing conflicting trace context information are added as span links"""

    """Datadog, tracecontext, b3multi headers, Datadog is primary context tracecontext and b3multi
    trace_id do match it we should have two span links, b3multi should not have tracestate"""

    def setup_span_links_from_conflicting_contexts(self):
        extract_headers = {
            "x-datadog-parent-id": "10",
            "x-datadog-trace-id": "2",
            "x-datadog-tags": "_dd.p.tid=2222222222222222",
            "x-datadog-sampling-priority": "2",
            "traceparent": "00-11111111111111110000000000000002-000000003ade68b1-01",
            "tracestate": "dd=s:2;p:000000000000000a,foo=1",
            "x-b3-traceid": "11111111111111110000000000000003",
            "x-b3-spanid": "a2fb4a1d1a96d312",
            "x-b3-sampled": "0",
        }

        self.req = weblog.get("/make_distant_call", params={"url": "http://weblog:7777"}, headers=extract_headers)

    def test_span_links_from_conflicting_contexts(self):
        trace = [
            span
            for _, trace, span in interfaces.library.get_spans(self.req, full_trace=True)
            if len(span.get_span_links()) != 0
            and trace.trace_id_equals(2)
            and span["parent_id"] == 10  # Only fetch the trace that is related to the header extractions
        ]

        assert len(trace) == 1
        span = trace[0]
        links = span.get_span_links()
        assert len(links) == 1
        link1 = links[0]
        assert link1.trace_id_low == 2
        assert link1.span_id == 987654321
        assert link1.attributes == {"reason": "terminated_context", "context_headers": "tracecontext"}
        assert link1.trace_id_high == 1229782938247303441

    """Datadog and tracecontext headers, trace-id does match, Datadog is primary
    context we want to make sure there's no span link since they match"""

    def setup_no_span_links_from_nonconflicting_contexts(self):
        extract_headers = {
            "traceparent": "00-11111111111111110000000000000001-000000003ade68b1-01",
            "tracestate": "dd=s:2;t.tid:1111111111111111,foo=1",
            "x-datadog-trace-id": "1",
            "x-datadog-parent-id": "987654322",
            "x-datadog-sampling-priority": "2",
            "x-datadog-tags": "_dd.p.tid=1111111111111111",
        }

        self.req = weblog.get("/make_distant_call", params={"url": "http://weblog:7777"}, headers=extract_headers)

    def test_no_span_links_from_nonconflicting_contexts(self):
        trace = [
            span
            for _, _, span in interfaces.library.get_spans(self.req, full_trace=True)
            if len(span.get_span_links()) != 0
            and span.trace_id_equals(1)
            and span["parent_id"] == 987654321  # Only fetch the trace that is related to the header extractions
        ]

        assert len(trace) == 0

    """Datadog, b3multi headers edge case where we want to make sure NOT to create a
    span_link if the secondary context has trace_id 0 since that's not valid."""

    def setup_no_span_links_from_invalid_trace_id(self):
        extract_headers = {
            "x-datadog-trace-id": "5",
            "x-datadog-parent-id": "987654324",
            "x-datadog-sampling-priority": "2",
            "x-datadog-tags": "_dd.p.tid=1111111111111111",
            "x-b3-traceid": "00000000000000000000000000000000",
            "x-b3-spanid": "a2fb4a1d1a96d314",
            "x-b3-sampled": "1",
        }

        self.req = weblog.get("/make_distant_call", params={"url": "http://weblog:7777"}, headers=extract_headers)

    def test_no_span_links_from_invalid_trace_id(self):
        trace = [
            span
            for _, _, span in interfaces.library.get_spans(self.req, full_trace=True)
            if len(span.get_span_links()) != 0
            and span.trace_id_equals(5)
            and span["parent_id"] == 987654324  # Only fetch the trace that is related to the header extractions
        ]

        assert len(trace) == 0


@scenarios.default
@features.w3c_headers_injection_and_extraction
@slow
class Test_Span_Links_Flags_From_Conflicting_Contexts:
    """Verify span links created from conflicting header contexts have the correct flags set"""

    def setup_span_links_flags_from_conflicting_contexts(self):
        extract_headers = {
            "traceparent": "00-11111111111111110000000000000002-000000003ade68b1-01",
            "tracestate": "dd=s:2;p:000000000000000a,foo=1",
            "x-datadog-parent-id": "10",
            "x-datadog-trace-id": "2",
            "x-datadog-tags": "_dd.p.tid=2222222222222222",
            "x-datadog-sampling-priority": "2",
        }

        self.req = weblog.get("/make_distant_call", params={"url": "http://weblog:7777"}, headers=extract_headers)

    def test_span_links_flags_from_conflicting_contexts(self):
        spans = [
            span
            for _, _, span in interfaces.library.get_spans(self.req, full_trace=True)
            if len(span.get_span_links()) != 0
            and span.trace_id_equals(2)
            and span["parent_id"] == 987654321  # Only fetch the trace that is related to the header extractions
        ]

        if len(spans) != 1:
            raise ValueError(f"Expected 1 span, got {len(spans)}")

        span = spans[0]
        span_links = span.get_span_links()
        assert len(span_links) == 2
        link1 = span_links[0]
        assert link1.data["flags"] == 1 | DataDogSpanLink.TRACECONTEXT_FLAGS_SET


@scenarios.default
@features.w3c_headers_injection_and_extraction
@slow
class Test_Span_Links_Omit_Tracestate_From_Conflicting_Contexts:
    """Verify span links created from conflicting header contexts properly omit the tracestate when conflicting propagator is not W3C"""

    def setup_span_links_omit_tracestate_from_conflicting_contexts(self):
        extract_headers = {
            "traceparent": "00-11111111111111110000000000000002-000000003ade68b1-01",
            "tracestate": "dd=s:2;p:000000000000000a,foo=1",
            "x-b3-traceid": "22222222222222220000000000000002",
            "x-b3-spanid": "000000000000000a",
            "x-b3-sampled": "1",
        }

        self.req = weblog.get("/make_distant_call", params={"url": "http://weblog:7777"}, headers=extract_headers)

    def test_span_links_omit_tracestate_from_conflicting_contexts(self):
        spans = [
            span
            for _, _, span in interfaces.library.get_spans(self.req, full_trace=True)
            if len(span.get_span_links()) != 0
            and span.trace_id_equals(2)
            and span["parent_id"] == 987654321  # Only fetch the trace that is related to the header extractions
        ]

        if len(spans) != 1:
            raise ValueError(f"Expected 1 span, got {len(spans)}")

        span = spans[0]
        links = span.get_span_links()
        assert len(links) == 1
        link1 = links[0]
        assert link1.data.get("tracestate") is None


@scenarios.default
@features.datadog_headers_propagation
class Test_Synthetics_APM_Datadog:
    def setup_synthetics(self):
        self.r = weblog.get(
            "/",
            headers={
                "x-datadog-trace-id": "1234567890",
                "x-datadog-parent-id": "0",
                "x-datadog-sampling-priority": "1",
                "x-datadog-origin": "synthetics",
            },
        )

    def test_synthetics(self):
        interfaces.library.assert_trace_exists(self.r)
        traces = list(interfaces.mocked_backend.get_traces(self.r))
        assert len(traces) == 1, "Agent received the incorrect amount of traces"

        _, trace = traces[0]
        assert trace.trace_id_as_int == 1234567890
        spans = list(interfaces.mocked_backend.get_spans(self.r))
        assert len(spans) == 1, "Agent received the incorrect amount of spans"
        _, span = spans[0]
        assert "parentID" not in span or span.get("parentID") == 0 or span.get("parentID") is None

        assert span.get_span_origin() == "synthetics"
        assert span.get_sampling_priority() == 1

    def setup_synthetics_browser(self):
        self.r = weblog.get(
            "/",
            headers={
                "x-datadog-trace-id": "1234567891",
                "x-datadog-parent-id": "0",
                "x-datadog-sampling-priority": "1",
                "x-datadog-origin": "synthetics-browser",
            },
        )

    def test_synthetics_browser(self):
        interfaces.library.assert_trace_exists(self.r)
        traces = list(interfaces.mocked_backend.get_traces(self.r))
        assert len(traces) == 1, "Agent received the incorrect amount of traces"
        _, trace = traces[0]
        assert trace.trace_id_as_int == 1234567891

        spans = list(interfaces.mocked_backend.get_spans(self.r))
        assert len(spans) == 1, "Agent received the incorrect amount of spans"
        _, span = spans[0]
        assert "parentID" not in span or span.get("parentID") == 0 or span.get("parentID") is None

        assert span.get_span_origin() == "synthetics-browser"
        assert span.get_sampling_priority() == 1


@scenarios.default
@features.w3c_headers_injection_and_extraction
class Test_ContextPropagation_Http:
    """Verify end-to-end HTTP inbound -> HTTP outbound context propagation across header formats."""

    def _setup_w3c_case(self, seed: str):
        self.seed = seed
        case = cp.make_propagation_case(seed)
        self.r = weblog.get(
            "/make_distant_call",
            params={"url": "http://weblog:7777"},
            headers=case.w3c_headers(),
        )

    def _outbound_headers(self) -> dict[str, list[str]]:
        assert self.r.status_code == 200, self.r.text
        data = json.loads(self.r.text)
        return cp.normalize_headers(data.get("request_headers"))

    def setup_traceparent(self):
        self._setup_w3c_case("http-traceparent")

    def test_traceparent(self):
        cp.assert_traceparent(self._outbound_headers(), cp.make_propagation_case(self.seed))

    def setup_tracestate(self):
        self._setup_w3c_case("http-tracestate")

    def test_tracestate(self):
        cp.assert_tracestate_vendor(self._outbound_headers(), cp.make_propagation_case(self.seed))

    def setup_baggage(self):
        self._setup_w3c_case("http-baggage")

    def test_baggage(self):
        cp.assert_baggage(self._outbound_headers(), cp.make_propagation_case(self.seed))

    def setup_ot_baggage(self):
        self._setup_w3c_case("http-ot-baggage")

    def test_ot_baggage(self):
        cp.assert_ot_baggage(self._outbound_headers(), cp.make_propagation_case(self.seed))

    def setup_datadog_headers(self):
        self._setup_w3c_case("http-datadog-headers")

    def test_datadog_headers(self):
        cp.assert_datadog_headers(self._outbound_headers(), cp.make_propagation_case(self.seed))

    def setup_canary_not_leaked(self):
        self._setup_w3c_case("http-canary")

    def test_canary_not_leaked(self):
        case = cp.make_propagation_case(self.seed)
        headers = self._outbound_headers()
        cp.assert_traceparent(headers, case)
        cp.assert_canary_not_leaked(headers, case)

    def setup_datadog_inbound_headers(self):
        self.seed = "http-dd-inbound"
        case = cp.make_propagation_case(self.seed)
        self.r = weblog.get(
            "/make_distant_call",
            params={"url": "http://weblog:7777"},
            headers=case.datadog_headers(),
        )

    def test_datadog_inbound_headers(self):
        case = cp.make_propagation_case(self.seed)
        headers = self._outbound_headers()
        cp.assert_datadog_headers(headers, case)
        cp.assert_traceparent(headers, case)
        cp.assert_canary_not_leaked(headers, case)


@scenarios.default
@features.w3c_headers_injection_and_extraction
class Test_ContextPropagation_Grpc:
    """Verify end-to-end HTTP <-> gRPC context propagation across header formats."""

    DOWNSTREAM_HTTP_URL = "http://localhost:7777/returnheaders"

    def _setup_http_to_grpc(self, seed: str, *, datadog_inbound: bool = False):
        self.seed = seed
        case = cp.make_propagation_case(seed)
        headers = case.datadog_headers() if datadog_inbound else case.w3c_headers()
        self.r = weblog.get("/grpc/call", headers=headers)

    def _setup_grpc_to_http(self, seed: str, *, datadog_inbound: bool = False):
        self.seed = seed
        case = cp.make_propagation_case(seed)
        metadata = case.datadog_headers() if datadog_inbound else case.w3c_headers()
        payload = json.dumps({"action": "context_propagation", "downstream_url": self.DOWNSTREAM_HTTP_URL})
        self.grpc_r = weblog.grpc(payload, metadata=metadata, timeout=10)

    def _http_to_grpc_headers(self) -> dict[str, list[str]]:
        assert self.r.status_code == 200, self.r.text
        data = json.loads(self.r.text)
        return cp.normalize_headers(data.get("headers"))

    def _grpc_to_http_payload(self) -> dict:
        assert self.grpc_r.response is not None, "gRPC Unary call failed or returned empty response"
        return json.loads(self.grpc_r.response)

    def _grpc_wire_headers(self) -> dict[str, list[str]]:
        return cp.normalize_headers(self._grpc_to_http_payload().get("headers"))

    def _grpc_downstream_headers(self) -> dict[str, list[str]]:
        payload = self._grpc_to_http_payload()
        downstream = payload.get("downstream_headers")
        assert downstream is not None, f"gRPC server did not return downstream_headers: {payload}"
        return cp.normalize_headers(downstream)

    def setup_http_to_grpc_traceparent(self):
        self._setup_http_to_grpc("http-to-grpc-traceparent")

    def test_http_to_grpc_traceparent(self):
        cp.assert_traceparent(self._http_to_grpc_headers(), cp.make_propagation_case(self.seed))

    def setup_http_to_grpc_tracestate(self):
        self._setup_http_to_grpc("http-to-grpc-tracestate")

    def test_http_to_grpc_tracestate(self):
        cp.assert_tracestate_vendor(self._http_to_grpc_headers(), cp.make_propagation_case(self.seed))

    def setup_http_to_grpc_baggage(self):
        self._setup_http_to_grpc("http-to-grpc-baggage")

    def test_http_to_grpc_baggage(self):
        cp.assert_baggage(self._http_to_grpc_headers(), cp.make_propagation_case(self.seed))

    def setup_http_to_grpc_ot_baggage(self):
        self._setup_http_to_grpc("http-to-grpc-ot-baggage")

    def test_http_to_grpc_ot_baggage(self):
        cp.assert_ot_baggage(self._http_to_grpc_headers(), cp.make_propagation_case(self.seed))

    def setup_http_to_grpc_datadog_headers(self):
        self._setup_http_to_grpc("http-to-grpc-datadog-headers")

    def test_http_to_grpc_datadog_headers(self):
        cp.assert_datadog_headers(self._http_to_grpc_headers(), cp.make_propagation_case(self.seed))

    def setup_http_to_grpc_canary_not_leaked(self):
        self._setup_http_to_grpc("http-to-grpc-canary")

    def test_http_to_grpc_canary_not_leaked(self):
        case = cp.make_propagation_case(self.seed)
        headers = self._http_to_grpc_headers()
        cp.assert_traceparent(headers, case)
        cp.assert_canary_not_leaked(headers, case)

    def setup_http_to_grpc_datadog_inbound_headers(self):
        self._setup_http_to_grpc("http-to-grpc-dd-inbound", datadog_inbound=True)

    def test_http_to_grpc_datadog_inbound_headers(self):
        case = cp.make_propagation_case(self.seed)
        headers = self._http_to_grpc_headers()
        cp.assert_datadog_headers(headers, case)
        cp.assert_traceparent(headers, case)
        cp.assert_canary_not_leaked(headers, case)

    def setup_grpc_to_http_traceparent(self):
        self._setup_grpc_to_http("grpc-to-http-traceparent")

    def test_grpc_to_http_traceparent(self):
        case = cp.make_propagation_case(self.seed)
        cp.assert_traceparent(self._grpc_wire_headers(), case, require_new_span_id=False)
        cp.assert_traceparent(self._grpc_downstream_headers(), case)

    def setup_grpc_to_http_tracestate(self):
        self._setup_grpc_to_http("grpc-to-http-tracestate")

    def test_grpc_to_http_tracestate(self):
        case = cp.make_propagation_case(self.seed)
        cp.assert_tracestate_vendor(self._grpc_wire_headers(), case)
        cp.assert_tracestate_vendor(self._grpc_downstream_headers(), case)

    def setup_grpc_to_http_baggage(self):
        self._setup_grpc_to_http("grpc-to-http-baggage")

    def test_grpc_to_http_baggage(self):
        case = cp.make_propagation_case(self.seed)
        cp.assert_baggage(self._grpc_wire_headers(), case)
        cp.assert_baggage(self._grpc_downstream_headers(), case)

    def setup_grpc_to_http_ot_baggage(self):
        self._setup_grpc_to_http("grpc-to-http-ot-baggage")

    def test_grpc_to_http_ot_baggage(self):
        case = cp.make_propagation_case(self.seed)
        cp.assert_ot_baggage(self._grpc_wire_headers(), case)
        cp.assert_ot_baggage(self._grpc_downstream_headers(), case)

    def setup_grpc_to_http_datadog_headers(self):
        self._setup_grpc_to_http("grpc-to-http-datadog-headers")

    def test_grpc_to_http_datadog_headers(self):
        case = cp.make_propagation_case(self.seed)
        cp.assert_traceparent(self._grpc_wire_headers(), case, require_new_span_id=False)
        cp.assert_datadog_headers(self._grpc_downstream_headers(), case)

    def setup_grpc_to_http_canary_not_leaked(self):
        self._setup_grpc_to_http("grpc-to-http-canary")

    def test_grpc_to_http_canary_not_leaked(self):
        case = cp.make_propagation_case(self.seed)
        assert case.canary_header in self._grpc_wire_headers(), "Precondition: canary must be present on gRPC metadata"
        downstream_headers = self._grpc_downstream_headers()
        cp.assert_traceparent(downstream_headers, case)
        cp.assert_canary_not_leaked(downstream_headers, case)

    def setup_grpc_to_http_datadog_inbound_headers(self):
        self._setup_grpc_to_http("grpc-to-http-dd-inbound", datadog_inbound=True)

    def test_grpc_to_http_datadog_inbound_headers(self):
        case = cp.make_propagation_case(self.seed)
        cp.assert_datadog_headers(self._grpc_wire_headers(), case, require_new_parent_id=False)
        downstream_headers = self._grpc_downstream_headers()
        cp.assert_datadog_headers(downstream_headers, case)
        cp.assert_traceparent(downstream_headers, case)
        cp.assert_canary_not_leaked(downstream_headers, case)

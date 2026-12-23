from utils import weblog, interfaces, scenarios, features
from utils.dd_constants import SamplingPriority, SamplingMechanism, SpanKind
from utils.dd_types import AgentTraceFormat, LibraryTraceFormat


@features.efficient_trace_payload
class Test_V1PayloadByDefault:
    """Tracers use by default v1 trace format"""

    def setup_main(self):
        self.r = weblog.get("/")

    def test_main(self):
        traces = list(interfaces.library.get_traces(self.r))
        assert traces, "Expected at least one trace"

        for data, trace in traces:
            assert data["path"] == "/v1.0/traces"
            assert trace.format == LibraryTraceFormat.v10

        # Traces sent before the tracer learns from the agent's /info that /v1.0/traces is supported
        # (e.g. the weblog startup healthcheck) may use v0.4, but once it sends V1 it must never fall back
        requests = list(interfaces.library.get_data(path_filters=interfaces.library.trace_paths))
        first_v1 = next(i for i, data in enumerate(requests) if data["path"] == "/v1.0/traces")
        downgraded = [data["log_filename"] for data in requests[first_v1:] if data["path"] != "/v1.0/traces"]
        assert not downgraded, f"Legacy trace payloads sent after the first V1 payload: {downgraded}"

        agent_traces = list(interfaces.mocked_backend.get_traces(self.r))
        assert agent_traces, "Expected trace-agent to forward V1 trace to mocked_backend"
        library_trace_ids = {trace.trace_id_as_int for _, trace in traces}
        for _, agent_trace in agent_traces:
            assert agent_trace.format == AgentTraceFormat.efficient_trace_payload_format
            assert agent_trace.trace_id_as_int in library_trace_ids


@scenarios.apm_tracing_efficient_payload
@features.efficient_trace_payload
class Test_V1Payloads:
    def setup_field_changes(self):
        self.r = weblog.get("/status?code=500")

    def test_field_changes(self):
        library_traces = list(interfaces.library.get_traces(self.r))
        agent_traces = list(interfaces.mocked_backend.get_traces(self.r))
        assert len(library_traces) == 1
        _, trace = library_traces[0]
        assert isinstance(trace.raw_trace, dict)
        assert len(trace.raw_trace["spans"]) > 0  # various tracers can return different number of spans
        assert len(trace.raw_trace["trace_id"]) == 34  # 32 bytes for ID and 2 for "0x"
        assert trace.raw_trace["sampling_mechanism"] in (
            SamplingMechanism.RULE_RATE,
            SamplingMechanism.DEFAULT,
        )  # TODO: Why is this local rule sampler for go? For JAVA it is `DEFAULT`.
        assert trace.raw_trace["priority"] == SamplingPriority.USER_KEEP
        span = interfaces.library.get_root_span(self.r)
        assert span.raw_span["error"] is True, "Error field must be the boolean true"
        assert span.raw_span["env"] == "system-tests"
        assert span.raw_span["component"], "Component must not be empty"
        assert span.raw_span["span_kind"] == SpanKind.SERVER

        assert len(agent_traces) == 1
        _, agent_trace = agent_traces[0]
        assert agent_trace.format == AgentTraceFormat.efficient_trace_payload_format
        # Framework integrations name the resource after their route (e.g. Laravel's "Closure status"):
        # check that the agent carries the library's resource for the span serving this request
        assert any(
            s.get_span_resource() == span.raw_span["resource"]
            for s in agent_trace.spans
            if s.get_rid() == self.r.get_rid()
        )
        assert agent_trace.trace_id == trace.raw_trace["trace_id"]


@scenarios.apm_tracing_efficient_payload
@features.efficient_trace_payload
class Test_V1SpanLinks:
    """Verify span links are correctly transmitted in V1 format"""

    def setup_span_links_present(self):
        self.r = weblog.get(
            "/make_distant_call",
            params={"url": "http://weblog:7777"},
            headers={
                "x-datadog-trace-id": "2",
                "x-datadog-parent-id": "10",
                "x-datadog-tags": "_dd.p.tid=2222222222222222",
                "x-datadog-sampling-priority": "2",
                "traceparent": "00-11111111111111110000000000000002-000000003ade68b1-01",
                "tracestate": "dd=s:2;p:000000000000000a,foo=1",
            },
        )

    def test_span_links_present(self):
        """V1 spans carrying span links expose them at the top level or in attributes"""
        spans_with_links = [
            span for _, _, span in interfaces.library.get_spans(self.r, full_trace=True) if span.get_span_links()
        ]
        assert len(spans_with_links) >= 1, "Expected at least one span with span links"

        link_carrier = spans_with_links[0]
        assert link_carrier.trace.format == LibraryTraceFormat.v10
        links = link_carrier.get_span_links()

        assert len(links) >= 1
        link = links[0]

        assert isinstance(link.data["trace_id"], str)
        assert link.data["trace_id"].startswith("0x")
        assert isinstance(link.data["span_id"], int)

        agent_spans_with_links = [
            span
            for _, trace in interfaces.mocked_backend.get_traces(self.r)
            for span in trace.spans
            if span.get_span_links()
        ]
        assert agent_spans_with_links, "Expected trace-agent to forward span links to mocked_backend"
        assert all(
            span.trace.format == AgentTraceFormat.efficient_trace_payload_format for span in agent_spans_with_links
        )
        agent_links = [agent_link for span in agent_spans_with_links for agent_link in span.get_span_links()]
        assert any(
            agent_link.trace_id_low == link.trace_id_low
            and agent_link.trace_id_high == link.trace_id_high
            and agent_link.span_id == link.span_id
            for agent_link in agent_links
        ), f"Expected trace-agent to preserve span link {link}, got {agent_links}"


@scenarios.apm_tracing_efficient_payload
@features.efficient_trace_payload
class Test_V1SpanEvents:
    """Verify span events are correctly transmitted in V1 format"""

    def setup_span_event_present(self):
        self.r = weblog.get("/add_event")

    def test_span_event_present(self):
        """Root span carries at least one span event in V1 format"""
        span = interfaces.library.get_root_span(self.r)
        assert span is not None

        events = span.raw_span.get("span_events", [])
        assert len(events) >= 1, "Expected at least one span event"

        event = events[0]

        assert "name" in event, "Span event must have a name"
        assert "time_unix_nano" in event, "Span event must have a time_unix_nano (nanoseconds)"
        assert isinstance(event["time_unix_nano"], int)
        assert event["time_unix_nano"] > 0
        assert isinstance(event["name"], str)
        assert len(event["name"]) > 0

        if "attributes" in event:
            assert isinstance(event["attributes"], dict)

        agent_spans_with_events = [
            span for span in interfaces.mocked_backend.get_spans_list(self.r) if span.get_span_events()
        ]
        assert agent_spans_with_events, "Expected trace-agent to forward V1 span events to mocked_backend"
        assert all(
            span.trace.format == AgentTraceFormat.efficient_trace_payload_format for span in agent_spans_with_events
        )
        agent_events = [ev for span in agent_spans_with_events for ev in span.get_span_events()]
        assert any(ev["name"] == event["name"] and ev["time_unix_nano"] > 0 for ev in agent_events), (
            f"Expected trace-agent to preserve span event {event['name']!r}, got {agent_events}"
        )


@scenarios.apm_tracing_efficient_payload
@features.efficient_trace_payload
class Test_V1TopLevelSpans:
    """Verify tracers correctly mark top-level spans in V1 format"""

    def setup_root_span_is_top_level(self):
        self.r = weblog.get("/status?code=200")

    def test_root_span_is_top_level(self):
        """The root span of a trace must be marked as top-level"""
        root_spans = list(interfaces.library.get_root_spans(self.r))
        assert root_spans, "Expected at least one root span"

        for _, root_span in root_spans:
            attrs = root_span.raw_span.get("attributes", {})
            assert attrs.get("_dd.top_level") == 1 or attrs.get("_dd.top_level") == 1.0, (
                f"Root span must have _dd.top_level=1 in attributes, got: {attrs.get('_dd.top_level')}"
            )

        agent_spans = interfaces.mocked_backend.get_spans_list(self.r)
        assert agent_spans, "Expected trace-agent to forward top-level spans to mocked_backend"
        assert all(span.trace.format == AgentTraceFormat.efficient_trace_payload_format for span in agent_spans)
        assert any(span.metrics.get("_dd.top_level") in (1, 1.0) for span in agent_spans), (
            "Expected trace-agent to preserve _dd.top_level=1 on forwarded spans"
        )

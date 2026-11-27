# mypy: disable-error-code="empty-body"
"""Live handle of the test agent: queries and waits (`wait_for_num_traces`...), remote config, `host`.

In parametric tests, the `test_agent` fixture gives a `TestAgent` started for the test. The helpers
below work on the traces it returns. In end-to-end scenarios that use a test agent in place of the
agent, `wait_for_crash_reports` waits on the scenario's instance.
"""

from ddapm_test_agent.trace import Span, Trace

from utils.docker_fixtures._test_agent import AgentRequest, AgentRequestV06Stats
from utils.docker_fixtures._test_agent import TestAgentAPI as TestAgent
from utils.docker_fixtures.spec.remoteconfig import human_readable_capabilities
from utils.docker_fixtures.spec.trace import (
    AUTO_DROP_KEY,
    AUTO_KEEP_KEY,
    MANUAL_DROP_KEY,
    MANUAL_KEEP_KEY,
    ORIGIN,
    SAMPLING_AGENT_PRIORITY_RATE,
    SAMPLING_DECISION_MAKER_KEY,
    SAMPLING_LIMIT_PRIORITY_RATE,
    SAMPLING_RULE_PRIORITY_RATE,
    SPAN_MEASURED_KEY,
    USER_KEEP,
    V06StatsAggr,
    V06StatsBucket,
    V06StatsPayload,
    assert_span_has_tags,
    assert_trace_has_tags,
    decode_v06_stats,
    extract_trace_id_from_otel_span,
    find_first_span_in_trace_payload,
    find_only_span,
    find_root_span,
    find_span,
    find_span_in_traces,
    find_trace,
    id_to_int,
    retrieve_span_events,
    retrieve_span_links,
    span_has_no_parent,
    span_link_trace_id_equals,
    span_link_trace_ids_equal,
)


def wait_for_crash_reports(timeout: float = 10, poll_interval: float = 0.1, settle_time: float = 1) -> list[dict]: ...


__all__ = [
    "AUTO_DROP_KEY",
    "AUTO_KEEP_KEY",
    "MANUAL_DROP_KEY",
    "MANUAL_KEEP_KEY",
    "ORIGIN",
    "SAMPLING_AGENT_PRIORITY_RATE",
    "SAMPLING_DECISION_MAKER_KEY",
    "SAMPLING_LIMIT_PRIORITY_RATE",
    "SAMPLING_RULE_PRIORITY_RATE",
    "SPAN_MEASURED_KEY",
    "USER_KEEP",
    "AgentRequest",
    "AgentRequestV06Stats",
    "Span",
    "TestAgent",
    "Trace",
    "V06StatsAggr",
    "V06StatsBucket",
    "V06StatsPayload",
    "assert_span_has_tags",
    "assert_trace_has_tags",
    "decode_v06_stats",
    "extract_trace_id_from_otel_span",
    "find_first_span_in_trace_payload",
    "find_only_span",
    "find_root_span",
    "find_span",
    "find_span_in_traces",
    "find_trace",
    "human_readable_capabilities",
    "id_to_int",
    "retrieve_span_events",
    "retrieve_span_links",
    "span_has_no_parent",
    "span_link_trace_id_equals",
    "span_link_trace_ids_equal",
    "wait_for_crash_reports",
]

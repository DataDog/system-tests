# mypy: disable-error-code="empty-body"
"""Live handle of the test agent: queries and waits, remote config, `host`.

In parametric tests, the `test_agent` fixture gives a `TestAgent` started for the test, grouped by
product (`test_agent.traces`, `test_agent.remote_config`...). The helpers on each product's data are on its group
(`test_agent.traces.find_trace`), and importable from this module too. In end-to-end scenarios that use a test
agent in place of the agent, `wait_for_crash_reports` waits on the scenario's instance.
"""

import builtins
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

from ddapm_test_agent.trace import Span, Trace

from utils.docker_fixtures._test_agent import AgentRequest, AgentRequestV06Stats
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
from utils._remote_config import (
    APM_TRACING_CAPABILITIES,
    APM_TRACING_ENV_VAR_NAMES,
    LEGACY_APM_TRACING_CAPABILITIES,
    resolve_sdk_configuration_contract,
    resolve_sdk_configuration_support,
    to_sdk_config_payload,
)
from utils.dd_constants import (
    Capabilities,
    RemoteConfigApplyState,
)
from utils.dd_constants import (
    SAMPLING_PRIORITY_KEY,
    SINGLE_SPAN_SAMPLING_MAX_PER_SEC,
    SINGLE_SPAN_SAMPLING_MECHANISM,
    SINGLE_SPAN_SAMPLING_MECHANISM_VALUE,
    SINGLE_SPAN_SAMPLING_RATE,
    TRACE_SOURCE_PROPAGATION_KEY,
    SamplingMechanism,
    SamplingPriority,
    TraceSource,
)
from utils.dd_types import (
    is_same_boolean,
)


class Traces:
    """Traces the library sent to the test agent."""

    def get(self, **kwargs: Any) -> list[Trace]: ...  # noqa: ANN401

    def wait_for_num(self, num: int, *, wait_loops: int = 30, sort_by_start: bool = True) -> list[Trace]:
        """Wait for `num` traces to be received from the test agent.

        Returns after the number of traces has been received or raises otherwise after 2 seconds of polling.

        When sort_by_start=True returned traces are sorted by the span start time to simplify assertions by knowing that
        returned traces are in the same order as they have been created.
        """

    def wait_for_num_spans(self, num: int, *, wait_loops: int = 30, sort_by_start: bool = True) -> list[Trace]:
        """Wait for `num` spans to be received from the test agent.

        Returns after the number of spans has been received or raises otherwise after 2 seconds of polling.

        When sort_by_start=True returned traces are sorted by the span start time to simplify assertions by knowing that
        returned traces are in the same order as they have been created.
        """

    def set_delay(self, delay: int) -> None: ...

    def uses_v1_payloads(self) -> bool:
        """Whether every captured trace request uses the V1 intake protocol.

        The normalized spans do not retain their original encoding. Keep legacy
        requirements when requests are absent or include a legacy trace payload.
        """

    find_trace = staticmethod(find_trace)
    find_span = staticmethod(find_span)
    find_span_in_traces = staticmethod(find_span_in_traces)
    find_only_span = staticmethod(find_only_span)
    find_first_span_in_trace_payload = staticmethod(find_first_span_in_trace_payload)
    find_root_span = staticmethod(find_root_span)
    span_has_no_parent = staticmethod(span_has_no_parent)
    assert_span_has_tags = staticmethod(assert_span_has_tags)
    assert_trace_has_tags = staticmethod(assert_trace_has_tags)
    retrieve_span_links = staticmethod(retrieve_span_links)
    retrieve_span_events = staticmethod(retrieve_span_events)
    span_link_trace_id_equals = staticmethod(span_link_trace_id_equals)
    span_link_trace_ids_equal = staticmethod(span_link_trace_ids_equal)
    id_to_int = staticmethod(id_to_int)
    extract_trace_id_from_otel_span = staticmethod(extract_trace_id_from_otel_span)
    is_same_boolean = staticmethod(is_same_boolean)
    SamplingPriority = SamplingPriority
    SAMPLING_PRIORITY_KEY = SAMPLING_PRIORITY_KEY


class RemoteConfig:
    """Remote config the test agent serves to the library, and the library's remote config requests."""

    def set(self, path: str, payload: dict, *, version: int | None = None) -> None: ...

    def add(self, path: str, payload: dict) -> None: ...

    def requests(self, *, post_only: bool = False) -> list[dict[str, Any]]: ...

    def wait_for_apply_state(
        self,
        product: str,
        state: RemoteConfigApplyState,
        *,
        wait_loops: int = 100,
        post_only: bool = False,
        config_id: str | int | None = None,
    ) -> dict[str, Any]:
        """Wait for the given RemoteConfig apply state to be received by the test agent.

        When config_id is provided, only match config_states whose id equals config_id.
        This avoids matching stale ACKs from a prior RC update (e.g. for dotnet/php/ruby).
        """

    def wait_for_capabilities(self, wait_loops: int = 100) -> builtins.set[Capabilities]:
        """Wait for RC capabilities to be reported by the tracer and return the most recent set seen.

        The tracer's RC capabilities bitmask is monotonically increasing: capabilities are added
        as products start but never removed. Earlier requests may therefore carry a partial set
        (e.g. only AppSec capabilities, before APM capabilities are registered). Using the most
        recent non-empty request gives the fullest picture of what the tracer actually supports.
        """

    def assert_capabilities(self, expected_capabilities: builtins.set[Capabilities], wait_loops: int = 100) -> None:
        """Assert that the tracer reports all expected RC capabilities, polling up to wait_loops cycles."""

    to_sdk_config_payload = staticmethod(to_sdk_config_payload)
    resolve_sdk_configuration_support = staticmethod(resolve_sdk_configuration_support)
    resolve_sdk_configuration_contract = staticmethod(resolve_sdk_configuration_contract)
    human_readable_capabilities = staticmethod(human_readable_capabilities)
    Capabilities = Capabilities
    RemoteConfigApplyState = RemoteConfigApplyState


class Telemetry:
    """Telemetry the library sent to the test agent."""

    def get(self) -> list[dict[str, Any]]: ...

    def raw(self) -> list[dict[str, Any]]: ...

    def wait_for_event(self, event_name: str, *, wait_loops: int = 200) -> dict[str, Any]:
        """Wait for and return the given telemetry event from the test agent."""

    def wait_for_configurations(
        self, *, service: str | None = None, runtime_id: str | None = None, wait_loops: int = 100
    ) -> dict[str, list[dict[str, Any]]]:
        """Waits for and returns configurations captured in telemetry events.

        Telemetry events can be found in `app-started` or `app-client-configuration-change` events.
        Returns a dictionary where keys are configuration names and values are lists of
        configuration dictionaries, allowing for multiple entries per configuration name
        with different origins.
        """

    def wait_for_runtime_id(self, *, exclude: str | None = None, wait_loops: int = 400) -> str: ...

    def get_config_by_origin(
        self,
        configurations: dict[str, list[dict]],
        config_name: str,
        origin: str,
        *,
        fallback_to_first: bool = False,
        return_value_only: bool = False,
    ) -> dict | str | int | bool | None:
        """Get a telemetry configuration by name and origin.

        Args:
            configurations: The dict returned by wait_for_configurations()
            config_name: The configuration name to look for
            origin: The origin to look for (e.g., "default", "env_var", "fleet_stable_config")
            fallback_to_first: If True, return the first config if no config with the specified origin is found
            return_value_only: If True, return only the "value" field, otherwise return the full config dict

        Returns:
            The configuration dict, the value, or None depending on parameters

        """

    def wait_for_metrics(self, metric_name: str | None = None, *, wait_loops: int = 100) -> list[dict[str, Any]]:
        """Get the telemetry metrics from the test agent."""


class Stats:
    """Client-side stats (v0.6) the library sent to the test agent."""

    def requests(self) -> list[AgentRequestV06Stats]: ...

    def wait_for_num(self, num: int, *, wait_loops: int = 200) -> list[AgentRequestV06Stats]:
        """Wait for at least `num` /v0.6/stats requests to be received by the test agent.

        Native client-side stats are flushed on the concentrator's bucket boundary rather than
        synchronously on flush, so callers asserting their presence must poll.
        """

    decode = staticmethod(decode_v06_stats)


class Otlp:
    """What the library sent to the test agent's OTLP ports."""

    def requests(self) -> list[dict]:
        """Raw requests intercepted by the OTLP HTTP port (e.g. /v1/traces, /v1/metrics)."""

    def metrics(self, **kwargs: Any) -> list[Any]: ...  # noqa: ANN401

    def wait_for_num_metrics(self, num: int, *, wait_loops: int = 80) -> list[Any]:
        """Wait for `num` metrics to be received from the test agent."""

    def wait_for_num_requests(self, num: int, *, wait_loops: int = 30) -> list[dict]:
        """Wait for `num` OTLP requests to be received from the test agent."""


class LLMObs:
    """LLM Observability requests the library sent to the test agent."""

    def requests(self) -> list[Any]: ...

    def evaluations_requests(self) -> list[Any]: ...

    def wait_for_requests(self, num: int, *, wait_loops: int = 30, sort_by_start: bool = True) -> list[Any]:
        """Wait for `num` LLMobs requests to be received from the test agent."""

    def wait_for_evaluations_requests(self, num: int, *, wait_loops: int = 30) -> list[Any]:
        """Wait for `num` LLMobs evaluations requests to be received from the test agent."""


class Logs:
    """Logs the library sent to the test agent."""

    def get(self) -> list[Any]: ...

    def wait_for_num_payloads(self, num: int, wait_loops: int = 30) -> list[Any]:
        """Wait for `num` logs to be received from the test agent."""


class Flares:
    """Tracer flares the library sent to the test agent."""

    def get(self) -> list[dict[str, Any]]: ...

    def wait_for(self, case_id: str | None = None, *, wait_loops: int = 100) -> dict[str, Any]:
        """Wait for the tracer-flare to be received by the test agent."""


class TestAgent:
    """API to interact with the test agent server running in a docker container.

    Product groups hold each product's reads, actions and waits. Group methods don't clear what the agent recorded:
    call `clear()` after a wait when the next wait must only see new data.
    """

    host: str
    host_port: int
    container_port: int
    otlp_http_host_port: int
    container_name: str
    network: str

    traces: Traces
    remote_config: RemoteConfig
    telemetry: Telemetry
    stats: Stats
    otlp: Otlp
    llmobs: LLMObs
    logs: Logs
    flares: Flares

    def clear(self) -> None:
        """Drop what the agent recorded for every product. The remote config it serves stays."""

    def info(self) -> dict[str, Any]: ...

    def requests(self) -> list[AgentRequest]: ...

    @contextmanager
    def vcr_context(self, cassette_prefix: str = "", **test_params_for_cassette_prefix: Any) -> Generator[None]:  # noqa: ANN401
        """Starts a VCR context manager, which will prefix all recorded cassettes from the test agent with the
        given prefix. If no prefix is provided, the test name will be used.
        """


def wait_for_crash_reports(timeout: float = 10, poll_interval: float = 0.1, settle_time: float = 1) -> list[dict]: ...


__all__ = [
    "APM_TRACING_CAPABILITIES",
    "APM_TRACING_ENV_VAR_NAMES",
    "AUTO_DROP_KEY",
    "AUTO_KEEP_KEY",
    "LEGACY_APM_TRACING_CAPABILITIES",
    "MANUAL_DROP_KEY",
    "MANUAL_KEEP_KEY",
    "ORIGIN",
    "SAMPLING_AGENT_PRIORITY_RATE",
    "SAMPLING_DECISION_MAKER_KEY",
    "SAMPLING_LIMIT_PRIORITY_RATE",
    "SAMPLING_PRIORITY_KEY",
    "SAMPLING_RULE_PRIORITY_RATE",
    "SINGLE_SPAN_SAMPLING_MAX_PER_SEC",
    "SINGLE_SPAN_SAMPLING_MECHANISM",
    "SINGLE_SPAN_SAMPLING_MECHANISM_VALUE",
    "SINGLE_SPAN_SAMPLING_RATE",
    "SPAN_MEASURED_KEY",
    "TRACE_SOURCE_PROPAGATION_KEY",
    "USER_KEEP",
    "AgentRequest",
    "AgentRequestV06Stats",
    "Capabilities",
    "Flares",
    "LLMObs",
    "Logs",
    "Otlp",
    "RemoteConfig",
    "RemoteConfigApplyState",
    "SamplingMechanism",
    "SamplingPriority",
    "Span",
    "Stats",
    "Telemetry",
    "TestAgent",
    "Trace",
    "TraceSource",
    "Traces",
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
    "is_same_boolean",
    "resolve_sdk_configuration_contract",
    "resolve_sdk_configuration_support",
    "retrieve_span_events",
    "retrieve_span_links",
    "span_has_no_parent",
    "span_link_trace_id_equals",
    "span_link_trace_ids_equal",
    "to_sdk_config_payload",
    "wait_for_crash_reports",
]

# mypy: disable-error-code="empty-body"
"""Record of the agent: what it sent to the backend (received by the mocked backend), and its logs.

with_api_key: only requests sent with this API key. Each sender (agent, library, serverless-init...)
uses its own key, it tells where a request comes from.
"""

from collections.abc import Callable, Iterable, Iterator
from typing import Any

from utils._weblog import HttpResponse
from utils.components._logs import LogsRecord
from utils.dd_types import AgentTraceFormat, DataDogAgentSpan, DataDogAgentTrace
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
    SpanKind,
    StatusCode,
)
from utils.dd_types import (
    is_same_boolean,
)
from utils.interfaces._library.miscs import (
    validate_process_tags,
    validate_process_tags_svc,
)

stdout: LogsRecord
"""Standard output of the agent. Complete only once the agent stopped: reading it before raises an error."""


def get_traces(
    request: HttpResponse | None = None, *, with_api_key: str | None = None
) -> Iterator[tuple[dict, DataDogAgentTrace]]:
    """Attempts to fetch the traces the agent submitted to the mocked backend.

    When a valid request is given, then we filter the spans to the ones sampled
    during that request's execution, and only return those.

    Yields (data, trace) tuples.
    """


def get_spans(
    request: HttpResponse | None = None, *, with_api_key: str | None = None
) -> Iterator[tuple[dict, DataDogAgentSpan]]:
    """Attempts to fetch the spans the agent submitted to the mocked backend.

    When a valid request is given, then we filter the spans to the ones sampled
    during that request's execution, and only return those.

    Yields (data, span) tuples.
    """


def get_spans_list(
    request: HttpResponse | None = None, *, with_api_key: str | None = None
) -> list[DataDogAgentSpan]: ...


def get_appsec_data(
    request: HttpResponse, *, with_api_key: str | None = None
) -> Iterator[tuple[dict[str, Any], DataDogAgentSpan, dict[str, Any]]]: ...


def get_profiling_data(*, with_api_key: str | None = None) -> Iterator[dict]: ...


def get_telemetry_data(*, flatten_message_batches: bool = True, with_api_key: str | None = None) -> Iterator[dict]: ...


def get_metrics(*, with_api_key: str | None = None) -> Iterator[tuple[dict, dict]]:
    """Attempts to fetch the metrics the agent submitted to the mocked backend."""


def get_sketches(*, with_api_key: str | None = None) -> Iterator[tuple[dict, dict]]:
    """Attempts to fetch the sketches the agent submitted to the mocked backend."""


def get_dsm_data(*, with_api_key: str | None = None) -> Iterator[dict]: ...


def get_stats(resource: str | list[str] = "", *, with_api_key: str | None = None) -> Iterator[dict]:
    """Attempts to fetch the stats the agent submitted to the mocked backend.

    When a valid request is given, then we filter the stats to the ones sampled
    during that request's execution, and only return those.
    """


def assert_trace_exists(request: HttpResponse, *, with_api_key: str | None = None) -> None: ...


def assert_headers_presence(
    path_filter: Iterable[str] | str | None,
    request_headers: Iterable[str] = (),
    response_headers: Iterable[str] = (),
    check_condition: Callable[[dict], bool] | None = None,
) -> None:
    """Assert that a header is present on all requests"""


__all__ = [
    "SAMPLING_PRIORITY_KEY",
    "SINGLE_SPAN_SAMPLING_MAX_PER_SEC",
    "SINGLE_SPAN_SAMPLING_MECHANISM",
    "SINGLE_SPAN_SAMPLING_MECHANISM_VALUE",
    "SINGLE_SPAN_SAMPLING_RATE",
    "TRACE_SOURCE_PROPAGATION_KEY",
    "AgentTraceFormat",
    "DataDogAgentSpan",
    "DataDogAgentTrace",
    "LogsRecord",
    "SamplingMechanism",
    "SamplingPriority",
    "SpanKind",
    "StatusCode",
    "TraceSource",
    "assert_headers_presence",
    "assert_trace_exists",
    "get_appsec_data",
    "get_dsm_data",
    "get_metrics",
    "get_profiling_data",
    "get_sketches",
    "get_spans",
    "get_spans_list",
    "get_stats",
    "get_telemetry_data",
    "get_traces",
    "is_same_boolean",
    "stdout",
    "validate_process_tags",
    "validate_process_tags_svc",
]

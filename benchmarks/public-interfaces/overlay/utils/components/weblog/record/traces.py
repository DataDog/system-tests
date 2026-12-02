# mypy: disable-error-code="empty-body"
"""Traces the weblog's library sent to the agent."""

from collections.abc import Callable, Iterator

from utils._weblog import GrpcResponse, HttpResponse
from utils.dd_types import DataDogLibrarySpan, DataDogLibraryTrace, DataDogSpanLink, LibraryTraceFormat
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

trace_paths: list[str]
"""Agent endpoints the library sends traces to."""


def get_traces(request: HttpResponse | GrpcResponse | None = None) -> Iterator[tuple[dict, DataDogLibraryTrace]]: ...


def get_spans(
    request: HttpResponse | None = None, *, full_trace: bool = False
) -> Iterator[tuple[dict, DataDogLibraryTrace, DataDogLibrarySpan]]:
    """Iterate over all spans reported by the tracer to the agent.

    If request is not None and full_trace is False, only span triggered by that request will be
    returned.
    If request is not None and full_trace is True, all spans from a trace triggered by that
    request will be returned.
    """


def get_root_spans(request: HttpResponse | None = None) -> Iterator[tuple[DataDogLibraryTrace, DataDogLibrarySpan]]: ...


def get_root_span(request: HttpResponse) -> DataDogLibrarySpan:
    """Get the root span associated with a given request. This function will fail
    if a request is not given, if there is no root span, or if there
    is more than one root span. For special cases, use get_root_spans.
    """


def validate_all_traces(validator: Callable[[dict], None], *, allow_no_trace: bool = False) -> None: ...


def validate_one_trace(request: HttpResponse, validator: Callable[[DataDogLibraryTrace], bool]) -> None:
    """Will call validator() on all traces trigerred by request. validator() returns a boolean :
    * True : the payload satisfies the condition, validate_one returns in success
    * False : the payload is ignored
    * If validator() raise an exception. the validate_one will fail

    If no payload satisfies validator(), then validate_one will fail
    """


def validate_one_span(
    request: HttpResponse | None = None,
    *,
    validator: Callable[[DataDogLibrarySpan], bool],
    full_trace: bool = False,
) -> None:
    """Will call validator() on all spans (eventually filtered on span trigerred by request).

    validator() returns a boolean :
    * True : the payload satisfies the condition, validate_one returns in success
    * False : the payload is ignored
    * If validator() raise an exception. the validate_one will fail

    If no payload satisfies validator(), then validate_one will fail
    """


def validate_all_spans(
    request: HttpResponse | None = None,
    *,
    validator: Callable[[DataDogLibrarySpan], None],
    full_trace: bool = False,
    allow_no_data: bool = False,
) -> None:
    """Will call validator() on all spans (eventually filtered on span trigerred by request)
    If ever a validator raise an exception, the validation will fail
    """


def add_span_tag_validation(
    request: HttpResponse | None = None,
    tags: dict | None = None,
    *,
    value_as_regular_expression: bool = False,
    full_trace: bool = False,
) -> None: ...


def assert_trace_exists(request: HttpResponse, span_type: str | None = None) -> None: ...


def assert_receive_request_root_trace() -> None:
    """Asserts that a trace for a request has been sent to the agent"""


def assert_trace_id_uniqueness() -> None: ...


__all__ = [
    "SAMPLING_PRIORITY_KEY",
    "SINGLE_SPAN_SAMPLING_MAX_PER_SEC",
    "SINGLE_SPAN_SAMPLING_MECHANISM",
    "SINGLE_SPAN_SAMPLING_MECHANISM_VALUE",
    "SINGLE_SPAN_SAMPLING_RATE",
    "TRACE_SOURCE_PROPAGATION_KEY",
    "DataDogLibrarySpan",
    "DataDogLibraryTrace",
    "DataDogSpanLink",
    "LibraryTraceFormat",
    "SamplingMechanism",
    "SamplingPriority",
    "SpanKind",
    "StatusCode",
    "TraceSource",
    "add_span_tag_validation",
    "assert_receive_request_root_trace",
    "assert_trace_exists",
    "assert_trace_id_uniqueness",
    "get_root_span",
    "get_root_spans",
    "get_spans",
    "get_traces",
    "is_same_boolean",
    "trace_paths",
    "validate_all_spans",
    "validate_all_traces",
    "validate_one_span",
    "validate_one_trace",
]

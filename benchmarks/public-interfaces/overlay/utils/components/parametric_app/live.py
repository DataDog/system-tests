"""Live handle of the parametric app: calls to the tracer API (spans, propagation, flush, OpenTelemetry,
feature flags...).

The `test_library` fixture gives a `ParametricApp` started for the test, with the environment set by the
`library_env` fixture (override it with `pytest.mark.parametrize("library_env", [...])`). Leaving its
context (`with test_library:`) flushes the library.
"""

from opentelemetry.trace import SpanKind, StatusCode

from utils.docker_fixtures._test_clients._test_client_parametric import (
    Event,
    SpanResponse,
    StartSpanResponse,
)
from utils.docker_fixtures._test_clients._test_client_parametric import ParametricTestClientApi as ParametricApp
from utils.docker_fixtures._test_clients._test_client_parametric import _TestOtelSpan as TestOtelSpan
from utils.docker_fixtures._test_clients._test_client_parametric import _TestSpan as TestSpan
from utils.docker_fixtures.parametric import Link, LogLevel
from utils.docker_fixtures.spec.llm_observability import (
    ApmSpanRequest,
    DatasetCreateRequest,
    DatasetResponse,
    LlmObsAnnotationContextRequest,
    LlmObsAnnotationRequest,
    LlmObsSpanRequest,
    SpanRequest,
)
from utils.docker_fixtures.spec.otel_trace import OtelSpanContext
from utils.docker_fixtures.spec.tracecontext import (
    TRACECONTEXT_FLAGS_SET,
    Traceparent,
    Tracestate,
    get_traceparent,
    get_tracecontext,
    get_tracestate,
)

__all__ = [
    "TRACECONTEXT_FLAGS_SET",
    "ApmSpanRequest",
    "DatasetCreateRequest",
    "DatasetResponse",
    "Event",
    "Link",
    "LlmObsAnnotationContextRequest",
    "LlmObsAnnotationRequest",
    "LlmObsSpanRequest",
    "LogLevel",
    "OtelSpanContext",
    "ParametricApp",
    "SpanKind",
    "SpanRequest",
    "SpanResponse",
    "StartSpanResponse",
    "StatusCode",
    "TestOtelSpan",
    "TestSpan",
    "Traceparent",
    "Tracestate",
    "get_tracecontext",
    "get_traceparent",
    "get_tracestate",
]

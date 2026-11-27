# mypy: disable-error-code="empty-body"
"""What the weblog's OpenTelemetry SDK exported (OTLP), captured by the proxy."""

from collections.abc import Iterator
from typing import Any

from utils._weblog import HttpResponse


def get_otel_trace_id(request: HttpResponse) -> Iterator[str]: ...


def get_otel_spans(request: HttpResponse) -> Iterator[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]: ...


__all__ = ["get_otel_spans", "get_otel_trace_id"]

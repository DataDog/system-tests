# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2021 Datadog, Inc.

"""Validate data flow between agent and backend"""

import base64
import binascii
from collections.abc import Iterable, Iterator
from http import HTTPStatus
import re
import threading
from typing import Any

from utils._logger import logger
from utils._weblog import HttpResponse
from utils.dd_constants import SpanKind
from utils.interfaces._core import ProxyBasedInterfaceValidator


_OTLP_TRACE_ID_BYTES = 16
_OTLP_ACCEPTED_STATUSES = frozenset({HTTPStatus.OK, HTTPStatus.ACCEPTED})
_OTLP_CLIENT_SPAN_KINDS = frozenset(
    {SpanKind.CLIENT.value, f"SPAN_KIND_{SpanKind.CLIENT.name}", str(SpanKind.CLIENT.value)}
)
_OTLP_HTTP_CLIENT_ATTRIBUTE_KEYS = (
    "http.request.method",
    "http.method",
    "url.full",
    "http.url",
    "http.response.status_code",
    "http.status_code",
    "http.host",
    "http.target",
    "http.scheme",
)


def otlp_trace_id_to_hex(tid: str | None) -> str:
    """Normalize an OTLP traceId field to a 32-char lowercase hex string.

    JSON Protobuf encoding emits the field as a hex string. Binary Protobuf encoding emits
    16 raw bytes, which the proxy renders as a standard-base64 string. Returns "" if the
    input is empty or doesn't decode to a 16-byte ID.
    """
    if not tid:
        return ""
    if re.fullmatch(r"[0-9a-fA-F]{32}", tid):
        return tid.lower()
    try:
        decoded = base64.b64decode(tid, validate=True)
    except (ValueError, binascii.Error):
        return ""
    if len(decoded) != _OTLP_TRACE_ID_BYTES:
        return ""
    return decoded.hex()


def is_otel_span_for_request(span: dict[str, Any], request_id: str) -> bool:
    """Match a request without letting a test-only tag override standard user-agent tags."""
    attributes = span.get("attributes", {})
    # The proxy can leave an empty OTLP attribute list unchanged.
    if not isinstance(attributes, dict):
        return False
    user_agents = [
        attributes[key]
        for key in ("http.request.headers.user-agent", "http.useragent", "user_agent.original")
        if attributes.get(key)
    ]
    if not user_agents:
        user_agents = [attributes.get("system_tests.request.user_agent")]
    return bool(request_id) and any(isinstance(value, str) and request_id in value for value in user_agents)


def is_otel_http_client_span(span: dict[str, Any]) -> bool:
    """Return True if an OTLP span is an HTTP CLIENT span based on kind and HTTP attributes.

    Selection intentionally avoids inspecting the protobuf ``Span.type`` field (``span.get("type")``)
    so tests asserting ``Span.type`` do not filter on the field under test.
    """
    kind = span.get("kind")
    if isinstance(kind, bool) or kind not in _OTLP_CLIENT_SPAN_KINDS:
        return False
    attributes = span.get("attributes")
    if not isinstance(attributes, dict):
        return False
    return attributes.get("span.type") == "http" or any(
        attributes.get(key) not in (None, "") for key in _OTLP_HTTP_CLIENT_ATTRIBUTE_KEYS
    )


def _is_accepted_otlp_export(data: dict[str, Any], accepted_by: str) -> bool:
    response = data.get("response") or {}
    if data.get("host") != accepted_by or response.get("status_code") not in _OTLP_ACCEPTED_STATUSES:
        return False
    # OTLP uses 2xx even for partial success. A rejected batch does
    # not tell us which individual spans the receiver accepted.
    partial = (response.get("content") or {}).get("partialSuccess") or {}
    return not int(partial.get("rejectedSpans", 0))


def _iter_raw_otel_spans(
    data_items: Iterable[dict[str, Any]],
) -> Iterator[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]:
    for data in data_items:
        content = (data.get("request") or {}).get("content")
        if not isinstance(content, dict):
            continue
        logger.debug(f"[get_otel_spans] content: {content}")
        for resource_span in content.get("resourceSpans") or []:
            for scope_span in resource_span.get("scopeSpans") or []:
                for span in scope_span.get("spans") or []:
                    yield data, resource_span, span


def iter_otel_trace_ids(
    data_items: Iterable[dict[str, Any]],
    request: HttpResponse,
    *,
    accepted_by: str | None = None,
) -> Iterator[str | None]:
    """Yield matching OTLP trace IDs from recorded `/v1/traces` payloads."""
    rid = request.get_rid()
    if rid:
        logger.debug(f"Try to find traces related to request {rid}")

    accepted = (data for data in data_items if accepted_by is None or _is_accepted_otlp_export(data, accepted_by))
    for _, _, span in _iter_raw_otel_spans(accepted):
        if is_otel_span_for_request(span, rid):
            yield span.get("trace_id") or span.get("traceId")


def iter_otel_spans(
    data_items: Iterable[dict[str, Any]],
    request: HttpResponse | None = None,
) -> Iterator[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]:
    """Yield ``(data, resource_span, span)`` records from recorded OTLP `/v1/traces` payloads.

    When ``request`` is provided, return matching request spans and all of their descendants
    (even when child spans were exported before their parent). When ``request`` is ``None``,
    yield every recorded span in arrival order.
    """
    if request is None:
        yield from _iter_raw_otel_spans(data_items)
        return

    rid = request.get_rid()
    if rid:
        logger.debug(f"Try to find traces related to request {rid}")

    span_records = list(_iter_raw_otel_spans(data_items))
    correlated_indexes: set[int] = set()
    correlated_span_ids: set[str] = set()

    for index, (_, _, span) in enumerate(span_records):
        if is_otel_span_for_request(span, rid):
            correlated_indexes.add(index)
            if span_id := span.get("spanId"):
                correlated_span_ids.add(span_id)

    # Child spans can be exported before their parent. Resolve the complete descendant set
    # only after collecting every payload, so export order does not affect correlation.
    found_descendant = True
    while found_descendant:
        found_descendant = False
        for index, (_, _, span) in enumerate(span_records):
            if index in correlated_indexes or span.get("parentSpanId") not in correlated_span_ids:
                continue
            correlated_indexes.add(index)
            if span_id := span.get("spanId"):
                correlated_span_ids.add(span_id)
            found_descendant = True

    for index in sorted(correlated_indexes):
        yield span_records[index]


class OpenTelemetryInterfaceValidator(ProxyBasedInterfaceValidator):
    """Validated communication between open telemetry and datadog backend"""

    def __init__(self):
        super().__init__("open_telemetry")
        self.ready = threading.Event()

    def ingest_file(self, src_path: str):
        self.ready.set()
        return super().ingest_file(src_path)

    def get_otel_trace_id(self, request: HttpResponse, *, accepted_by: str | None = None) -> Iterator[str | None]:
        """Yield matching trace IDs, optionally requiring successful delivery to a specific host."""
        # Paths filter intercepted OTLP export requests (weblog → proxy), not weblog or backend URLs: the agent, the
        # collector and the agentless intake all use the standard OTLP path
        yield from iter_otel_trace_ids(
            self.get_data(path_filters=["/v1/traces"]),
            request,
            accepted_by=accepted_by,
        )

    def get_otel_spans(self, request: HttpResponse) -> Iterator[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]:
        for data, _, span in iter_otel_spans(self.get_data(path_filters=["/v1/traces"]), request):
            req = data.get("request") or {}
            yield req, req.get("content") or {}, span

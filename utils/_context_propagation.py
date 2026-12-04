# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2026 Datadog, Inc.

"""Shared fixture builders and wire-header assertions for context propagation E2E tests."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
from typing import Any
from urllib.parse import unquote

_TRACEPARENT_RE = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")
_ZERO_TRACE_ID = "0" * 32
_ZERO_SPAN_ID = "0" * 16


@dataclass(frozen=True)
class PropagationCase:
    """Deterministic inbound propagation headers and expected propagated values."""

    trace_id: str
    parent_id: str
    trace_flags: str
    tracestate_vendor_key: str
    tracestate_vendor_value: str
    baggage_items: dict[str, str]
    ot_baggage_key: str
    ot_baggage_value: str
    canary_header: str
    canary_value: str

    @property
    def traceparent(self) -> str:
        return f"00-{self.trace_id}-{self.parent_id}-{self.trace_flags}"

    @property
    def tracestate(self) -> str:
        return f"{self.tracestate_vendor_key}={self.tracestate_vendor_value}"

    @property
    def baggage(self) -> str:
        return ",".join(f"{k}={v}" for k, v in self.baggage_items.items())

    @property
    def ot_baggage_header(self) -> str:
        return f"ot-baggage-{self.ot_baggage_key}"

    @property
    def dd_trace_id_low(self) -> str:
        return str(int(self.trace_id[16:], 16))

    @property
    def dd_trace_id_high_hex(self) -> str:
        return self.trace_id[:16]

    @property
    def dd_parent_id_dec(self) -> str:
        return str(int(self.parent_id, 16))

    def w3c_headers(self) -> dict[str, str]:
        return {
            "traceparent": self.traceparent,
            "tracestate": self.tracestate,
            "baggage": self.baggage,
            self.ot_baggage_header: self.ot_baggage_value,
            self.canary_header: self.canary_value,
        }

    def datadog_headers(self) -> dict[str, str]:
        return {
            "x-datadog-trace-id": self.dd_trace_id_low,
            "x-datadog-parent-id": self.dd_parent_id_dec,
            "x-datadog-sampling-priority": "1",
            "x-datadog-tags": f"_dd.p.tid={self.dd_trace_id_high_hex}",
            "baggage": self.baggage,
            self.ot_baggage_header: self.ot_baggage_value,
            self.canary_header: self.canary_value,
        }


def _hex_digest(seed: str, length: int) -> str:
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:length]
    # Guarantee non-zero trace/span IDs.
    if set(digest) == {"0"}:
        return "1" + digest[1:]
    return digest


def make_propagation_case(seed: str) -> PropagationCase:
    """Create a deterministic set of propagation headers for a given test seed."""
    token = _hex_digest(f"token:{seed}", 12)
    return PropagationCase(
        trace_id=_hex_digest(f"trace:{seed}", 32),
        parent_id=_hex_digest(f"parent:{seed}", 16),
        trace_flags="01",
        tracestate_vendor_key="signadot",
        tracestate_vendor_value=f"keep-{token}",
        baggage_items={
            "routing-key": f"rk-{token}",
            "extra-key": f"ex-{token}",
        },
        ot_baggage_key="ot-routing-key",
        ot_baggage_value=f"ot-{token}",
        canary_header="x-cp-canary",
        canary_value=f"canary-{token}",
    )


def normalize_headers(raw: Any) -> dict[str, list[str]]:  # noqa: ANN401
    """Normalize headers from weblog JSON responses into lowercase key -> list[str].

    Supports dict[str, str], dict[str, list[str]], and list[{"key": ..., "value": ...}].
    """
    normalized: dict[str, list[str]] = {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            low_key = str(key).lower()
            if isinstance(value, list):
                normalized.setdefault(low_key, []).extend(str(v) for v in value)
            elif value is not None:
                normalized.setdefault(low_key, []).append(str(value))
    elif isinstance(raw, list):
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            key = entry.get("key") or entry.get("name")
            value = entry.get("value")
            if key is not None and value is not None:
                normalized.setdefault(str(key).lower(), []).append(str(value))
    return normalized


def parse_baggage(values: list[str]) -> dict[str, str]:
    """Parse one or more W3C baggage header values into key -> value pairs."""
    items: dict[str, str] = {}
    for raw in values:
        for raw_member in raw.split(","):
            member = raw_member.strip()
            if not member:
                continue
            # Strip optional ;property=val suffixes per W3C Baggage spec.
            kv = member.split(";", 1)[0].strip()
            if "=" not in kv:
                continue
            k, v = kv.split("=", 1)
            k = k.strip()
            if k:
                items[k] = unquote(v.strip())
    return items


def parse_tracestate(values: list[str]) -> dict[str, str]:
    """Parse one or more W3C tracestate header values into vendor_key -> value pairs."""
    entries: dict[str, str] = {}
    for raw in values:
        for raw_member in raw.split(","):
            member = raw_member.strip()
            if "=" not in member:
                continue
            k, v = member.split("=", 1)
            k = k.strip()
            if k:
                entries[k] = v.strip()
    return entries


def assert_traceparent(
    headers: dict[str, list[str]],
    case: PropagationCase,
    *,
    require_new_span_id: bool = True,
) -> tuple[str, str, str]:
    """Assert W3C traceparent propagates the trace ID, flags, and a fresh span ID."""
    values = headers.get("traceparent", [])
    assert values, f"Missing 'traceparent' header; observed keys: {sorted(headers.keys())}"
    tp = values[0].strip().lower()
    match = _TRACEPARENT_RE.match(tp)
    assert match is not None, f"Malformed traceparent header: {tp!r}"
    trace_id, span_id, flags = match.groups()
    assert trace_id != _ZERO_TRACE_ID, f"traceparent has all-zero trace_id: {tp!r}"
    assert span_id != _ZERO_SPAN_ID, f"traceparent has all-zero span_id: {tp!r}"
    assert trace_id == case.trace_id, f"Expected trace_id {case.trace_id}, got {trace_id} (traceparent={tp!r})"
    if require_new_span_id:
        assert span_id != case.parent_id, f"Expected a new child span_id, but got inbound parent_id {case.parent_id}"
    expected_sampled = int(case.trace_flags, 16) & 0x01
    observed_sampled = int(flags, 16) & 0x01
    assert observed_sampled == expected_sampled, (
        f"Expected sampled bit {expected_sampled} (from {case.trace_flags!r}), got {observed_sampled} "
        f"(flags={flags!r}, traceparent={tp!r})"
    )
    return trace_id, span_id, flags


def assert_tracestate_vendor(headers: dict[str, list[str]], case: PropagationCase) -> None:
    """Assert an unknown third-party tracestate vendor entry is preserved."""
    values = headers.get("tracestate", [])
    assert values, f"Missing 'tracestate' header; observed keys: {sorted(headers.keys())}"
    entries = parse_tracestate(values)
    assert case.tracestate_vendor_key in entries, (
        f"Third-party tracestate entry {case.tracestate_vendor_key!r} was dropped; observed tracestate={values!r}"
    )
    assert entries[case.tracestate_vendor_key] == case.tracestate_vendor_value, (
        f"Expected tracestate {case.tracestate_vendor_key}={case.tracestate_vendor_value!r}, "
        f"got {entries[case.tracestate_vendor_key]!r}"
    )


def assert_baggage(headers: dict[str, list[str]], case: PropagationCase) -> None:
    """Assert all W3C baggage items are preserved."""
    values = headers.get("baggage", [])
    assert values, f"Missing 'baggage' header; observed keys: {sorted(headers.keys())}"
    parsed = parse_baggage(values)
    for key, expected in case.baggage_items.items():
        assert parsed.get(key) == expected, (
            f"Expected baggage item {key}={expected!r}, got {parsed.get(key)!r} (raw={values!r})"
        )


def assert_ot_baggage(headers: dict[str, list[str]], case: PropagationCase) -> None:
    """Assert legacy OpenTracing ot-baggage-* header is preserved."""
    header_name = case.ot_baggage_header
    values = headers.get(header_name, [])
    assert values, f"Missing {header_name!r} header; observed keys: {sorted(headers.keys())}"
    assert case.ot_baggage_value in values, f"Expected {header_name}={case.ot_baggage_value!r}, got {values!r}"


def assert_datadog_headers(
    headers: dict[str, list[str]],
    case: PropagationCase,
    *,
    require_new_parent_id: bool = True,
) -> None:
    """Assert Datadog native x-datadog-trace-id and x-datadog-parent-id headers propagate."""
    trace_ids = headers.get("x-datadog-trace-id", [])
    parent_ids = headers.get("x-datadog-parent-id", [])
    assert trace_ids, f"Missing 'x-datadog-trace-id' header; observed keys: {sorted(headers.keys())}"
    assert parent_ids, f"Missing 'x-datadog-parent-id' header; observed keys: {sorted(headers.keys())}"
    assert trace_ids[0].strip() == case.dd_trace_id_low, (
        f"Expected x-datadog-trace-id={case.dd_trace_id_low}, got {trace_ids[0]!r}"
    )
    parent_raw = parent_ids[0].strip()
    assert parent_raw.isdigit(), f"Invalid x-datadog-parent-id: {parent_raw!r}"
    assert int(parent_raw) > 0, f"Invalid x-datadog-parent-id: {parent_raw!r}"
    if require_new_parent_id:
        assert parent_raw != case.dd_parent_id_dec, (
            f"Expected new x-datadog-parent-id, got inbound parent {case.dd_parent_id_dec}"
        )


def assert_canary_not_leaked(headers: dict[str, list[str]], case: PropagationCase) -> None:
    """Assert an unrelated custom canary header is not propagated across service boundaries."""
    assert case.canary_header not in headers, (
        f"Unrelated canary header {case.canary_header!r} was leaked across boundary: {headers[case.canary_header]!r}"
    )

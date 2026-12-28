# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2026 Datadog, Inc.

from dataclasses import dataclass
import hashlib
import json
import re
from http import HTTPStatus
from typing import Any, ClassVar
from urllib.parse import unquote

from utils import HttpResponse, interfaces

_TRACEPARENT_RE = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")
_ZERO_TRACE_ID = "0" * 32
_ZERO_SPAN_ID = "0" * 16


@dataclass(frozen=True)
class PropagationCase:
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
    if set(digest) == {"0"}:
        return "1" + digest[1:]
    return digest


def make_propagation_case(seed: str) -> PropagationCase:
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
    items: dict[str, str] = {}
    for raw in values:
        for raw_member in raw.split(","):
            member = raw_member.strip()
            if not member:
                continue
            kv = member.split(";", 1)[0].strip()
            if "=" not in kv:
                continue
            k, v = kv.split("=", 1)
            k = k.strip()
            if k:
                items[k] = unquote(v.strip())
    return items


def parse_tracestate(values: list[str]) -> dict[str, str]:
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


def parse_traceparent(headers: dict[str, list[str]]) -> tuple[str, str, str]:
    values = headers.get("traceparent", [])
    assert values, f"Missing 'traceparent' header; observed keys: {sorted(headers.keys())}"
    tp = values[0].strip().lower()
    match = _TRACEPARENT_RE.match(tp)
    assert match is not None, f"Malformed traceparent header: {tp!r}"
    trace_id, span_id, flags = match.groups()
    assert trace_id != _ZERO_TRACE_ID, f"traceparent has all-zero trace_id: {tp!r}"
    assert span_id != _ZERO_SPAN_ID, f"traceparent has all-zero span_id: {tp!r}"
    return trace_id, span_id, flags


def assert_traceparent(
    headers: dict[str, list[str]],
    case: PropagationCase,
    *,
    require_new_span_id: bool = True,
) -> tuple[str, str, str]:
    trace_id, span_id, flags = parse_traceparent(headers)
    assert trace_id == case.trace_id, (
        f"Expected trace_id {case.trace_id}, got {trace_id} (span_id={span_id!r}, flags={flags!r})"
    )
    if require_new_span_id:
        assert span_id != case.parent_id, f"Expected a new child span_id, but got inbound parent_id {case.parent_id}"
    expected_sampled = int(case.trace_flags, 16) & 0x01
    observed_sampled = int(flags, 16) & 0x01
    assert observed_sampled == expected_sampled, (
        f"Expected sampled bit {expected_sampled} (from {case.trace_flags!r}), got {observed_sampled} "
        f"(flags={flags!r}, trace_id={trace_id!r})"
    )
    return trace_id, span_id, flags


def assert_tracestate_vendor(headers: dict[str, list[str]], case: PropagationCase) -> None:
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
    values = headers.get("baggage", [])
    assert values, f"Missing 'baggage' header; observed keys: {sorted(headers.keys())}"
    parsed = parse_baggage(values)
    for key, expected in case.baggage_items.items():
        assert parsed.get(key) == expected, (
            f"Expected baggage item {key}={expected!r}, got {parsed.get(key)!r} (raw={values!r})"
        )


def assert_ot_baggage(headers: dict[str, list[str]], case: PropagationCase) -> None:
    header_name = case.ot_baggage_header
    values = headers.get(header_name, [])
    assert values, f"Missing {header_name!r} header; observed keys: {sorted(headers.keys())}"
    assert case.ot_baggage_value in values, f"Expected {header_name}={case.ot_baggage_value!r}, got {values!r}"


def _datadog_trace_and_parent(headers: dict[str, list[str]]) -> tuple[str, str]:
    trace_ids = headers.get("x-datadog-trace-id", [])
    parent_ids = headers.get("x-datadog-parent-id", [])
    assert trace_ids, f"Missing 'x-datadog-trace-id' header; observed keys: {sorted(headers.keys())}"
    assert parent_ids, f"Missing 'x-datadog-parent-id' header; observed keys: {sorted(headers.keys())}"
    parent_raw = parent_ids[0].strip()
    assert parent_raw.isdigit(), f"Invalid x-datadog-parent-id: {parent_raw!r}"
    assert int(parent_raw) > 0, f"Invalid x-datadog-parent-id: {parent_raw!r}"
    return trace_ids[0].strip(), parent_raw


def assert_datadog_headers(
    headers: dict[str, list[str]],
    case: PropagationCase,
    *,
    require_new_parent_id: bool = True,
) -> None:
    trace_raw, parent_raw = _datadog_trace_and_parent(headers)
    assert trace_raw == case.dd_trace_id_low, f"Expected x-datadog-trace-id={case.dd_trace_id_low}, got {trace_raw!r}"
    if require_new_parent_id:
        assert parent_raw != case.dd_parent_id_dec, (
            f"Expected new x-datadog-parent-id, got inbound parent {case.dd_parent_id_dec}"
        )


def assert_canary_not_leaked(headers: dict[str, list[str]], case: PropagationCase) -> None:
    assert case.canary_header not in headers, (
        f"Unrelated canary header {case.canary_header!r} was leaked across boundary: {headers[case.canary_header]!r}"
    )


def assert_downstream_traceparent(downstream_headers: dict[str, list[str]], wire_headers: dict[str, list[str]]) -> None:
    wire_trace_id, wire_parent_id, wire_flags = parse_traceparent(wire_headers)
    trace_id, span_id, flags = parse_traceparent(downstream_headers)
    assert trace_id == wire_trace_id, (
        f"Downstream request is on trace {trace_id}, but the wire message carried {wire_trace_id}: "
        "the consumer did not extract the message context"
    )
    assert span_id != wire_parent_id, (
        f"Downstream request reuses the wire parent id {wire_parent_id} instead of continuing under a new span"
    )
    expected_sampled = int(wire_flags, 16) & 0x01
    observed_sampled = int(flags, 16) & 0x01
    assert observed_sampled == expected_sampled, (
        f"Expected sampled bit {expected_sampled} (from wire flags {wire_flags!r}), got {observed_sampled} "
        f"(flags={flags!r}, trace_id={trace_id!r})"
    )


def assert_downstream_datadog_headers(
    downstream_headers: dict[str, list[str]], wire_headers: dict[str, list[str]]
) -> None:
    wire_trace_id, wire_parent_id, _ = parse_traceparent(wire_headers)
    expected_trace_id = str(int(wire_trace_id[16:], 16))
    trace_ids = downstream_headers.get("x-datadog-trace-id", [])
    parent_ids = downstream_headers.get("x-datadog-parent-id", [])
    assert trace_ids, f"Missing 'x-datadog-trace-id' header; observed keys: {sorted(downstream_headers.keys())}"
    assert parent_ids, f"Missing 'x-datadog-parent-id' header; observed keys: {sorted(downstream_headers.keys())}"
    assert trace_ids[0].strip() == expected_trace_id, (
        f"Downstream request is on trace {trace_ids[0]!r}, but the wire message carried {expected_trace_id}: "
        "the consumer did not extract the message context"
    )
    parent_raw = parent_ids[0].strip()
    assert parent_raw.isdigit(), f"Invalid x-datadog-parent-id: {parent_raw!r}"
    assert int(parent_raw) > 0, f"Invalid x-datadog-parent-id: {parent_raw!r}"
    assert int(parent_raw) != int(wire_parent_id, 16), (
        f"Downstream request reuses the wire parent id {wire_parent_id} instead of continuing under a new span"
    )


class MessagingContextPropagationCase:
    DOWNSTREAM_URL: ClassVar[str] = "http://127.0.0.1:7777/returnheaders"

    seed: str
    production_response: HttpResponse
    consume_response: HttpResponse
    _payload: dict[str, Any] | None = None

    _produce_cache: ClassVar[tuple[str, HttpResponse, HttpResponse] | None] = None
    _consume_cache: ClassVar[tuple[str, HttpResponse, HttpResponse] | None] = None

    def _produce_pair(self) -> tuple[str, HttpResponse, HttpResponse]:
        raise NotImplementedError

    def _consume_pair(self) -> tuple[str, HttpResponse, HttpResponse]:
        raise NotImplementedError

    def _install_pair(self, pair: tuple[str, HttpResponse, HttpResponse]) -> None:
        self.seed, self.production_response, self.consume_response = pair
        self._payload = None

    @property
    def case(self) -> PropagationCase:
        return make_propagation_case(self.seed)

    def _ensure_produce_setup(self) -> None:
        cls = type(self)
        if cls._produce_cache is None:
            cls._produce_cache = self._produce_pair()
        self._install_pair(cls._produce_cache)

    def _ensure_consume_setup(self) -> None:
        cls = type(self)
        if cls._consume_cache is None:
            cls._consume_cache = self._consume_pair()
        self._install_pair(cls._consume_cache)

    def _consumed_payload(self) -> dict[str, Any]:
        if self._payload is None:
            assert self.production_response.status_code == HTTPStatus.OK, self.production_response.text
            assert self.consume_response.status_code == HTTPStatus.OK, self.consume_response.text
            self._payload = json.loads(self.consume_response.text)
        return self._payload

    def _wire_headers(self) -> dict[str, list[str]]:
        return normalize_headers(self._consumed_payload().get("headers"))

    def _downstream_headers(self) -> dict[str, list[str]]:
        payload = self._consumed_payload()
        downstream = payload.get("downstream_headers")
        assert downstream is not None, f"Consumer did not return downstream_headers: {payload}"
        return normalize_headers(downstream)

    def setup_produce_traceparent(self) -> None:
        self._ensure_produce_setup()

    def test_produce_traceparent(self) -> None:
        assert_traceparent(self._wire_headers(), self.case)

    def setup_produce_tracestate(self) -> None:
        self._ensure_produce_setup()

    def test_produce_tracestate(self) -> None:
        assert_tracestate_vendor(self._wire_headers(), self.case)

    def setup_produce_baggage(self) -> None:
        self._ensure_produce_setup()

    def test_produce_baggage(self) -> None:
        assert_baggage(self._wire_headers(), self.case)

    def setup_produce_ot_baggage(self) -> None:
        self._ensure_produce_setup()

    def test_produce_ot_baggage(self) -> None:
        assert_ot_baggage(self._wire_headers(), self.case)

    def setup_produce_datadog_headers(self) -> None:
        self._ensure_produce_setup()

    def test_produce_datadog_headers(self) -> None:
        assert_datadog_headers(self._wire_headers(), self.case)

    def setup_produce_canary_not_leaked(self) -> None:
        self._ensure_produce_setup()

    def test_produce_canary_not_leaked(self) -> None:
        wire_headers = self._wire_headers()
        assert_traceparent(wire_headers, self.case)
        assert_canary_not_leaked(wire_headers, self.case)

    def setup_consume_traceparent(self) -> None:
        self._ensure_consume_setup()

    def test_consume_traceparent(self) -> None:
        assert_traceparent(self._wire_headers(), self.case, require_new_span_id=False)
        assert_downstream_traceparent(self._downstream_headers(), self._wire_headers())

    def setup_consume_tracestate(self) -> None:
        self._ensure_consume_setup()

    def test_consume_tracestate(self) -> None:
        assert_tracestate_vendor(self._wire_headers(), self.case)
        assert_tracestate_vendor(self._downstream_headers(), self.case)

    def setup_consume_baggage(self) -> None:
        self._ensure_consume_setup()

    def test_consume_baggage(self) -> None:
        assert_baggage(self._wire_headers(), self.case)
        assert_baggage(self._downstream_headers(), self.case)

    def setup_consume_ot_baggage(self) -> None:
        self._ensure_consume_setup()

    def test_consume_ot_baggage(self) -> None:
        assert_ot_baggage(self._wire_headers(), self.case)
        assert_ot_baggage(self._downstream_headers(), self.case)

    def setup_consume_datadog_headers(self) -> None:
        self._ensure_consume_setup()

    def test_consume_datadog_headers(self) -> None:
        assert_traceparent(self._wire_headers(), self.case, require_new_span_id=False)
        assert_downstream_datadog_headers(self._downstream_headers(), self._wire_headers())

    def setup_consume_canary_not_leaked(self) -> None:
        self._ensure_consume_setup()

    def test_consume_canary_not_leaked(self) -> None:
        assert self.case.canary_header in self._wire_headers(), "Precondition: canary must be present on wire message"
        downstream_headers = self._downstream_headers()
        assert_downstream_traceparent(downstream_headers, self._wire_headers())
        assert_canary_not_leaked(downstream_headers, self.case)

    def setup_consume_receive_span(self) -> None:
        self._ensure_consume_setup()

    def test_consume_receive_span(self) -> None:
        wire_trace_id, wire_parent_id, _ = parse_traceparent(self._wire_headers())
        wire_parent_as_int = int(wire_parent_id, 16)
        receive_spans = [
            span
            for _, trace, span in interfaces.library.get_spans()
            if trace.trace_id_equals(int(wire_trace_id[16:], 16))
            and span.get("type") != "web"
            and int(span.get("parent_id") or 0) == wire_parent_as_int
        ]
        assert receive_spans, (
            f"No span parented to the wire message context {wire_parent_id} was reported: "
            "the consumer did not extract the message context"
        )

# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2021 Datadog, Inc.

"""Typed read-only view over deserialized OTLP spans carrying Datadog attributes and structured payloads."""

import base64
import binascii
from functools import cached_property
import json
import re
from typing import Any

from utils.proxy.trace_bytes_decoding import unpack_trace_bytes_msgpack
from utils.proxy.traces.trace_v1 import decode_appsec_s_value

_OTLP_TRACE_ID_BYTES = 16
_OTLP_SPAN_ID_BYTES = 8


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


def _is_zero_otlp_span_id(span_id: str) -> bool:
    if re.fullmatch(r"0{16}", span_id):
        return True
    try:
        decoded = base64.b64decode(span_id, validate=True)
    except (ValueError, binascii.Error):
        return False
    return len(decoded) == _OTLP_SPAN_ID_BYTES and all(byte == 0 for byte in decoded)


def _is_bytes_value_carrier(value: object) -> bool:
    return isinstance(value, dict) and set(value) == {"bytesValue"} and isinstance(value["bytesValue"], str)


class DataDogOtlpSpan:
    """Strict read-only view over a deserialized OTLP span recorded at `/v1/traces`.

    Exposes the same accessors as ``DataDogAgentSpan`` (``meta``, ``metrics``, ``get_tag``,
    ``get_sampling_priority``, ``get_structured_payloads``, ``get_span_resource``) without
    converting OTLP into Datadog intake format: it validates the exact OTLP wire attributes
    (MessagePack ``bytesValue`` payloads, JSON carrier tags, ``_dd.appsec.s.*`` schemas,
    native numeric metric types, and ``_sampling_priority_v1``).
    """

    def __init__(
        self,
        data: dict[str, Any],
        resource_span: dict[str, Any],
        raw_span: dict[str, Any],
    ) -> None:
        self.data = data
        self.resource_span = resource_span
        self.raw_span = raw_span

    @property
    def resource_attributes(self) -> dict[str, Any]:
        attrs = (self.resource_span.get("resource") or {}).get("attributes", {})
        return attrs if isinstance(attrs, dict) else {}

    @property
    def attributes(self) -> dict[str, Any]:
        attrs = self.raw_span.get("attributes", {})
        return attrs if isinstance(attrs, dict) else {}

    @property
    def trace_id(self) -> str:
        return otlp_trace_id_to_hex(self.raw_span.get("traceId") or self.raw_span.get("trace_id"))

    def is_root(self) -> bool:
        parent_span_id = self.raw_span.get("parentSpanId") or self.raw_span.get("parent_span_id")
        if not parent_span_id:
            return True
        return isinstance(parent_span_id, str) and _is_zero_otlp_span_id(parent_span_id)

    def get_reported_hostname(self) -> str | None:
        """Return the hostname carried on the OTLP resource or span (`DD_TRACE_REPORT_HOSTNAME=true`)."""
        for key in ("host.name", "datadog.host.name"):
            value = self.resource_attributes.get(key)
            if isinstance(value, str) and value:
                return value
        value = self.attributes.get("_dd.hostname")
        if isinstance(value, str) and value:
            return value
        return None

    @cached_property
    def meta(self) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in self.attributes.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                continue
            if _is_bytes_value_carrier(value):
                continue
            if key.startswith("_dd.appsec.s."):
                assert isinstance(value, str), f"Expected encoded schema string for {key!r}, got {type(value).__name__}"
                result[key] = decode_appsec_s_value(value)
            else:
                result[key] = value
        return result

    @cached_property
    def metrics(self) -> dict[str, Any]:
        return {
            key: value
            for key, value in self.attributes.items()
            if isinstance(value, (int, float)) and not isinstance(value, bool)
        }

    def get_tag(self, key: str, default: Any = None) -> Any:  # noqa: ANN401
        return self.meta.get(key, default)

    @staticmethod
    def _parse_sampling_priority(raw_span: dict[str, Any]) -> int | None:
        attrs = raw_span.get("attributes")
        if not isinstance(attrs, dict):
            return None
        value = attrs.get("_sampling_priority_v1")
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        return None

    def get_sampling_priority(self) -> int | None:
        if "_sampling_priority_v1" in self.attributes:
            return self._parse_sampling_priority(self.raw_span)
        trace_id = self.trace_id
        if not trace_id:
            return None
        # OTLP has no trace chunks: Datadog groups spans in a resourceSpans batch by traceId,
        # so a child span exported in the same resourceSpans inherits the chunk's priority.
        for scope_span in self.resource_span.get("scopeSpans") or []:
            for sibling in scope_span.get("spans") or []:
                sibling_tid = otlp_trace_id_to_hex(sibling.get("traceId") or sibling.get("trace_id"))
                if sibling_tid != trace_id:
                    continue
                priority = self._parse_sampling_priority(sibling)
                if priority is not None:
                    return priority
        return None

    def get_structured_payloads(self, key: str, json_tag: str | None = None) -> list[dict[str, Any]]:
        payloads: list[dict[str, Any]] = []
        if key in self.attributes:
            raw = self.attributes[key]
            assert _is_bytes_value_carrier(raw), (
                f"Expected OTLP bytesValue carrier for {key!r}, got {type(raw).__name__}"
            )
            try:
                decoded_bytes = base64.b64decode(raw["bytesValue"], validate=True)
                unpacked = unpack_trace_bytes_msgpack(decoded_bytes)
            except Exception as exc:
                raise AssertionError(f"Expected MessagePack bytesValue payload for {key!r}: {exc}") from exc
            assert isinstance(unpacked, dict), f"Expected decoded dict for {key!r}, got {type(unpacked).__name__}"
            payloads.append(unpacked)
        if json_tag is not None and json_tag in self.attributes:
            raw_json = self.attributes[json_tag]
            assert isinstance(raw_json, str), f"Expected JSON string for {json_tag!r}, got {type(raw_json).__name__}"
            try:
                parsed = json.loads(raw_json)
            except json.JSONDecodeError as exc:
                raise AssertionError(f"Expected valid JSON object for {json_tag!r}: {exc}") from exc
            assert isinstance(parsed, dict), f"Expected decoded dict for {json_tag!r}, got {type(parsed).__name__}"
            payloads.append(parsed)
        return payloads

    def get_span_resource(self) -> str | None:
        resource_name = self.attributes.get("resource.name")
        if isinstance(resource_name, str) and resource_name:
            return resource_name
        name = self.raw_span.get("name")
        return name if isinstance(name, str) else None

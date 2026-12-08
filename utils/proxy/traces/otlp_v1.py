from collections.abc import Iterator
from typing import Any

from google.protobuf.internal import wire_format
from google.protobuf.unknown_fields import UnknownFieldSet
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.trace.v1.trace_pb2 import Span

# Relative import: mitmproxy Docker image uses /app/proxy without a top-level ``utils`` package.
from .._utf8_validation import decode_utf8  # noqa: TID252

# opentelemetry-proto v1.12.0 (PR #884) added `string type = 17;` to `opentelemetry.proto.trace.v1.Span`.
# PyPI opentelemetry-proto does not yet include field 17, so protobuf keeps it in UnknownFieldSet and
# MessageToDict drops it.
_OTLP_SPAN_TYPE_FIELD_NUMBER = 17


def _extract_unknown_span_type(pb_span: Span) -> str | None:
    span_type_bytes: bytes | None = None
    for unknown_field in UnknownFieldSet(pb_span):
        if (
            unknown_field.field_number == _OTLP_SPAN_TYPE_FIELD_NUMBER
            and unknown_field.wire_type == wire_format.WIRETYPE_LENGTH_DELIMITED
            and isinstance(unknown_field.data, bytes)
        ):
            span_type_bytes = unknown_field.data
    if not span_type_bytes:
        return None
    return decode_utf8(span_type_bytes, "OTLP Span.type")


def preserve_otlp_span_type(message: ExportTraceServiceRequest, content: dict[str, Any]) -> None:
    """Copy OTLP Span.type (protobuf field 17) from unknown fields into the MessageToDict output."""
    for pb_resource_span, resource_span in zip(message.resource_spans, content.get("resourceSpans", []), strict=True):
        for pb_scope_span, scope_span in zip(
            pb_resource_span.scope_spans, resource_span.get("scopeSpans", []), strict=True
        ):
            for pb_span, span in zip(pb_scope_span.spans, scope_span.get("spans", []), strict=True):
                if "type" in span:
                    continue
                span_type = _extract_unknown_span_type(pb_span)
                if span_type is not None:
                    span["type"] = span_type


def _flatten_otlp_attributes(attributes: list[dict]) -> Iterator[tuple[str, Any]]:
    for key_value in attributes:
        v = key_value["value"]
        # Use `is not None` rather than truthiness so zero/false/empty values are not skipped.
        if v.get("stringValue") is not None:
            yield key_value["key"], v["stringValue"]
        elif v.get("boolValue") is not None:
            yield key_value["key"], v["boolValue"]
        elif v.get("intValue") is not None:
            # OTLP int64 is serialized as a JSON string in JSON-protobuf encoding and as a number
            # in binary; coerce to a Python int so attribute types are comparable regardless of
            # the export encoding.
            yield key_value["key"], int(v["intValue"])
        elif v.get("doubleValue") is not None:
            yield key_value["key"], v["doubleValue"]
        elif v.get("arrayValue") is not None:
            yield key_value["key"], v["arrayValue"]
        elif v.get("kvlistValue") is not None:
            yield key_value["key"], v["kvlistValue"]
        elif v.get("bytesValue") is not None:
            # Preserve the bytesValue carrier wrapper so tests can distinguish OTLP bytesValue
            # (base64-encoded in protobuf JSON) from an identical stringValue.
            yield key_value["key"], {"bytesValue": v["bytesValue"]}
        else:
            raise ValueError(f"Unknown attribute value: {v}")


def deserialize_otlp_v1_trace(content: dict) -> dict:
    # Iterate the OTLP payload to flatten any attributes dictionary
    # Attributes are represented in the following way:
    # - {"key": "value": { "stringValue": <VALUE> }}
    # - {"key": "value": { "boolValue": <VALUE> }}
    # - etc.
    #
    # We'll remap them to simple key-value pairs {"key": <VALUE>, "key2": <VALUE2>, etc.}
    for resource_span in content.get("resourceSpans", []):
        resource = resource_span.get("resource", {})
        if resource:
            remapped_attributes = dict(_flatten_otlp_attributes(resource.get("attributes", [])))
            resource["attributes"] = remapped_attributes

        for scope_span in resource_span.get("scopeSpans", []):
            scope = scope_span.get("scope", {})
            scope_attributes = scope.get("attributes", [])
            if scope and scope_attributes:
                remapped_attributes = dict(_flatten_otlp_attributes(scope_attributes))
                scope["attributes"] = remapped_attributes

            for span in scope_span.get("spans", []):
                span_attributes = span.get("attributes", [])
                if span_attributes:
                    remapped_attributes = dict(_flatten_otlp_attributes(span_attributes))
                    span["attributes"] = remapped_attributes

                for event in span.get("events", []):
                    event_attributes = event.get("attributes", [])
                    if event_attributes:
                        remapped_attributes = dict(_flatten_otlp_attributes(event_attributes))
                        event["attributes"] = remapped_attributes

                for link in span.get("links", []):
                    link_attributes = link.get("attributes", [])
                    if link_attributes:
                        remapped_attributes = dict(_flatten_otlp_attributes(link_attributes))
                        link["attributes"] = remapped_attributes

    return content

import base64
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from enum import IntEnum
import gzip
import json
import re
from typing import Any, TypedDict
import warnings


# Relative import: mitmproxy Docker image uses /app/proxy without a top-level ``utils`` package.
from ..trace_bytes_decoding import decode_v1_bytes_value_attribute, unpack_trace_bytes_msgpack  # noqa: TID252
from .._utf8_validation import unpackb  # noqa: TID252


class V1TracePayloadKeys(IntEnum):
    strings = 1
    container_id = 2
    language_name = 3
    language_version = 4
    tracer_version = 5
    runtime_id = 6
    env = 7
    hostname = 8
    app_version = 9
    attributes = 10
    chunks = 11


class V1ChunkKeys(IntEnum):
    priority = 1
    origin = 2
    attributes = 3
    spans = 4
    dropped_trace = 5
    trace_id = 6
    sampling_mechanism = 7


V1SpanKeys = {
    1: "service",
    2: "name",
    3: "resource",
    4: "span_id",
    5: "parent_id",
    6: "start",
    7: "duration",
    8: "error",
    9: "attributes",
    10: "type",
    11: "span_links",
    12: "span_events",
    13: "env",
    14: "version",
    15: "component",
    16: "span_kind",
}


class V1SpanLinkKeys(IntEnum):
    trace_id = 1
    span_id = 2
    attributes = 3
    trace_state = 4
    flags = 5


class V1SpanEventKeys(IntEnum):
    time = 1
    name_value = 2
    attributes = 3


class V1AnyValueKeys(IntEnum):
    string = 1
    bool_value = 2
    double = 3
    int_value = 4
    bytes_value = 5
    array = 6
    key_value_list = 7


# Agent payload (idx protobuf) span fields holding a reference into the strings table
_span_key_strings = [
    "service",
    "name",
    "resource",
    "type",
    "env",
    "version",
    "component",
    "serviceRef",
    "typeRef",
    "nameRef",
    "resourceRef",
    "envRef",
    "versionRef",
    "componentRef",
]


def decode_appsec_s_value(
    value: str | bytes,
) -> list[object] | dict[str, object] | str | int | float | bool | None:
    """Decode _dd.appsec.s.* meta values: either JSON or base64(gzip(JSON)).

    Accepts str or bytes (e.g. MessagePack bin-typed strings from v0.4/v0.5
    traces, where _deserialized_nested_json_from_trace_payloads runs before
    _convert_bytes_values). If the value starts with '[' it is treated as raw
    JSON. Otherwise it is treated as base64-encoded gzip-compressed JSON.
    Raises ValueError if decoding (utf-8, json, base64, or gzip) fails.
    """
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError as e:
            raise ValueError(f"Invalid UTF-8 for _dd.appsec.s.* value: {e}") from e
    if not value:
        raise ValueError("_dd.appsec.s.* value cannot be empty")
    s = value.strip()
    if s.startswith("["):
        try:
            return json.loads(value)
        except json.JSONDecodeError as e:
            raise ValueError(f"Invalid JSON for _dd.appsec.s.* value: {e}") from e
    try:
        decoded = base64.b64decode(value, validate=True)
    except Exception as e:
        raise ValueError(f"Invalid base64 for _dd.appsec.s.* value: {e}") from e
    try:
        decompressed = gzip.decompress(decoded)
    except Exception as e:
        raise ValueError(f"Invalid gzip for _dd.appsec.s.* value: {e}") from e
    try:
        return json.loads(decompressed.decode("utf-8"))
    except json.JSONDecodeError as e:
        raise ValueError(f"Invalid JSON in gzip payload for _dd.appsec.s.*: {e}") from e
    except UnicodeDecodeError as e:
        raise ValueError(f"Invalid UTF-8 in gzip payload for _dd.appsec.s.*: {e}") from e


# ETP/v1 payloads sent by tracers to /v1.0/traces. The agent decodes them in
# pkg/proto/pbgo/trace/idx (datadog-agent), and its spec lives in the trace-intake-v1 OpenSpec.
#
# Strings are streaming strings: an inline str appends to a payload-wide table, and an int is an
# index into it. Indexes are positional, so the payload is walked in wire order, with msgpack maps
# kept as their (key, value) pairs (_WireMap). Rules of the spec broken by the payload are recorded
# as violations (see collect_v1_violations), and the decoder carries on with a best-effort output.


class V1Violation(TypedDict):
    rule: str
    path: str
    message: str


_v1_violations: ContextVar[list[V1Violation] | None] = ContextVar("_v1_violations", default=None)


@contextmanager
def collect_v1_violations() -> Iterator[list[V1Violation]]:
    """Collect the ETP/v1 spec violations found by deserialize_v1_trace inside the block"""
    violations: list[V1Violation] = []
    token = _v1_violations.set(violations)
    try:
        yield violations
    finally:
        _v1_violations.reset(token)


class _WireMap(list[tuple[Any, Any]]):
    """A msgpack map, as its (key, value) pairs in wire order: a dict would lose repeated keys"""


class _Omit:
    """Marker of a value that can't be decoded, and is left out of the output"""


_OMIT = _Omit()

_MAX_DEPTH = 64  # maxAnyValueDepth in the agent
_UINT32_MAX = 2**32 - 1
_UINT64_MAX = 2**64 - 1
_INT32_RANGE = (-(2**31), 2**31 - 1)
_INT64_RANGE = (-(2**63), 2**63 - 1)
_TRACE_ID_LENGTH = 16
_MESSAGE_LENGTH = 64  # max length of a string quoted in a violation message

# kinds of fields, and the integer range of integer kinds
_INTEGER_RANGES = {
    "int32": _INT32_RANGE,
    "uint32": (0, _UINT32_MAX),
    "uint64": (0, _UINT64_MAX),
    "int64": _INT64_RANGE,
}

_Fields = dict[int, tuple[str, str]]  # field number -> (output name, kind)

_PAYLOAD_FIELDS: _Fields = {
    V1TracePayloadKeys.strings: ("strings", "strings"),
    V1TracePayloadKeys.container_id: ("container_id", "string"),
    V1TracePayloadKeys.language_name: ("language_name", "string"),
    V1TracePayloadKeys.language_version: ("language_version", "string"),
    V1TracePayloadKeys.tracer_version: ("tracer_version", "string"),
    V1TracePayloadKeys.runtime_id: ("runtime_id", "string"),
    V1TracePayloadKeys.env: ("env", "string"),
    V1TracePayloadKeys.hostname: ("hostname", "string"),
    V1TracePayloadKeys.app_version: ("app_version", "string"),
    V1TracePayloadKeys.attributes: ("attributes", "attributes"),
    V1TracePayloadKeys.chunks: ("chunks", "chunks"),
}

_CHUNK_FIELDS: _Fields = {
    V1ChunkKeys.priority: ("priority", "int32"),
    V1ChunkKeys.origin: ("origin", "string"),
    V1ChunkKeys.attributes: ("attributes", "attributes"),
    V1ChunkKeys.spans: ("spans", "spans"),
    V1ChunkKeys.dropped_trace: ("dropped_trace", "bool"),
    V1ChunkKeys.trace_id: ("trace_id", "trace_id"),
    V1ChunkKeys.sampling_mechanism: ("sampling_mechanism", "uint32"),
}

_SPAN_FIELD_KINDS = {
    "service": "string",
    "name": "string",
    "resource": "string",
    "span_id": "uint64",
    "parent_id": "uint64",
    "start": "uint64",
    "duration": "uint64",
    "error": "bool",
    "attributes": "attributes",
    "type": "string",
    "span_links": "links",
    "span_events": "events",
    "env": "string",
    "version": "string",
    "component": "string",
    "span_kind": "uint32",
}
_SPAN_FIELDS: _Fields = {number: (name, _SPAN_FIELD_KINDS[name]) for number, name in V1SpanKeys.items()}

_LINK_FIELDS: _Fields = {
    V1SpanLinkKeys.trace_id: ("trace_id", "link_trace_id"),
    V1SpanLinkKeys.span_id: ("span_id", "uint64"),
    V1SpanLinkKeys.attributes: ("attributes", "attributes"),
    V1SpanLinkKeys.trace_state: ("tracestate", "string"),
    V1SpanLinkKeys.flags: ("flags", "uint32"),
}

_EVENT_FIELDS: _Fields = {
    V1SpanEventKeys.time: ("time_unix_nano", "uint64"),
    V1SpanEventKeys.name_value: ("name", "string"),
    V1SpanEventKeys.attributes: ("attributes", "attributes"),
}

_LIST_ITEM_FIELDS: dict[str, tuple[_Fields, str]] = {
    "chunks": (_CHUNK_FIELDS, "chunk"),
    "spans": (_SPAN_FIELDS, "span"),
    "links": (_LINK_FIELDS, "span link"),
    "events": (_EVENT_FIELDS, "span event"),
}


_ESCAPED_BYTE = re.compile("[\udc80-\udcff]")


def _needs_repair(raw: str) -> bool:
    # with the surrogateescape error handler, each byte of an invalid UTF-8 sequence is decoded as
    # U+DC80..U+DCFF. A valid UTF-8 str can't hold a surrogate, so only those can't be encoded back
    try:
        raw.encode("utf-8")
    except UnicodeEncodeError:
        return True
    return False


def _repair_utf8(raw: str) -> str:
    """Replace each invalid byte by U+FFFD, like repairUTF8 in the agent"""
    return _ESCAPED_BYTE.sub("\ufffd", raw) if _needs_repair(raw) else raw


def _type_name(value: object) -> str:
    if isinstance(value, _WireMap):
        return "map"
    if isinstance(value, list):
        return "array"
    if isinstance(value, bytes):
        return "bin"
    return {bool: "bool", int: "int", float: "float", str: "str"}.get(type(value), type(value).__name__)


def _quote(value: str) -> str:
    return repr(value if len(value) <= _MESSAGE_LENGTH else value[:_MESSAGE_LENGTH] + "...")


def _short_repr(value: object) -> str:
    text = repr(value)
    return text if len(text) <= _MESSAGE_LENGTH else text[:_MESSAGE_LENGTH] + "..."


class _V1Decoder:
    """Decode one ETP/v1 payload, in wire order, recording every spec violation"""

    def __init__(self, strings: list[str] | None = None) -> None:
        # positional string table, holding repaired strings
        self.strings: list[str] = [""] if strings is None else strings
        # The next three mirror StringTable in the agent, to tell a string sent inline twice from
        # two different strings that UTF-8 repair made equal (an alias, which is valid)
        self._first_index: dict[str, int] = {}  # repaired string -> its first index
        for index, string in enumerate(self.strings):
            self._first_index.setdefault(string, index)
        self._repaired_raw: dict[str, int] = {}  # raw invalid string -> its index
        self._repaired_first: dict[str, int] = {}  # string first seen repaired -> index of its valid copy, or 0

        collected = _v1_violations.get()
        self.violations: list[V1Violation] = [] if collected is None else collected

    def violation(self, rule: str, path: str, message: str) -> None:
        self.violations.append({"rule": rule, "path": path, "message": message})

    # Strings

    def add_inline(self, raw: str, path: str) -> str:
        """Append an inline string to the table, checking that it is sent inline only once"""
        wire = len(self.strings)
        repaired = _needs_repair(raw)
        string = _ESCAPED_BYTE.sub("\ufffd", raw) if repaired else raw
        self.strings.append(string)  # even when invalid: the encoder counts it, so later indexes stay aligned

        if raw == "":
            self.violation("empty_string_inline", path, f'"" sent inline at index {wire}: it must be sent as index 0')
            return string

        duplicate_of: int | None = None
        if repaired:
            if raw in self._repaired_raw:
                duplicate_of = self._repaired_raw[raw]
            else:
                self._repaired_raw[raw] = wire
            if string not in self._first_index:
                self._first_index[string] = wire
                self._repaired_first[string] = 0
        elif string not in self._first_index:
            self._first_index[string] = wire
        elif string not in self._repaired_first:
            duplicate_of = self._first_index[string]  # the first copy was valid: this is a re-send
        elif self._repaired_first[string] != 0:
            duplicate_of = self._repaired_first[string]
        else:
            self._repaired_first[string] = wire  # first valid copy of a repaired string: an alias

        if duplicate_of is not None:
            self.violation(
                "duplicate_inline_string",
                path,
                f"{_quote(string)} sent inline at index {wire}, but it is already at index {duplicate_of}",
            )
        return string

    def streaming_string(self, value: object, path: str) -> object:
        """Resolve a streaming string: an inline str, or the index of a string already in the table"""
        if isinstance(value, str):
            return self.add_inline(value, path)
        if type(value) is int and 0 <= value <= _UINT32_MAX:
            if value >= len(self.strings):
                self.violation(
                    "unseen_string_index",
                    path,
                    f"string index {value} is not defined yet (the string table holds {len(self.strings)} strings)",
                )
                return _OMIT
            return self.strings[value]
        return self.wrong_type(value, path, "a streaming string (str, or uint32 index)")

    def harvest(self, value: object, path: str, depth: int = 0) -> None:
        """Add the inline strings of a value that is not decoded (unknown field...), map keys included"""
        if depth > _MAX_DEPTH:
            self.violation("nesting_too_deep", path, f"value nested more than {_MAX_DEPTH} levels deep")
            return
        if isinstance(value, str):
            self.add_inline(value, path)
        elif isinstance(value, _WireMap):
            for key, item in value:
                self.harvest(key, path, depth + 1)
                self.harvest(item, path, depth + 1)
        elif isinstance(value, list):
            for item in value:
                self.harvest(item, path, depth + 1)

    def wrong_type(self, value: object, path: str, expected: str) -> object:
        """Record a value of the wrong type. JSON scalars are kept in the output, so that they are visible"""
        self.violation("invalid_field_type", path, f"expected {expected}, got {_type_name(value)}")
        self.harvest(value, path)
        if isinstance(value, str):
            return _repair_utf8(value)
        if value is None or isinstance(value, (bool, int, float, bytes)):
            return value
        return _OMIT  # arrays, maps, and msgpack extension types (e.g. Timestamp) that can't be dumped to JSON

    # Scalars

    def integer(self, value: object, path: str, kind: str) -> object:
        low, high = _INTEGER_RANGES[kind]
        if type(value) is not int or not low <= value <= high:
            return self.wrong_type(value, path, f"an integer fitting {kind}")
        return value

    def boolean(self, value: object, path: str) -> object:
        if type(value) is not bool:
            return self.wrong_type(value, path, "a bool")
        return value

    def trace_id(self, value: object, path: str, *, check_length: bool) -> object:
        if not isinstance(value, bytes):
            return self.wrong_type(value, path, "a 16 bytes bin")
        if check_length and len(value) != _TRACE_ID_LENGTH:
            self.violation("trace_id_length", path, f"trace id is {len(value)} bytes long instead of 16")
        return "0x" + value.hex().upper()

    # Messages

    def message(self, value: object, fields: _Fields, path: str, name: str) -> dict[str, Any] | _Omit:
        """Decode a map keyed by field numbers, skipping unknown fields"""
        if not isinstance(value, _WireMap):
            self.wrong_type(value, path, f"a {name} map")
            return _OMIT
        result: dict[str, Any] = {}
        for key, field_value in value:
            if type(key) is not int or not 0 <= key <= _UINT32_MAX:
                self.violation(
                    "invalid_field_key", path, f"{name} key {_short_repr(key)} is not a field number (a uint32)"
                )
                self.harvest(field_value, path)
                continue
            field = fields.get(key)
            if field is None:  # unknown field: skipped, but its inline strings take indexes
                self.harvest(field_value, f"{path}.{key}")
                continue
            field_name, kind = field
            decoded = self.field(field_value, kind, f"{path}.{field_name}")
            if decoded is not _OMIT:
                result[field_name] = decoded
        return result

    def field(self, value: object, kind: str, path: str) -> object:
        if kind == "string":
            return self.streaming_string(value, path)
        if kind in _INTEGER_RANGES:
            return self.integer(value, path, kind)
        if kind == "bool":
            return self.boolean(value, path)
        if kind == "attributes":
            return self.attributes(value, path)
        if kind == "trace_id":
            return self.trace_id(value, path, check_length=True)
        if kind == "link_trace_id":
            return self.trace_id(value, path, check_length=False)
        if kind == "strings":
            return self.string_table(value, path)
        return self.message_list(value, kind, path)

    def message_list(self, value: object, kind: str, path: str) -> list[Any] | _Omit:
        fields, name = _LIST_ITEM_FIELDS[kind]
        if not isinstance(value, list) or isinstance(value, _WireMap):
            self.wrong_type(value, path, f"an array of {name}s")
            return _OMIT
        result = []
        for i, item in enumerate(value):
            item_path = f"{path}[{i}]"
            decoded = self.message(item, fields, item_path, name)
            if isinstance(decoded, _Omit):
                continue
            if kind == "chunks" and not any(key == V1ChunkKeys.trace_id for key, _ in item):
                # an absent field takes its zero value, the empty bytes. A present one of the wrong type is
                # already recorded as invalid_field_type
                self.violation("trace_id_length", f"{item_path}.trace_id", "chunk has no trace id: it must be 16 bytes")
            result.append(decoded)
        return result

    def string_table(self, value: object, path: str) -> list[Any] | _Omit:
        """Field 1: the strings sent up front. They must come before any inline string"""
        if not isinstance(value, list) or isinstance(value, _WireMap):
            self.wrong_type(value, path, "an array of str")
            return _OMIT
        if len(self.strings) > 1:
            self.violation(
                "string_table_order",
                path,
                f"the string table comes after {len(self.strings) - 1} inline strings: it must come first",
            )
        result: list[Any] = []
        for i, item in enumerate(value):
            if not isinstance(item, str):
                decoded = self.wrong_type(item, f"{path}[{i}]", "a str")
                result.append(None if decoded is _OMIT else decoded)
            elif i == 0 and item == "":
                result.append(item)  # an optional leading "": index 0 already holds it
            else:
                result.append(self.add_inline(item, f"{path}[{i}]"))
        return result

    # Attributes and AnyValues

    def attributes(self, value: object, path: str) -> dict[str, Any] | _Omit:
        result = self.triples(value, path, 0, "attributes")
        if not isinstance(result, _Omit):
            _postprocess_attribute_values(result)
        return result

    def triples(self, value: object, path: str, depth: int, name: str) -> dict[str, Any] | _Omit:
        """Decode a [key, valueType, value, ...] array: attributes, or a keyValueList"""
        if not isinstance(value, list) or isinstance(value, _WireMap):
            self.wrong_type(value, path, f"{name} as an array of [key, type, value] triples")
            return _OMIT
        remainder = len(value) % 3
        if remainder:
            self.violation("invalid_array_length", path, f"{name} length {len(value)} is not a multiple of 3")
        result: dict[str, Any] = {}
        for i in range(0, len(value) - remainder, 3):
            key = self.streaming_string(value[i], f"{path}[{i}]")
            item_path = f"{path}.{key}" if isinstance(key, str) else f"{path}[{i}]"
            item = self.any_value(value[i + 1], value[i + 2], item_path, depth)
            if isinstance(key, str) and item is not _OMIT:
                result[key] = item  # the last value of a repeated key wins
        self.harvest(value[len(value) - remainder :], path)
        return result

    def any_value(self, tag: object, value: object, path: str, depth: int) -> object:
        if depth > _MAX_DEPTH:
            self.violation("nesting_too_deep", path, f"AnyValue nested more than {_MAX_DEPTH} levels deep")
            self.harvest([tag, value], path)
            return _OMIT
        if type(tag) is not int or not 0 <= tag <= _UINT32_MAX:
            self.wrong_type(tag, path, "an AnyValue type tag (a uint32)")
            self.harvest(value, path)
            return _OMIT
        if tag == V1AnyValueKeys.string:
            return self.streaming_string(value, path)
        if tag == V1AnyValueKeys.bool_value:
            return self.boolean(value, path)
        if tag == V1AnyValueKeys.double:
            return value if isinstance(value, float) else self.wrong_type(value, path, "a float")
        if tag == V1AnyValueKeys.int_value:
            return self.integer(value, path, "int64")
        if tag == V1AnyValueKeys.bytes_value:
            if isinstance(value, bytes):
                return decode_v1_bytes_value_attribute(value)
            return self.wrong_type(value, path, "a bin")
        if tag == V1AnyValueKeys.array:
            return self.array(value, path, depth)
        if tag == V1AnyValueKeys.key_value_list:
            if depth + 1 > _MAX_DEPTH:
                self.violation("nesting_too_deep", path, f"AnyValue nested more than {_MAX_DEPTH} levels deep")
                self.harvest(value, path)
                return _OMIT
            # like unmarshalKeyValueList in the agent, a keyValueList counts as one level, and its values as another
            return self.triples(value, path, depth + 2, "keyValueList")
        self.violation("unknown_value_type", path, f"unknown AnyValue type tag {tag}")
        self.harvest(value, path)
        return _OMIT

    def array(self, value: object, path: str, depth: int) -> list[Any] | _Omit:
        if not isinstance(value, list) or isinstance(value, _WireMap):
            self.wrong_type(value, path, "an arrayValue as an array of [type, value] pairs")
            return _OMIT
        remainder = len(value) % 2
        if remainder:
            self.violation("invalid_array_length", path, f"arrayValue length {len(value)} is not even")
        result: list[Any] = []
        for i in range(0, len(value) - remainder, 2):
            item = self.any_value(value[i], value[i + 1], f"{path}[{i // 2}]", depth + 1)
            result.append(None if item is _OMIT else item)  # keep the position of the other items
        self.harvest(value[len(value) - remainder :], path)
        return result


def _uncompress_array(array: list, strings: list[str]) -> list:
    """Decode an arrayValue against an existing string table"""
    result = _V1Decoder(list(strings)).array(array, "$", 0)
    return [] if isinstance(result, _Omit) else result


def deserialize_v1_trace(content: bytes) -> dict:
    """Decode an ETP/v1 payload. Spec violations are recorded in an enclosing collect_v1_violations() block"""
    decoder = _V1Decoder()
    try:
        # surrogateescape keeps the raw bytes of invalid strings: two of them may be equal only after repair
        data = unpackb(content, unicode_errors="surrogateescape", object_pairs_hook=_WireMap)
    except Exception as e:
        decoder.violation("invalid_payload", "$", f"body is not a single MessagePack value: {e}")
        raise

    if not isinstance(data, _WireMap):
        decoder.violation("invalid_payload", "$", f"body must be a MessagePack map, got {_type_name(data)}")
        warnings.warn(
            f"v1.0 trace payload must be a msgpack map, got {_type_name(data)}. "
            "The tracer may be sending a v0.4-style array payload to the v1.0 endpoint.",
            stacklevel=2,
        )
        return {}

    result = decoder.message(data, _PAYLOAD_FIELDS, "$", "payload")
    return {} if isinstance(result, _Omit) else result


def _uncompress_values(trace_payload: dict, strings: list[str]) -> dict:
    uncompressed_payload = {}
    for k, v in trace_payload.items():
        if k == V1TracePayloadKeys.chunks.name:
            uncompressed_payload[k] = _uncompress_chunks_values(v, strings)
        else:
            uncompressed_payload[k] = v

    return uncompressed_payload


def _uncompress_proto_any_value(v: dict[str, Any], strings: list[str]) -> Any:  # noqa: ANN401
    if "stringValueRef" in v:
        return strings[v["stringValueRef"]]
    if "boolValue" in v:
        return v["boolValue"]
    if "doubleValue" in v:
        return v["doubleValue"]
    if "intValue" in v:
        return int(v["intValue"])
    if "bytesValue" in v:
        raw_b = v["bytesValue"]
        if isinstance(raw_b, str):
            # MessageToDict encodes bytes as base64 strings
            raw_b = base64.b64decode(raw_b)
        return decode_v1_bytes_value_attribute(raw_b) if isinstance(raw_b, bytes) else raw_b
    if "arrayValue" in v:
        return [_uncompress_proto_any_value(item, strings) for item in v["arrayValue"].get("values", [])]
    if "keyValueList" in v:
        return {
            strings[int(kv.get("key", 0))]: _uncompress_proto_any_value(kv.get("value", {}), strings)
            for kv in v["keyValueList"].get("keyValues", [])
        }
    raise ValueError(f"Unknown attribute value: {v}")


def _uncompress_attributes(attrs: dict[str, dict], strings: list[str]) -> dict:
    attrs_dict = {strings[int(k)]: _uncompress_proto_any_value(v, strings) for k, v in attrs.items()}
    _postprocess_attribute_values(attrs_dict)
    return attrs_dict


_json_meta_values = frozenset(["_dd.appsec.json", "_dd.iast.json", "_dd.span_links"])


def _postprocess_attribute_values(attrs_dict: dict[str, Any]) -> None:
    # Protocol v1 may carry structured AppSec/IAST payloads as serialized strings.
    for key in list(attrs_dict):
        if key.startswith("_dd.appsec.s."):
            attrs_dict[key] = decode_appsec_s_value(attrs_dict[key])
        elif key in ("appsec", "_dd.stack"):
            val = attrs_dict[key]
            if isinstance(val, bytes):
                attrs_dict[key] = unpack_trace_bytes_msgpack(val)
        elif key in _json_meta_values:
            val = attrs_dict[key]
            if isinstance(val, (str, bytes, bytearray)):
                attrs_dict[key] = json.loads(val)


def _uncompress_chunks_values(chunks: list, strings: list[str]) -> list:
    uncompressed_chunks = []
    for chunk in chunks:
        uncompressed_chunk = {}
        for k, v in chunk.items():
            if k == V1ChunkKeys.spans.name:
                uncompressed_chunk[k] = _uncompress_spans_values(v, strings)
            else:
                uncompressed_chunk[k] = v
        uncompressed_chunks.append(uncompressed_chunk)
    return uncompressed_chunks


def _uncompress_spans_values(spans: list, strings: list[str]) -> list:
    uncompressed_spans = []
    for span in spans:
        uncompressed_span = {}
        for k, v in span.items():
            value = v
            if k in _span_key_strings and isinstance(value, int):
                value = strings[v]
            uncompressed_span[k] = value
        uncompressed_spans.append(uncompressed_span)
    return uncompressed_spans


def _deserialize_base64_trace_id(chunk: dict):
    trace_id = chunk.get("traceID")
    if isinstance(trace_id, str):
        try:
            # Decode the base64-encoded trace_id string to bytes
            trace_id_bytes = base64.b64decode(trace_id)
        except Exception as e:
            raise ValueError(f"Failed to decode base64 trace_id: {trace_id!r}") from e
        chunk["traceID"] = "0x" + trace_id_bytes.hex().upper()
    else:
        raise TypeError(f"Trace ID is not a bytes: {trace_id}")


def _uncompress_span_link(link: dict, strings: list[str]) -> None:
    """Uncompress a span link by deserializing traceID, attributes, and tracestate.
    This function is used for agent interface where links are already partially processed.
    """
    # Convert integer keys to string keys if needed
    if any(isinstance(k, int) for k in link):
        uncompressed_link = {}
        for k, v in link.items():
            try:
                enum_key = V1SpanLinkKeys(k)
                uncompressed_link[enum_key.name] = v
            except ValueError:
                # Keep non-enum keys as-is
                uncompressed_link[k] = v
        link.clear()
        link.update(uncompressed_link)

    # Deserialize traceID (handle both bytes and base64-encoded string)
    if "trace_id" in link:
        trace_id = link["trace_id"]
        if isinstance(trace_id, bytes):
            # Convert bytes to hex string (same as chunk trace IDs)
            link["trace_id"] = "0x" + trace_id.hex().upper()
        elif isinstance(trace_id, str) and not trace_id.startswith("0x"):
            try:
                trace_id_bytes = base64.b64decode(trace_id)
                link["trace_id"] = "0x" + trace_id_bytes.hex().upper()
            except Exception:  # noqa: S110
                pass
    elif "traceID" in link:
        _deserialize_base64_trace_id(link)

    # Uncompress attributes
    if "attributes" in link:
        link["attributes"] = _uncompress_attributes(link["attributes"], strings)

    # Resolve tracestateRef to tracestate
    if "tracestateRef" in link:
        tracestate_ref = link.pop("tracestateRef")
        if isinstance(tracestate_ref, int) and tracestate_ref < len(strings):
            link["tracestate"] = strings[tracestate_ref]
    elif "trace_state" in link:
        trace_state = link["trace_state"]
        if isinstance(trace_state, int) and trace_state < len(strings):
            link["tracestate"] = strings[trace_state]


def _uncompress_span_event(event: dict, strings: list[str]) -> None:
    """Uncompress a span event by deserializing time, name, and attributes.
    This function is used for agent interface where events are already partially processed.
    """
    # Convert integer keys to string keys if needed
    if any(isinstance(k, int) for k in event):
        uncompressed_event = {}
        for k, v in event.items():
            try:
                enum_key = V1SpanEventKeys(k)
                # Map time -> time_unix_nano and name_value -> name for consistency
                if enum_key == V1SpanEventKeys.time:
                    uncompressed_event["time_unix_nano"] = v
                elif enum_key == V1SpanEventKeys.name_value:
                    # Resolve name_value from strings array if it's an integer
                    if isinstance(v, int) and v < len(strings):
                        uncompressed_event["name"] = strings[v]
                    else:
                        uncompressed_event["name"] = v
                else:
                    uncompressed_event[enum_key.name] = v
            except ValueError:
                # Keep non-enum keys as-is
                uncompressed_event[k] = v
        event.clear()
        event.update(uncompressed_event)
    else:
        # Handle name_value -> name mapping even if keys are already strings
        if "name_value" in event:
            name_value = event.pop("name_value")
            if isinstance(name_value, int) and name_value < len(strings):
                event["name"] = strings[name_value]
            else:
                event["name"] = name_value
        # Agent payload (idx.SpanEvent protobuf): the name is a reference into the strings table
        if "nameRef" in event:
            name_ref = event.pop("nameRef")
            event["name"] = strings[name_ref] if isinstance(name_ref, int) else name_ref
        # Handle time -> time_unix_nano mapping
        if "time" in event and "time_unix_nano" not in event:
            event["time_unix_nano"] = event.pop("time")

    # Uncompress attributes
    if "attributes" in event:
        event["attributes"] = _uncompress_attributes(event["attributes"], strings)


def _uncompress_agent_v1_trace(data: dict, interface: str):
    if interface != "agent":
        return None
    if "idxTracerPayloads" not in data:
        return None
    for idx, idx_tracer_payload in enumerate(data.get("idxTracerPayloads", [])):
        strings = idx_tracer_payload.get("strings", [])
        data["idxTracerPayloads"][idx] = _uncompress_values(idx_tracer_payload, strings)
        data["idxTracerPayloads"][idx]["attributes"] = _uncompress_attributes(
            data["idxTracerPayloads"][idx].get("attributes", {}), strings
        )
        for chunk in data["idxTracerPayloads"][idx].get("chunks", []):
            _deserialize_base64_trace_id(chunk)
            chunk["attributes"] = _uncompress_attributes(chunk.get("attributes", {}), strings)
            origin_ref = chunk.get("originRef")
            if isinstance(origin_ref, int) and origin_ref < len(strings):
                chunk["origin"] = strings[origin_ref]
            for span in chunk.get("spans", []):
                span["attributes"] = _uncompress_attributes(span.get("attributes", {}), strings)
                # Uncompress span links
                for link in span.get("links", []):
                    _uncompress_span_link(link, strings)
                # Uncompress span events (idx.Span names the field `events`; also handle legacy-style names)
                span_events = span.get("events") or span.get("spanEvents") or span.get("span_events")
                if span_events:
                    for event in span_events:
                        _uncompress_span_event(event, strings)
    return data

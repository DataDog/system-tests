from tests.schemas.utils.schemas_validators import SchemaValidator
from utils import scenarios
from utils.proxy.traces.trace_v1 import (
    V1AnyValueKeys,
    _uncompress_array,
    decode_appsec_s_value,
    deserialize_v1_trace,
    _uncompress_agent_v1_trace,
)
import base64
import json
import msgpack
from utils.proxy._deserializer import deserialize
from utils.proxy._flow_writer import ObjectDumpEncoder
from utils.proxy._utf8_validation import check_lone_surrogates, collect_invalid_utf8, unpackb
from utils.proxy.trace_bytes_decoding import decode_v1_bytes_value_attribute
from utils import pytest


@scenarios.test_the_test
def test_deserialize_http_message():
    content = msgpack.packb(
        {
            2: "hello",
            11: [
                {
                    1: 1,
                    2: "rum",
                    3: ["some-global", 1, "cool-value", 1, 1, 2],
                    4: [
                        {
                            1: "my-service",
                            2: "span-name",
                            3: 1,
                            4: 1234,
                            5: 5555,
                            6: 987,
                            7: 150,
                            8: True,
                            9: ["foo", 1, "bar", "fooNum", 3, 3.14],
                            10: "span-type",
                            13: "some-env",
                            14: "my-version",
                            15: "my-component",
                            16: 1,
                        }
                    ],
                    6: bytes(
                        [0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x55, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x21, 0xE3]
                    ),
                    7: 4,
                }
            ],
        }
    )

    result = deserialize_v1_trace(content=content)

    assert result == {
        "container_id": "hello",
        "chunks": [
            {
                "spans": [
                    {
                        "service": "my-service",
                        "name": "span-name",
                        "resource": "hello",
                        "span_id": 1234,
                        "parent_id": 5555,
                        "component": "my-component",
                        "span_kind": 1,
                        "version": "my-version",
                        "env": "some-env",
                        "start": 987,
                        "duration": 150,
                        "error": True,
                        "attributes": {"foo": "bar", "fooNum": 3.14},
                        "type": "span-type",
                    }
                ],
                "priority": 1,
                "origin": "rum",
                "attributes": {"some-global": "cool-value", "hello": "rum"},
                "trace_id": "0x000000000000005500000000000021E3",
                "sampling_mechanism": 4,
            }
        ],
    }


@scenarios.test_the_test
def test_uncompress_agent_v1_trace_with_span_links():
    """Test that span links traceID is properly deserialized from base64 in idxTracerPayloads."""
    # Create a 16-byte trace ID and encode it as base64 (mimics what protobuf returns)
    trace_id_bytes = bytes(
        [0x12, 0x34, 0x56, 0x78, 0x90, 0x12, 0x34, 0x56, 0x78, 0x90, 0x12, 0x34, 0x56, 0x78, 0x90, 0x12]
    )
    trace_id_base64 = base64.b64encode(trace_id_bytes).decode("utf-8")

    # Chunk traceID also needs to be base64 encoded
    chunk_trace_id_bytes = bytes(
        [0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x55, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x21, 0xE3]
    )
    chunk_trace_id_base64 = base64.b64encode(chunk_trace_id_bytes).decode("utf-8")

    # Simulated data structure as returned by protobuf MessageToDict
    data = {
        "idxTracerPayloads": [
            {
                "strings": ["", "my-service", "span-name", "web", "link-key", "link-value", "tracestate-value"],
                "attributes": {},
                "chunks": [
                    {
                        "traceID": chunk_trace_id_base64,
                        "spans": [
                            {
                                "service": "my-service",
                                "name_value": "span-name",
                                "typeRef": "web",
                                "attributes": {
                                    "4": {"stringValueRef": 5}  # "link-key": "link-value"
                                },
                                "links": [
                                    {
                                        "traceID": trace_id_base64,
                                        "spanID": "987654321",
                                        "attributes": {
                                            "4": {"stringValueRef": 5}  # "link-key": "link-value"
                                        },
                                        "tracestateRef": 6,
                                        "flags": 2147483649,
                                    }
                                ],
                            }
                        ],
                        "attributes": {},
                    }
                ],
            }
        ]
    }

    result = _uncompress_agent_v1_trace(data, "agent")

    # Verify chunk traceID is deserialized
    assert result["idxTracerPayloads"][0]["chunks"][0]["traceID"] == "0x000000000000005500000000000021E3"

    # Verify span link traceID is deserialized from base64 to hex
    span_link = result["idxTracerPayloads"][0]["chunks"][0]["spans"][0]["links"][0]
    assert span_link["traceID"] == "0x12345678901234567890123456789012"

    # Verify span link attributes are uncompressed
    assert span_link["attributes"] == {"link-key": "link-value"}

    # Verify span link tracestate is resolved from string reference
    assert span_link["tracestate"] == "tracestate-value"
    assert "tracestateRef" not in span_link


@scenarios.test_the_test
def test_uncompress_array_direct():
    """Test _uncompress_array with (type, value) pairs: string ref, double, bool."""
    strings = ["", "first", "second"]
    # Array: string at index 1, double 2.5, bool True
    array = [1, 1, 3, 2.5, 2, True]
    result = _uncompress_array(array, strings)
    assert result == ["first", 2.5, True]


@scenarios.test_the_test
def test_deserialize_v1_trace_span_attributes_array():
    """Test that span attributes with array type (V1AnyValueKeys.array) are uncompressed."""
    # Build payload so that _unstream_strings yields strings = ["", "x", "s", "n", "tag"]
    # Array value [1, 1, 3, 2.5] = string at index 1 ("x"), double 2.5
    content = msgpack.packb(
        {
            2: "x",
            11: [
                {
                    1: 1,
                    4: [
                        {
                            1: "s",
                            2: "n",
                            9: ["tag", 6, [1, 1, 3, 2.5]],
                        }
                    ],
                    6: bytes(
                        [0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x55, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x21, 0xE3]
                    ),
                    7: 0,
                }
            ],
        }
    )
    result = deserialize_v1_trace(content)
    span = result["chunks"][0]["spans"][0]
    assert "tag" in span["attributes"]
    assert span["attributes"]["tag"] == ["x", 2.5]


@scenarios.test_the_test
def test_deserialize_v1_trace_appsec_s_base64_gzip():
    """Test that _dd.appsec.s.* attributes with base64-gzip-encoded JSON are decoded."""
    # Value is base64(gzip(json)); decoded content is [{"code":[[[8]],{"len":1}]}]
    content = msgpack.packb(
        {
            2: "cid",
            11: [
                {
                    1: 1,
                    4: [
                        {
                            1: "svc",
                            2: "span",
                            9: [
                                "_dd.appsec.s.req.query",
                                1,
                                "H4sIAAAAAAAAA4uuVkrOT0lVsoqOjraIjdWpVspJzVOyMqyNrY0FAEi0gSwcAAAA",
                            ],
                        }
                    ],
                    6: bytes(
                        [0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x55, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x21, 0xE3]
                    ),
                    7: 0,
                }
            ],
        }
    )
    result = deserialize_v1_trace(content)
    span = result["chunks"][0]["spans"][0]
    assert "_dd.appsec.s.req.query" in span["attributes"]
    assert span["attributes"]["_dd.appsec.s.req.query"] == [{"code": [[[8]], {"len": 1}]}]


@scenarios.test_the_test
def test_decode_appsec_s_value_json_array():
    """Test that _dd.appsec.s.* values starting with '[' are parsed as JSON only."""
    assert decode_appsec_s_value("[1,2,3]") == [1, 2, 3]


@scenarios.test_the_test
def test_decode_appsec_s_value_invalid_raises():
    """Test that invalid base64/gzip/json raises ValueError."""
    with pytest.raises(ValueError, match="Invalid base64"):
        decode_appsec_s_value("not-valid-base64!!!")
    with pytest.raises(ValueError, match="Invalid gzip"):
        decode_appsec_s_value(base64.b64encode(b"not gzip").decode())
    with pytest.raises(ValueError, match="Invalid JSON"):
        decode_appsec_s_value("[1,2,invalid")  # starts with [ so treated as JSON


@scenarios.test_the_test
def test_deserialize_v1_trace_bytes_attributes_match_convert_bytes_values():
    """End state for v1 bytes-valued attributes (V1AnyValueKeys.bytes_value).

    Non-v1 msgpack traces run ``_convert_bytes_values`` after unpack (see
    ``utils/proxy/_deserializer.py``): bytes under path ``[][].meta_struct`` are
    decoded with ``msgpack.unpackb``; all other bytes are UTF-8-decoded to str.

    v1 has no ``meta_struct``; similar behaviors apply to span (and
    chunk / link / event) attributes whose wire type is **bytes_value**:
    msgpack payloads become structured Python values; plain ASCII payloads
    become str. Implemented in ``utils/proxy/trace_bytes_decoding.py`` and
    ``trace_v1._attributes_to_dict`` / ``_uncompress_array`` / agent
    ``bytesValue`` handling.
    """
    msgpack_bytes = msgpack.packb({"nested": True})
    content = msgpack.packb(
        {
            2: "cid",
            11: [
                {
                    1: 1,
                    4: [
                        {
                            1: "svc",
                            2: "n",
                            9: [
                                "msgpackAttr",
                                int(V1AnyValueKeys.bytes_value),
                                msgpack_bytes,
                                "asciiAttr",
                                int(V1AnyValueKeys.bytes_value),
                                b"HELLO",
                            ],
                        }
                    ],
                    6: bytes(
                        [0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x55, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x21, 0xE3]
                    ),
                    7: 0,
                }
            ],
        }
    )

    result = deserialize_v1_trace(content)
    attrs = result["chunks"][0]["spans"][0]["attributes"]

    assert attrs["msgpackAttr"] == {"nested": True}
    assert attrs["asciiAttr"] == "HELLO"


@scenarios.test_the_test
def test_deserialize_v1_trace_key_value_list_attribute():
    """Test that span attributes with key_value_list type (V1AnyValueKeys.key_value_list=7)
    are deserialized to a nested dict. A key_value_list is a flat [key, type, value, ...] array.
    """
    kvl = int(V1AnyValueKeys.key_value_list)
    # _dd.stack has the shape the PHP tracer sends: arrays of key_value_lists, with string refs.
    # Streamed strings: 11 is "id" (first seen in the exploit), reused as a ref in the frame.
    stack = [
        "exploit",
        int(V1AnyValueKeys.array),
        [
            kvl,
            [
                "language",
                int(V1AnyValueKeys.string),
                "php",
                "id",
                int(V1AnyValueKeys.string),
                "stack-id",
                "frames",
                int(V1AnyValueKeys.array),
                [kvl, ["line", int(V1AnyValueKeys.int_value), 21, 11, int(V1AnyValueKeys.int_value), 0]],
            ],
        ],
    ]
    content = msgpack.packb(
        {
            2: "cid",
            11: [
                {
                    1: 1,
                    4: [
                        {
                            1: "svc",
                            2: "op",
                            9: [
                                "my-map",
                                kvl,
                                ["nested-key", int(V1AnyValueKeys.string), "nested-val"],
                                "_dd.stack",
                                kvl,
                                stack,
                            ],
                        }
                    ],
                    6: bytes(
                        [0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x55, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x21, 0xE3]
                    ),
                    7: 0,
                }
            ],
        }
    )
    result = deserialize_v1_trace(content)
    attrs = result["chunks"][0]["spans"][0]["attributes"]
    assert "my-map" in attrs
    assert attrs["my-map"] == {"nested-key": "nested-val"}
    assert attrs["_dd.stack"] == {
        "exploit": [{"language": "php", "id": "stack-id", "frames": [{"line": 21, "id": 0}]}],
    }


@scenarios.test_the_test
def test_deserialize_v1_trace_validates_against_schema():
    """A full featured v1 payload must validate against /library/v1.0/traces-request.json.

    SchemaValidator silently skips endpoints without a schema file, and Test_DdtraceSchemas only
    validates the payloads that tracers send during an end-to-end run. This test keeps the schema in
    sync with what deserialize_v1_trace produces, without requiring an end-to-end run.
    """
    trace_id = bytes(range(16))
    content = msgpack.packb(
        {
            2: "container-id",
            3: "java",
            4: "17.0.1",
            5: "1.42.0",
            6: "runtime-id",
            7: "system-tests",
            8: "weblog-host",
            9: "1.0.0",
            10: ["_dd.p.tid", 1, "6666666666666666"],
            11: [
                {
                    1: 2,
                    2: "synthetics",
                    3: ["_dd.p.dm", 1, "-3"],
                    4: [
                        {
                            1: "weblog",
                            2: "servlet.request",
                            3: "GET /status",
                            4: 1234567890,
                            5: 0,
                            6: 1700000000000000000,
                            7: 150000,
                            8: True,
                            9: ["_dd.top_level", 3, 1.0, "http.status_code", 4, 500],
                            10: "web",
                            11: [
                                {
                                    1: bytes(range(16, 32)),
                                    2: 987654321,
                                    3: ["link-key", 1, "link-value"],
                                    4: "dd=s:2;t.dm:-3",
                                    5: 2147483649,
                                }
                            ],
                            12: [{1: 1700000000000000001, 2: "exception", 3: ["type", 1, "RuntimeException"]}],
                            # each string is sent inline at most once per payload: env and version
                            # repeat the payload env (7) and app_version (9), so they are indexes
                            13: 6,
                            14: 8,
                            15: "servlet",
                            16: 2,
                        }
                    ],
                    5: False,
                    6: trace_id,
                    7: 3,
                }
            ],
        }
    )

    # The schema sees the payload as persisted by the proxy, after a JSON round trip
    payload = json.loads(json.dumps(deserialize_v1_trace(content), cls=ObjectDumpEncoder))
    span = payload["chunks"][0]["spans"][0]
    assert span["env"] == "system-tests"
    assert span["version"] == "1.0.0"
    assert span["span_links"][0]["tracestate"] == "dd=s:2;t.dm:-3"

    data = {"path": "/v1.0/traces", "log_filename": "v1.0_traces.json", "request": {"content": payload}}
    validator = SchemaValidator("library")

    assert [error.message for error in validator.get_errors(data)] == []

    # a tracer keeping the v0.4 integer error flag must be reported, and not silently ignored
    span["error"] = 1
    assert [error.data_path for error in validator.get_errors(data)] == ["$.chunks[].spans[].error"]


@scenarios.test_the_test
def test_deserialize_v1_trace_resolves_payload_and_chunk_string_refs():
    """TracerPayload fields 2-9, the chunk origin and the span link tracestate are streaming strings.

    When a tracer sends them as indexes in the string table, they must be resolved, and index 0 is
    the empty string.
    """
    content = msgpack.packb(
        {
            1: ["php", "8.3.0", "1.28.0", "runtime-id", "prod", "weblog-host", "2.0.0", "rum", "svc", "op", "dd=s:1"],
            2: 0,
            3: 1,
            4: 2,
            5: 3,
            6: 4,
            7: 5,
            8: 6,
            9: 7,
            11: [
                {
                    2: 8,
                    4: [{1: 9, 2: 10, 4: 1, 11: [{1: bytes(16), 2: 2, 4: 11}]}],
                    6: bytes(range(16)),
                }
            ],
        }
    )

    payload = deserialize_v1_trace(content)

    assert {k: v for k, v in payload.items() if k not in ("strings", "chunks")} == {
        "container_id": "",
        "language_name": "php",
        "language_version": "8.3.0",
        "tracer_version": "1.28.0",
        "runtime_id": "runtime-id",
        "env": "prod",
        "hostname": "weblog-host",
        "app_version": "2.0.0",
    }
    chunk = payload["chunks"][0]
    assert chunk["origin"] == "rum"
    span = chunk["spans"][0]
    assert (span["service"], span["name"]) == ("svc", "op")
    assert span["span_links"][0]["tracestate"] == "dd=s:1"
    assert "trace_state" not in span["span_links"][0]


@scenarios.test_the_test
def test_deserialize_v1_trace_resolves_streamed_back_references():
    """Tracers don't send an explicit string table: they inline each string on first use, then send its index.

    libdatadog writes the chunks (field 11) before the payload fields 2-9, and the chunk origin after
    the spans, so payload fields often arrive as indexes of strings first seen in a span. dd-trace-go
    sends the origin of every chunk after the first one with the same origin as an index.
    """
    content = msgpack.packb(
        {
            11: [
                {
                    6: bytes(range(16)),
                    4: [{1: "svc", 2: "op", 3: "res", 13: "prod", 14: "2.0.0", 15: "net/http"}],
                    2: "rum",  # 7
                },
                {
                    6: bytes(range(16, 32)),
                    4: [{1: 1, 2: "op2", 3: 3, 13: 4, 14: 5}],
                    2: 7,
                },
            ],
            2: 0,
            3: "go",
            4: "go1.23",
            5: "v2.10.1",
            6: "runtime-id",
            7: 4,
            8: 0,
            9: 5,
        }
    )

    payload = deserialize_v1_trace(content)

    assert {k: v for k, v in payload.items() if k != "chunks"} == {
        "container_id": "",
        "language_name": "go",
        "language_version": "go1.23",
        "tracer_version": "v2.10.1",
        "runtime_id": "runtime-id",
        "env": "prod",
        "hostname": "",
        "app_version": "2.0.0",
    }
    first, second = payload["chunks"]
    assert first["origin"] == second["origin"] == "rum"
    span = second["spans"][0]
    assert (span["service"], span["name"], span["resource"], span["env"], span["version"]) == (
        "svc",
        "op2",
        "res",
        "prod",
        "2.0.0",
    )

    data = {"path": "/v1.0/traces", "log_filename": "v1.0_traces.json", "request": {"content": payload}}
    assert [error.message for error in SchemaValidator("library").get_errors(data)] == []


@scenarios.test_the_test
def test_decode_appsec_s_value_accepts_bytes():
    """Test that _dd.appsec.s.* values arriving as bytes (e.g. MessagePack bin) are decoded.

    In v0.4/v0.5 paths _deserialized_nested_json_from_trace_payloads runs before
    _convert_bytes_values, so meta values can still be bytes; decode_appsec_s_value
    must accept bytes to avoid TypeError from str-only operations.
    """
    # JSON array as bytes
    assert decode_appsec_s_value(b"[1,2,3]") == [1, 2, 3]
    # Base64-gzip as bytes (same payload as test_deserialize_v1_trace_appsec_s_base64_gzip)
    b64_gzip = b"H4sIAAAAAAAAA4uuVkrOT0lVsoqOjraIjdWpVspJzVOyMqyNrY0FAEi0gSwcAAAA"
    assert decode_appsec_s_value(b64_gzip) == [{"code": [[[8]], {"len": 1}]}]
    # Invalid UTF-8 bytes raise ValueError
    with pytest.raises(ValueError, match="Invalid UTF-8"):
        decode_appsec_s_value(b"\xff\xfe")


@scenarios.test_the_test
def test_uncompress_agent_v1_trace_with_span_events():
    """Test that span events names and attributes are resolved from the strings table in idxTracerPayloads."""
    data = {
        "idxTracerPayloads": [
            {
                "strings": [
                    "",
                    "exception",
                    "exception.type",
                    "ValueError",
                    "exception.escaped",
                    "attempt",
                    "tags",
                    "a",
                ],
                "chunks": [
                    {
                        "traceID": base64.b64encode(bytes(16)).decode("utf-8"),
                        "spans": [
                            {
                                "events": [
                                    {
                                        "time": "1794607861156080339",
                                        "nameRef": 1,
                                        "attributes": {
                                            "2": {"stringValueRef": 3},
                                            "4": {"boolValue": False},
                                            "5": {"intValue": "2"},
                                            "6": {"arrayValue": {"values": [{"stringValueRef": 7}, {"intValue": "0"}]}},
                                        },
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        ]
    }

    result = _uncompress_agent_v1_trace(data, "agent")

    event = result["idxTracerPayloads"][0]["chunks"][0]["spans"][0]["events"][0]
    assert event == {
        "time_unix_nano": "1794607861156080339",
        "name": "exception",
        "attributes": {"exception.type": "ValueError", "exception.escaped": False, "attempt": 2, "tags": ["a", 0]},
    }


@scenarios.test_the_test
def test_uncompress_agent_v1_trace_int_and_key_value_list_attributes():
    """Agent v1 protobuf attributes convert int64 strings to ints and recursively uncompress keyValueList/arrayValue."""
    from google.protobuf.json_format import MessageToDict  # noqa: PLC0415
    from typing import Any  # noqa: PLC0415
    from utils.proxy._decoders.protobuf_schemas import TracePayload  # noqa: PLC0415

    msg: Any = TracePayload()
    tp = msg.idxTracerPayloads.add()
    tp.strings.extend(
        ["exploit", "_dd.appsec.enabled", "_dd.stack", "language", "php", "id", "stack-id", "frames", "line"]
    )
    chunk = tp.chunks.add()
    chunk.traceID = bytes([0] * 15 + [1])
    span = chunk.spans.add()
    span.attributes[1].intValue = 1

    kv_exp = span.attributes[2].keyValueList.keyValues.add()
    kv_exp.key = 0  # default 0 omitted by MessageToDict -> "exploit"
    elem = kv_exp.value.arrayValue.values.add()
    kv_lang = elem.keyValueList.keyValues.add()
    kv_lang.key = 3
    kv_lang.value.stringValueRef = 4
    kv_id = elem.keyValueList.keyValues.add()
    kv_id.key = 5
    kv_id.value.stringValueRef = 6
    kv_frames = elem.keyValueList.keyValues.add()
    kv_frames.key = 7
    frame = kv_frames.value.arrayValue.values.add()
    kv_line = frame.keyValueList.keyValues.add()
    kv_line.key = 8
    kv_line.value.intValue = 21

    result = MessageToDict(TracePayload.FromString(msg.SerializeToString()))
    _uncompress_agent_v1_trace(result, "agent")

    attrs = result["idxTracerPayloads"][0]["chunks"][0]["spans"][0]["attributes"]
    assert attrs["_dd.appsec.enabled"] == 1
    assert isinstance(attrs["_dd.appsec.enabled"], int)
    assert attrs["_dd.stack"] == {
        "exploit": [{"language": "php", "id": "stack-id", "frames": [{"line": 21}]}],
    }


@scenarios.test_the_test
def test_invalid_utf8_is_recorded_and_replaced():
    content = b"\x92\xa5hello\xa3a\xffb"  # ["hello", "a\xffb"] where "a\xffb" is not valid UTF-8

    with collect_invalid_utf8() as errors:
        result = unpackb(content)

    assert result == ["hello", "a�b"]
    assert len(errors) == 1
    assert "invalid start byte" in errors[0]


@scenarios.test_the_test
def test_invalid_utf8_in_v1_string_table_is_recorded():
    content = b"\x81\x02\xa5a\xc3(bc"  # {2: "a\xc3(bc"}, container_id is not valid UTF-8

    with collect_invalid_utf8() as errors:
        deserialize_v1_trace(content=content)

    assert len(errors) == 1


@scenarios.test_the_test
def test_valid_utf8_records_nothing():
    with collect_invalid_utf8() as errors:
        assert unpackb(msgpack.packb(["café", "\U0001f600"])) == ["café", "\U0001f600"]
        check_lone_surrogates({"k": ["ok"]}, "JSON")

    assert errors == []


@scenarios.test_the_test
def test_lone_surrogate_in_json_is_recorded():
    with collect_invalid_utf8() as errors:
        check_lone_surrogates(json.loads('{"a": ["ok", "\\ud800"]}'), "JSON")

    assert errors == ["JSON at .a[1]: lone surrogate in '\\ud800'"]


@scenarios.test_the_test
def test_deserialize_stores_invalid_utf8():
    data: dict = {
        "path": "/v0.4/traces",
        "log_filename": "x.json",
        "request": {"headers": [("Content-Type", "application/msgpack")]},
    }
    deserialize(data, "request", b"\x91\x91\x81\xa4name\xa2\xc3(", "library", None)

    assert len(data["request"]["invalid_utf8"]) == 1
    assert "traceback" not in data["request"]


@scenarios.test_the_test
def test_v1_bytes_value_attribute_not_msgpack_is_not_recorded():
    with collect_invalid_utf8() as errors:
        assert decode_v1_bytes_value_attribute(b"plain") == "plain"

    assert errors == []


@scenarios.test_the_test
def test_v1_bytes_value_attribute_parsing_as_msgpack_by_chance_is_not_recorded():
    with collect_invalid_utf8() as errors:
        decode_v1_bytes_value_attribute(b"\xa1\xff")  # binary value, also a msgpack str holding invalid UTF-8

    assert errors == []


@scenarios.test_the_test
def test_deserialize_stores_invalid_utf8_even_if_deserialization_fails():
    data: dict = {
        "path": "/v0.5/traces",
        "log_filename": "x.json",
        "request": {"headers": [("Content-Type", "application/msgpack")]},
    }
    deserialize(data, "request", b"\x91\xa2\xc3(", "library", None)  # not a v0.5 payload, holding invalid UTF-8

    assert "traceback" in data["request"]
    assert len(data["request"]["invalid_utf8"]) == 1


def _deserialize_v04_span(span: dict) -> dict:
    data: dict = {
        "path": "/v0.4/traces",
        "log_filename": "x.json",
        "request": {"headers": [("Content-Type", "application/msgpack")]},
    }
    deserialize(data, "request", msgpack.packb([[span]]), "library", None)
    return data["request"]


@scenarios.test_the_test
def test_invalid_utf8_in_meta_struct_is_not_recorded():
    request = _deserialize_v04_span({"name": "ok", "meta_struct": {"appsec": b"\x91\xa2\xc3("}})

    assert "invalid_utf8" not in request
    assert "traceback" not in request


@scenarios.test_the_test
def test_invalid_utf8_in_meta_sent_as_bin_is_recorded():
    request = _deserialize_v04_span({"name": "ok", "meta": {"good": "café".encode(), "bad": b"a\xc3(b"}})

    assert request["content"][0][0]["meta"]["good"] == "café"
    assert len(request["invalid_utf8"]) == 1
    assert "[][].meta.bad" in request["invalid_utf8"][0]


@scenarios.test_the_test
def test_json_with_utf8_bom_is_accepted():
    data: dict = {
        "path": "/telemetry/proxy/api/v2/apmtelemetry",
        "log_filename": "x.json",
        "request": {"headers": [("Content-Type", "application/json")]},
    }
    deserialize(data, "request", b'\xef\xbb\xbf{"a": "caf\xc3\xa9"}', "library", None)

    assert data["request"]["content"] == {"a": "café"}
    assert "invalid_utf8" not in data["request"]

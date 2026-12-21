"""ETP/v1 decoder (utils/proxy/traces/trace_v1.py) against the trace-intake-v1 spec.

Each test follows a scenario of the spec, or a rule whose violation the decoder records. The decoder
never rejects a payload: it records the rules it breaks (``v1_violations``) and produces a best-effort
output, so that end-to-end tests can assert on both.
"""

import json
import struct
from typing import Any

import msgpack

from tests.schemas.utils.schemas_validators import SchemaValidator
from utils import pytest
from utils.proxy._deserializer import deserialize
from utils.proxy._flow_writer import ObjectDumpEncoder
from utils.proxy._utf8_validation import collect_invalid_utf8
from utils.proxy.traces.trace_v1 import collect_v1_violations, deserialize_v1_trace

pytestmark = pytest.mark.scenario("TEST_THE_TEST")

TRACE_ID = bytes(range(16))
HEX_TRACE_ID = "0x000102030405060708090A0B0C0D0E0F"


def decode(payload: Any | bytes) -> tuple[dict, list[str]]:  # noqa: ANN401
    """Decode a payload (packed unless it already is bytes), and return it with its violated rule ids"""
    content = payload if isinstance(payload, bytes) else msgpack.packb(payload)
    with collect_v1_violations() as violations:
        result = deserialize_v1_trace(content)
    return result, [violation["rule"] for violation in violations]


def with_spans(*spans: Any, **chunk_fields: Any) -> dict:  # noqa: ANN401
    """A payload holding one chunk with these spans"""
    chunk = {6: TRACE_ID, 4: list(spans)}
    chunk.update({int(k.removeprefix("f")): v for k, v in chunk_fields.items()})
    return {11: [chunk]}


def spans_of(result: dict) -> list[dict]:
    return result["chunks"][0]["spans"]


def with_raw_strings(payload: Any, raw: dict[str, bytes]) -> bytes:  # noqa: ANN401
    """Pack a payload, replacing placeholder strings by raw bytes (e.g. invalid UTF-8) of the same length"""
    content = msgpack.packb(payload)
    for placeholder, raw_bytes in raw.items():
        assert len(placeholder.encode()) == len(raw_bytes)
        packed = msgpack.packb(placeholder)
        content = content.replace(packed, packed[: -len(raw_bytes)] + raw_bytes)
    return content


# Request body is one TracerPayload map


def test_array_body():
    result, rules = decode([{1: "svc"}])
    assert result == {}
    assert rules == ["invalid_payload"]


def test_body_not_msgpack():
    with collect_v1_violations() as violations, pytest.raises(ValueError):  # msgpack's ExtraData is a ValueError
        deserialize_v1_trace(b"\x80\x80")
    assert [violation["rule"] for violation in violations] == ["invalid_payload"]


# Messages are maps keyed by proto field number


def test_field_numbers_as_keys():
    result, rules = decode(with_spans({1: "svc", 2: "op", 3: "res"}))
    assert spans_of(result) == [{"service": "svc", "name": "op", "resource": "res"}]
    assert rules == []


def test_field_names_as_keys():
    result, rules = decode(with_spans({"service": "svc"}))
    assert spans_of(result) == [{}]
    assert rules == ["invalid_field_key"]


def test_omitted_fields():
    result, rules = decode(with_spans({}))
    assert spans_of(result) == [{}]
    assert rules == []


# TracerPayload and TraceChunk fields


def test_container_id_missing():
    result, rules = decode({2: 0, 3: "java"})
    assert result == {"container_id": "", "language_name": "java"}
    assert rules == []


def test_full_chunk():
    result, rules = decode({11: [{6: TRACE_ID, 1: 1, 7: 3, 5: False}]})
    assert result["chunks"] == [
        {"trace_id": HEX_TRACE_ID, "priority": 1, "sampling_mechanism": 3, "dropped_trace": False}
    ]
    assert rules == []


def test_trace_id_sent_as_a_string():
    _, rules = decode({11: [{6: "0102030405060708090a0b0c0d0e0f10"}]})
    assert rules == ["invalid_field_type"]


@pytest.mark.parametrize("trace_id", [bytes(8), bytes(17)], ids=["8_bytes", "17_bytes"])
def test_trace_id_length(trace_id: bytes):
    result, rules = decode({11: [{6: trace_id}]})
    assert result["chunks"][0]["trace_id"] == "0x" + trace_id.hex().upper()
    assert rules == ["trace_id_length"]


def test_trace_id_missing():
    result, rules = decode({11: [{1: 1}]})
    assert result["chunks"] == [{"priority": 1}]
    assert rules == ["trace_id_length"]


# Span, SpanLink and SpanEvent fields


def test_error_flag_as_a_bool():
    result, rules = decode(with_spans({8: True}))
    assert spans_of(result) == [{"error": True}]
    assert rules == []


def test_error_flag_as_an_integer():
    result, rules = decode(with_spans({8: 1}))
    assert spans_of(result) == [{"error": 1}]  # kept, so that the schema reports it too
    assert rules == ["invalid_field_type"]


def test_span_link():
    result, rules = decode(with_spans({11: [{1: bytes(range(16, 32)), 2: 42, 4: "rojo=00f067aa0ba902b7"}]}))
    assert spans_of(result)[0]["span_links"] == [
        {"trace_id": "0x101112131415161718191A1B1C1D1E1F", "span_id": 42, "tracestate": "rojo=00f067aa0ba902b7"}
    ]
    assert rules == []


def test_span_event():
    result, rules = decode(with_spans({12: [{1: 1700000000000000000, 2: "exception"}]}))
    assert spans_of(result)[0]["span_events"] == [{"time_unix_nano": 1700000000000000000, "name": "exception"}]
    assert rules == []


# Integer and float encodings


def test_smallest_integer_encoding():
    content = msgpack.packb(with_spans({4: 0x7F}))
    assert b"\x04\x7f" in content  # positive fixint
    result, rules = decode(content.replace(b"\x04\x7f", b"\x04\x05"))
    assert spans_of(result) == [{"span_id": 5}]
    assert rules == []


def test_value_out_of_range():
    _, rules = decode(with_spans(f7=2**32))
    assert rules == ["invalid_field_type"]


def test_negative_value_in_an_unsigned_field():
    _, rules = decode(with_spans({7: -1}))
    assert rules == ["invalid_field_type"]


def test_float32_double():
    content = msgpack.packb(with_spans({9: ["ratio", 3, 0.5]}))
    float64 = b"\xcb" + struct.pack(">d", 0.5)
    assert float64 in content
    result, rules = decode(content.replace(float64, b"\xca" + struct.pack(">f", 0.5)))
    assert spans_of(result)[0]["attributes"] == {"ratio": 0.5}
    assert rules == []


# Streaming strings


def test_first_use_then_reference():
    result, rules = decode(with_spans({1: "my-svc"}, {1: 1}))
    assert [span["service"] for span in spans_of(result)] == ["my-svc", "my-svc"]
    assert rules == []


def test_string_sent_as_bin():
    result, rules = decode(with_spans({1: b"svc"}))
    assert spans_of(result) == [{"service": b"svc"}]
    assert rules == ["invalid_field_type"]


def test_index_numbering():
    payload = with_spans({1: "my-svc", 3: "resource1", 9: ["my-custom-tag", 1, 0, "a", 1, 1, "b", 1, 2, "c", 1, 3]})
    result, rules = decode(payload)
    attributes = spans_of(result)[0]["attributes"]
    assert attributes == {"my-custom-tag": "", "a": "my-svc", "b": "resource1", "c": "my-custom-tag"}
    assert rules == []


def test_strings_are_resolved_in_wire_order():
    """Chunks may come before the payload fields, and the origin after the spans"""
    payload = {
        11: [{4: [{1: "svc", 13: "prod"}], 2: "rum", 6: TRACE_ID}, {2: 3, 6: TRACE_ID}],
        7: 2,
    }
    result, rules = decode(payload)
    assert result["env"] == "prod"
    assert [chunk["origin"] for chunk in result["chunks"]] == ["rum", "rum"]
    assert rules == []


def test_table_not_shared_between_requests():
    _, first_rules = decode(with_spans({1: "svc"}))
    result, second_rules = decode(with_spans({1: 1}))
    assert first_rules == []
    assert spans_of(result) == [{}]
    assert second_rules == ["unseen_string_index"]


def test_forward_reference():
    """The service references "res", sent later in the span: it must not resolve to it"""
    result, rules = decode(with_spans({1: 2, 2: "op", 3: "res"}))
    assert spans_of(result) == [{"name": "op", "resource": "res"}]
    assert rules == ["unseen_string_index"]


def test_reference_past_the_end_of_the_table():
    result, rules = decode(with_spans({1: 5, 2: "op"}, {1: "svc"}))
    assert spans_of(result) == [{"name": "op"}, {"service": "svc"}]
    assert rules == ["unseen_string_index"]


# Each string is sent inline at most once


def test_string_repeated_inline():
    result, rules = decode(with_spans({1: "my-svc"}, {1: "my-svc", 2: 2}))
    # the repeated string still takes an index, so that the next indexes keep matching the encoder's numbering
    assert spans_of(result) == [{"service": "my-svc"}, {"service": "my-svc", "name": "my-svc"}]
    assert rules == ["duplicate_inline_string"]


def test_string_repeated_inline_by_java_lone_surrogates():
    """dd-trace-java encodes a lone surrogate as "?": two different Java strings become the same inline string"""
    first, second = "op\ud800".encode("utf-8", errors="replace"), "op\udc00".encode("utf-8", errors="replace")
    assert first == second == b"op?"
    _, rules = decode(with_spans({2: first.decode()}, {2: second.decode()}))
    assert rules == ["duplicate_inline_string"]


def test_empty_string_inline():
    result, rules = decode(with_spans({1: "", 2: 1}))
    assert spans_of(result) == [{"service": "", "name": ""}]
    assert rules == ["empty_string_inline"]


def test_empty_string_by_index():
    result, rules = decode(with_spans({1: 0}))
    assert spans_of(result) == [{"service": ""}]
    assert rules == []


# Explicit string table


def test_strings_sent_up_front():
    result, rules = decode({1: ["", "my-svc", "op"], **with_spans({1: 1, 2: 2})})
    assert spans_of(result) == [{"service": "my-svc", "name": "op"}]
    assert rules == []


def test_strings_sent_up_front_without_leading_empty_string():
    result, rules = decode({1: ["my-svc", "op"], **with_spans({1: 1, 2: 2})})
    assert spans_of(result) == [{"service": "my-svc", "name": "op"}]
    assert rules == []


def test_explicit_table_after_inline_strings():
    result, rules = decode({3: "java", 1: ["", "svc"], **with_spans({1: 2})})
    assert spans_of(result) == [{"service": "svc"}]
    assert rules == ["string_table_order"]


def test_duplicate_entry_in_the_explicit_table():
    _, rules = decode({1: ["", "svc", "svc"]})
    assert rules == ["duplicate_inline_string"]


def test_explicit_table_entry_sent_inline_again():
    _, rules = decode({1: ["", "svc"], **with_spans({1: "svc"})})
    assert rules == ["duplicate_inline_string"]


# Invalid UTF-8 is repaired


def test_invalid_bytes():
    content = with_raw_strings(with_spans({3: "res-\x01"}), {"res-\x01": b"res-\xff"})
    with collect_invalid_utf8() as invalid_utf8:
        result, rules = decode(content)
    assert spans_of(result) == [{"resource": "res-\ufffd"}]
    assert rules == []
    assert len(invalid_utf8) == 1  # recorded as invalid UTF-8, not as a v1 violation


def test_strings_equal_only_after_repair():
    payload = with_spans({1: "a\x01", 2: "a\x02", 3: "a\ufffd", 10: 1, 13: 2, 14: 3})
    content = with_raw_strings(payload, {"a\x01": b"a\xff", "a\x02": b"a\xfe"})
    result, rules = decode(content)
    assert set(spans_of(result)[0].values()) == {"a\ufffd"}
    assert rules == []


def test_same_invalid_string_repeated_inline():
    content = with_raw_strings(with_spans({1: "a\x01", 2: "a\x02"}), {"a\x01": b"a\xff", "a\x02": b"a\xff"})
    _, rules = decode(content)
    assert rules == ["duplicate_inline_string"]


def test_valid_string_repeated_after_repaired_copies():
    """The first valid copy of a repaired string is an alias, but a second one is a re-send"""
    content = with_raw_strings(with_spans({1: "a\x01", 2: "a\ufffd", 3: "a\ufffd"}), {"a\x01": b"a\xff"})
    _, rules = decode(content)
    assert rules == ["duplicate_inline_string"]


# Attributes, AnyValues


def test_two_attributes():
    result, rules = decode(with_spans({9: ["http.method", 1, "GET", "retries", 4, 2]}))
    assert spans_of(result)[0]["attributes"] == {"http.method": "GET", "retries": 2}
    assert rules == []


def test_attributes_length_not_a_multiple_of_3():
    result, rules = decode(with_spans({9: ["http.method", 1, "GET", "orphan"]}, {1: 3}))
    assert spans_of(result)[0]["attributes"] == {"http.method": "GET"}
    assert spans_of(result)[1] == {"service": "orphan"}  # strings of the leftover still take indexes
    assert rules == ["invalid_array_length"]


def test_attributes_as_a_map():
    result, rules = decode(with_spans({9: {"http.method": "GET"}}, {1: 2}))
    assert spans_of(result) == [{}, {"service": "GET"}]
    assert rules == ["invalid_field_type"]


def test_duplicate_attribute_key():
    result, rules = decode(with_spans({9: ["k", 4, 1, 1, 4, 2]}))
    assert spans_of(result)[0]["attributes"] == {"k": 2}
    assert rules == []


def test_int_value():
    result, rules = decode(b"\x81\x0a\x93\xa1k\x04\x05")  # {10: ["k", 4, 5]}
    assert result == {"attributes": {"k": 5}}
    assert rules == []


def test_string_value_by_reference():
    result, rules = decode({3: "java", 10: ["lang", 1, 1]})
    assert result["attributes"] == {"lang": "java"}
    assert rules == []


def test_unknown_type_tag():
    result, rules = decode(with_spans({9: ["k", 8, "v", "ok", 2, True]}, {1: 2}))
    assert spans_of(result)[0]["attributes"] == {"ok": True}
    assert spans_of(result)[1] == {"service": "v"}
    assert rules == ["unknown_value_type"]


def test_array_of_two_ints():
    result, rules = decode(with_spans({9: ["k", 6, [4, 1, 4, 2]]}))
    assert spans_of(result)[0]["attributes"] == {"k": [1, 2]}
    assert rules == []


def test_array_odd_length():
    _, rules = decode(with_spans({9: ["k", 6, [4, 1, 4]]}))
    assert rules == ["invalid_array_length"]


def test_nested_key_value_list():
    result, rules = decode(with_spans({9: ["m", 7, ["k", 2, True]]}))
    assert spans_of(result)[0]["attributes"] == {"m": {"k": True}}
    assert rules == []


def test_key_value_list_encoded_as_a_map():
    _, rules = decode(with_spans({9: ["m", 7, {"k": True}]}))
    assert rules == ["invalid_field_type"]


def nested_arrays(levels: int) -> list:
    value: list = [4, 1]
    for _ in range(levels - 1):
        value = [6, value]
    return value


def test_arrays_nested_64_levels_deep():
    _, rules = decode(with_spans({9: ["k", 6, nested_arrays(64)]}))
    assert rules == []


def test_arrays_nested_too_deep():
    _, rules = decode(with_spans({9: ["k", 6, nested_arrays(65)]}))
    assert rules == ["nesting_too_deep"]


def nested_key_value_lists(levels: int) -> list:
    value: list = ["leaf", 4, 1]
    for level in range(levels - 1):
        value = [f"k{level}", 7, value]
    return value


def test_key_value_lists_nested_32_levels_deep():
    # a keyValueList counts as two levels: the list, and its values
    _, rules = decode(with_spans({9: ["k", 7, nested_key_value_lists(32)]}))
    assert rules == []


def test_key_value_lists_nested_too_deep():
    _, rules = decode(with_spans({9: ["k", 7, nested_key_value_lists(33)]}))
    assert rules == ["nesting_too_deep"]


@pytest.mark.parametrize("value", [1.5, "not-bin"], ids=["float", "str"])
def test_attribute_value_of_the_wrong_type(value: object):
    _, rules = decode(with_spans({9: ["k", 5, value]}))  # 5 is bytes
    assert rules == ["invalid_field_type"]


# Unknown fields are skipped


def test_unknown_field_without_strings():
    result, rules = decode(with_spans({1: "svc", 99: 42}))
    assert spans_of(result) == [{"service": "svc"}]
    assert rules == []


def test_unknown_field_with_a_new_string():
    result, rules = decode(with_spans({99: "x"}, {1: 1}))
    assert spans_of(result) == [{}, {"service": "x"}]
    assert rules == []


def test_unknown_field_with_a_map_key():
    result, rules = decode(with_spans({99: {"k": 1}}, {1: 1}))
    assert spans_of(result) == [{}, {"service": "k"}]
    assert rules == []


def test_unknown_field_with_nested_strings():
    result, rules = decode(with_spans({99: [{"a": ["b", {"c": "d"}]}]}, {1: 1, 2: 2, 3: 3, 10: 4}))
    assert spans_of(result)[1] == {"service": "a", "name": "b", "resource": "c", "type": "d"}
    assert rules == []


def test_unknown_field_in_every_message():
    payload = {
        99: "p",
        11: [
            {
                99: "c",
                6: TRACE_ID,
                4: [{99: "s", 11: [{99: "l", 2: 1}], 12: [{99: "e", 1: 2}], 1: 1, 2: 2, 3: 3, 10: 4, 13: 5}],
            }
        ],
    }
    result, rules = decode(payload)
    span = spans_of(result)[0]
    assert (span["service"], span["name"], span["resource"], span["type"], span["env"]) == ("p", "c", "s", "l", "e")
    assert span["span_links"] == [{"span_id": 1}]
    assert span["span_events"] == [{"time_unix_nano": 2}]
    assert rules == []


def test_unknown_field_string_repeated_inline():
    _, rules = decode(with_spans({1: "svc", 99: ["svc"]}))
    assert rules == ["duplicate_inline_string"]


def test_unknown_field_nested_too_deep():
    value: Any = "x"
    for _ in range(66):
        value = [value]
    _, rules = decode(with_spans({99: value}))
    assert rules == ["nesting_too_deep"]


# Where violations are stored


def _deserialize_v1_request(content: bytes) -> dict:
    data: dict = {
        "path": "/v1.0/traces",
        "log_filename": "v1.0_traces.json",
        "request": {"headers": [("Content-Type", "application/msgpack")]},
    }
    deserialize(data, "request", content, "library", None)
    return data


def test_violations_are_stored_in_the_request():
    data = _deserialize_v1_request(msgpack.packb(with_spans({1: "svc"}, {1: "svc"})))
    assert data["request"]["v1_violations"] == [
        {
            "rule": "duplicate_inline_string",
            "path": "$.chunks[0].spans[1].service",
            "message": "'svc' sent inline at index 2, but it is already at index 1",
        }
    ]
    assert "traceback" not in data["request"]

    # the proxy persists it as JSON, and the payload still validates against its schema
    data = json.loads(json.dumps(data, cls=ObjectDumpEncoder))
    assert [error.message for error in SchemaValidator("library").get_errors(data)] == []


def test_valid_payload_stores_no_violations():
    data = _deserialize_v1_request(msgpack.packb(with_spans({1: "svc"}, {1: 1})))
    assert "v1_violations" not in data["request"]


@pytest.mark.parametrize(
    "content",
    [
        msgpack.packb({1: [["not-a-str"]]}),
        msgpack.packb({1: ["svc", {"k": "v"}]}),
        msgpack.packb({2: msgpack.Timestamp(0)}),
        msgpack.packb(with_spans({1: msgpack.ExtType(42, b"x")})),
    ],
    ids=["array-in-string-table", "map-in-string-table", "timestamp-field", "ext-type-field"],
)
def test_wrong_type_values_can_be_dumped_to_json(content: bytes):
    data = _deserialize_v1_request(content)
    assert "traceback" not in data["request"]
    assert "invalid_field_type" in [violation["rule"] for violation in data["request"]["v1_violations"]]
    json.dumps(data, cls=ObjectDumpEncoder)  # the proxy persists it as JSON


def test_field_number_larger_than_uint32():
    result, rules = decode({2**32: "x", 7: "env"})
    assert result == {"env": "env"}
    assert rules == ["invalid_field_key"]


def test_any_value_type_tag_larger_than_uint32():
    _, rules = decode(with_spans({9: ["k", 2**32, 1]}))
    assert rules == ["invalid_field_type"]


def test_chunk_trace_id_of_the_wrong_type_is_recorded_once():
    _, rules = decode({11: [{6: []}]})
    assert rules == ["invalid_field_type"]


def test_invalid_field_key_message_is_truncated():
    with collect_v1_violations() as violations:
        deserialize_v1_trace(msgpack.packb(with_spans({"x" * 1000: 1})))
    assert [violation["rule"] for violation in violations] == ["invalid_field_key"]
    assert len(violations[0]["message"]) < 200


def test_violations_are_stored_even_if_deserialization_fails():
    # the duplicate is found before the invalid _dd.appsec.json value makes the deserialization fail
    data = _deserialize_v1_request(msgpack.packb(with_spans({1: "svc"}, {1: "svc", 9: ["_dd.appsec.json", 1, "{"]})))
    assert "traceback" in data["request"]
    assert [violation["rule"] for violation in data["request"]["v1_violations"]] == ["duplicate_inline_string"]

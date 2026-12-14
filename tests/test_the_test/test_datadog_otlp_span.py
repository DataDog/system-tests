# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2021 Datadog, Inc.

"""Unit tests for DataDogOtlpSpan and interfaces.mocked_backend.get_datadog_otel_spans."""

import base64
import gzip
import json
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import msgpack

from utils import features, pytest, scenarios
from utils._weblog import HttpResponse
from utils.dd_types import DataDogOtlpSpan
from utils.interfaces._mocked_backend import _MockedBackendInterfaceValidator


def _bytes_value_msgpack(payload: object) -> dict[str, str]:
    return {"bytesValue": base64.b64encode(msgpack.packb(payload)).decode("ascii")}


def _b64_msgpack(payload: object) -> str:
    return base64.b64encode(msgpack.packb(payload)).decode("ascii")


def _b64_gzip_json(payload: object) -> str:
    return base64.b64encode(gzip.compress(json.dumps(payload).encode("utf-8"))).decode("ascii")


def _make_span(
    attributes: dict[str, Any],
    *,
    name: str = "GET /waf",
    parent_span_id: Any = None,  # noqa: ANN401
    trace_id: str = "0123456789abcdef0123456789abcdef",
    resource_attrs: dict[str, Any] | None = None,
    siblings: list[dict[str, Any]] | None = None,
) -> DataDogOtlpSpan:
    raw_span: dict[str, Any] = {"name": name, "traceId": trace_id, "attributes": attributes}
    if parent_span_id is not None:
        raw_span["parentSpanId"] = parent_span_id
    spans = [*(siblings or []), raw_span]
    resource_span = {
        "resource": {"attributes": {} if resource_attrs is None else resource_attrs},
        "scopeSpans": [{"spans": spans}],
    }
    return DataDogOtlpSpan({}, resource_span, raw_span)


@features.not_reported
@scenarios.test_the_test
def test_datadog_otlp_span_separates_meta_metrics_and_decodes_api_security_schemas() -> None:
    span = _make_span(
        {
            "appsec.event": True,
            "appsec": _bytes_value_msgpack({"triggers": []}),
            "http.client_ip": "42.42.42.42",
            "_dd.appsec.enabled": 1,
            "_dd.appsec.waf.duration": 42.5,
            "_dd.appsec.s.req.query": _b64_gzip_json([{"smoke_query": [8]}]),
            "_dd.appsec.s.req.cookies": json.dumps([{"smoke_cookie": [8]}]),
        }
    )

    assert span.meta["appsec.event"] is True
    assert span.meta["http.client_ip"] == "42.42.42.42"
    assert span.meta["_dd.appsec.s.req.query"] == [{"smoke_query": [8]}]
    assert span.meta["_dd.appsec.s.req.cookies"] == [{"smoke_cookie": [8]}]
    assert "appsec" not in span.meta
    assert "_dd.appsec.enabled" not in span.meta
    assert span.metrics == {"_dd.appsec.enabled": 1, "_dd.appsec.waf.duration": 42.5}
    assert "appsec.event" not in span.metrics


@features.not_reported
@scenarios.test_the_test
def test_datadog_otlp_span_rejects_malformed_api_security_schema() -> None:
    span = _make_span({"_dd.appsec.s.req.query": "not-json-or-gzip"})
    with pytest.raises(ValueError, match="Invalid base64"):
        _ = span.meta


@features.not_reported
@scenarios.test_the_test
@pytest.mark.parametrize(
    ("raw_priority", "expected"),
    [
        (2, 2),
        (2.0, 2),
        (True, None),
        ("2", None),
        (2.5, None),
        (None, None),
    ],
)
def test_datadog_otlp_span_sampling_priority(raw_priority: Any, expected: int | None) -> None:  # noqa: ANN401
    attrs = {} if raw_priority is None else {"_sampling_priority_v1": raw_priority}
    span = _make_span(attrs)
    assert span.get_sampling_priority() == expected


@features.not_reported
@scenarios.test_the_test
def test_datadog_otlp_span_inherits_sampling_priority_within_same_resource_span_and_trace() -> None:
    same_trace_root = {
        "name": "POST /ai_guard/evaluate",
        "traceId": "0123456789abcdef0123456789abcdef",
        "attributes": {"_sampling_priority_v1": 2},
    }
    other_trace_root = {
        "name": "GET /other",
        "traceId": "fedcba9876543210fedcba9876543210",
        "attributes": {"_sampling_priority_v1": 2},
    }

    child_same_batch = _make_span(
        {"ai_guard.action": "ALLOW"},
        name="ai_guard",
        parent_span_id="0000000000000001",
        trace_id="0123456789abcdef0123456789abcdef",
        siblings=[same_trace_root],
    )
    assert child_same_batch.get_sampling_priority() == 2

    child_other_trace = _make_span(
        {"ai_guard.action": "ALLOW"},
        name="ai_guard",
        parent_span_id="0000000000000001",
        trace_id="0123456789abcdef0123456789abcdef",
        siblings=[other_trace_root],
    )
    assert child_other_trace.get_sampling_priority() is None

    # A span carrying its own malformed _sampling_priority_v1 must not silently fall back to a sibling.
    malformed_own_priority = _make_span(
        {"_sampling_priority_v1": "2"},
        name="ai_guard",
        parent_span_id="0000000000000001",
        trace_id="0123456789abcdef0123456789abcdef",
        siblings=[same_trace_root],
    )
    assert malformed_own_priority.get_sampling_priority() is None


@features.not_reported
@scenarios.test_the_test
def test_datadog_otlp_span_structured_payloads_accepts_msgpack_and_json_carriers() -> None:
    msgpack_report = {"triggers": [{"rule": {"id": "ua0-600-12x"}}]}
    json_report = {"triggers": [{"rule": {"id": "rasp-930-100"}}]}
    span = _make_span(
        {
            "appsec": _bytes_value_msgpack(msgpack_report),
            "_dd.appsec.json": json.dumps(json_report),
        }
    )

    assert span.get_structured_payloads("appsec", "_dd.appsec.json") == [msgpack_report, json_report]
    assert span.get_structured_payloads("iast", "_dd.iast.json") == []


@features.not_reported
@scenarios.test_the_test
@pytest.mark.parametrize(
    ("attrs", "key", "json_tag", "match"),
    [
        # Valid base64 MessagePack sent in stringValue instead of bytesValue must be rejected.
        ({"appsec": _b64_msgpack({"triggers": []})}, "appsec", "_dd.appsec.json", "OTLP bytesValue carrier"),
        ({"appsec": '{"triggers": []}'}, "appsec", "_dd.appsec.json", "OTLP bytesValue carrier"),
        ({"appsec": {"bytesValue": '{"triggers": []}'}}, "appsec", "_dd.appsec.json", "MessagePack bytesValue"),
        ({"appsec": _bytes_value_msgpack(["not-a-dict"])}, "appsec", None, "Expected decoded dict"),
        (
            {"_dd.appsec.json": {"bytesValue": base64.b64encode(b'{"triggers": []}').decode("ascii")}},
            "appsec",
            "_dd.appsec.json",
            "Expected JSON string",
        ),
        ({"_dd.appsec.json": "{not-json"}, "appsec", "_dd.appsec.json", "valid JSON"),
        ({"_dd.appsec.json": "[1, 2]"}, "appsec", "_dd.appsec.json", "Expected decoded dict"),
    ],
)
def test_datadog_otlp_span_structured_payloads_strictly_rejects_invalid_wire_shapes(
    attrs: dict[str, Any],
    key: str,
    json_tag: str | None,
    match: str,
) -> None:
    span = _make_span(attrs)
    with pytest.raises(AssertionError, match=match):
        span.get_structured_payloads(key, json_tag)


@features.not_reported
@scenarios.test_the_test
@pytest.mark.parametrize(
    ("parent_span_id", "expected"),
    [
        (None, True),
        ("", True),
        ("0000000000000000", True),
        (base64.b64encode(b"\x00" * 8).decode("ascii"), True),
        ("0000000000000001", False),
        (base64.b64encode(b"\x00\x00\x00\x00\x00\x00\x00\x01").decode("ascii"), False),
    ],
)
def test_datadog_otlp_span_root_detection(parent_span_id: Any, *, expected: bool) -> None:  # noqa: ANN401
    span = _make_span({}, parent_span_id=parent_span_id)
    assert span.is_root() is expected


@features.not_reported
@scenarios.test_the_test
def test_datadog_otlp_span_resource_name_and_trace_id() -> None:
    raw_trace_id = bytes.fromhex("0123456789abcdef0123456789abcdef")
    span_with_attr = _make_span(
        {"resource.name": "ai_guard"},
        name="internal",
        trace_id=base64.b64encode(raw_trace_id).decode("ascii"),
    )
    assert span_with_attr.get_span_resource() == "ai_guard"
    assert span_with_attr.trace_id == "0123456789abcdef0123456789abcdef"

    span_without_attr = _make_span({}, name="ai_guard")
    assert span_without_attr.get_span_resource() == "ai_guard"


@features.not_reported
@scenarios.test_the_test
@pytest.mark.parametrize(
    ("resource_attrs", "span_attrs", "expected"),
    [
        ({"host.name": "weblog-a"}, {}, "weblog-a"),
        ({"datadog.host.name": "weblog-b"}, {}, "weblog-b"),
        ({}, {"_dd.hostname": "weblog-c"}, "weblog-c"),
        ({"host.name": ""}, {"_dd.hostname": "weblog-c"}, "weblog-c"),
        ({}, {}, None),
        ({"host.name": ""}, {"_dd.hostname": ""}, None),
    ],
)
def test_datadog_otlp_span_reported_hostname(
    resource_attrs: dict[str, Any],
    span_attrs: dict[str, Any],
    expected: str | None,
) -> None:
    span = _make_span(span_attrs, resource_attrs=resource_attrs)
    assert span.get_reported_hostname() == expected


@features.not_reported
@scenarios.test_the_test
def test_mocked_backend_get_datadog_otel_spans_returns_typed_views(tmp_path: Path) -> None:
    rid = "A" * 36
    payload = {
        "log_filename": "00001__v1_traces.json",
        "path": "/v1/traces",
        "host": "otlp.mocked-backend.invalid",
        "request": {
            "headers": [("dd-api-key", "weblog-key")],
            "content": {
                "resourceSpans": [
                    {
                        "resource": {"attributes": {"host.name": "weblog"}},
                        "scopeSpans": [
                            {
                                "spans": [
                                    {
                                        "spanId": "root",
                                        "traceId": "0123456789abcdef0123456789abcdef",
                                        "name": "GET /waf",
                                        "attributes": {
                                            "http.request.headers.user-agent": f"Arachni/v1 rid/{rid}",
                                            "_sampling_priority_v1": 2,
                                            "appsec": _bytes_value_msgpack({"triggers": []}),
                                        },
                                    }
                                ]
                            }
                        ],
                    }
                ]
            },
        },
        "response": {"status_code": 202, "content": {}},
    }
    interface = _MockedBackendInterfaceValidator()
    interface.configure(str(tmp_path), replay=True)
    log_dir = Path(interface.log_folder)
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "00001__v1_traces.json").write_text(json.dumps(payload), encoding="utf-8")
    interface.load_data_from_logs()

    request = Mock(spec=HttpResponse)
    request.get_rid.return_value = rid
    spans = list(interface.get_datadog_otel_spans(request, with_api_key="weblog-key"))
    assert len(spans) == 1
    assert isinstance(spans[0], DataDogOtlpSpan)
    assert spans[0].get_sampling_priority() == 2
    assert spans[0].get_reported_hostname() == "weblog"
    assert spans[0].get_structured_payloads("appsec") == [{"triggers": []}]

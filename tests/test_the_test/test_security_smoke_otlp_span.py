# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2021 Datadog, Inc.

"""Unit tests for the strict direct-OTLP smoke span adapter and delivery checks."""

import base64
import gzip
import json
from typing import Any
from unittest.mock import Mock, patch

import msgpack

from tests.appsec.smoke_tests.utils import assert_direct_otlp_export
from utils import features, interfaces, pytest, scenarios
from utils._weblog import HttpResponse
from utils.dd_types import DataDogOtlpSpan
from utils.mocked_backend import MOCKED_BACKEND_DOMAIN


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
) -> DataDogOtlpSpan:
    raw_span: dict[str, Any] = {"name": name, "traceId": trace_id, "attributes": attributes}
    if parent_span_id is not None:
        raw_span["parentSpanId"] = parent_span_id
    resource_span = {"resource": {"attributes": resource_attrs or {"host.name": "weblog-host"}}}
    return DataDogOtlpSpan({}, resource_span, raw_span)


@features.not_reported
@scenarios.test_the_test
def test_otlp_smoke_span_separates_meta_metrics_and_decodes_api_security_schemas() -> None:
    span = _make_span(
        {
            "appsec.event": True,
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
    assert "_dd.appsec.enabled" not in span.meta
    assert span.metrics == {"_dd.appsec.enabled": 1, "_dd.appsec.waf.duration": 42.5}
    assert "appsec.event" not in span.metrics


@features.not_reported
@scenarios.test_the_test
def test_otlp_smoke_span_rejects_malformed_api_security_schema() -> None:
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
def test_otlp_smoke_span_sampling_priority(raw_priority: Any, expected: int | None) -> None:  # noqa: ANN401
    attrs = {} if raw_priority is None else {"_sampling_priority_v1": raw_priority}
    span = _make_span(attrs)
    assert span.get_sampling_priority() == expected


@features.not_reported
@scenarios.test_the_test
def test_otlp_smoke_span_structured_payloads_accepts_msgpack_and_json_carriers() -> None:
    msgpack_report = {"triggers": [{"rule": {"id": "ua0-600-12x"}}]}
    json_report = {"triggers": [{"rule": {"id": "rasp-930-100"}}]}
    span = _make_span(
        {
            "appsec": _b64_msgpack(msgpack_report),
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
        ({"appsec": '{"triggers": []}'}, "appsec", "_dd.appsec.json", "MessagePack bytesValue"),
        ({"appsec": _b64_msgpack(["not-a-dict"])}, "appsec", None, "Expected decoded dict"),
        ({"_dd.appsec.json": "{not-json"}, "appsec", "_dd.appsec.json", "valid JSON"),
        ({"_dd.appsec.json": "[1, 2]"}, "appsec", "_dd.appsec.json", "Expected decoded dict"),
    ],
)
def test_otlp_smoke_span_structured_payloads_strictly_rejects_invalid_wire_shapes(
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
def test_otlp_smoke_span_root_detection(parent_span_id: Any, *, expected: bool) -> None:  # noqa: ANN401
    span = _make_span({}, parent_span_id=parent_span_id)
    assert span.is_root() is expected


@features.not_reported
@scenarios.test_the_test
def test_otlp_smoke_span_resource_name_and_trace_id() -> None:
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
    ("host", "status_code", "response_content", "resource_attrs", "span_attrs", "error_match"),
    [
        (f"otlp.{MOCKED_BACKEND_DOMAIN}", 202, {}, {"host.name": "weblog-host"}, {}, None),
        (f"otlp.{MOCKED_BACKEND_DOMAIN}", 202, {}, {"datadog.host.name": "weblog-host"}, {}, None),
        (f"otlp.{MOCKED_BACKEND_DOMAIN}", 202, {}, {}, {"_dd.hostname": "weblog-host"}, None),
        (
            f"trace.agent.{MOCKED_BACKEND_DOMAIN}",
            202,
            {},
            {"host.name": "weblog-host"},
            {},
            "Unexpected OTLP intake host",
        ),
        (f"otlp.{MOCKED_BACKEND_DOMAIN}", 500, {}, {"host.name": "weblog-host"}, {}, "rejected export"),
        (
            f"otlp.{MOCKED_BACKEND_DOMAIN}",
            202,
            {"partialSuccess": {"rejectedSpans": "1"}},
            {"host.name": "weblog-host"},
            {},
            "rejected spans",
        ),
        (f"otlp.{MOCKED_BACKEND_DOMAIN}", 202, {}, {}, {}, "report a hostname"),
        (f"otlp.{MOCKED_BACKEND_DOMAIN}", 202, {}, {"host.name": ""}, {"_dd.hostname": ""}, "report a hostname"),
    ],
)
def test_assert_direct_otlp_export_checks_delivery_and_hostname(
    host: str,
    status_code: int,
    response_content: dict[str, Any],
    resource_attrs: dict[str, Any],
    span_attrs: dict[str, Any],
    error_match: str | None,
) -> None:
    data = {
        "host": host,
        "request": {"headers": [("dd-api-key", "weblog-key")]},
        "response": {"status_code": status_code, "content": response_content},
    }
    resource_span = {"resource": {"attributes": resource_attrs}}
    raw_span = {"attributes": span_attrs}
    request = Mock(spec=HttpResponse)
    scenario = Mock(weblog_api_key="weblog-key", dd_site=MOCKED_BACKEND_DOMAIN)

    with (
        patch("tests.appsec.smoke_tests.utils.context.scenario", scenario),
        patch.object(interfaces.mocked_backend, "get_otel_spans", return_value=[(data, resource_span, raw_span)]),
    ):
        if error_match is None:
            assert_direct_otlp_export(request)
        else:
            with pytest.raises(AssertionError, match=error_match):
                assert_direct_otlp_export(request)

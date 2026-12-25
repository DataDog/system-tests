import json
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

from utils import pytest

from tests.otel.test_tracing_otlp import OtelSpanRecord, _server_span_by_request_id
from utils import features, scenarios
from utils._weblog import HttpResponse
from utils.dd_constants import SpanKind
from utils.interfaces._mocked_backend import _MockedBackendInterfaceValidator
from utils.interfaces import is_otel_http_client_span
from utils.interfaces._open_telemetry import OpenTelemetryInterfaceValidator


REQUEST_ID = "A" * 36
USER_AGENT = f"system_tests rid/{REQUEST_ID}"
OTHER_USER_AGENT = "system_tests rid/" + "B" * 36
TEST_TAG = "system_tests.request.user_agent"
STANDARD_TAGS = ("http.request.headers.user-agent", "http.useragent", "user_agent.original")


def _payload(spans: list[dict[str, Any]]) -> dict[str, Any]:
    return {"request": {"content": {"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]}}}


@features.not_reported
@scenarios.test_the_test
@pytest.mark.parametrize(
    ("attributes", "request_id", "matches"),
    [
        *[({key: USER_AGENT}, REQUEST_ID, True) for key in STANDARD_TAGS],
        ({TEST_TAG: USER_AGENT}, REQUEST_ID, True),
        ({TEST_TAG: OTHER_USER_AGENT}, REQUEST_ID, False),
        ({TEST_TAG: "without a request id"}, REQUEST_ID, False),
        ({}, REQUEST_ID, False),
        ({TEST_TAG: USER_AGENT}, "", False),
        *[({key: OTHER_USER_AGENT, TEST_TAG: USER_AGENT}, REQUEST_ID, False) for key in STANDARD_TAGS],
        *[({key: USER_AGENT, TEST_TAG: OTHER_USER_AGENT}, REQUEST_ID, True) for key in STANDARD_TAGS],
        ({"http.useragent": OTHER_USER_AGENT, "user_agent.original": USER_AGENT}, REQUEST_ID, True),
        ({"http.useragent": "", TEST_TAG: USER_AGENT}, REQUEST_ID, True),
        ({"http.useragent": None, TEST_TAG: USER_AGENT}, REQUEST_ID, True),
        ({TEST_TAG: 123}, REQUEST_ID, False),
        *[({key: 123, TEST_TAG: USER_AGENT}, REQUEST_ID, False) for key in STANDARD_TAGS],
        ([], REQUEST_ID, False),
        (None, REQUEST_ID, False),
    ],
)
@pytest.mark.parametrize("trace_id_key", ["traceId", "trace_id"])
def test_otlp_request_correlation(
    attributes: dict[str, Any] | list[dict[str, Any]] | None,
    request_id: str,
    *,
    matches: bool,
    trace_id_key: str,
) -> None:
    span = {"attributes": attributes, "kind": SpanKind.SERVER.value, "spanId": "root", trace_id_key: "trace"}
    payload = _payload([span])
    request = Mock(spec=HttpResponse)
    request.get_rid.return_value = request_id
    interface = OpenTelemetryInterfaceValidator()
    record = (payload["request"], payload["request"]["content"], span)

    with patch.object(interface, "get_data", return_value=[payload]) as get_data:
        assert list(interface.get_otel_trace_id(request)) == (["trace"] if matches else [])
        assert list(interface.get_otel_spans(request)) == ([record] if matches else [])
        get_data.assert_called_with(path_filters=["/v1/traces"])

    if matches:
        assert _server_span_by_request_id([record], request_id) == record
    else:
        with pytest.raises(AssertionError, match="found 0"):
            _server_span_by_request_id([record], request_id)


@features.not_reported
@scenarios.test_the_test
def test_otlp_correlates_descendants_exported_before_parent() -> None:
    root = {"spanId": "root", "attributes": {TEST_TAG: USER_AGENT}, "kind": SpanKind.SERVER.value}
    child = {"spanId": "child", "parentSpanId": "root", "kind": SpanKind.CLIENT.value, "attributes": []}
    grandchild = {"spanId": "grandchild", "parentSpanId": "child", "kind": SpanKind.SERVER.value}
    unrelated = {"spanId": "unrelated", "attributes": {TEST_TAG: OTHER_USER_AGENT}, "kind": SpanKind.SERVER.value}
    payloads = [_payload([grandchild, unrelated]), _payload([child]), _payload([root])]
    request = Mock(spec=HttpResponse)
    request.get_rid.return_value = REQUEST_ID
    interface = OpenTelemetryInterfaceValidator()

    with patch.object(interface, "get_data", return_value=payloads):
        records = list(interface.get_otel_spans(request))

    assert [record[2] for record in records] == [grandchild, child, root]
    assert _server_span_by_request_id(records, REQUEST_ID)[2] == root


@features.not_reported
@scenarios.test_the_test
def test_otlp_requires_exactly_one_matching_server_span() -> None:
    server = {"attributes": {TEST_TAG: USER_AGENT}, "kind": SpanKind.SERVER.value}
    client = {"attributes": {TEST_TAG: USER_AGENT}, "kind": SpanKind.CLIENT.value}
    server_record: OtelSpanRecord = ({}, {}, server)
    client_record: OtelSpanRecord = ({}, {}, client)
    assert _server_span_by_request_id([client_record, server_record], REQUEST_ID) == server_record
    with pytest.raises(AssertionError, match="found 0"):
        _server_span_by_request_id([client_record], REQUEST_ID)
    with pytest.raises(AssertionError, match="found 2"):
        _server_span_by_request_id([server_record, server_record], REQUEST_ID)


def _mocked_backend_payload(
    resource_spans: list[dict[str, Any]],
    *,
    api_key: str = "api-key-1",
    host: str = "otlp.mocked-backend.invalid",
    status_code: int = 202,
    response_content: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "log_filename": "00001__v1_traces.json",
        "path": "/v1/traces",
        "host": host,
        "request": {
            "headers": [("dd-api-key", api_key)],
            "content": {"resourceSpans": resource_spans},
        },
        "response": {"status_code": status_code, "content": response_content or {}},
    }


def _mocked_backend_interface(tmp_path: Path, payloads: list[dict[str, Any]]) -> _MockedBackendInterfaceValidator:
    interface = _MockedBackendInterfaceValidator()
    interface.configure(str(tmp_path), replay=True)
    log_dir = Path(interface.log_folder)
    log_dir.mkdir(parents=True, exist_ok=True)
    for index, payload in enumerate(payloads):
        filename = payload.get("log_filename", f"{index:05d}__v1_traces.json")
        (log_dir / filename).write_text(json.dumps(payload), encoding="utf-8")
    interface.load_data_from_logs()
    return interface


@features.not_reported
@scenarios.test_the_test
def test_mocked_backend_get_otel_spans_filters_by_request_api_key_and_preserves_resource(tmp_path: Path) -> None:
    root = {"spanId": "root", "traceId": "t1", "attributes": {TEST_TAG: USER_AGENT}}
    child = {"spanId": "child", "parentSpanId": "root", "traceId": "t1", "attributes": {}}
    unrelated = {"spanId": "other", "traceId": "t2", "attributes": {TEST_TAG: OTHER_USER_AGENT}}
    rs_child = {"resource": {"attributes": {"host.name": "host-a"}}, "scopeSpans": [{"spans": [child]}]}
    rs_root = {"resource": {"attributes": {"host.name": "host-b"}}, "scopeSpans": [{"spans": [root, unrelated]}]}
    other_key_payload = _mocked_backend_payload(
        [{"resource": {"attributes": {"host.name": "host-c"}}, "scopeSpans": [{"spans": [root]}]}],
        api_key="other-key",
    )
    other_key_payload["log_filename"] = "00000__v1_traces.json"
    payload = _mocked_backend_payload([rs_child, rs_root], api_key="weblog-key")
    payload["log_filename"] = "00001__v1_traces.json"

    request = Mock(spec=HttpResponse)
    request.get_rid.return_value = REQUEST_ID
    interface = _mocked_backend_interface(tmp_path, [other_key_payload, payload])

    matched = list(interface.get_otel_spans(request, with_api_key="weblog-key"))
    assert [(rs["resource"]["attributes"]["host.name"], sp["spanId"]) for _, rs, sp in matched] == [
        ("host-a", "child"),
        ("host-b", "root"),
    ]
    assert all(data["log_filename"] == "00001__v1_traces.json" for data, _, _ in matched)

    all_for_key = list(interface.get_otel_spans(with_api_key="weblog-key"))
    assert [sp["spanId"] for _, _, sp in all_for_key] == ["child", "root", "other"]


@features.not_reported
@scenarios.test_the_test
@pytest.mark.parametrize(
    ("host", "status_code", "response_content", "expected"),
    [
        ("otlp.mocked-backend.invalid", 202, {}, ["trace-1"]),
        ("otlp.mocked-backend.invalid", 200, {}, ["trace-1"]),
        ("otlp.mocked-backend.invalid", 202, {"partialSuccess": {"rejectedSpans": "1"}}, []),
        ("otlp.mocked-backend.invalid", 500, {}, []),
        ("other-host", 202, {}, []),
    ],
)
def test_mocked_backend_get_otel_trace_id_acceptance(
    tmp_path: Path,
    host: str,
    status_code: int,
    response_content: dict[str, Any],
    expected: list[str],
) -> None:
    span = {"spanId": "root", "traceId": "trace-1", "attributes": {TEST_TAG: USER_AGENT}}
    payload = _mocked_backend_payload(
        [{"scopeSpans": [{"spans": [span]}]}],
        api_key="weblog-key",
        host=host,
        status_code=status_code,
        response_content=response_content,
    )
    request = Mock(spec=HttpResponse)
    request.get_rid.return_value = REQUEST_ID
    interface = _mocked_backend_interface(tmp_path, [payload])

    assert (
        list(interface.get_otel_trace_id(request, accepted_by="otlp.mocked-backend.invalid", with_api_key="weblog-key"))
        == expected
    )
    assert (
        list(interface.get_otel_trace_id(request, accepted_by="otlp.mocked-backend.invalid", with_api_key="wrong-key"))
        == []
    )
    otel_interface = OpenTelemetryInterfaceValidator()
    with patch.object(otel_interface, "get_data", return_value=[payload]):
        assert list(otel_interface.get_otel_trace_id(request, accepted_by="otlp.mocked-backend.invalid")) == expected


@features.not_reported
@scenarios.test_the_test
def test_mocked_backend_get_otel_spans_raises_on_deserialization_failure(tmp_path: Path) -> None:
    bad_payload = {
        "log_filename": "00001__v1_traces.json",
        "path": "/v1/traces",
        "host": "otlp.mocked-backend.invalid",
        "request": {"headers": [("dd-api-key", "weblog-key")], "traceback": "boom"},
        "response": {"status_code": 202},
    }
    interface = _mocked_backend_interface(tmp_path, [bad_payload])

    with pytest.raises(ValueError, match="could not be deserialized"):
        list(interface.get_otel_spans(with_api_key="weblog-key"))


@features.not_reported
@scenarios.test_the_test
@pytest.mark.parametrize(
    ("span", "expected"),
    [
        ({"kind": SpanKind.CLIENT.value, "attributes": {"http.request.method": "GET"}}, True),
        ({"kind": SpanKind.CLIENT.value, "attributes": {"http.method": "POST"}}, True),
        ({"kind": SpanKind.CLIENT.value, "attributes": {"url.full": "https://example.com/path"}}, True),
        ({"kind": SpanKind.CLIENT.value, "attributes": {"http.url": "http://weblog:7777/"}}, True),
        ({"kind": SpanKind.CLIENT.value, "attributes": {"http.response.status_code": 200}}, True),
        ({"kind": SpanKind.CLIENT.value, "attributes": {"http.status_code": 0}}, True),
        ({"kind": SpanKind.CLIENT.value, "attributes": {"http.host": "example.com"}}, True),
        ({"kind": SpanKind.CLIENT.value, "attributes": {"span.type": "http"}}, True),
        ({"kind": "SPAN_KIND_CLIENT", "attributes": {"http.request.method": "GET"}}, True),
        ({"kind": "3", "attributes": {"url.full": "http://example.com/"}}, True),
        ({"kind": SpanKind.SERVER.value, "attributes": {"http.request.method": "GET"}}, False),
        ({"kind": SpanKind.INTERNAL.value, "attributes": {"http.request.method": "GET"}}, False),
        ({"kind": SpanKind.CLIENT.value, "attributes": {"db.system": "postgresql", "server.address": "db"}}, False),
        ({"kind": SpanKind.CLIENT.value, "type": "http.client.request", "attributes": {}}, False),
        ({"kind": SpanKind.CLIENT.value, "attributes": {"http.url": ""}}, False),
        ({"kind": SpanKind.CLIENT.value, "attributes": []}, False),
        ({"kind": SpanKind.CLIENT.value, "attributes": None}, False),
        ({"kind": True, "attributes": {"http.request.method": "GET"}}, False),
    ],
)
def test_is_otel_http_client_span(span: dict[str, Any], *, expected: bool) -> None:
    assert is_otel_http_client_span(span) is expected

"""request() and response() of the proxy, on mitmproxy test flows: each port forwards to, and records into, what the
route table says.
"""

from collections.abc import Iterator
import json
from pathlib import Path

from mitmproxy import http
from mitmproxy.http import HTTPFlow
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsPartialSuccess,
    ExportMetricsServiceRequest,
    ExportMetricsServiceResponse,
)
from opentelemetry.proto.metrics.v1.metrics_pb2 import Metric, ResourceMetrics, ScopeMetrics
from mitmproxy.test import tflow, tutils

from utils import pytest, scenarios
from utils.proxy import core
from utils.proxy.mocked_response import MockedTracerResponse
from utils.proxy.ports import ProxyPorts
from utils.proxy.routes import build_routes
from utils.proxy.utils import logger as proxy_logger


@pytest.fixture
def addon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[core._RequestLogger]:
    monkeypatch.setenv("SYSTEM_TESTS_LOG_FOLDER", str(tmp_path))
    monkeypatch.setenv("DD_SITE", "mocked-backend.invalid")
    # read in the proxy container only
    monkeypatch.setattr(MockedTracerResponse, "many_from_file", classmethod(lambda _: []))
    for route in build_routes({}).values():
        (tmp_path / "interfaces" / route.interface).mkdir(parents=True, exist_ok=True)

    handlers = list(proxy_logger.handlers)
    level = proxy_logger.level
    addon = core._RequestLogger()  # noqa: SLF001

    yield addon

    addon.done()
    proxy_logger.handlers[:] = handlers
    proxy_logger.setLevel(level)


def _flow(port: int, path: str) -> HTTPFlow:
    flow = tflow.tflow(req=tutils.treq(host="proxy", port=port, path=path.encode()), resp=False)
    # the address and port the client connected to, on the proxy
    flow.client_conn.sockname = ("172.18.0.2", port)
    return flow


def _record(addon: core._RequestLogger, flow: HTTPFlow, response: http.Response | None = None) -> dict:
    flow.response = response or tutils.tresp(content=b"{}", headers=((b"Content-Type", b"application/json"),))
    addon.response(flow)
    addon.done()  # flushes the writer
    (log_file,) = Path(addon.log_folder).glob(f"interfaces/*/*{flow.request.path.replace('/', '_')}.json")
    return {"interface": log_file.parent.name, **json.loads(log_file.read_text())}


EXPECTED = [
    (ProxyPorts.weblog, "/v0.4/traces", "http://agent:8127", "library"),
    (ProxyPorts.python_buddy, "/v0.4/traces", "http://agent:8127", "python_buddy"),
    (ProxyPorts.golang_buddy, "/v0.4/traces", "http://agent:8127", "golang_buddy"),
    (ProxyPorts.otlp_agent, "/v1/traces", "http://agent:4318", "open_telemetry"),
    (ProxyPorts.otlp_collector, "/v1/metrics", "http://system-tests-collector:4318", "open_telemetry"),
    (ProxyPorts.otlp_intake, "/v1/logs", "https://otlp.mocked-backend.invalid:443", "open_telemetry"),
]


@scenarios.test_the_test
@pytest.mark.parametrize(("port", "path", "upstream", "interface"), EXPECTED)
def test_each_port_forwards_to_its_destination(
    addon: core._RequestLogger,
    port: int,
    path: str,
    upstream: str,
    interface: str,
):
    flow = _flow(port, path)

    addon.request(flow)

    assert flow.response is None, "forwarded, not answered by the proxy"
    assert f"{flow.request.scheme}://{flow.request.host}:{flow.request.port}" == upstream
    assert flow.request.path == path

    data = _record(addon, flow)
    assert data["interface"] == interface
    assert data["host"] == flow.request.host
    assert data["path"] == path


@scenarios.test_the_test
def test_otlp_protobuf_is_decoded_because_of_the_route(addon: core._RequestLogger):
    # as in production, the exporter sends no header telling it's OTLP: the otlp_agent route records it into
    # open_telemetry, which decodes OTLP
    metrics = ExportMetricsServiceRequest(
        resource_metrics=[ResourceMetrics(scope_metrics=[ScopeMetrics(metrics=[Metric(name="requests")])])]
    )
    protobuf = ((b"Content-Type", b"application/x-protobuf"),)
    flow = _flow(ProxyPorts.otlp_agent, "/v1/metrics")
    flow.request.headers["Content-Type"] = "application/x-protobuf"
    flow.request.content = metrics.SerializeToString()
    addon.request(flow)

    partial = ExportMetricsServiceResponse(partial_success=ExportMetricsPartialSuccess(rejected_data_points=1))
    data = _record(addon, flow, tutils.tresp(content=partial.SerializeToString(), headers=protobuf))

    assert data["interface"] == "open_telemetry"
    assert data["request"]["content"] == {"resourceMetrics": [{"scopeMetrics": [{"metrics": [{"name": "requests"}]}]}]}
    assert data["response"]["content"] == {"partialSuccess": {"rejectedDataPoints": "1"}}


@scenarios.test_the_test
def test_otel_collector_output_is_answered_by_the_proxy(addon: core._RequestLogger):
    flow = _flow(ProxyPorts.otel_collector, "/api/v0.2/traces")

    addon.request(flow)

    assert flow.response is not None
    assert flow.response.status_code == 200
    assert flow.request.host == "proxy", "not forwarded"
    assert _record(addon, flow)["interface"] == "otel_collector"


@scenarios.test_the_test
def test_routing_headers_are_ignored(addon: core._RequestLogger):
    # the destination is told by the port only: a leftover dd-otlp-path header changes nothing
    flow = _flow(ProxyPorts.otlp_agent, "/v1/traces")
    flow.request.headers["dd-otlp-path"] = "collector"

    addon.request(flow)

    assert flow.request.host == "agent"


@scenarios.test_the_test
def test_an_unknown_port_is_an_error(addon: core._RequestLogger):
    with pytest.raises(ValueError, match="Unknown port provenance"):
        addon.request(_flow(12345, "/v1/traces"))

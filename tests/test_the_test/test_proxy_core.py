import json
from pathlib import Path

from mitmproxy.test import tflow, tutils

from utils import pytest, scenarios
from utils._context.containers import ProxyContainer
from utils.mocked_backend import MockedBackendServer
from utils.proxy import core
from utils.proxy.mocked_response import MockedTracerResponse
from utils.proxy.ports import ProxyPorts
from utils.proxy.utils import logger as proxy_logger

LAMBDA = {"PROXY_TRACING_AGENT_TARGET_HOST": "lambda", "PROXY_TRACING_AGENT_TARGET_PORT": "8888"}


@scenarios.test_the_test
@pytest.mark.parametrize(
    ("port", "env", "upstream", "interface"),
    [
        (ProxyPorts.weblog, {}, "http://agent:8127", "library"),
        (ProxyPorts.weblog, LAMBDA, "http://lambda:8888", "library"),
        (ProxyPorts.golang_buddy, {}, "http://agent:8127", "golang_buddy"),
        (ProxyPorts.otlp_agent, {}, "http://agent:4318", "open_telemetry"),
        (ProxyPorts.otlp_collector, {}, "http://system-tests-collector:4318", "open_telemetry"),
        (ProxyPorts.otlp_intake, {}, "https://otlp.mocked-backend.invalid:443", "open_telemetry"),
    ],
)
def test_each_port_forwards_to_its_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, port: int, env: dict[str, str], upstream: str, interface: str
):
    proxy = ProxyContainer(rc_api_enabled=False, meta_structs_disabled=False, span_events=True, enable_ipv6=False)
    monkeypatch.setenv("DD_SITE", proxy.environment["DD_SITE"])
    monkeypatch.setenv("SYSTEM_TESTS_LOG_FOLDER", str(tmp_path))
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(MockedTracerResponse, "many_from_file", classmethod(lambda _: []))  # reads /app/logs
    monkeypatch.setattr(proxy_logger, "handlers", [])  # the addon adds its own
    monkeypatch.setattr(proxy_logger, "level", proxy_logger.level)
    (tmp_path / "interfaces" / interface).mkdir(parents=True)
    addon = core._RequestLogger()  # noqa: SLF001
    flow = tflow.tflow(req=tutils.treq(host="proxy", port=port, path=b"/v1/traces"))
    flow.client_conn.sockname = ("172.18.0.2", port)  # the proxy port the client connected to

    addon.request(flow)
    flow.response = tutils.tresp(content=b"{}", headers=((b"Content-Type", b"application/json"),))
    addon.response(flow)
    addon.done()  # flushes the writer

    assert f"{flow.request.scheme}://{flow.request.host}:{flow.request.port}" == upstream
    (log_file,) = (tmp_path / "interfaces" / interface).glob("*.json")
    assert json.loads(log_file.read_text())["host"] == flow.request.host
    if port == ProxyPorts.otlp_intake:  # served by the mocked backend, and covered by its certificate
        assert flow.request.host in MockedBackendServer.tls_hostnames

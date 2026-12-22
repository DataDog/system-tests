import asyncio
import json
import socket
import tempfile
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


@scenarios.test_the_test
def test_uds_apm_receiver_forwards_stream_including_half_close() -> None:
    async def _run() -> None:
        received_requests: list[bytes] = []

        async def _echo_http(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            data = await asyncio.wait_for(reader.read(), timeout=5)
            received_requests.append(data)
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        # Keep the AF_UNIX path short (<108 bytes) even when TMPDIR is long (e.g. under Nix).
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="st-uds-") as tmp_dir:
            tcp_server = await asyncio.start_server(_echo_http, host="127.0.0.1", port=0)
            tcp_port = tcp_server.sockets[0].getsockname()[1]
            socket_path = Path(tmp_dir) / "apm.socket"
            uds_server: asyncio.Server | None = None
            try:
                uds_server = await core._start_uds_apm_receiver(  # noqa: SLF001
                    socket_path=str(socket_path),
                    target_host="127.0.0.1",
                    target_port=tcp_port,
                )
                reader, writer = await asyncio.open_unix_connection(str(socket_path))
                payload = b"GET /info HTTP/1.1\r\nHost: localhost\r\n\r\n"
                writer.write(payload)
                await writer.drain()
                writer.write_eof()

                response = await asyncio.wait_for(reader.read(), timeout=5)
                writer.close()
                await writer.wait_closed()

                assert received_requests == [payload]
                assert response.endswith(b"\r\n\r\nok")
            finally:
                if uds_server is not None:
                    uds_server.close()
                    await uds_server.wait_closed()
                tcp_server.close()
                await tcp_server.wait_closed()

    asyncio.run(_run())


@scenarios.test_the_test
def test_uds_dogstatsd_forwarder_forwards_datagrams() -> None:
    async def _run() -> None:
        received: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()

        class _Receiver(asyncio.DatagramProtocol):
            def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:  # noqa: ARG002
                if not received.done():
                    received.set_result(data)

        loop = asyncio.get_running_loop()
        # Keep the AF_UNIX path short (<108 bytes) even when TMPDIR is long (e.g. under Nix).
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="st-uds-") as tmp_dir:
            udp_transport, _ = await loop.create_datagram_endpoint(_Receiver, local_addr=("127.0.0.1", 0))
            udp_port = udp_transport.get_extra_info("sockname")[1]
            socket_path = Path(tmp_dir) / "dsd.socket"
            unix_transport: asyncio.DatagramTransport | None = None
            target_transport: asyncio.DatagramTransport | None = None
            try:
                unix_transport, target_transport = await core._start_unix_datagram_forwarder(  # noqa: SLF001
                    socket_path=str(socket_path),
                    udp_bind_host="127.0.0.1",
                    target_host="127.0.0.1",
                    target_port=udp_port,
                )
                with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
                    client.sendto(b"runtime.test:1|g", str(socket_path))

                assert await asyncio.wait_for(received, timeout=5) == b"runtime.test:1|g"
            finally:
                if unix_transport is not None:
                    unix_transport.close()
                if target_transport is not None:
                    target_transport.close()
                udp_transport.close()

    asyncio.run(_run())

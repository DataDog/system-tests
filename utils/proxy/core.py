# keep this import in first
from . import scrubber  # noqa: F401

import asyncio
from collections import defaultdict
import contextlib
import io
import json
import logging
import os
import signal
import socket
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from datetime import datetime, UTC

import zstandard

from mitmproxy import master, options, http
from mitmproxy.flow import Error as FlowError
from mitmproxy.http import HTTPFlow, Request

from ._flow_writer import FlowWriter
from .config import DEFAULT_APM_RECEIVER_SOCKET, DEFAULT_DOGSTATSD_RECEIVER_SOCKET
from .ports import ProxyPorts
from .routes import build_routes
from .mocked_response import MOCKED_TRACER_RESPONSES_PATH, MockedTracerResponse
from .utils import logger

if TYPE_CHECKING:
    from ._deserializer import Interface

# prevent permission issues on file created by the proxy when the host is linux
os.umask(0)


SIMPLE_TYPES = (bool, int, float, type(None))

messages_counts: dict[str, int] = defaultdict(int)


class _UDPForwarder(asyncio.DatagramProtocol):
    def __init__(self, target_host: str, target_port: int) -> None:
        self.target_host = target_host
        self.target_port = target_port
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = cast("asyncio.DatagramTransport", transport)

    def error_received(self, exc: Exception) -> None:
        logger.error(f"DogStatsD UDP forwarder error: {exc}")

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if self.transport is None:
            logger.error("DogStatsD UDP forwarder: datagram received but transport is None")
            return

        logger.info(
            f"Forward UDP datagram ({len(data)}B) from {addr[0]}:{addr[1]} to {self.target_host}:{self.target_port}"
        )
        self.transport.sendto(data, (self.target_host, self.target_port))


class _UnixDatagramForwarder(asyncio.DatagramProtocol):
    def __init__(
        self,
        target_transport: asyncio.DatagramTransport,
        target_host: str,
        target_port: int,
    ) -> None:
        self.target_transport = target_transport
        self.target_host = target_host
        self.target_port = target_port

    def error_received(self, exc: Exception) -> None:
        logger.error(f"DogStatsD UDS forwarder error: {exc}")

    def datagram_received(self, data: bytes, addr: Any) -> None:  # noqa: ARG002, ANN401
        logger.info(f"Forward DogStatsD UDS datagram ({len(data)}B) to {self.target_host}:{self.target_port}")
        self.target_transport.sendto(data, (self.target_host, self.target_port))


async def _start_udp_forwarder(
    *, listen_host: str, listen_port: int, target_host: str, target_port: int
) -> asyncio.DatagramTransport:
    loop = asyncio.get_running_loop()
    server_transport, _ = await loop.create_datagram_endpoint(
        lambda: _UDPForwarder(target_host, target_port),
        local_addr=(listen_host, listen_port),
    )
    return cast("asyncio.DatagramTransport", server_transport)


def get_decoded_content(message: http.Message) -> bytes | None:
    """Return the uncompressed body of an HTTP request/response.

    mitmproxy's ``message.content`` relies on ``zstandard.ZstdDecompressor.decompress()``
    which only decodes the *first* frame of a multi-frame zstd stream. The datadog-agent
    metrics intake (``/api/intake/metrics/v3/series``) streams its protobuf payload as
    several concatenated zstd frames, so ``message.content`` silently returns a truncated
    body (e.g. 3 bytes). We decode the raw body ourselves with a frame-aware reader.

    For any other (or absent) content-encoding we fall back to mitmproxy's own decoding.
    """
    content_encoding = message.headers.get("content-encoding", "").lower()
    if content_encoding != "zstd":
        # mitmproxy handles gzip/deflate/br/identity correctly; keep existing behavior.
        return message.content

    raw = message.raw_content
    if not raw:
        return raw

    try:
        # stream_reader().read() consumes every concatenated frame, unlike decompress().
        return zstandard.ZstdDecompressor().stream_reader(io.BytesIO(raw)).read()
    except zstandard.ZstdError:
        # Not valid (multi-frame) zstd; let mitmproxy try (and possibly degrade gracefully).
        return message.content


def _prepare_unix_socket_path(socket_path: str) -> Path:
    socket_file = Path(socket_path)
    socket_file.parent.mkdir(mode=0o777, parents=True, exist_ok=True)
    socket_file.parent.chmod(0o777)

    if socket_file.exists() or socket_file.is_symlink():
        if socket_file.is_dir() and not socket_file.is_symlink():
            raise RuntimeError(f"Unix socket path is a directory: {socket_file}")
        socket_file.unlink()

    return socket_file


async def _start_unix_datagram_forwarder(
    *,
    socket_path: str,
    udp_bind_host: str,
    target_host: str,
    target_port: int,
) -> tuple[asyncio.DatagramTransport, asyncio.DatagramTransport]:
    socket_file = _prepare_unix_socket_path(socket_path)
    loop = asyncio.get_running_loop()
    target_transport, _ = await loop.create_datagram_endpoint(
        lambda: asyncio.DatagramProtocol(),
        local_addr=(udp_bind_host, 0),
    )
    unix_transport, _ = await loop.create_datagram_endpoint(
        lambda: _UnixDatagramForwarder(
            cast("asyncio.DatagramTransport", target_transport),
            target_host,
            target_port,
        ),
        family=socket.AF_UNIX,
        local_addr=str(socket_file),
    )
    socket_file.chmod(0o777)
    return cast("asyncio.DatagramTransport", unix_transport), cast("asyncio.DatagramTransport", target_transport)


async def _close_stream_writer(writer: asyncio.StreamWriter) -> None:
    writer.close()
    with contextlib.suppress(OSError):
        await writer.wait_closed()


async def _pipe_stream(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    *,
    direction: str,
) -> None:
    try:
        while data := await reader.read(64 * 1024):
            writer.write(data)
            await writer.drain()
        if writer.can_write_eof():
            with contextlib.suppress(OSError):
                writer.write_eof()
    except (BrokenPipeError, ConnectionResetError, OSError) as e:
        logger.debug(f"UDS APM forwarder {direction} closed: {e}")
        await _close_stream_writer(writer)


async def _uds_apm_receiver_handler(
    uds_reader: asyncio.StreamReader,
    uds_writer: asyncio.StreamWriter,
    *,
    target_host: str,
    target_port: int,
) -> None:
    try:
        tcp_reader, tcp_writer = await asyncio.open_connection(target_host, target_port)
    except OSError as e:
        logger.error(f"UDS APM forwarder failed to connect to {target_host}:{target_port}: {e}")
        await _close_stream_writer(uds_writer)
        return

    logger.info(f"UDS APM forwarder connected to {target_host}:{target_port}")
    try:
        await asyncio.gather(
            _pipe_stream(uds_reader, tcp_writer, direction="uds-to-tcp"),
            _pipe_stream(tcp_reader, uds_writer, direction="tcp-to-uds"),
        )
    finally:
        await _close_stream_writer(tcp_writer)
        await _close_stream_writer(uds_writer)


async def _start_uds_apm_receiver(*, socket_path: str, target_host: str, target_port: int) -> asyncio.Server:
    socket_file = _prepare_unix_socket_path(socket_path)
    server = await asyncio.start_unix_server(
        lambda reader, writer: _uds_apm_receiver_handler(
            reader,
            writer,
            target_host=target_host,
            target_port=target_port,
        ),
        path=str(socket_file),
    )
    socket_file.chmod(0o777)
    return server


class _RequestLogger:
    def __init__(self) -> None:
        handler = logging.StreamHandler()
        handler.setLevel(logging.DEBUG)
        formatter = logging.Formatter(fmt="%(asctime)s.%(msecs)03d %(levelname)-8s %(message)s", datefmt="%H:%M:%S")
        handler.setFormatter(formatter)
        logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)

        self.log_folder = os.environ["SYSTEM_TESTS_LOG_FOLDER"]

        self.routes = build_routes(os.environ)
        """Where each port forwards to, and the interface storing what it receives"""

        # Tracer mocked responses (modify agent responses)
        self.mocked_tracer_responses: list[MockedTracerResponse] = []
        """Tracer mocked responses controlled by setup methods"""

        self.internal_mocked_tracer_responses = MockedTracerResponse.many_from_file()
        """Tracer mocked responses valid for the entire session, controlled by scenarios"""

        self._writer = FlowWriter()
        """Persists flows off the event loop, so a slow disk does not stall the proxy (see _flow_writer.py)"""

    def done(self) -> None:
        """Shutdown hook called by mitmproxy: flush the flows still waiting to be written"""
        self._writer.close()

    @staticmethod
    def get_error_response(message: bytes) -> http.Response:
        logger.error(message)
        return http.Response.make(400, message)

    def _store_mocked_tracer_reponses(self, flow: HTTPFlow) -> None:
        try:
            source: list[dict] = json.loads(flow.request.content)
            result = self.mocked_tracer_responses = MockedTracerResponse.from_dicts(source)
        except Exception as e:
            logger.exception(f"Failed to build mocked tracer response from {flow.request.content}")
            flow.response = self.get_error_response(f"Invalid mocked tracer response definition: {e}".encode())
        else:
            logger.info(f"Store mocked tracer responses: {result}")
            flow.response = http.Response.make(200, b"Ok")

    def request(self, flow: HTTPFlow):
        # sockname is the local address (host, port) we received this connection on.
        proxy_port = flow.client_conn.sockname[1]

        logger.info(f"Flow {flow.id}: {flow.request.method} {flow.request.pretty_url} using proxy port {proxy_port}")
        logger.info(f"Flow {flow.id}: client connection id is: {flow.client_conn.id}")

        if proxy_port == ProxyPorts.proxy_commands:
            if flow.request.path == MOCKED_TRACER_RESPONSES_PATH and flow.request.method == "PUT":
                self._store_mocked_tracer_reponses(flow)

            else:
                flow.response = http.Response.make(404, b"Not found")

            return

        route = self.routes.get(proxy_port)
        if route is None:
            raise ValueError(f"Unknown port provenance for {flow.request}: {proxy_port}")

        flow.request.host = route.upstream.host
        flow.request.port = route.upstream.port
        flow.request.scheme = route.upstream.scheme
        logger.info(f"Flow {flow.id}: reverse proxy to {flow.request.pretty_url}")

    @staticmethod
    def request_is_from_tracer(request: Request) -> bool:
        return request.host == "agent"

    def response(self, flow: HTTPFlow):
        # sockname is the local address (host, port) we received this connection on.
        proxy_port = flow.client_conn.sockname[1]

        if proxy_port == ProxyPorts.proxy_commands:
            return

        logger.info(f"Flow {flow.id}: response status code is {flow.response.status_code}")

        self._modify_response(flow)

        route = self.routes.get(proxy_port)
        if route is None:
            raise ValueError(f"Unknown port provenance for {flow.request}: {proxy_port}")
        interface: Interface = route.interface

        # extract url info
        if "?" in flow.request.path:
            path, query = flow.request.path.split("?", 1)
        else:
            path, query = flow.request.path, ""

        # get destination
        message_count = messages_counts[interface]
        messages_counts[interface] += 1
        log_foldename = f"{self.log_folder}/interfaces/{interface}"
        export_content_files_to = f"{log_foldename}/files"
        log_filename = f"{log_foldename}/{message_count:05d}_{path.replace('/', '_')}.json"

        # Use a frame-aware decoder (see get_decoded_content) so multi-frame zstd bodies,
        # like the agent's /api/intake/metrics/v3/series payload, are not truncated.
        request_content = get_decoded_content(flow.request)
        response_content = get_decoded_content(flow.response)

        data = {
            "log_filename": log_filename,
            "path": path,
            "query": query,
            "host": flow.request.host,
            "port": flow.request.port,
            "method": flow.request.method,
            "request": {
                "timestamp_start": datetime.fromtimestamp(flow.request.timestamp_start, tz=UTC).isoformat(),
                "headers": list(flow.request.headers.items()),
                "length": len(request_content) if request_content else 0,
            },
            "response": {
                "status_code": flow.response.status_code,
                "headers": list(flow.response.headers.items()),
                "length": len(response_content) if response_content else 0,
            },
        }

        response_killed = bool(flow.error and flow.error.msg == FlowError.KILLED_MESSAGE)

        # Everything the file needs has been captured from the flow. Deserializing and writing (which may also
        # export multipart files) happen on the writer thread, so the client gets its response right away
        # even if the disk is slow.
        logger.info(f"Flow {flow.id}: Saving as {log_filename}")
        self._writer.submit(
            flow.id,
            data,
            interface,
            request_content,
            response_content,
            export_content_files_to,
            response_killed=response_killed,
        )

    def _modify_response(self, flow: HTTPFlow):
        if self.request_is_from_tracer(flow.request):
            # Apply tracer mocks (internal first, then runtime-controlled)
            for mocked_response in self.internal_mocked_tracer_responses + self.mocked_tracer_responses:
                if mocked_response.path == flow.request.path:
                    logger.info(f"Flow {flow.id}: applying tracer mock {mocked_response}")
                    mocked_response.execute(flow)


def start_proxy() -> None:
    # imported here: mitmproxy.addons needs passlib, which fails with the bcrypt of the test runner, which imports this
    # module in tests/test_the_test
    from mitmproxy.addons import errorcheck, default_addons  # noqa: PLC0415

    # the port is used to make the distinction between provenance
    modes = [
        f"regular@{ProxyPorts.proxy_commands}",  # RC payload API
        # every routed port: the port is used to make the distinction between provenance and destination
        *(f"regular@{port}" for port in build_routes(os.environ)),
    ]

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    listen_host = "::" if os.environ.get("SYSTEM_TESTS_IPV6") == "True" else "0.0.0.0"  # noqa: S104
    opts = options.Options(
        mode=modes,
        listen_host=listen_host,
        confdir="/app/utils/proxy/.mitmproxy",
        # Generate TLS certs from SNI (no upstream fetch needed), and don't verify upstream certs
        upstream_cert=False,
        ssl_insecure=True,
    )
    proxy = master.Master(opts, event_loop=loop)
    proxy.addons.add(*default_addons())
    proxy.addons.add(errorcheck.ErrorCheck())
    proxy.addons.add(_RequestLogger())

    async def _run() -> None:
        # The proxy runs as PID 1, which ignores SIGTERM without a handler: `docker stop` would end with a
        # SIGKILL, losing the flows still queued on the writer thread. Shut down gracefully instead, so that
        # the addons' done hook runs and flushes them.
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, proxy.shutdown)

        udp_transport = await _start_udp_forwarder(
            listen_host=listen_host,
            listen_port=ProxyPorts.dogstatsd_weblog,
            target_host="agent",
            target_port=ProxyPorts.dogstatsd_weblog,
        )
        logger.info(
            "DogStatsD UDP forwarder started on port "
            f"{ProxyPorts.dogstatsd_weblog} to agent:{ProxyPorts.dogstatsd_weblog}"
        )
        uds_server: asyncio.Server | None = None
        dogstatsd_uds_transport: asyncio.DatagramTransport | None = None
        dogstatsd_udp_transport: asyncio.DatagramTransport | None = None
        if os.environ.get("SYSTEM_TESTS_UDS") == "True":
            uds_target_host = "::1" if os.environ.get("SYSTEM_TESTS_IPV6") == "True" else "127.0.0.1"
            uds_server = await _start_uds_apm_receiver(
                socket_path=DEFAULT_APM_RECEIVER_SOCKET,
                target_host=uds_target_host,
                target_port=ProxyPorts.weblog,
            )
            logger.info(
                "UDS APM receiver listening on "
                f"{DEFAULT_APM_RECEIVER_SOCKET} and forwarding to {uds_target_host}:{ProxyPorts.weblog}"
            )
            dogstatsd_uds_transport, dogstatsd_udp_transport = await _start_unix_datagram_forwarder(
                socket_path=DEFAULT_DOGSTATSD_RECEIVER_SOCKET,
                udp_bind_host=listen_host,
                target_host="agent",
                target_port=ProxyPorts.dogstatsd_weblog,
            )
            logger.info(
                "DogStatsD UDS receiver listening on "
                f"{DEFAULT_DOGSTATSD_RECEIVER_SOCKET} and forwarding to agent:{ProxyPorts.dogstatsd_weblog}"
            )

        try:
            await proxy.run()
        finally:
            if uds_server is not None:
                uds_server.close()
                await uds_server.wait_closed()
            if dogstatsd_uds_transport is not None:
                dogstatsd_uds_transport.close()
            if dogstatsd_udp_transport is not None:
                dogstatsd_udp_transport.close()
            udp_transport.close()

    loop.run_until_complete(_run())


if __name__ == "__main__":
    start_proxy()

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import grpc
from google.protobuf.struct_pb2 import Value

from utils import features, pytest, scenarios
from utils._weblog import _Weblog


@scenarios.test_the_test
@features.not_reported
@pytest.mark.parametrize("streaming", [False, True])
def test_grpc_deadline_bounds_unresponsive_server(*, streaming: bool) -> None:
    """An unresponsive RPC must finish within its deadline in both client modes."""
    request_seen = Event()
    release = Event()

    def unary(request: Value, _context: grpc.ServicerContext) -> Value:
        request_seen.set()
        release.wait(5)
        return request

    def stream(request: Value, context: grpc.ServicerContext) -> Iterator[Value]:
        yield unary(request, context)

    with ThreadPoolExecutor(max_workers=1) as handlers, ThreadPoolExecutor(max_workers=1) as callers:
        server = grpc.server(handlers)
        server.add_generic_rpc_handlers(
            (
                grpc.method_handlers_generic_handler(
                    "weblog.Weblog",
                    {
                        "Unary": grpc.unary_unary_rpc_method_handler(
                            unary,
                            request_deserializer=Value.FromString,
                            response_serializer=Value.SerializeToString,
                        ),
                        "ServerStream": grpc.unary_stream_rpc_method_handler(
                            stream,
                            request_deserializer=Value.FromString,
                            response_serializer=Value.SerializeToString,
                        ),
                    },
                ),
            )
        )
        client = _Weblog()
        client.domain = "127.0.0.1"
        client.grpc_port = server.add_insecure_port("127.0.0.1:0")
        server.start()
        try:
            pending = callers.submit(client.grpc, "deadline", streaming=streaming, timeout=1.0)
            response = pending.result(timeout=3)
            assert request_seen.is_set(), "The request must reach the server before timing out"
            assert response.response is None
        finally:
            release.set()
            server.stop(0).wait(timeout=3)

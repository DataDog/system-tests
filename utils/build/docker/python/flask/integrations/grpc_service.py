from concurrent import futures
import json
import os
from typing import Any

from google.protobuf import struct_pb2
import grpc
import requests

_GRPC_SERVER: grpc.Server | None = None


def _handle_unary(request: struct_pb2.Value, context: grpc.ServicerContext) -> struct_pb2.Value:
    raw = request.string_value
    if raw and raw.startswith("{"):
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict) and payload.get("action") == "context_propagation":
            headers: dict[str, list[str]] = {}
            for key, value in context.invocation_metadata():
                if isinstance(value, bytes):
                    continue
                headers.setdefault(str(key).lower(), []).append(str(value))
            result: dict[str, Any] = {"headers": headers}
            downstream_url = payload.get("downstream_url")
            if downstream_url:
                resp = requests.get(downstream_url, timeout=10)
                result["downstream_headers"] = resp.json()
            return struct_pb2.Value(string_value=json.dumps(result))
    return struct_pb2.Value(string_value=f"hello {raw}")


def start_grpc_server(port: int = 7778) -> grpc.Server:
    global _GRPC_SERVER  # noqa: PLW0603
    if _GRPC_SERVER is not None:
        return _GRPC_SERVER

    if os.environ.get("UWSGI_ENABLED", "false") == "false":
        import grpc.experimental.gevent as grpc_gevent

        grpc_gevent.init_gevent()

    server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
    rpc_method_handlers = {
        "Unary": grpc.unary_unary_rpc_method_handler(
            _handle_unary,
            request_deserializer=struct_pb2.Value.FromString,
            response_serializer=struct_pb2.Value.SerializeToString,
        ),
    }
    generic_handler = grpc.method_handlers_generic_handler("weblog.Weblog", rpc_method_handlers)
    server.add_generic_rpc_handlers((generic_handler,))
    server.add_insecure_port(f"[::]:{port}")
    server.start()
    _GRPC_SERVER = server
    return server


def call_grpc(target: str = "localhost:7778", downstream_url: str | None = None) -> str:
    payload: dict[str, Any] = {"action": "context_propagation"}
    if downstream_url:
        payload["downstream_url"] = downstream_url

    with grpc.insecure_channel(target, options=(("grpc.enable_http_proxy", 0),)) as channel:
        unary = channel.unary_unary(
            "/weblog.Weblog/Unary",
            request_serializer=struct_pb2.Value.SerializeToString,
            response_deserializer=struct_pb2.Value.FromString,
        )
        response = unary(struct_pb2.Value(string_value=json.dumps(payload)), timeout=10)
        return response.string_value

"""Persists the flows seen by the proxy, without blocking its event loop.

mitmproxy runs every hook on a single event loop, and sends the response to the client only once the response
hook returns. When that hook wrote the flow file synchronously, a slow disk stalled the whole proxy: during a
~14s I/O stall on a CI runner no flow was served, the PHP sidecar's trace submission timed out, and the trace
was dropped (APPSEC-71652).

This module does not depend on mitmproxy, so it can be tested from the runner.
"""

from concurrent.futures import Future, ThreadPoolExecutor
import json
import os
from pathlib import Path
from typing import Any

from ._deserializer import deserialize, Interface
from .utils import logger


class ObjectDumpEncoder(json.JSONEncoder):
    def default(self, o: Any) -> Any:  # noqa: ANN401
        if isinstance(o, bytes):
            return str(o)
        return json.JSONEncoder.default(self, o)


TRACER_INTERFACES: tuple[Interface, ...] = (
    "library",
    "python_buddy",
    "nodejs_buddy",
    "java_buddy",
    "ruby_buddy",
    "golang_buddy",
)
"""The interfaces that receive what a tracer sends to the agent"""

TRACE_INTAKE_PATHS = (
    "/v0.2/traces",
    "/v0.3/traces",
    "/v0.4/traces",
    "/v0.5/traces",
    "/v0.7/traces",
    "/v1.0/traces",
    "/v0.1/spans",
    "/spans",
)
"""The trace intake endpoints of the agent"""

RAW_TRACES_FOLDER = "raw_traces"
"""Subfolder of an interface folder that holds the request bodies of its trace payloads"""


def raw_trace_path(log_filename: str) -> Path:
    """Where the request body of the trace payload logged in log_filename is saved.

    The body is in a subfolder, as the interface reads each file of its folder as JSON. It keeps the name of the log
    file, so that its headers are in the log file.
    """
    log_file = Path(log_filename)
    return log_file.parent / RAW_TRACES_FOLDER / f"{log_file.stem}.bin"


def _save_raw_trace(data: dict[str, Any], interface: Interface, request_content: bytes | None) -> None:
    """Save the request body of a trace payload that a tracer sends to the agent, as received.

    The body is the content after the proxy removes the Content-Encoding, and the log file holds the headers. Unlike
    the deserialized content of the log file, the body can be sent to an agent again.
    """
    if interface not in TRACER_INTERFACES or data["path"] not in TRACE_INTAKE_PATHS or not request_content:
        return

    path = raw_trace_path(data["log_filename"])
    path.parent.mkdir(mode=0o777, parents=True, exist_ok=True)
    with open(path, "wb", opener=lambda path, flags: os.open(path, flags, 0o777)) as f:
        f.write(request_content)


def persist_flow(
    data: dict[str, Any],
    interface: Interface,
    request_content: bytes | None,
    response_content: bytes | None,
    export_content_files_to: str,
    *,
    response_killed: bool,
) -> None:
    """Deserialize the request and response content into data, and write it to data["log_filename"]"""

    _save_raw_trace(data, interface, request_content)

    deserialize(
        data,
        key="request",
        content=request_content,
        interface=interface,
        export_content_files_to=export_content_files_to,
    )

    if response_killed:
        data["response"] = None
    else:
        deserialize(
            data,
            key="response",
            content=response_content,
            interface=interface,
            export_content_files_to=export_content_files_to,
        )

    with open(data["log_filename"], "w", encoding="utf-8", opener=lambda path, flags: os.open(path, flags, 0o777)) as f:
        json.dump(data, f, indent=2, cls=ObjectDumpEncoder)


class FlowWriter:
    """Runs persist_flow on a background thread.

    A single worker keeps the files written in the order their numbers were assigned.
    """

    def __init__(self) -> None:
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="proxy-writer")

    def submit(
        self,
        flow_id: str,
        data: dict[str, Any],
        interface: Interface,
        request_content: bytes | None,
        response_content: bytes | None,
        export_content_files_to: str,
        *,
        response_killed: bool,
    ) -> Future[None]:
        """Queue the flow and return immediately. data must not be modified by the caller afterwards"""
        return self._executor.submit(
            self._persist_flow,
            flow_id,
            data,
            interface,
            request_content,
            response_content,
            export_content_files_to,
            response_killed=response_killed,
        )

    def close(self) -> None:
        """Wait for all queued flows to be written"""
        self._executor.shutdown(wait=True)

    @staticmethod
    def _persist_flow(
        flow_id: str,
        data: dict[str, Any],
        interface: Interface,
        request_content: bytes | None,
        response_content: bytes | None,
        export_content_files_to: str,
        *,
        response_killed: bool,
    ) -> None:
        # the executor would silently keep the exception in a future nobody reads: log it instead
        try:
            persist_flow(
                data,
                interface,
                request_content,
                response_content,
                export_content_files_to,
                response_killed=response_killed,
            )
        except Exception:
            logger.exception(f"Flow {flow_id}: failed to save {data.get('log_filename')}")

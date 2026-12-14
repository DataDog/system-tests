# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2021 Datadog, Inc.

"""Mocked backend (v2) interface: what the mocked backend (utils/mocked_backend) receives, standing in for the real
Datadog backend. The mocked backend runs in its own container, or, for scenarios that can't use it (e.g. the VM
scenarios), in the pytest process (see start_mocked_backend).
"""

from collections.abc import Callable, Generator, Iterable, Iterator
import copy
import json
from pathlib import Path
import threading
from typing import Any

from utils._logger import logger
from utils._weblog import HttpResponse
from utils.dd_types import DataDogAgentSpan, DataDogAgentTrace, DataDogOtlpSpan
from utils.interfaces._core import ProxyBasedInterfaceValidator, _RidStore
from utils.interfaces._misc_validators import HeadersPresenceValidator
from utils.interfaces._open_telemetry import iter_otel_spans, iter_otel_trace_ids
from utils.mocked_backend import MockedBackendServer

# The security agent ships its CWS (Cloud Workload Security) events to runtime-security-http-intake.logs.<DD_SITE>,
# which the mocked backend records under this path, as a batch (JSON array) of objects shaped like:
#
#     {"message": "<the event JSON, escaped as a string>", "ddsource": ..., "ddtags": ...,
#      "service": ..., "hostname": ..., "timestamp": ..., "status": ...}
#
# The CWS methods below unwrap that "message" envelope to get back the original event body.
CWS_EVENTS_PATH = "/api/v2/secruntime"


class _MockedBackendInterfaceValidator(ProxyBasedInterfaceValidator):
    def __init__(self):
        super().__init__("mocked_backend")
        self._mock_server: MockedBackendServer | None = None
        self.ready = threading.Event()
        self._rid_store: _RidStore[DataDogAgentTrace, DataDogAgentSpan] = _RidStore(self._lock, self.get_traces)

    def _append_data(self, data: dict):
        super()._append_data(data)
        self._rid_store.reset()

    def ingest_file(self, src_path: str):
        self.ready.set()
        return super().ingest_file(src_path)

    def ingest_all_files(self) -> None:
        """Ingest every recorded file not seen yet by the watchdog. To call once the mocked backend is stopped.

        The watchdog polls the log folder about once per second, so the last requests (e.g. what the agent flushes
        when it stops) may be on disk but not ingested yet. Instead of waiting an arbitrary time, as other
        proxy-based interfaces do, read them now: once the mocked backend is stopped, nothing else can arrive.
        """
        for file in sorted(Path(self.log_folder).glob("*.json")):
            # same path as given by the watchdog, so files are not ingested twice
            self.ingest_file(str(file))

    def get_data(self, path_filters: Iterable[str] | str | None = None, *, with_api_key: str | None = None):
        """Same as other interfaces. with_api_key: only requests sent with this API key. Each sender (agent, library,
        serverless-init...) uses its own key, it tells where a request comes from.
        """
        for data in super().get_data(path_filters=path_filters):
            if with_api_key is None or self.get_api_key(data) == with_api_key:
                yield data

    def start_mocked_backend(self) -> None:
        """Run the mocked backend in this process, for scenarios that can't use MockedBackendContainer (e.g. the
        VM scenarios, where the agent reaches it through an SSH reverse tunnel)
        """
        if self._mock_server is None:
            self._mock_server = MockedBackendServer(self.log_folder, on_message=self._on_message)

    @property
    def mocked_backend_running(self) -> bool:
        return self._mock_server is not None

    @property
    def mocked_backend_port(self) -> int:
        assert self._mock_server is not None, "mocked backend is not running"
        return self._mock_server.port

    def stop_mocked_backend(self) -> None:
        if self._mock_server is not None:
            self._mock_server.close()
            self._mock_server = None

    def _on_message(self, data: dict) -> None:
        # The mock server runs in this same process: data is appended as it is received, without the watchdog
        with self._lock:
            need_sort = bool(self._data_list) and data["log_filename"] < self._data_list[-1]["log_filename"]
            self._append_data(data)
            if need_sort:
                self._data_list.sort(key=lambda item: item["log_filename"])

        self._notify_waiter(data)

    @staticmethod
    def get_api_key(data: dict) -> str | None:
        """The API key a request was sent with"""
        for name, value in data["request"]["headers"]:
            if name.lower() == "dd-api-key":
                return value

        return None

    def get_traces(
        self, request: HttpResponse | None = None, *, with_api_key: str | None = None
    ) -> Generator[tuple[dict, DataDogAgentTrace]]:
        """Attempts to fetch the traces the agent submitted to the mocked backend.

        When a valid request is given, then we filter the spans to the ones sampled
        during that request's execution, and only return those.

        Yields (data, trace) tuples.
        """

        rid = request.get_rid() if request else None
        if rid is not None and with_api_key is None:
            logger.debug(f"Will try to find mocked_backend spans related to request {rid}")
            for data, trace in self._rid_store.get_traces(rid):
                logger.debug(f"Found a span in {trace.log_filename}")
                yield data, trace
            return

        if rid:
            logger.debug(f"Will try to find mocked_backend spans related to request {rid}")

        for data in self.get_data(path_filters="/api/v0.2/traces", with_api_key=with_api_key):
            logger.debug(f"Looking at mocked_backend data {data['log_filename']}")

            if "content" not in data["request"]:
                raise ValueError(
                    f"mocked_backend request in {data['log_filename']} could not be deserialized: "
                    f"{data['request'].get('traceback', data['request'].get('raw_content'))}"
                )

            builder: Callable[[dict, dict], DataDogAgentTrace]

            if "tracerPayloads" in data["request"]["content"]:
                builder = DataDogAgentTrace.from_agent_legacy
                content: list[dict] = data["request"]["content"]["tracerPayloads"]
            elif "idxTracerPayloads" in data["request"]["content"]:
                builder = DataDogAgentTrace.from_agent_v1
                content: list[dict] = data["request"]["content"]["idxTracerPayloads"]
            else:
                raise TypeError("I don't know how to build trace from this file")

            for payload in content:
                for chunk in payload.get("chunks", []):
                    trace = builder(data, chunk)
                    if rid is None:
                        yield data, trace
                    else:
                        for span in trace.spans:
                            if span.get_rid() == rid:
                                logger.debug(f"Found a span in {trace.log_filename}")
                                yield data, trace
                                break

    def get_spans(
        self, request: HttpResponse | None = None, *, with_api_key: str | None = None
    ) -> Generator[tuple[dict, DataDogAgentSpan], None, None]:
        """Attempts to fetch the spans the agent submitted to the mocked backend.

        When a valid request is given, then we filter the spans to the ones sampled
        during that request's execution, and only return those.

        Yields (data, span) tuples.
        """

        rid = request.get_rid() if request else None
        if rid is not None and with_api_key is None:
            logger.debug(f"Will try to find mocked_backend spans related to request {rid}")
            for data, _, span in self._rid_store.get_spans(rid):
                yield data, span
            return

        if rid:
            logger.debug(f"Will try to find mocked_backend spans related to request {rid}")

        for data, trace in self.get_traces(request=request, with_api_key=with_api_key):
            for span in trace.spans:
                if rid is None or span.get_rid() == rid:
                    yield data, span

    def get_spans_list(
        self, request: HttpResponse | None = None, *, with_api_key: str | None = None
    ) -> list[DataDogAgentSpan]:
        return [span for _, span in self.get_spans(request, with_api_key=with_api_key)]

    def _otlp_trace_data(self, *, with_api_key: str | None = None) -> Iterator[dict[str, Any]]:
        for data in self.get_data(path_filters="/v1/traces", with_api_key=with_api_key):
            if "content" not in data["request"]:
                raise ValueError(
                    f"mocked_backend request in {data['log_filename']} could not be deserialized: "
                    f"{data['request'].get('traceback', data['request'].get('raw_content'))}"
                )
            yield data

    def get_otel_trace_id(
        self,
        request: HttpResponse,
        *,
        accepted_by: str | None = None,
        with_api_key: str | None = None,
    ) -> Iterator[str | None]:
        """Yield matching OTLP trace IDs sent directly to the mocked backend `/v1/traces` intake."""
        yield from iter_otel_trace_ids(
            self._otlp_trace_data(with_api_key=with_api_key),
            request,
            accepted_by=accepted_by,
        )

    def get_otel_spans(
        self,
        request: HttpResponse | None = None,
        *,
        with_api_key: str | None = None,
    ) -> Iterator[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]:
        """Yield ``(data, resource_span, span)`` for OTLP spans sent to the mocked backend `/v1/traces` intake.

        When ``request`` is given, filter to spans correlated to that request and their descendants.
        """
        yield from iter_otel_spans(self._otlp_trace_data(with_api_key=with_api_key), request)

    def get_datadog_otel_spans(
        self,
        request: HttpResponse | None = None,
        *,
        with_api_key: str | None = None,
    ) -> Iterator[DataDogOtlpSpan]:
        """Yield typed ``DataDogOtlpSpan`` views for OTLP spans sent to the mocked backend `/v1/traces` intake."""
        for data, resource_span, span in self.get_otel_spans(request, with_api_key=with_api_key):
            yield DataDogOtlpSpan(data, resource_span, span)

    def get_appsec_data(
        self, request: HttpResponse, *, with_api_key: str | None = None
    ) -> Generator[tuple[dict[str, Any], DataDogAgentSpan, dict[str, Any]], Any, None]:
        for data, span in self.get_spans(request, with_api_key=with_api_key):
            for report in span.get_structured_payloads("appsec", "_dd.appsec.json"):
                yield data, span, report

    def get_profiling_data(self, *, with_api_key: str | None = None):
        yield from self.get_data(path_filters="/api/v2/profile", with_api_key=with_api_key)

    def get_telemetry_data(self, *, flatten_message_batches: bool = True, with_api_key: str | None = None):
        all_data = self.get_data(path_filters="/api/v2/apmtelemetry", with_api_key=with_api_key)
        if flatten_message_batches:
            yield from all_data
        else:
            for data in all_data:
                if data["request"]["content"].get("request_type") == "message-batch":
                    for batch_payload in data["request"]["content"]["payload"]:
                        # create a fresh copy of the request for each payload in the
                        # message batch, as though they were all sent independently
                        copied = copy.deepcopy(data)
                        copied["request"]["content"]["request_type"] = batch_payload.get("request_type")
                        copied["request"]["content"]["payload"] = batch_payload.get("payload")
                        yield copied
                else:
                    yield data

    def assert_trace_exists(self, request: HttpResponse, *, with_api_key: str | None = None):
        for _, _ in self.get_traces(request=request, with_api_key=with_api_key):
            return

        raise ValueError(f"No trace has been found for request {request.get_rid()}")

    def assert_headers_presence(
        self,
        path_filter: Iterable[str] | str | None,
        request_headers: Iterable[str] = (),
        response_headers: Iterable[str] = (),
        check_condition: Callable | None = None,
    ):
        """Assert that a header is present on all requests"""
        validator = HeadersPresenceValidator(request_headers, response_headers, check_condition)
        self.validate_all(validator, path_filters=path_filter, allow_no_data=True)

    def get_metrics(self, *, with_api_key: str | None = None):
        """Attempts to fetch the metrics the agent submitted to the mocked backend."""

        for data in self.get_data(
            path_filters=("/api/v2/series", "/api/intake/metrics/v3/series"), with_api_key=with_api_key
        ):
            content = data["request"]["content"]
            assert isinstance(content, dict), f"content is not a dict in {data['log_filename']}"

            if len(content) == 0:
                continue

            if "series" not in content:
                raise ValueError(f"series property is missing in agent payload in {data['log_filename']}")

            series = data["request"]["content"]["series"]

            for point in series:
                yield data, point

    def get_sketches(self, *, with_api_key: str | None = None):
        """Attempts to fetch the sketches the agent submitted to the mocked backend."""

        all_data = self.get_data(
            path_filters=("/api/beta/sketches", "/api/intake/metrics/v3/sketches"), with_api_key=with_api_key
        )

        for data in all_data:
            if "sketches" in data["request"]["content"]:
                content = data["request"]["content"]["sketches"]

                for point in content:
                    yield data, point

    def get_dsm_data(self, *, with_api_key: str | None = None):
        return self.get_data(path_filters="/api/v0.1/pipeline_stats", with_api_key=with_api_key)

    def get_stats(self, resource: str | list[str] = "", *, with_api_key: str | None = None):
        """Attempts to fetch the stats the agent submitted to the mocked backend.

        When a valid request is given, then we filter the stats to the ones sampled
        during that request's execution, and only return those.
        """
        resources = [resource] if isinstance(resource, str) else resource

        for data in self.get_data(path_filters="/api/v0.2/stats", with_api_key=with_api_key):
            client_stats_payloads = data["request"]["content"]["Stats"]

            for client_stats_payload in client_stats_payloads:
                for client_stats_buckets in client_stats_payload["Stats"]:
                    for client_grouped_stat in client_stats_buckets["Stats"]:
                        if not resources or "" in resources or client_grouped_stat["Resource"] in resources:
                            yield client_grouped_stat

    @staticmethod
    def _decode_cws_events(data: dict[str, Any]) -> Generator[dict[str, Any]]:
        """Every decoded CWS event body carried by one recorded request (see CWS_EVENTS_PATH)"""
        if data["path"] != CWS_EVENTS_PATH:
            return

        content = data["request"].get("content")
        if not isinstance(content, list):
            return

        for entry in content:
            if not isinstance(entry, dict) or "message" not in entry:
                continue

            try:
                yield json.loads(entry["message"])
            except (TypeError, ValueError):
                logger.debug(f"Could not decode a {CWS_EVENTS_PATH} entry as a CWS event: {entry}")

    def get_cws_events(self, *, with_api_key: str | None = None) -> Generator[tuple[dict[str, Any], dict[str, Any]]]:
        """CWS (Cloud Workload Security) security events the agent sent to the mocked backend, unwrapped from their
        intake envelope. Yields (data, event) tuples.
        """
        for data in self.get_data(path_filters=CWS_EVENTS_PATH, with_api_key=with_api_key):
            for event in self._decode_cws_events(data):
                yield data, event

    def wait_for_cws_event(self, predicate: Callable[[dict[str, Any]], bool], timeout: int) -> bool:
        """Wait until the mocked backend receives a CWS event for which predicate(event) is true. Returns whether it
        happened.
        """
        return self.wait_for(lambda data: any(predicate(event) for event in self._decode_cws_events(data)), timeout)

    def wait_for_cws_self_test(self, timeout: int) -> bool:
        """Wait until the agent reports a CWS self test with every test passing. Returns whether it happened.

        This is the agent's own end-to-end proof that the CWS pipeline is live: rules evaluate, events are generated,
        and they reach the intake. CWS drops events generated before, so wait for it before triggering any.
        """
        return self.wait_for(self._cws_self_test_succeeded, timeout)

    @classmethod
    def _cws_self_test_succeeded(cls, data: dict[str, Any]) -> bool:
        """True if data carries the agent's CWS self test result, with every test passing"""
        for event in cls._decode_cws_events(data):
            if event.get("agent", {}).get("rule_id") != "self_test":
                continue

            if event.get("failed_tests"):
                logger.error(f"CWS self test reported failures: {event['failed_tests']}")
                return False

            return bool(event.get("succeeded_tests"))

        return False

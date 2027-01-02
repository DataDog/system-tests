import contextlib
from collections.abc import Generator, Iterable
from contextlib import AbstractContextManager
from dataclasses import asdict
from http import HTTPStatus
from types import TracebackType
from typing import Any, TypedDict, cast

import pytest
from docker.models.containers import Container
from opentelemetry.trace import SpanKind, StatusCode
from requests.exceptions import RequestException

from utils._logger import logger
from utils.docker_fixtures._core import extra_hosts_for_environment, get_host_port, docker_run
from utils.docker_fixtures._test_agent import TestAgentAPI
from utils.docker_fixtures.parametric import Link, LogLevel
from utils.docker_fixtures.spec.llm_observability import (
    DatasetCreateRequest,
    DatasetResponse,
    LlmObsAnnotationContextRequest,
    SpanRequest,
)
from utils.docker_fixtures.spec.otel_trace import OtelSpanContext

from ._core import TestClientApi, TestClientFactory


class ParametricTestClientFactory(TestClientFactory):
    """Abstracts the docker image/container that ship the tested tracer for PARAMETRIC scenario.
    # This class is responsible to:
    # * build the image
    # * expose a ready to call function that runs the container and returns the client that will be used in tests
    """

    @contextlib.contextmanager
    def get_apm_library(
        self,
        request: pytest.FixtureRequest,
        worker_id: str,
        test_id: str,
        test_agent: TestAgentAPI,
        library_env: dict,
        library_extra_command_arguments: list[str],
    ) -> Generator["ParametricTestClientApi", None, None]:
        host_port = get_host_port(worker_id, 4500)
        container_port = 8080

        # Start with container_env (includes PYTHONPATH for local dd-trace-py)
        env = dict(self.container_env)

        # Add parametric-specific environment variables
        env.update(
            {
                "DD_TRACE_DEBUG": "true",
                "DD_TRACE_AGENT_URL": f"http://{test_agent.container_name}:{test_agent.container_port}",
                "DD_AGENT_HOST": test_agent.container_name,
                "DD_TRACE_AGENT_PORT": str(test_agent.container_port),
                "APM_TEST_CLIENT_SERVER_PORT": str(container_port),
                "DD_TRACE_OTEL_ENABLED": "true",
            }
        )

        for k, v in library_env.items():
            # Don't set env vars with a value of None
            if v is not None:
                env[k] = v
            elif k in env:
                del env[k]

        command = list(self.command)

        if len(library_extra_command_arguments) > 0:
            if self.library not in ("nodejs", "java", "php"):
                # TODO : all test server should call directly the target without using a sh script
                command += library_extra_command_arguments
            else:
                # temporary workaround for the test server to be able to run the command
                env["SYSTEM_TESTS_EXTRA_COMMAND_ARGUMENTS"] = " ".join(library_extra_command_arguments)

        # Copy the tracer log files on the host, as the container is removed at the end of the test.
        # The .NET SDK writes them in /var/log/datadog/dotnet by default
        tracer_log_folder = env.get("DD_TRACE_LOG_DIRECTORY", "/var/log/datadog")

        with (
            self.get_client_log_file(request) as log_file,
            docker_run(
                image=self.tag,
                name=f"{self.container_name}-{test_id}",
                command=command,
                env=env,
                ports={f"{container_port}/tcp": host_port},
                volumes=self.container_volumes,
                log_file=log_file,
                network=test_agent.network,
                extra_hosts=extra_hosts_for_environment(env),
                # Give ddtrace/OTLP/gRPC background threads time to drain on SIGTERM before
                # the next test on this xdist worker reuses the same host port. SIGKILLing
                # mid-shutdown was the most likely cause of rare container-exit flakes.
                stop_timeout=5,
                folders_to_collect={tracer_log_folder: self.get_test_output_folder(request) / "tracer_logs"},
            ) as container,
        ):
            test_server_timeout = 60

            client = ParametricTestClientApi(
                self.library,
                f"http://localhost:{host_port}",
                test_server_timeout,
                container,
            )

            yield client

        request.node.add_report_section(
            "teardown", f"{self.library.capitalize()} Library Output", f"Log file:\n./{log_file.name}"
        )


class StartSpanResponse(TypedDict):
    span_id: int
    trace_id: int


class SpanResponse(TypedDict):
    span_id: int
    trace_id: int


class Event(TypedDict):
    time_unix_nano: int
    name: str
    attributes: dict


class _TestSpan:
    def __init__(self, client: "ParametricTestClientApi", span_id: int | str, trace_id: int):
        self._client = client
        self.trace_id = trace_id
        self.span_id = span_id
        """
        span id can be:
        * an integer
        * a string starting with a 0x -> an hexadecimal integer
        * a string not starting with a 0x -> an decimal integer
        """

        if isinstance(span_id, str):
            # check that if a string is sent, then either :
            # it startss with 0x and it's hexadicmal
            # or it's an decimal integer
            if span_id.startswith("0x"):
                assert all(c in "0123456789abcdefABCDEF" for c in span_id[2:]), f"{span_id} is not hexadecimal"
            else:
                assert span_id.isdigit(), f"{span_id} is not decimal"

    def get_trace_id(self) -> int:
        return self.trace_id

    def get_span_id(self) -> int | str:
        return self.span_id

    def set_resource(self, resource: str):
        self._client.span_set_resource(self.span_id, resource)

    def set_meta(self, key: str, val: str | bool | list[str | list[str]] | None):  # noqa: FBT001
        self._client.span_set_meta(self.span_id, key, value=val)

    def set_metric(self, key: str, val: float | list[int] | None):
        self._client.span_set_metric(self.span_id, key, val)

    def set_baggage(self, key: str, val: str):
        self._client.span_set_baggage(self.span_id, key, val)

    def get_baggage(self, key: str):
        return self._client.span_get_baggage(self.span_id, key)

    def get_all_baggage(self):
        return self._client.span_get_all_baggage(self.span_id)

    def remove_baggage(self, key: str):
        self._client.span_remove_baggage(self.span_id, key)

    def remove_all_baggage(self):
        self._client.span_remove_all_baggage(self.span_id)

    def set_error(self, typestr: str = "", message: str = "", stack: str = ""):
        self._client.span_set_error(self.span_id, typestr, message, stack)

    def add_link(self, parent_id: int | str, attributes: dict | None = None):
        self._client.span_add_link(self.span_id, parent_id, attributes)

    def add_event(self, name: str, time_unix_nano: int, attributes: dict | None = None):
        self._client.span_add_event(self.span_id, name, time_unix_nano, attributes)

    def manual_keep(self):
        self._client.span_manual_keep(self.span_id)

    def manual_drop(self):
        self._client.span_manual_drop(self.span_id)

    def finish(self):
        self._client.finish_span(self.span_id)


class _TestOtelSpan:
    def __init__(self, client: "ParametricTestClientApi", span_id: int | str, trace_id: int):
        self._client = client
        self.trace_id = trace_id
        self.span_id = span_id
        """
        span id can be:
        * an integer
        * a string starting with a 0x -> an hexadecimal integer
        * a string not starting with a 0x -> an decimal integer
        """

        if isinstance(span_id, str):
            # check that if a string is sent, then either :
            # it startss with 0x and it's hexadicmal
            # or it's an decimal integer
            if span_id.startswith("0x"):
                assert all(c in "0123456789abcdefABCDEF" for c in span_id[2:]), f"{span_id} is not hexadecimal"
            else:
                assert span_id.isdigit(), f"{span_id} is not decimal"

    def set_attributes(self, attributes: dict):
        self._client.otel_set_attributes(self.span_id, attributes)

    def set_attribute(self, key: str, value: str | float | list[str | float | list[str]] | None):
        self._client.otel_set_attributes(self.span_id, {key: value})

    def set_name(self, name: str):
        self._client.otel_set_name(self.span_id, name)

    def set_status(self, code: StatusCode, description: str):
        self._client.otel_set_status(self.span_id, code, description)

    def add_event(self, name: str, timestamp: int | None = None, attributes: dict | None = None):
        self._client.otel_add_event(self.span_id, name, timestamp, attributes)

    def record_exception(self, message: str, attributes: dict | None = None):
        self._client.otel_record_exception(self.span_id, message, attributes)

    def end_span(self, timestamp: int | None = None):
        self._client.otel_end_span(self.span_id, timestamp)

    def is_recording(self) -> bool:
        return self._client.otel_is_recording(self.span_id)

    def span_context(self) -> OtelSpanContext:
        return self._client.otel_get_span_context(self.span_id)

    def set_baggage(self, key: str, value: str):
        self._client.otel_set_baggage(self.span_id, key, value)


class ParametricTestClientApi(TestClientApi):
    """API to interact with the tracer+framework server running in a docker container for
    PARAMETRIC scenarios.
    """

    def __init__(self, library: str, url: str, timeout: int, container: Container):
        self.library = library
        self.lang = library  # TODO remove
        super().__init__(url, timeout, container)

    def __enter__(self) -> "ParametricTestClientApi":
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc_val: BaseException | None, exc_tb: TracebackType | None
    ) -> bool | None:
        # Only attempt a flush if there was no exception raised.
        if exc_type is None:
            self.dd_flush()
            if self.lang != "cpp":
                # C++ does not have an otel/flush endpoint
                self.otel_flush(1)
                # Logs flush endpoint is not implemented in all parametric apps
                # TODO: otel_flush should return False if the logs flush fails
                self.otel_logs_flush()

        return None

    def is_alive(self) -> bool:
        try:
            return self._is_alive()
        except Exception:
            return False

    def crash(self) -> None:
        try:
            self._session.get(self._url("/trace/crash"))
        except RequestException as e:
            logger.info(f"Expected exception when calling /trace/crash: {e}")

    def terminate(self) -> None:
        self.container.kill(signal="SIGKILL")
        self.container.wait(timeout=10)

    def get_logs(self) -> str:
        return self.container.logs().decode("utf-8")

    def container_exec_run_raw(self, command: str) -> tuple[bool, str]:
        try:
            code, (stdout, _) = self.container.exec_run(command, demux=True)
            if code is None:
                success = False
                message = "Exit code from command in the parametric app container is None"
            elif stdout is None:
                success = False
                message = "Stdout from command in the parametric app container is None"
            else:
                success = True
                message = stdout
        except BaseException:
            return (
                False,
                "Encountered an issue running command in the parametric app container",
            )

        return success, message

    def container_exec_run(self, command: str) -> tuple[bool, str]:
        try:
            code, (stdout, stderr) = self.container.exec_run(command, demux=True)
            if code is None:
                success = False
                message = "Exit code from command in the parametric app container is None"
            elif stderr is not None or code != 0:
                success = False
                message = f"Error code {code}: {stderr.decode()}"
            else:
                success = True
                message = stdout.decode() if stdout is not None else ""
        except BaseException:
            return (
                False,
                "Encountered an issue running command in the parametric app container",
            )

        return success, message

    @contextlib.contextmanager
    def dd_start_span(
        self,
        name: str,
        service: str | None = None,
        resource: str | None = None,
        parent_id: str | int | None = None,
        typestr: str | None = None,
        tags: list[tuple[str, str]] | None = None,
    ) -> Generator[_TestSpan, None, None]:
        if self.library == "cpp":
            # TODO: Update the cpp parametric app to accept null values for unset parameters
            service = service or ""
            resource = resource or ""
            parent_id = parent_id or 0
            typestr = typestr or ""

        resp = self._session.post(
            self._url("/trace/span/start"),
            json={
                "name": name,
                "service": service,
                "resource": resource,
                "parent_id": parent_id,
                "type": typestr,
                "span_tags": tags if tags is not None else [],
            },
        )

        if resp.status_code != HTTPStatus.OK:
            raise pytest.fail(f"Failed to start span: {resp.text}", pytrace=False)

        resp_json = resp.json()
        span_response = StartSpanResponse(span_id=resp_json["span_id"], trace_id=resp_json["trace_id"])

        span = _TestSpan(self, span_response["span_id"], span_response["trace_id"])
        yield span
        span.finish()

    def dd_current_span(self) -> _TestSpan | None:
        resp = self.current_span()
        if resp is None:
            return None
        return _TestSpan(self, resp["span_id"], resp["trace_id"])

    def current_span(self) -> SpanResponse | None:
        resp_json = self._session.get(self._url("/trace/span/current")).json()
        if not resp_json:
            return None
        return SpanResponse(span_id=resp_json["span_id"], trace_id=resp_json["trace_id"])

    def finish_span(self, span_id: int | str) -> None:
        self._session.post(self._url("/trace/span/finish"), json={"span_id": span_id})

    def span_set_resource(self, span_id: int | str, resource: str) -> None:
        self._session.post(
            self._url("/trace/span/set_resource"),
            json={"span_id": span_id, "resource": resource},
        )

    def span_set_meta(self, span_id: int | str, key: str, *, value: str | bool | list[str | list[str]] | None) -> None:
        self._session.post(
            self._url("/trace/span/set_meta"),
            json={"span_id": span_id, "key": key, "value": value},
        )

    def span_set_baggage(self, span_id: int | str, key: str, value: str) -> None:
        self._session.post(
            self._url("/trace/span/set_baggage"),
            json={"span_id": span_id, "key": key, "value": value},
        )

    def span_remove_baggage(self, span_id: int | str, key: str) -> None:
        self._session.post(
            self._url("/trace/span/remove_baggage"),
            json={"span_id": span_id, "key": key},
        )

    def span_remove_all_baggage(self, span_id: int | str) -> None:
        self._session.post(self._url("/trace/span/remove_all_baggage"), json={"span_id": span_id})

    def span_set_metric(self, span_id: int | str, key: str, value: float | list[int] | None) -> None:
        self._session.post(self._url("/trace/span/set_metric"), json={"span_id": span_id, "key": key, "value": value})

    def span_manual_keep(self, span_id: int | str) -> None:
        self._session.post(
            self._url("/trace/span/manual_keep"),
            json={"span_id": span_id},
        )

    def span_manual_drop(self, span_id: int | str) -> None:
        self._session.post(
            self._url("/trace/span/manual_drop"),
            json={"span_id": span_id},
        )

    def span_set_error(self, span_id: int | str, typestr: str, message: str, stack: str) -> None:
        self._session.post(
            self._url("/trace/span/error"),
            json={
                "span_id": span_id,
                "type": typestr,
                "message": message,
                "stack": stack,
            },
        )

    def span_add_link(self, span_id: int | str, parent_id: int | str, attributes: dict | None = None):
        self._session.post(
            self._url("/trace/span/add_link"),
            json={
                "span_id": span_id,
                "parent_id": parent_id,
                "attributes": attributes or {},
            },
        )

    def span_add_event(self, span_id: int | str, name: str, time_unix_nano: int, attributes: dict | None = None):
        self._session.post(
            self._url("/trace/span/add_event"),
            json={
                "span_id": span_id,
                "name": name,
                "timestamp": time_unix_nano,
                "attributes": attributes or {},
            },
        )

    def span_get_baggage(self, span_id: int | str, key: str) -> str:
        resp = self._session.get(self._url("/trace/span/get_baggage"), json={"span_id": span_id, "key": key})
        data = resp.json()
        return data["baggage"]

    def span_get_all_baggage(self, span_id: int | str) -> dict:
        resp = self._session.get(self._url("/trace/span/get_all_baggage"), json={"span_id": span_id})
        data = resp.json()
        return data["baggage"]

    def dd_extract_headers_and_make_child_span(self, name: str, http_headers: Iterable[tuple[str, str]]):
        parent_id = self.dd_extract_headers(http_headers=http_headers)
        return self.dd_start_span(name=name, parent_id=parent_id)

    def dd_make_child_span_and_get_headers(self, headers: Iterable[tuple[str, str]]) -> dict[str, str]:
        with self.dd_extract_headers_and_make_child_span("name", headers) as span:
            headers = self.dd_inject_headers(span.span_id)
            return {k.lower(): v for k, v in headers}

    def dd_inject_headers(self, span_id: int | str):
        resp = self._session.post(self._url("/trace/span/inject_headers"), json={"span_id": span_id})
        # TODO: translate json into list within list
        # so server.xx do not have to
        return resp.json()["http_headers"]

    def dd_extract_headers(self, http_headers: Iterable[tuple[str, str]]):
        resp = self._session.post(
            self._url("/trace/span/extract_headers"),
            json={"http_headers": http_headers},
        )
        return resp.json()["span_id"]

    def otel_inject_headers(self, span_id: int | str) -> list[tuple[str, str]]:
        """Inject the context of an OpenTelemetry span with the OpenTelemetry propagation API.

        Every header write is returned, so a header written twice appears twice.
        """
        resp = self._session.post(self._url("/trace/otel/inject_headers"), json={"span_id": span_id})
        resp.raise_for_status()
        return [(name, value) for name, value in resp.json()["http_headers"]]

    def otel_extract_headers(self, http_headers: Iterable[tuple[str, str]]) -> int | None:
        """Extract a context with the OpenTelemetry propagation API.

        Returns the parent_id to give to otel_start_span, or None when nothing was extracted.
        """
        resp = self._session.post(
            self._url("/trace/otel/extract_headers"),
            json={"http_headers": list(http_headers)},
        )
        resp.raise_for_status()
        return resp.json()["span_id"]

    def otel_extract_headers_and_make_child_span(
        self, name: str, http_headers: Iterable[tuple[str, str]]
    ) -> AbstractContextManager["_TestOtelSpan"]:
        parent_id = self.otel_extract_headers(http_headers)
        return self.otel_start_span(name=name, parent_id=parent_id)

    def otel_make_child_span_and_get_headers(self, headers: Iterable[tuple[str, str]]) -> dict[str, str]:
        with self.otel_extract_headers_and_make_child_span("name", headers) as span:
            return {k.lower(): v for k, v in self.otel_inject_headers(span.span_id)}

    def dd_log_level_diagnostics(self) -> bool:
        """Ask the app to trigger identifiable SDK warning and error diagnostics."""
        response = self._session.post(self._url("/trace/diagnostics/log_level"), json={})
        return HTTPStatus(response.status_code).is_success and response.json().get("success") is True

    def dd_flush(self) -> bool:
        r = self._session.post(self._url("/trace/span/flush"), json={})

        if not HTTPStatus(r.status_code).is_success:
            return False

        return self.dd_flush_stats()

    def dd_flush_stats(self) -> bool:
        r = self._session.post(self._url("/trace/stats/flush"), json={})

        return HTTPStatus(r.status_code).is_success

    def flush_remote_config(self, timeout: float = 10.0) -> list[dict[str, str]] | None:
        """Synchronously drain pending Remote Config and return the applied set.

        Contract: docs/parametric/remote-config-apply-contract.md. Returns None on
        tracers that haven't implemented the endpoint yet (404), as distinct from
        [] which means the endpoint ran and applied nothing. On any other non-2xx
        response (e.g. a 504 when the server-side drain timed out), logs a WARNING
        and returns None instead of raising: a non-2xx response can occur even when
        the tracer applied RC correctly, so the test should assert on actual tracer
        state rather than be killed prematurely.
        """
        resp = self._session.post(
            self._url("/trace/remote-config/apply"),
            json={},
            timeout=timeout,
        )
        if resp.status_code == HTTPStatus.NOT_FOUND:
            return None
        if not resp.ok:
            logger.warning("flush_remote_config got %s: %s", resp.status_code, resp.text)
            return None
        return resp.json().get("applied_configs", [])

    def write_log(
        self,
        logger_name: str,
        level: LogLevel,
        message: str,
        *,
        span_id: str | int | None = None,
    ) -> bool:
        """Generate a log message with the specified parameters.

        Args:
            logger_name: The name of the logger to use
            level: The log level (DEBUG, INFO, WARN, ERROR)
            message: The log message to generate
            span_id: Optional ID of the span that should be active when the log is generated

        Returns:
            bool: True if the log was generated successfully, False otherwise

        """
        resp = self._session.post(
            self._url("/otel/logger/write"),
            json={
                "logger_name": logger_name,
                "level": level.value,
                "message": message,
                "span_id": span_id,
            },
        )
        return HTTPStatus(resp.status_code).is_success

    def otel_logs_flush(self, timeout_sec: int = 3) -> tuple[bool, str]:
        """Flush all OpenTelemetry logs and get provider information.

        Returns:
            tuple[bool, str]: (success, message) - success status and provider information

        """
        try:
            resp = self._session.post(
                self._url("/log/otel/flush"),
                json={"seconds": timeout_sec},
            )
            if HTTPStatus(resp.status_code).is_success:
                data = resp.json()
                return data["success"], data.get("message", "")
            return False, f"HTTP error: {resp.status_code}"
        except Exception as e:
            return False, f"Error: {e!s}"

    def create_logger(
        self,
        name: str,
        level: LogLevel,
        version: str | None = None,
        schema_url: str | None = None,
        attributes: dict | None = None,
    ) -> bool:
        """Create an OpenTelemetry logger with the specified name and optional parameters.

        Args:
            name: The name of the logger to create
            level: Log level for the logger
            version: Optional version string for the logger scope
            schema_url: Optional schema URL string for the logger scope
            attributes: Optional scope attributes dictionary (not supported in all SDKs)

        Returns:
            bool: True if the logger was created successfully, False otherwise

        """
        resp = self._session.post(
            self._url("/otel/logger/create"),
            json={
                "name": name,
                "level": level.value,
                "version": version,
                "schema_url": schema_url,
                "attributes": attributes,
            },
        )
        return HTTPStatus(resp.status_code).is_success

    @contextlib.contextmanager
    def otel_start_span(
        self,
        name: str,
        timestamp: int | None = None,
        span_kind: SpanKind | None = None,
        parent_id: str | int | None = None,
        links: list[Link] | None = None,
        events: list[Event] | None = None,
        attributes: dict | None = None,
        *,
        end_on_exit: bool = True,
    ) -> Generator[_TestOtelSpan, None, None]:
        resp = self._otel_trace_start_span(
            name=name,
            timestamp=timestamp,
            span_kind=span_kind,
            parent_id=parent_id,
            links=links,
            events=events if events is not None else [],
            attributes=attributes,
        )
        span = _TestOtelSpan(self, resp["span_id"], resp["trace_id"])
        yield span
        if end_on_exit:
            span.end_span()

    def _otel_trace_start_span(
        self,
        name: str,
        timestamp: int | None,
        span_kind: SpanKind | None,
        parent_id: str | int | None,
        links: list[Link] | None,
        events: list[Event] | None,
        attributes: dict | None,
    ) -> StartSpanResponse:
        response = self._session.post(
            self._url("/trace/otel/start_span"),
            json={
                "name": name,
                "timestamp": timestamp,
                "parent_id": parent_id,
                "span_kind": span_kind.value if span_kind is not None else None,
                "links": links or [],
                "events": events or [],
                "attributes": attributes or {},
            },
        )
        response.raise_for_status()

        data = response.json()
        # TODO: Some http endpoints return span_id and trace_id as strings (ex: dotnet), some as uint64 (ex: go)
        # and others with bignum trace_ids and uint64 span_ids (ex: python). We should standardize this.
        return StartSpanResponse(span_id=data["span_id"], trace_id=data["trace_id"])

    def otel_end_span(self, span_id: str | int, timestamp: int | None) -> None:
        self._session.post(
            self._url("/trace/otel/end_span"),
            json={"id": span_id, "timestamp": timestamp},
        )

    def otel_set_attributes(self, span_id: str | int, attributes: dict) -> None:
        self._session.post(
            self._url("/trace/otel/set_attributes"),
            json={"span_id": span_id, "attributes": attributes},
        )

    def otel_set_name(self, span_id: str | int, name: str) -> None:
        self._session.post(self._url("/trace/otel/set_name"), json={"span_id": span_id, "name": name})

    def otel_set_status(self, span_id: str | int, code: StatusCode, description: str) -> None:
        self._session.post(
            self._url("/trace/otel/set_status"),
            json={"span_id": span_id, "code": code.name, "description": description},
        )

    def otel_add_event(self, span_id: str | int, name: str, timestamp: int | None, attributes: dict | None) -> None:
        self._session.post(
            self._url("/trace/otel/add_event"),
            json={
                "span_id": span_id,
                "name": name,
                "timestamp": timestamp,
                "attributes": attributes,
            },
        )

    def otel_record_exception(self, span_id: str | int, message: str, attributes: dict | None) -> None:
        self._session.post(
            self._url("/trace/otel/record_exception"),
            json={"span_id": span_id, "message": message, "attributes": attributes},
        )

    def otel_is_recording(self, span_id: str | int) -> bool:
        resp = self._session.post(self._url("/trace/otel/is_recording"), json={"span_id": span_id}).json()
        return resp["is_recording"]

    def otel_get_span_context(self, span_id: str | int) -> OtelSpanContext:
        response = self._session.post(self._url("/trace/otel/span_context"), json={"span_id": span_id})

        response.raise_for_status()

        data = response.json()
        return OtelSpanContext(
            trace_id=data["trace_id"],
            span_id=data["span_id"],
            trace_flags=data["trace_flags"],
            trace_state=data["trace_state"],
            remote=data["remote"],
        )

    def otel_flush(self, timeout_sec: int) -> bool:
        resp = self._session.post(self._url("/trace/otel/flush"), json={"seconds": timeout_sec}).json()
        return resp["success"]

    def otel_set_baggage(self, span_id: str | int, key: str, value: str):
        resp = self._session.post(
            self._url("/trace/otel/otel_set_baggage"),
            json={"span_id": span_id, "key": key, "value": value},
        )
        data = resp.json()
        return data["value"]

    def ensure_agent_info(self) -> bool:
        r = self._session.get(self._url("/trace/agent/ensure_agent_info"))
        if not HTTPStatus(r.status_code).is_success:
            return False
        return r.json().get("ready", True)

    def config(self) -> dict[str, str | None]:
        resp = self._session.get(self._url("/trace/config")).json()
        config_dict = resp["config"]
        if self.lang == "nodejs":
            config_dict.update(self.otel_effective_config())
        return {
            "dd_service": config_dict.get("dd_service", None),
            "dd_log_level": config_dict.get("dd_log_level", None),
            "dd_trace_effective_log_level": config_dict.get("dd_trace_effective_log_level", None),
            "dd_trace_sample_rate": config_dict.get("dd_trace_sample_rate", None),
            "dd_trace_enabled": config_dict.get("dd_trace_enabled", None),
            "dd_runtime_metrics_enabled": config_dict.get("dd_runtime_metrics_enabled", None),
            "dd_metrics_otel_interval": config_dict.get("dd_metrics_otel_interval", None),
            "otel_metrics_initialized": config_dict.get("otel_metrics_initialized", None),
            "otel_exporter_otlp_traces_timeout_ms": config_dict.get("otel_exporter_otlp_traces_timeout_ms", None),
            "otel_exporter_otlp_metrics_timeout_ms": config_dict.get("otel_exporter_otlp_metrics_timeout_ms", None),
            "otel_exporter_otlp_logs_timeout_ms": config_dict.get("otel_exporter_otlp_logs_timeout_ms", None),
            "otel_blrp_schedule_delay_ms": config_dict.get("otel_blrp_schedule_delay_ms", None),
            "otel_blrp_export_timeout_ms": config_dict.get("otel_blrp_export_timeout_ms", None),
            "otel_blrp_max_queue_size": config_dict.get("otel_blrp_max_queue_size", None),
            "otel_blrp_max_export_batch_size": config_dict.get("otel_blrp_max_export_batch_size", None),
            "dd_tags": config_dict.get("dd_tags", None),
            "dd_trace_propagation_style": config_dict.get("dd_trace_propagation_style", None),
            "dd_trace_debug": config_dict.get("dd_trace_debug", None),
            "dd_trace_otel_enabled": config_dict.get("dd_trace_otel_enabled", None),
            "dd_trace_sample_ignore_parent": config_dict.get("dd_trace_sample_ignore_parent", None),
            "dd_env": config_dict.get("dd_env", None),
            "dd_version": config_dict.get("dd_version", None),
            "dd_trace_agent_url": config_dict.get("dd_trace_agent_url", None),
            "dd_trace_rate_limit": config_dict.get("dd_trace_rate_limit", None),
            "dd_dogstatsd_host": config_dict.get("dd_dogstatsd_host", None),
            "dd_dogstatsd_port": config_dict.get("dd_dogstatsd_port", None),
            "dd_logs_injection": config_dict.get("dd_logs_injection", None),
            "dd_profiling_enabled": config_dict.get("dd_profiling_enabled", None),
            "dd_data_streams_enabled": config_dict.get("dd_data_streams_enabled", None),
        }

    def otel_effective_config(self) -> dict[str, str | None]:
        """Read resolved OTLP exporter timeouts and BLRP settings from each SDK's configuration endpoint."""
        endpoint = "/otel/effective_config" if self.lang == "nodejs" else "/trace/config"
        response = self._session.get(self._url(endpoint))
        response.raise_for_status()
        config = response.json()["config"]
        return {
            "otel_exporter_otlp_traces_timeout_ms": config.get("otel_exporter_otlp_traces_timeout_ms"),
            "otel_exporter_otlp_metrics_timeout_ms": config.get("otel_exporter_otlp_metrics_timeout_ms"),
            "otel_exporter_otlp_logs_timeout_ms": config.get("otel_exporter_otlp_logs_timeout_ms"),
            "otel_blrp_schedule_delay_ms": config.get("otel_blrp_schedule_delay_ms"),
            "otel_blrp_export_timeout_ms": config.get("otel_blrp_export_timeout_ms"),
            "otel_blrp_max_queue_size": config.get("otel_blrp_max_queue_size"),
            "otel_blrp_max_export_batch_size": config.get("otel_blrp_max_export_batch_size"),
        }

    def otel_current_span(self) -> _TestOtelSpan | None:
        resp = self._session.get(self._url("/trace/otel/current_span"), json={})
        if not resp:
            return None

        resp_json = resp.json()
        span_response = SpanResponse(span_id=resp_json["span_id"], trace_id=resp_json["trace_id"])

        if span_response is None:
            return None

        return _TestOtelSpan(self, span_response["span_id"], span_response["trace_id"])

    def ffe_core_provider(self, options: dict[str, Any]) -> dict[str, Any]:
        """Exercise a locally initialized provider through OpenFeature in a fresh process."""
        response = self._session.post(self._url("/ffe/core-provider"), json=options, timeout=15)
        response.raise_for_status()
        return cast("dict[str, Any]", response.json())

    def ffe_fetch_precomputed_configuration(self, options: dict[str, Any]) -> dict[str, Any]:
        """Fetch a context-bound snapshot and exercise its wire with the packaged Node provider."""
        response = self._session.post(self._url("/ffe/fetch-precomputed-configuration"), json=options, timeout=15)
        response.raise_for_status()
        return cast("dict[str, Any]", response.json())

    def ffe_fetch_rules_configuration(self, options: dict[str, Any]) -> dict[str, Any]:
        """Fetch and serialize portable rules in a process without tracer/provider initialization."""
        response = self._session.post(self._url("/ffe/fetch-rules-configuration"), json=options, timeout=15)
        response.raise_for_status()
        return cast("dict[str, Any]", response.json())

    def ffe_precompute_configuration(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Resolve portable rules for contexts in a process without tracer/provider initialization."""
        response = self._session.post(self._url("/ffe/precompute-configuration"), json=payload, timeout=15)
        response.raise_for_status()
        return cast("dict[str, Any]", response.json())

    def ffe_start(
        self, configuration: dict | None = None, *, flag_selection: dict[str, list[str]] | None = None
    ) -> bool:
        """Initialize the FFE (Feature Flagging & Experimentation) provider.

        flag_selection is the object {tags?: string[], keyPatterns?: string[]} that the typed SDK APIs take; other
        shapes are not part of the contract. Unless None, it is sent as is in the flag_selection field; None omits the
        field. The test app must pass it untouched to the SDK's flag selection provider option: only the SDK
        canonicalizes and validates it.

        Returns:
            bool: True if the provider was initialized successfully, False otherwise

        """
        payload: dict[str, object] = {}
        if configuration is not None:
            payload["configuration"] = configuration
        if flag_selection is not None:
            payload["flag_selection"] = flag_selection

        resp = self._session.post(self._url("/ffe/start"), json=payload, timeout=self.timeout)
        return HTTPStatus(resp.status_code).is_success

    def ffe_evaluate(
        self,
        *,
        flag: str,
        variation_type: str,
        default_value: bool | str | float | dict,
        targeting_key: str | None,
        attributes: dict | None = None,
        span_id: int | str | None = None,
        exposure_hooks: bool = False,
        fail_after_hook: bool = False,
    ) -> dict:
        """Evaluate a feature flag.

        Args:
            flag: The flag key to evaluate
            variation_type: The type of variation (BOOLEAN, STRING, INTEGER, NUMERIC, JSON)
            default_value: The default value to return if evaluation fails
            targeting_key: The targeting key (usually user ID) for evaluation context
            attributes: Optional additional attributes for evaluation context
            span_id: Optional span ID to activate during evaluation (for span enrichment)
            exposure_hooks: Capture two exposure-aware callback observations for this evaluation
            fail_after_hook: Reject the resolved result in an application After hook;
                requires exposure_hooks=True

        Returns:
            dict: Evaluation result containing 'value', 'reason', and 'errorCode'.
                'providerStatus' is the OpenFeature provider status that the SDK reports for the
                app's client (NOT_READY, READY, STALE, ERROR, or FATAL); apps that cannot read it omit it
                or return null.
                When exposure_hooks=True, 'exposureHooks' contains two callback rows,
                identified by 'hook' (0 or 1), with no required callback order.
                Each row contains flag, subject, variant, allocationKey, metadata, value, errorCode,
                reason, features, isExposure, isCacheHit, and shouldSend from the
                public exposure hook. Unsupported provider compositions can return
                no rows when their SDK explicitly disables customer exposure hooks.
                allocationKey normalizes the SDK metadata name; metadata retains the original keys.

        """
        payload = {
            "flag": flag,
            "variationType": variation_type,
            "defaultValue": default_value,
            "targetingKey": targeting_key,
            "attributes": attributes or {},
        }
        if span_id is not None:
            payload["span_id"] = str(span_id)
        if exposure_hooks:
            payload["exposureHooks"] = True
        if fail_after_hook:
            payload["failAfterHook"] = True

        resp = self._session.post(self._url("/ffe/evaluate"), json=payload, timeout=self.timeout)
        return resp.json()

    def otel_get_meter(
        self, name: str, version: str | None = None, schema_url: str | None = None, attributes: dict | None = None
    ) -> None:
        self._session.post(
            self._url("/metrics/otel/get_meter"),
            json={"name": name, "version": version, "schema_url": schema_url, "attributes": attributes},
        )

    def otel_create_counter(self, meter_name: str, name: str, unit: str, description: str) -> None:
        self._session.post(
            self._url("/metrics/otel/create_counter"),
            json={"meter_name": meter_name, "name": name, "unit": unit, "description": description},
        )

    def otel_counter_add(
        self, meter_name: str, name: str, unit: str, description: str, value: float, attributes: dict | None
    ) -> None:
        self._session.post(
            self._url("/metrics/otel/counter_add"),
            json={
                "meter_name": meter_name,
                "name": name,
                "unit": unit,
                "description": description,
                "value": value,
                "attributes": attributes,
            },
        )

    def otel_create_updowncounter(self, meter_name: str, name: str, unit: str, description: str) -> None:
        self._session.post(
            self._url("/metrics/otel/create_updowncounter"),
            json={"meter_name": meter_name, "name": name, "unit": unit, "description": description},
        )

    def otel_updowncounter_add(
        self, meter_name: str, name: str, unit: str, description: str, value: float, attributes: dict | None
    ) -> None:
        self._session.post(
            self._url("/metrics/otel/updowncounter_add"),
            json={
                "meter_name": meter_name,
                "name": name,
                "unit": unit,
                "description": description,
                "value": value,
                "attributes": attributes,
            },
        )

    def otel_create_gauge(self, meter_name: str, name: str, unit: str, description: str) -> None:
        self._session.post(
            self._url("/metrics/otel/create_gauge"),
            json={"meter_name": meter_name, "name": name, "unit": unit, "description": description},
        )

    def otel_gauge_record(
        self, meter_name: str, name: str, unit: str, description: str, value: float, attributes: dict | None
    ) -> None:
        self._session.post(
            self._url("/metrics/otel/gauge_record"),
            json={
                "meter_name": meter_name,
                "name": name,
                "unit": unit,
                "description": description,
                "value": value,
                "attributes": attributes,
            },
        )

    def otel_create_histogram(self, meter_name: str, name: str, unit: str, description: str) -> None:
        self._session.post(
            self._url("/metrics/otel/create_histogram"),
            json={"meter_name": meter_name, "name": name, "unit": unit, "description": description},
        )

    def otel_histogram_record(
        self, meter_name: str, name: str, unit: str, description: str, value: float, attributes: dict | None
    ) -> None:
        self._session.post(
            self._url("/metrics/otel/histogram_record"),
            json={
                "meter_name": meter_name,
                "name": name,
                "unit": unit,
                "description": description,
                "value": value,
                "attributes": attributes,
            },
        )

    def otel_create_asynchronous_counter(
        self, meter_name: str, name: str, unit: str, description: str, value: float, attributes: dict | None
    ) -> None:
        self._session.post(
            self._url("/metrics/otel/create_asynchronous_counter"),
            json={
                "meter_name": meter_name,
                "name": name,
                "unit": unit,
                "description": description,
                "value": value,
                "attributes": attributes,
            },
        )

    def otel_create_asynchronous_updowncounter(
        self, meter_name: str, name: str, unit: str, description: str, value: float, attributes: dict | None
    ) -> None:
        self._session.post(
            self._url("/metrics/otel/create_asynchronous_updowncounter"),
            json={
                "meter_name": meter_name,
                "name": name,
                "unit": unit,
                "description": description,
                "value": value,
                "attributes": attributes,
            },
        )

    def otel_create_asynchronous_gauge(
        self, meter_name: str, name: str, unit: str, description: str, value: float, attributes: dict | None
    ) -> None:
        self._session.post(
            self._url("/metrics/otel/create_asynchronous_gauge"),
            json={
                "meter_name": meter_name,
                "name": name,
                "unit": unit,
                "description": description,
                "value": value,
                "attributes": attributes,
            },
        )

    def otel_set_asynchronous_observations(
        self, meter_name: str, kind: str, name: str, unit: str, description: str, observations: list[dict]
    ) -> None:
        """Replace the observations reported by the callback of an asynchronous instrument.

        `kind` is "counter", "updowncounter" or "gauge". The instrument is identified like in the
        create_asynchronous_* endpoints. Each observation is a dict with a `value` and an `attributes` dict.
        """
        self._session.post(
            self._url("/metrics/otel/set_asynchronous_observations"),
            json={
                "meter_name": meter_name,
                "kind": kind,
                "name": name,
                "unit": unit,
                "description": description,
                "observations": observations,
            },
        ).raise_for_status()

    def otel_metrics_force_flush(self) -> bool:
        resp = self._session.post(self._url("/metrics/otel/force_flush"), json={}).json()
        return resp["success"]

    def otel_metrics_shutdown(self, seconds: int = 10) -> bool:
        resp = self._session.post(
            self._url("/metrics/otel/shutdown"), json={"seconds": seconds}, timeout=seconds + 1
        ).json()
        return resp["success"]

    def llmobs_trace(
        self, trace_structure_request: SpanRequest | LlmObsAnnotationContextRequest, *, raise_on_error: bool = True
    ) -> dict | str | None:
        """Send a trace structure request to the LLM Observability endpoint.

        Returns:
        - `dict`: successful response (this dict represents a possible exported simple llm observability span context)
        - `str`: the response string text for an error response where there is no json response. this can happen when
            the llm observability sdk purposefully raises or throws an error, but we want to assert that it does and set
            that it does and set `raise_on_error=False`
        - `None`: if the response is not ok and we want the error to fail
            the test (unexpected error, `raise_on_error=True`)

        """
        resp = self._session.post(
            self._url("/llm_observability/trace"), json={"trace_structure_request": asdict(trace_structure_request)}
        )
        if raise_on_error:
            resp.raise_for_status()

        return cast("dict", resp.json()) if resp.ok else resp.text

    def llmobs_dataset_create(self, dataset_create_request: DatasetCreateRequest) -> DatasetResponse:
        resp = self._session.post(
            self._url("/llm_observability/dataset/create"),
            json=dataset_create_request,
        )
        resp.raise_for_status()

        return cast("DatasetResponse", resp.json())

    def llmobs_dataset_delete(self, dataset_id: str) -> dict:
        resp = self._session.post(
            self._url("/llm_observability/dataset/delete"),
            json={"dataset_id": dataset_id},
        )
        resp.raise_for_status()

        return resp.json()


class APMLibrary:
    def __init__(self, client: ParametricTestClientApi, lang: str):
        self._client = client
        self.lang = lang

    def __enter__(self) -> "APMLibrary":
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc_val: BaseException | None, exc_tb: TracebackType | None
    ) -> bool | None:
        # Only attempt a flush if there was no exception raised.
        if exc_type is None:
            self.dd_flush()
            if self.lang != "cpp":
                # C++ does not have an otel/flush endpoint
                self.otel_flush(1)
                # Logs flush endpoint is not implemented in all parametric apps
                # TODO: otel_flush should return False if the logs flush fails
                self.otel_logs_flush()

        return None

    def crash(self) -> None:
        self._client.crash()

    def container_exec_run(self, command: str) -> tuple[bool, str]:
        return self._client.container_exec_run(command)

    def container_restart(self):
        self._client.container_restart()

    def container_exec_run_raw(self, command: str) -> tuple[bool, str]:
        return self._client.container_exec_run_raw(command)

    def get_logs(self) -> str:
        return self._client.get_logs()

    @contextlib.contextmanager
    def dd_start_span(
        self,
        name: str,
        service: str | None = None,
        resource: str | None = None,
        parent_id: str | int | None = None,
        typestr: str | None = None,
        tags: list[tuple[str, str]] | None = None,
    ) -> Generator[_TestSpan, None, None]:
        with self._client.dd_start_span(
            name=name,
            service=service,
            resource=resource,
            parent_id=parent_id,
            typestr=typestr,
            tags=tags,
        ) as resp:
            yield resp

    def dd_extract_headers_and_make_child_span(self, name: str, http_headers: Iterable[tuple[str, str]]):
        return self._client.dd_extract_headers_and_make_child_span(name, http_headers)

    def dd_make_child_span_and_get_headers(self, headers: Iterable[tuple[str, str]]) -> dict[str, str]:
        return self._client.dd_make_child_span_and_get_headers(headers)

    @contextlib.contextmanager
    def otel_start_span(
        self,
        name: str,
        timestamp: int | None = None,
        span_kind: SpanKind | None = None,
        parent_id: int | None = None,
        links: list[Link] | None = None,
        events: list[Event] | None = None,
        attributes: dict | None = None,
        *,
        end_on_exit: bool = True,
    ) -> Generator[_TestOtelSpan, None, None]:
        with self._client.otel_start_span(
            name=name,
            timestamp=timestamp,
            span_kind=span_kind,
            parent_id=parent_id,
            links=links,
            events=events,
            attributes=attributes,
            end_on_exit=end_on_exit,
        ) as span:
            yield span

    def ensure_agent_info(self) -> bool:
        return self._client.ensure_agent_info()

    def dd_log_level_diagnostics(self) -> bool:
        return self._client.dd_log_level_diagnostics()

    def dd_flush(self) -> bool:
        return self._client.dd_flush()

    def dd_flush_stats(self) -> bool:
        return self._client.dd_flush_stats()

    def flush_remote_config(self, timeout: float = 10.0) -> list[dict[str, str]] | None:
        """Synchronously drain pending Remote Config and return the applied set.

        Returns None on tracers that haven't implemented the endpoint yet.
        Tests rarely call this directly; set_and_wait_rc() invokes it after the ACK.
        """
        return self._client.flush_remote_config(timeout=timeout)

    def otel_flush(self, timeout_sec: int) -> bool:
        return self._client.otel_flush(timeout_sec)

    def otel_logs_flush(self, timeout_sec: int = 3) -> tuple[bool, str]:
        return self._client.otel_logs_flush(timeout_sec)

    def create_logger(
        self,
        name: str,
        level: LogLevel,
        version: str | None = None,
        schema_url: str | None = None,
        attributes: dict | None = None,
    ) -> bool:
        return self._client.create_logger(name, level, version, schema_url, attributes)

    def otel_is_recording(self, span_id: int) -> bool:
        return self._client.otel_is_recording(span_id)

    def dd_inject_headers(self, span_id: int) -> list[tuple[str, str]]:
        return self._client.dd_inject_headers(span_id)

    def dd_extract_headers(self, http_headers: Iterable[tuple[str, str]]) -> int:
        return self._client.dd_extract_headers(http_headers)

    def otel_set_baggage(self, span_id: int, key: str, value: str):
        return self._client.otel_set_baggage(span_id, key, value)

    def config(self) -> dict[str, str | None]:
        return self._client.config()

    def dd_current_span(self) -> _TestSpan | None:
        return self._client.dd_current_span()

    def otel_current_span(self) -> _TestOtelSpan | None:
        return self._client.otel_current_span()

    def otel_get_meter(
        self, name: str, version: str | None = None, schema_url: str | None = None, attributes: dict | None = None
    ) -> None:
        self._client.otel_get_meter(name, version, schema_url, attributes)

    def otel_create_counter(self, meter_name: str, name: str, unit: str, description: str) -> None:
        self._client.otel_create_counter(meter_name, name, unit, description)

    def otel_counter_add(
        self,
        meter_name: str,
        name: str,
        unit: str,
        description: str,
        value: float,
        attributes: dict | None = None,
    ) -> None:
        self._client.otel_counter_add(meter_name, name, unit, description, value, attributes)

    def otel_create_updowncounter(self, meter_name: str, name: str, unit: str, description: str) -> None:
        self._client.otel_create_updowncounter(meter_name, name, unit, description)

    def otel_updowncounter_add(
        self, meter_name: str, name: str, unit: str, description: str, value: float, attributes: dict | None = None
    ) -> None:
        self._client.otel_updowncounter_add(meter_name, name, unit, description, value, attributes)

    def otel_create_gauge(self, meter_name: str, name: str, unit: str, description: str) -> None:
        self._client.otel_create_gauge(meter_name, name, unit, description)

    def otel_gauge_record(
        self, meter_name: str, name: str, unit: str, description: str, value: float, attributes: dict | None = None
    ) -> None:
        self._client.otel_gauge_record(meter_name, name, unit, description, value, attributes)

    def otel_create_histogram(self, meter_name: str, name: str, unit: str, description: str) -> None:
        self._client.otel_create_histogram(meter_name, name, unit, description)

    def otel_histogram_record(
        self, meter_name: str, name: str, unit: str, description: str, value: float, attributes: dict | None = None
    ) -> None:
        self._client.otel_histogram_record(meter_name, name, unit, description, value, attributes)

    def otel_create_asynchronous_counter(
        self, meter_name: str, name: str, unit: str, description: str, value: float, attributes: dict | None
    ) -> None:
        self._client.otel_create_asynchronous_counter(meter_name, name, unit, description, value, attributes)

    def otel_create_asynchronous_updowncounter(
        self, meter_name: str, name: str, unit: str, description: str, value: float, attributes: dict | None
    ) -> None:
        self._client.otel_create_asynchronous_updowncounter(meter_name, name, unit, description, value, attributes)

    def otel_create_asynchronous_gauge(
        self, meter_name: str, name: str, unit: str, description: str, value: float, attributes: dict | None
    ) -> None:
        self._client.otel_create_asynchronous_gauge(meter_name, name, unit, description, value, attributes)

    def otel_set_asynchronous_observations(
        self, meter_name: str, kind: str, name: str, unit: str, description: str, observations: list[dict]
    ) -> None:
        self._client.otel_set_asynchronous_observations(meter_name, kind, name, unit, description, observations)

    def otel_metrics_force_flush(self) -> bool:
        return self._client.otel_metrics_force_flush()

    def otel_metrics_shutdown(self, seconds: int = 10) -> bool:
        return self._client.otel_metrics_shutdown(seconds)

    def terminate(self) -> None:
        self._client.terminate()

    def is_alive(self) -> bool:
        return self._client.is_alive()

    def write_log(
        self,
        logger_name: str,
        level: LogLevel,
        message: str,
        *,
        span_id: int | None = None,
    ) -> bool:
        return self._client.write_log(logger_name, level, message, span_id=span_id)

    def ffe_fetch_rules_configuration(self, options: dict[str, Any]) -> dict[str, Any]:
        """Fetch and serialize portable rules without initializing a tracer or provider."""
        return self._client.ffe_fetch_rules_configuration(options)

    def ffe_precompute_configuration(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Resolve portable rules without initializing a tracer or provider."""
        return self._client.ffe_precompute_configuration(payload)

    def ffe_core_provider(self, options: dict[str, Any]) -> dict[str, Any]:
        """Exercise the standalone provider without initializing the tracer."""
        return self._client.ffe_core_provider(options)

    def ffe_fetch_precomputed_configuration(self, options: dict[str, Any]) -> dict[str, Any]:
        """Fetch precomputed assignments without initializing the tracer."""
        return self._client.ffe_fetch_precomputed_configuration(options)

    def ffe_start(
        self, configuration: dict | None = None, *, flag_selection: dict[str, list[str]] | None = None
    ) -> bool:
        """Initialize the FFE (Feature Flagging & Experimentation) provider."""
        return self._client.ffe_start(configuration, flag_selection=flag_selection)

    def ffe_evaluate(
        self,
        *,
        flag: str,
        variation_type: str,
        default_value: bool | str | float | dict,
        targeting_key: str | None,
        attributes: dict | None = None,
        span_id: int | str | None = None,
        exposure_hooks: bool = False,
        fail_after_hook: bool = False,
    ) -> dict:
        """Evaluate a feature flag."""
        return self._client.ffe_evaluate(
            flag=flag,
            variation_type=variation_type,
            default_value=default_value,
            targeting_key=targeting_key,
            attributes=attributes,
            span_id=span_id,
            exposure_hooks=exposure_hooks,
            fail_after_hook=fail_after_hook,
        )

    def llmobs_trace(
        self, trace_structure_request: SpanRequest | LlmObsAnnotationContextRequest, *, raise_on_error: bool = True
    ) -> dict | str | None:
        return self._client.llmobs_trace(trace_structure_request, raise_on_error=raise_on_error)

    def llmobs_dataset_create(self, dataset_create_request: DatasetCreateRequest) -> DatasetResponse:
        return self._client.llmobs_dataset_create(dataset_create_request)

    def llmobs_dataset_delete(self, dataset_id: str) -> dict | str | None:
        return self._client.llmobs_dataset_delete(dataset_id=dataset_id)

    @property
    def container(self) -> Container:
        return self._client.container

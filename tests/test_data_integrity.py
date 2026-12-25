# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2021 Datadog, Inc.

"""Misc checks around data integrity during components' lifetime"""

import json
import string
from typing import Any
from utils import weblog, interfaces, rfc, features, scenarios, logger
from utils.dd_constants import SamplingPriority
from utils.dd_types import DataDogLibraryTrace, LibraryTraceFormat, AgentTraceFormat
from utils.cgroup_info import get_container_id


@features.trace_data_integrity
class Test_TraceUniqueness:
    """All trace ids are uniques"""

    def test_trace_ids(self):
        interfaces.library.assert_trace_id_uniqueness()


@rfc("https://github.com/DataDog/architecture/blob/master/rfcs/apm/integrations/submitting-traces-to-agent/rfc.md")
@features.trace_data_integrity
class Test_TraceHeaders:
    """All required headers are present in all traces submitted to the agent"""

    def test_traces_header_present(self):
        """Verify that headers described in RFC are present in traces submitted to the agent"""

        request_headers = (
            "datadog-meta-tracer-version",
            "datadog-meta-lang",
            "datadog-meta-lang-interpreter",
            "datadog-meta-lang-version",
            "x-datadog-trace-count",
        )

        def check_condition(data: dict):
            # if there is not trace, don't check anything
            return len(data["request"]["content"]) != 0

        interfaces.library.assert_headers_presence(
            r"/v[0-9]+\.[0-9]+/traces", request_headers=request_headers, check_condition=check_condition
        )

    def test_trace_header_diagnostic_check(self):
        """x-datadog-diagnostic-check header is present iif content is empty"""

        def validator(data: dict):
            request_headers = {h[0].lower() for h in data["request"]["headers"]}
            if "x-datadog-diagnostic-check" in request_headers and _trace_count(data) != 0:
                raise ValueError("Tracer sent a dignostic request with traces in it")

        interfaces.library.validate_all_traces(validator=validator, allow_no_trace=True)

    def test_trace_header_count_match(self):
        """X-Datadog-Trace-Count header value is right in all traces submitted to the agent"""

        def validator(data: dict):
            for header, value in data["request"]["headers"]:
                if header.lower() == "x-datadog-trace-count":
                    try:
                        trace_count = int(value)
                    except ValueError as e:
                        raise ValueError(f"'x-datadog-trace-count' request header is not an integer: {value}") from e

                    if trace_count != _trace_count(data):
                        raise ValueError("x-datadog-trace-count request header didn't match the number of traces")

        interfaces.library.validate_all_traces(validator=validator, allow_no_trace=True)

    def setup_trace_header_container_tags(self):
        self.r = weblog.get("/read_file", params={"file": "/proc/self/cgroup"})

    def test_trace_header_container_tags(self):
        """Datadog-Container-ID header value is right in all traces submitted to the agent"""

        assert self.r.status_code == 200
        infos = self.r.text.split("\n")

        logger.info(f"cgroup: file content is {infos}")

        weblog_container_id = get_container_id(infos)
        logger.info(f"cgroup: weblog container id is {weblog_container_id}")

        def validator(data: dict):
            if _empty_request(data):
                # RFC states "Once container ID is stored locally in the tracer,
                # it must be sent to the Agent every time traces are sent."
                #
                # In case of PHP and Go, when requests with _empty content body_ are sent to /traces endpoint,
                # Datadog-Container-ID header is not present. However this is a non-issue, because there are anyway no
                # traces to which container tags could be attached.
                #
                # When the first /traces request with non-empty content body is sent, Datadog-Container-ID header is
                # present, like it would be expected.
                #
                # Thus ignore all /traces requests that have empty body, we should not require
                # Datadog-Container-ID header in this case.
                return

            request_headers = {h[0].lower(): h[1] for h in data["request"]["headers"]}

            if weblog_container_id is not None:
                if "datadog-container-id" not in request_headers:
                    raise ValueError(f"Datadog-Container-ID header is missing in request {data['log_filename']}")

                if request_headers["datadog-container-id"] != weblog_container_id:
                    raise ValueError(
                        f"Expected Datadog-Container-ID header to be {weblog_container_id}, "
                        f"but got {request_headers['datadog-container-id']} "
                        f"in request {data['log_filename']}"
                    )

        interfaces.library.validate_all_traces(validator, allow_no_trace=True)


class BaseLibraryHeaders:
    """Misc test around headers sent by libraries"""

    def test_datadog_container_id(self):
        """Datadog-Container-ID header is not empty if present"""

        def validator(data: dict):
            for header, value in data["request"]["headers"]:
                if header.lower() == "datadog-container-id":
                    assert value, "Datadog-Container-ID header is empty"

        interfaces.library.validate_all(validator, allow_no_data=True)

    def test_datadog_entity_id(self):
        """Datadog-Entity-ID header is present and respect the in-<digits> format"""

        def validator(data: dict):
            if _empty_request(data):
                # Go sends an empty request content to /traces endpoint.
                # This is a non-issue, because there are no traces to which container tags could be attached.
                return
            if data["path"] in ("/info", "/v0.7/config"):
                # Those endpoints don't require Datadog-Entity-ID header, so skip them
                return
            request_headers = {h[0].lower(): h[1] for h in data["request"]["headers"]}
            if "datadog-entity-id" not in request_headers:
                raise ValueError(f"Datadog-Entity-ID header is missing in request {data['log_filename']}")
            val = request_headers["datadog-entity-id"]
            if val.startswith("in-"):
                assert val[3:].isdigit(), f"Datadog-Entity-ID header value {val} doesn't end with digits"
            elif val.startswith("ci-"):
                assert all(c in string.hexdigits for c in val[3:]), (
                    f"Datadog-Entity-ID header value {val} doesn't end with hex digits"
                )
            # The cid prefix is deprecated and will be removed in a future version of the agent
            elif val.startswith("cid-"):
                assert all(c in string.hexdigits for c in val[4:]), (
                    f"Datadog-Entity-ID header value {val} doesn't end with hex digits"
                )
            else:
                raise ValueError(
                    f"Datadog-Entity-ID header value {val} doesn't start with either 'in-', 'ci-' or 'cid-'"
                )

        interfaces.library.validate_all(validator, allow_no_data=True)

    def test_datadog_external_env(self):
        """Datadog-External-Env header if present is in the {prefix}-{value},... format"""

        def validator(data: dict):
            # Only test this when the path ens in /traces
            if not data["path"].endswith("/traces"):
                return
            if _empty_request(data):
                # Go sends an empty request content to /traces endpoint.
                # This is a non-issue, because there are no traces to which container tags could be attached.
                return
            request_headers = {h[0].lower(): h[1] for h in data["request"]["headers"]}
            if "datadog-external-env" not in request_headers:
                raise ValueError(f"Datadog-External-ID header is missing in request {data['log_filename']}")
            value = request_headers["datadog-external-env"]
            items = value.split(",")
            for item in items:
                assert item[2] == "-", (
                    f"Datadog-External-Env item {item} is not using in the format {{prefix}}-{{value}}"
                )

        interfaces.library.validate_all(validator, allow_no_data=True)

    # we are not using dev agent, so activate this to see if it fails
    # @flaky(context.agent_version > "7.62.2", reason="APMSP-1791")
    def test_headers(self):
        """All required headers are present in all requests sent by the agent"""
        interfaces.library.assert_response_header(
            path_filters=interfaces.library.trace_paths,
            header_name_pattern="content-type",
            header_value_pattern="application/json",
        )

    def test_traces_coherence(self):
        """Agent does not like incoherent data. Check that no incoherent data are coming from the tracer"""

        for data, trace in interfaces.library.get_traces():
            assert data["response"]["status_code"] == 200
            trace_id = trace.trace_id_as_int
            assert isinstance(trace_id, int)
            assert trace_id > 0

            if trace.format in (LibraryTraceFormat.v04, LibraryTraceFormat.v05):
                for span in trace:
                    assert span.raw_span["trace_id"] == trace_id


@features.trace_data_integrity
class Test_LibraryHeaders(BaseLibraryHeaders):
    """Misc test around headers sent by libraries"""


@features.efficient_trace_payload
@scenarios.apm_tracing_efficient_payload
class Test_LibraryHeaders_V1(BaseLibraryHeaders):
    """Same checks as Test_LibraryHeaders, on a tracer sending V1 (/v1.0/traces) trace payloads"""

    def test_v1_traces_accepted(self):
        """The agent accepts every V1 trace payload, and at least one carries trace chunks

        Without it, the inherited checks could pass on V1 requests the agent rejected,
        whose content is not decoded
        """

        requests = list(interfaces.library.get_data("/v1.0/traces"))
        rejected = [data["log_filename"] for data in requests if data["response"]["status_code"] != 200]
        assert not rejected, f"The agent rejected V1 trace payloads: {rejected}"
        assert any(_trace_count(data) > 0 for data in requests), "No V1 trace payload with trace chunks was sent"

    def test_v1_traces_follow_spec(self):
        """V1 trace payloads break no rule of the V1 spec

        The proxy records the violations it finds while decoding, in the ``v1_violations`` field of the request.
        The agent does not reject all of them, e.g. a trace ID that is not 16 bytes long.
        """

        requests = list(interfaces.library.get_data("/v1.0/traces"))
        assert requests, "No V1 trace payload was sent"

        violations = [
            f"{data['log_filename']}: {violation['rule']} at {violation['path']}: {violation['message']}"
            for data in requests
            for violation in data["request"].get("v1_violations", [])
        ]
        assert not violations, "Library sent V1 trace payloads breaking the V1 spec:\n" + "\n".join(violations)


@features.trace_data_integrity
class Test_ValidUTF8:
    """All strings sent by the library are valid UTF-8

    The agent repairs invalid UTF-8 (replacing it by U+FFFD) only defensively: a tracer must never send it.
    The proxy records invalid UTF-8 it decodes (msgpack str, JSON text or lone surrogates)
    in the ``invalid_utf8`` field of the message.
    """

    def test_library_payloads(self):
        errors = [
            f"{data['log_filename']} ({data['path']}): {error}"
            for data in interfaces.library.get_data()
            for error in data["request"].get("invalid_utf8", [])
        ]

        assert not errors, "Library sent invalid UTF-8:\n" + "\n".join(errors)


@features.agent_data_integrity
@scenarios.sampling
@scenarios.default
class Test_Agent:
    @scenarios.default
    def test_agent_info_lists_v1_traces(self):
        """Agent /info lists the /v1.0/traces endpoint, so tracers can opt in to the efficient trace payload"""

        # The agent healthcheck is a request to /info, its output is the /info response
        with open(scenarios.default.agent_container.healthcheck_log_file, encoding="utf-8") as f:
            info = json.load(f)

        assert "/v1.0/traces" in info["endpoints"], f"/v1.0/traces is missing from /info endpoints {info['endpoints']}"

    def test_agent_do_not_drop_traces(self):
        """Agent does not drop traces"""

        # get list of trace ids reported by the agent
        trace_ids_reported_by_agent = set[int]()
        for _, chunk in interfaces.mocked_backend.get_traces():
            if chunk.format == AgentTraceFormat.efficient_trace_payload_format:
                # the chunk TraceID is a hex encoded string like "0x69274AA50000000068F1C3D5F2D1A9B0"
                # We need to convert it to an integer taking only the lower 64 bits
                # Note that this ignores the upper 64 bits, but this is fine for just verifying that the trace is reported for our test
                trace_id = chunk.trace_id_as_int
                trace_ids_reported_by_agent.add(trace_id)
            elif chunk.format == AgentTraceFormat.legacy:
                trace_ids_reported_by_agent.add(chunk.trace_id_as_int)

        def get_span_with_sampling_data(trace: DataDogLibraryTrace):
            # The root span is not necessarily the span wherein the sampling priority can be found.
            # If present, the root will take precedence, and otherwise the first span with the
            # sampling priority tag will be returned. This is the same logic found on the trace-agent.
            span_with_sampling_data = None
            for span in trace:
                if span.get_sampling_priority() is not None:
                    if span.get("parent_id") in (0, None):
                        return span
                    elif span_with_sampling_data is None:
                        span_with_sampling_data = span

            return span_with_sampling_data

        all_traces_are_reported = True
        trace_ids_reported_by_tracer = set()
        # check that all traces reported by the tracer are also reported by the agent
        for data, trace in interfaces.library.get_traces():
            span = get_span_with_sampling_data(trace)
            if not span:
                continue

            sampling_priority = span.get_sampling_priority()
            if sampling_priority in (SamplingPriority.AUTO_KEEP, SamplingPriority.USER_KEEP):
                trace_ids_reported_by_tracer.add(trace.trace_id_as_int)
                if trace.trace_id_as_int not in trace_ids_reported_by_agent:
                    logger.error(f"Trace {trace.trace_id_as_int} has not been reported ({data['log_filename']})")
                    all_traces_are_reported = False
                else:
                    logger.debug(f"Trace {trace.trace_id_as_int} has been reported ({data['log_filename']})")

        if not all_traces_are_reported:
            logger.info(f"Tracer reported {len(trace_ids_reported_by_tracer)} traces")
            logger.info(f"Agent reported {len(trace_ids_reported_by_agent)} traces")
            raise ValueError("Some traces have not been reported by the agent. See logs for more details")


def _trace_count(data: dict[str, Any]) -> int:
    """Number of traces in a /traces request: v1.0 payloads carry them as chunks"""
    content = data["request"]["content"]
    if data["path"] == "/v1.0/traces":
        return len(content.get("chunks") or [])
    return len(content)


def _empty_request(data: dict):
    if "content" not in data["request"] or not data["request"]["content"]:
        return True
    # a V1 payload is a map even when it carries no trace
    return data["path"] == "/v1.0/traces" and _trace_count(data) == 0

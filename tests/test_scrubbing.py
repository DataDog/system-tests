# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2022 Datadog, Inc.

from collections.abc import Callable
import re

from utils import interfaces, rfc, weblog, features, scenarios, logger
from utils.dd_types import DataDogLibraryTrace


def validate_no_leak(needle: str, whitelist_pattern: str | None = None) -> Callable[[dict], None]:
    whitelist = re.compile(whitelist_pattern) if whitelist_pattern is not None else None

    def crawler(data: dict | list | tuple | str | float | bool | None) -> None:  # noqa: FBT001
        if isinstance(data, str):
            if whitelist is not None and not whitelist.match(data):
                assert needle not in data
        elif isinstance(data, (list, tuple)):
            for value in data:
                crawler(value)
        elif isinstance(data, dict):
            for key, value in data.items():
                assert needle not in key
                crawler(value)
        elif isinstance(data, (int, float, bool)) or data is None:
            pass

    return crawler


@rfc("https://datadoghq.atlassian.net/wiki/spaces/APS/pages/2490990623/QueryString+-+Sensitive+Data+Obfuscation")
@features.library_scrubbing
@scenarios.default
class Test_UrlQuery:
    """PII values in query parameter are all removed"""

    def setup_main(self):
        self.requests = [
            weblog.get("/", params={"pass": "leak-url-main-v1", "key2": "val2", "key3": "val3"}),
            weblog.get("/", params={"key1": "val1", "public_key": "leak-url-main-v2", "key3": "val3"}),
            weblog.get("/", params={"key1": "val1", "key2": "val2", "token": "leak-url-main-v3"}),
            weblog.get("/", params={"json": '{"sign":"leak-url-main-v4"}'}),
        ]

    def test_main(self):
        interfaces.library.validate_all(validate_no_leak("leak-url-main"), allow_no_data=True)
        agent_traces = [trace for req in self.requests for _, trace in interfaces.mocked_backend.get_traces(req)]
        assert agent_traces, "Expected trace-agent to forward scrubbed URL query traces to mocked_backend"
        for trace in agent_traces:
            for span in trace.spans:
                assert "leak-url-main" not in (span.get_tag("http.url") or "")
        interfaces.mocked_backend.validate_all(validate_no_leak("leak-url-main"), allow_no_data=True)

    def setup_multiple_matching_substring(self):
        self.r_multiple = weblog.get(
            "/",
            params={
                "token": "leak-url-multiple-v1",
                "key1": "val1",
                "key2": "val2",
                "pass": "leak-url-multiple-v2",
                "public_key": "leak-url-multiple-v3",
                "key3": "val3",
                "json": '{"sign":"leak-url-multiple-v4"}',
            },
        )

    def test_multiple_matching_substring(self):
        interfaces.library.validate_all(validate_no_leak("leak-url-multiple"), allow_no_data=True)
        agent_traces = [trace for _, trace in interfaces.mocked_backend.get_traces(self.r_multiple)]
        assert agent_traces, "Expected trace-agent to forward scrubbed URL query trace to mocked_backend"
        for trace in agent_traces:
            for span in trace.spans:
                assert "leak-url-multiple" not in (span.get_tag("http.url") or "")
        interfaces.mocked_backend.validate_all(validate_no_leak("leak-url-multiple"), allow_no_data=True)


@features.library_scrubbing
class Test_UrlField:
    """PII in url field is removed on client HTTP calls"""

    def setup_main(self):
        # This is done against agent:8127 which will return error 404.
        # That is expected, since we will only check the HTTP client call made
        # from weblog's /make_distant_call endpoint.
        url = "http://leak-name-url:leak-password-url@agent:8127/"
        self.r = weblog.get("/make_distant_call", params={"url": url})

    def test_main(self):
        """Check that not data is leaked"""
        assert self.r.status_code == 200

        def validate_report(trace: DataDogLibraryTrace):
            for span in trace:
                if span.get("type") == "http":
                    logger.info(f"span found: {span}")
                    return "agent:8127" in span["meta"]["http.url"]

            return False

        # check that the distant call is reported
        interfaces.library.validate_one_trace(self.r, validate_report)

        # the initial request contains leak-password-url is reported, but it's not the issue
        # we whitelist this value
        whitelist_pattern = (
            r"(http://[a-z0-9\.]+:7777/make_distant_call\?)?"
            r"url=http%3A%2F%2Fleak-name-url%3Aleak-password-url%40agent%3A8127"
        )

        interfaces.library.validate_all(validate_no_leak("leak-password-url", whitelist_pattern), allow_no_data=True)
        interfaces.library.validate_all(validate_no_leak("leak-name-url", whitelist_pattern), allow_no_data=True)

        assert any(
            span.get_span_type() == "http" and "agent:8127" in (span.get_tag("http.url") or "")
            for _, trace in interfaces.mocked_backend.get_traces(self.r)
            for span in trace.spans
        ), "Expected trace-agent to forward the scrubbed HTTP client span to mocked_backend"
        interfaces.mocked_backend.validate_all(
            validate_no_leak("leak-password-url", whitelist_pattern), allow_no_data=True
        )
        interfaces.mocked_backend.validate_all(validate_no_leak("leak-name-url", whitelist_pattern), allow_no_data=True)


@features.library_scrubbing
@scenarios.default
class Test_EnvVar:
    """Environnement variables are not leaked"""

    def test_library(self):
        assert scenarios.default.weblog_container.environment.get("SOME_SECRET_ENV") == "leaked-env-var"
        interfaces.library.validate_all(validate_no_leak("leaked-env-var"), allow_no_data=True)

    def test_agent(self):
        assert scenarios.default.agent_container.environment.get("SOME_SECRET_ENV") == "leaked-env-var"
        interfaces.mocked_backend.validate_all(validate_no_leak("leaked-env-var"), allow_no_data=True)

    def test_logs(self):
        interfaces.library_stdout.assert_absence("leaked-env-var")
        interfaces.library_dotnet_managed.assert_absence("leaked-env-var")
        interfaces.library_java_tracer.assert_absence("leaked-env-var")
        interfaces.agent_stdout.assert_absence("leaked-env-var")

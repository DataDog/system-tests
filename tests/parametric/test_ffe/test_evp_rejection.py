"""Companion regression coverage for dd-trace-dotnet#10117 on the Agent EVP route.

Each parameter owns a fresh SDK and test agent. 407 is an HTTP response-handler
case, not an HTTPS CONNECT proxy-authentication test. Direct intake remains covered
by the SDK transport tests. See README.evp-rejection.md for activation and execution.
"""

import io
import tarfile
import time
from collections.abc import Callable

from tests.ffe.utils.fixtures import make_ufc_fixture
from tests.parametric.conftest import APMLibrary
from tests.parametric.test_ffe.evp_rejection import (
    INTAKE_PATHS,
    assert_credential_diagnostics,
    evp_error_telemetry,
)
from tests.parametric.test_ffe.utils import ffe_events_from_requests
from utils import TestAgentAPI, features, pytest, scenarios

LOG_DIRECTORY = "/parametric-tracer-logs"
FLAG = "evp-rejection-flag"


def _wait_for(condition: Callable[[], bool], description: str, *, timeout: float = 35) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, f"Timed out waiting for {description}"
        time.sleep(0.1)


def _env(rate: int) -> dict[str, str]:
    return {
        "DD_EXPERIMENTAL_FLAGGING_PROVIDER_ENABLED": "true",
        "DD_FEATURE_FLAGS_ENABLED": "true",
        "DD_FEATURE_FLAGS_CONFIGURATION_SOURCE": "remote_config",
        "DD_REMOTE_CONFIG_POLL_INTERVAL_SECONDS": "0.2",
        "DD_TRACE_DEBUG": "true",
        "DD_TRACE_LOGGING_RATE": str(rate),
        "DD_TRACE_LOG_DIRECTORY": LOG_DIRECTORY,
        "DD_TELEMETRY_HEARTBEAT_INTERVAL": "1",
    }


def _start(test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
    # Supply RC before /ffe/start, which waits for its first configuration on .NET.
    test_agent.set_remote_config(
        path="datadog/2/FFE_FLAGS/evp-rejection/config", payload=make_ufc_fixture(FLAG), version=1
    )
    assert test_library.ffe_start(), "Failed to initialize the provider"


def _managed_logs(test_library: APMLibrary) -> str:
    # Docker's archive API works after graceful stop; exec does not. Read the
    # final managed files so the last response/shutdown cannot race the snapshot.
    chunks, _ = test_library.container.get_archive(LOG_DIRECTORY)
    with tarfile.open(fileobj=io.BytesIO(b"".join(chunks))) as archive:
        logs = []
        for member in archive.getmembers():
            if member.isfile() and member.name.rsplit("/", 1)[-1].startswith("dotnet-tracer-managed"):
                stream = archive.extractfile(member)
                assert stream is not None
                logs.append(stream.read().decode("utf-8"))
    assert logs, "No managed tracer log files were captured"
    return "\n".join(logs)


def _evaluate(test_library: APMLibrary, subject: str) -> None:
    result = test_library.ffe_evaluate(
        flag=FLAG, variation_type="STRING", default_value="caller-default", targeting_key=subject
    )
    assert result["value"] == "on-value", result
    assert result.get("errorCode") in (None, ""), result


def _wait_for_subject(test_agent: TestAgentAPI, subject: str) -> None:
    def captured() -> bool:
        events = ffe_events_from_requests(test_agent.requests(), flag=FLAG, targeting_key=subject)
        return bool(events["EXPOSURE"] and events["EVALUATION"])

    _wait_for(captured, f"both EVP signals for {subject}")


def _stop_and_check_delivery(test_agent: TestAgentAPI, test_library: APMLibrary, subjects: list[str]) -> None:
    # The .NET entrypoint execs the app, so Docker's SIGTERM runs graceful SDK
    # shutdown. A captured app-closing is required: a forced kill cannot pass.
    test_library.container.stop(timeout=30)
    test_agent.wait_for_telemetry_event("app-closing", wait_loops=3500)
    requests = test_agent.requests()
    for subject in subjects:
        events = ffe_events_from_requests(requests, flag=FLAG, targeting_key=subject)
        assert len(events["EXPOSURE"]) == 1, events
        assert sum(event["evaluation_count"] for event in events["EVALUATION"]) == 1, events
    for path in INTAKE_PATHS:
        assert sum(request["url"].split("?", 1)[0].endswith(path) for request in requests) == len(subjects), requests


@scenarios.parametric
@features.feature_flags_evp_flagevaluation
class Test_FFE_EVP_Credential_Rejection:
    @pytest.mark.parametrize("library_env", [_env(0), _env(60)], ids=["unlimited-logs", "rate-limited-logs"])
    @pytest.mark.parametrize(
        "agent_env,status",
        [
            ({"SYSTEM_TESTS_FFE_INTAKE": "true", "SYSTEM_TESTS_FFE_INTAKE_STATUS": str(status)}, status)
            for status in (401, 403, 407)
        ],
    )
    def test_warning_once_per_signal(
        self, test_agent: TestAgentAPI, test_library: APMLibrary, status: int, library_env: dict[str, str]
    ) -> None:
        _start(test_agent, test_library)
        # Separate subjects and flushes exercise a second failed batch per signal,
        # rather than exposure de-duplication or evaluation aggregation.
        for subject in ("first-batch", "second-batch"):
            _evaluate(test_library, subject)
            _wait_for_subject(test_agent, subject)
        _stop_and_check_delivery(test_agent, test_library, ["first-batch", "second-batch"])
        assert_credential_diagnostics(
            _managed_logs(test_library), status, require_debug=library_env["DD_TRACE_LOGGING_RATE"] == "0"
        )
        assert not evp_error_telemetry(test_agent.telemetry()), test_agent.telemetry()


@scenarios.parametric
@features.feature_flags_evp_flagevaluation
class Test_FFE_EVP_Payload_Rejection:
    @pytest.mark.parametrize("library_env", [_env(0)])
    @pytest.mark.parametrize(
        "agent_env,status,classification",
        [
            ({"SYSTEM_TESTS_FFE_INTAKE": "true", "SYSTEM_TESTS_FFE_INTAKE_STATUS": str(status)}, status, classification)
            for status, classification in ((400, "invalid"), (413, "too large"))
        ],
    )
    def test_payload_rejections_still_report_error_telemetry(
        self, test_agent: TestAgentAPI, test_library: APMLibrary, status: int, classification: str
    ) -> None:
        _start(test_agent, test_library)
        _evaluate(test_library, "payload-rejection")
        _wait_for_subject(test_agent, "payload-rejection")
        _stop_and_check_delivery(test_agent, test_library, ["payload-rejection"])
        errors = evp_error_telemetry(test_agent.telemetry())
        # Positive control for the credential case's negative telemetry assertion.
        assert any(
            "flagevaluation Agent request rejected" in error["message"]
            and classification in error["message"]
            and error["level"].upper() == "ERROR"
            for error in errors
        ), (status, errors)

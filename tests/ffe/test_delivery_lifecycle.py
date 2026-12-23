"""FFE configuration delivery across application boot and fork.

Rails calls `Datadog.configure` in an initializer and again after initialization, and
preloading servers fork workers after the library starts. Remote Configuration must start
once per serving process, and the flags provider must keep the configuration it receives.
"""

import json
import time

from utils import HttpResponse, features, interfaces, scenarios, weblog
from utils import remote_config as rc

from tests.ffe.utils.delivery_lifecycle import (
    FLAGS_CONFIG_PATH,
    evaluate_flag,
    first_poll_times,
    first_request_starts,
    header,
    rc_runtime_ids,
    request_runtime_ids,
    serving_runtime_id,
)
from tests.ffe.utils.fixtures import make_ufc_fixture

RC_PATH = "datadog/2/FFE_FLAGS"
FLAG_KEY = "test-flag"
UFC_FIXTURE_DATA = make_ufc_fixture(FLAG_KEY, variation_values={"on": "on", "off": "off"})
# SYSTEM_TESTS_PUMA_WORKERS in FEATURE_FLAGGING_AND_EXPERIMENTATION_PRELOAD
_PUMA_WORKERS = 2
# A worker starts Remote Configuration on its first request and needs a few seconds to
# acknowledge the flags, so the preload setup paces its evaluations up to a deadline.
_PRELOAD_DEADLINE_SECONDS = 30
_PRELOAD_EVALUATION_INTERVAL_SECONDS = 0.5


def _set_flags_config() -> None:
    rc.tracer_rc_state.reset().set_config(f"{RC_PATH}/delivery-lifecycle/config", UFC_FIXTURE_DATA).apply()


def _is_conditional_fetch(data: dict) -> bool:
    return data["path"] == FLAGS_CONFIG_PATH and header(data["request"]["headers"], "if-none-match") is not None


def _assert_only_serving_processes_poll() -> None:
    polling = rc_runtime_ids()
    assert polling, "No Remote Configuration request was captured"
    idle = polling - request_runtime_ids()
    assert not idle, f"Processes polled Remote Configuration without serving a request: {idle}"


@scenarios.feature_flagging_and_experimentation
@features.feature_flags_dynamic_evaluation
class Test_FFE_RC_Client_Lifecycle:
    """A Ruby process starts polling Remote Configuration only once it serves a request."""

    def setup_polling_starts_with_first_request(self) -> None:
        _set_flags_config()
        self.response = evaluate_flag(FLAG_KEY)

    def test_polling_starts_with_first_request(self) -> None:
        assert self.response.status_code == 200, self.response.text
        assert json.loads(self.response.text)["value"] == "on"

        # The poll timestamps below cannot tell an eager start apart when the first request
        # waits in Tie.boot for the first poll, so the weblog also reports the state at boot end.
        interfaces.library_stdout.assert_presence(r"SYSTEM_TESTS_RC_STARTED_AT_BOOT=false")
        interfaces.library_stdout.assert_absence(r"SYSTEM_TESTS_RC_STARTED_AT_BOOT=true")

        first_polls = first_poll_times()
        first_requests = first_request_starts()
        serving = first_polls.keys() & first_requests.keys()
        assert serving, f"No process both served a request and polled: {first_polls.keys()} / {first_requests.keys()}"
        # A client started during configuration polls before the first request, and Rails
        # replaces it when it configures the library again (dd-trace-rb#6814).
        for runtime_id in serving:
            assert first_polls[runtime_id] >= first_requests[runtime_id], (
                f"Runtime {runtime_id} polled at {first_polls[runtime_id]}, "
                f"before its first request started at {first_requests[runtime_id]}"
            )


@scenarios.feature_flagging_and_experimentation
@features.feature_flags_dynamic_evaluation
class Test_FFE_RC_Forked_Child:
    """A Ruby process forked by the application polls only once it serves a request."""

    def setup_forked_child_does_not_poll(self) -> None:
        self.response = weblog.get("/spawn_child", params={"sleep": 3, "crash": "false", "fork": "true"})

    def test_forked_child_does_not_poll(self) -> None:
        assert self.response.status_code == 200, self.response.text
        _assert_only_serving_processes_poll()


@scenarios.feature_flagging_and_experimentation_preload
@features.feature_flags_dynamic_evaluation
class Test_FFE_RC_Preforking_Server:
    """With a preloading Ruby server, the parent process never polls; workers poll once they serve requests."""

    def setup_only_serving_workers_poll(self) -> None:
        _set_flags_config()
        # The weblog's runtime-ID header only steers this loop toward every worker; the test
        # attributes each response from the library's own spans.
        self.responses: list[HttpResponse] = []
        workers_with_flags: set[str] = set()
        deadline = time.monotonic() + _PRELOAD_DEADLINE_SECONDS
        while len(workers_with_flags) < _PUMA_WORKERS and time.monotonic() < deadline:
            if self.responses:
                time.sleep(_PRELOAD_EVALUATION_INTERVAL_SECONDS)
            response = evaluate_flag(FLAG_KEY)
            self.responses.append(response)
            runtime_id = response.headers.get("x-system-tests-runtime-id")
            if response.status_code == 200 and runtime_id and json.loads(response.text)["value"] == "on":
                workers_with_flags.add(runtime_id)

    def test_only_serving_workers_poll(self) -> None:
        interfaces.library_stdout.assert_presence(r"SYSTEM_TESTS_RC_STARTED_AT_BOOT=false")
        interfaces.library_stdout.assert_absence(r"SYSTEM_TESTS_RC_STARTED_AT_BOOT=true")

        # A worker that starts Remote Configuration on its first request may answer it with the default.
        values_by_worker: dict[str, list[str]] = {}
        for response in self.responses:
            assert response.status_code == 200, response.text
            runtime_id = serving_runtime_id(response)
            assert runtime_id, f"No rack.request span for evaluation {response.get_rid()}"
            values_by_worker.setdefault(runtime_id, []).append(json.loads(response.text)["value"])
        assert len(values_by_worker) == _PUMA_WORKERS, f"Evaluations did not reach every worker: {values_by_worker}"
        for runtime_id, values in values_by_worker.items():
            assert "on" in values, f"Worker {runtime_id} never received the configuration: {values}"

        first_polls = first_poll_times()
        first_requests = first_request_starts()
        for runtime_id in values_by_worker:
            assert runtime_id in first_polls, f"Worker {runtime_id} never polled Remote Configuration"
            assert first_polls[runtime_id] >= first_requests[runtime_id], (
                f"Worker {runtime_id} polled at {first_polls[runtime_id]}, "
                f"before its first request started at {first_requests[runtime_id]}"
            )
        _assert_only_serving_processes_poll()


@scenarios.feature_flagging_and_experimentation_agentless
@features.feature_flags_agentless
class Test_FFE_Agentless_Delivery_Lifecycle:
    """Agentless delivery fetches the full configuration once per process."""

    def setup_one_full_fetch(self) -> None:
        self.response = evaluate_flag("empty-targeting-key-flag")
        # A revalidation shows which validator the process kept across Rails' second configure.
        interfaces.mocked_backend.wait_for(_is_conditional_fetch, timeout=10)

    def test_one_full_fetch(self) -> None:
        assert self.response.status_code == 200, self.response.text
        assert json.loads(self.response.text)["value"] == "on-value"

        fetches = list(interfaces.mocked_backend.get_data(path_filters=FLAGS_CONFIG_PATH))
        assert fetches, "The library never fetched the flags configuration"
        unconditional = [
            data
            for data in fetches
            if not any(name.lower() == "if-none-match" for name, _ in data["request"]["headers"])
        ]
        assert len(unconditional) == 1, (
            f"{len(unconditional)} fetches without If-None-Match: {[data['log_filename'] for data in unconditional]}"
        )

        etag = header(unconditional[0]["response"]["headers"], "etag")
        assert etag, f"The full fetch {unconditional[0]['log_filename']} returned no ETag"
        conditional = [data for data in fetches if data not in unconditional]
        assert conditional, "The library never revalidated the flags configuration"
        for data in conditional:
            validator = header(data["request"]["headers"], "if-none-match")
            assert validator == etag, f"{data['log_filename']} sent If-None-Match {validator}, expected {etag}"

    def setup_provider_survives_boot(self) -> None:
        self.setup_one_full_fetch()
        self.events_response = weblog.get("/ffe/provider-events")

    def test_provider_survives_boot(self) -> None:
        # The evaluation alone cannot tell: a provider that went stale or failed while
        # Rails configured the library again recovers before this request.
        assert self.response.status_code == 200, self.response.text
        assert self.events_response.status_code == 200, self.events_response.text
        events = json.loads(self.events_response.text)["events"]
        types = [event["type"] for event in events]
        assert types == ["PROVIDER_READY"], f"Unexpected provider lifecycle events: {events}"

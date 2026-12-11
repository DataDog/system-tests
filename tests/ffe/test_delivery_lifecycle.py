"""FFE configuration delivery across application boot and fork.

Rails calls `Datadog.configure` in an initializer and again after initialization, and
preloading servers fork workers after the library starts. Remote Configuration must start
once per serving process, and the flags provider must keep the configuration it receives.
"""

import json
from collections import defaultdict
from itertools import pairwise
from typing import Any

from utils import features, interfaces, scenarios, weblog
from utils import remote_config as rc

from tests.ffe.utils.delivery_lifecycle import (
    FLAGS_CONFIG_PATH,
    RC_CONFIG_PATH,
    evaluate_flag,
    rc_runtime_ids,
    request_runtime_ids,
)
from tests.ffe.utils.fixtures import make_ufc_fixture

RC_PATH = "datadog/2/FFE_FLAGS"
FLAG_KEY = "test-flag"
UFC_FIXTURE_DATA = make_ufc_fixture(FLAG_KEY, variation_values={"on": "on", "off": "off"})


def _set_flags_config() -> None:
    rc.tracer_rc_state.reset().set_config(f"{RC_PATH}/delivery-lifecycle/config", UFC_FIXTURE_DATA).apply()


def _assert_only_serving_processes_poll() -> None:
    polling = rc_runtime_ids()
    assert polling, "No Remote Configuration request was captured"
    idle = polling - request_runtime_ids()
    assert not idle, f"Processes polled Remote Configuration without serving a request: {idle}"


@scenarios.feature_flagging_and_experimentation
@features.feature_flags_dynamic_evaluation
class Test_FFE_RC_Client_Lifecycle:
    """Each process polls Remote Configuration with one client."""

    def setup_one_client_per_process(self) -> None:
        _set_flags_config()
        self.response = evaluate_flag(FLAG_KEY)

    def test_one_client_per_process(self) -> None:
        assert self.response.status_code == 200, self.response.text
        assert json.loads(self.response.text)["value"] == "on"

        requests_by_runtime: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for data in interfaces.library.get_data(path_filters=RC_CONFIG_PATH):
            runtime_id = data["request"]["content"]["client"]["client_tracer"]["runtime_id"]
            requests_by_runtime[runtime_id].append(data)

        assert requests_by_runtime, "No Remote Configuration request was captured"
        # The library replaces its client after a failed sync, and other tests of this scenario
        # make the agent fail, so a new client is allowed only after an unsuccessful response.
        for runtime_id, requests in requests_by_runtime.items():
            for previous, current in pairwise(requests):
                previous_id = previous["request"]["content"]["client"]["id"]
                current_id = current["request"]["content"]["client"]["id"]
                if current_id != previous_id:
                    assert previous["response"]["status_code"] != 200, (
                        f"Runtime {runtime_id} switched client {previous_id} -> {current_id} after a successful sync "
                        f"({previous['log_filename']} -> {current['log_filename']})"
                    )

        # Ruby reports a provider that lost its client during boot with this message.
        interfaces.library_stdout.assert_absence(r"stopped before configuration arrived")


@scenarios.feature_flagging_and_experimentation
@features.feature_flags_dynamic_evaluation
class Test_FFE_RC_Forked_Child:
    """A process forked by the application polls only once it serves a request."""

    def setup_forked_child_does_not_poll(self) -> None:
        self.response = weblog.get("/spawn_child", params={"sleep": 3, "crash": "false", "fork": "true"})

    def test_forked_child_does_not_poll(self) -> None:
        assert self.response.status_code == 200, self.response.text
        _assert_only_serving_processes_poll()


@scenarios.feature_flagging_and_experimentation_preload
@features.feature_flags_dynamic_evaluation
class Test_FFE_RC_Preforking_Server:
    """With a preloading server, the parent process never polls; workers poll once they serve requests."""

    def setup_only_serving_workers_poll(self) -> None:
        _set_flags_config()
        self.responses = [evaluate_flag(FLAG_KEY) for _ in range(6)]

    def test_only_serving_workers_poll(self) -> None:
        # A worker that starts Remote Configuration on its first request may answer it with the default.
        values = []
        for response in self.responses:
            assert response.status_code == 200, response.text
            values.append(json.loads(response.text)["value"])
        assert "on" in values, f"No evaluation received the configuration: {values}"
        _assert_only_serving_processes_poll()


@scenarios.feature_flagging_and_experimentation_agentless
@features.feature_flags_agentless
class Test_FFE_Agentless_Delivery_Lifecycle:
    """Agentless delivery fetches the full configuration once per process."""

    def setup_one_full_fetch(self) -> None:
        self.response = evaluate_flag("empty-targeting-key-flag")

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

    def setup_provider_survives_boot(self) -> None:
        self.setup_one_full_fetch()

    def test_provider_survives_boot(self) -> None:
        assert self.response.status_code == 200, self.response.text
        assert json.loads(self.response.text)["value"] == "on-value"
        interfaces.library_stdout.assert_absence(r"stopped before configuration arrived")
        interfaces.library_stdout.assert_absence(r"provider emitted PROVIDER_STALE")

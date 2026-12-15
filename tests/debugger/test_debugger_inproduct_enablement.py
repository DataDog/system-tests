# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2021 Datadog, Inc.

from collections.abc import Callable
import tests.debugger.utils as debugger
from utils import context, features, interfaces, logger, remote_config, scenarios, slow, HttpResponse
from utils.dd_types import DataDogAgentSpan
import json
import time

TIMEOUT = 5
DEFAULT_ENVVARS = {
    "DD_REMOTE_CONFIG_POLL_INTERVAL_SECONDS": "0.2",
}
LOG_PROBE_TEMPLATE = """
{
    "version": 0,
    "where": {
        "typeName": null,
        "sourceFile": "ACTUAL_SOURCE_FILE",
        "lines": ["20"]
    }
}
"""


@features.debugger_inproduct_enablement
@scenarios.debugger_inproduct_enablement
class Test_Debugger_InProduct_Enablement_Dynamic_Instrumentation(debugger.BaseDebuggerTest):
    ############ dynamic instrumentation ############
    def setup_inproduct_enablement_di(self):
        def _send_config(*, enabled: bool | None = None, reset: bool = True):
            probe = json.loads(LOG_PROBE_TEMPLATE)
            probe["id"] = debugger.generate_probe_id("log")
            self.set_probes([probe])

            self.send_rc_apm_tracing_and_probes(dynamic_instrumentation_enabled=enabled, reset=reset)
            self.send_weblog_request("/debugger/log")

        self.initialize_weblog_remote_config()
        self.weblog_responses = []
        self.rc_states = []

        _send_config()
        self.di_initial_disabled = not self.wait_for_all_probes(statuses=["EMITTING"], timeout=TIMEOUT)

        _send_config(enabled=True, reset=False)
        self.di_explicit_enabled = self.wait_for_all_probes(statuses=["EMITTING"], timeout=TIMEOUT)

        _send_config(reset=False)
        self.di_empty_config = self.wait_for_all_probes(statuses=["EMITTING"], timeout=TIMEOUT)

        _send_config(enabled=False, reset=False)
        self.di_explicit_disabled = not self.wait_for_all_probes(statuses=["EMITTING"], timeout=TIMEOUT)

    def test_inproduct_enablement_di(self):
        self.assert_rc_state_not_error()
        self.assert_all_weblog_responses_ok()

        assert self.di_initial_disabled, "Expected probes to not be emitting when dynamic instrumentation was disabled"
        assert self.di_explicit_enabled, "Expected probes to be emitting after enabling dynamic instrumentation"
        assert self.di_empty_config, "Expected probes to continue emitting with empty config"
        assert self.di_explicit_disabled, "Expected probes to stop emitting after explicit disable"

    def setup_inproduct_enablement_dynamic_instrumentation_apm_multiconfig(self):
        def _send_config(
            *,
            enabled: bool | None = None,
            service_name: str = "weblog",
            env: str = "system-tests",
            reset: bool = True,
        ):
            probe = json.loads(LOG_PROBE_TEMPLATE)
            probe["id"] = debugger.generate_probe_id("log")
            self.set_probes([probe])

            self.send_rc_apm_tracing_and_probes_multiconfig(
                dynamic_instrumentation_enabled=enabled, service_name=service_name, env=env, reset=reset
            )
            self.send_weblog_request("/debugger/log", reset=False)

        self.start_time = int(time.time() * 1000)
        self.initialize_weblog_remote_config()
        self.weblog_responses = []
        self.rc_states = []

        # Wildcard service/env, DI=false -> probes not emitting
        _send_config(enabled=False, service_name="*", env="*")
        self.di_multiconfig_initial_disabled = not self.wait_for_all_probes(statuses=["EMITTING"], timeout=TIMEOUT)

        # Wildcard service/env, DI=true -> probes emitting. Replaces the org-wide false:
        # equal-priority configs with different values resolve by the random config-id tie-break.
        _send_config(enabled=True, service_name="*", env="*")
        self.di_multiconfig_enabled = self.wait_for_all_probes(statuses=["EMITTING"], timeout=TIMEOUT)

        # Weblog service/env, DI=false -> probes stop (most-specific wins)
        _send_config(enabled=False, service_name="weblog", env="system-tests", reset=False)
        self.di_multiconfig_disabled_by_service = not self.wait_for_all_probes(statuses=["EMITTING"], timeout=TIMEOUT)

        # Wildcard service/env, DI=true -> still disabled (service+env false wins over org-wide true)
        _send_config(enabled=True, service_name="*", env="*", reset=False)
        self.di_multiconfig_still_disabled = not self.wait_for_all_probes(statuses=["EMITTING"], timeout=TIMEOUT)

    @slow
    def test_inproduct_enablement_dynamic_instrumentation_apm_multiconfig(self):
        self.assert_rc_state_not_error()
        self.assert_all_weblog_responses_ok()

        assert self.di_multiconfig_initial_disabled, (
            "Expected probes to not emit when DI is disabled by the wildcard config"
        )
        assert self.di_multiconfig_enabled, "Expected probes to emit after enabling DI via the wildcard config"
        assert self.di_multiconfig_disabled_by_service, (
            "Expected probes to stop after the service+env config disables DI"
        )
        assert self.di_multiconfig_still_disabled, (
            "Expected probes to stay disabled with the service+env false overriding the wildcard true"
        )


@features.debugger_inproduct_enablement
@scenarios.debugger_inproduct_enablement
class Test_Debugger_InProduct_Enablement_Exception_Replay(debugger.BaseDebuggerTest):
    ############ exception replay ############
    _max_retries = 2

    def _send_config(
        self,
        service_name: str = "weblog",
        env: str = "system-tests",
        *,
        enabled: bool | None = None,
        reset: bool = True,
    ):
        self.send_rc_apm_tracing(exception_replay_enabled=enabled, service_name=service_name, env=env, reset=reset)

    def _wait_for_exception_snapshot_received(self, request_path: str, exception_message: str):
        self.weblog_responses = []

        retries = 0
        snapshot_found = False

        while not snapshot_found and retries < self._max_retries:
            logger.debug(f"Waiting for snapshot, retry #{retries}")

            self.send_weblog_request(request_path, reset=False)
            snapshot_found = self.wait_for_all_snapshots(exception_message, TIMEOUT)

            retries += 1

        return snapshot_found

    def setup_inproduct_enablement_exception_replay(self):
        self.start_time = int(time.time() * 1000)
        self.initialize_weblog_remote_config()
        self.weblog_responses = []

        self.er_initial_enabled = not self._wait_for_exception_snapshot_received(
            "/exceptionreplay/simple", "simple exception"
        )

        self._send_config(enabled=True)
        self.er_explicit_enabled = self._wait_for_exception_snapshot_received(
            "/exceptionreplay/simple", "simple exception"
        )

        self._send_config()
        self.er_empty_config = self._wait_for_exception_snapshot_received(
            "/exceptionreplay/recursion?depth=1", "recursion exception depth 1"
        )

        self._send_config(enabled=False)
        self.er_explicit_disabled = not self._wait_for_exception_snapshot_received(
            "/exceptionreplay/multiframe", "multiple stack frames exception"
        )

    @slow
    def test_inproduct_enablement_exception_replay(self):
        self.assert_rc_state_not_error()
        self.assert_all_weblog_responses_ok(expected_code=500)

        assert self.er_initial_enabled, "Expected snapshots to not be emitting when exception replay was disabled"
        assert self.er_explicit_enabled, "Expected snapshots to be emitting after enabling exception replay"
        assert self.er_empty_config, "Expected snapshots to continue emitting with empty config"
        assert self.er_explicit_disabled, "Expected snapshots to stop emitting after explicit disable"

    def setup_inproduct_enablement_exception_replay_apm_multiconfig(self):
        self.start_time = int(time.time() * 1000)
        self.initialize_weblog_remote_config()
        self.weblog_responses = []

        # Tracers don't capture the same exception again for a while, even after exception replay is disabled and
        # enabled again, so use exceptions that setup_inproduct_enablement_exception_replay doesn't capture.
        # Set a config with the wildcard service and env and ER=false.
        self._send_config(enabled=False, service_name="*", env="*")
        self.er_initial_enabled = not self._wait_for_exception_snapshot_received(
            "/exceptionreplay/inner", "outer exception"
        )

        # Set a config with the wildcard service and env and ER=true.
        self._send_config(enabled=True, service_name="*", env="*")
        self.er_apm_multiconfig_enabled = self._wait_for_exception_snapshot_received(
            "/exceptionreplay/inner", "outer exception"
        )

        # Set a config with the weblog service and env and ER=false.
        self._send_config(enabled=False, service_name="weblog", env="system-tests", reset=False)
        self.er_disabled_by_service_name = not self._wait_for_exception_snapshot_received(
            "/exceptionreplay/multiframe", "multiple stack frames exception"
        )

        # Set a config with the wildcard service and env and ER=true.
        self._send_config(enabled=True, service_name="*", env="*", reset=False)
        self.er_apm_multiconfig_enabled_2 = not self._wait_for_exception_snapshot_received(
            "/exceptionreplay/multiframe", "multiple stack frames exception"
        )

        # Keep only the wildcard config with ER=true. The two previous steps rely on the absence of the multiframe
        # snapshot, so check that it is captured once the service name override is gone. Ignore snapshots emitted
        # before this step, and keep the previous RC states so that they are still checked for errors.
        rc_states = self.rc_states
        self.start_time = int(time.time() * 1000)
        self._send_config(enabled=True, service_name="*", env="*")
        self.rc_states = rc_states + self.rc_states
        self.er_enabled_after_service_name_override_removed = self._wait_for_exception_snapshot_received(
            "/exceptionreplay/multiframe", "multiple stack frames exception"
        )

    @slow
    def test_inproduct_enablement_exception_replay_apm_multiconfig(self):
        self.assert_rc_state_not_error()
        self.assert_all_weblog_responses_ok(expected_code=500)

        assert self.er_initial_enabled, "Expected snapshots to not be emitting when exception replay was disabled"
        assert self.er_apm_multiconfig_enabled, "Expected snapshots to be emitting after enabling exception replay"
        assert self.er_disabled_by_service_name, "Expected snapshots to stop emitting after service name override"
        assert self.er_apm_multiconfig_enabled_2, "Expected snapshots to not be emitting after service name override"
        assert self.er_enabled_after_service_name_override_removed, (
            "Expected snapshots to be emitting after removing the service name override"
        )


@features.debugger_inproduct_enablement
@scenarios.debugger_inproduct_enablement
@slow
class Test_Debugger_InProduct_Enablement_Code_Origin(debugger.BaseDebuggerTest):
    ########### code origin ############
    _WARMUP_TIMEOUT = 10
    _CODE_ORIGIN_TIMEOUT = 30

    def _check_code_origin(self):
        """Send a request and check if code origin spans are present."""
        request = self.send_weblog_request("/")
        return self.wait_for_code_origin_span(request, self._CODE_ORIGIN_TIMEOUT)

    def _warmup_code_origin(self):
        """Send a request and wait until the tracer has instrumented the view function."""
        request = self.send_weblog_request("/")
        self.wait_for_code_origin_span(request, self._WARMUP_TIMEOUT, stop_when_absent=False)

    def _set_code_origin_and_check(self, *, enabled: bool | None):
        """Set code origin via remote config and check if spans are present."""
        self.send_rc_apm_tracing(code_origin_enabled=enabled)
        return self._check_code_origin()

    def setup_inproduct_enablement_code_origin(self):
        self.initialize_weblog_remote_config()
        self.weblog_responses = []

        # Some tracers start code origin asynchronously. Let the tracer instrument the view
        # function before checking the default state with a fresh request. Where code origin
        # is off by default, the warmup waits for its whole timeout.
        self._warmup_code_origin()

        # Check initial state (default varies by language)
        self.co_initial_state = self._check_code_origin()

        # Explicitly enable via remote config
        self.co_explicit_enabled = self._set_code_origin_and_check(enabled=True)

        # Send empty config (null value), should maintain enabled state
        self.co_empty_config = self._set_code_origin_and_check(enabled=None)

        # Explicitly disable via remote config
        self.co_explicit_disabled = not self._set_code_origin_and_check(enabled=False)

    def test_inproduct_enablement_code_origin(self):
        self.assert_rc_state_not_error()
        self.assert_all_weblog_responses_ok()

        # Check initial state based on language-specific defaults
        if context.library in ("nodejs", "dotnet"):
            assert self.co_initial_state, "Expected code origin enabled by default"
        else:
            assert not self.co_initial_state, "Expected code origin disabled by default"

        assert self.co_explicit_enabled, "Expected spans with code origin after explicit enable"
        assert self.co_empty_config, "Expected spans to continue emitting with empty config"
        assert self.co_explicit_disabled, "Expected spans to stop emitting after explicit disable"


@features.debugger_code_origins
@scenarios.debugger_inproduct_enablement
@slow
class Test_Debugger_InProduct_Enablement_Code_Origin_Default_On(debugger.BaseDebuggerTest):
    # Timeout for the warmup request that lets the tracer finish instrumenting
    # the view functions, and the longer timeout for the actual check that
    # absorbs slow trace flush/delivery under CI load.
    _WARMUP_TIMEOUT = 10
    _CODE_ORIGIN_TIMEOUT = 30

    def setup_code_origin_enabled_by_default(self):
        self.initialize_weblog_remote_config()

        # The preceding code-origin in-product enablement test explicitly
        # disables code origin via remote config. Clear that RC state so this
        # test observes the true default rather than the previous override.
        self.send_rc_apm_tracing(reset=True)

        # The code origin product is started asynchronously and only instruments
        # the view functions once enabled, so a request sent right after startup
        # may be served before the code origin metadata is attached. Send a
        # warmup request to let instrumentation complete before the real check.
        warmup_request = self.send_weblog_request("/")
        self.wait_for_code_origin_span(warmup_request, timeout=self._WARMUP_TIMEOUT, stop_when_absent=False)

        # Correlate the trace lookup to this request so that stale traces cannot
        # satisfy the check and a fast trace cannot be discarded.
        request = self.send_weblog_request("/")
        self.code_origin_enabled_by_default = self.wait_for_code_origin_span(request, timeout=self._CODE_ORIGIN_TIMEOUT)

    def test_code_origin_enabled_by_default(self):
        self.assert_setup_ok()
        self.assert_all_weblog_responses_ok()

        assert self.code_origin_enabled_by_default, "Expected code origin enabled by default"


@features.debugger_inproduct_enablement
@scenarios.debugger_inproduct_enablement
class Test_Debugger_InProduct_Enablement_Multiconfig_Partial_Update(debugger.BaseDebuggerTest):
    """Updating one APM_TRACING config must not drop the other active configs.

    An unchanged file keeps its hash, so libraries skip it, but it is still listed
    in client_configs and must stay applied.
    """

    _WILDCARD_CONFIG_PATH = "datadog/2/APM_TRACING/inproduct-multiconfig-wildcard/config"
    _SERVICE_CONFIG_PATH = "datadog/2/APM_TRACING/inproduct-multiconfig-service/config"

    def _set_apm_tracing_config(self, path: str, settings: dict, *, service_name: str, env: str) -> None:
        lib_config = {"library_language": "all", "library_version": "latest", "tracing_enabled": True} | settings
        config = {
            "schema_version": "v1.0.0",
            "action": "enable",
            "lib_config": lib_config,
            "service_target": {"service": service_name, "env": env},
        }
        if remote_config.library_supports_sdk_configuration():
            config = remote_config.to_sdk_config_payload(config)
        remote_config.tracer_rc_state.set_config(path, config)

    def _apply_with_new_probe_and_check_emitting(self) -> bool:
        probe = json.loads(LOG_PROBE_TEMPLATE)
        probe["id"] = debugger.generate_probe_id("log")
        self.set_probes([probe])
        self.step_probe_ids.append(probe["id"])
        remote_config.tracer_rc_state.set_config(
            f"datadog/2/LIVE_DEBUGGING/logProbe_{probe['id']}/config", self.probe_definitions[0]
        )

        self.rc_states.append(remote_config.tracer_rc_state.apply())
        self.resolve_php_probes()

        self.send_weblog_request("/debugger/log", reset=False)
        # An ERROR status also ends this wait, so the test checks that each probe reached EMITTING
        return self.wait_for_all_probes(statuses=["EMITTING"], timeout=TIMEOUT)

    def setup_inproduct_enablement_multiconfig_partial_update(self):
        self.initialize_weblog_remote_config()
        self.weblog_responses = []
        self.rc_states = []
        self.step_probe_ids: list[str] = []
        remote_config.tracer_rc_state.reset().apply()

        # The wildcard config enables dynamic instrumentation, the service config only sets code origin.
        self._set_apm_tracing_config(
            self._WILDCARD_CONFIG_PATH, {"dynamic_instrumentation_enabled": True}, service_name="*", env="*"
        )
        self._set_apm_tracing_config(
            self._SERVICE_CONFIG_PATH, {"code_origin_enabled": True}, service_name="weblog", env="system-tests"
        )
        self.di_enabled = self._apply_with_new_probe_and_check_emitting()

        # Change a single setting of the service config. The wildcard config is resent unchanged.
        self._set_apm_tracing_config(
            self._SERVICE_CONFIG_PATH, {"code_origin_enabled": False}, service_name="weblog", env="system-tests"
        )
        self.di_kept_enabled = self._apply_with_new_probe_and_check_emitting()

    def test_inproduct_enablement_multiconfig_partial_update(self):
        self.assert_rc_state_not_error()
        self.assert_all_weblog_responses_ok()

        self.collect()
        statuses = {probe_id: diagnostics["status"] for probe_id, diagnostics in self.probe_diagnostics.items()}
        first_status, second_status = (statuses.get(probe_id) for probe_id in self.step_probe_ids)

        assert self.di_enabled, (
            "Expected probes to be emitting after the wildcard config enabled dynamic instrumentation"
        )
        assert first_status == "EMITTING", f"Expected the first probe to be EMITTING, got {first_status}"
        assert self.di_kept_enabled, "Expected probes to keep emitting after updating only the service config"
        assert second_status == "EMITTING", f"Expected the second probe to be EMITTING, got {second_status}"


@features.debugger_inproduct_enablement
@scenarios.debugger_inproduct_enablement
@slow
class Test_Debugger_InProduct_Enablement_Probe_Removal(debugger.BaseDebuggerTest):
    """Probes are removed when dynamic instrumentation is disabled through remote configuration.

    Span and span decoration probes change the trace of the request whether or not dynamic instrumentation
    is enabled, so the trace of a request sent while it is disabled shows whether the probe is still installed.
    A log probe can't show it, because libraries drop its snapshots once dynamic instrumentation is disabled.
    """

    _PROBE_TIMEOUT = 30

    def _enable_dynamic_instrumentation(self, *, reset: bool) -> bool:
        # The statuses sent when the probes were first installed must not end the wait when they are installed again
        previous_diagnostics = self.get_probe_diagnostics_files()
        self.send_rc_apm_tracing_and_probes(dynamic_instrumentation_enabled=True, reset=reset)
        return self.wait_for_all_probes_installed(ignored_files=previous_diagnostics, timeout=self._PROBE_TIMEOUT)

    def _setup_probe_removal(self, probes_name: str, probe_type: str, request_path: str):
        self.initialize_weblog_remote_config()
        self.weblog_responses = []

        probes = debugger.read_probes(probes_name)
        for probe in probes:
            probe["id"] = debugger.generate_probe_id(probe_type)
        self.set_probes(probes)

        # The probed method must not run before its probe is installed: .NET doesn't instrument a method that
        # the JIT already inlined into its caller.
        if not self._enable_dynamic_instrumentation(reset=True):
            self.setup_failures.append("Probes did not reach INSTALLED status after enabling DI")
            return
        self.request_when_enabled = self.send_weblog_request(request_path, reset=False)

        # The backend keeps the probes when dynamic instrumentation is disabled, so they stay in the payload.
        # Some libraries stop reporting the state of the probes' config once dynamic instrumentation is disabled,
        # so the request is sent once the library reported the new targets version, not once it acknowledged
        # every config.
        self.send_rc_apm_tracing_and_probes(
            dynamic_instrumentation_enabled=False, reset=False, wait_for_acknowledged_status=False
        )
        self.request_when_disabled = self.send_weblog_request(request_path, reset=False)

        self.installed_when_reenabled = self._enable_dynamic_instrumentation(reset=False)
        self.request_when_reenabled = self.send_weblog_request(request_path, reset=False)

    @staticmethod
    def _get_trace_spans(request: HttpResponse) -> list[DataDogAgentSpan]:
        # Spans created by probes don't carry the request ID, so all the spans of the request's trace are returned
        return [span for _, trace in interfaces.mocked_backend.get_traces(request=request) for span in trace.spans]

    def _is_probe_span(self, span: DataDogAgentSpan) -> bool:
        return span.get_span_name() == "dd.dynamic.span" and span.meta.get("debugger.probeid") in self.probe_ids

    def _is_decorated_span(self, span: DataDogAgentSpan) -> bool:
        # Libraries don't use the same case for the tag names
        return any(
            key.lower() == "spandecorationargsandlocals"
            or (key.lower() == "_dd.di.spandecorationargsandlocals.probe_id" and value in self.probe_ids)
            for key, value in span.meta.items()
        )

    def _assert_probe_removal(self, is_probe_effect: Callable[[DataDogAgentSpan], bool]):
        self.assert_setup_ok()
        self.assert_rc_state_not_error()
        self.assert_all_weblog_responses_ok()

        spans = self._get_trace_spans(self.request_when_enabled)
        assert spans, "Trace of the request sent while DI was enabled not received"
        assert any(is_probe_effect(span) for span in spans), (
            "Expected the probes to change the trace of the request sent while DI was enabled"
        )

        spans = self._get_trace_spans(self.request_when_disabled)
        assert spans, "Trace of the request sent while DI was disabled not received"
        assert not any(is_probe_effect(span) for span in spans), (
            "Expected the probes to be removed after disabling DI remotely, "
            "but they still changed the trace of the request sent while DI was disabled"
        )

        spans = self._get_trace_spans(self.request_when_reenabled)
        assert spans, "Trace of the request sent after re-enabling DI not received"
        assert any(is_probe_effect(span) for span in spans), (
            "Expected the probes to change the trace of the request sent after re-enabling DI "
            f"(probes reported installed again: {self.installed_when_reenabled})"
        )

    def setup_span_probe_removed_on_remote_disable(self):
        self._setup_probe_removal("probe_snapshot_span_method", "span", "/debugger/span")

    def test_span_probe_removed_on_remote_disable(self):
        self._assert_probe_removal(self._is_probe_span)

    def setup_span_decoration_probe_removed_on_remote_disable(self):
        self._setup_probe_removal("probe_snapshot_span_decoration_method", "decor", "/debugger/span-decoration/asd/1")

    def test_span_decoration_probe_removed_on_remote_disable(self):
        self._assert_probe_removal(self._is_decorated_span)

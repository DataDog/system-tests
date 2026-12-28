# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2021 Datadog, Inc.

import base64
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import hashlib
import json
import os
import re
import threading
import time
import uuid
from typing import Any, Literal
from collections.abc import Callable, Iterator, Mapping

from utils._context.core import context

from utils.dd_constants import Capabilities, RemoteConfigApplyState as ApplyState
from utils.interfaces import library
from utils._logger import logger
from utils.proxy.mocked_response import (
    StaticJsonMockedTracerResponse,
    SequentialRemoteConfigJsonMockedTracerResponse,
    MockedBackendResponse,
)
from utils.proxy.tuf import build_signed_targets
from utils.proxy.rc_response_builder import build_rc_configurations_protobuf

RemoteConfigTarget = Literal["tracer", "backend"]


class RemoteConfigStateResults:
    def __init__(self, version: int, state: ApplyState = ApplyState.UNKNOWN, configs: dict | None = None) -> None:
        self.version = version
        self.state = state
        self.configs: dict[str, dict] = configs if configs is not None else {}

    def to_json(self) -> dict:
        return {
            "version": self.version,
            "state": self.state,
            "configs": self.configs,
        }

    @staticmethod
    def from_json(d: dict) -> "RemoteConfigStateResults":
        return RemoteConfigStateResults(version=d["version"], state=d["state"], configs=d["configs"])


APPLY_TIMEOUT = 30
"""Seconds to wait for an RC apply to be acknowledged."""

SLOW_APPLY_THRESHOLD = APPLY_TIMEOUT / 2
"""Seconds an RC apply may take before it is reported as abnormal.

Half the wait budget: past this an apply is closer to timing out than to succeeding.
Normal acknowledgement times vary a lot per library (python under 2s, java and golang
around 8s and reaching 10s), so a single lower value would report healthy runs.
"""

STACK_DUMP_AFTER = (10.0, 20.0)
"""Seconds into a stalled apply at which the weblog's thread stacks are captured.

Two samples are enough to tell a thread parked on one call from one that is moving.
"""

STACK_DUMP_TIMEOUT = 5
"""Seconds a stack dump command may run. Enforced inside the container.

Kept below the gap between STACK_DUMP_AFTER deadlines so a slow dump cannot swallow
the next one. A measured dump takes about 0.1s, so this is ample.
"""

MAX_TELEMETRY_WARNINGS = 20
"""Most recent telemetry warnings to log, so a long run cannot flood the output."""

MAX_STACK_DUMP_CHARS = 20000
"""Longest stack dump to log, so a process with many threads cannot flood the output."""

MAX_DUMP_ERROR_CHARS = 500
"""Longest failed-dump output to log: enough to show the error, not a whole usage message."""

TELEMETRY_CLOCK_MARGIN = timedelta(seconds=2)
"""Slack applied when selecting telemetry by arrival time, to absorb clock differences
between the proxy that timestamps a flow and this process."""

_STACK_DUMP_COMMANDS: dict[str, str] = {
    # `timeout` bounds the command so a hung dump cannot extend the apply, and
    # --nonblocking keeps py-spy from pausing the process we are measuring
    "python": f"timeout {STACK_DUMP_TIMEOUT} py-spy dump --pid 1 --subprocesses --nonblocking",
}
"""How to dump thread stacks, per library. Libraries absent here are not covered."""


def _arrived_since(data: dict, cutoff: datetime) -> bool:
    """Whether a proxied flow arrived at or after `cutoff`.

    A flow whose timestamp is missing or unparseable is kept: losing the evidence is
    worse than reporting a warning from slightly earlier.
    """
    timestamp = data.get("request", {}).get("timestamp_start")
    if not isinstance(timestamp, str):
        return True
    try:
        return datetime.fromisoformat(timestamp) >= cutoff
    except ValueError:
        return True


def _log_library_telemetry_warnings(since: datetime) -> None:
    """Log the warnings a library reported through telemetry during this apply.

    Libraries report their own slow remote config callbacks this way, which is often
    what explains an apply that was not acknowledged in time. This telemetry is already
    collected, so nothing extra is sent, and nothing is logged if there is none.

    Only telemetry that arrived since `since` is reported, so a slow apply late in a
    scenario does not repeat every warning the whole session has produced.
    """
    cutoff = since - TELEMETRY_CLOCK_MARGIN
    # collected outside the try: whatever was read is still worth logging if a later
    # entry turns out to be malformed
    lines: list[str] = []
    seen: set[str] = set()
    try:
        for data in library.get_telemetry_data():
            content = data["request"]["content"]
            if content.get("request_type") != "logs":
                continue
            if not _arrived_since(data, cutoff):
                continue

            payload = content.get("payload") or {}
            entries = payload.get("logs", []) if isinstance(payload, dict) else payload
            for entry in entries or []:
                # one entry of an unexpected shape must not hide the others
                if not isinstance(entry, dict):
                    continue
                if str(entry.get("level", "")).upper() not in ("WARN", "WARNING", "ERROR"):
                    continue

                line = f"[{entry.get('level')}] {entry.get('message')}"
                if entry.get("tags"):
                    line += f" ({entry['tags']})"
                if line not in seen:  # deduplicated within this report only
                    seen.add(line)
                    lines.append(line)
    except Exception as e:  # diagnostics must never fail a test
        logger.info(f"Could not read all library telemetry: {type(e).__name__}: {e}")

    if lines:
        shown = lines[-MAX_TELEMETRY_WARNINGS:]
        omitted = len(lines) - len(shown)
        formatted = "\n  ".join(shown)
        suffix = f"\n  (+{omitted} earlier warnings not shown)" if omitted else ""
        logger.warning(f"Library reported these telemetry warnings:\n  {formatted}{suffix}")


def _stack_dump_target() -> tuple[str, Any] | None:
    """The command and container to dump stacks with, or None if unsupported.

    Scenarios without a weblog (parametric, and others) have nothing to dump, and
    libraries absent from _STACK_DUMP_COMMANDS have no way to do it.
    """
    try:
        command = _STACK_DUMP_COMMANDS.get(context.library.name)
        container = getattr(context.scenario, "weblog_container", None)
        if command is None or container is None:
            return None
    except Exception:  # diagnostics must never fail a test
        return None
    return command, container


def _dump_weblog_thread_stacks(elapsed: float, stop: threading.Event) -> None:
    """Log the weblog's thread stacks, read from outside the process.

    A stalled apply usually means a library thread is stuck, and this says where.
    Reading them from outside avoids perturbing the process being measured.
    """
    target = _stack_dump_target()
    if target is None:
        return
    command, weblog_container = target

    try:
        result = weblog_container.exec_run(command)
        output = (result.output or b"").decode("utf-8", errors="replace").strip()
        if result.exit_code != 0:
            # never present a failed command as though it were a stack dump
            logger.info(f"Thread stack dump failed (exit {result.exit_code}): {output[:MAX_DUMP_ERROR_CHARS]}")
            return
        if len(output) > MAX_STACK_DUMP_CHARS:
            output = output[:MAX_STACK_DUMP_CHARS] + "\n<truncated>"
    except Exception as e:  # diagnostics must never fail a test, nor kill this thread
        logger.info(f"Could not dump weblog thread stacks: {type(e).__name__}: {e}")
        return

    if stop.is_set():
        # the apply completed while the dump ran, so it no longer describes a stall
        return

    logger.warning(f"Weblog thread stacks {elapsed:.1f}s into a stalled RC apply:\n{output}")


@contextmanager
def _dump_stacks_if_apply_stalls(started: float) -> Iterator[None]:
    """Capture the weblog's thread stacks if the enclosed wait stalls.

    `started` is the caller's monotonic start time, so the deadlines measure the wait
    rather than when this thread happened to be scheduled. Nothing is captured for an
    apply that completes before the first deadline, nor for an unsupported library.
    """
    if _stack_dump_target() is None:
        yield
        return

    stop = threading.Event()

    def watch() -> None:
        for deadline in STACK_DUMP_AFTER:
            remaining = deadline - (time.monotonic() - started)
            if remaining <= 0:
                continue  # deadline already missed, do not run dumps back to back
            if stop.wait(remaining):
                return  # the apply completed, there is nothing to look at
            _dump_weblog_thread_stacks(time.monotonic() - started, stop)

    thread = threading.Thread(target=watch, name="rc-stack-dump", daemon=True)
    try:
        thread.start()
    except Exception as e:  # diagnostics must never fail a test
        logger.info(f"Could not start the stack dump watcher: {type(e).__name__}: {e}")
        yield
        return

    try:
        yield
    finally:
        stop.set()
        # the command cannot outlive STACK_DUMP_TIMEOUT, so this is the whole wait;
        # a dump still running past it reports nothing, so it is safe to stop waiting
        thread.join(timeout=STACK_DUMP_TIMEOUT)


def send_state(
    raw_payload: dict,
    *,
    target: RemoteConfigTarget,
    wait_for_acknowledged_status: bool = True,
    state_version: int = -1,
) -> RemoteConfigStateResults:
    """Sends a remote config payload to the library and waits for the config to be applied.
    Then returns a dictionary with the state of each requested file as returned by the library.

    The dictionary keys are the IDs from the files that can be extracted from the path,
    e.g: datadog/2/ASM_FEATURES/asm_features_activation/config => asm_features_activation
    and the values contain the actual state for each file:

    1. a config state acknowledging the config
    2. else if not acknowledged, the last config state received
    3. if no config state received, then a hardcoded one with apply_state=UNKNOWN

    Args:
        raw_payload:
            The raw payload to send to the library.
        target:
            Where to send the config: "tracer" or "backend".
        wait_for_acknowledged_status:
            If True, waits for the config to be acknowledged by the library.
            Else, only wait for the next request sent to /v0.7/config
        state_version:
            The version of the global state.
            It should be larger than previous versions if you want to apply a new config.

    """

    api_enabled = context.scenario.rc_api_enabled
    backend_enabled = context.scenario.rc_backend_enabled

    assert api_enabled, f"Remote config API is not enabled on {context.scenario}"

    if target == "backend":
        assert backend_enabled, f"Remote config backend is not enabled on {context.scenario}"
        # Build protobuf on test runner side, send bytes to the backend the agent polls
        rc_response = MockedBackendResponse(
            path="/api/v0.1/configurations", content=build_rc_configurations_protobuf(raw_payload)
        )
        context.scenario.mocked_backend_container.client.set_mocked_responses([rc_response])  # type: ignore[attr-defined]
    elif target == "tracer":
        assert not backend_enabled, f"Remote config backend is enabled on {context.scenario}"
        StaticJsonMockedTracerResponse(path="/v0.7/config", mocked_json=raw_payload).send()
    else:
        raise ValueError(f"Invalid target: {target}")

    client_configs = raw_payload.get("client_configs", [])

    current_states = RemoteConfigStateResults(version=state_version)
    targets = json.loads(base64.b64decode(raw_payload["targets"]))
    version = targets["signed"]["version"]
    for client_config in client_configs:
        _, _, product, config_id, _ = client_config.split("/")
        current_states.configs[config_id] = {
            "id": config_id,
            "product": product,
            "apply_state": ApplyState.UNKNOWN,
            "apply_error": "<No known response from the library>",
        }

    last_client_state: dict[str, Any] = {}

    def remote_config_applied(data: dict) -> bool:
        nonlocal last_client_state
        if data["path"] != "/v0.7/config":
            return False

        last_client_state = data.get("request", {}).get("content", {}).get("client", {}).get("state", {})
        # read with .get(): a poll carrying no client state used to raise KeyError from
        # inside this callback, which is not a useful way to report a malformed payload.
        # It now reads as "not the version we are waiting for" and the wait continues.
        targets_version = last_client_state.get("targets_version")
        config_states = last_client_state.get("config_states", [])
        logger.info(
            f"RC poll: targets_version={targets_version} (waiting for {version}), config_states={config_states}"
        )

        if len(client_configs) == 0:
            found = targets_version == state_version and config_states == []
            if found:
                current_states.state = ApplyState.ACKNOWLEDGED
            return found

        if targets_version != version:
            return False

        for reported_state in config_states:
            config_state = current_states.configs.get(reported_state["id"])
            if config_state and reported_state["product"] == config_state["product"]:
                logger.debug(f"Remote config state: {reported_state}")
                config_state.update(reported_state)

        if wait_for_acknowledged_status:
            for config_state in current_states.configs.values():
                if config_state["apply_state"] == ApplyState.UNKNOWN:
                    logger.info(
                        f"RC config {config_state['id']} still unacknowledged: "
                        f"apply_state={config_state['apply_state']}, "
                        f"apply_error={config_state.get('apply_error')}"
                    )
                    return False

        current_states.state = ApplyState.ACKNOWLEDGED
        return True

    logger.info(f"Waiting for RC version={version}, client_configs={client_configs}")
    wait_started = time.monotonic()
    wait_started_at = datetime.now(UTC)
    with _dump_stacks_if_apply_stalls(wait_started):
        rv = library.wait_for(remote_config_applied, timeout=APPLY_TIMEOUT)
        # measured inside, so watcher teardown is not counted as part of the apply
        elapsed = time.monotonic() - wait_started

    # an apply that is never acknowledged does not always fail a test, so this is
    # reported rather than raised, and logged before the sleep so that an outer
    # scenario timeout cannot lose it
    slow = elapsed > SLOW_APPLY_THRESHOLD
    if not rv:
        logger.warning(
            f"RC apply version={version} was not acknowledged after {elapsed:.3f}s. "
            f"Last seen targets_version={last_client_state.get('targets_version')}, "
            f"awaited configs={list(current_states.configs.keys())}, "
            f"reported config_states={last_client_state.get('config_states', [])}"
        )
    elif slow:
        logger.warning(f"RC apply version={version} was acknowledged, but took {elapsed:.3f}s")
    else:
        logger.debug(f"RC apply version={version} acknowledged in {elapsed:.3f}s")

    # ensure the library has enough time to apply the config to all subprocesses,
    # and to flush the telemetry that explains a slow apply
    time.sleep(2)

    if not rv or slow:
        _log_library_telemetry_warnings(wait_started_at)

    # Opt-in fail-fast for Ruby RC timeouts (default off). Setup paths in CI
    # must not raise (.cursor/rules/pr-review.mdc §4); the default-off gate
    # keeps that invariant while letting local debugging see the failure at
    # the timeout point.
    if not rv and context.library == "ruby" and os.environ.get("SYSTEM_TESTS_FAIL_FAST", "").lower() == "true":
        raise AssertionError("Remote config was not applied")

    return current_states


def send_sequential_commands(
    commands: list[dict],
    *,
    wait_for_all_command: bool = True,
    expected_requests: list[dict] | None = None,
) -> None:
    """DEPRECATED"""

    if len(commands) == 0:
        raise ValueError("No commands to send")

    SequentialRemoteConfigJsonMockedTracerResponse(mocked_json_sequence=commands).send()

    if not wait_for_all_command:
        return

    # Wait for all commands to be sent + 1 ACK poll, or for all expected_requests
    # when the test asserts additional trailing polls.
    expected_count = len(commands) + 1
    if expected_requests is not None:
        expected_count = max(expected_count, len(expected_requests))

    counts_by_runtime_id: dict[str, int] = {}
    max_index_by_runtime_id: dict[str, int] = {}

    def all_payload_sent(data: dict) -> bool:
        if data["path"] != "/v0.7/config":
            return False

        runtime_id = data["request"]["content"]["client"]["client_tracer"]["runtime_id"]

        for name, value in data["response"]["headers"]:
            if name == "st-proxy-overwrite-rc-response":
                idx = int(value)
                counts_by_runtime_id[runtime_id] = counts_by_runtime_id.get(runtime_id, 0) + 1
                max_index_by_runtime_id[runtime_id] = max(max_index_by_runtime_id.get(runtime_id, -1), idx)
                logger.debug(
                    f"Response {idx + 1}/{len(commands)} "
                    f"(request {counts_by_runtime_id[runtime_id]}/{expected_count}) for {runtime_id}"
                )
                break

        return (
            counts_by_runtime_id.get(runtime_id, 0) >= expected_count
            and max_index_by_runtime_id.get(runtime_id, -1) >= len(commands) - 1
        )

    rc_poll_interval = 5  # seconds
    extra_timeout = 10  # give more room for startup
    timeout = max(len(commands), expected_count - 1) * rc_poll_interval + extra_timeout
    logger.debug(f"Waiting for {timeout}s to see {expected_count} overwritten responses")
    wait_started = time.monotonic()
    completed = library.wait_for(all_payload_sent, timeout=timeout)
    elapsed = time.monotonic() - wait_started
    logger.info(
        f"RC sequence wait {'completed' if completed else 'timed out'} after {elapsed:.3f}s (timeout={timeout}s)"
    )


def _create_base_rcm():
    return {"targets": "", "target_files": [], "client_configs": []}


def _build_base_command(path_payloads: Mapping[str, Any], version: int):
    """Helper function to build a remote config command with common logic.

    Args:
        path_payloads: Dictionary mapping paths to their corresponding payloads
        version: The version number for the signed data

    """
    rcm = _create_base_rcm()

    if not path_payloads:
        signed = build_signed_targets(version, {})
        rcm["targets"] = _json_to_base64(signed)
        return rcm

    # Build targets dict first, then sign
    targets_dict = {}
    for path, payload in path_payloads.items():
        payload_64 = _json_to_base64(payload)
        payload_length = len(base64.b64decode(payload_64))

        target = {"custom": {"v": 1}, "hashes": {"sha256": _sha256(payload_64)}, "length": payload_length}
        targets_dict[path] = target

        target_file = {"path": path, "raw": payload_64}
        rcm["target_files"].append(target_file)
        rcm["client_configs"].append(path)

    # Sign after all targets are added
    signed = build_signed_targets(version, targets_dict)
    rcm["targets"] = _json_to_base64(signed)
    return rcm


def _live_debugging_path_payloads(probes: list | None) -> dict[str, Any]:
    """Map each probe to its LIVE_DEBUGGING target file path.

    The path names the probe by its type in camel case (LOG_PROBE becomes logProbe) and its id.
    """
    path_payloads: dict[str, Any] = {}
    for probe in probes or []:
        probe_path = re.sub(r"_([a-z])", lambda match: match.group(1).upper(), probe["type"].lower())
        path_payloads[f"datadog/2/LIVE_DEBUGGING/{probe_path}_{probe['id']}/config"] = probe
    return path_payloads


def build_debugger_command(probes: list | None, version: int):
    return _build_base_command(_live_debugging_path_payloads(probes), version)


def send_debugger_command(probes: list, version: int = 1) -> RemoteConfigStateResults:
    """Send a debugger command."""
    raw_payload = build_debugger_command(probes, version)
    # Use backend target for scenarios with rc_backend_enabled, tracer target otherwise
    target: RemoteConfigTarget = "backend" if context.scenario.rc_backend_enabled else "tracer"
    return send_state(raw_payload, target=target)


def build_symdb_command(version: int):
    path_payloads = {"datadog/2/LIVE_DEBUGGING_SYMBOL_DB/symDb/config": {"upload_symbols": True}}
    return _build_base_command(path_payloads, version)


def send_symdb_command(version: int = 1) -> RemoteConfigStateResults:
    """Send a symbol database command."""
    raw_payload = build_symdb_command(version)
    # Use backend target for scenarios with rc_backend_enabled, tracer target otherwise
    target: RemoteConfigTarget = "backend" if context.scenario.rc_backend_enabled else "tracer"
    return send_state(raw_payload, target=target)


####################################################################################
# SDK_CONFIGURATION payloads
#
# Libraries advertising the SDK_CONFIGURATION capability no longer read the legacy
# `lib_config` object of an APM_TRACING config. They read a `sdk_config` field
# instead, which carries the very same settings keyed by their canonical environment
# variable name, with values in their environment variable (string) form:
#
#   {
#     "schema_version": "v1.0.0",
#     "action": "enable",
#     "service_target": {"service": "weblog", "env": "system-tests"},
#     "sdk_config": {
#       "service_name": "weblog",
#       "env": "system-tests",
#       "config": {"DD_DYNAMIC_INSTRUMENTATION_ENABLED": "true"}
#     }
#   }
#
# `config` is a flat map, matching `jsonconf.SDKConfig` in dd-go
# (`remote-config/pkg/products/apmtracing/jsonconf/domain.go`). It used to be a list of
# `{key, value}` pairs; libraries still read that shape for configs stored before dd-go#14029,
# but the backend no longer produces it, so neither do we.
#
# `service_target` is unchanged: it still drives config matching and priority.
####################################################################################

# `lib_config` fields that describe the config itself instead of a library setting.
_LIB_CONFIG_METADATA_KEYS = frozenset({"env", "library_language", "library_version", "service_name"})

# Canonical environment variable name of each `lib_config` setting. `dynamic_sampling_enabled`
# maps to `None` because it has no environment variable counterpart. Keeping known non-projected
# settings in the table distinguishes them from unknown settings.
APM_TRACING_ENV_VAR_NAMES: dict[str, str | None] = {
    "code_origin_enabled": "DD_CODE_ORIGIN_FOR_SPANS_ENABLED",
    "data_streams_enabled": "DD_DATA_STREAMS_ENABLED",
    "dynamic_instrumentation_enabled": "DD_DYNAMIC_INSTRUMENTATION_ENABLED",
    "dynamic_sampling_enabled": None,
    "exception_replay_enabled": "DD_EXCEPTION_REPLAY_ENABLED",
    "live_debugging_enabled": "DD_LIVE_DEBUGGING_ENABLED",
    "log_injection_enabled": "DD_LOGS_INJECTION",
    "runtime_metrics_enabled": "DD_RUNTIME_METRICS_ENABLED",
    "tracing_debug": "DD_TRACE_DEBUG",
    "tracing_enabled": "DD_TRACE_ENABLED",
    "tracing_header_tags": "DD_TRACE_HEADER_TAGS",
    "tracing_sampling_rate": "DD_TRACE_SAMPLE_RATE",
    "tracing_sampling_rules": "DD_TRACE_SAMPLING_RULES",
    "tracing_service_mapping": "DD_SERVICE_MAPPING",
    "tracing_tags": "DD_TAGS",
}


def _serialize_header_tags(value: Any) -> str:  # noqa: ANN401
    """Turn [{"header": "X-Test", "tag_name": "test"}] into `X-Test:test`."""
    return ",".join(f"{tag['header']}:{tag['tag_name']}" if tag.get("tag_name") else tag["header"] for tag in value)


def _serialize_service_mapping(value: Any) -> str:  # noqa: ANN401
    """Turn [{"from_key": "a", "to_name": "b"}] into `a:b`."""
    return ",".join(f"{entry['from_key']}:{entry['to_name']}" for entry in value)


def _serialize_sampling_rules(value: Any) -> str:  # noqa: ANN401
    """Remote config rules use a list of tag clauses, DD_TRACE_SAMPLING_RULES uses a map."""
    rules = []
    for rule in value:
        rule = dict(rule)  # noqa: PLW2901
        if isinstance(rule.get("tags"), list):
            rule["tags"] = {tag["key"]: tag["value_glob"] for tag in rule["tags"]}
        rules.append(rule)

    return json.dumps(rules)


_SDK_CONFIG_SERIALIZERS: dict[str, Callable[[Any], str]] = {
    "tracing_header_tags": _serialize_header_tags,
    "tracing_sampling_rules": _serialize_sampling_rules,
    "tracing_service_mapping": _serialize_service_mapping,
    "tracing_tags": lambda value: ",".join(value),
}


def _serialize_sdk_config_value(key: str, value: Any) -> str:  # noqa: ANN401
    serializer = _SDK_CONFIG_SERIALIZERS.get(key)
    if serializer is not None:
        return serializer(value)

    # `isinstance(True, int)` is True, so booleans must be handled before numbers.
    if isinstance(value, bool):
        return "true" if value else "false"

    return str(value)


def to_sdk_config_payload(config: dict[str, Any]) -> dict[str, Any]:
    """Rewrite an APM_TRACING config from the legacy `lib_config` shape to the `sdk_config` one.

    Settings set to `None` are omitted: under SDK_CONFIGURATION, a setting missing from the
    payload is what tells the library to fall back to its local value, which is exactly what a
    `null` meant in `lib_config`.
    """
    service_target = config.get("service_target") or {}
    settings: dict[str, str] = {}

    for key, value in (config.get("lib_config") or {}).items():
        if key in _LIB_CONFIG_METADATA_KEYS or value is None:
            continue

        if key not in APM_TRACING_ENV_VAR_NAMES:
            logger.warning(f"No environment variable known for lib_config.{key}, not sent as SDK_CONFIGURATION")
            continue

        env_var_name = APM_TRACING_ENV_VAR_NAMES[key]
        if env_var_name is None:
            logger.debug(f"lib_config.{key} has no environment variable counterpart, not sent as SDK_CONFIGURATION")
            continue

        settings[env_var_name] = _serialize_sdk_config_value(key, value)

    sdk_config: dict[str, Any] = {}
    if service_target.get("service") is not None:
        sdk_config["service_name"] = service_target["service"]
    if service_target.get("env") is not None:
        sdk_config["env"] = service_target["env"]
    sdk_config["config"] = settings

    result = {key: value for key, value in config.items() if key != "lib_config"}
    result["sdk_config"] = sdk_config
    return result


# Every capability of the APM_TRACING family. SDK_CONFIGURATION is deliberately not one of them:
# it is the bit whose meaning is ambiguous (see `resolve_sdk_configuration_contract`), so it cannot
# serve as evidence that the library has registered its APM_TRACING remote config.
APM_TRACING_CAPABILITIES = frozenset(
    capability for capability in Capabilities if capability.name.startswith("APM_TRACING_")
)

# The per-setting capabilities replaced by the unified SDK_CONFIGURATION contract. Their presence
# alongside bit 49 is ambiguous: Node.js intentionally advertises both families, while libdatadog
# uses bit 49 for ASM_RAW_RESPONSE_BODY and still consumes the legacy lib_config payload.
LEGACY_APM_TRACING_CAPABILITIES = frozenset(
    {
        Capabilities.APM_TRACING_CUSTOM_TAGS,
        Capabilities.APM_TRACING_ENABLED,
        Capabilities.APM_TRACING_HTTP_HEADER_TAGS,
        Capabilities.APM_TRACING_LOGS_INJECTION,
        Capabilities.APM_TRACING_SAMPLE_RATE,
        Capabilities.APM_TRACING_SAMPLE_RULES,
    }
)


def resolve_sdk_configuration_contract(
    capabilities: set[Capabilities], *, library_name: str | None = None
) -> bool | None:
    """Decide which APM_TRACING payload shape a set of advertised capabilities asks for.

    Returns True for `sdk_config`, False for `lib_config`, and None when the capabilities seen so
    far cannot tell, so the caller should look again later.

    Waiting for an APM capability prevents an unrelated product that registers first from deciding
    which APM_TRACING payload shape to use. When bit 49 appears with legacy per-setting bits, only
    Node.js treats it as SDK_CONFIGURATION; libdatadog libraries use the same bit for
    ASM_RAW_RESPONSE_BODY and still consume lib_config.
    """
    if not capabilities & APM_TRACING_CAPABILITIES:
        return None

    if Capabilities.SDK_CONFIGURATION not in capabilities:
        return False

    if capabilities & LEGACY_APM_TRACING_CAPABILITIES:
        return library_name == "nodejs"

    return True


# Memoized once the capabilities are conclusive, both to skip re-scanning the whole /v0.7/config
# history on every payload and because a library that has not registered its APM_TRACING
# capabilities yet reports a partial set, which must not be cached.
_sdk_configuration_support: dict[str, bool] = {}


def resolve_sdk_configuration_support(
    get_capabilities: Callable[[], set[Capabilities]], *, library_name: str | None = None
) -> bool:
    """Whether the library reads its APM_TRACING settings from `sdk_config` instead of `lib_config`.

    `get_capabilities` returns the capabilities the library currently advertises. `library_name`
    resolves bit 49 when it appears alongside legacy per-setting capabilities. How to obtain the
    capabilities, and how long to wait for them, differs between the end-to-end interface and the
    parametric test agent, so that part stays with the caller; everything after it is shared.

    Falls back to `lib_config` whenever the answer is not yet knowable, which is the safe
    direction: a library on the unified contract ignores `lib_config` and its test fails visibly,
    whereas the reverse would silently apply nothing.
    """
    if "value" in _sdk_configuration_support:
        return _sdk_configuration_support["value"]

    try:
        capabilities = get_capabilities()
    except Exception as e:  # callers include setup methods, which must never fail
        logger.error(f"Could not read the RC capabilities ({e}), assuming no SDK_CONFIGURATION support")
        return False

    supported = resolve_sdk_configuration_contract(capabilities, library_name=library_name)
    if supported is None:
        logger.info("No APM_TRACING capability advertised yet, sending lib_config for now")
        return False

    logger.info(f"Library {'supports' if supported else 'does not support'} the SDK_CONFIGURATION capability")
    _sdk_configuration_support["value"] = supported
    return supported


def library_supports_sdk_configuration() -> bool:
    """End-to-end flavour of `resolve_sdk_configuration_support`."""
    if "value" in _sdk_configuration_support:
        return _sdk_configuration_support["value"]

    # Capabilities are only observable once the library has polled /v0.7/config at least once.
    # This returns straight away when such a request has already been seen.
    if not library.wait_for(lambda data: data["path"] == "/v0.7/config", timeout=30):
        logger.warning("No remote config request seen, assuming the library does not support SDK_CONFIGURATION")
        return False

    return resolve_sdk_configuration_support(library.get_rc_capabilities, library_name=context.library.name)


def _accumulated_apm_tracing_path_payloads(
    prev_payloads: list[dict[str, Any]],
    *,
    dynamic_instrumentation_enabled: bool | None,
    exception_replay_enabled: bool | None,
    live_debugging_enabled: bool | None,
    code_origin_enabled: bool | None,
    dynamic_sampling_enabled: bool | None,
    service_name: str | None,
    env: str | None,
    use_sdk_config: bool,
) -> dict[str, Any]:
    """Build the APM_TRACING target files of every config in prev_payloads plus a new one.

    Each config goes under its own fresh path, in the `sdk_config` shape when `use_sdk_config`
    is set and in the legacy `lib_config` shape otherwise. The new config is appended to
    prev_payloads.
    """
    lib_config: dict[str, str | bool] = {
        "library_language": "all",
        "library_version": "latest",
    }

    lib_config["tracing_enabled"] = True
    if dynamic_instrumentation_enabled is not None:
        lib_config["dynamic_instrumentation_enabled"] = dynamic_instrumentation_enabled
    if exception_replay_enabled is not None:
        lib_config["exception_replay_enabled"] = exception_replay_enabled
    if live_debugging_enabled is not None:
        lib_config["live_debugging_enabled"] = live_debugging_enabled
    if code_origin_enabled is not None:
        lib_config["code_origin_enabled"] = code_origin_enabled
    if dynamic_sampling_enabled is not None:
        lib_config["dynamic_sampling_enabled"] = dynamic_sampling_enabled

    config = {
        "schema_version": "v1.0.0",
        "action": "enable",
        "lib_config": lib_config,
        "service_target": {"service": service_name, "env": env},
    }

    path_payloads: dict[str, Any] = {}
    for _config in [*prev_payloads, config]:
        path_payloads[f"datadog/2/APM_TRACING/{uuid.uuid4()}/config"] = (
            to_sdk_config_payload(_config) if use_sdk_config else _config
        )

    # `prev_payloads` tracks the legacy shape: it is the input of the next command, and gets
    # translated on its way out just like this one.
    prev_payloads.append(config)
    return path_payloads


def build_apm_tracing_command(
    version: int,
    prev_payloads: list[dict[str, Any]],
    *,
    dynamic_instrumentation_enabled: bool | None = None,
    exception_replay_enabled: bool | None = None,
    live_debugging_enabled: bool | None = None,
    code_origin_enabled: bool | None = None,
    dynamic_sampling_enabled: bool | None = None,
    service_name: str | None = "weblog",
    env: str | None = "system-tests",
    use_sdk_config: bool = False,
):
    path_payloads = _accumulated_apm_tracing_path_payloads(
        prev_payloads,
        dynamic_instrumentation_enabled=dynamic_instrumentation_enabled,
        exception_replay_enabled=exception_replay_enabled,
        live_debugging_enabled=live_debugging_enabled,
        code_origin_enabled=code_origin_enabled,
        dynamic_sampling_enabled=dynamic_sampling_enabled,
        service_name=service_name,
        env=env,
        use_sdk_config=use_sdk_config,
    )
    return _build_base_command(path_payloads, version)


def send_apm_tracing_command(
    *,
    dynamic_instrumentation_enabled: bool | None = None,
    exception_replay_enabled: bool | None = None,
    live_debugging_enabled: bool | None = None,
    code_origin_enabled: bool | None = None,
    dynamic_sampling_enabled: bool | None = None,
    service_name: str | None = "weblog",
    env: str | None = "system-tests",
    prev_payloads: list[dict[str, Any]] | None = None,
    version: int = 1,
) -> RemoteConfigStateResults:
    if prev_payloads is None:
        prev_payloads = []

    raw_payload = build_apm_tracing_command(
        version=version,
        prev_payloads=prev_payloads,
        dynamic_instrumentation_enabled=dynamic_instrumentation_enabled,
        exception_replay_enabled=exception_replay_enabled,
        live_debugging_enabled=live_debugging_enabled,
        code_origin_enabled=code_origin_enabled,
        dynamic_sampling_enabled=dynamic_sampling_enabled,
        service_name=service_name,
        env=env,
        use_sdk_config=library_supports_sdk_configuration(),
    )

    # Use backend target for scenarios with rc_backend_enabled, tracer target otherwise
    target: RemoteConfigTarget = "backend" if context.scenario.rc_backend_enabled else "tracer"
    return send_state(raw_payload, target=target)


def build_combined_apm_tracing_and_debugger_command(
    version: int,
    prev_payloads: list[dict[str, Any]],
    probes: list | None = None,
    *,
    dynamic_instrumentation_enabled: bool | None = None,
    exception_replay_enabled: bool | None = None,
    live_debugging_enabled: bool | None = None,
    code_origin_enabled: bool | None = None,
    dynamic_sampling_enabled: bool | None = None,
    service_name: str | None = "weblog",
    env: str | None = "system-tests",
    use_sdk_config: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build a single RC command containing both APM_TRACING and LIVE_DEBUGGING configs.

    Remote Config's client_configs field represents the COMPLETE list of configs that should
    be active. Sending separate payloads causes previously applied configs to be unapplied
    if they're not in the new client_configs list, regardless of product filtering.

    Returns:
        A tuple of (rc_command, apm_config). The caller should update prev_payloads with
        the returned apm_config if tracking state across multiple calls. `apm_config` is always
        in the legacy `lib_config` shape, whatever shape was sent, as that is what the next
        call inherits its defaults from.

    """
    path_payloads: dict[str, Any] = {}

    # Build new APM_TRACING config by merging with previous config (if any)
    lib_config: dict[str, str | bool] = {
        "library_language": "all",
        "library_version": "latest",
    }

    # If there's a previous config, inherit its lib_config fields as defaults.
    # This enables tests to send sequential configs that only specify changed values
    # (e.g., calling with enabled=None after enabled=True preserves the True value).
    if prev_payloads:
        prev_lib_config = prev_payloads[-1].get("lib_config", {})
        # Copy previous fields, but allow new values to override
        lib_config |= {
            key: value
            for key, value in prev_lib_config.items()
            if key not in ["library_language", "library_version", "tracing_enabled"]
        }

    # Apply new values (overriding previous ones)
    lib_config["tracing_enabled"] = True
    if dynamic_instrumentation_enabled is not None:
        lib_config["dynamic_instrumentation_enabled"] = dynamic_instrumentation_enabled
    if exception_replay_enabled is not None:
        lib_config["exception_replay_enabled"] = exception_replay_enabled
    if live_debugging_enabled is not None:
        lib_config["live_debugging_enabled"] = live_debugging_enabled
    if code_origin_enabled is not None:
        lib_config["code_origin_enabled"] = code_origin_enabled
    if dynamic_sampling_enabled is not None:
        lib_config["dynamic_sampling_enabled"] = dynamic_sampling_enabled

    apm_config = {
        "schema_version": "v1.0.0",
        "action": "enable",
        "lib_config": lib_config,
        "service_target": {"service": service_name, "env": env},
    }

    # Only send the latest APM_TRACING config, not all previous ones
    path_payloads[f"datadog/2/APM_TRACING/{uuid.uuid4()}/config"] = (
        to_sdk_config_payload(apm_config) if use_sdk_config else apm_config
    )

    path_payloads |= _live_debugging_path_payloads(probes)

    return _build_base_command(path_payloads, version), apm_config


def send_combined_apm_tracing_and_debugger_command(
    prev_payloads: list[dict[str, Any]],
    probes: list | None = None,
    *,
    dynamic_instrumentation_enabled: bool | None = None,
    exception_replay_enabled: bool | None = None,
    live_debugging_enabled: bool | None = None,
    code_origin_enabled: bool | None = None,
    dynamic_sampling_enabled: bool | None = None,
    service_name: str | None = "weblog",
    env: str | None = "system-tests",
    version: int = 1,
    wait_for_acknowledged_status: bool = True,
) -> RemoteConfigStateResults:
    """Send a single RC command containing both APM_TRACING and LIVE_DEBUGGING configs.

    Note: This function updates prev_payloads in place with the new config, replacing
    all previous entries. This allows callers to track state across sequential calls.
    wait_for_acknowledged_status is passed to send_state.
    """
    raw_payload, apm_config = build_combined_apm_tracing_and_debugger_command(
        version,
        prev_payloads,
        probes,
        dynamic_instrumentation_enabled=dynamic_instrumentation_enabled,
        exception_replay_enabled=exception_replay_enabled,
        live_debugging_enabled=live_debugging_enabled,
        code_origin_enabled=code_origin_enabled,
        dynamic_sampling_enabled=dynamic_sampling_enabled,
        service_name=service_name,
        env=env,
        use_sdk_config=library_supports_sdk_configuration(),
    )

    # Update prev_payloads with just the new config (don't accumulate)
    prev_payloads.clear()
    prev_payloads.append(apm_config)

    # Use backend target for scenarios with rc_backend_enabled, tracer target otherwise
    target: RemoteConfigTarget = "backend" if context.scenario.rc_backend_enabled else "tracer"
    return send_state(raw_payload, target=target, wait_for_acknowledged_status=wait_for_acknowledged_status)


def build_combined_apm_tracing_and_debugger_command_multiconfig(
    version: int,
    prev_payloads: list[dict[str, Any]],
    probes: list | None,
    *,
    dynamic_instrumentation_enabled: bool | None,
    exception_replay_enabled: bool | None,
    live_debugging_enabled: bool | None,
    code_origin_enabled: bool | None,
    dynamic_sampling_enabled: bool | None,
    service_name: str | None,
    env: str | None,
    use_sdk_config: bool,
) -> dict[str, Any]:
    """Build an RC command with several accumulated APM_TRACING configs plus LIVE_DEBUGGING probes.

    The APM_TRACING multiconfig merge requires several APM_TRACING configs with distinct
    service_target scopes to be active at the same time. Remote Config's client_configs
    field is the complete list of active configs, so every previously-accumulated APM_TRACING
    config is re-sent (each under its own path) alongside the new one, and the new config is
    appended to prev_payloads.
    """
    path_payloads = _accumulated_apm_tracing_path_payloads(
        prev_payloads,
        dynamic_instrumentation_enabled=dynamic_instrumentation_enabled,
        exception_replay_enabled=exception_replay_enabled,
        live_debugging_enabled=live_debugging_enabled,
        code_origin_enabled=code_origin_enabled,
        dynamic_sampling_enabled=dynamic_sampling_enabled,
        service_name=service_name,
        env=env,
        use_sdk_config=use_sdk_config,
    )
    path_payloads |= _live_debugging_path_payloads(probes)
    return _build_base_command(path_payloads, version)


def send_combined_apm_tracing_and_debugger_command_multiconfig(
    prev_payloads: list[dict[str, Any]],
    *,
    probes: list | None = None,
    dynamic_instrumentation_enabled: bool | None = None,
    exception_replay_enabled: bool | None = None,
    live_debugging_enabled: bool | None = None,
    code_origin_enabled: bool | None = None,
    dynamic_sampling_enabled: bool | None = None,
    service_name: str | None = "weblog",
    env: str | None = "system-tests",
    version: int = 1,
) -> RemoteConfigStateResults:
    """Send an RC command accumulating multiple APM_TRACING configs plus LIVE_DEBUGGING probes.

    Each call appends its APM_TRACING config to prev_payloads, so a later call with the same
    prev_payloads re-sends every prior config alongside the new one and the tracer merges
    them (most-specific service_target wins per lib_config field).
    """
    raw_payload = build_combined_apm_tracing_and_debugger_command_multiconfig(
        version,
        prev_payloads,
        probes,
        dynamic_instrumentation_enabled=dynamic_instrumentation_enabled,
        exception_replay_enabled=exception_replay_enabled,
        live_debugging_enabled=live_debugging_enabled,
        code_origin_enabled=code_origin_enabled,
        dynamic_sampling_enabled=dynamic_sampling_enabled,
        service_name=service_name,
        env=env,
        use_sdk_config=library_supports_sdk_configuration(),
    )

    target: RemoteConfigTarget = "backend" if context.scenario.rc_backend_enabled else "tracer"
    return send_state(raw_payload, target=target)


def _json_to_base64(json_object: dict) -> str:
    json_string = json.dumps(json_object, indent=2).encode("utf-8")
    return base64.b64encode(json_string).decode("utf-8")


def _sha256(value: str) -> str:
    return hashlib.sha256(base64.b64decode(value)).hexdigest()


class ClientConfig:
    _store: dict[str, "ClientConfig"] = {}

    def __init__(self, path: str, config: str | dict, config_file_version: int = 1) -> None:
        self.path = path

        self.raw = config if isinstance(config, str) else _json_to_base64(config)
        self.raw_decoded = base64.b64decode(self.raw).decode("utf-8")
        self.config_file_version = config_file_version

        if config is not None:
            self._store[path] = self
            self.raw_length = len(self.raw_decoded)
            self.raw_sha256 = hashlib.sha256(base64.b64decode(self.raw)).hexdigest()
        else:
            stored_config = self._store.get(path, None)
            if stored_config is None:
                raise ValueError(f"Config for {path} not found")
            self.raw_length = stored_config.raw_length
            self.raw_sha256 = stored_config.raw_sha256

    @property
    def raw_deserialized(self):
        return json.loads(self.raw_decoded)

    def get_target_file(self, *, deserialized: bool = False):
        return {"path": self.path, "raw": self.raw_deserialized if deserialized else self.raw}

    def get_target(self):
        return {
            "custom": {"v": self.config_file_version},
            "hashes": {"sha256": self.raw_sha256},
            "length": self.raw_length,
        }

    def __repr__(self) -> str:
        return f"""({self.path!r}, {self.raw_deserialized!r}, {self.config_file_version})"""


class _RemoteConfigState:
    """Base class for remote config state management.

    See module-level singletons `tracer_rc_state` and `backend_rc_state` for usage.

    References:
    - https://docs.google.com/document/d/1u_G7TOr8wJX0dOM_zUDKuRJgxoJU_hVTd5SeaMucQUs/edit#heading=h.octuyiil30ph
    - https://github.com/DataDog/datadog-agent/blob/main/pkg/proto/datadog/remoteconfig/remoteconfig.proto#L180

    """

    backend_state = '{"foo": "bar"}'
    expires = "3000-01-01T00:00:00Z"
    spec_version = "1.0"
    _instances: dict[RemoteConfigTarget, "_RemoteConfigState"] = {}

    def __init__(self, target: RemoteConfigTarget, expires: str | None = None) -> None:
        if target in _RemoteConfigState._instances:
            raise RuntimeError(
                f"Only one instance of _RemoteConfigState can be created per target, got duplicate for {target!r}"
            )
        _RemoteConfigState._instances[target] = self
        self.target: RemoteConfigTarget = target
        self.targets: dict[str, ClientConfig] = {}
        self.version: int = 0
        self.expires: str = expires or _RemoteConfigState.expires
        self.opaque_backend_state = base64.b64encode(self.backend_state.encode("utf-8")).decode("utf-8")
        self._reset_pending: bool = False

    def set_config(self, path: str, config: dict, config_file_version: int | None = None) -> "_RemoteConfigState":
        """Set a file in current state."""
        client_config = ClientConfig(
            path=path,
            config=config,
            config_file_version=(self.version + 1) if config_file_version is None else config_file_version,
        )
        self.targets[path] = client_config
        return self

    def del_config(self, path: str) -> "_RemoteConfigState":
        """Remove a file in current state."""
        if path in self.targets:
            del self.targets[path]
        return self

    def reset(self) -> "_RemoteConfigState":
        """Remove all files."""
        self.targets.clear()
        self._reset_pending = True
        return self

    def serialize_targets(self, *, deserialized: bool = False):
        targets_dict = {path: target.get_target() for path, target in self.targets.items()}
        result = build_signed_targets(
            version=self.version,
            targets=targets_dict,
            opaque_backend_state=self.opaque_backend_state,
            expires=self.expires,
        )

        return _json_to_base64(result) if not deserialized else result

    def to_payload(self, *, deserialized: bool = False):
        result = {"targets": self.serialize_targets(deserialized=deserialized)}

        target_files = [
            target.get_target_file(deserialized=deserialized)
            for target in self.targets.values()
            if target.raw_deserialized is not None
        ]
        if len(target_files) > 0:
            result["target_files"] = target_files

        if len(self.targets) > 0:
            result["client_configs"] = list(self.targets)

        return result

    def apply(self, *, wait_for_acknowledged_status: bool = True) -> RemoteConfigStateResults:
        # Go and Java require an explicit empty-config apply before new configs are
        # sent; without it, previously-loaded configs are not deactivated between runs.
        if self._reset_pending and self.targets and context.library.name in ("golang", "java"):
            saved = dict(self.targets)
            self.targets.clear()
            self.version += 1
            send_state(self.to_payload(), target=self.target, state_version=self.version)
            self.targets = saved

        self._reset_pending = False
        self.version += 1
        command = self.to_payload()
        return send_state(
            command,
            target=self.target,
            wait_for_acknowledged_status=wait_for_acknowledged_status,
            state_version=self.version,
        )


tracer_rc_state = _RemoteConfigState(target="tracer")
"""Remote config state for tracer-based scenarios (rc_backend_enabled=False).

Use this singleton for scenarios that send RC configs via the legacy proxy mock
at /v0.7/config. This is the default for most appsec and feature flag scenarios.

The scenario must NOT have rc_backend_enabled=True.
"""

backend_rc_state = _RemoteConfigState(target="backend")
"""Remote config state for backend-based scenarios (rc_backend_enabled=True).

Use this singleton for scenarios that send RC configs via the mocked backend
at /api/v0.1/configurations (protobuf). This is used for debugger scenarios
and other scenarios that require the agent's RC backend path.

The scenario MUST have rc_backend_enabled=True.
"""

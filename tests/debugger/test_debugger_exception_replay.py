# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2021 Datadog, Inc.

from collections.abc import Callable
import copy
import re
import os
import tests.debugger.utils as debugger
import time
from pathlib import Path
from packaging import version
from utils import features, logger, scenarios, slow
from utils.dd_types import DataDogAgentSpan, AgentTraceFormat


def get_span_meta(span: dict, span_format: AgentTraceFormat) -> dict[str, str]:
    """Returns the meta dictionary of a span according to its format"""
    if span_format == AgentTraceFormat.legacy:
        return span["meta"]

    if span_format == AgentTraceFormat.efficient_trace_payload_format:
        # in the new format, metrics and meta are joined in attributes
        return span["attributes"]

    raise ValueError(f"Unknown span format: {span_format}")


def set_span_attrs(span: dict, span_format: AgentTraceFormat, meta: dict[str, str]) -> None:
    """Overwrites the span attributes of a span according to its format.
    For legacy spans this means only the meta dictionary,
    for efficient spans this means the entire attributes dictionary.
    """
    if span_format == AgentTraceFormat.legacy:
        span["meta"] = meta

    elif span_format == AgentTraceFormat.efficient_trace_payload_format:
        span["attributes"] = meta
    else:
        raise ValueError(f"Unknown span format: {span_format}")


def normalize_approval_data(data: object) -> object:
    """Makes approval data comparable across trace payload formats.

    When the trace agent converts an incoming v0.4 payload to v1, it stamps the span with a
    ``_dd.convertedv1`` provenance marker and carries the v0.4 string-only ``meta`` values through
    as strings, whereas a natively emitted v1 payload keeps real booleans. Neither difference is
    relevant to exception replay, so drop the marker and canonicalize booleans on both sides of the
    comparison. This keeps a single set of approval files valid whether or not conversion is enabled.

    The ``_dd.sdk.otlp_export`` tag describes trace export routing, and the ``_dd.appsec.normalized_route``
    tag describes the API Security route, not exception replay. Their presence varies across tracer
    versions, so exclude them from both sides of the approval comparison too.
    """
    if isinstance(data, dict):
        if isinstance(data.get("attributes"), dict):
            # Native v1 promotes these tags to span fields; converted legacy payloads
            # may also retain copies in attributes. Compare the shared top-level values.
            promoted_attributes = {"env": "envRef", "version": "versionRef", "span.kind": "kind"}
            data = {
                **data,
                "attributes": {
                    key: value for key, value in data["attributes"].items() if promoted_attributes.get(key) not in data
                },
            }
        return {
            key: normalize_approval_data(value)
            for key, value in data.items()
            if key
            not in {
                "_dd.convertedv1",
                "_dd.sdk.otlp_export",
                "_dd.appsec.normalized_route",
                "componentRef",  # native v1 component metadata is unrelated to exception replay
            }
        }

    if isinstance(data, list):
        return [normalize_approval_data(item) for item in data]

    # bool must be checked before int, as bool is a subclass of int
    if isinstance(data, bool):
        return "true" if data else "false"

    return data


def get_env_bool(env_var_name: str, *, default: bool = False) -> bool:
    value = os.getenv(env_var_name, str(default)).lower()
    return value in {"true", "True", "1"}


_OVERRIDE_APROVALS = get_env_bool("DI_OVERRIDE_APPROVALS")
_STORE_NEW_APPROVALS = get_env_bool("DI_STORE_NEW_APPROVALS")
_SKIP_SCRUB = get_env_bool("DI_SKIP_SCRUB")

_max_retries = 2
_timeout_first = 5
_timeout_next = 30
_python_capture_timeout = 2


@features.debugger_exception_replay
@scenarios.debugger_exception_replay
@slow
class Test_Debugger_Exception_Replay(debugger.BaseDebuggerTest):
    snapshots: list[dict] = []
    spans: dict = {}

    ############ setup ############
    def _setup(self, request_path: str, exception_message: str):
        self.weblog_responses: list[object] = []

        retries = 0
        timeout = _timeout_first
        snapshot_found = False

        while not snapshot_found and retries < _max_retries:
            logger.debug(f"Waiting for snapshot, retry #{retries}")

            self.send_weblog_request(request_path, reset=False)
            snapshot_found = self.wait_for_all_snapshots(exception_message, timeout)
            timeout = _timeout_next

            retries += 1

    def _send_request_until_captured(self, request_path: str, exception_message: str, timeout: int) -> bool:
        """Send a weblog request and wait for the snapshot of the exception it raises."""
        if self.get_tracer()["language"] != "python":
            self.send_weblog_request(request_path, reset=False)
            return self.wait_for_all_snapshots(exception_message, timeout)

        # The Python tracer rate limits exception captures to 1/s, with a jitter that can
        # refill as little as half the budget per elapsed second, so a request sent right
        # after a capture may be skipped. Resend the request until its snapshot shows up.
        # This cannot produce duplicates, as the tracer captures the same exception at most
        # once per hour, and rate-limited requests do not count towards that limit.
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.send_weblog_request(request_path, reset=False)
            if self.wait_for_all_snapshots(exception_message, _python_capture_timeout):
                return True

        return False

    ############ assert ############
    def _assert(self, test_name: str, expected_exception_messages: list[str]):
        def __filter_contents_by_message():
            filtered_contents = []

            for contents in self.probe_snapshots.values():
                for content in contents:
                    for expected_exception_message in expected_exception_messages:
                        exception_message = self.get_exception_message(content["debugger"]["snapshot"])
                        if expected_exception_message in exception_message:
                            filtered_contents.append((exception_message, content))

            def get_sort_key(content_tuple: tuple[str, dict]):
                message, content = content_tuple
                snapshot: dict = content["debugger"]["snapshot"]

                method_name = snapshot.get("probe", {}).get("location", {}).get("method", "")
                line_number = snapshot.get("probe", {}).get("location", {}).get("lines", [])

                if "recursion" in message.lower():
                    args = snapshot.get("captures", {}).get("return", {}).get("arguments", {})
                    if "currentDepth" in args:
                        current_depth = args["currentDepth"].get("value")
                    else:
                        current_depth = "-1"
                    return (message, method_name, line_number, current_depth)
                else:
                    return (message, method_name, line_number)

            filtered_contents.sort(key=get_sort_key)

            return [snapshot for _, snapshot in filtered_contents]

        def __filter_spans_by_snapshot_id(snapshots: list[dict]) -> dict[str, DataDogAgentSpan]:
            filtered_spans = {}

            for snapshot in snapshots:
                snapshot_id = snapshot["id"]
                for spans in self.probe_spans.values():
                    for span in spans:
                        snapshot_ids_in_span = {
                            key: value for key, value in span.meta.items() if key.endswith("snapshot_id")
                        }.values()

                        if snapshot_id in snapshot_ids_in_span:
                            filtered_spans[snapshot_id] = span
                            break

            return filtered_spans

        def __filter_spans_by_span_id(contents: list[dict]) -> dict[str, DataDogAgentSpan]:
            filtered_spans = {}
            for content in contents:
                span_id = content.get("dd", {}).get("span_id") or content.get("dd.span_id")
                snapshot_id = content["debugger"]["snapshot"]["id"]

                for spans_list in self.probe_spans.values():
                    for span in spans_list:
                        if span.get("spanID") == span_id:
                            filtered_spans[snapshot_id] = span
                            break

            return filtered_spans

        self.collect()
        self.assert_all_weblog_responses_ok(expected_code=500)

        contents = __filter_contents_by_message()
        snapshots = [content["debugger"]["snapshot"] for content in contents]

        self._validate_exception_replay_snapshots(test_name, snapshots)

        if self.get_tracer()["language"] in ["python", "java"]:
            spans = __filter_spans_by_span_id(contents)
        else:
            spans = __filter_spans_by_snapshot_id(snapshots)
        self._validate_spans(test_name, spans)

    def _validate_exception_replay_snapshots(self, test_name: str, snapshots: list[dict]):
        def __scrub_dict(data: dict) -> dict:
            result = __scrub(data)
            assert isinstance(result, dict)
            return result

        def __scrub(data: dict | list | str) -> dict | list | str:
            if isinstance(data, dict):
                scrubbed_data = {}
                for key, value in data.items():
                    if key in ["timestamp", "id", "exceptionId", "duration"]:
                        scrubbed_data[key] = "<scrubbed>"
                    else:
                        scrubbed_value = scrub_language(key, value, data)
                        if scrubbed_value is not None:
                            scrubbed_data[key] = scrubbed_value

                return scrubbed_data
            elif isinstance(data, list):
                return [__scrub(item) for item in data]
            else:
                return data

        def __scrub_java(key: str, value: dict | list, parent: dict):
            runtime = ("jdk.", "org.", "java")

            def skip_runtime(value: list, skip_condition: Callable, del_filename: Callable | None = None):
                scrubbed = []

                for entry in value:
                    # skip inner runtime methods from stack traces since they are not relevant to debugger
                    if skip_condition(entry):
                        continue

                    # filenames in stacktraces are unreliable due to potential data races during retransformation.
                    if del_filename and del_filename(entry):
                        del entry["fileName"]

                    scrubbed.append(__scrub(entry))

                scrubbed.append({"<runtime>": "<scrubbed>"})

                return scrubbed

            if key == "elements":
                if parent.get("type") in ["long[]", "short[]", "int[]"]:
                    return "<scrubbed>"

                if parent["type"] == "java.lang.Object[]":
                    assert isinstance(value, list)
                    return skip_runtime(value, lambda e: "value" in e and e["value"].startswith(runtime))

                if parent["type"] == "java.lang.StackTraceElement[]":
                    assert isinstance(value, list)
                    return skip_runtime(value, lambda e: e["fields"]["declaringClass"]["value"].startswith(runtime))

                return __scrub(value)

            elif key == "moduleVersion":
                return "<scrubbed>"
            elif key in ["stacktrace", "stack"]:
                assert isinstance(value, list)
                return skip_runtime(
                    value, lambda e: "function" in e and e["function"].startswith(runtime), lambda e: "fileName" in e
                )

            return __scrub(value)

        def __scrub_dotnet(key: str, value: dict | list | str, parent: dict):  # noqa: ARG001
            if key == "Id":
                return "<scrubbed>"
            elif key == "exceptionHash":
                # The hash format differs between tracer versions, so approvals can't pin its value.
                return "<scrubbed>"
            elif key == "StackTrace" and isinstance(value, dict):
                value["value"] = "<scrubbed>"
                # Clip is old; truncated:true is new (dd-trace-dotnet #9272). Drop it so
                # approvals match tracers with and without the flag.
                value.pop("truncated", None)
                return value
            elif key == "staticFields" and isinstance(value, dict):

                def is_empty_result_static_field(field_name: str, field_value: object) -> bool:
                    return (
                        field_name == "Empty"
                        and isinstance(field_value, dict)
                        and field_value.get("type") == "EmptyResult"
                        and set(field_value).issubset({"type", "notCapturedReason"})
                        and field_value.get("notCapturedReason") in (None, "typeInitializer")
                    )

                scrubbed_static_fields = {
                    field_name: __scrub(field_value)
                    for field_name, field_value in value.items()
                    if not is_empty_result_static_field(field_name, field_value)
                }
                return scrubbed_static_fields or None
            elif key == "function":
                assert isinstance(value, str)
                if "lambda_" in value:
                    value = re.sub(r"(lambda_method)\d+", r"\1<scrubbed>", value)
                if re.search(r"<[^>]+>", value) and not value.endswith("<scrubbed>"):
                    value = re.sub(r"(.*>)(.*)", r"\1<scrubbed>", value)
                return value
            elif key in ["stacktrace", "stack"]:
                scrubbed = []
                assert isinstance(value, list)
                for entry in value:
                    function = entry.get("function")
                    if function is None:
                        if entry != {"<runtime>": "<scrubbed>"}:
                            scrubbed.append(__scrub(entry))
                        continue

                    # skip inner runtime methods from stack traces since they are not relevant to debugger
                    if function.startswith(("Microsoft", "System", "Unknown")):
                        continue

                    scrubbed.append(__scrub(entry))

                scrubbed.append({"<runtime>": "<scrubbed>"})
                return scrubbed
            return __scrub(value)

        def __scrub_python(key: str, value: dict | list, parent: dict):  # noqa: ARG001
            if key == "@exception":
                assert isinstance(value, dict)
                value["fields"] = "<scrubbed>"
                return value

            elif key in ("exception-id", "staticFields"):
                return "<scrubbed>"

            elif key in ["stacktrace", "stack"]:
                scrubbed = []
                for entry in value:
                    # skip inner runtime methods from stack traces since they are not relevant to debugger
                    if entry["fileName"] != "/app/exception_replay_controller.py":
                        continue

                    scrubbed.append(__scrub(entry))

                scrubbed.append({"<runtime>": "<scrubbed>"})
                return scrubbed

            elif key == "type" and value == "er_snapshot":
                return None

            return __scrub(value)

        def __scrub_none(key: str, value: dict | list, parent: dict):  # noqa: ARG001
            return __scrub(value)

        def __normalize_php_fields(data: dict | list | str) -> dict | list | str:
            if isinstance(data, list):
                return [__normalize_php_fields(item) for item in data]
            if isinstance(data, dict):
                result = {}
                for k, v in data.items():
                    normalized_v = __normalize_php_fields(v)
                    if k in ("fields", "locals", "arguments") and isinstance(normalized_v, dict):
                        normalized_v = dict(sorted(normalized_v.items()))
                    result[k] = normalized_v
                return result
            return data

        def __scrub_php(key: str, value: dict | list, parent: dict):  # noqa: ARG001
            if key == "_SERVER" and isinstance(value, dict):
                return {k: v for k, v in value.items() if k != "entries"}
            if key in ("fields", "locals", "arguments") and isinstance(value, dict):
                return dict(sorted(__scrub_dict(value).items()))
            return __scrub(value)

        if self.get_tracer()["language"] == "java":
            scrub_language = __scrub_java
        elif self.get_tracer()["language"] == "dotnet":
            scrub_language = __scrub_dotnet
        elif self.get_tracer()["language"] == "python":
            scrub_language = __scrub_python
        elif self.get_tracer()["language"] == "php":
            scrub_language = __scrub_php
        else:
            scrub_language = __scrub_none

        def __approve(snapshots: list):
            self._write_approval(snapshots, test_name, "snapshots_received")

            if _OVERRIDE_APROVALS or _STORE_NEW_APPROVALS:
                self._write_approval(snapshots, test_name, "snapshots_expected")

            expected_snapshots = self._read_approval(test_name, "snapshots_expected")
            if self.get_tracer()["language"] == "dotnet" and not _SKIP_SCRUB:
                expected_snapshots = [__scrub_dict(snapshot) for snapshot in expected_snapshots]  # type: ignore[assignment]
            if self.get_tracer()["language"] == "php":
                expected_snapshots = __normalize_php_fields(expected_snapshots)  # type: ignore[assignment]
            assert expected_snapshots == snapshots
            assert all("exceptionId" in snapshot for snapshot in snapshots), (
                "One or more snapshots don't have 'exceptionId' field"
            )

        assert snapshots, "Snapshots not found"

        if not _SKIP_SCRUB:
            snapshots = [__scrub_dict(snapshot) for snapshot in snapshots]

        self.snapshots = snapshots
        __approve(snapshots)

    def _validate_spans(self, test_name: str, spans: dict[str, DataDogAgentSpan]):
        def __scrub(
            data: dict[str, DataDogAgentSpan],
        ) -> dict[str, tuple[dict, AgentTraceFormat]]:
            scrubbed_spans: list[tuple[dict, AgentTraceFormat]] = []
            for value in data.values():
                logger.debug(f"Value: {value}")
                span_original, span_format = value.raw_span, value.trace.format
                span = copy.deepcopy(span_original)
                for scrub_key in ("traceID", "spanID", "parentID", "start", "duration", "metrics"):
                    if scrub_key in span:
                        span[scrub_key] = "<scrubbed>"

                keys_to_remove = []
                span_meta = get_span_meta(span, span_format)
                for meta_key, meta_value in span_meta.items():
                    if meta_key.startswith("_dd.appsec.s."):
                        # API Security samples schemas per (route, method, status) on a time window, so
                        # which request of the test carries them is not deterministic
                        keys_to_remove.append(meta_key)
                    elif meta_key in {
                        "_dd.convertedv1",  # trace agent marker, only set when it converts v0.4 -> v1
                        "_dd.appsec.fp.http.endpoint",
                        "_dd.appsec.fp.http.header",
                        "_dd.appsec.fp.http.network",
                        "_dd.appsec.fp.session",
                        "_dd.svc_src",
                        "_dd.tags.process",  # varies by PHP SAPI (apache vs fpm)
                        "_dd.p.dm",  # trace sampling decision, varies by tracer version
                        "_dd.p.ksr",  # keep sample rate, not present in all versions
                        "_dd.p.tid",  # high trace ID bits, not present in all versions
                        "http.response.headers.content-length",  # not emitted by all tracer versions
                    }:
                        keys_to_remove.append(meta_key)
                    elif (
                        self.get_tracer()["language"] == "dotnet"
                        and meta_key.startswith("_dd.debug.error.")
                        and meta_key.endswith(".no_capture_reason")
                        and meta_key.removesuffix("no_capture_reason") + "snapshot_id" in span_meta
                    ):
                        # Before dd-trace-dotnet #9854, a captured frame also had a no-capture reason.
                        # Drop it so approvals match tracers with and without the fix.
                        keys_to_remove.append(meta_key)
                    elif meta_key.endswith(("id", "hash", "version")) or meta_key in {
                        "http.request.headers.user-agent",
                        "http.useragent",
                        "thread.name",
                        "network.client.ip",
                        "http.client_ip",
                    }:
                        span_meta[meta_key] = "<scrubbed>"
                    elif meta_key == "error.stack":
                        stack = meta_value[:128]
                        if self.get_tracer()["language"] == "php":
                            stack = re.sub(r"\.php\(\d+\)", ".php(<scrubbed>)", stack)
                        span_meta[meta_key] = stack + "<scrubbed>"
                    elif meta_key == "http.url":
                        span_meta[meta_key] = meta_value.replace("http://docker", "http://localhost")
                    elif type(meta_value) in (float, int):
                        keys_to_remove.append(meta_key)

                for k in keys_to_remove:
                    span_meta.pop(k, None)
                set_span_attrs(span, span_format, dict(sorted(span_meta.items())))
                scrubbed_spans.append((span, span_format))

            sorted_spans = sorted(scrubbed_spans, key=lambda x: get_span_meta(x[0], x[1])["error.type"])

            sorted_scrubbed_spans: dict[str, tuple[dict, AgentTraceFormat]] = {}
            # Assign scrubbed spans with unique snapshot labels
            for span_number, (span, span_format) in enumerate(sorted_spans):
                sorted_scrubbed_spans[f"snapshot_{span_number}"] = (dict(sorted(span.items())), span_format)

            return sorted_scrubbed_spans

        def __approve(spans: dict[str, tuple[dict, AgentTraceFormat]]):
            # Determine the payload format from spans to select the correct expected file
            # All spans in a test run should have the same format
            span_formats = {span_format for _, (_, span_format) in spans.items()}
            is_v1_format = AgentTraceFormat.efficient_trace_payload_format in span_formats

            # Use different suffixes based on payload format
            expected_suffix = "spans_expected_v1" if is_v1_format else "spans_expected"

            self._write_approval(spans, test_name, "spans_received")

            # Normalize spans for comparison based on format:
            # - JSON serializes tuples as lists, so convert in-memory tuples to lists
            # - Legacy expected files don't include format, so extract just span dicts for comparison
            normalized_for_approval: dict
            if is_v1_format:
                normalized_for_approval = {key: [span, str(fmt)] for key, (span, fmt) in spans.items()}
            else:
                normalized_for_approval = {key: span for key, (span, _) in spans.items()}

            if _OVERRIDE_APROVALS or _STORE_NEW_APPROVALS:
                self._write_approval(normalized_for_approval, test_name, expected_suffix)

            expected = self._read_approval(test_name, expected_suffix)

            # Normalize both sides so already-recorded approvals stay valid whether or not the
            # trace agent converts v0.4 payloads to v1 (see normalize_approval_data).
            assert normalize_approval_data(expected) == normalize_approval_data(normalized_for_approval)

            missing_keys_dict = {}

            for guid, (span, span_format) in spans.items():
                missing_keys = []

                # Use the interface helper to get meta/attributes based on format
                span_meta = get_span_meta(span, span_format)

                if "_dd.debug.error.exception_hash" not in span_meta:
                    missing_keys.append("_dd.debug.error.exception_hash")

                if not any("error.type" for key in span_meta):
                    missing_keys.append("error.type")

                if not any(key in span_meta for key in ["error.msg", "error.message"]):
                    missing_keys.append("error.type and either msg or message")

                if missing_keys:
                    missing_keys_dict[guid] = missing_keys

            assert not missing_keys_dict, f"Missing keys detected: {missing_keys_dict}"

        assert spans, "Spans not found"

        if _SKIP_SCRUB:
            self.spans = {key: (span.raw_span, span.trace.format) for key, span in spans.items()}
        else:
            self.spans = __scrub(spans)

        __approve(self.spans)

    def _validate_recursion_snapshots(self, snapshots: list[dict], limit: int):
        assert len(snapshots) == limit + 1, (
            f"Expected {limit + 1} snapshots for recursion limit {limit}, got {len(snapshots)}"
        )

        entry_method = "exceptionReplayRecursion"
        helper_method = "exceptionReplayRecursionHelper"

        def get_frames(snapshot: dict) -> list[dict]:
            if self.get_tracer()["language"] in ["java", "dotnet", "php"]:
                method = snapshot.get("probe", {}).get("location", {}).get("method", None)
                if method:
                    # When the recursion is deeper than the max captured frames, a tracer capturing the innermost
                    # frames (e.g. Java) has no snapshot for the entry method: it is only present in the stack.
                    stack_frames = [
                        {"function": frame.get("function", "").split(".")[-1]} for frame in snapshot.get("stack", [])
                    ]
                    return [{"function": method}, *stack_frames]

            return snapshot.get("stack", [])

        found_top = False
        found_lowest = False

        def check_frames(frames: list[dict]):
            nonlocal found_top, found_lowest

            for frame in frames:
                if "<runtime>" in frame:
                    continue
                if entry_method == frame["function"]:
                    found_top = True
                if helper_method == frame["function"]:
                    found_lowest = True
                if found_top and found_lowest:
                    break

        for snapshot in snapshots:
            check_frames(get_frames(snapshot))

            if found_top and found_lowest:
                break

        assert found_top, "Top layer snapshot not found"
        assert found_lowest, "Lowest layer snapshot not found"

    def _validate_no_capture_reason(self, exception_key: str, expected_reason: str):
        """Validate no_capture_reason field from collected spans."""
        spans_with_no_capture_reason = self.probe_spans.get(exception_key, [])
        assert spans_with_no_capture_reason, (
            f"No spans with _dd.debug.error.no_capture_reason found for {exception_key}"
        )

        found_expected_reason = False
        actual_reasons = []

        for span in spans_with_no_capture_reason:
            meta = span.meta
            actual_reason = meta["_dd.debug.error.no_capture_reason"]
            actual_reasons.append(actual_reason)

            logger.debug(f"Found _dd.debug.error.no_capture_reason: {actual_reason}")

            if actual_reason == expected_reason:
                found_expected_reason = True
                logger.debug(f"Expected reason '{expected_reason}' matches actual reason '{actual_reason}'")
            else:
                logger.warning(f"Expected reason '{expected_reason}' but got '{actual_reason}'")

        assert found_expected_reason, (
            f"Expected no_capture_reason '{expected_reason}' not found. Actual reasons: {actual_reasons}"
        )

    ############ Approvals ############

    def _get_approval_version(self) -> str:
        """Get the version to use for approvals.
        - If STORE_NEW_APPROVALS: use current version (creates new folder)
        - Otherwise: use maximum compatible version (assumes folders exist)
        """
        current_version = self.get_tracer()["tracer_version"]
        current_version = re.sub(r"[^0-9.].*$", "", current_version)

        if _STORE_NEW_APPROVALS:
            return current_version

        language = self.get_tracer()["language"]
        approvals_dir = Path(__file__).parent / "utils" / "approvals"
        language_dir = approvals_dir / language

        current_ver = version.parse(current_version)
        compatible_versions = []

        for item in language_dir.iterdir():
            if item.is_dir():
                item_ver = version.parse(item.name)
                if item_ver <= current_ver:
                    compatible_versions.append(item.name)

        compatible_versions.sort(key=lambda x: version.parse(x), reverse=True)
        return compatible_versions[0]

    def _write_approval(self, data: list | dict, test_name: str, suffix: str) -> None:
        """Write approval data to version-aware path."""
        version = self._get_approval_version()
        debugger.write_approval(data, test_name, suffix, version)

    def _read_approval(self, test_name: str, suffix: str) -> dict:
        """Read approval data from version-aware path."""
        version = self._get_approval_version()
        return debugger.read_approval(test_name, suffix, version)

    ########### test ############
    ########### Simple ############
    def setup_exception_replay_simple(self):
        self._setup("/exceptionreplay/simple", "simple exception")

    def test_exception_replay_simple(self):
        self._assert("exception_replay_simple", ["simple exception"])

    ########### Recursion ############
    def setup_exception_replay_recursion_3(self):
        self._setup("/exceptionreplay/recursion?depth=3", "recursion exception depth 3")

    def test_exception_replay_recursion_3(self):
        self._assert("exception_replay_recursion_3", ["recursion exception depth 3"])
        self._validate_recursion_snapshots(self.snapshots, 4)

    def setup_exception_replay_recursion_5(self):
        self._setup("/exceptionreplay/recursion?depth=5", "recursion exception depth 5")

    def test_exception_replay_recursion_5(self):
        self._assert("exception_replay_recursion_5", ["recursion exception depth 5"])
        self._validate_recursion_snapshots(self.snapshots, 6)

    def setup_exception_replay_recursion_20(self):
        self._setup("/exceptionreplay/recursion?depth=20", "recursion exception depth 20")

    def test_exception_replay_recursion_20(self):
        self._assert("exception_replay_recursion_20", ["recursion exception depth 20"])
        self._validate_recursion_snapshots(self.snapshots, 9)

    def setup_exception_replay_recursion_20_entry_frame(self):
        self._setup("/exceptionreplay/recursion?depth=20", "recursion exception depth 20")

    def test_exception_replay_recursion_20_entry_frame(self):
        self._assert("exception_replay_recursion_20", ["recursion exception depth 20"])
        # The outermost user frame is captured on top of DD_EXCEPTION_REPLAY_CAPTURE_MAX_FRAMES frames
        self._validate_recursion_snapshots(self.snapshots, 10)

    def setup_exception_replay_recursion_inlined(self):
        self._setup("/exceptionreplay/recursion_inline?depth=4", "recursion exception depth 4")

    def test_exception_replay_recursion_inlined(self):
        self._assert("exception_replay_recursion_4", ["recursion exception depth 4"])
        self._validate_recursion_snapshots(self.snapshots, 4)

    ############ Inner ############
    def setup_exception_replay_inner(self):
        self._setup("/exceptionreplay/inner", "outer exception")

    def test_exception_replay_inner(self):
        self._assert("exception_replay_inner", ["outer exception"])

    ############ Rock Paper Scissors ############
    def setup_exception_replay_rockpaperscissors(self):
        self.weblog_responses: list[object] = []

        retries = 0
        timeout = _timeout_first

        shapes: dict[str, bool] = {"rock": False, "paper": False, "scissors": False}

        while not all(shapes.values()) and retries < _max_retries:
            for shape, shape_found in shapes.items():
                logger.debug(f"{shape} found: {shape_found}, retry #{retries}")

                if shape_found:
                    continue

                logger.debug(f"Waiting for snapshot for shape: {shape}, retry #{retries}")

                shapes[shape] = self._send_request_until_captured(f"/exceptionreplay/rps?shape={shape}", shape, timeout)

                timeout = _timeout_next

            retries += 1

    def test_exception_replay_rockpaperscissors(self):
        self._assert("exception_replay_rockpaperscissors", ["rock", "paper", "scissors"])

    ############ Multiple Stack Frames ############
    def setup_exception_replay_multiframe(self):
        self._setup("/exceptionreplay/multiframe", "multiple stack frames exception")

    def test_exception_replay_multiframe(self):
        self._assert("exception_replay_multiframe", ["multiple stack frames exception"])

    ############ Async ############
    def setup_exception_replay_async(self):
        self._setup("/exceptionreplay/async", "async exception")

    def test_exception_replay_async(self):
        self._assert("exception_replay_async", ["async exception"])

    ############ No capture reason ############
    no_capture_reason_span_found = False

    def _setup_no_capture_exception(self, exception_key: str):
        self.send_weblog_request(f"/exceptionreplay/{exception_key}")
        self.wait_for_no_capture_reason_span(exception_key, _timeout_next)

    def _test_no_capture_exception(self, exception_key: str, expected_reason: str):
        self.collect()
        self.assert_all_weblog_responses_ok(expected_code=500)
        self._validate_no_capture_reason(exception_key, expected_reason)

    ############ dotnet OutOfMemoryException Test ############
    def setup_exception_replay_outofmemory(self):
        self._setup_no_capture_exception("outofmemory")

    @slow
    def test_exception_replay_outofmemory(self):
        self._test_no_capture_exception("outofmemory", "NonSupportedExceptionType")

    ############ .NET StackOverflowException Test ############
    def setup_exception_replay_stackoverflow(self):
        self._setup_no_capture_exception("stackoverflow")

    @slow
    def test_exception_replay_stackoverflow(self):
        self._test_no_capture_exception("stackoverflow", "NonSupportedExceptionType")

    ############ .NET First Hit Exception Test ############
    def setup_exception_replay_firsthit(self):
        self._setup_no_capture_exception("firsthit")

    @slow
    def test_exception_replay_firsthit(self):
        self._test_no_capture_exception("firsthit", "FirstOccurrence")

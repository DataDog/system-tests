# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2021 Datadog, Inc.

import tests.debugger.utils as debugger
from utils import context, features, missing_feature, scenarios, slow


class BaseDebuggerProbeStatusTest(debugger.BaseDebuggerTest):
    """Base class with common methods for status probe tests"""

    expected_diagnostics: dict[str, debugger.ProbeStatus] = {}
    expect_error_on_missing_symbol: bool = False

    def _setup(
        self,
        probes_name: str,
        probe_type: str,
        *,
        path_prefix: str = "",
        uppercase_source_files: bool = False,
        use_backslashes: bool = False,
        expected_status: debugger.ProbeStatus = "INSTALLED",
    ) -> None:
        self.initialize_weblog_remote_config()

        ### prepare probes
        probes = debugger.read_probes(probes_name)

        for probe in probes:
            if probe["where"]["typeName"] == "NotReallyExists":
                suffix = "received"
            else:
                suffix = "installed"
            probe["id"] = debugger.generate_probe_id(probe_type, suffix)

        self.set_probes(
            probes,
            path_prefix=path_prefix,
            uppercase_source_files=uppercase_source_files,
            use_backslashes=use_backslashes,
        )

        # The Go debugger can report an ERROR status if a symbol is missing
        # because it knows definitively that a symbol will not later show up.
        if context.library == "golang":
            self.expect_error_on_missing_symbol = True

        ### set expected
        self.expected_diagnostics = {}
        for probe in self.probe_definitions:
            if probe["id"].endswith("installed"):
                self.expected_diagnostics[probe["id"]] = expected_status
            elif self.expect_error_on_missing_symbol:
                self.expected_diagnostics[probe["id"]] = "ERROR"
            else:
                self.expected_diagnostics[probe["id"]] = "RECEIVED"

        ### send requests
        self.send_rc_probes()
        statuses: list[debugger.ProbeStatus] = ["INSTALLED", "RECEIVED"]
        if expected_status == "ERROR":
            statuses = ["ERROR"]
        if not self.wait_for_all_probes(statuses=statuses):
            self.setup_failures.append(f"Timed out waiting for probe diagnostics: {self.probe_ids}")

    def _assert(self):
        self.collect()

        self.assert_setup_ok()
        self.assert_rc_state_not_error()
        self._validate_diagnostics()

    def _validate_diagnostics(self):
        def _check_probe_status(expected_id: str, expected_status: debugger.ProbeStatus):
            if expected_id not in self.probe_diagnostics:
                return f"Probe {expected_id} was not received."

            probe_data = self.probe_diagnostics[expected_id]
            actual_status = probe_data["status"]

            if actual_status != expected_status:
                return f"Received probe {expected_id} with status {actual_status}. Expected {expected_status}"
            return None

        assert self.probe_diagnostics, "Probes were not received"

        errors = []
        for expected_id, expected_status in self.expected_diagnostics.items():
            error_message = _check_probe_status(expected_id, expected_status)
            if error_message is not None:
                errors.append(error_message)

        assert not errors, "Probe status errors:\n" + "\n".join(errors)


@features.debugger_method_probe
@scenarios.debugger_expression_language
@slow
@missing_feature(context.library == "golang" and context.agent_version < "7.71.0-rc.1", reason="Not yet implemented")
class Test_Debugger_Method_Probe_Statuses(BaseDebuggerProbeStatusTest):
    """Tests for method-level probe status"""

    ############ log method probe ############
    def setup_log_method_status(self):
        self._setup("probe_status_log_method", probe_type="log")

    def test_log_method_status(self):
        self._assert()

    ############ metric probe ############
    def setup_metric_status(self):
        self._setup("probe_status_metric", probe_type="metric")

    def test_metric_status(self):
        self._assert()

    ############ span probe ############
    def setup_span_method_status(self):
        self._setup("probe_status_span", probe_type="span")

    def test_span_method_status(self):
        self._assert()

    ############ span decoration probe ############
    def setup_span_decoration_method_status(self):
        self._setup("probe_status_spandecoration", probe_type="decor")

    def test_span_decoration_method_status(self):
        self._assert()


@features.debugger_line_probe
@scenarios.debugger_expression_language
class Test_Debugger_Line_Probe_Statuses(BaseDebuggerProbeStatusTest):
    """Tests for line-level probe status"""

    ############ log line probe ############
    def setup_log_line_status(self):
        self._setup("probe_status_log_line", probe_type="log")

    @slow
    def test_log_line_status(self):
        self._assert()

    ############ log line probe with unknown path prefix ############
    def setup_probe_status_log_line_with_unknown_path_prefix(self):
        self._setup("probe_status_log_line", "log", path_prefix="unknown-prefix")

    def test_probe_status_log_line_with_unknown_path_prefix(self):
        # Validate that the source file actually contains a path separator to ensure
        # this test is meaningful (i.e., it's actually testing prefix stripping)
        for probe in self.probe_definitions:
            assert "where" in probe, "`where` object missing in probe"
            assert "sourceFile" in probe["where"], (
                "Test expects source `sourceFile` to be present in `where` object."
                "This suggests the tracer's source path doesn't include subdirectories "
                "making this edge case test meaningless."
            )

            source_file = probe["where"]["sourceFile"]
            assert isinstance(source_file, str), (
                f"Test expects source `sourceFile` to be a string in `where` object, got `{source_file}`"
                "This suggests the tracer's source path doesn't include subdirectories "
                "making this edge case test meaningless."
            )

            assert "/" in source_file or "\\" in source_file, (
                f"Test expects source file to contain a path separator, but got: {source_file}. "
                f"This suggests the tracer's source path doesn't include subdirectories, "
                f"making this edge case test meaningless. See DEBUG-5101 for .NET."
            )

        self._assert()

    ############ log line probe with different casing ############
    def setup_probe_status_log_line_with_different_casing(self):
        self._setup("probe_status_log_line", "log", uppercase_source_files=True)

    def test_probe_status_log_line_with_different_casing(self):
        # Validate that the source file was actually uppercased to ensure this test is meaningful
        for probe in self.probe_definitions:
            assert "where" in probe
            assert "sourceFile" in probe["where"]

            source_file = probe["where"]["sourceFile"]
            assert isinstance(source_file, str)

            assert source_file.isupper(), (
                f"Test expects source file to be uppercased, but got: {source_file}. "
                f"This suggests the uppercase transformation didn't work."
            )

        self._assert()

    ############ log line probe with rejected source file ############
    def setup_probe_status_log_line_rejects_unknown_path_prefix(self) -> None:
        self._setup("probe_status_log_line", "log", path_prefix="unknown-prefix", expected_status="ERROR")

    def test_probe_status_log_line_rejects_unknown_path_prefix(self) -> None:
        # Go requires the source file to match a recorded path, not just share its basename.
        for probe in self.probe_definitions:
            assert probe["where"]["sourceFile"].startswith("unknown-prefix/")

        self._assert()

    def setup_probe_status_log_line_rejects_different_casing(self) -> None:
        self._setup("probe_status_log_line", "log", uppercase_source_files=True, expected_status="ERROR")

    def test_probe_status_log_line_rejects_different_casing(self) -> None:
        # Source-file matching in Go is case-sensitive.
        for probe in self.probe_definitions:
            assert probe["where"]["sourceFile"].isupper()

        self._assert()

    ############ log line probe with Windows path ############
    def setup_probe_status_log_line_with_windows_path(self):
        self._setup("probe_status_log_line", "log", use_backslashes=True)

    def test_probe_status_log_line_with_windows_path(self):
        # Validate that the source file actually contains backslashes to ensure
        # this test is meaningful (i.e., it's actually testing Windows path handling)
        for probe in self.probe_definitions:
            assert "where" in probe
            assert "sourceFile" in probe["where"]

            source_file = probe["where"]["sourceFile"]
            assert isinstance(source_file, str)

            assert "\\" in source_file, (
                f"Test expects source file to contain backslashes for Windows path testing, "
                f"but got: {source_file}. This suggests the tracer's source path doesn't include "
                f"subdirectories, making this edge case test meaningless. See DEBUG-5108 for .NET."
            )

        self._assert()

    ############ metric line probe ############
    def setup_metric_line_status(self):
        self._setup("probe_status_metric_line", probe_type="metric")

    @slow
    def test_metric_line_status(self):
        self._assert()

    ############ span decoration line probe ############
    def setup_span_decoration_line_status(self):
        self._setup("probe_status_spandecoration_line", probe_type="decor")

    @slow
    def test_span_decoration_line_status(self):
        self._assert()

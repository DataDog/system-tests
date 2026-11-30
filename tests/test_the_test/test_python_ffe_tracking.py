"""Regression controls for isolated optional-hook execution and activation."""

import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from utils import pytest, scenarios
from utils._context.component_version import Version
from utils.build.docker.python.parametric.apm_test_client import ffe_tracking as probe
from utils.manifest import Manifest, TestDeclaration


@scenarios.test_the_test
def test_tracking_probe_is_bounded_and_retains_agent_routing() -> None:
    with (
        patch.dict(os.environ, {"PYTHONPATH": "private-bootstrap", "DD_TRACE_AGENT_URL": "http://test-agent:8126"}),
        patch.object(
            probe.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout='{"status":"READY"}')
        ) as run,
    ):
        assert probe.invoke({"scenario": "switches"}) == {"status": "READY"}
    command = run.call_args.args[0]
    assert command[:2] == [sys.executable, "-I"]
    assert Path(command[2]) == Path(probe.__file__).resolve()
    assert json.loads(command[3]) == {"scenario": "switches"}
    assert run.call_args.kwargs["timeout"] == 10
    assert run.call_args.kwargs["check"] is True
    assert "PYTHONPATH" not in run.call_args.kwargs["env"]
    assert run.call_args.kwargs["env"]["DD_TRACE_AGENT_URL"] == "http://test-agent:8126"


@scenarios.test_the_test
@pytest.mark.parametrize("stdout", ["[]", "not-json"])
def test_tracking_probe_rejects_invalid_child_output(stdout: str) -> None:
    with (
        patch.object(probe.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout=stdout)),
        pytest.raises(ValueError),
    ):
        probe.invoke({"scenario": "switches"})


@scenarios.test_the_test
def test_tracking_probe_rejects_unknown_scenarios_before_sdk_imports() -> None:
    with pytest.raises(ValueError, match="Unsupported standalone Python tracking scenario"):
        probe.run_probe({"scenario": "private-unknown"})


@scenarios.test_the_test
@pytest.mark.parametrize("error", [subprocess.TimeoutExpired("python", 10), subprocess.CalledProcessError(1, "python")])
def test_tracking_probe_does_not_hide_child_failures(error: subprocess.SubprocessError) -> None:
    with patch.object(probe.subprocess, "run", side_effect=error), pytest.raises(type(error)):
        probe.invoke({"scenario": "switches"})


@scenarios.test_the_test
@pytest.mark.parametrize("library", ["cpp", "dotnet", "golang", "java", "nodejs", "php", "python", "ruby", "rust"])
def test_unreleased_tracking_is_explicitly_gated_for_every_library(library: str) -> None:
    manifest = Manifest({library: Version("99.0.0")}, "parametric")
    path = "tests/parametric/test_ffe/test_core_provider_tracking.py::Test_FFE_Core_Provider_Tracking::test_independent_tracking_and_shutdown"
    declarations = manifest.get_declarations(path)
    expected = TestDeclaration.MISSING_FEATURE if library == "python" else TestDeclaration.INCOMPLETE_TEST_APP
    assert [declaration.value for declaration in declarations] == [expected]

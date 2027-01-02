"""The Python provider probe isolates its child and does not hide failures."""

import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from utils import pytest, scenarios
from utils._context.component_version import Version
from utils.build.docker.python.parametric.apm_test_client import ffe_core_provider as probe
from utils.manifest import Manifest, TestDeclaration


@scenarios.test_the_test
def test_python_provider_probe_uses_an_isolated_bounded_child() -> None:
    completed = subprocess.CompletedProcess([], 0, stdout='{"status":"READY"}', stderr="")
    with (
        patch.dict(os.environ, {"PYTHONPATH": "bootstrap", "PYTHONINSPECT": "1", "DD_SITE": "datad0g.com"}),
        patch.object(probe.subprocess, "run", return_value=completed) as run,
    ):
        result = probe.invoke({"operation": "baseline-bootstrap"})
    assert result == {"status": "READY"}
    command = run.call_args.args[0]
    assert command[:2] == [sys.executable, "-I"]
    assert Path(command[2]) == Path(probe.__file__).resolve()
    assert json.loads(command[3]) == {"operation": "baseline-bootstrap"}
    assert run.call_args.kwargs["timeout"] == 10
    assert run.call_args.kwargs["check"] is True
    assert "PYTHONPATH" not in run.call_args.kwargs["env"]
    assert "PYTHONINSPECT" not in run.call_args.kwargs["env"]
    assert run.call_args.kwargs["env"]["DD_SITE"] == "datad0g.com"


@scenarios.test_the_test
@pytest.mark.parametrize("stdout", ["not-json", "[]"])
def test_python_provider_probe_rejects_invalid_child_output(stdout: str) -> None:
    with (
        patch.object(probe.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout=stdout)),
        pytest.raises(ValueError),
    ):
        probe.invoke({"operation": "baseline-bootstrap"})


@scenarios.test_the_test
@pytest.mark.parametrize(
    "error",
    [subprocess.CalledProcessError(1, "python"), subprocess.TimeoutExpired("python", 10)],
)
def test_python_provider_probe_preserves_child_failures(error: subprocess.SubprocessError) -> None:
    with patch.object(probe.subprocess, "run", side_effect=error), pytest.raises(type(error)):
        probe.invoke({"operation": "baseline-bootstrap"})


@scenarios.test_the_test
def test_python_provider_probe_rejects_unknown_operations_before_sdk_imports() -> None:
    with pytest.raises(ValueError, match="Unsupported standalone Python provider operation"):
        probe.run_probe({"operation": "private-unknown-operation"}, probe.NetworkObserver())


@scenarios.test_the_test
def test_python_provider_probe_blocks_real_network_apis() -> None:
    script = """
import http.client
import json
import runpy
import socket
import sys
namespace = runpy.run_path(sys.argv[1])
observer = namespace['NetworkObserver']()
observer.install()
for operation in (
    lambda: http.client.HTTPConnection('127.0.0.1', 9).request('GET', '/'),
    lambda: socket.create_connection(('127.0.0.1', 9)),
):
    try:
        operation()
    except RuntimeError:
        continue
    raise AssertionError('Network attempt was not rejected')
print(json.dumps({'httpRequests': observer.http_requests, 'networkAttempts': observer.network_attempts}))
"""
    child = subprocess.run(
        [sys.executable, "-I", "-c", script, str(Path(probe.__file__).resolve())],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    assert json.loads(child.stdout) == {"httpRequests": 1, "networkAttempts": 1}


@scenarios.test_the_test
def test_python_provider_baseline_has_only_its_missing_feature_gate() -> None:
    manifest = Manifest({"python": Version("99.0.0")}, "parametric")
    path = "tests/parametric/test_ffe/test_core_provider.py"
    baseline = manifest.get_declarations(f"{path}::Test_FFE_Core_Provider_Rules_Baseline::test_local_rules_bootstrap")
    advanced = manifest.get_declarations(f"{path}::Test_FFE_Core_Provider::test_synchronous_bootstrap")
    assert [declaration.value for declaration in baseline] == [TestDeclaration.MISSING_FEATURE]
    assert [declaration.value for declaration in advanced] == [TestDeclaration.INCOMPLETE_TEST_APP]

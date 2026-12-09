"""Usage and crash telemetry of local runs: utils/usage_telemetry.py and utils/scripts/telemetry.sh

The HTTP call is mocked, or replaced by the debug output: the real endpoint is never hit.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any
from unittest.mock import MagicMock

from utils import features, pytest, scenarios
from utils import usage_telemetry
from utils.usage_telemetry import Run, flag_names, is_enabled, send, stack_fingerprint

REPO_ROOT = Path(__file__).resolve().parents[2]
HOME = str(Path.home())
MESSAGE = f"cannot read {HOME}/token.txt on private-host.corp for jane.doe@example.com"
RUN_ID = "3695c5ba-b609-4d0f-a797-37b1f73b0b8b"
PREFIX = "system-tests telemetry (not sent): "
# a pytest plugin that re-enables telemetry in MOCK_THE_TEST runs, which are silent otherwise
UNSILENCE = "from utils.usage_telemetry import run\ndef pytest_sessionstart(session):\n    run.self_test = False\n"
CRASH = "def pytest_sessionstart(session):\n    raise RuntimeError('private-host.corp')\n"


def _env(**extra: str) -> dict[str, str]:
    """No CI nor opt-out variables, whatever the environment of the test"""
    return {"PATH": os.environ["PATH"], "HOME": HOME, "SYSTEM_TESTS_TELEMETRY_DEBUG": "1", **extra}


def _payloads(stderr: str) -> list[dict[str, Any]]:
    return [json.loads(line.removeprefix(PREFIX)) for line in stderr.splitlines() if line.startswith(PREFIX)]


def _raise_with_message() -> None:
    raise RuntimeError(MESSAGE)


def _exception(func: Any) -> BaseException:  # noqa: ANN401
    try:
        func()
    except BaseException as exc:
        return exc
    raise AssertionError


@scenarios.test_the_test
@features.not_reported
class Test_Payload:
    @pytest.mark.parametrize(
        "env",
        [
            {"CI": "1"},
            {"GITLAB_CI": "1"},
            {"GITHUB_ACTIONS": "1"},
            {"DO_NOT_TRACK": "1"},
            {"SYSTEM_TESTS_TELEMETRY": "False"},
        ],
    )
    def test_disabled(self, env: dict[str, str]):
        assert is_enabled({})
        assert not is_enabled(env)

    def test_flag_names_have_no_value(self):
        args = ["-S", "DEFAULT", "-k", "expr", f"--weblog={HOME}", "-n4", "-vv", "tests/x.py", "--nope", "--", "-x"]
        assert flag_names(args, {"-S", "-k", "--weblog", "-n", "-v", "-x"}) == ["-S", "-k", "--weblog", "-n", "-v"]

    def test_stack_is_repo_relative(self):
        outside = compile("def f():\n    raise ValueError\n", f"{HOME}/private/outside.py", "exec")
        namespace: dict[str, Any] = {}
        exec(outside, namespace)  # noqa: S102

        assert stack_fingerprint(_exception(namespace["f"]).__traceback__)[-1].endswith(":_exception")
        assert stack_fingerprint(_exception(lambda: json.loads("{")).__traceback__)[-1].endswith(":<lambda>")
        frames = stack_fingerprint(_exception(_raise_with_message).__traceback__)
        assert frames[-1].startswith("tests/test_the_test/test_usage_telemetry.py:")
        assert frames[-1].endswith(":_raise_with_message")

    def test_no_personal_data(self, monkeypatch: pytest.MonkeyPatch):
        """Home directory, hostnames, emails and exception messages never reach the payload"""
        monkeypatch.setenv("DOCKER_HOST", f"unix://{HOME}/.colima/default/docker.sock")
        run = Run()
        run.run_id, run.scenario = RUN_ID, "DEFAULT"
        run.components = {"library": "python", "library_version": f"{HOME}/dd-trace-py", "weblog": "flask-poc"}
        run.add_tests(["tests/test_smoke.py::Test_A::test_a", f"{HOME}/tests/test_x.py::T::t"])
        run.add_outcome("failed", "tests/test_smoke.py::Test_A::test_a")
        run.add_outcome("failed", f"{HOME}/tests/test_x.py::T::t")
        run.record_docker_info({"OperatingSystem": "Ubuntu", "Name": "private-host.corp", "ServerVersion": "29.2.1"})
        run.record_failed_container(f"private-host.corp{HOME}")
        run.phase = "warmup"
        run.record_exception(_exception(_raise_with_message))
        payload = run.payload({"USER": "jane.doe", "HOSTNAME": "private-host.corp"})
        serialized = json.dumps(payload)

        for secret in (HOME, "private-host", "jane.doe", "token.txt", "dd-trace-py", "cannot read"):
            assert secret not in serialized, f"{secret!r} leaked in {serialized}"
        assert (payload["service"], payload["level"], payload["status"]) == ("system-tests", "error", "crashed")
        assert payload["run_id"] == RUN_ID
        assert payload["config"]["library"] == "python"
        assert payload["config"]["library_version"] is None
        assert payload["config"]["test_files"] == ["tests/test_smoke.py"]
        assert payload["outcome"]["failed"] == 2
        assert payload["outcome"]["failed_tests"] == ["tests/test_smoke.py::Test_A::test_a"]
        assert payload["crash"]["exception_type"] == "RuntimeError"
        assert payload["crash"]["container"] is None
        assert payload["env"]["container_runtime"] == {
            "kind": "colima",
            "version": "29.2.1",
            "cpus": None,
            "memory_gb": None,
        }

    def test_send_never_blocks_nor_raises(self):
        poster = MagicMock(side_effect=OSError)
        send({"service": "system-tests"}, {}, poster=poster)
        assert json.loads(poster.call_args[0][0])["service"] == "system-tests"

        start = time.monotonic()
        send({}, {}, poster=lambda _: time.sleep(3))
        assert time.monotonic() - start < 2

    def test_debug_does_not_send(self, capsys: pytest.CaptureFixture[str]):
        poster = MagicMock()
        send({"service": "system-tests"}, {"SYSTEM_TESTS_TELEMETRY_DEBUG": "1"}, poster=poster)
        poster.assert_not_called()
        assert _payloads(capsys.readouterr().err)[0]["service"] == "system-tests"

    def test_post(self, monkeypatch: pytest.MonkeyPatch):
        urlopen = MagicMock()
        monkeypatch.setattr(usage_telemetry.urllib.request, "urlopen", urlopen)
        usage_telemetry.post(b"{}")
        request = urlopen.call_args[0][0]
        assert request.full_url == "https://mosaic-telemetry-logs.us1.ddbuild.io"
        assert request.get_method() == "POST"
        assert request.headers == {"Content-type": "application/json"}
        assert urlopen.call_args[1] == {"timeout": 0.5}


@scenarios.test_the_test
@features.not_reported
class Test_PytestRun:
    """Real pytest processes, with the debug output instead of the HTTP call"""

    def _run(self, tmp_path: Path, *args: str, plugin: str = "", **env: str) -> subprocess.CompletedProcess:
        (tmp_path / "telemetry_test_plugin.py").write_text(plugin)
        return subprocess.run(
            [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-p", "telemetry_test_plugin", *args],
            cwd=REPO_ROOT,
            env=_env(PYTHONPATH=str(tmp_path), SYSTEM_TESTS_RUN_ID=RUN_ID, **env),
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
        )

    def test_unknown_scenario_is_a_usage_error(self, tmp_path: Path):
        result = self._run(tmp_path, "-S", "NOT_A_SCENARIO")
        (payload,) = _payloads(result.stderr)
        assert payload["run_id"] == RUN_ID
        assert (payload["status"], payload["level"], payload["phase"]) == ("usage_error", "warn", "configure")
        assert payload["exit_code"] == result.returncode == 1
        assert payload["crash"] is None

    def test_crash_in_sessionstart(self, tmp_path: Path):
        result = self._run(tmp_path, "-S", "TODO", plugin=CRASH)
        (payload,) = _payloads(result.stderr)
        assert (payload["status"], payload["phase"]) == ("crashed", "warmup")
        assert payload["crash"]["phase"] == "warmup"
        assert payload["crash"]["exception_type"] == "RuntimeError"
        assert "private-host" not in result.stderr.split(PREFIX)[1]

    @pytest.mark.parametrize("xdist", [[], ["-n", "2"]])
    def test_outcomes(self, tmp_path: Path, xdist: list[str]):
        args = [
            "-S",
            "MOCK_THE_TEST",
            "-k",
            "test_pass or test_fail or test_xfail",
            "tests/test_the_test/test_junit.py",
        ]
        result = self._run(tmp_path, *args, *xdist, plugin=UNSILENCE)
        (payload,) = _payloads(result.stderr)
        assert (payload["status"], payload["phase"], payload["exit_code"]) == ("failed", "finished", 1)
        assert payload["config"]["scenario"] == "MOCK_THE_TEST"
        assert payload["config"]["test_files"] == ["tests/test_the_test/test_junit.py"]
        assert payload["config"]["tests_selected"] == 3
        assert payload["config"]["tests_deselected"] == (None if xdist else 9)
        assert {k: v for k, v in payload["outcome"].items() if v} == {
            "passed": 1,
            "failed": 1,
            "xfailed": 1,
            "failed_tests": ["tests/test_the_test/test_junit.py::Test_Cases::test_fail"],
        }

    def test_silent_for_self_tests_and_opt_out(self, tmp_path: Path):
        assert _payloads(self._run(tmp_path, "-S", "MOCK_THE_TEST", "tests/test_the_test/test_strict.py").stderr) == []
        assert _payloads(self._run(tmp_path, "-S", "NOT_A_SCENARIO", SYSTEM_TESTS_TELEMETRY="0").stderr) == []
        assert _payloads(self._run(tmp_path, "-S", "NOT_A_SCENARIO", CI="true").stderr) == []


def _bash(script: str, **env: str) -> subprocess.CompletedProcess:
    prologue = "set -euo pipefail\nsource utils/scripts/telemetry.sh\nst_telemetry_init run.sh\n"
    trap = 'trap \'rc=$?; st_telemetry_send "${rc}" || true; exit "${rc}"\' EXIT\n'
    return subprocess.run(
        ["bash", "-c", prologue + trap + script],
        cwd=REPO_ROOT,
        env=_env(**env),
        capture_output=True,
        text=True,
        check=False,
    )


@scenarios.test_the_test
@features.not_reported
class Test_Shell:
    def test_killed_pytest(self):
        result = _bash(
            "st_telemetry_set_phase pytest\nst_telemetry_add_scenario DEFAULT\nbash -c 'kill -9 $$'\necho no"
        )
        assert (result.returncode, result.stdout) == (137, "")
        (payload,) = _payloads(result.stderr)
        assert (payload["source"], payload["status"], payload["phase"], payload["exit_code"]) == (
            "run.sh",
            "killed",
            "pytest",
            137,
        )
        assert payload["config"]["scenarios"] == ["DEFAULT"]
        assert payload["run_id"] is not None

    def test_values_are_checked(self):
        result = _bash(
            f'st_telemetry_add_scenario \'BAD"\'\nst_telemetry_add_scenario "{HOME}"\nst_telemetry_set_phase "{HOME}"\nexit 3'
        )
        (payload,) = _payloads(result.stderr)
        assert (result.returncode, payload["config"]["scenarios"], payload["phase"]) == (3, [], None)

    @pytest.mark.parametrize("env", [{"CI": "true"}, {"DO_NOT_TRACK": "1"}, {"SYSTEM_TESTS_TELEMETRY": "false"}])
    def test_disabled(self, env: dict[str, str]):
        result = _bash("exit 4", **env)
        assert (result.returncode, result.stderr) == (4, "")

    def test_self_test_scenario(self):
        result = _bash('st_telemetry_add_scenario MOCK_THE_TEST\necho "$SYSTEM_TESTS_TELEMETRY"')
        assert (result.stdout, result.stderr) == ("0\n", "")

    def test_run_sh_keeps_its_exit_code(self):
        result = subprocess.run(
            ["./run.sh", "+nope"], cwd=REPO_ROOT, env=_env(), capture_output=True, text=True, check=False
        )
        (payload,) = _payloads(result.stderr)
        assert (result.returncode, payload["exit_code"], payload["phase"]) == (64, 64, "args")

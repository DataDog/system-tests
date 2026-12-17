"""Usage and crash telemetry of local runs: utils/usage_telemetry.py and run.sh

The HTTP call is mocked, or replaced by the debug output: the real endpoint is never hit.
"""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

from utils import features, pytest, scenarios
from utils import usage_telemetry
from utils.usage_telemetry import Run, is_enabled, send, stack_fingerprint

REPO_ROOT = Path(__file__).resolve().parents[2]
HOME = str(Path.home())
MESSAGE = f"cannot read {HOME}/token.txt on private-host.corp for jane.doe@example.com"
RUN_ID = "3695c5ba-b609-4d0f-a797-37b1f73b0b8b"
PREFIX = "system-tests telemetry (not sent): "
# re-enables telemetry in MOCK_THE_TEST runs, which are silent otherwise
UNSILENCE = "from utils.usage_telemetry import run\ndef pytest_sessionstart(session):\n    run.self_test = False\n"


def _plugin(hook: str, body: str) -> str:
    """A pytest plugin running ``body`` in pytest_configure (after conftest.py, which installs telemetry) or sessionstart"""
    return f"import pytest\n@pytest.hookimpl(trylast=True)\ndef pytest_{hook}(**kwargs):\n    {body}\n"


CRASH = "raise RuntimeError('private-host.corp')"
EXIT = "pytest.exit('docker is not running on private-host.corp', 1)"


def _env(**extra: str) -> dict[str, str]:
    """No CI nor opt-out variables, whatever the environment of the test.

    PYTHONPATH is kept: the nix shell installs the dependencies there, not in a venv
    """
    pythonpath = {"PYTHONPATH": os.environ["PYTHONPATH"]} if os.environ.get("PYTHONPATH") else {}
    return {"PATH": os.environ["PATH"], "HOME": HOME, "SYSTEM_TESTS_TELEMETRY_DEBUG": "1", **pythonpath, **extra}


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


def _report(when: str, outcome: str, nodeid: str = "tests/test_smoke.py::T::t", **kwargs: str) -> Any:  # noqa: ANN401
    return SimpleNamespace(
        when=when, outcome=outcome, nodeid=nodeid, skipped=outcome == "skipped", failed=outcome == "failed", **kwargs
    )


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

    def test_stack_is_repo_relative(self):
        outside = compile("def f():\n    raise ValueError\n", f"{HOME}/private/outside.py", "exec")
        namespace: dict[str, Any] = {}
        exec(outside, namespace)  # noqa: S102
        assert stack_fingerprint(_exception(namespace["f"]))[-1].endswith(":_exception")
        frames = stack_fingerprint(_exception(_raise_with_message))
        assert frames[-1].startswith("tests/test_the_test/test_usage_telemetry.py:")
        assert frames[-1].endswith(":_raise_with_message")

    def test_no_personal_data(self, monkeypatch: pytest.MonkeyPatch):
        """Home directory, hostnames, emails and exception messages never reach the payload"""
        run = Run()
        run.session = MagicMock(exitstatus=1)
        run.record_scenario("DEFAULT", self_test=False)
        run.add_tests(["tests/test_smoke.py::T::t", f"{HOME}/tests/x.py::T::t"])
        for report in (
            _report("call", "passed"),
            _report("call", "failed"),
            _report("call", "failed", f"tests/x.py::T::t[{HOME}]"),
            _report("setup", "failed"),
        ):
            run.pytest_runtest_logreport(report)
        run.container = f"private-host.corp{HOME}"
        run.record_crash(_exception(_raise_with_message))
        sent = MagicMock()
        monkeypatch.setattr(usage_telemetry, "send", sent)
        monkeypatch.setenv("SYSTEM_TESTS_RUN_ID", RUN_ID)
        run.pytest_unconfigure(MagicMock())
        payload = sent.call_args[0][0]

        for secret in (HOME, "private-host", "jane.doe", "token.txt", "cannot read"):
            assert secret not in json.dumps(payload), secret
        assert (payload["service"], payload["level"], payload["run_status"], payload["run_id"]) == (
            "system-tests",
            "error",
            "crashed",
            RUN_ID,
        )
        assert (payload["scenario"], payload["library"], payload["weblog"]) == ("DEFAULT", "java", "spring")
        assert (payload["tests_selected"], payload["passed"], payload["failed"]) == (2, 1, 2)
        assert payload["errors"] == 1
        assert "error" not in payload, "error.* is reserved by Datadog logs"
        assert "status" not in payload, "status is reserved by Datadog logs"
        assert "env" not in payload, "env is reserved by Datadog logs"
        assert set(payload["platform"]) == {"os", "arch", "python"}
        assert "test_files" not in payload
        assert "failed_tests" not in payload
        assert payload["crash"]["exception_type"] == "RuntimeError"
        assert payload["failed_container"] is None

    def test_send_never_blocks_nor_raises(self, capsys: pytest.CaptureFixture[str]):
        poster = MagicMock(side_effect=OSError)
        send({"service": "system-tests"}, {}, poster=poster)
        assert json.loads(poster.call_args[0][0])["service"] == "system-tests"
        start = time.monotonic()
        send({}, {}, poster=lambda _: time.sleep(3))
        assert time.monotonic() - start < 2
        send({"service": "system-tests"}, {"SYSTEM_TESTS_TELEMETRY_DEBUG": "1"}, poster=poster)
        assert poster.call_count == 1
        assert _payloads(capsys.readouterr().err)[0]["service"] == "system-tests"

    def test_post(self, monkeypatch: pytest.MonkeyPatch):
        urlopen = MagicMock()
        monkeypatch.setattr(usage_telemetry.urllib.request, "urlopen", urlopen)
        usage_telemetry.post(b"{}")
        request = urlopen.call_args[0][0]
        assert (request.full_url, request.get_method()) == ("https://mosaic-telemetry-logs.us1.ddbuild.io", "POST")
        assert (request.headers, urlopen.call_args[1]) == ({"Content-type": "application/json"}, {"timeout": 0.5})

    def test_hooks_never_fail_the_run(self, monkeypatch: pytest.MonkeyPatch):
        """A bug in telemetry is swallowed, e.g. the "rerun" outcome of pytest-rerunfailures, but not pytest.exit()"""
        run = Run()
        run.pytest_runtest_logreport(_report("call", "rerun"))
        run.pytest_collection_finish(None)  # type: ignore[arg-type]
        run.pytest_unconfigure(None)  # type: ignore[arg-type]
        monkeypatch.setattr(run, "record_crash", MagicMock(side_effect=RuntimeError))
        run.pytest_internalerror(MagicMock())
        hook = run.pytest_sessionstart(MagicMock())
        next(hook)
        with pytest.raises(StopIteration):
            hook.send(MagicMock(excinfo=(RuntimeError, RuntimeError(), None)))
        monkeypatch.setattr(run, "record_crash", MagicMock(side_effect=KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            run.pytest_internalerror(MagicMock())


@scenarios.test_the_test
@features.not_reported
class Test_RealRuns:
    """Real pytest and run.sh processes, with the debug output instead of the HTTP call"""

    def _pytest(
        self, tmp_path: Path, *args: str, plugin: str = "", python: str = sys.executable, **env: str
    ) -> subprocess.CompletedProcess:
        (tmp_path / "telemetry_test_plugin.py").write_text(plugin)
        pythonpath = os.pathsep.join(filter(None, [str(tmp_path), env.pop("PYTHONPATH", os.environ.get("PYTHONPATH"))]))
        return subprocess.run(
            [python, "-m", "pytest", "-p", "no:cacheprovider", "-p", "telemetry_test_plugin", *args],
            cwd=REPO_ROOT,
            env=_env(PYTHONPATH=pythonpath, SYSTEM_TESTS_RUN_ID=RUN_ID, **env),
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
        )

    def test_dependencies_from_pythonpath(self, tmp_path: Path):
        """Like in the nix shell: no venv, the dependencies are found through PYTHONPATH"""
        site_packages = os.pathsep.join(path for path in sys.path if path.endswith("site-packages"))
        python = getattr(sys, "_base_executable", sys.executable)  # the interpreter of the venv, if any
        result = self._pytest(tmp_path, "-S", "NOT_A_SCENARIO", python=python, PYTHONPATH=site_packages)
        (payload,) = _payloads(result.stderr)
        assert (payload["run_status"], payload["exit_code"], result.returncode) == ("usage_error", 1, 1)

    def test_help_without_docker(self, tmp_path: Path):
        """Without -S, --help configures the DEFAULT scenario, which needs docker: pytest exits before the help"""
        (tmp_path / "docker").write_text("#!/usr/bin/env bash\nexit 1\n")  # a docker CLI with no context
        (tmp_path / "docker").chmod(0o755)
        path = f"{tmp_path}:{os.environ['PATH']}"
        result = self._pytest(tmp_path, "--help", PATH=path, DOCKER_HOST=f"unix://{tmp_path}/no-docker.sock")
        (payload,) = _payloads(result.stderr)
        assert (payload["run_status"], payload["level"], payload["phase"], payload["exit_code"]) == (
            "environment_error",
            "warn",
            "configure",
            1,
        )
        assert result.returncode == 1
        assert "Connection refused to docker daemon" in result.stdout + result.stderr

    def test_unknown_scenario_is_a_usage_error(self, tmp_path: Path):
        (payload,) = _payloads(self._pytest(tmp_path, "-S", "NOT_A_SCENARIO").stderr)
        assert (payload["run_status"], payload["level"], payload["phase"], payload["exit_code"]) == (
            "usage_error",
            "warn",
            "configure",
            1,
        )
        assert payload["crash"] is None
        assert payload["run_id"] == RUN_ID

    @pytest.mark.parametrize(
        ("hook", "body", "expected", "crash_type"),
        [
            ("sessionstart", CRASH, ("crashed", "error", "warmup", 3), "RuntimeError"),
            ("configure", CRASH, ("crashed", "error", "configure", 3), "RuntimeError"),
            ("sessionstart", EXIT, ("environment_error", "warn", "warmup", 1), None),
            ("configure", EXIT, ("environment_error", "warn", "configure", 1), None),
            ("sessionstart", "pytest.exit('agent failed to start')", ("environment_error", "warn", "warmup", 2), None),
            ("sessionstart", "pytest.exit('nothing to do', 0)", ("passed", "info", "warmup", 0), None),
            ("sessionstart", "raise KeyboardInterrupt", ("interrupted", "info", "warmup", 2), None),
            ("configure", "raise KeyboardInterrupt", ("interrupted", "info", "configure", 2), None),
        ],
    )
    def test_crashes(self, tmp_path: Path, hook: str, body: str, expected: tuple, crash_type: str | None):
        result = self._pytest(tmp_path, "-S", "TODO", plugin=_plugin(hook, body))
        (payload,) = _payloads(result.stderr)
        assert (payload["run_status"], payload["level"], payload["phase"], payload["exit_code"]) == expected
        assert result.returncode == expected[3]
        if crash_type is None:
            assert payload["crash"] is None
        else:
            assert (payload["crash"]["phase"], payload["crash"]["exception_type"]) == (expected[2], crash_type)
        assert "private-host" not in result.stderr.split(PREFIX)[1]

    @pytest.mark.parametrize(
        ("args", "expected"),
        [
            (["-S", "TODO", "--help"], ("usage_error", "info", "configure", 0)),
            (["-S", "TODO", "--markers"], ("usage_error", "info", "configure", 0)),
            (["-S", "TODO", "--declaration-report"], ("passed", "info", "setup", 0)),
        ],
    )
    def test_early_exits(self, tmp_path: Path, args: list[str], expected: tuple):
        result = self._pytest(tmp_path, *args)
        (payload,) = _payloads(result.stderr)
        assert (payload["run_status"], payload["level"], payload["phase"], payload["exit_code"]) == expected
        assert result.returncode == 0

    @pytest.mark.parametrize("flag", ["--help", "--markers"])
    @pytest.mark.parametrize(
        ("body", "expected", "crash_type"),
        [
            (CRASH, ("crashed", "error", "configure", 1), "RuntimeError"),
            (EXIT, ("environment_error", "warn", "configure", 1), None),
            ("raise KeyboardInterrupt", ("interrupted", "info", "configure", 130), None),
        ],
    )
    def test_configure_failure_with_help(
        self, tmp_path: Path, flag: str, body: str, expected: tuple, crash_type: str | None
    ):
        """With --help or --markers, pytest configures outside the session: a failure must not look like help output"""
        result = self._pytest(tmp_path, "-S", "TODO", flag, plugin=_plugin("configure", body))
        (payload,) = _payloads(result.stderr)
        assert (payload["run_status"], payload["level"], payload["phase"], payload["exit_code"]) == expected
        # a process killed by SIGINT (-2) is the exit status 130 of a shell
        assert (128 - result.returncode if result.returncode < 0 else result.returncode) == expected[3]
        assert (payload["crash"] or {}).get("exception_type") == crash_type
        assert "private-host" not in json.dumps(payload)

    def test_wrong_test_path_is_a_usage_error(self, tmp_path: Path):
        (payload,) = _payloads(self._pytest(tmp_path, "-S", "TODO", "tests/does_not_exist.py").stderr)
        assert (payload["run_status"], payload["level"], payload["exit_code"]) == ("usage_error", "warn", 4)

    @pytest.mark.parametrize("xdist", [[], ["-n", "2"]])
    def test_outcomes(self, tmp_path: Path, xdist: list[str]):
        args = [
            "-S",
            "MOCK_THE_TEST",
            "-k",
            "test_pass or test_fail or test_xfail",
            "tests/test_the_test/test_junit.py",
        ]
        (payload,) = _payloads(self._pytest(tmp_path, *args, *xdist, plugin=UNSILENCE).stderr)
        assert (payload["run_status"], payload["phase"], payload["exit_code"]) == ("failed", "finished", 1)
        assert payload["tests_selected"] == 3
        assert (payload["passed"], payload["failed"], payload["xfailed"]) == (1, 1, 1)

    def test_silent_for_self_tests_and_opt_out(self, tmp_path: Path):
        assert (
            _payloads(self._pytest(tmp_path, "-S", "MOCK_THE_TEST", "tests/test_the_test/test_strict.py").stderr) == []
        )
        assert _payloads(self._pytest(tmp_path, "-S", "NOT_A_SCENARIO", SYSTEM_TESTS_TELEMETRY="0").stderr) == []
        assert _payloads(self._pytest(tmp_path, "-S", "NOT_A_SCENARIO", CI="true").stderr) == []

    @pytest.mark.parametrize(
        ("args", "env", "expected"),
        [
            (["+nope"], {}, {"exit_code": 64, "phase": "args", "level": "error", "scenarios": ""}),
            (["+y", "DEFAULT"], {}, {"exit_code": 0, "phase": "finished", "level": "info", "scenarios": "DEFAULT"}),
            (["NOT_A_SCENARIO"], {}, {"exit_code": 1, "phase": "pytest", "scenarios": "NOT_A_SCENARIO"}),
            (["+nope"], {"CI": "true"}, None),
            (["+nope"], {"SYSTEM_TESTS_TELEMETRY": "False"}, None),
            (["+y", "MOCK_THE_TEST"], {}, None),
        ],
    )
    def test_run_sh(self, args: list[str], env: dict[str, str], expected: dict[str, Any] | None):
        # IN_NIX_SHELL: use the current python, run.sh must not (re)build a venv
        path = f"{Path(sys.executable).parent}:{os.environ['PATH']}"
        result = subprocess.run(
            ["./run.sh", *args],
            cwd=REPO_ROOT,
            env=_env(PATH=path, IN_NIX_SHELL="1", **env),
            capture_output=True,
            text=True,
            check=False,
        )
        payloads = _payloads(result.stderr)
        if expected is None:
            assert payloads == []
        else:
            assert result.returncode == expected["exit_code"]
            assert payloads[-1].items() >= {"source": "run.sh", **expected}.items()
            assert len({payload["run_id"] for payload in payloads}) == 1, "pytest reuses the run id of run.sh"

    def test_run_sh_without_uuidgen(self, tmp_path: Path):
        """The kernel generates the run id when uuidgen is missing, and a missing run id never fails the run"""
        (tmp_path / "uuidgen").write_text("#!/usr/bin/env bash\nexit 127\n")
        (tmp_path / "uuidgen").chmod(0o755)
        env = _env(PATH=f"{tmp_path}:{os.environ['PATH']}")
        result = subprocess.run(
            ["./run.sh", "+nope"], cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=False
        )
        assert result.returncode == 64
        run_id = _payloads(result.stderr)[-1]["run_id"]
        if Path("/proc/sys/kernel/random/uuid").exists():
            assert re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", run_id), run_id
        else:
            assert run_id == ""

    def test_run_sh_docker_mode_forwards_telemetry_variables(self, tmp_path: Path):
        (tmp_path / "docker").write_text("#!/usr/bin/env bash\n")  # a docker that does nothing
        (tmp_path / "docker").chmod(0o755)
        env = _env(PATH=f"{tmp_path}:{os.environ['PATH']}")
        result = subprocess.run(
            ["./run.sh", "+d", "+y", "DEFAULT"], cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=False
        )
        assert result.returncode == 0, result.stderr
        expected = (
            "-e SYSTEM_TESTS_RUN_ID -e SYSTEM_TESTS_TELEMETRY -e SYSTEM_TESTS_TELEMETRY_DEBUG -e DO_NOT_TRACK -e CI "
        )
        assert expected in result.stdout

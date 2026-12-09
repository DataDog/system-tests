"""Usage and crash telemetry of local runs: utils/usage_telemetry and utils/scripts/telemetry.sh

The HTTP call is always mocked, or replaced by the debug output: the real endpoint is never hit.
"""

from collections.abc import Callable
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import time
from types import SimpleNamespace, TracebackType
from typing import Any
from unittest.mock import MagicMock, patch

from utils import features, pytest, scenarios
from utils import usage_telemetry
from utils.usage_telemetry import _payload, _send
from utils.usage_telemetry._payload import RunState, build_payload, container_runtime, flag_names, stack_fingerprint

REPO_ROOT = Path(__file__).resolve().parents[2]
TELEMETRY_SH = REPO_ROOT / "utils" / "scripts" / "telemetry.sh"
HOME = str(Path.home())
SECRET_HOST = "secret-host.corp.example"
SECRET_EMAIL = "jane.doe@example.com"
SECRET_MESSAGE = f"cannot open {HOME}/secret/token.txt on {SECRET_HOST} for {SECRET_EMAIL}"


def _clean_env(**extra: str) -> dict[str, str]:
    """An environment without CI nor opt-out variables, whatever the environment of the test is"""
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": HOME, **extra}


def _raise_inside_repo() -> None:
    raise RuntimeError(SECRET_MESSAGE)


def _traceback_of(func: Callable[[], Any]) -> BaseException:
    try:
        func()
    except BaseException as exc:
        return exc
    raise AssertionError("func did not raise")


def _exception_from_outside_repo() -> BaseException:
    """An exception raised by code that lives in the home directory, outside the repo"""
    code = compile("def outside():\n    raise ValueError('boom')\n", f"{HOME}/private/project/outside.py", "exec")
    namespace: dict[str, Any] = {}
    exec(code, namespace)  # noqa: S102
    return _traceback_of(namespace["outside"])


@scenarios.test_the_test
@features.not_reported
class Test_Enabled:
    def test_enabled_by_default(self):
        assert _send.is_enabled({})

    @pytest.mark.parametrize("name", ["CI", "GITLAB_CI", "GITHUB_ACTIONS"])
    def test_disabled_in_ci(self, name: str):
        assert not _send.is_enabled({name: "true"})

    @pytest.mark.parametrize("value", ["0", "false", "FALSE", " False "])
    def test_opt_out(self, value: str):
        assert not _send.is_enabled({"SYSTEM_TESTS_TELEMETRY": value})

    def test_do_not_track(self):
        assert not _send.is_enabled({"DO_NOT_TRACK": "1"})

    def test_other_values_keep_it_enabled(self):
        assert _send.is_enabled({"SYSTEM_TESTS_TELEMETRY": "1"})


@scenarios.test_the_test
@features.not_reported
class Test_Sanitizers:
    def test_flag_names_never_contain_values(self):
        known = {"-S", "-k", "--weblog", "-n", "-v", "-x", "-p"}
        args = [
            "-S",
            "DEFAULT",
            "-k",
            "secret_expression",
            f"--weblog={HOME}/my-weblog",
            "-n4",
            "-vv",
            "tests/test_smoke.py",
            "--not-an-option",
            "-p",
            "no:warnings",
            "--",
            "-x",
        ]
        assert flag_names(args, known) == ["-S", "-k", "--weblog", "-n", "-v", "-p"]

    def test_stack_fingerprint_is_repo_relative(self):
        exc = _traceback_of(_raise_inside_repo)
        frames = stack_fingerprint(exc.__traceback__)

        assert frames, "frames of this file are inside the repo"
        assert all(frame.startswith("tests/test_the_test/test_usage_telemetry.py:") for frame in frames)
        assert frames[-1].endswith(":_raise_inside_repo")

    def test_stack_fingerprint_skips_frames_outside_repo(self):
        exc = _exception_from_outside_repo()
        assert all("outside" not in frame for frame in stack_fingerprint(exc.__traceback__))

    def test_stack_fingerprint_skips_third_party(self):
        exc = _traceback_of(lambda: json.loads("{"))
        assert all("json" not in frame.split(":")[0] for frame in stack_fingerprint(exc.__traceback__))

    def test_repo_relative_path(self):
        assert _payload.repo_relative_path(str(REPO_ROOT / "conftest.py")) == "conftest.py"
        assert _payload.repo_relative_path(str(REPO_ROOT / "venv/lib/python3.12/site-packages/x.py")) is None
        assert _payload.repo_relative_path(f"{HOME}/elsewhere/x.py") is None
        assert _payload.repo_relative_path("<string>") is None

    def test_exception_chain_has_types_only(self):
        def chained() -> None:
            try:
                _raise_inside_repo()
            except RuntimeError as exc:
                raise KeyError(SECRET_MESSAGE) from exc

        assert _payload.exception_chain(_traceback_of(chained)) == ["KeyError", "RuntimeError"]

    @pytest.mark.parametrize(
        ("info", "docker_host", "kind"),
        [
            ({"OperatingSystem": "Docker Desktop", "Name": "docker-desktop"}, "", "docker_desktop"),
            ({"OperatingSystem": "OrbStack", "Name": "orbstack"}, "", "orbstack"),
            ({"OperatingSystem": "Ubuntu 24.04.4 LTS", "Name": "colima"}, "", "colima"),
            (
                {"OperatingSystem": "Ubuntu 24.04.4 LTS", "Name": "x"},
                "unix:///home/a/.colima/default/docker.sock",
                "colima",
            ),
            ({"OperatingSystem": "Fedora", "Name": "x"}, "unix:///run/user/1000/podman/podman.sock", "podman"),
            ({"OperatingSystem": "Ubuntu 22.04", "Name": SECRET_HOST}, "", "other"),
        ],
    )
    def test_container_runtime(self, info: dict[str, str], docker_host: str, kind: str):
        info_: dict[str, str | int] = {**info, "ServerVersion": "29.2.1", "NCPU": 8, "MemTotal": 12 * 2**30}
        assert container_runtime(info_, docker_host) == {
            "kind": kind,
            "version": "29.2.1",
            "cpus": 8,
            "memory_gb": 12.0,
        }

    def test_safe_nodeid(self):
        assert (
            _payload.safe_nodeid("tests/test_smoke.py::Test_X::test_y[a-b]")
            == "tests/test_smoke.py::Test_X::test_y[a-b]"
        )
        assert _payload.safe_nodeid(f"{HOME}/tests/test_smoke.py::Test_X") is None
        assert _payload.safe_nodeid(f"tests/test_smoke.py::Test_X::test_y[{HOME}]") is None
        assert _payload.safe_nodeid("utils/foo.py::bar") is None


def _full_state() -> RunState:
    """A state that went through a whole run, fed with personal data wherever a value could carry it"""
    state = RunState(run_id="3695c5ba-b609-4d0f-a797-37b1f73b0b8b", started_at=0)
    state.scenario = "DEFAULT"
    state.library_name = "python"
    state.library_version = f"{HOME}/dd-trace-py"  # a version that looks like a path is dropped
    state.weblog = "flask-poc"
    state.agent_version = "7.60.0"
    state.flags = ["-S", "-k", f"--weblog={HOME}"]
    for nodeid in ("tests/test_smoke.py::Test_A::test_a", f"{HOME}/tests/test_x.py::Test_B", "tests/b.py::T::t"):
        state.add_test_file(nodeid)
    state.tests_selected = 3
    state.tests_deselected = 10
    state.add_outcome("passed", "tests/test_smoke.py::Test_A::test_a")
    state.add_outcome("failed", "tests/b.py::T::t")
    state.add_outcome("failed", f"tests/b.py::T::t[{SECRET_EMAIL}-{HOME}]")
    state.add_failed_container(SECRET_HOST + "/" + HOME)
    state.add_failed_container("weblog")
    state.phase = "warmup"
    state.warmup = "EndToEndScenario._start_containers"
    state.record_crash(_traceback_of(_raise_inside_repo))
    state.exit_code = 1
    state.container_runtime = container_runtime(
        {"OperatingSystem": "Docker Desktop", "Name": SECRET_HOST, "ServerVersion": "28.0.1", "NCPU": 4}, HOME
    )
    return state


@scenarios.test_the_test
@features.not_reported
class Test_Payload:
    def test_zap_format(self):
        payload = build_payload(_full_state(), duration=12.34, env=_clean_env())

        assert payload["service"] == "system-tests"
        assert payload["level"] == "error"
        assert payload["msg"] == "system-tests run crashed"
        assert payload["source"] == "pytest"
        assert payload["duration_s"] == 12.3

    def test_content(self):
        payload = build_payload(_full_state(), duration=1, env=_clean_env())

        assert payload["status"] == "crashed"
        assert payload["phase"] == "warmup"
        assert payload["config"]["scenario"] == "DEFAULT"
        assert payload["config"]["library"] == {"name": "python", "version": None}
        assert payload["config"]["weblog"] == "flask-poc"
        assert payload["config"]["test_files"] == ["tests/b.py", "tests/test_smoke.py"]
        assert payload["config"]["tests_deselected"] == 10
        assert payload["outcome"]["passed"] == 1
        assert payload["outcome"]["failed"] == 2
        assert payload["outcome"]["failed_tests"] == ["tests/b.py::T::t"]
        assert payload["failed_containers"] == ["weblog"]
        assert payload["crash"]["phase"] == "warmup"
        assert payload["crash"]["warmup"] == "EndToEndScenario._start_containers"
        assert payload["crash"]["container"] == "weblog"
        assert payload["crash"]["exception_types"] == ["RuntimeError"]
        assert payload["crash"]["stack"][-1].startswith("tests/test_the_test/test_usage_telemetry.py:")
        assert payload["env"]["container_runtime"]["kind"] == "docker_desktop"

    def test_no_personal_data(self):
        """Home directory, hostnames, emails and exception messages never reach the payload"""
        env = _clean_env(USER="jane.doe", HOSTNAME=SECRET_HOST, EMAIL=SECRET_EMAIL, DOCKER_HOST=HOME)
        state = _full_state()
        state.record_crash(_exception_from_outside_repo())
        serialized = json.dumps(build_payload(state, duration=1, env=env, git_sha="a" * 40))

        for secret in (HOME, SECRET_HOST, SECRET_EMAIL, "secret", "token.txt", "jane.doe", "dd-trace-py", "outside"):
            assert secret not in serialized, f"{secret!r} leaked in {serialized}"

    def test_caps(self):
        state = RunState(run_id="x", started_at=0)
        for i in range(500):
            state.add_test_file(f"tests/test_{i}.py::Test::test")
            state.add_outcome("failed", f"tests/test_{i}.py::Test::test")
        payload = build_payload(state, duration=0, env={})

        assert len(payload["config"]["test_files"]) == _payload.MAX_TEST_FILES
        assert payload["config"]["test_files_truncated"] is True
        assert len(payload["outcome"]["failed_tests"]) == _payload.MAX_FAILED_NODEIDS
        assert payload["outcome"]["failed"] == 500
        assert payload["run_id"] is None  # not a uuid

    @pytest.mark.parametrize(
        ("exit_code", "status"), [(0, "passed"), (1, "failed"), (2, "interrupted"), (3, "crashed"), (5, "no_tests")]
    )
    def test_status(self, exit_code: int, status: str):
        state = RunState(run_id="x", started_at=0, exit_code=exit_code)
        assert build_payload(state, duration=0, env={})["status"] == status


class _FakeScenario:
    def _start_containers(self) -> None: ...


class _FakeContainer:
    """Only the class name matters"""

    name = "weblog"

    def post_start(self) -> None: ...


# a class with the name of the real one, without importing the container layer
_TestedContainer = type("TestedContainer", (_FakeContainer,), {})


class _Outcome:
    def __init__(self, exc: BaseException | None) -> None:
        self.excinfo: tuple[type, BaseException, TracebackType | None] | None = (
            None if exc is None else (type(exc), exc, exc.__traceback__)
        )


def _run_wrapper(hook: Any, exc: BaseException | None, *args: Any) -> None:  # noqa: ANN401
    """Drive an old-style pytest hookwrapper, as pluggy does"""
    gen = hook(*args)
    next(gen)
    with pytest.raises(StopIteration):
        gen.send(_Outcome(exc))


@scenarios.test_the_test
@features.not_reported
class Test_Plugin:
    @pytest.fixture
    def plugin(self, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: ANN401
        state = RunState(run_id="3695c5ba-b609-4d0f-a797-37b1f73b0b8b", started_at=time.monotonic())
        monkeypatch.setattr(usage_telemetry, "_state", state)
        return usage_telemetry._UsageTelemetryPlugin(state)  # noqa: SLF001

    def test_warmup_crash(self, plugin: Any):  # noqa: ANN401
        usage_telemetry.record_warmup(_FakeScenario()._start_containers)  # noqa: SLF001
        usage_telemetry.record_failed_container("agent")
        exc = _traceback_of(lambda: pytest.exit("Container agent can't be started", 1))

        _run_wrapper(plugin.pytest_sessionstart, exc, MagicMock())

        assert plugin.state.phase == "warmup"
        assert plugin.state.crash.phase == "warmup"
        assert plugin.state.crash.container == "agent"
        assert plugin.state.crash.exception_types == ["_pytest.outcomes.Exit"]
        assert plugin.state.crash.warmup == "_FakeScenario._start_containers"
        assert plugin.state.status == "crashed"

    def test_warmup_container(self, plugin: Any):  # noqa: ANN401
        usage_telemetry.record_warmup(_TestedContainer().post_start)
        assert plugin.state.warmup == "_FakeContainer.post_start"
        assert plugin.state.warmup_container == "weblog"

        usage_telemetry.record_warmup(_FakeContainer().post_start)
        assert plugin.state.warmup_container is None, "only containers are reported"

    def test_deliberate_exit_is_not_a_crash(self, plugin: Any):  # noqa: ANN401
        _run_wrapper(plugin.pytest_collection, _traceback_of(lambda: pytest.exit("Declaration report")))
        assert plugin.state.crash is None

    def test_keyboard_interrupt(self, plugin: Any):  # noqa: ANN401
        def interrupt() -> None:
            raise KeyboardInterrupt

        _run_wrapper(plugin.pytest_runtestloop, _traceback_of(interrupt))
        assert plugin.state.phase == "tests"
        assert plugin.state.status == "interrupted"

    def test_outcomes(self, plugin: Any):  # noqa: ANN401
        def report(when: str, outcome: str, nodeid: str = "tests/a.py::T::t", **kwargs: str) -> Any:  # noqa: ANN401
            return SimpleNamespace(
                when=when,
                outcome=outcome,
                nodeid=nodeid,
                skipped=outcome == "skipped",
                failed=outcome == "failed",
                **kwargs,
            )

        for rep in (
            report("call", "passed"),
            report("call", "failed", "tests/a.py::T::failing"),
            report("call", "skipped", wasxfail="reason"),
            report("call", "passed", wasxfail="reason"),
            report("setup", "skipped"),
            report("setup", "failed", "tests/a.py::T::broken_setup"),
            report("setup", "passed"),
            report("teardown", "passed"),
        ):
            plugin.pytest_runtest_logreport(rep)

        assert plugin.state.outcomes == {
            "passed": 1,
            "failed": 1,
            "xfailed": 1,
            "xpassed": 1,
            "skipped": 1,
            "error": 1,
        }
        assert plugin.state.failed_tests == ["tests/a.py::T::failing", "tests/a.py::T::broken_setup"]

    def test_self_test_runs_send_nothing(self, plugin: Any, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN401
        monkeypatch.setenv("SYSTEM_TESTS_TELEMETRY", "1")
        usage_telemetry.record_scenario("MOCK_THE_TEST", self_test=True)

        assert os.environ["SYSTEM_TESTS_TELEMETRY"] == "0", "child runs must be disabled too"
        with patch.object(usage_telemetry, "send") as send:
            plugin.pytest_unconfigure(MagicMock())
        send.assert_not_called()


@scenarios.test_the_test
@features.not_reported
class Test_Send:
    def test_debug_prints_and_does_not_send(self):
        poster = MagicMock()
        stream = MagicMock()
        _send.send(
            {"service": "system-tests"}, {"SYSTEM_TESTS_TELEMETRY_DEBUG": "1"}, poster=poster, debug_stream=stream
        )

        poster.assert_not_called()
        written = stream.write.call_args[0][0]
        assert written.startswith("system-tests telemetry (not sent): {")
        assert json.loads(written.split(": ", 1)[1])["service"] == "system-tests"

    def test_sends_json(self):
        poster = MagicMock()
        _send.send({"service": "system-tests"}, {}, poster=poster)

        poster.assert_called_once()
        assert json.loads(poster.call_args[0][0])["service"] == "system-tests"

    def test_errors_are_swallowed(self):
        _send.send({"service": "system-tests"}, {}, poster=MagicMock(side_effect=OSError("unreachable")))

    def test_does_not_wait_for_a_slow_intake(self):
        start = time.monotonic()
        _send.send({}, {}, poster=lambda _: time.sleep(2), wait=0.1)
        assert time.monotonic() - start < 1

    def test_post(self):
        connection = MagicMock()
        with patch.object(_send.http.client, "HTTPSConnection", return_value=connection) as factory:
            _send.post(b'{"service":"system-tests"}')

        host, port = factory.call_args[0]
        assert (host, port) == ("mosaic-telemetry-logs.us1.ddbuild.io", 443)
        assert factory.call_args[1]["timeout"] == _send.CONNECT_TIMEOUT
        tls: ssl.SSLContext = factory.call_args[1]["context"]
        assert tls.verify_mode == ssl.CERT_REQUIRED
        assert tls.check_hostname
        connection.request.assert_called_once_with(
            "POST", "/", body=b'{"service":"system-tests"}', headers={"Content-Type": "application/json"}
        )
        connection.close.assert_called_once()


def _pytest_payloads(stderr: str) -> list[dict[str, Any]]:
    prefix = "system-tests telemetry (not sent): "
    return [json.loads(line[len(prefix) :]) for line in stderr.splitlines() if line.startswith(prefix)]


@scenarios.test_the_test
@features.not_reported
class Test_PytestRun:
    """A real pytest process, with the debug output instead of the HTTP call"""

    def _run(self, *args: str, **env: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", *args],
            cwd=REPO_ROOT,
            env=_clean_env(SYSTEM_TESTS_TELEMETRY_DEBUG="1", **env),
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )

    def test_crash_in_configure(self):
        result = self._run(
            "-S",
            "NOT_A_SCENARIO",
            "-k",
            "secret_expression",
            SYSTEM_TESTS_RUN_ID="3695c5ba-b609-4d0f-a797-37b1f73b0b8b",
        )
        payloads = _pytest_payloads(result.stderr)

        assert len(payloads) == 1, result.stderr
        payload = payloads[0]
        assert payload["run_id"] == "3695c5ba-b609-4d0f-a797-37b1f73b0b8b"
        assert payload["status"] == "crashed"
        assert payload["phase"] == "configure"
        assert payload["exit_code"] == 1
        assert payload["config"]["flags"] == ["-p", "-S", "-k"]
        assert payload["crash"]["exception_types"] == ["_pytest.outcomes.Exit"]
        assert "secret_expression" not in result.stderr.split("(not sent)")[1]

    def test_self_test_scenario_sends_nothing(self):
        result = self._run("-S", "TEST_THE_TEST", "--collect-only", "tests/test_the_test/test_usage_telemetry.py")
        assert result.returncode == 0, result.stdout
        assert _pytest_payloads(result.stderr) == []

    def test_opt_out(self):
        result = self._run("-S", "NOT_A_SCENARIO", SYSTEM_TESTS_TELEMETRY="0")
        assert _pytest_payloads(result.stderr) == []


def _bash(script: str, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "-c", f"set -euo pipefail\nsource {TELEMETRY_SH}\n{script}"],
        cwd=REPO_ROOT,
        env=_clean_env(SYSTEM_TESTS_TELEMETRY_DEBUG="1", **env),
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


_SHELL_PROLOGUE = """st_telemetry_init run.sh
trap 'rc=$?; st_telemetry_send "${rc}" || true; exit "${rc}"' EXIT
"""


@scenarios.test_the_test
@features.not_reported
class Test_ShellTelemetry:
    def test_exit_code_and_phase_are_kept(self):
        result = _bash(f"{_SHELL_PROLOGUE}st_telemetry_set_phase pytest\nbash -c 'kill -9 $$'\necho unreachable")

        assert result.returncode == 137
        assert "unreachable" not in result.stdout
        (payload,) = _pytest_payloads(result.stderr)
        assert payload["service"] == "system-tests"
        assert payload["source"] == "run.sh"
        assert payload["status"] == "killed"
        assert payload["phase"] == "pytest"
        assert payload["exit_code"] == 137

    def test_run_id_is_exported(self):
        result = _bash(f'{_SHELL_PROLOGUE}echo "child=${{SYSTEM_TESTS_RUN_ID}}"')

        (payload,) = _pytest_payloads(result.stderr)
        assert result.stdout.strip() == f"child={payload['run_id']}"
        assert len(payload["run_id"]) == 36

    def test_only_allowlisted_values(self):
        result = _bash(
            _SHELL_PROLOGUE
            + "\n".join(
                [
                    "st_telemetry_add_scenario DEFAULT",
                    "st_telemetry_add_scenario 'BAD\"NAME'",
                    'st_telemetry_add_scenario "$HOME"',
                    "st_telemetry_add_library python",
                    "st_telemetry_add_library not_a_library",
                    f'st_telemetry_add_pytest_args -k secret_expression "--weblog={HOME}" -n4 tests/x.py -- -x',
                    f'st_telemetry_add_script_flag "{HOME}"',
                    "st_telemetry_add_script_flag +d",
                    'st_telemetry_set_int attempts "1; rm -rf /"',
                    "exit 3",
                ]
            )
        )

        assert result.returncode == 3
        (payload,) = _pytest_payloads(result.stderr)
        assert payload["config"]["scenarios"] == ["DEFAULT"]
        assert payload["config"]["libraries"] == ["python"]
        assert payload["config"]["pytest_flags"] == ["-k", "--weblog", "-n"]
        assert payload["config"]["flags"] == ["+d"]
        assert "attempts" not in payload["config"]
        serialized = result.stderr.split("(not sent): ", 1)[1]
        for secret in (HOME, "secret_expression", "BAD", "not_a_library", "rm -rf"):
            assert secret not in serialized

    def test_build_args(self):
        result = _bash(
            "st_telemetry_init build.sh\n"
            'trap \'rc=$?; st_telemetry_send "${rc}" || true; exit "${rc}"\' EXIT\n'
            f'st_telemetry_add_build_args python -w flask-poc -i weblog,runner --binary-path "{HOME}/x" -w nope'
        )

        (payload,) = _pytest_payloads(result.stderr)
        assert payload["source"] == "build.sh"
        assert payload["config"]["libraries"] == ["python"]
        assert payload["config"]["weblogs"] == []  # the last -w wins, and "nope" does not exist
        assert payload["config"]["images"] == ["weblog", "runner"]
        assert payload["config"]["flags"] == ["-w", "-i", "--binary-path"]
        assert HOME not in result.stderr

    @pytest.mark.parametrize(
        "env",
        [
            {"CI": "true"},
            {"GITLAB_CI": "true"},
            {"GITHUB_ACTIONS": "true"},
            {"DO_NOT_TRACK": "1"},
            {"SYSTEM_TESTS_TELEMETRY": "false"},
        ],
    )
    def test_disabled(self, env: dict[str, str]):
        result = _bash(f"{_SHELL_PROLOGUE}exit 4", **env)
        assert result.returncode == 4
        assert result.stderr == ""

    def test_self_test_scenario(self):
        result = _bash(f'{_SHELL_PROLOGUE}st_telemetry_add_scenario MOCK_THE_TEST\necho "$SYSTEM_TESTS_TELEMETRY"')
        assert result.stdout.strip() == "0", "child processes are disabled too"
        assert result.stderr == ""

    def test_curl_is_not_waited_for(self):
        """Without debug, curl runs in background, detached from the caller's output"""
        fake_bin = REPO_ROOT / "logs_test_the_test" / "fake_curl_bin"
        fake_bin.mkdir(parents=True, exist_ok=True)
        curl = fake_bin / "curl"
        marker = fake_bin / "called"
        marker.unlink(missing_ok=True)
        curl.write_text(f'#!/usr/bin/env bash\ncat > "{marker}"\necho "$@" >> "{marker}"\nsleep 5\n')
        curl.chmod(0o755)

        start = time.monotonic()
        result = subprocess.run(
            ["bash", "-c", f"set -euo pipefail\nsource {TELEMETRY_SH}\n{_SHELL_PROLOGUE}exit 0"],
            cwd=REPO_ROOT,
            env=_clean_env(PATH=f"{fake_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}"),
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )

        assert result.returncode == 0
        assert time.monotonic() - start < 4
        for _ in range(50):
            if marker.exists() and "mosaic-telemetry-logs" in marker.read_text():
                break
            time.sleep(0.1)
        sent = marker.read_text()
        assert '"service":"system-tests"' in sent
        assert "--connect-timeout 0.5 -m 2" in sent
        assert "https://mosaic-telemetry-logs.us1.ddbuild.io" in sent

    def test_run_sh(self):
        """run.sh reports a failure in argument parsing, and keeps its exit code"""
        result = subprocess.run(
            ["./run.sh", "+not-a-flag"],
            cwd=REPO_ROOT,
            env=_clean_env(SYSTEM_TESTS_TELEMETRY_DEBUG="1"),
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )

        assert result.returncode == 64
        (payload,) = _pytest_payloads(result.stderr)
        assert payload["source"] == "run.sh"
        assert payload["phase"] == "args"
        assert payload["exit_code"] == 64

"""Best-effort telemetry of local runs (docs/execute/telemetry.md): every value sent is computed or pattern-checked"""

from collections.abc import Generator, Mapping
from contextlib import nullcontext, suppress
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import threading
import time
import traceback
from typing import Any
import urllib.request

import pytest

URL = "https://mosaic-telemetry-logs.us1.ddbuild.io"
REPO_ROOT = Path(__file__).resolve().parents[1]
SAFE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+@~-]{0,63}")
STATUSES = {0: "passed", 1: "failed", 2: "interrupted", 3: "crashed", 4: "usage_error", 5: "no_tests"}


def safe(value: object, pattern: re.Pattern[str] = SAFE) -> str | None:
    return str(value) if value is not None and pattern.fullmatch(str(value)) else None


def is_enabled(env: Mapping[str, str]) -> bool:
    if any(env.get(name) for name in ("CI", "GITLAB_CI", "GITHUB_ACTIONS", "DO_NOT_TRACK")):
        return False
    return env.get("SYSTEM_TESTS_TELEMETRY", "").lower() not in ("0", "false")


def stack_fingerprint(exc: BaseException) -> list[str]:
    """``file:line:function`` of the frames of the repo, third-party code excluded"""
    frames = []
    for frame in traceback.extract_tb(exc.__traceback__):
        with suppress(ValueError):
            path = Path(frame.filename).resolve().relative_to(REPO_ROOT).as_posix()
            if path.endswith(".py") and not path.startswith(("venv/", ".venv/")) and frame.name.isidentifier():
                frames.append(f"{path}:{frame.lineno}:{frame.name}")
    return frames[-20:]


class Run:  # state of a pytest run, and the pytest plugin that gathers it
    def __init__(self) -> None:
        self.started, self.phase, self.self_test = time.monotonic(), "configure", False
        self.session: pytest.Session | None = None
        self.scenario: str | None = None
        self.selected: int | None = None
        # sent as top-level keys: "errors", as "error" is reserved by Datadog logs (error.message)
        self.outcomes = dict.fromkeys(("passed", "failed", "xfailed", "xpassed", "skipped", "errors"), 0)
        self.container: str | None = None
        self.crash: dict[str, Any] | None = None
        self.environment_error, self.usage_error, self.interrupted = False, False, False
        self.exit_code: int | None = None  # when pytest_configure fails, there is no session to read it from

    def record_scenario(self, name: str, *, self_test: bool) -> None:  # self tests and their child runs are silent
        if self_test:
            os.environ["SYSTEM_TESTS_TELEMETRY"] = "0"
        self.scenario, self.self_test = name, self_test

    def record_crash(self, exc: BaseException) -> None:
        if self.crash is None and not isinstance(exc, (pytest.exit.Exception, KeyboardInterrupt)):
            self.crash = {
                "phase": self.phase,
                "exception_type": type(exc).__qualname__,
                "stack": stack_fingerprint(exc),
            }

    def pytest_keyboard_interrupt(self, excinfo: pytest.ExceptionInfo[BaseException]) -> None:
        """On Ctrl-C and on pytest.exit(), in any phase. pytest.exit() is not a crash: e.g. docker not running"""
        with suppress(Exception):
            returncode = getattr(excinfo.value, "returncode", None)
            self.exit_code = int(pytest.ExitCode.INTERRUPTED) if returncode is None else returncode
            if isinstance(excinfo.value, KeyboardInterrupt):
                self.interrupted = True
            elif returncode != 0:
                self.environment_error = True

    def add_tests(self, nodeids: list[str]) -> None:
        self.phase, self.selected = "setup", len(nodeids)

    @pytest.hookimpl(hookwrapper=True)
    def pytest_sessionstart(self, session: pytest.Session) -> Generator[None, Any, None]:
        self.session, self.phase = session, "warmup"
        outcome = yield
        with suppress(Exception):
            if outcome.excinfo:
                self.record_crash(outcome.excinfo[1])

    def pytest_internalerror(self, excinfo: pytest.ExceptionInfo[BaseException]) -> None:
        with suppress(Exception):
            self.record_crash(excinfo.value)

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        with suppress(Exception):
            self.add_tests([item.nodeid for item in session.items])

    @pytest.hookimpl(optionalhook=True)
    def pytest_xdist_node_collection_finished(self, ids: list[str]) -> None:  # with xdist, workers collect
        with suppress(Exception):
            self.add_tests(ids)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        with suppress(Exception):
            self.phase, xfail = "tests", hasattr(report, "wasxfail")
            if report.when == "call":
                outcome = ("xfailed" if report.skipped else "xpassed") if xfail else report.outcome
            else:
                outcome = ("xfailed" if xfail else "skipped") if report.skipped else "errors" if report.failed else ""
            if outcome in self.outcomes:  # others, e.g. "rerun" of pytest-rerunfailures, are not counted
                self.outcomes[outcome] += 1

    def pytest_unconfigure(self, config: pytest.Config) -> None:
        with suppress(Exception):
            self.report(config)

    def report(self, config: pytest.Config) -> None:
        from utils import context  # noqa: PLC0415 (import cycle)

        if self.self_test:
            return
        escaping = sys.exc_info()[1]
        if self.session is None and escaping is not None:
            # --help, --markers...: pytest configures outside the session, so an exception escapes pytest.main(), and
            # python exits with 1, or 130 on Ctrl-C. pytest_keyboard_interrupt and pytest_internalerror were not called
            self.interrupted = isinstance(escaping, KeyboardInterrupt)
            self.environment_error = isinstance(escaping, pytest.exit.Exception)
            self.record_crash(escaping)
            self.exit_code = 130 if self.interrupted else 1
        exit_code = int(self.session.exitstatus) if self.session else self.exit_code
        exit_code = 3 if exit_code is None and self.crash else exit_code
        level, finished = None, self.phase == "tests" or self.selected == 0
        if not self.session and exit_code is None:  # --help, --markers...: pytest stops before the session
            exit_code, status, level = 0, "usage_error", "info"
        elif self.crash:
            status = "crashed"
        elif self.interrupted:
            status = "interrupted"
        elif self.usage_error:
            status = "usage_error"
        elif self.environment_error:
            status = "environment_error"
        else:
            status = STATUSES.get(exit_code if exit_code is not None else -1, "unknown")
        payload: dict[str, Any] = {
            "service": "system-tests",
            "level": level
            or {"crashed": "error", "unknown": "error", "usage_error": "warn", "environment_error": "warn"}.get(
                status, "info"
            ),
            "msg": f"system-tests run {status}",
            "source": "pytest",
            "run_id": safe(os.environ.get("SYSTEM_TESTS_RUN_ID"), re.compile(r"[0-9a-f-]{36}")),
            "duration_s": round(time.monotonic() - self.started, 1),
            "exit_code": exit_code,
            "run_status": status,  # not "status", reserved by Datadog logs (the log level)
            # finished: the tests ran, or there was none to run
            "phase": "finished" if status in ("passed", "failed", "no_tests") and finished else self.phase,
            "scenario": self.scenario,
            "tests_selected": self.selected,
            **self.outcomes,
            "crash": self.crash,
            "failed_container": safe(self.container),
            # not "env", reserved by Datadog logs (the env tag)
            "platform": {"os": platform.system(), "arch": platform.machine(), "python": platform.python_version()},
        }
        payload |= dict.fromkeys(("library", "library_version", "weblog"))
        with suppress(Exception):  # fails if the scenario crashed before they were set
            payload |= {"library": safe(context.library.name), "library_version": safe(context.library.version)}
            payload["weblog"] = safe(context.weblog_variant)
        capture = config.pluginmanager.getplugin("capturemanager")
        with suppress(Exception), capture.global_and_fixture_disabled() if capture else nullcontext():
            send(payload, os.environ)


def post(body: bytes) -> None:  # TLS is verified
    request = urllib.request.Request(URL, data=body, headers={"Content-Type": "application/json"})  # noqa: S310
    urllib.request.urlopen(request, timeout=0.5).close()  # noqa: S310


def send(payload: dict[str, Any], env: Mapping[str, str], poster: Any = post) -> None:  # noqa: ANN401
    """Send in a daemon thread, waiting at most 1s. SYSTEM_TESTS_TELEMETRY_DEBUG=1 prints instead"""

    def target() -> None:
        with suppress(Exception):
            git = ["git", "rev-parse", "HEAD"]
            sha = subprocess.run(git, cwd=REPO_ROOT, capture_output=True, timeout=0.5, check=False).stdout.decode()
            payload["git_sha"] = safe(sha.strip(), re.compile(r"[0-9a-f]{40}"))
            if env.get("SYSTEM_TESTS_TELEMETRY_DEBUG") == "1":
                sys.stderr.write(f"\nsystem-tests telemetry (not sent): {json.dumps(payload)}\n")
            else:
                poster(json.dumps(payload).encode())

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(1.0)


# the plugin is registered only when telemetry is enabled, recording is harmless otherwise
run = Run()


def install(config: pytest.Config) -> None:
    if not hasattr(config, "workerinput") and is_enabled(os.environ):
        config.pluginmanager.register(run, "system_tests_usage_telemetry")

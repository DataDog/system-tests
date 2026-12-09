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
TEST_FILE = re.compile(r"tests/[A-Za-z0-9_./-]{1,200}\.py")
STATUSES = {0: "passed", 1: "failed", 2: "interrupted", 3: "crashed", 5: "no_tests"}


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
        self.test_files: set[str] = set()
        self.outcomes = dict.fromkeys(("passed", "failed", "xfailed", "xpassed", "skipped", "error"), 0)
        self.failed_tests: list[str] = []
        self.container: str | None = None
        self.crash: dict[str, Any] | None = None
        self.environment_error = False

    def record_scenario(self, name: str, *, self_test: bool) -> None:  # self tests and their child runs are silent
        if self_test:
            os.environ["SYSTEM_TESTS_TELEMETRY"] = "0"
        self.scenario, self.self_test = name, self_test

    def record_crash(self, exc: BaseException) -> None:
        if isinstance(exc, pytest.exit.Exception):  # a deliberate exit, e.g. docker not running: not a crash
            self.environment_error = self.environment_error or exc.returncode not in (None, 0)
        elif self.crash is None and not isinstance(exc, KeyboardInterrupt):
            self.crash = {
                "phase": self.phase,
                "exception_type": type(exc).__qualname__,
                "stack": stack_fingerprint(exc),
            }

    def add_tests(self, nodeids: list[str]) -> None:
        self.phase, self.selected = "setup", len(nodeids)
        self.test_files.update(path for nodeid in nodeids if (path := safe(nodeid.split("::")[0], TEST_FILE)))

    @pytest.hookimpl(hookwrapper=True)
    def pytest_sessionstart(self, session: pytest.Session) -> Generator[None, Any, None]:
        self.session, self.phase = session, "warmup"
        outcome = yield
        if outcome.excinfo:
            self.record_crash(outcome.excinfo[1])

    def pytest_internalerror(self, excinfo: pytest.ExceptionInfo[BaseException]) -> None:
        self.record_crash(excinfo.value)

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        self.add_tests([item.nodeid for item in session.items])

    @pytest.hookimpl(optionalhook=True)
    def pytest_xdist_node_collection_finished(self, ids: list[str]) -> None:  # with xdist, workers collect
        self.add_tests(ids)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        self.phase, xfail = "tests", hasattr(report, "wasxfail")
        if report.when == "call":
            outcome = ("xfailed" if report.skipped else "xpassed") if xfail else report.outcome
        else:
            outcome = ("xfailed" if xfail else "skipped") if report.skipped else "error" if report.failed else ""
        if outcome:
            self.outcomes[outcome] += 1
        home, nodeid = str(Path.home()), report.nodeid
        leaks_home = home != "/" and home in nodeid
        if outcome in ("failed", "error") and safe(nodeid.split("::")[0], TEST_FILE) and not leaks_home:
            self.failed_tests = [*self.failed_tests, nodeid][:50]

    def pytest_unconfigure(self, config: pytest.Config) -> None:
        from utils import context  # noqa: PLC0415 (import cycle)

        if self.self_test:
            return
        if self.session:
            exit_code: int | None = int(self.session.exitstatus)
            status = "crashed" if self.crash else STATUSES.get(int(self.session.exitstatus), "unknown")
            status = "environment_error" if self.environment_error and not self.crash else status
        else:  # pytest_configure failed
            exit_code, status = (3, "crashed") if self.crash else (None, "usage_error")
        payload: dict[str, Any] = {
            "service": "system-tests",
            "level": {"crashed": "error", "unknown": "error", "usage_error": "warn", "environment_error": "warn"}.get(
                status, "info"
            ),
            "msg": f"system-tests run {status}",
            "source": "pytest",
            "run_id": safe(os.environ.get("SYSTEM_TESTS_RUN_ID"), re.compile(r"[0-9a-f-]{36}")),
            "duration_s": round(time.monotonic() - self.started, 1),
            "exit_code": exit_code,
            "status": status,
            "phase": "finished" if status in ("passed", "failed", "no_tests") else self.phase,
            "scenario": self.scenario,
            "test_files": sorted(self.test_files)[:200],
            "tests_selected": self.selected,
            **self.outcomes,
            "failed_tests": self.failed_tests,
            "crash": self.crash,
            "failed_container": safe(self.container),
            "env": {"os": platform.system(), "arch": platform.machine(), "python": platform.python_version()},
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

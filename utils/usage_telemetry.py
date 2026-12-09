"""Best-effort usage and crash telemetry of local runs, see docs/execute/telemetry.md

Every value sent is computed here, or checked against a strict pattern. Nothing here may block the run or change
its outcome: all errors are swallowed.
"""

from collections.abc import Callable, Generator, Iterator, Mapping
from contextlib import contextmanager, nullcontext, suppress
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
from types import TracebackType
from typing import Any
import urllib.request
import uuid

import pytest

URL = "https://mosaic-telemetry-logs.us1.ddbuild.io"
REPO_ROOT = Path(__file__).resolve().parents[1]
SAFE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+@~-]{0,63}")
IDENTIFIER = re.compile(r"[A-Za-z_<][A-Za-z0-9_.<>]{0,127}")
REPO_FILE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]{0,200}\.py")
TEST_FILE = re.compile(r"tests/[A-Za-z0-9_./-]{1,200}\.py")
RUN_ID = re.compile(r"[0-9a-f]{8}-([0-9a-f]{4}-){3}[0-9a-f]{12}")
STATUSES = {0: "passed", 1: "failed", 2: "interrupted", 3: "crashed", 4: "usage_error", 5: "no_tests"}


def safe(value: object, pattern: re.Pattern[str] = SAFE) -> str | None:
    return str(value) if value is not None and pattern.fullmatch(str(value)) else None


def is_enabled(env: Mapping[str, str]) -> bool:
    """False in CI, or when the user opted out"""
    if any(env.get(name) for name in ("CI", "GITLAB_CI", "GITHUB_ACTIONS", "DO_NOT_TRACK")):
        return False
    return env.get("SYSTEM_TESTS_TELEMETRY", "").strip().lower() not in ("0", "false")


def stack_fingerprint(tb: TracebackType | None) -> list[str]:
    """``file:line:function`` of the frames of the repo (not of third-party code), innermost last"""
    frames = []
    for frame in traceback.extract_tb(tb):
        with suppress(ValueError, OSError):
            path = Path(frame.filename).resolve().relative_to(REPO_ROOT).as_posix()
            if safe(path, REPO_FILE) and not path.startswith(("venv/", ".venv/", "utils/usage_telemetry")):
                frames.append(f"{path}:{frame.lineno}:{safe(frame.name, IDENTIFIER) or '?'}")
    return frames[-20:]


def flag_names(args: list[str], known: set[str]) -> list[str]:
    """Names of the pytest options used, never their values"""
    names: list[str] = []
    for arg in args:
        if arg == "--":
            break
        name = arg.split("=", 1)[0]
        name = name if name in known or name.startswith("--") else name[:2]  # -n4, -vv, -kexpr
        if arg.startswith("-") and name in known and name not in names:
            names.append(name)
    return names


def _phase_hook(name: str) -> Callable:
    """A hook wrapper recording ``name`` as the current phase, and the exception that it may raise"""

    @pytest.hookimpl(hookwrapper=True)
    def hook(self: "Run") -> Generator[None, Any, None]:
        self.phase = name
        outcome = yield
        if outcome.excinfo is not None:
            self.record_exception(outcome.excinfo[1])

    return hook


class Run:
    """State of a pytest run, and the pytest plugin that gathers it"""

    def __init__(self) -> None:
        self.run_id, self.started, self.phase, self.self_test, self.xdist = (
            "",
            time.monotonic(),
            "configure",
            False,
            False,
        )
        self.flags: list[str] = []
        self.scenario: str | None = None
        self.session: pytest.Session | None = None
        self.test_files: set[str] = set()
        self.selected: int | None = None
        self.deselected = 0
        self.outcomes = dict.fromkeys(("passed", "failed", "xfailed", "xpassed", "skipped", "error"), 0)
        self.failed_tests: list[str] = []
        self.warmup: str | None = None
        self.container: str | None = None
        self.crash: dict[str, Any] | None = None
        self.status: str | None = None
        self.exit_code: int | None = None
        self.runtime: dict[str, Any] | None = None
        self.components: dict[str, str | None] = dict.fromkeys(
            ("library", "library_version", "weblog", "agent_version")
        )

    def record_scenario(self, name: str, *, self_test: bool) -> None:
        """TEST_THE_TEST, MOCK_THE_TEST... send nothing, nor the runs they start"""
        if self_test:
            os.environ["SYSTEM_TESTS_TELEMETRY"] = "0"
        self.scenario, self.self_test = name, self_test

    @contextmanager
    def phase_of(self, name: str) -> Iterator[None]:
        self.phase = name
        try:
            yield
        except BaseException as exc:
            self.record_exception(exc)
            raise

    def record_warmup(self, warmup: Callable) -> None:
        self.warmup = safe(getattr(warmup, "__qualname__", None), IDENTIFIER)
        owner = getattr(warmup, "__self__", None)  # duck-typed: the container layer can't be imported here
        is_container = any(cls.__name__ == "TestedContainer" for cls in type(owner).__mro__)
        self.container = safe(getattr(owner, "name", None)) if is_container else None

    def record_failed_container(self, name: str) -> None:
        self.container = safe(name)

    def record_docker_info(self, info: Mapping[str, Any]) -> None:
        hints = f"{info.get('OperatingSystem')} {info.get('Name')} {os.environ.get('DOCKER_HOST')}".lower()
        kind = next((kind for kind in ("docker desktop", "orbstack", "colima", "podman") if kind in hints), "other")
        memory, cpus = info.get("MemTotal"), info.get("NCPU")
        self.runtime = {
            "kind": kind.replace(" ", "_"),
            "version": safe(info.get("ServerVersion")),
            "cpus": cpus if isinstance(cpus, int) else None,
            "memory_gb": round(memory / 2**30, 1) if isinstance(memory, int) else None,
        }

    def record_exception(self, exc: BaseException) -> None:
        if isinstance(exc, KeyboardInterrupt):
            self.status = "interrupted"
        elif isinstance(exc, pytest.exit.Exception):
            if exc.returncode in (None, 0):
                return  # a deliberate exit, e.g. --declaration-report
            self.exit_code = exc.returncode
            if self.phase == "configure":  # e.g. an unknown scenario
                self.status = "usage_error"
                return
        else:
            self.exit_code = int(pytest.ExitCode.INTERNAL_ERROR)
        if self.crash is None:
            cls = type(exc)
            self.crash = {
                "phase": self.phase,
                "warmup": self.warmup,
                "container": self.container,
                "exception_type": safe(f"{cls.__module__}.{cls.__qualname__}".removeprefix("builtins."), IDENTIFIER),
                "stack": stack_fingerprint(exc.__traceback__),
            }

    def add_tests(self, nodeids: list[str]) -> None:
        self.selected = len(nodeids)
        self.test_files.update(path for nodeid in nodeids if (path := safe(nodeid.split("::")[0], TEST_FILE)))

    def add_outcome(self, outcome: str, nodeid: str) -> None:
        self.outcomes[outcome] += 1
        home = str(Path.home())
        is_test_name = safe(nodeid.split("::")[0], TEST_FILE) and len(nodeid) <= 300 and nodeid.isprintable()  # noqa: PLR2004
        if outcome in ("failed", "error") and len(self.failed_tests) < 50 and is_test_name:  # noqa: PLR2004
            if home in ("", "/") or home not in nodeid:
                self.failed_tests.append(nodeid)

    def payload(self, env: Mapping[str, str]) -> dict[str, Any]:
        exit_status = STATUSES.get(self.exit_code if self.exit_code is not None else -1, "unknown")
        status = self.status or ("crashed" if self.crash else exit_status)
        python_env = "nix" if env.get("IN_NIX_SHELL") else "venv" if sys.prefix != sys.base_prefix else "other"
        return {
            "service": "system-tests",
            "level": {"crashed": "error", "unknown": "error", "usage_error": "warn"}.get(status, "info"),
            "msg": f"system-tests run {status}",
            "source": "pytest",
            "run_id": safe(self.run_id, RUN_ID),
            "duration_s": round(time.monotonic() - self.started, 1),
            "exit_code": self.exit_code,
            "status": status,
            "phase": self.phase,
            "config": {
                "scenario": self.scenario,
                **{key: safe(value) for key, value in self.components.items()},
                "flags": self.flags,
                "test_files": sorted(self.test_files)[:200],
                "tests_selected": self.selected,
                "tests_deselected": None if self.xdist else self.deselected,  # xdist workers deselect, not us
            },
            "outcome": {**self.outcomes, "failed_tests": self.failed_tests},
            "crash": self.crash,
            "env": {
                "os": safe(platform.system()),
                "arch": safe(platform.machine()),
                "python": safe(platform.python_version()),
                "python_env": "docker_runner" if env.get("SYSTEM_TESTS_HOST_PROJECT_DIR") else python_env,
                "container_runtime": self.runtime,
            },
        }

    @pytest.hookimpl(hookwrapper=True)
    def pytest_sessionstart(self, session: pytest.Session) -> Generator[None, Any, None]:
        self.session = session
        yield from _phase_hook("warmup")(self)

    @pytest.hookimpl(hookwrapper=True)
    def pytest_collection_finish(self, session: pytest.Session) -> Generator[None, Any, None]:
        self.add_tests([item.nodeid for item in session.items])
        yield from _phase_hook("setup")(self)

    pytest_collection = _phase_hook("collection")
    pytest_runtestloop = _phase_hook("tests")
    pytest_sessionfinish = _phase_hook("teardown")

    @pytest.hookimpl(optionalhook=True)
    def pytest_xdist_node_collection_finished(self, ids: list[str]) -> None:
        """With xdist, the main process does not collect: workers report what they selected"""
        if not self.xdist:
            self.xdist = True
            self.add_tests(ids)

    def pytest_deselected(self, items: list[pytest.Item]) -> None:
        self.deselected += len(items)

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if report.failed:
            self.add_outcome("error", report.nodeid)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        wasxfail = hasattr(report, "wasxfail")
        if report.when == "call":
            outcome = ("xfailed" if report.skipped else "xpassed") if wasxfail else report.outcome
        elif report.skipped:
            outcome = "xfailed" if wasxfail else "skipped"
        else:
            outcome = "error" if report.failed else ""
        if outcome:
            self.add_outcome(outcome, report.nodeid)

    def pytest_unconfigure(self, config: pytest.Config) -> None:
        from utils import context  # noqa: PLC0415 (import cycle)

        scenario = getattr(context, "scenario", None)
        if self.self_test or (scenario is not None and not scenario.is_main_worker):
            return
        for key, getter in (
            ("library", lambda: context.library.name),
            ("library_version", lambda: context.library.version),
            ("weblog", lambda: context.weblog_variant),
            ("agent_version", lambda: context.agent_version),
        ):
            with suppress(Exception):  # may fail if the scenario crashed before it was set
                self.components[key] = str(getter()) or None
        if self.session is not None:
            self.exit_code = int(self.session.exitstatus)
        if self.phase == "teardown" and self.crash is None:
            self.phase = "finished"
        capture = config.pluginmanager.getplugin("capturemanager")
        with suppress(Exception), capture.global_and_fixture_disabled() if capture else nullcontext():
            send(self.payload(os.environ), os.environ)


def post(body: bytes) -> None:
    """TLS is verified. 0.5s per socket operation, and the caller does not wait more than 1s"""
    headers = {"Content-Type": "application/json"}
    request = urllib.request.Request(URL, data=body, headers=headers, method="POST")  # noqa: S310
    with urllib.request.urlopen(request, timeout=0.5) as response:  # noqa: S310
        response.read(1024)


def send(payload: dict[str, Any], env: Mapping[str, str], poster: Callable[[bytes], None] = post) -> None:
    """Send in a background thread, waiting at most 1s. SYSTEM_TESTS_TELEMETRY_DEBUG=1 prints instead"""

    def finalize_and_post() -> None:
        with suppress(Exception):
            git = ["git", "rev-parse", "HEAD"]
            sha = subprocess.run(git, cwd=REPO_ROOT, capture_output=True, text=True, timeout=0.5, check=False)
            payload["git_sha"] = safe(sha.stdout.strip(), re.compile(r"[0-9a-f]{40}"))
        with suppress(Exception):
            if env.get("SYSTEM_TESTS_TELEMETRY_DEBUG", "").lower() in ("1", "true"):
                sys.stderr.write(f"\nsystem-tests telemetry (not sent): {json.dumps(payload)}\n")
            else:
                poster(json.dumps(payload, separators=(",", ":")).encode())

    with suppress(Exception):
        thread = threading.Thread(target=finalize_and_post, daemon=True)
        thread.start()
        thread.join(1)


def install(config: pytest.Config) -> None:
    """Register the plugin, on the main pytest process only, when telemetry is enabled"""
    with suppress(Exception):
        if hasattr(config, "workerinput") or not is_enabled(os.environ):
            return
        groups = [config._parser._anonymous, *config._parser._groups]  # noqa: SLF001
        known = {name for group in groups for option in group.options for name in option.names()}
        run.run_id = safe(os.environ.get("SYSTEM_TESTS_RUN_ID", ""), RUN_ID) or str(uuid.uuid4())  # from run.sh
        run.flags = flag_names(list(config.invocation_params.args), known)
        config.pluginmanager.register(run, "system_tests_usage_telemetry")


# recorded even when telemetry is disabled: the plugin is just not registered
run = Run()

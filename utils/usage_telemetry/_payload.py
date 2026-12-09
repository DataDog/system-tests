"""Build the usage telemetry payload, from allowlisted and sanitized values only.

Nothing in this module may put a free-form string in the payload: every value is either computed here (counts,
booleans, durations), or checked against a strict pattern. See docs/execute/telemetry.md.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
import hashlib
import platform
import re
import sys
import traceback
from pathlib import Path
from types import TracebackType
from typing import Any

SERVICE = "system-tests"
SCHEMA_VERSION = 1

REPO_ROOT = Path(__file__).resolve().parents[2]

MAX_TEST_FILES = 200
MAX_FAILED_NODEIDS = 50
MAX_NODEID_LENGTH = 300
MAX_FRAMES = 20
MAX_FLAGS = 50
MAX_CONTAINERS = 20
MAX_EXCEPTION_CHAIN = 3

SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+@~-]{0,63}")
SCENARIO_NAME = re.compile(r"[A-Z0-9_]{1,64}")
FLAG_NAME = re.compile(r"-{1,2}[A-Za-z][A-Za-z0-9_-]{0,40}")
GIT_SHA = re.compile(r"[0-9a-f]{40}")
RUN_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
IDENTIFIER = re.compile(r"[A-Za-z_<][A-Za-z0-9_.<>]{0,127}")
EXCEPTION_TYPE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]{0,127}")
REPO_PYTHON_FILE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]{0,200}\.py")
TEST_FILE = re.compile(r"tests/[A-Za-z0-9_./-]{1,200}\.py")

# folders of the repo that hold third-party code, never reported in stack fingerprints
_THIRD_PARTY_PARTS = {"venv", ".venv", "site-packages", "node_modules"}
# frames of this module are noise in stack fingerprints
_OWN_PACKAGE = "utils/usage_telemetry/"


def safe(value: object, pattern: re.Pattern[str]) -> str | None:
    """Return ``value`` as a string if it fully matches ``pattern``, None otherwise"""
    if value is None:
        return None
    text = str(value)
    return text if pattern.fullmatch(text) else None


def repo_relative_path(filename: str) -> str | None:
    """Return the repo-relative path of a python file of the repo, None for anything else"""
    try:
        path = Path(filename).resolve()
        relative = path.relative_to(REPO_ROOT)
    except (ValueError, OSError):
        return None

    if _THIRD_PARTY_PARTS.intersection(relative.parts):
        return None

    return safe(relative.as_posix(), REPO_PYTHON_FILE)


def stack_fingerprint(tb: TracebackType | None) -> list[str]:
    """Return ``file:line:function`` for each frame of ``tb`` that lives in the repo, innermost last"""
    frames: list[str] = []
    for frame in traceback.extract_tb(tb):
        path = repo_relative_path(frame.filename)
        if path is None or path.startswith(_OWN_PACKAGE):
            continue
        function = safe(frame.name, IDENTIFIER) or "?"
        frames.append(f"{path}:{frame.lineno}:{function}")

    return frames[-MAX_FRAMES:]


def exception_type_name(exc: BaseException) -> str:
    cls = type(exc)
    name = cls.__qualname__ if cls.__module__ == "builtins" else f"{cls.__module__}.{cls.__qualname__}"
    return safe(name, EXCEPTION_TYPE) or "?"


def exception_chain(exc: BaseException) -> list[str]:
    """Type names of ``exc`` and of its causes, outermost first. Messages are never read."""
    chain: list[str] = []
    current: BaseException | None = exc
    while current is not None and len(chain) < MAX_EXCEPTION_CHAIN:
        chain.append(exception_type_name(current))
        current = current.__cause__ or current.__context__
    return chain


def test_file_of(nodeid: str) -> str | None:
    return safe(nodeid.split("::", 1)[0], TEST_FILE)


def safe_nodeid(nodeid: str) -> str | None:
    """Test nodeids are repo test names, kept if they look like one"""
    if test_file_of(nodeid) is None or len(nodeid) > MAX_NODEID_LENGTH or not nodeid.isprintable():
        return None
    home = str(Path.home())
    if home and home != "/" and home in nodeid:
        return None
    return nodeid


def flag_names(args: Iterable[str], known_options: set[str]) -> list[str]:
    """Names of the pytest options used in ``args``, never their values.

    Only options that pytest knows are reported, so a value that looks like an option is not leaked
    """
    names: list[str] = []
    for arg in args:
        if arg == "--":
            break
        if not arg.startswith("-") or arg == "-":
            continue

        name = arg.split("=", 1)[0]
        if name not in known_options and not name.startswith("--") and len(name) > 2:  # noqa: PLR2004
            name = name[:2]  # -n4, -vv, -kexpr

        if name in known_options and safe(name, FLAG_NAME) and name not in names:
            names.append(name)

    return names[:MAX_FLAGS]


def container_runtime(info: Mapping[str, Any], docker_host: str = "") -> dict[str, Any]:
    """Classify the docker engine from ``docker info``. Only the kind, version and resources are returned"""
    operating_system = str(info.get("OperatingSystem") or "")
    hints = f"{operating_system} {info.get('Name') or ''} {docker_host}".lower()

    if "docker desktop" in hints:
        kind = "docker_desktop"
    elif "orbstack" in hints:
        kind = "orbstack"
    elif "colima" in hints:
        kind = "colima"
    elif "podman" in hints:
        kind = "podman"
    elif "rancher" in hints:
        kind = "rancher_desktop"
    else:
        kind = "other"

    cpus = info.get("NCPU")
    memory = info.get("MemTotal")
    return {
        "kind": kind,
        "version": safe(info.get("ServerVersion"), SAFE_NAME),
        "cpus": cpus if isinstance(cpus, int) and not isinstance(cpus, bool) else None,
        "memory_gb": round(memory / 2**30, 1) if isinstance(memory, int) and not isinstance(memory, bool) else None,
    }


def python_env(env: Mapping[str, str]) -> str:
    if env.get("SYSTEM_TESTS_HOST_PROJECT_DIR"):
        return "docker_runner"
    if env.get("IN_NIX_SHELL"):
        return "nix"
    if sys.prefix != sys.base_prefix:
        return "venv"
    return "other"


def environment(env: Mapping[str, str], runtime: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "os": safe(platform.system(), SAFE_NAME),
        "arch": safe(platform.machine(), SAFE_NAME),
        "python": safe(platform.python_version(), SAFE_NAME),
        "python_env": python_env(env),
        "container_runtime": runtime,
    }


@dataclass
class Crash:
    phase: str
    exception_types: list[str]
    stack: list[str]
    warmup: str | None = None
    container: str | None = None

    @classmethod
    def from_exception(cls, phase: str, exc: BaseException, warmup: str | None, container: str | None) -> "Crash":
        return cls(
            phase=phase,
            exception_types=exception_chain(exc),
            stack=stack_fingerprint(exc.__traceback__),
            warmup=warmup,
            container=container,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "phase": self.phase,
            "warmup": self.warmup,
            "container": self.container,
            "exception_types": self.exception_types,
            "stack": self.stack,
            "stack_hash": hashlib.sha256("\n".join(self.stack).encode()).hexdigest()[:16] if self.stack else None,
        }


OUTCOMES = ("passed", "failed", "xfailed", "xpassed", "skipped", "error")


@dataclass
class RunState:
    """Everything gathered during a pytest run. Values are sanitized when they are recorded"""

    run_id: str
    started_at: float
    phase: str = "configure"
    self_test: bool = False
    scenario: str | None = None
    library_name: str | None = None
    library_version: str | None = None
    weblog: str | None = None
    agent_version: str | None = None
    flags: list[str] = field(default_factory=list)
    test_files: set[str] = field(default_factory=set)
    tests_selected: int | None = None
    tests_deselected: int = 0
    outcomes: dict[str, int] = field(default_factory=lambda: dict.fromkeys(OUTCOMES, 0))
    failed_tests: list[str] = field(default_factory=list)
    warmup: str | None = None
    warmup_container: str | None = None
    failed_containers: list[str] = field(default_factory=list)
    crash: Crash | None = None
    interrupted: bool = False
    exit_code: int | None = None
    crash_exit_code: int | None = None
    container_runtime: dict[str, Any] | None = None

    def add_test_file(self, nodeid: str) -> None:
        path = test_file_of(nodeid)
        if path is not None and len(self.test_files) <= MAX_TEST_FILES:
            self.test_files.add(path)

    def add_outcome(self, outcome: str, nodeid: str) -> None:
        self.outcomes[outcome] += 1
        if outcome in ("failed", "error") and len(self.failed_tests) < MAX_FAILED_NODEIDS:
            safe_id = safe_nodeid(nodeid)
            if safe_id is not None and safe_id not in self.failed_tests:
                self.failed_tests.append(safe_id)

    def add_failed_container(self, name: str) -> None:
        safe_name = safe(name, SAFE_NAME)
        if safe_name and safe_name not in self.failed_containers and len(self.failed_containers) < MAX_CONTAINERS:
            self.failed_containers.append(safe_name)

    def record_crash(self, exc: BaseException) -> None:
        if self.crash is None:
            container = self.failed_containers[0] if self.failed_containers else self.warmup_container
            self.crash = Crash.from_exception(self.phase, exc, self.warmup, container)

    @property
    def status(self) -> str:
        if self.interrupted:
            return "interrupted"
        if self.crash is not None:
            return "crashed"
        return {0: "passed", 1: "failed", 2: "interrupted", 3: "crashed", 4: "usage_error", 5: "no_tests"}.get(
            self.exit_code if self.exit_code is not None else -1, "unknown"
        )


def build_payload(
    state: RunState, *, duration: float, env: Mapping[str, str], git_sha: str | None = None
) -> dict[str, Any]:
    """The JSON log line sent to the intake, in the zap format of the Mosaic Telemetry client"""

    status = state.status
    test_files = sorted(state.test_files)

    return {
        "service": SERVICE,
        "level": "error" if status in ("crashed", "unknown") else "info",
        "msg": f"system-tests run {status}",
        "source": "pytest",
        "schema_version": SCHEMA_VERSION,
        "run_id": safe(state.run_id, RUN_ID),
        "git_sha": safe(git_sha, GIT_SHA),
        "duration_s": round(duration, 1),
        "exit_code": state.exit_code,
        "status": status,
        "phase": state.phase,
        "config": {
            "scenario": safe(state.scenario, SCENARIO_NAME),
            "library": {
                "name": safe(state.library_name, SAFE_NAME),
                "version": safe(state.library_version, SAFE_NAME),
            },
            "weblog": safe(state.weblog, SAFE_NAME),
            "agent_version": safe(state.agent_version, SAFE_NAME),
            "flags": [flag for flag in state.flags if safe(flag, FLAG_NAME)][:MAX_FLAGS],
            "test_files": test_files[:MAX_TEST_FILES],
            "test_files_truncated": len(test_files) > MAX_TEST_FILES,
            "tests_selected": state.tests_selected,
            "tests_deselected": state.tests_deselected,
        },
        "outcome": {
            **{outcome: state.outcomes.get(outcome, 0) for outcome in OUTCOMES},
            "failed_tests": state.failed_tests[:MAX_FAILED_NODEIDS],
        },
        "crash": state.crash.to_dict() if state.crash else None,
        "failed_containers": state.failed_containers,
        "env": environment(env, state.container_runtime),
    }

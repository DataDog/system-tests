"""Best-effort usage and crash telemetry of local system-tests runs.

What is collected, where it goes, and how to turn it off: docs/execute/telemetry.md

This module must never change the outcome of a run: every entry point swallows its errors.
"""

from collections.abc import Callable, Generator, Iterator, Mapping
from contextlib import contextmanager, nullcontext, suppress
import os
import time
from typing import Any
import uuid

import pytest

from ._payload import (
    IDENTIFIER,
    RUN_ID,
    SAFE_NAME,
    SCENARIO_NAME,
    RunState,
    build_payload,
    container_runtime,
    flag_names,
    safe,
)
from ._send import is_enabled, send

__all__ = [
    "RunState",
    "build_payload",
    "install",
    "is_enabled",
    "phase",
    "record_docker_info",
    "record_failed_container",
    "record_scenario",
    "record_warmup",
    "send",
]

PLUGIN_NAME = "system_tests_usage_telemetry"

_state: RunState | None = None


def _run_id(env: Mapping[str, str]) -> str:
    """Reuse the run id exported by run.sh, so both events can be joined"""
    return safe(env.get("SYSTEM_TESTS_RUN_ID", "").strip().lower(), RUN_ID) or str(uuid.uuid4())


def _known_options(config: pytest.Config) -> set[str]:
    try:
        parser = config._parser  # noqa: SLF001
        groups = [parser._anonymous, *parser._groups]  # noqa: SLF001
        return {name for group in groups for option in group.options for name in option.names()}
    except Exception:
        return set()


def install(config: pytest.Config) -> None:
    """Register the telemetry plugin, on the main pytest process only, when telemetry is enabled"""
    global _state  # noqa: PLW0603
    try:
        if hasattr(config, "workerinput") or not is_enabled(os.environ):
            return

        _state = RunState(run_id=_run_id(os.environ), started_at=time.monotonic())
        _state.flags = flag_names(config.invocation_params.args, _known_options(config))
        config.pluginmanager.register(_UsageTelemetryPlugin(_state), PLUGIN_NAME)
    except Exception:
        _state = None


def record_scenario(name: str, *, self_test: bool) -> None:
    """Called as soon as the scenario is known, before it is configured (which may crash).

    The framework's own tests (TEST_THE_TEST, MOCK_THE_TEST...) must not send anything, nor the runs they start
    """
    if self_test:
        os.environ["SYSTEM_TESTS_TELEMETRY"] = "0"
    if _state is not None:
        _state.scenario = safe(name, SCENARIO_NAME)
        _state.self_test = self_test


@contextmanager
def phase(name: str) -> Iterator[None]:
    """Record ``name`` as the current phase, and any exception raised in it as the crash of the run"""
    if _state is not None:
        _state.phase = name
    try:
        yield
    except BaseException as exc:
        _record_exception(exc)
        raise


def record_warmup(warmup: Callable) -> None:
    """Called by the scenario before each warmup, to know where it crashed"""
    try:
        if _state is None:
            return
        _state.warmup = safe(getattr(warmup, "__qualname__", None), IDENTIFIER) or "?"
        _state.warmup_container = None

        # duck-typed: this module can't import the container layer (see .importlinter)
        owner = getattr(warmup, "__self__", None)
        if any(cls.__name__ == "TestedContainer" for cls in type(owner).__mro__):
            _state.warmup_container = safe(getattr(owner, "name", None), SAFE_NAME)
    except Exception:  # noqa: S110
        pass


def record_failed_container(name: str) -> None:
    try:
        if _state is not None:
            _state.add_failed_container(name)
    except Exception:  # noqa: S110
        pass


def record_docker_info(info: Mapping[str, Any]) -> None:
    """Keep only the runtime kind, version and resources of a ``docker info`` result"""
    try:
        if _state is not None:
            _state.container_runtime = container_runtime(info, os.environ.get("DOCKER_HOST", ""))
    except Exception:  # noqa: S110
        pass


def _record_exception(exc: BaseException) -> None:
    try:
        if _state is None:
            return
        if isinstance(exc, KeyboardInterrupt):
            _state.interrupted = True
        elif isinstance(exc, pytest.exit.Exception):
            if exc.returncode in (None, 0):
                return  # a deliberate exit, e.g. --declaration-report
            _state.crash_exit_code = exc.returncode
        else:
            _state.crash_exit_code = int(pytest.ExitCode.INTERNAL_ERROR)
        _state.record_crash(exc)
    except Exception:  # noqa: S110
        pass


class _UsageTelemetryPlugin:
    def __init__(self, state: RunState) -> None:
        self.state = state
        self.session: pytest.Session | None = None

    def _wrap(self, name: str) -> Generator[None, Any, None]:
        self.state.phase = name
        outcome = yield
        if outcome.excinfo is not None:
            _record_exception(outcome.excinfo[1])

    @pytest.hookimpl(hookwrapper=True)
    def pytest_sessionstart(self, session: pytest.Session) -> Generator[None, Any, None]:
        self.session = session
        yield from self._wrap("warmup")

    @pytest.hookimpl(hookwrapper=True)
    def pytest_collection(self) -> Generator[None, Any, None]:
        yield from self._wrap("collection")

    @pytest.hookimpl(hookwrapper=True)
    def pytest_collection_finish(self, session: pytest.Session) -> Generator[None, Any, None]:
        try:
            self.state.tests_selected = len(session.items)
            for item in session.items:
                self.state.add_test_file(item.nodeid)
        except Exception:  # noqa: S110
            pass
        yield from self._wrap("setup")

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtestloop(self) -> Generator[None, Any, None]:
        yield from self._wrap("tests")

    @pytest.hookimpl(hookwrapper=True)
    def pytest_sessionfinish(self) -> Generator[None, Any, None]:
        yield from self._wrap("teardown")

    @pytest.hookimpl(optionalhook=True)
    def pytest_xdist_node_collection_finished(self, node: object, ids: list[str]) -> None:  # noqa: ARG002
        """With xdist, the main process does not collect: use what the first worker collected"""
        if self.state.tests_selected is None:
            self.state.tests_selected = len(ids)
            for nodeid in ids:
                self.state.add_test_file(nodeid)

    def pytest_deselected(self, items: list[pytest.Item]) -> None:
        self.state.tests_deselected += len(items)

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if report.failed:
            self.state.add_outcome("error", report.nodeid)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        try:
            outcome = _outcome_of(report)
            if outcome is not None:
                self.state.add_outcome(outcome, report.nodeid)
        except Exception:  # noqa: S110
            pass

    def pytest_internalerror(self, excinfo: pytest.ExceptionInfo[BaseException]) -> None:
        _record_exception(excinfo.value)

    def pytest_unconfigure(self, config: pytest.Config) -> None:
        with suppress(Exception):
            self._send(config)

    def _send(self, config: pytest.Config) -> None:
        from utils import context  # noqa: PLC0415 (import cycle)

        state = self.state
        if state.self_test:
            return

        scenario = getattr(context, "scenario", None)
        if scenario is not None:
            if not scenario.is_main_worker:
                return
            _read_components(state, context)

        if self.session is not None:
            state.exit_code = int(self.session.exitstatus)
        elif state.crash is not None:
            # crashed in pytest_configure, before the session reached this plugin
            state.exit_code = state.crash_exit_code
        if state.phase == "teardown" and state.crash is None:
            state.phase = "finished"

        payload = build_payload(state, duration=time.monotonic() - state.started_at, env=os.environ)

        capture = config.pluginmanager.getplugin("capturemanager")
        with capture.global_and_fixture_disabled() if capture else nullcontext():
            send(payload, os.environ)


def _read_components(state: RunState, context: Any) -> None:  # noqa: ANN401
    """Each property may fail if the scenario crashed before it was set"""
    for attribute, getter in (
        ("library_name", lambda: context.library.name),
        ("library_version", lambda: context.library.version),
        ("weblog", lambda: context.weblog_variant),
        ("agent_version", lambda: context.agent_version),
    ):
        try:
            value = getter()
            setattr(state, attribute, None if value in (None, "") else str(value))
        except Exception:  # noqa: S110
            pass


def _outcome_of(report: pytest.TestReport) -> str | None:
    wasxfail = hasattr(report, "wasxfail")
    if report.when == "call":
        if wasxfail:
            return "xfailed" if report.skipped else "xpassed"
        return report.outcome
    if report.when == "setup":
        if report.skipped:
            return "xfailed" if wasxfail else "skipped"
        if report.failed:
            return "error"
    if report.when == "teardown" and report.failed:
        return "error"
    return None

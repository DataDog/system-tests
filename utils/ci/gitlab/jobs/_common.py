"""Helpers shared by the scripts run by the jobs of the generated GitLab child pipeline.

Each script reads its inputs from the environment variables set on the GitLab job (see build_pipeline.py).
Variables that system-tests commands already understand (TEST_LIBRARY, SYSTEM_TESTS_WEBLOG, ...) are left in
the environment and reach build.sh/run.sh untouched. Everything else (static flags, values computed here, inputs
without an env var counterpart, like the weblog for build.sh) is passed as command line arguments.

Scripts run from the system-tests clone (see .system_tests_base in templates.yml), started by run_job.py.
They must only use the standard library: they are imported without the system-tests framework.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator


def log(message: str) -> None:
    sys.stdout.write(f"{message}\n")
    sys.stdout.flush()


def env(name: str) -> str:
    """Return a required environment variable, exit with an explicit error if missing."""
    value = os.environ.get(name, "")
    if not value:
        sys.exit(f"ERROR: environment variable {name} is required")
    return value


def project_dir() -> Path:
    """$CI_PROJECT_DIR, parent of the system-tests clone, where artifacts are collected."""
    return Path(env("CI_PROJECT_DIR"))


@contextmanager
def section(name: str, description: str, *, collapsed: bool = True) -> Iterator[None]:
    """Collapsible section in the GitLab job log."""
    log(f"section_start:{int(time.time())}:{name}[collapsed={str(collapsed).lower()}]\r\x1b[0K{description}")
    try:
        yield
    finally:
        log(f"section_end:{int(time.time())}:{name}\r\x1b[0K")


# For the best-effort datadog-ci calls that only send metadata (see run()): without a timeout, a hung call blocks
# the job until its own timeout. A healthy call (one small API request plus Node startup) takes a few seconds.
# Same values as the dd_ci_retry --allow-failure calls in templates.yml.
DD_CI_TIMEOUT = 15
DD_CI_ATTEMPTS = 3
# after a failed attempt, wait RETRY_BACKOFF * <attempt number> seconds
RETRY_BACKOFF = 5
# SIGKILL a command that is still running this long after the SIGTERM of its timeout
KILL_AFTER = 10

# Unix time at which the job script is killed with SIGTERM, set by run jobs (run_bounded in child-pipeline.yml).
# That SIGTERM doesn't reach run.sh, started by run_interruptible() in a process group of its own, which has deadlines
# of its own, before it.
JOB_SCRIPT_DEADLINE_VARIABLE = "SYSTEM_TESTS_JOB_SCRIPT_DEADLINE"
# run.sh is interrupted this long before the job script deadline: up to RUN_TEARDOWN_TIMEOUT for pytest to tear down,
# then the rest for the job script to finish (e.g. send its metrics, a few seconds)
RUN_DEADLINE_MARGIN = 120
# ... and this long before the job timeout, counted from the start of the job (CI_JOB_STARTED_AT): up to
# RUN_TEARDOWN_TIMEOUT for pytest to tear down, then the rest for the end of the job script, after_script (the JUnit
# upload, a few seconds) and the upload of the artifacts (a few seconds)
JOB_DEADLINE_MARGIN = 180
# SIGKILL run.sh if it is still running this long after its SIGINT. Its teardown (stopping the containers,
# collecting their logs, writing the JUnit report) usually takes a few seconds.
RUN_TEARDOWN_TIMEOUT = 60
# run.sh is not started with less time than this before its deadline: not even enough to tear down
RUN_MIN_TIME = RUN_TEARDOWN_TIMEOUT + 10
# exit code of a job whose run.sh was cut short by the job deadline: retried (exit_codes of the retry of run jobs)
INFRA_EXIT_CODE = 255


def run(
    command: list[str],
    *,
    allow_failure: bool = False,
    check: bool = True,
    timeout: int | None = None,
    attempts: int = 1,
) -> int:
    """Run a command and return its return code.

    With a timeout (in seconds), each attempt is run through coreutils timeout, which also kills its children (e.g.
    the command run by dd-sts exchange): exit code 124 on timeout, 137 if it had to be killed. Up to attempts
    attempts are made, until one succeeds, with a short pause between them.

    If it fails: with allow_failure, only log a warning; otherwise, exit with its return code, unless check is
    False, in which case the caller handles the failure.
    """
    name = command[0]
    if timeout is not None:
        command = ["timeout", f"--kill-after={KILL_AFTER}s", f"{timeout}s", *command]
    returncode = 0
    for attempt in range(1, attempts + 1):
        log(f"$ {' '.join(command)}")
        returncode = subprocess.run(command, check=False).returncode
        if returncode == 0:
            break
        if attempt < attempts:
            log(f"WARNING: {name} failed with exit code {returncode} (attempt {attempt}/{attempts}), retrying")
            time.sleep(RETRY_BACKOFF * attempt)
    if returncode != 0:
        if allow_failure:
            log(f"WARNING: {name} failed with exit code {returncode}, ignored")
        elif check:
            sys.exit(returncode)
    return returncode


def tag_job(job_type: str) -> None:
    # job metadata for Datadog CI Visibility: the Datadog API being unavailable must not fail the job
    run(
        ["datadog-ci", "tag", "--level", "job", "--tags", f"system-tests.job_type:{job_type}"],
        allow_failure=True,
        timeout=DD_CI_TIMEOUT,
        attempts=DD_CI_ATTEMPTS,
    )


def traced(name: str, command: list[str], *, scenario: str | None = None, check: bool = True) -> int:
    """Run a command wrapped in a datadog-ci span, tagged with the library/weblog/scenario of the job.

    Return its return code, see run() for check.
    """
    tags = [f"system-tests.library:{env('TEST_LIBRARY')}"]
    if weblog := os.environ.get("SYSTEM_TESTS_WEBLOG"):
        tags.append(f"system-tests.weblog:{weblog}")
    if scenario:
        tags.append(f"system-tests.scenario:{scenario}")

    tag_args = [arg for tag in tags for arg in ("--tags", tag)]
    return run(["datadog-ci", "trace", "--name", name, *tag_args, "--", *command], check=check)


def _run_deadline() -> tuple[int, str, int] | None:
    """(Unix time, description, exit code) of the first deadline of run.sh, None outside of run jobs.

    - RUN_DEADLINE_MARGIN before the deadline of the job script: our code took too long, a script failure (124)
    - JOB_DEADLINE_MARGIN before the job timeout, counted from the start of the job, if known: the job started late
      (slow pod start or setup), so that the job timeout would come first. It comes first when the job script started
      more than 4 minutes after the job (5 minutes left by run_bounded, minus the difference between both margins).
      An infrastructure failure, retried.
    """
    script_deadline = os.environ.get(JOB_SCRIPT_DEADLINE_VARIABLE, "")
    if not script_deadline.isdigit():
        return None
    deadlines = [
        (
            int(script_deadline) - RUN_DEADLINE_MARGIN,
            "deadline of the job script (job timeout minus 5 minutes, from the start of the job script)",
            124,
        )
    ]
    try:
        job_start = datetime.fromisoformat(os.environ.get("CI_JOB_STARTED_AT", "")).timestamp()
        job_timeout = int(os.environ.get("CI_JOB_TIMEOUT", ""))
    except ValueError:
        log("WARNING: CI_JOB_STARTED_AT or CI_JOB_TIMEOUT missing or invalid, run.sh only bounded by the job script")
    else:
        deadlines.append(
            (
                int(job_start) + job_timeout - JOB_DEADLINE_MARGIN,
                "job timeout, counted from the start of the job: the job started late (pod start, setup), retried",
                INFRA_EXIT_CODE,
            )
        )
    return min(deadlines)


def run_interruptible(name: str, command: list[str], *, scenario: str, check: bool = True) -> int:
    """Run a run.sh command like traced(), interrupted before its first deadline, see _run_deadline().

    At that time, coreutils timeout sends SIGINT to run.sh and its children (its process group): pytest handles it
    like a Ctrl+C and tears the scenario down (container logs, JUnit report). It is killed RUN_TEARDOWN_TIMEOUT later
    if still running. The exit code is then the one of the deadline. With less than RUN_MIN_TIME left, run.sh isn't
    started. Return the return code, see run() for check.
    """
    deadline = _run_deadline()
    if deadline is None:
        return traced(name, command, scenario=scenario, check=check)

    deadline_time, description, deadline_returncode = deadline
    remaining = deadline_time - int(time.time())
    if remaining < RUN_MIN_TIME:
        log(f"ERROR: {scenario} not run, only {remaining}s left before the {description}")
        returncode = deadline_returncode
    else:
        bounded = ["timeout", "--signal=INT", f"--kill-after={RUN_TEARDOWN_TIMEOUT}s", f"{remaining}s", *command]
        returncode = traced(name, bounded, scenario=scenario, check=False)
        # 124: interrupted, 137: killed after RUN_TEARDOWN_TIMEOUT, unless before the deadline (e.g. OOM killed)
        if returncode in (124, 137) and time.time() >= deadline_time:
            log(f"ERROR: {scenario} interrupted at the {description}")
            returncode = deadline_returncode
    if returncode and check:
        sys.exit(returncode)
    return returncode


def copy_upstream_binaries() -> None:
    """Copy the binaries downloaded from upstream jobs into binaries/.

    SYSTEM_TESTS_BINARIES_ARTIFACT_PATH (relative to $CI_PROJECT_DIR) is only set on jobs that download
    upstream artifacts, nothing to do otherwise.
    """
    artifact_path = os.environ.get("SYSTEM_TESTS_BINARIES_ARTIFACT_PATH", "")
    if not artifact_path:
        return

    with section("copy_binaries", "Copying pre-built binaries into binaries/"):
        shutil.copytree(project_dir() / artifact_path, "binaries", symlinks=True, dirs_exist_ok=True)
        run(["ls", "-la", "binaries/"])


def emit_execution_time_metric() -> None:
    """Report the time elapsed since the start of the parent pipeline."""
    start_time = os.environ.get("SYSTEM_TESTS_GENERATED_PIPELINE_START_TIME", "")
    if not start_time.isdigit():
        log(
            "SYSTEM_TESTS_GENERATED_PIPELINE_START_TIME not set or not numeric "
            f"('{start_time}'), skipping metric emission"
        )
        return

    elapsed = int(time.time()) - int(start_time)
    # like tag_job: a metric that can't be sent must not fail the job
    run(
        ["datadog-ci", "measure", "--level", "job", "--measures", f"system-tests.total_duration:{elapsed}"],
        allow_failure=True,
        timeout=DD_CI_TIMEOUT,
        attempts=DD_CI_ATTEMPTS,
    )

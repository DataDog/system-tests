# Usage and crash telemetry

When you run system-tests on your laptop, `./run.sh`, `./build.sh` and pytest send a small, anonymous report at the end of the run. It helps the system-tests team find crashes, and learn which scenarios, libraries and weblogs are used.

It is best effort. Sending never blocks the run for more than about one second, and it never changes the exit code. If the intake is unreachable, the report is dropped.

## Turn it off

Set one of these variables:

```bash
export SYSTEM_TESTS_TELEMETRY=0   # or false
export DO_NOT_TRACK=1             # the cross-tool convention
```

Nothing is sent in these cases:

* in CI, when `CI`, `GITLAB_CI` or `GITHUB_ACTIONS` is set;
* during the framework's own tests: the `TEST_THE_TEST`, `MOCK_THE_TEST` and `MOCK_THE_TEST_2` scenarios, and every run they start.

To see what would be sent, set `SYSTEM_TESTS_TELEMETRY_DEBUG=1`. The report is printed on stderr, and nothing is sent.

## Where it goes

Each report is a single JSON log line, posted to Datadog's internal Mosaic Telemetry intake: `https://mosaic-telemetry-logs.us1.ddbuild.io`, with `service:system-tests`. The intake is only reachable from the Datadog network (AppGate). From anywhere else, the connection times out after 0.5 seconds. TLS certificates are verified.

A run sends up to three reports, which share a `run_id`: one from `run.sh`, one from `build.sh` if `run.sh` calls it, and one from pytest. Each report has a `source` field set to `run.sh`, `build.sh` or `pytest`.

## What is collected

Only these values are collected. Each one is either computed by system-tests, or checked against a strict pattern before it is added.

| Group | Values |
|-------|--------|
| Run | `run_id` (random UUID), system-tests git commit SHA, duration, exit code, status, last phase reached |
| Configuration | scenario, library name and version, weblog, agent version, names of the `run.sh`/`build.sh`/pytest options used (never their values: for `-k`, only that it was used), test files selected (repo-relative, up to 200), number of selected and deselected tests |
| Outcome | number of passed, failed, xfailed, xpassed, skipped and errored tests, nodeids of failed and errored tests (up to 50) |
| Crash | phase (configure, warmup, collection, setup, tests, teardown), warmup step and container, exception types, stack fingerprint: `file:line:function` for frames inside the repo only, with repo-relative paths |
| Environment | OS and architecture, Python and bash versions, nix or venv, container runtime (Docker Desktop, colima, OrbStack, podman, Rancher Desktop or other), its version, and the CPUs and memory it provides |

The shell reports (`run.sh`, `build.sh`) contain the run, configuration and environment groups. The phases they report are `args`, `venv`, `python_check`, `scenario_resolution`, `pytest` and `finished` for `run.sh`, and `build` for `build.sh`. A crash before pytest starts, such as a broken venv or Docker not running, is reported here. So is a killed pytest (exit code 137).

## What is never collected

Usernames, hostnames, emails, absolute paths, the home directory, git branch, remotes and author, raw command lines, option values, environment variables, log contents, exception messages and IP addresses.

## Implementation

* pytest: [`utils/usage_telemetry/`](../../utils/usage_telemetry/__init__.py), installed by `conftest.py`. The report is sent from `pytest_unconfigure`, because `pytest_sessionfinish` is skipped when a warmup crashes.
* shell: [`utils/scripts/telemetry.sh`](../../utils/scripts/telemetry.sh), sourced by `run.sh` and `build.sh`, sends from an `EXIT` trap.
* tests: `tests/test_the_test/test_usage_telemetry.py`.

---

## See also

- [Run](./run.md) -- run options, test selection, scenarios
- [Build](./build.md) -- build options
- [Back to execute index](./README.md)

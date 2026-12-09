# Usage and crash telemetry

When you run system-tests on your laptop, `./run.sh`, `./build.sh` and pytest send a small anonymous report at the end of the run. It helps the system-tests team find crashes, and learn which scenarios, libraries and weblogs are used. It is best effort: it never blocks the run for more than about one second, and never changes its exit code.

## Turn it off

Set `SYSTEM_TESTS_TELEMETRY=0` (or `false`), or `DO_NOT_TRACK=1`.

Nothing is sent in CI (`CI`, `GITLAB_CI` or `GITHUB_ACTIONS` set), nor by the framework's own tests (`TEST_THE_TEST`, `MOCK_THE_TEST*` and the runs they start).

To see what would be sent, set `SYSTEM_TESTS_TELEMETRY_DEBUG=1`: reports are printed on stderr instead of being sent.

## Where it goes

Each report is one JSON log line, posted to Datadog's internal Mosaic Telemetry intake (`https://mosaic-telemetry-logs.us1.ddbuild.io`, `service:system-tests`). It is reachable only from AppGate. Elsewhere, the connection times out after 0.5 seconds. TLS certificates are verified.

A `./run.sh` invocation sends one `run.sh` report, at most one `build.sh` report (when `run.sh` rebuilds the venv), and one `pytest` report per scenario it runs. They share a `run_id`.

## What is collected

Only these values. Each one is computed by system-tests, or checked against a strict pattern.

* **run:** random `run_id`, system-tests commit SHA, duration, exit code, status, last phase reached
* **configuration:** scenario, library and its version, weblog, agent version, names of the pytest options used (never their values), test files selected (repo-relative), number of selected and deselected tests
* **outcome:** number of passed, failed, xfailed, xpassed, skipped and errored tests, and the nodeids of the failed ones
* **crash:** phase (configure, warmup, collection, setup, tests, teardown), warmup step, container, exception type, and `file:line:function` for frames inside the repo
* **environment:** OS, architecture, Python version, nix or venv, container runtime kind, version, CPUs and memory

The shell reports only have the run fields, the scenarios, the OS and the architecture. They catch failures before pytest starts, such as a broken venv, and a killed pytest (exit code 137).

**Never collected:** usernames, hostnames, emails, absolute paths, git branch or remotes, command lines, option values, environment variables, logs, exception messages, IP addresses.

## Implementation

[`utils/usage_telemetry.py`](../../utils/usage_telemetry.py) for pytest (it sends from `pytest_unconfigure`, which runs even when a warmup crashes), and [`utils/scripts/telemetry.sh`](../../utils/scripts/telemetry.sh), used by an `EXIT` trap in `run.sh` and `build.sh`.

---

- [Back to execute index](./README.md)

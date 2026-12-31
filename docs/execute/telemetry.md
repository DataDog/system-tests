# Usage and crash telemetry

At the end of a local run, `./run.sh` and pytest each send a small anonymous report. It helps the system-tests team find crashes, and learn which scenarios, libraries and weblogs are used. Sending is best effort: it never blocks the run for more than about one second, and never changes the exit code.

**Turn it off** with `SYSTEM_TESTS_TELEMETRY=0` (or `false`), or `DO_NOT_TRACK=1`. Nothing is sent in CI (`CI`, `GITLAB_CI` or `GITHUB_ACTIONS` set), nor by the framework's own tests (`TEST_THE_TEST`, `MOCK_THE_TEST*` and the runs they start). With `SYSTEM_TESTS_TELEMETRY_DEBUG=1`, reports are printed on stderr instead of being sent.

**Where it goes:** one JSON log line per report, posted to Datadog's internal Mosaic Telemetry intake (`https://mosaic-telemetry-logs.us1.ddbuild.io`, `service:system-tests`), with TLS verification. The intake is only reachable from AppGate: elsewhere, the connection times out after 0.5 seconds. A `./run.sh` invocation sends one `run.sh` report, and one `pytest` report per scenario it runs. They share a `run_id`.

**What is collected:**

* `run.sh`: run id, exit code, last phase reached (args, venv, scenario_resolution, pytest, finished), scenario names, OS, architecture, system-tests commit SHA
* pytest: run id, duration, exit code, run status, last phase reached, scenario, library and version, weblog, number of tests selected, number of tests per outcome, OS, architecture, Python version, commit SHA
* on a crash: the phase, the exception type, and `file:line:function` of the frames inside the repo
* on a crash or an environment error (e.g. Docker not running): the container that failed to start, if any

The pytest run status (`run_status`) is one of `passed`, `failed`, `no_tests`, `crashed` (an unexpected exception), `interrupted` (Ctrl-C), `usage_error` (e.g. an unknown scenario or test path, or `--help`), `environment_error` (the run stopped itself, e.g. Docker not running), and `unknown` for any other exit code.

**Never collected:** usernames, hostnames, emails, absolute paths, test names, git branch or remotes (but the library version is sent as-is, so a local version part such as `+mybranch` is kept), command lines, option values, environment variables, logs, exception messages, IP addresses.

The code is in [`utils/usage_telemetry.py`](../../utils/usage_telemetry.py) and at the top of [`run.sh`](../../run.sh).

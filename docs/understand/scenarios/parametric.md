# APM library parametric tests

The tests in this submodule target a shared interface so that **all** the APM libraries can be tested with a single test case.

This enables us to write unit/integration-style test cases that can be shared.

Example:

```python
from utils.docker_fixtures.spec.trace import find_span, find_trace, find_span_in_traces, find_first_span_in_trace_payload, find_root_span

@pytest.mark.parametrize("library_env", [{"DD_ENV": "prod"}])
def test_datadog_spans(library_env, test_library, test_agent):
    with test_library:
        with test_library.dd_start_span("operation") as s1:
            with test_library.dd_start_span("operation1", service="hello", parent_id=s1.span_id) as s2:
                pass

        with test_library.dd_start_span("otel_rocks") as os1:
            pass

    # Waits for 2 traces to be captured and avoids sorting the received spans by start time
    # Here we want to perserve the order of spans to easily access the chunk root span (first span in payload)
    traces = test_agent.wait_for_num_traces(2, sort_by_start=False)
    assert len(traces) == 2, traces

    trace1 = find_trace(traces, s1.trace_id)
    assert len(trace1) == 2

    span1 = find_span(trace1, s1.span_id)
    # Ensure span1 is the root span of trace1
    assert span1 == find_root_span(trace1)
    assert span1["name"] == "operation"

    span2 = find_span(trace1, s2.span_id)
    assert span2["name"] == "operation1"
    assert span2["service"] == "hello"

    # Chunk root span can be span1 or span2 depending on how the trace was serialized
    # This span will contain trace level tags (ex: _dd.p.tid)
    first_span = find_first_span_in_trace_payload(trace1)
    # Make sure trace level tags exist on the chunk root span
    assert "language" in first_span["meta"]
    assert first_span["meta"]["env"] == "prod"

    # Get one span from the list of captured traces
    ospan = find_span_in_traces(traces, os1.trace_id, os1.span_id)
    assert ospan["resource"] == "otel_rocks"
    assert ospan["meta"]["env"] == "prod"
```

- This test case runs against all the APM libraries and is parameterized with two different environments specifying two different values of the environment variable `DD_ENV`.
- `test_library.dd_start_span` creates a new span using the shared HTTP interface.
- The request is sent to a HTTP server by language. Implementations can be found in `utils/build/docker/<lang>/parametric`. More information in [Http Server Implementations](#http-server-implementations).
- Data is flushed to the test agent after the with test_library block closes.
- Data (usually traces) are retrieved using the `test_agent` fixture and we assert that they look the way we'd expect.


## Usage


### Installation

Make sure you're in the root of the repository before running these commands.

The following dependencies are required to run the tests locally:

- Docker
- Python 3.12

### Running the tests

Build will happen at the beginning of the run statements.

Run all the tests for a particular tracer library:

```sh
TEST_LIBRARY=dotnet ./run.sh PARAMETRIC
```

Run a specific test (`test_metrics_msgpack_serialization_TS001`):

```sh
TEST_LIBRARY=dotnet ./run.sh PARAMETRIC -k test_metrics_msgpack_serialization_TS001
```

Run all tests matching pattern

```sh
TEST_LIBRARY=dotnet ./run.sh PARAMETRIC -k test_metrics_
```

Tests can be aborted using CTRL-C but note that containers maybe still be running and will have to be shut down.

### Running the tests for a custom tracer
To run tests against custom tracer builds, refer to the [Binaries Documentation](../../execute/binaries.md)

#### After Testing with a Custom Tracer:
Note: Most of the ways to run system-tests with a custom tracer version involve modifying the binaries directory. Modifying the binaries will alter the tracer version used across your local computer. Once you're done testing with the custom tracer, ensure you **remove** it. For example for Python:
```bash
rm -rf binaries/python-load-from-pip
```

### Using Pytest

The tests are executed using pytest. Below are some common command-line options you can use to control and customize your test runs.
- `-k EXPRESSION`: Run tests that match the given expression (substring or pattern). Useful for running specific tests or groups of tests.

```sh
TEST_LIBRARY=dotnet ./run.sh PARAMETRIC -k test_metrics_msgpack_serialization_TS001
```

- `-L`: To specifiy a language using an argument rather than env
```sh
./run.sh PARAMETRIC -L dotnet -k test_metrics_msgpack_serialization_TS001
```

- `-v`: Increase verbosity. Shows each test name and its result (pass/fail) as they are run.

```sh
TEST_LIBRARY=dotnet ./run.sh PARAMETRIC -v
```

- `-vv`: Even more verbose output. Provides detailed information including setup and teardown for each test.

```sh
TEST_LIBRARY=dotnet ./run.sh PARAMETRIC -vv -k test_metrics_
```

- `-s`: Disable output capture. Allows you to see print statements and logs directly in the console.

```sh
TEST_LIBRARY=dotnet ./run.sh PARAMETRIC -s
```

### Making parametric runs faster

- **Skip the build when the image already exists:** Use `--skip-parametric-build` (or set `SKIP_PARAMETRIC_BUILD=1`) when you are only changing test code. This avoids rebuilding the parametric library image on every run, saving ~3–4s per invocation. When you change the Dockerfile or app code under `utils/build/docker/<lang>/parametric/`, run without this option so the image is rebuilt.

  ```sh
  TEST_LIBRARY=java ./run.sh PARAMETRIC --skip-parametric-build tests/parametric/test_startup_logs.py
  ```

- **Per-test time is dominated by library process startup:** For Java and other heavy runtimes, most of the time for each test is starting the JVM and the parametric app. Running multiple tests in one invocation amortizes session setup (build, agent, network).

### Understanding the test outcomes
Please refer to this [chart](../../execute/test-outcomes.md)

### Debugging

The stdout and stderr logs of the test run will include the output from the library server and the test agent container.
These can be used to debug the test case.

The output also contains the commands used to build and run the containers which can be run manually to debug the issue
further.

The logs are contained in this folder:  `./logs_parametric`. For each test, `outputs/<TestClass>/<test_name>/` holds:

- `server_log.log`: the output of the library server container
- `tracer_logs/`: the tracer log files, copied from the container once it is stopped (the folder set by
  `DD_TRACE_LOG_DIRECTORY`, or `/var/log/datadog` if it is not set). Only present if the tracer wrote log files,
  e.g. the .NET tracer.

## Troubleshooting

- Ensure docker is running.
- Ensure you do not have a datadog agent running outside the tests (`ps aux | grep 'datadog'` can help you check this).
- Exiting the tests abruptly maybe leave some docker containers running. Use `docker ps` to find and `docker kill` any
  containers that may still be running.

### Tests failing locally but not in CI

A cause for this can be that the Docker image containing the APM library is cached locally with an older version of the
library. Deleting the image will force a rebuild which will resolve the issue.

```sh
docker image rm <library>-test-library
```

### Disable build kit

If logs like

```
Failed to fire hook: while creating logrus local file hook: user: Current requires cgo or $USER, $HOME set in environment
[2023-01-04T21:44:49.583965000Z][docker-credential-desktop][F] get system info: exec: "sw_vers": executable file not found in $PATH
[goroutine 1 [running, locked to thread]:
[common/pkg/system.init.0()
[	common/pkg/system/os_info.go:32 +0x1bc
#3 ERROR: rpc error: code = Unknown desc = error getting credentials - err: exit status 1, out: ``
```

are being produced then likely build kit has to be disabled.

To do that open the Docker UI > Docker Engine. Change `buildkit: true` to `buildkit: false` and restart Docker.

### Docker Cleanup
If you encounter an excessive number of errors during your workflow, one potential solution is to perform a cleanup of Docker resources. This can help resolve issues related to corrupted containers, dangling images, or unused volumes that might be causing conflicts.

```sh
docker system prune
```

**⚠️ Warning:**
Executing `docker system prune` will remove all stopped containers, unused networks, dangling images, and build caches. This action is **irreversible** and may result in the loss of important data. Ensure that you **do not** need any of these resources before proceeding.

## Developing the tests

### Extending the interface

The Python implementation of the interface `app/python`, when run, provides a specification of the API when run.
See the steps below in the HTTP section to run the Python server and view the specification.

### Shared Interface

The HTTP interface every parametric server implements (startup, readiness, and all endpoints with their request and
response fields) is described in [Parametric weblogs: HTTP interface](../weblogs/parametric_weblog.md). When you add
or change an endpoint, update that document in the same PR.

The Python server is the reference implementation. To browse its OpenAPI documentation:

1. `./utils/scripts/parametric/run_reference_http.sh`
2. Navigate to http://localhost:8000/docs in your web browser to access the documentation.
3. You can download the OpenAPI schema from http://localhost:8000/openapi.json. This schema can be imported into tools like [Postman](https://learning.postman.com/docs/integrations/available-integrations/working-with-openAPI/) or other API clients to facilitate development and testing.

#### Feature Flag evaluation provider status

`test_library.ffe_evaluate(...)` returns `providerStatus`: the OpenFeature provider status that the SDK reports for the app's client (`NOT_READY`, `READY`, `STALE`, `ERROR`, or `FATAL`). Apps read it from their OpenFeature SDK (for example `client.providerStatus` in Node.js or `get_provider_status()` in Python) and never derive it from the evaluation result. The Ruby app reads the SDK's private provider state on openfeature-sdk 0.5.x, the newest its image's Ruby supports. An app whose SDK cannot report it omits the field or returns `null`. Tests use it as positive evidence of a provider state, for example that initialization failed when `/ffe/start` returns success.

#### Standalone Rules Configuration

`test_library.ffe_fetch_rules_configuration(options)` calls `POST /ffe/fetch-rules-configuration` (currently implemented in Node.js only). It fetches and serializes configuration using the public standalone FFE helpers in a fresh process, without initializing a tracer or OpenFeature provider. The response is either `{ "wire": "...", "diagnostics": [] }` or `{ "error": { "name": "ConfigurationFetchError", "code": "...", "message": "...", "status": 403 }, "diagnostics": [] }`. `status` is present only for HTTP failures. The adapter captures the helper's logger messages in `diagnostics` so tests can assert dropped or server-ignored selection diagnostics. Unexpected failures return HTTP 500.

Options use the Node helper's names (`distributionChannel`, `apiKey`, `clientToken`, `env`, `site`, `flagSelection`, `timeoutMs`). The test-only `abort` option supplies an already-aborted signal; `abortAfterMs` cancels an in-flight operation after the specified delay. `SYSTEM_TESTS_FFE_RULES_BASE_URL` routes the helper's custom Fetch transport to the mock backend, preserving paths, queries, headers, and redirect/cancellation options. No browser handoff is performed.

The shared `mocked_backend` fixture serves these protobuf responses. Import shared FFE constants and fixture helpers from `utils.mocked_backend.ffe`. On the server distribution endpoint, explicitly accepting `application/protobuf` selects protobuf, including in comma-separated `Accept` lists with a positive quality value. Wildcard-only requests and existing agentless provider tests continue to receive JSON.

Use `mocked_backend.client.ffe_set_response` or `mocked_backend.client.ffe_set_responses` with `response_format="protobuf"` to configure these responses; the default format is JSON. The standalone precomputed-fetch tests use `response_format="precomputed"` for the separate POST response timeline. Each format has an independent response timeline, and controls reject response IDs unsupported by the selected format. `mocked_backend.client.ffe_reset` resets all timelines and the shared request history, serves the root UFC again instead of an `ffe_use_suite` suite, and clears `ffe_set_flag_selection_ignored_reason`. Use `mocked_backend.ffe_get_requests` to inspect paths, queries, headers, and precomputed POST bodies without including fixture control traffic.

The protobuf response IDs `selection_ignored_empty`, `selection_ignored_tag_load_failed`, and `selection_ignored_unknown` return the full rules fixture with a `DD-Flag-Selection-Ignored` header set to an empty string, `tag_load_failed`, or `future_reason`, respectively. Use these shared responses to test selection diagnostics without replacing the rules endpoint handler. The `valid` response omits the header.

#### Standalone Precomputation

`test_library.ffe_precompute_configuration(payload)` calls `POST /ffe/precompute-configuration` (Node.js only). It starts a fresh process without tracer/provider initialization and calls the public `dd-trace/openfeature/rules-based` helpers. Supply either a serialized `wire` or `fetchOptions` (using the same custom transport as the rules-fetch endpoint), an array of `contexts`, and optional precomputation `options`. One configuration is reused for every context. No browser is initialized.

Success returns `{ "results": [{ "wire": "...", "errors": [{ "flagKey": "...", "errorCode": "PARSE_ERROR" }] }], "httpRequests": 0, "exposureEvents": 0 }`. The error array contains omitted-flag diagnostics. Expected input/fetch failures return an `error` object with `name`, `code`, and `message`, plus the same counters; unexpected failures return HTTP 500. Input validation failures expect zero requests. HTTP fetch failures expect one request and include `error.status`; successful fetching followed by precomputation also expects one request. Local conversion expects zero requests.

Counts observe Node's Undici/HTTP request diagnostics and the `ffe:exposure:submit` channel, from before import until child-process exit. They do not directly observe queued evaluation telemetry, which has no corresponding diagnostic channel.

Each precomputation test group also makes a separate positive-control call with `exposureControl: { "flagKey": "checkout", "context": { "targetingKey": "subject-us", "country": "US" } }` and the same rules fixture. Only this mode registers a `DatadogCoreProvider` with exposure tracking enabled and evaluates the specified boolean flag. It returns `controlEvaluation` and must observe one SDK-produced exposure through the same child-process subscription, with no HTTP requests or uploader. Normal precomputation calls still initialize no provider, and their counts exclude the separate control process.

#### Effective OpenTelemetry configuration

Use `test_library.otel_effective_config()` to inspect resolved OTLP exporter timeouts.
For Node.js it calls the diagnostic endpoint `GET /otel/effective_config`; for other
SDKs it reads the existing `/trace/config` endpoint. The returned dictionary contains:

- `otel_exporter_otlp_traces_timeout_ms`
- `otel_exporter_otlp_metrics_timeout_ms`
- `otel_exporter_otlp_logs_timeout_ms`

Values are strings in milliseconds, or `None` when the SDK does not expose the setting.
Zero values are preserved. The Node.js endpoint adapts private SDK configuration fields
to this contract and reports the SDK's resolved values, including its validation and
defaults. Its `/trace/config` endpoint continues to return an empty configuration.
The existing `test_library.config()` method also reads Node.js timeout fields from
the diagnostic endpoint, so tests using that method can inspect these values.

### Architecture: How System-tests work

Below is an overview of how the testing architecture is structured:

- Shared Tests in Python: We write shared test cases using Python's pytest framework. These tests are designed to be generic and interact with the tracers through an HTTP interface.
- [HTTP Servers in Docker](#http-server-implementations): For each language tracer, we build and run an HTTP server within a Docker container. These servers expose the required endpoints defined in the OpenAPI schema and handle the tracer-specific logic.
- [Test Agent](https://github.com/DataDog/dd-apm-test-agent/) in Docker: We start a test agent in a separate Docker container. This agent collects data (such as spans and traces) submitted by the HTTP servers. It serves as a centralized point for aggregating and accessing test data.
- Test Execution: The Python test cases use a [HTTP client](/utils/parametric/_library_client.py) to communicate with the servers. The servers generate data based on the interactions, which is then sent to the test agent. The tests can query the test agent to retrieve data (often traces) and perform assertions to verify correct behavior.

An example of how to get a span from the test agent:
```python
span = find_only_span(test_agent.wait_for_num_traces(1))
```

This architecture allows us to ensure that all tracers conform to the same interface and behavior, making it easier to maintain consistency across different languages and implementations.

#### Http Server Implementations

The http server implementations for each tracer can be found at the following locations:
*Note:* For some languages there is both an Otel and a Datadog server. This is simply to separate the available Otel endpoints from the available Datadog endpoints that can be hit by the client. If a language only has a single server, then both endpoints for Otel and Datadog exist there.

* [Python](/utils/build/docker/python/parametric/apm_test_client/server.py)
* [Ruby](/utils/build/docker/ruby/parametric/server.rb)
* [Php](/utils/build/docker/php/parametric/server.php)
* [Node.js](/utils/build/docker/nodejs/parametric/server.js)
* [Java Datadog](/utils/build/docker/java/parametric/src/main/java/com/datadoghq/trace/opentracing/controller/OpenTracingController.java)
* [Java Otel](/utils/build/docker/java/parametric/src/main/java/com/datadoghq/trace/opentelemetry/controller/OpenTelemetryController.java)
* [.NET Datadog](/utils/build/docker/dotnet/parametric/Endpoints/ApmTestApi.cs)
* [.NET Otel](/utils/build/docker/dotnet/parametric/Endpoints/ApmTestApiOtel.cs)
* [Go Datadog](/utils/build/docker/golang/parametric/main.go)
* [Go Otel](/utils/build/docker/golang/parametric/otel.go)


![image](https://github.com/user-attachments/assets/fc144fc1-95aa-4d50-97c5-cda8fdbcefef)

![image](https://github.com/user-attachments/assets/bb577aa2-b373-4468-b383-8394507309cc)

## Parametric lifecycle

Parametric scenario is a scenario that only targets libraries. It spawns, for each test, docker network, a container with the tested library behind a custom HTTP interface\*, and a container with a test agent. Those three items are removed at the end of the test.

To keep this scenario reasonably fast, it also use `xdist` plugin, that split the test session in as many core as it exists. Here is an example with two cores:

![Output on success](../../utils/assets/parametric_infra.png?raw=true)

Note: [previously a gRPC interface](https://github.com/DataDog/system-tests/issues/1930)

## Docker fixtures

A `DockerFixturesScenario` is a scenario category where each test will use a dedicated Test Agent and Test Library container.

The name comes from pytest fixture, which is the mechanism that allows a test method to get information about test context:

```python
@scenarios.parametric
def test_stuff(test_library):
    assert test_library.is_running()  # test_library is an API against a tested container
```

[1]: https://github.com/DataDog/dd-trace-cpp
[2]: https://docs.pytest.org/en/6.2.x/usage.html#specifying-tests-selecting-tests
[3]: https://github.com/roydahan/xunit-viewer
[4]: ../../utils/build/docker/cpp/parametric/CMakeLists.txt

# Writing tests with `utils.components`

Tests reach system-tests through two places only:

- the `utils` root, kept minimal: decorators (`bug`, `missing_feature`, `irrelevant`, `flaky`, `rfc`...),
  `features`, `scenarios`, `context`, `logger`, `ValidationError`, and the pytest facade
  (`from utils import pytest`);
- `utils.components.<component>`: one package per component a scenario starts, with everything a test needs
  around that component: actions, records, and the helpers, constants and types that go with them.

Anything else under `utils/` is internal. `lint-imports` (run by `./format.sh`) fails on a test that imports it.

## Components

A component is something the scenario starts. Pick the ones your scenario starts:

| Component | Module | Scenarios |
|-----------|--------|-----------|
| weblog | `utils.components.weblog` | end-to-end: the app that embeds the tested library |
| agent | `utils.components.agent` | end-to-end |
| proxy | `utils.components.proxy` | end-to-end: sits between the library and the agent, answers in the agent's place |
| mocked backend | `utils.components.mocked_backend` | end-to-end (receives what the agent sends to Datadog), some parametric tests (`mocked_backend` fixture) |
| parametric app | `utils.components.parametric_app` | PARAMETRIC: the app that drives the tested library (`test_library` fixture) |
| test agent | `utils.components.test_agent` | PARAMETRIC (`test_agent` fixture), SSI scenarios |
| postgresql | `utils.components.postgresql` | scenarios with a PostgreSQL database |
| buddies | `utils.components.buddies` | crossed integrations: weblogs in other languages |

## `live`, `record` and `info`

Each component has up to three parts, each in its own module:

- **`live`** needs the component running: HTTP requests, remote config, mocked responses, test agent queries,
  waiting for data. Example: `weblog.live.get("/")`.
- **`record`** reads what the component captured: what the weblog's library sent to the agent, what the agent
  sent to the backend, logs. It works after the component stopped, and in replay mode. Example:
  `weblog.record.traces.get_root_span(r)`.
- **`info`** holds facts fixed for the whole run: versions, library name, credentials. Usable everywhere,
  decorators included. Example: `@bug(weblog.info.library < "java@1.2.0", reason="APMRP-123")`.

The weblog's record is grouped by product: `weblog.record.traces`, `.appsec`, `.telemetry`, `.remote_config`,
`.profiling`, `.open_telemetry`, and `.logs` (its stdout and tracer log files).

### Shared helpers

A helper, constant, enum or type that several components use is found in each component module that does the
action or holds the record it works with. It is the same object everywhere (one implementation, re-exported), so
pick the module of the component you are working with. For instance `SamplingPriority` is in
`weblog.record.traces`, `agent.record`, and `test_agent.live` and its `traces` group: the places where spans are
read. Look in the
module you already use before writing a helper yourself.

Import style is up to you:

```python
from utils.components import weblog              # weblog.live.get(...), weblog.record.traces.get_spans(...)
from utils.components.weblog.record.appsec import assert_waf_attack
```

### Which part in which method

End-to-end tests run in two phases. All `setup_*` methods run while the scenario is up, then every
component stops, then the `test_*` methods run. With `--replay`, setups don't run at all and the records are
loaded from the logs folder.

- `setup_*` methods use `live`. They may read `record`, which then holds what was captured so far.
- `test_*` methods use `record` and `info` only. A `live` call there is a bug: the component is stopped.
- Parametric tests run while their containers are up: the fixtures give live handles, use them anywhere.

Logs (`weblog.record.logs.stdout`, `agent.record.stdout`...) are complete only once the component stopped:
read them in test methods.

## Results

Live actions return results: `HttpResponse` and `GrpcResponse` (exported by `utils.components.weblog`),
`RemoteConfigStateResults` (exported by `utils.components.proxy` and `utils.components.mocked_backend`).

- Keep them on `self` in `setup_x` to use them in `test_x`. They are saved with the test and restored in
  replay mode.
- Pass them to records as selectors: a record then returns only the data linked to that request.

```python
self.r = weblog.live.get("/users", params={"user": "1"})   # setup
weblog.record.traces.get_spans(self.r)                      # test: what the weblog's library sent
agent.record.get_spans(self.r)                              # test: what the agent sent
```

## Examples

### Spans sent by the library

```python
from utils import features, scenarios
from utils.components import weblog


@scenarios.default
@features.some_feature
class Test_Feature:
    def setup_main(self):
        self.r = weblog.live.get("/")

    def test_main(self):
        assert self.r.status_code == 200
        span = weblog.record.traces.get_root_span(self.r)
        assert span["meta"]["http.method"] == "GET"
```

To check one span among several, `weblog.record.traces.validate_one_span(self.r, validator=...)` calls the
validator on each span of the request: it passes as soon as one returns `True`, fails if a validator raises
or if none returns `True`.

### AppSec

```python
from utils.components import weblog


class Test_Body:
    def setup_xss_in_body(self):
        self.r = weblog.live.post("/waf", data={"value": "<script>alert(1)</script>"})

    def test_xss_in_body(self):
        weblog.record.appsec.assert_waf_attack(self.r, address="server.request.body")

        def has_triggers(span, appsec_data):
            return len(appsec_data["triggers"]) > 0

        weblog.record.appsec.validate_one_appsec(self.r, has_triggers)
```

Rule ids of the default WAF rules are in `weblog.record.appsec.rules`, grouped by category.

### Remote config

The proxy serves remote config to the library in the agent's place (`proxy.live`). In scenarios where the
agent gets it from the backend instead, use `mocked_backend.live` the same way. What the library reported back
(apply states, capabilities) is in `weblog.record.remote_config`.

```python
from utils import scenarios
from utils.components import proxy, weblog

BLOCKED_IP = "1.2.3.4"


@scenarios.appsec_blocking_full_denylist
class Test_RC:
    def setup_blocked_ip(self):
        config = {"rules_data": [{"id": "blocked_ips", "type": "ip_with_expiration", "data": [{"value": BLOCKED_IP}]}]}
        proxy.live.rc_state.set_config("datadog/2/ASM_DATA/blocked_ips/config", config).apply()
        self.r = weblog.live.get("/", headers={"X-Forwarded-For": BLOCKED_IP})

    def test_blocked_ip(self):
        assert self.r.status_code == 403
```

`apply()` sends the state, waits for the library to acknowledge it and returns a `RemoteConfigStateResults`.
`set_config`, `del_config` and `reset` return the state, so calls chain:
`proxy.live.rc_state.reset().set_config(path, config).apply()`. See [remote-config.md](./remote-config.md).

### What the agent sent to the backend

```python
from utils.components import agent, weblog


class Test_Agent:
    def setup_main(self):
        self.r = weblog.live.get("/")

    def test_main(self):
        agent.record.assert_trace_exists(self.r)
```

Agent spans and traces (`DataDogAgentSpan`, `DataDogAgentTrace`) wrap the payload formats the agent uses: use
their methods rather than raw keys.

### Mocked responses

```python
from utils.components.proxy import live as proxy
from utils.components.proxy.live import StaticJsonMockedTracerResponse

proxy.send_mocked_responses([StaticJsonMockedTracerResponse(path="/info", mocked_json={...})])   # in a setup
```

### Parametric tests

Fixtures give the live handles: `test_library` (`ParametricApp`), `test_agent` (`TestAgent`), and
`library_env` to configure the library.

```python
from utils import features, pytest, scenarios
from utils.components.parametric_app.live import ParametricApp
from utils.components.test_agent.live import TestAgent


@scenarios.parametric
@features.some_feature
class Test_Span:
    @pytest.mark.parametrize("library_env", [{"DD_SERVICE": "svc"}])
    def test_service(self, test_agent: TestAgent, test_library: ParametricApp):
        with test_library, test_library.dd_start_span(name="op") as span:   # leaving `test_library` flushes
            span.set_meta("key", "value")

        span = test_agent.traces.find_only_span(test_agent.traces.wait_for_num(1))
        assert span["service"] == "svc"
```

### The test agent

`TestAgent` is grouped by product. Each group holds that product's reads, actions and waits, and the helpers on its
data (the same functions as in `utils.components.test_agent.live`):

| Group | Content |
|-------|---------|
| `test_agent.traces` | `get`, `wait_for_num`, `wait_for_num_spans`, `set_delay`, `uses_v1_payloads`, `find_trace`, `find_span`... |
| `test_agent.remote_config` | `set`, `add`, `requests`, waits on apply states and capabilities, payload helpers |
| `test_agent.telemetry` | events, configurations by origin, metrics, runtime id, and their waits |
| `test_agent.stats` | v0.6 stats requests and their wait |
| `test_agent.otlp` | OTLP requests and metrics |
| `test_agent.llmobs`, `.logs`, `.flares` | requests and their waits |

In SSI scenarios, where a test agent replaces the agent for the whole run, `test_agent.record` reads what it
received (collected once the scenario ran).

At the top level: `clear()`, `info()`, `requests()` (raw requests of every product), `vcr_context()`, and the
instance's `host`, ports, `container_name` and `network`. Group methods don't clear anything: when a later wait must
only see new data, call `test_agent.clear()` after the previous wait. `clear()` keeps the remote config the agent
serves.

### Component facts

```python
from utils.components import postgresql

assert span_meta["db.user"] == postgresql.info.db_user
```

## If you know the previous API

| Before | Now |
|--------|-----|
| `weblog.get(...)`, `weblog.post(...)`, `weblog.request(...)` | `weblog.live.get(...)`... |
| `interfaces.library.get_spans(...)`, `get_root_span`, `validate_one_span`... | `weblog.record.traces.*` |
| `interfaces.library.assert_waf_attack(...)`, `assert_no_appsec_event`... | `weblog.record.appsec.*` |
| `interfaces.library.get_telemetry_data()`... | `weblog.record.telemetry.*` |
| `interfaces.library.assert_rc_apply_state(...)`, `validate_one_remote_configuration`... | `weblog.record.remote_config.*` |
| `interfaces.library.wait_for(...)` | `weblog.live.wait_for(...)` |
| `interfaces.library_stdout` | `weblog.record.logs.stdout` |
| `interfaces.mocked_backend.get_spans(...)`, `get_metrics`... | `agent.record.*` |
| `interfaces.mocked_backend.get_data(...)` | `mocked_backend.record.get_data(...)` |
| `remote_config.tracer_rc_state` | `proxy.live.rc_state` |
| `remote_config.backend_rc_state` | `mocked_backend.live.rc_state` |
| `send_mocked_tracer_responses(...)` | `proxy.live.send_mocked_responses(...)` |
| `TestAgentAPI` and its flat methods (`wait_for_num_traces(..., clear=True)`...), `find_trace`... | `TestAgent` in `utils.components.test_agent.live`, grouped by product (`test_agent.traces.wait_for_num(...)` then `test_agent.clear()`; `test_agent.traces.find_trace`) |
| `ParametricTestClientApi`, `LogLevel` | `utils.components.parametric_app.live` (`ParametricApp`) |
| `context.library` | `weblog.info.library` or `parametric_app.info.library` (`context.library` still works) |
| shared constants, enums and helpers (`utils.dd_constants`, `remote_config` payload helpers...) | each component module that uses them (see [Shared helpers](#shared-helpers)) |

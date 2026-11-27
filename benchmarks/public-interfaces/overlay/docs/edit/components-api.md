# Writing tests with `utils.components`

Tests reach system-tests through two places only:

- the `utils` root: decorators (`bug`, `missing_feature`, `irrelevant`, `flaky`, `rfc`...), `features`,
  `scenarios`, `context`, `logger`, `ValidationError`, constants and enums shared by several components
  (`Capabilities`, `RemoteConfigApplyState`, `SamplingPriority`, `SAMPLING_PRIORITY_KEY`...), and the pytest
  facade (`from utils import pytest`);
- `utils.components.<component>`: one package per component a scenario starts.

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

Import style is up to you:

```python
from utils.components import weblog              # weblog.live.get(...), weblog.record.traces.get_spans(...)
from utils.components.weblog.record.appsec import assert_waf_attack
```

### Which part in which method

End-to-end tests run in two phases. All `setup_*` methods run while the scenario is up, then every
component stops, then the `test_*` methods run. With `--replay`, setups don't run at all and the records are
loaded from the logs folder.

- `setup_*` methods use `live`. They may read `record`, which then holds what was captured so far (for
  instance to poll until some data arrived before acting again).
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
self.r = weblog.live.get("/waf/", headers={"User-Agent": "Arachni/v1"})   # setup
weblog.record.appsec.assert_waf_attack(self.r)                            # test: the weblog's library
agent.record.get_spans(self.r)                                            # test: what the agent sent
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


class Test_Waf:
    def setup_attack(self):
        self.r = weblog.live.get("/waf/", headers={"User-Agent": "Arachni/v1"})

    def setup_no_attack(self):
        self.r_ok = weblog.live.get("/waf/")

    def test_attack(self):
        weblog.record.appsec.assert_waf_attack(self.r, rule=weblog.record.appsec.rules.security_scanner.ua0_600_12x)

    def test_no_attack(self):
        weblog.record.appsec.assert_no_appsec_event(self.r_ok)
```

### Remote config

The proxy serves remote config to the library in the agent's place (`proxy.live`). In scenarios where the
agent gets it from the backend instead, use `mocked_backend.live` the same way. What the library reported back
(apply states, capabilities) is in `weblog.record.remote_config`.

```python
from utils import RemoteConfigApplyState
from utils.components import proxy, weblog

BLOCKED_IP = "1.2.3.4"


class Test_RC:
    def setup_main(self):
        config = {"rules_data": [{"id": "blocked_ips", "type": "ip_with_expiration", "data": [{"value": BLOCKED_IP}]}]}
        proxy.live.rc_state.set_config("datadog/2/ASM_DATA/blocked_ips/config", config)
        self.config_state = proxy.live.rc_state.apply()   # waits for the library to acknowledge it
        self.r = weblog.live.get("/waf/", headers={"X-Forwarded-For": BLOCKED_IP})

    def test_main(self):
        assert self.config_state.state == RemoteConfigApplyState.ACKNOWLEDGED
        assert self.r.status_code == 403
```

`proxy.live.rc_state.reset()` removes every config; `set_config`, `del_config` and `reset` return the state, so
calls chain: `proxy.live.rc_state.reset().set_config(path, config).apply()`.

### What the agent sent to the backend

```python
from utils.components import agent, weblog


class Test_Agent:
    def setup_main(self):
        self.r = weblog.live.get("/")

    def test_main(self):
        for _, span in agent.record.get_spans(self.r):
            assert span.get_span_service() == "weblog"
```

Agent spans are wrappers over the agent's payload formats: read them with `get_span_name()`, `meta`,
`metrics`, `get("parentID")`...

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
from utils.components.test_agent.live import TestAgent, find_only_span


@scenarios.parametric
@features.some_feature
class Test_Span:
    @pytest.mark.parametrize("library_env", [{"DD_SERVICE": "svc"}])
    def test_service(self, test_agent: TestAgent, test_library: ParametricApp):
        with test_library, test_library.dd_start_span(name="op") as span:   # leaving `test_library` flushes
            span.set_meta("key", "value")

        span = find_only_span(test_agent.wait_for_num_traces(1))
        assert span["service"] == "svc"
```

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
| `interfaces.mocked_backend.get_spans(...)`, `get_stats`, `get_metrics`... | `agent.record.*` |
| `interfaces.mocked_backend.get_data(...)` | `mocked_backend.record.get_data(...)` |
| `remote_config.tracer_rc_state` | `proxy.live.rc_state` |
| `remote_config.backend_rc_state` | `mocked_backend.live.rc_state` |
| `send_mocked_tracer_responses(...)` | `proxy.live.send_mocked_responses(...)` |
| `TestAgentAPI`, `find_trace`, `find_span`... | `utils.components.test_agent.live` (`TestAgent`) |
| `ParametricTestClientApi`, `LogLevel` | `utils.components.parametric_app.live` (`ParametricApp`) |
| `context.library` | `weblog.info.library` or `parametric_app.info.library` (`context.library` still works) |
| shared constants and enums of `utils.dd_constants` | `utils` root |

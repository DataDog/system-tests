# RFC status

* Initiated : November 2026
* Validated : -
* Implemented : -

### Context

Tests have no boundary with the internals of `utils/`:

- Outside `tests/test_the_test/`, about 400 import lines in 209 test files reach into `utils.<submodule>`, private ones included (`utils._weblog`, `utils._context.containers`...).
- `context` is both the state scenarios write and the object tests read, internals included (`context._scenarios`, `context.containers`).

Import-linter contracts have started to fence the test side: tests only import `utils` through its root (`utils-public-interface`, #8675, ratchet being reduced in #8676), and `utils` never imports `tests` (`utils-no-tests`, #8678). This RFC describes the test API they converge to.

### Issue

- Any refactor of `utils/` can break unrelated tests, and reviewers can't tell what tests depend on.
- Nothing says what a test author should use, so newcomers and AI agents copy the neighbouring import and internal usage spreads.
- Mocks (proxy mocked responses, mocked backend, remote config) are spread across `utils/proxy`, `utils/mocked_backend` and `utils/interfaces`, with no owner and no single way to reach them.

### Proposition

One public interface for test authors, the **test API**, with an explicit `__all__` in each module. Everything else in `utils/` is internal to tests, and import-linter blocks it. Scenario authors, component authors and build tooling get their own interfaces later (see Future work).

Tests reach `utils` through two places:

| Place | Content |
|-------|---------|
| `utils` root, kept minimal | re-exports of the metadata API (decorators such as `bug` and `missing_feature`, `features`, `scenarios`) and of runtime info (`context`), `ValidationError`, `utils.pytest`, `logger` |
| `utils.components.<component>` | the component's `live`, `record` and `info` parts, and the results of its live actions (see below) |

```
tests/ ──┬──▶ utils root ──re-exports──▶ metadata API, runtime info (context)
         └──▶ utils.components.<component> ──▶ .live, .record, .info
```

- Runtime info is the read-only facts fixed for the run: scenario-level ones in `context` (scenario, weblog variant), per-component ones in each component's `info` (versions, library name, credentials). Decorators evaluate conditions on it (`@bug(context.library < "java@1.2")`), so `info` imports neither `live` nor `record`.
- `from utils import features, scenarios, context, bug` stays valid. Besides the metadata API and runtime info, the root holds only `ValidationError`, `utils.pytest` and `logger` (used by tests and their helpers); anything else there needs a case-by-case reason.

#### Components

A component is anything the test driver starts. The **target component** is the app that embeds the library under test: the weblog in end-to-end scenarios, the parametric app in parametric ones, plus the buddies (other-language weblogs used for distributed tracing). The library is not a component of its own, since nothing starts it separately. The others are the agent, the test agent, the proxy, the mocked backend, postgres, kafka... Mocks are components like any other. End-to-end and parametric tests are not two frameworks, but scenarios that start different components.

A component has:

- a **definition** (image, configuration, lifecycle, logs), used by scenarios. It lives for a whole scenario (end-to-end) or a single test (parametric fixtures);
- an optional **test handle**, that tests reach only through `utils.components.<component>`, never through the implementation.

Components keep their own vocabulary: the weblog drives user-level behaviour over HTTP, the parametric app calls the tracer API. Today the two kinds of tests share almost no helper beyond the metadata API. Handles share a shape instead:

- an action returns a result (`r = weblog.get(...)`), and helpers reading collected data take it as their selector (`get_spans(r)`);
- helpers that collect and assert in one call (`assert_waf_attack`) are welcome. Pure checks on data stay available for helper authors and one-off checks.

#### Live and record

A test handle has up to three parts, in separate modules:

- **live** (`utils.components.<component>.live`) needs the component running: requests, remote config, mocked responses, test agent queries, waiting for data;
- **record** (`utils.components.<component>.record`) only reads what the component captured or persisted. It's complete once the component stopped, works in replay mode, and during setup holds what was captured so far;
- **info** (`utils.components.<component>.info`) holds facts fixed for the whole run: credentials, versions, the library name on the target component. It's usable everywhere, decorators included. A value assigned to a running instance, such as the host of a parametric test agent taken from a pool, is live instead (`test_agent.host`): it only means something while that instance runs. The rule applies per component: a host fixed for the scenario is info.

A query gets a live version only when its retrieval differs from the record's, such as querying a running container where the record reads a persisted file. Reading the same data partially and completely is the same record method.

Everything sits next to what uses it: mock classes and payload builders in `live`, rule ids and record-only helpers in `record`. Little is really shared between the two parts, so there is no common module for types.

| Component | Live | Record | Info |
|-----------|------|--------|------|
| weblog (target) | HTTP and gRPC requests | the responses seen by the test runner; its stdout | library name and version, weblog variant |
| agent | waits on what it receives (`wait_for`) | what the libraries sent it, captured by the proxy (`interfaces.library` and the `*_buddy` interfaces today), grouped by product; its stdout (`interfaces.agent_stdout`) | version |
| mocked backend | mocked responses, including remote config served to the agent; waits on what it receives | everything the backend received, from the agent or from an agentless library (`interfaces.mocked_backend` today) | none |
| proxy | mocked responses to the library in the agent's place, including remote config on `/v0.7/config` | none: its captures are the agent's record | none |
| parametric app (target) | tracer API calls | none | library name and version |
| test agent | parametric client grouped by product (see below), `host` | in SSI scenarios, what the library sent, collected in `post_setup` (`interfaces.test_agent` today): traces, telemetry, crash reports | none |
| postgresql | SQL statements | its stdout (`interfaces.postgres` today) | credentials, database name |
| OTel collector | none | what OTel SDKs sent it; its output to the backend is in `mocked_backend.record` | none |

A mock belongs to the component that performs it. So remote config sits on the proxy or on the mocked backend depending on how the scenario serves it, as authors already choose between `tracer_rc_state` and `backend_rc_state` today.

A network capture belongs to the record of the component that receives it, and a component's own output (stdout, log files) to its own record. The responses seen by the test runner stay with the weblog. The receiving endpoint sets the payload format, so each record has a single data model: agent API payloads in `agent.record`, intake payloads in `mocked_backend.record`, whether the agent or an agentless library sent them. Agentless and agent-based scenarios then read the same record (telemetry, FFE). Parametric tests already work this way, reading the library's output from the test agent: `agent.record.traces` in end-to-end matches the test agent client's `traces` group. So do today's newer interfaces, `interfaces.mocked_backend` (agent and agentless traffic together) and `interfaces.test_agent`. OpenTelemetry follows the rule too: as in production, where each exporter is configured with its own endpoint, an OTLP capture (`interfaces.open_telemetry` today) belongs to the receiver its exporter targets: the agent's OTLP intake, the collector or the backend. The collector sends to the mocked backend, so its output (`interfaces.otel_collector` today) is in `mocked_backend.record`.

The cost: `interfaces.library`, the most used interface, becomes `agent.record`, the one big rename. A receiver can have several senders (the weblog and the buddies into the agent, the agent and an agentless library into the backend), so reads without a request selector filter by sender. Tests of what the agent transforms compare `agent.record` with `mocked_backend.record`.

The API is organised by component, then phase, because authors know which components their scenario starts but not each component's interface. Completion goes from what they know to what they don't: `utils.components.` lists the components, then `agent.` gives `live` and `record`, then the methods. A flat module would list every method of every component. The dedicated package keeps that first list short (today's `utils` root has about 40 entries) and avoids clashes with implementation packages (`utils.proxy`). The import style (`from utils.components.agent.record import get_traces`, or `agent.record.get_traces(...)`) is up to authors. Large parts are grouped by product: the agent's record carries everything the libraries send it (traces, AppSec, telemetry, remote config, profiling: 39 methods on `interfaces.library` today), so it reads `agent.record.appsec.assert_waf_attack(...)`, `agent.record.telemetry...`. Authors know the product they test as well as the components.

**Shared helpers.** A helper, constant, enum or type used by several components keeps a single implementation, re-exported in every component module that does the action or holds the record it works with. Completion from `utils.components.<component>.<part>.` then shows everything that component needs:

- remote config payload helpers (`to_sdk_config_payload`, `resolve_sdk_configuration_support`, `Capabilities`, `RemoteConfigApplyState`) in `test_agent.live` (and its client's `remote_config` group), `proxy.live` and `mocked_backend.live`, and `Capabilities` also in `agent.record.remote_config`;
- process tags validators (`validate_process_tags`, `validate_process_tags_svc`) in every record part that holds process tags: `agent.record.remote_config`, `.telemetry`, `.profiling` and `.debugger`, and `mocked_backend.record`;
- span constants and comparisons (`SamplingPriority`, `SAMPLING_PRIORITY_KEY`, `is_same_boolean`) in `agent.record.traces`, `mocked_backend.record` and `test_agent.live` (and its client's `traces` group).

Parts grouped by product take the helper in the product module, flat parts take it directly. The cost is that the same name appears in several modules. It is the same object, so nothing can drift, and the docs describe it once, as one function. A helper used by a single component is only there: `find_trace` works on what the test agent returns, and no end-to-end test uses it (their records hold a different data model), so it lives only with the test agent client (`test_agent.traces.find_trace`). Today's helpers stay public under their names; only their import path changes.

End-to-end tests run in two phases: `setup_*` methods run while the scenario is up, then `post_setup` stops every container, then `test_*` methods run. `--replay` skips the setup and loads the same data from the log folder. So:

- `test_*` methods use the **record** only. An action there runs after the components stopped, in a normal run as in replay, so it reaches nothing;
- `setup_*` methods use **live** and may read the **record**, which then holds what was captured so far. Polling it to decide whether to act again is legitimate (see the appendix).

Some records only exist once the component stopped: stdout is read from log files that are complete only then. Those record members raise an explicit error when called before the component stopped, rather than returning partial or missing data.

Parametric tests run while their containers are up and use live only, so there is nothing to check.

Import-linter works on modules, not methods, so it can't check this rule. Checks that the API is used as intended are future work.

What a setup method keeps for its test (`self.r = ...`) is handed from `setup_x` to `test_x` on the same test instance, not shared with other tests. `SetupProperties` persists it per test item in `setup_properties.json`, and replay restores it. Besides plain JSON values computed in setup, only three types cross today: `HttpResponse`, `GrpcResponse` and `RemoteConfigStateResults`.

**Results.** These are the only things shared by the two parts, and the only content of the component root (`utils.components.weblog` for the responses, the component applying remote config for its results):

- frozen data with no behaviour: what the live action observed, plus the key that identifies it in the records (the request id the weblog sends today). Holding one in a test method can't reach a live component;
- usable as a selector by any component's record (`agent.record.appsec.assert_waf_attack(self.r)`, `mocked_backend.record.get_spans(self.r)`);
- serialized through a common protocol (`to_json`, `from_json`, key), so a component adds a result type without changing the whitelist in `_PropertiesEncoder`.

The appendix shows the API in use on today's tests, including cases it fits less well.

#### Test agent client

Parametric tests keep their model: each test gets its own test agent from the `test_agent` fixture (integration_frameworks tests from their own fixture). End-to-end tests use module-level handles configured once per run instead. The two differ in how a test reaches its handle, not in what the handle offers; moving end-to-end to explicit handles is future work.

`TestAgent` stays the public type of the fixture. Its ~45 flat methods become product groups, each holding that product's reads, actions and waits side by side, plus the shared helpers on that data (the same objects as above). Group names drop the product prefix (`wait_for_rc_apply_state` → `remote_config.wait_for_apply_state`), so completion on `test_agent.remote_config.` shows the wait next to the reads it replaces.

| Group | Content |
|-------|---------|
| top level | the agent itself: `clear()` drops what the agent recorded for every product (the remote config it serves stays), `info`, `vcr_context`, `requests` (raw requests of every product); the instance facts tests pass to the library (`host`, ports, `container_name`, `network`), live since they belong to a running instance |
| `traces` | `get`, `wait_for_num`, `wait_for_num_spans`, `set_delay`, `uses_v1_payloads`, `find_trace`, `find_span`... |
| `remote_config` | `set`, `add`, `requests`, `wait_for_apply_state`, `wait_for_capabilities`, `assert_capabilities`, `to_sdk_config_payload`... |
| `telemetry` | events, configurations by origin, metrics, runtime id, and their waits |
| `stats` | v0.6 stats requests and their wait |
| `otlp` | OTLP requests and metrics (today's `metrics()`, which reads the OTLP port) |
| `llmobs`, `logs`, `flares` | requests, evaluations and their waits |

```python
# today
traces = test_agent.wait_for_num_traces(num=1, clear=True)
test_agent.set_remote_config(path=path, payload=rc_config)
test_agent.wait_for_rc_apply_state("APM_TRACING", state=RemoteConfigApplyState.ACKNOWLEDGED, config_id=config_id)

# proposed
traces = test_agent.traces.wait_for_num(num=1)
test_agent.clear()
test_agent.remote_config.set(path=path, payload=rc_config)
test_agent.remote_config.wait_for_apply_state("APM_TRACING", state=RemoteConfigApplyState.ACKNOWLEDGED, config_id=config_id)
```

- Group methods take no `clear=` parameter, since the agent has no per-product clear: tests call `test_agent.clear()` after the wait, as today's helpers do right after it returns.
- `traces()`, `telemetry()` and `logs()` are methods today (21 calls to `test_agent.traces(...)`). The groups taking these names stay callable as deprecated aliases during the migration, then the call form is removed under a ratchet.
- `TestAgent` is today's `TestAgentAPI` under its public name, so the ~75 helper functions taking one keep working.

Only what tests use is public. The rest becomes internal:

- `TestAgentFactory`, `get_test_agent_api` and the pool: fixtures build the client, tests only receive it;
- `rebind_request`, `reset_remote_config`: the pool calls them when it reuses an agent for the next test;
- `snapshot_context`: the fixture applies it from the `snapshot` marker, no test calls it;
- `log_path`, `_write_log`: the per-test log, which only the parametric conftest reads, through the component definition;
- `_session`, `_url`, `_otlp_url`, `get_remote_config`, `_build_config_path_response`, `_decode_llmobs_body`, `_get_telemetry_event`: HTTP and payload plumbing behind the public methods;
- `count_telemetry_events`: no caller.

#### `context`

`context` becomes the scenario-level part of runtime info (scenario, weblog variant), re-exported by the root under its current name. Per-component facts move to the components' `info`, and `context` keeps aliases to them for existing tests (`context.library` reads the target component's info). Reads stay as they are, and tests can't write. Attributes exposing internals (`context._scenarios`, `context.containers`, `context.get_container_by_dd_integration_name`) are replaced by component `info` (configuration, see the appendix) or component handles. Read-only is enforced by types (properties, frozen dataclasses), not at runtime.

**Pro:** one reviewable list for test authors; internals and components can be refactored freely; enforced in CI by `./format.sh`.

**Cost:** a mostly mechanical migration of about 400 test import lines and ~720 test agent call sites, over several PRs; every new public helper needs a re-export, in each component module that uses it.

## Implementation

### Interface modules

An interface module contains only imports, re-exports and `__all__`. Names used only in annotations are re-exported under `if TYPE_CHECKING:`, as #8676 does in `utils/__init__.py`.

Working names (open, see below): `utils` (root re-exports), `utils.components.<component>.live`, `.record` and `.info`.

### Enforcement with import-linter

Each boundary is a `protected` or `forbidden` contract with `unmatched_ignore_imports_alerting = error`. Existing violations are `ignore_imports` with a `TODO`, and the list only shrinks.

| Boundary | Contract | Status |
|----------|----------|--------|
| tests → `utils` root, `utils.pytest` and `utils.components.*` only | `utils-public-interface` (protected) | merged for the root (#8675), ratchet being reduced (#8676) |
| `utils` never imports `tests` | `utils-no-tests` (forbidden) | merged (#8678) |
| `info` never imports `live` or `record` | forbidden | to do |

The ratchet is the migration's progress measure: each step below removes `ignore_imports` lines, and none are added.

### Migration plan

Every step ships on its own and leaves CI green.

1. **Boundaries only.** Add the contracts above with today's violations as ratchets. No code moves.
2. **Component modules.** Create the component modules and split today's handles between them (weblog requests to `weblog.live`; mocked responses to `proxy.live` and `mocked_backend.live`, remote config to whichever of the two serves it (`tracer_rc_state` and `backend_rc_state` today); `wait_for` to `agent.live` and `mocked_backend.live`; `interfaces.*` queries to the record of the receiving component, `interfaces.library` to `agent.record`). Re-export shared helpers, constants and types in each component module that uses them, and move per-component facts to `info`, keeping aliases on `context`. Rewrite test imports with a codemod, area by area, each move removing ratchet lines. `from utils import weblog, interfaces` stays valid for existing tests only, with a ratchet.
3. **Group the test agent client**: a codemod rewrites the ~720 call sites in `tests/` to the grouped form, area by area, and turns the 58 `clear=True` calls into the wait followed by `test_agent.clear()`. The flat methods stay as aliases, with a ratchet.
4. **Drop the root re-exports of handles** once their ratchet is empty.
5. **Document** the test API for test authors (`docs/edit/`) and point the AI rules (`docs/ai/`) at it.

The collector's captures land in `mocked_backend.record` only once it sends there. Today its outbound traffic goes through `HTTP(S)_PROXY` to proxy port 8128, which answers 200 itself (`utils/proxy/core.py`). It has to move to the mocked backend, as #8350 did for the agent; that move is tracked separately, outside this RFC.

## Future work

Out of this RFC's scope, each to be designed on its own:

- **Other interfaces.** A scenario API for scenario definitions (base classes, component definitions, constants, ports; its contract is in review in #8681), a component API (lifecycle and test handle; components never import the test or scenario APIs), and a build API (`utils.build_api`, one CLI for `build.sh`, CI and external tools). The Docker SDK is already fenced into a runtime layer (#8679).
- **Metadata API and runtime info as modules.** The metadata API in its own module, depending only on runtime info, maybe with declarative conditions shared with manifests (`@bug(library="java@<1.2")`). `context` split into a read-only view and an internal setter used only by the scenario core, each with its contract.
- **Imports without side effects.** Today `import utils` builds the `weblog`, `context` and `scenarios` singletons, and the Docker SSI scenarios bind a socket at import. Lazy singletons (PEP 562), resources built only when a scenario is selected, and a test importing each interface under an audit hook (PEP 578) with an allow-list that only shrinks.
- **Checks that the API is used as intended**, beyond import-linter:
  - a static phase check: an AST checker in `./format.sh` flags a live name in a `test_*` method (a prototype found 12 hits in 1,446 test methods, all resolved by this layout);
  - replay mode already runs on every system-tests PR (`utils/scripts/replay_scenarios.sh` after each end-to-end job), for every scenario but PARAMETRIC, OTEL_INTEGRATIONS and INTEGRATION_FRAMEWORKS. It is existing coverage for the record side: a test method that needs setup state that isn't restored, or data missing from the log folder, fails there. It doesn't catch every live call in a test method, which a normal run doesn't either: a weblog request returns a response without status instead of raising, and `wait_for` returns `True` in replay; a remote config call to the proxy does raise. Left open: whether that is enough without a runtime guard, and what covers the scenarios it skips, parametric among them;
  - contract tests of the API itself;
  - explicit handles for end-to-end tests, like parametric ones, so that the rule holds by construction: setup receives live and record, the test receives the record only, as different types. `setup_*` methods are called without arguments (`conftest.py`), so the plugin would inject handles by parameter name. It costs about 1,100 setup and 1,450 test signatures plus the helpers under `tests/`, and gives one parameter name a type that depends on the phase. `context` and decorators stay global either way.

## Open questions

- Should the weblog's record hold the requests and responses seen by the test runner, so that live actions return only a reference and tests read everything from the record (`weblog.record.response(self.r).status_code`)? Only a key would cross the boundary, at the cost of more verbose reads. Tests that only use results as selectors wouldn't change.
- Module names and layout: `utils.components`, or a root package `components/` next to `tests/`?
- Should the parametric app client (`ParametricTestClientApi`) be a public type, as `TestAgent` is, or only reachable through fixtures?
- Should `tests/test_the_test/` keep unrestricted access to internals?

## Appendix: examples

The names below are illustrative.

**Everyday case: a request, then an assertion.** Most end-to-end tests look like this. The request goes through the weblog, and the attack is read from what the agent received:

```python
# today
from utils import weblog, interfaces

    def setup_main(self):
        self.r = weblog.get("/waf/", headers={"User-Agent": "Arachni/v1"})

    def test_main(self):
        interfaces.library.assert_waf_attack(self.r, rule="ua0-600-12x")

# proposed
from utils.components import agent, weblog

    def setup_main(self):
        self.r = weblog.live.get("/waf/", headers={"User-Agent": "Arachni/v1"})

    def test_main(self):
        agent.record.appsec.assert_waf_attack(self.r, rule="ua0-600-12x")
```

**Mocked agent responses** (`tests/test_sampling_rules_agent_rate.py`). Today the test imports an internal module of the proxy. The code stays the same, only the access path changes: the proxy is the component that answers the library in the agent's place, so the mocks go through its live handle, next to their types:

```python
# today
from utils.proxy.mocked_response import SequentialJsonMockedTracerResponse, send_mocked_tracer_responses

        mocked_json = {"rate_by_service": {"service:,env:": AGENT_RATE}}
        send_mocked_tracer_responses([
            SequentialJsonMockedTracerResponse(path="/v0.4/traces", mocked_json_sequence=[mocked_json]),
            SequentialJsonMockedTracerResponse(path="/v0.5/traces", mocked_json_sequence=[mocked_json]),
            SequentialJsonMockedTracerResponse(path="/v1.0/traces", mocked_json_sequence=[mocked_json]),
        ])

# proposed
from utils.components.proxy import live as proxy
from utils.components.proxy.live import SequentialJsonMockedTracerResponse

        mocked_json = {"rate_by_service": {"service:,env:": AGENT_RATE}}
        proxy.send_mocked_responses([
            SequentialJsonMockedTracerResponse(path="/v0.4/traces", mocked_json_sequence=[mocked_json]),
            SequentialJsonMockedTracerResponse(path="/v0.5/traces", mocked_json_sequence=[mocked_json]),
            SequentialJsonMockedTracerResponse(path="/v1.0/traces", mocked_json_sequence=[mocked_json]),
        ])
```

**Driving a side container** (`tests/otel_postgres_metrics_e2e/test_postgres_metrics.py`). Today the test casts the scenario to reach the container object, then shells into it:

```python
# today
        scenario: OtelCollectorScenario = context.scenario  # type: ignore[assignment]
        container = scenario.postgres_container
        container.exec_run('psql -U system_tests_user -d system_tests_dbname -c "SELECT 1;"')

# proposed: postgresql gets a live handle
from utils.components import postgresql

        postgresql.live.execute("SELECT 1;")
```

**Interleaved actions and checks in parametric tests** (`tests/parametric/test_dynamic_configuration.py`). These tests act, observe, then act again depending on what they saw. Everything is live and fixtures return the live handles, so the flow doesn't change. The imports stop reaching into `utils.docker_fixtures`, `utils.dd_constants` and the parametric `conftest`, and the test agent calls take the grouped form:

```python
# today
from utils.docker_fixtures import TestAgentAPI
from utils.docker_fixtures.spec.trace import find_trace
from utils.dd_constants import RemoteConfigApplyState
from .conftest import APMLibrary

    def test_rc_overrides_env(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        with test_library.dd_start_span(name="env_name") as span:
            pass
        test_library.dd_flush()
        trace = find_trace(test_agent.wait_for_num_traces(num=1, clear=True), span.trace_id)
        assert_sampling_rate(trace, ENV_SAMPLING_RULE_RATE)

        test_agent.set_remote_config(path=f"datadog/2/APM_TRACING/{config_id}/config", payload=rc_config)
        test_agent.wait_for_rc_apply_state("APM_TRACING", state=RemoteConfigApplyState.ACKNOWLEDGED)

        with test_library.dd_start_span(name="env_name") as span:
            pass
        ...
        assert_sampling_rate(trace, RC_SAMPLING_RULE_RATE)

# proposed
from utils.components.parametric_app.live import ParametricApp
from utils.components.test_agent.live import RemoteConfigApplyState, TestAgent

    def test_rc_overrides_env(self, test_agent: TestAgent, test_library: ParametricApp) -> None:
        with test_library.dd_start_span(name="env_name") as span:
            pass
        test_library.dd_flush()
        traces = test_agent.traces.wait_for_num(num=1)
        test_agent.clear()
        trace = test_agent.traces.find_trace(traces, span.trace_id)
        assert_sampling_rate(trace, ENV_SAMPLING_RULE_RATE)

        test_agent.remote_config.set(path=f"datadog/2/APM_TRACING/{config_id}/config", payload=rc_config)
        test_agent.remote_config.wait_for_apply_state("APM_TRACING", state=RemoteConfigApplyState.ACKNOWLEDGED)
        ...
```

**Polling captured data during setup** (`test_sampling_rules_agent_rate.py`). The same test sends bursts of requests until a span carries the mocked rate, because the rate only reaches the tracer in the response to a flush. Its setup deliberately reads the spans captured so far to decide whether to send more traffic. Setup may read the record, so only the paths change:

```python
# today
    def setup_agent_rate_applies_to_rule_miss(self):
        def has_agent_rate(_data) -> bool:
            for _, span in interfaces.library.get_root_spans():
                ...

        for _ in range(5):
            if interfaces.library.wait_for(has_agent_rate, timeout=0):
                break
            ...  # send a burst of weblog requests, then sleep

    def test_agent_rate_applies_to_rule_miss(self):
        agent_psr_values = {... for _, span in interfaces.library.get_root_spans() ...}

# proposed
    def setup_agent_rate_applies_to_rule_miss(self):
        def has_agent_rate(_data) -> bool:
            for _, span in agent.record.traces.get_root_spans():  # captured so far
                ...

        for _ in range(5):
            if agent.live.wait_for(has_agent_rate, timeout=0):
                break
            ...

    def test_agent_rate_applies_to_rule_miss(self):
        agent_psr_values = {... for _, span in agent.record.traces.get_root_spans() ...}
```

`tests/test_config_consistency.py` does the same with runtime metrics.

**Component configuration** (`tests/integrations/test_db_integrations_sql.py`). The test methods compare span tags to the credentials of the database container. Today they look the container up by name, which gives them the container object, able to act on the running database:

```python
# today
class Test_Postgres(_BaseDbIntegrationsTestClass):
    db_service = "postgresql"

    def test_db_user(self):
        db_container = context.get_container_by_dd_integration_name(self.db_service)
        for _, span_meta in self.get_spans_meta():
            assert span_meta["db.user"].casefold() == db_container.db_user.casefold()
```

The database user is fixed for the run, so it's info, usable in both phases and in replay. The class holds the component rather than a string, which a static phase check could resolve (see Future work; `getattr(components, name)` also works, since `info` is neutral):

```python
# proposed
from utils import components

class Test_Postgres(_BaseDbIntegrationsTestClass):
    db = components.postgresql

    def test_db_user(self):
        for _, span_meta in self.get_spans_meta():
            assert span_meta["db.user"].casefold() == self.db.info.db_user.casefold()
```

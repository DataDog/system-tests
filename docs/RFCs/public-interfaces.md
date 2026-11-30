# RFC status

* Initiated : November 2026
* Validated : -
* Implemented : -

### Context

system-tests has no boundary between its internals (`utils/`) and the code that uses them:

- **Tests**: outside `tests/test_the_test/`, about 400 import lines in 209 files reach into `utils.<submodule>`, private ones included (`utils._weblog`, `utils._context.containers`...).
- **Scenario definitions** import containers, the Docker layer, constants, ports and the logger from wherever they live.
- **Build tooling** (`build.sh`, `utils/scripts`, `utils/ci`, external tools) picks internals such as `utils.const.COMPONENT_GROUPS` or `utils._context.containers.dockerfile_image_list`.
- **`context`** is both the state scenarios write and the object tests read, internals included (`context._scenarios`, `context.containers`).

Import-linter contracts have started to fence some boundaries (`utils-public-interface`, `utils-no-tests`, `docker-sdk-runtime-layer`, `container-layer-orchestration`), each with a ratchet. This RFC describes the target they converge to.

### Issue

- Any refactor of `utils/` can break unrelated tests or scenarios, and reviewers can't tell what users depend on.
- Nothing says what a test author, a scenario author or a build script should use, so newcomers and AI agents copy the neighbouring import and internal usage spreads.
- Mocks (proxy mocked responses, mocked backend, remote config) are spread across `utils/proxy`, `utils/mocked_backend` and `utils/interfaces`, with no owner and no single way to reach them.

### Proposition

Six public interfaces, each with an audience and an explicit `__all__`. Everything else in `utils/` is internal, and import-linter blocks it.

| Interface | Audience | Content |
|-----------|----------|---------|
| **Test API** | test authors | `utils.components.<component>.live`, `.record` and `.info` (see below). At the `utils` root, kept minimal: re-exports of the metadata API and runtime info, `ValidationError`, `utils.pytest`, `logger` |
| **Metadata API** | test authors, tooling | decorators (`bug`, `missing_feature`...), `features`, read-only scenario registry |
| **Runtime info** | test and metadata APIs | read-only facts fixed for the run: scenario-level ones in `context` (scenario, weblog variant), per-component ones in each component's `info` (versions, library name, credentials) |
| **Scenario API** | scenario authors | scenario base classes, component definitions, constants, ports |
| **Component API** | component authors | lifecycle and optional test handle |
| **Build API** | `build.sh`, CI, external tools | listing components, weblogs and scenarios, base images, building images |

#### Layering

```
tests/ ──┬──▶ utils root ──re-exports──▶ Metadata API ──▶ Runtime info ◀── written by ──┐
         │        └──────re-exports─────────────────────────▲                           │
         ├──▶ utils.components.<component>.live ───┐                                    │
         └──▶ utils.components.<component>.record ─┤                         scenario core (internal)
                                                   ▼                                    │
                                         component test handles                         │
                                                   ▲                                    │
scenario definitions ──▶ Scenario API ──────▶ components ──▶ Component API ──▶ runtime layer (Docker)
                                                   ▲
build.sh, CI, tools ──▶ Build API ── builds images of
```

- The metadata API depends only on runtime info (`context` and the components' `info` parts), so decorators evaluate conditions (`@bug(context.library < "java@1.2")`) without the test API. `info` imports neither `live` nor `record`.
- The `utils` root re-exports the metadata API and runtime info: `from utils import features, scenarios, context, bug` stays valid. Besides them it holds only `ValidationError`, `utils.pytest` and `logger` (used by tests and their helpers); anything else there needs a case-by-case reason.
- Scenario definitions import only the scenario API, never the test API.
- Only the scenario core writes runtime info, through an internal module.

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
| weblog (target) | HTTP and gRPC requests, waits on what its library sends (`wait_for`) | the responses seen by the test runner; what its library sent, captured by the proxy (`interfaces.library` today); its stdout | library name and version, weblog variant |
| agent | waits on what it sends | what it forwarded to the backend, captured by the mocked backend (`interfaces.mocked_backend` today); its stdout (`interfaces.agent_stdout`) | version |
| mocked backend | mocked responses, including remote config served to the agent | captured backend payloads | none |
| proxy | mocked responses to the library in the agent's place, including remote config on `/v0.7/config` | none: its captures are the weblog's record | none |
| parametric app (target) | tracer API calls | none | library name and version |
| test agent | parametric client grouped by product (see below), `host` | in SSI scenarios, what the library sent, collected in `post_setup` (`interfaces.test_agent` today): traces, telemetry, crash reports | none |
| postgresql | SQL statements | its stdout (`interfaces.postgres` today) | credentials, database name |

A mock belongs to the component that performs it, a capture to the component whose output it is. So remote config sits on the proxy or on the mocked backend depending on how the scenario serves it, as authors already choose between `tracer_rc_state` and `backend_rc_state` today.

The API is organised by component, then phase, because authors know which components their scenario starts but not each component's interface. Completion goes from what they know to what they don't: `utils.components.` lists the components, then `agent.` gives `live` and `record`, then the methods. A flat module would list every method of every component. The dedicated package keeps that first list short (the `utils` root has about 40 entries) and avoids clashes with implementation packages (`utils.proxy`). The import style (`from utils.components.agent.record import get_traces`, or `agent.record.get_traces(...)`) is up to authors. Large parts are grouped by product: the weblog's record carries everything its library sends (traces, AppSec, telemetry, remote config, profiling: 39 methods on `interfaces.library` today), so it reads `weblog.record.appsec.assert_waf_attack(...)`, `weblog.record.telemetry...`. Authors know the product they test as well as the components.

**Shared helpers.** A helper, constant, enum or type used by several components keeps a single implementation, re-exported in every component module that does the action or holds the record it works with. Completion from `utils.components.<component>.<part>.` then shows everything that component needs:

- remote config payload helpers (`to_sdk_config_payload`, `resolve_sdk_configuration_support`, `Capabilities`, `RemoteConfigApplyState`) in `test_agent.live` (and its client's `remote_config` group), `proxy.live` and `mocked_backend.live`, and `Capabilities` also in `weblog.record.remote_config`;
- process tags validators (`validate_process_tags`, `validate_process_tags_svc`) in every record part that holds process tags: `weblog.record.remote_config`, `.telemetry`, `.profiling` and `.debugger`, `agent.record.traces`, and `mocked_backend.record`;
- span constants and comparisons (`SamplingPriority`, `SAMPLING_PRIORITY_KEY`, `is_same_boolean`) in `weblog.record.traces`, `agent.record.traces` and `test_agent.live` (and its client's `traces` group).

Parts grouped by product take the helper in the product module, flat parts take it directly. The cost is that the same name appears in several modules. It is the same object, so nothing can drift, and the docs describe it once, as one function. A helper used by a single component is only there: `find_trace` works on what the test agent returns, and no end-to-end test uses it (their records hold a different data model), so it lives only with the test agent client (`test_agent.traces.find_trace`). Today's helpers stay public under their names; only their import path changes.

End-to-end tests run in two phases: `setup_*` methods run while the scenario is up, then `post_setup` stops every container, then `test_*` methods run. `--replay` skips the setup and loads the same data from the log folder. So:

- `test_*` methods use the **record** only. An action there happens after the components stopped, and not at all in replay;
- `setup_*` methods use **live** and may read the **record**, which then holds what was captured so far. Polling it to decide whether to act again is legitimate (see the appendix).

Some records only exist once the component stopped: stdout is read from log files that are complete only then. Those record members raise an explicit error when called before the component stopped, rather than returning partial or missing data.

Parametric tests run while their containers are up and use live only, so there is nothing to check.

What a setup method keeps for its test (`self.r = ...`) is handed from `setup_x` to `test_x` on the same test instance, not shared with other tests. `SetupProperties` persists it per test item in `setup_properties.json`, and replay restores it. Besides plain JSON values computed in setup, only three types cross today: `HttpResponse`, `GrpcResponse` and `RemoteConfigStateResults`.

**Results.** These are the only things shared by the two parts, and the only content of the component root (`utils.components.weblog` for the responses, the component applying remote config for its results):

- frozen data with no behaviour: what the live action observed, plus the key that identifies it in the records (the request id the weblog sends today). Holding one in a test method can't reach a live component;
- usable as a selector by any component's record (`weblog.record.appsec.assert_waf_attack(self.r)`, `agent.record.traces.get_spans(self.r)`);
- serialized through a common protocol (`to_json`, `from_json`, key), so a component adds a result type without changing the whitelist in `_PropertiesEncoder`.

**Static check.** An AST checker run by `./format.sh`, with a ratchet. It classifies `setup_*` and `test_*` methods by name and resolves each name to its module, through the import or the attribute chain. A live name in a `test_*` method is a violation; that is the only rule. Helpers in the same file inherit the phase of their callers, and tests can't import each other (`no-cross-test-imports`). On today's tests (1,102 setup and 1,446 test methods), a name-level prototype found no weblog call in a test method. Its 12 hits were `wait_for` (live) and an enum (neutral), both resolved by this layout.

**Replay.** What the checker can't see (`getattr`, handles passed as values) fails in replay mode, where tests only have the record. Running some scenarios in replay mode in CI replaces a runtime guard (`utils/scripts/replay_scenarios.sh` exists, CI doesn't run it).

The appendix shows the API in use on today's tests, including cases it fits less well.

#### Test agent client

Parametric tests keep their model: each test gets its own test agent from the `test_agent` fixture (integration_frameworks tests from their own fixture). End-to-end tests use module-level handles configured once per run instead. The two differ in how a test reaches its handle, not in what the handle offers; whether end-to-end should move to explicit handles is an open question.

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

`context` becomes the scenario-level part of runtime info (scenario, weblog variant), re-exported by the root under its current name. Per-component facts move to the components' `info`, and `context` keeps aliases to them for existing tests (`context.library` reads the target component's info). Reads stay as they are. Writes go through an internal setter used only by the scenario core. Attributes exposing internals (`context._scenarios`, `context.containers`, `context.get_container_by_dd_integration_name`) are replaced by component `info` (configuration, see the appendix) or component handles. Read-only is enforced by types (properties, frozen dataclasses), not at runtime.

#### Build API

The build moves from shell to Python. `utils.build_api` has a single CLI (`python -m utils.build_api <command>`) that shell scripts and external tools call. It builds component images, so its consumers are components and CI, not scenarios. It must be importable without the test runtime.

#### Imports have no side effects

Importing a public interface, or anything behind it, only makes symbols available: no sockets, files, threads, processes, environment changes, logging setup, port allocation or runtime objects. Effects happen in explicit calls: scenario setup, fixtures, CLI commands.

Today `import utils` builds the `weblog`, `context` and `scenarios` singletons, and through `scenarios` every scenario and container object. The Docker SSI scenarios bind a socket at import (`_get_free_port()` in `docker_ssi.py`), and `utils/const/__main__.py` avoids importing `utils` altogether.

Singletons become lazy (PEP 562 module `__getattr__`, or accessors), and scenarios build their resources only when selected. A test imports each interface in a fresh interpreter under an audit hook (PEP 578) and fails on sockets, subprocesses, file writes, environment changes, new threads or logging handlers. Third-party effects and today's violations are allow-listed, and the list only shrinks.

**Pro:** one reviewable list per audience; internals, components and the container backend can be refactored freely; enforced in CI by `./format.sh`.

**Cost:** a mostly mechanical migration of about 400 test import lines and the scenario definitions, over several PRs; every new public helper needs a re-export, in each component module that uses it.

## Implementation

### Interface modules

An interface module contains only imports, re-exports and `__all__`. Names used only in annotations are re-exported under `if TYPE_CHECKING:`, as #8676 does in `utils/__init__.py`.

Working names (open, see below): `utils.components.<component>.live`, `.record` and `.info`, `utils` (root re-exports), `utils.metadata`, `utils.runtime_info`, `utils.scenario_api`, `utils.component_api`, `utils.build_api`.

### Enforcement with import-linter

Each boundary is a `protected` or `forbidden` contract with `unmatched_ignore_imports_alerting = error`. Existing violations are `ignore_imports` with a `TODO`, and the list only shrinks. External tools can't be enforced from this repo, so the build API is documented as their only supported surface.

| Boundary | Contract | Status |
|----------|----------|--------|
| tests → `utils` root and `utils.components.*` only | `utils-public-interface` (protected) | merged for the root (#8675), ratchet being reduced (#8676) |
| `utils` never imports `tests` | `utils-no-tests` (forbidden) | merged (#8678) |
| Docker only in the runtime layer | `docker-sdk-runtime-layer`, `container-layer-orchestration` | merged (#8679) |
| scenario definitions → scenario API only | protected | in review (#8681) |
| components → component API, never test or scenario APIs | forbidden | to do |
| metadata API → runtime info only (`context`, `utils.components.*.info`) | forbidden | to do |
| `info` never imports `live` or `record` | forbidden | to do |
| runtime info written only by the scenario core | protected (internal setter module) | to do |
| build tooling → build API only | protected | to do |

### Migration plan

Every step ships on its own and leaves CI green.

1. **Boundaries only.** Add the contracts above with today's violations as ratchets, and the import side-effect test with today's effects allow-listed. No code moves.
2. **Centralise re-exports**, each move removing ratchet lines:
   - test API: create the component modules and split today's handles between them (weblog requests to `weblog.live`; mocked responses to `proxy.live` and `mocked_backend.live`, remote config to whichever of the two serves it (`tracer_rc_state` and `backend_rc_state` today); `wait_for` to `weblog.live` and `agent.live`; `interfaces.*` queries to the record parts). Re-export shared helpers, constants and types in each component module that uses them. Rewrite test imports with a codemod, area by area. `from utils import weblog, interfaces` stays valid for existing tests only, with a ratchet. Add the static check and run some scenarios in replay mode in CI;
   - scenario API: re-export what definitions use most (`_logger`, `_context.constants`, `_context.containers`, `_context.component_version`, `interfaces`, `proxy.ports`). The infrastructure-heavy definitions (docker_ssi, k8s, VM, docker_fixtures) may get a sub-API per backend;
   - runtime info: split `context` into the read-only view and the internal setter, and move per-component facts to `info`, keeping aliases;
   - side effects: make singletons lazy and move resource allocation to scenario setup;
   - build API: create `utils.build_api` and move `build.sh`, `utils/scripts` and `utils/ci` onto it.
3. **Group the test agent client**: a codemod rewrites the ~720 call sites in `tests/` to the grouped form, area by area, and turns the 58 `clear=True` calls into the wait followed by `test_agent.clear()`. The flat methods stay as aliases, with a ratchet.
4. **Converge components** on the component API (lifecycle for a scenario or a single test, test handle with live, record and info parts), one at a time: proxy, mocked backend, agent, test agent, weblog, parametric app, side containers. Move their image builds to the build API.
5. **Drop the root re-exports of handles** once their ratchet is empty.
6. **Document** each interface for its audience (`docs/edit/`, `docs/internals/`) and point the AI rules (`docs/ai/`) at them.

## Open questions

- Which scenarios should run in replay mode in CI, and is that enough without a runtime guard?
- Should the weblog's record hold the requests and responses seen by the test runner, so that live actions return only a reference and tests read everything from the record (`weblog.record.response(self.r).status_code`)? Only a key would cross the boundary, at the cost of more verbose reads. Tests that only use results as selectors wouldn't change.
- Module names and layout: modules under `utils/`, or root packages (`scenarios/`, `components/`) next to `tests/`?
- Should the metadata API also accept declarative conditions (`@bug(library="java@<1.2")`), so that decorators and manifests share one format?
- Should the parametric app client (`ParametricTestClientApi`) be a public type, as `TestAgent` is, or only reachable through fixtures?
- In parametric tests, what the library sent is read from the test agent. Should the parametric app's live part expose it instead (backed by the test agent), mirroring `weblog.live`?
- Should `tests/test_the_test/` keep unrestricted access to internals?
- Should end-to-end tests receive their handles explicitly, like parametric ones? Today the handles are module-level objects (`weblog = _Weblog()` in `utils/_weblog.py`, `interfaces.*`), configured once per run by the scenario. `test_*` methods are pytest tests and could take fixtures; `setup_*` methods are called by the plugin without arguments (`conftest.py`), so it would inject handles by parameter name.
  - Gain: the phase rule holds by construction, since setup receives live and record and the test receives the record only, as different types (`WeblogHandle`, `WeblogRecord`). That could replace the static check and replay in CI as enforcement, and makes end-to-end and parametric tests alike.
  - Cost: about 1,100 setup and 1,450 test signatures, plus the helper modules under `tests/`; our own injection for setups; the same parameter name with a type that depends on the phase.
  - `context` and decorators stay global either way, since they are evaluated at import.

## Appendix: examples

The names below are illustrative.

**Everyday case: a request, then an assertion.** Most end-to-end tests look like this, and the change is just the import:

```python
# today
from utils import weblog, interfaces

    def setup_main(self):
        self.r = weblog.get("/waf/", headers={"User-Agent": "Arachni/v1"})

    def test_main(self):
        interfaces.library.assert_waf_attack(self.r, rule="ua0-600-12x")

# proposed
from utils.components import weblog

    def setup_main(self):
        self.r = weblog.live.get("/waf/", headers={"User-Agent": "Arachni/v1"})

    def test_main(self):
        weblog.record.appsec.assert_waf_attack(self.r, rule="ua0-600-12x")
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
            for _, span in weblog.record.traces.get_root_spans():  # captured so far
                ...

        for _ in range(5):
            if weblog.live.wait_for(has_agent_rate, timeout=0):
                break
            ...

    def test_agent_rate_applies_to_rule_miss(self):
        agent_psr_values = {... for _, span in weblog.record.traces.get_root_spans() ...}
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

The database user is fixed for the run, so it's info, usable in both phases and in replay. The class holds the component rather than a string, which the static check can resolve (`getattr(components, name)` also works, since `info` is neutral):

```python
# proposed
from utils import components

class Test_Postgres(_BaseDbIntegrationsTestClass):
    db = components.postgresql

    def test_db_user(self):
        for _, span_meta in self.get_spans_meta():
            assert span_meta["db.user"].casefold() == self.db.info.db_user.casefold()
```

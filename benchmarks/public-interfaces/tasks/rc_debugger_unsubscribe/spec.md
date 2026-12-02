# Task: deleting the remote config that enabled Dynamic Instrumentation

Write end-to-end tests, run in the **DEBUGGER_INPRODUCT_ENABLEMENT** scenario (feature
`debugger_inproduct_enablement`). In this scenario Dynamic Instrumentation (DI) is disabled locally, Remote Config
is served to the library in the agent's place, and the library polls it every 0.1 s. In its Remote Config requests
a library lists the products it subscribes to: `LIVE_DEBUGGING` only while DI is enabled, `APM_TRACING` always.

DI is enabled remotely by an `APM_TRACING` config (`"schema_version": "v1.0.0"`, `"action": "enable"`,
`service_target` `{"service": "weblog", "env": "system-tests"}`) whose settings have
`dynamic_instrumentation_enabled: true`. Libraries read those settings in one of two shapes, the legacy
`lib_config` object or the newer `sdk_config` one: send the shape the library asks for.

Behaviour to test: when the enabling config is **deleted** (the file removed, not set to `false`), the tracer stops
subscribing to `LIVE_DEBUGGING`, keeps subscribing to `APM_TRACING`, and its reported config states hold exactly
the configs that remain, all acknowledged. Two cases, one test each:

1. the enabling config was the only one;
2. an unrelated `APM_TRACING` config (`tracing_sampling_rate: 1.0`) was published with it and stays.

Each test must show, for **one and the same tracer** (same client id and runtime id), of service `weblog` and env
`system-tests`:

- before the enabling config: a request with `LIVE_DEBUGGING` absent and `APM_TRACING` present;
- after it is published: a request reporting that Remote Config state with `LIVE_DEBUGGING` present;
- after it is deleted: a request reporting that state with `LIVE_DEBUGGING` absent and `APM_TRACING` present, whose
  `client.state.config_states` lists, for `APM_TRACING`, exactly the remaining config ids (none, or the unrelated
  one), every state acknowledged.

Constraints:

- A request "reports a state" when its `client.state.targets_version` is the version of that state. Requests about
  earlier states must not count.
- Other tests of this scenario may already have published Remote Config versions: the versions published here must
  be higher than any version the library reported before.
- Some libraries only start polling Remote Config after they served traffic.
- Every wait is bounded. The weblog's own request must have succeeded (status 200).

Write the file at `tests/debugger/test_debugger_rc_unsubscribe.py`. Don't edit manifests and don't run the tests.

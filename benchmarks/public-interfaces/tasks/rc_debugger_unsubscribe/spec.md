# Task: deleting the remote config that enabled Dynamic Instrumentation

Write end-to-end tests, run in the **DEBUGGER_INPRODUCT_ENABLEMENT** scenario (feature
`debugger_inproduct_enablement`). In this scenario Dynamic Instrumentation (DI) is disabled locally, Remote Config
is served to the library in the agent's place, and the library polls it every 0.1 s. A library subscribes to the
`LIVE_DEBUGGING` product (lists it in the `products` of its Remote Config requests) only while DI is enabled, and
to `APM_TRACING` always.

DI is enabled remotely with an `APM_TRACING` config (`service_target` `{"service": "weblog", "env":
"system-tests"}`, `"action": "enable"`, `"schema_version": "v1.0.0"`) whose settings have
`dynamic_instrumentation_enabled: true`. Libraries read those settings in one of two shapes: the legacy
`lib_config` object, or the newer `sdk_config` one; send the shape the library asks for.

Test, in two cases:

1. **Remove the last config.** Delete the enabling config (delete the file, don't send `false`).
2. **Remove it while another config remains.** An unrelated `APM_TRACING` config (`tracing_sampling_rate: 1.0`) is
   published together with the enabling one, and stays after the enabling one is deleted.

Each case runs this sequence in its setup:

- send one weblog request (`GET /`: some libraries start polling only after traffic), and wait until the library
  polls Remote Config;
- start from an empty Remote Config state, and wait until the library reports that state with `LIVE_DEBUGGING`
  absent and `APM_TRACING` present: this is the baseline. Remember the client id and runtime id of that tracer;
- publish the config(s), wait until **the same tracer** reports the new state with `LIVE_DEBUGGING` present;
- delete the enabling config, wait until the same tracer reports that state with `LIVE_DEBUGGING` absent and
  `APM_TRACING` still present.

"Reports a state" means a Remote Config request whose `client.state.targets_version` is the version of that state,
from a tracer of service `weblog` and env `system-tests`. Other tests of the scenario may already have published
Remote Config versions: the versions this test publishes must be higher than any version the library reported.
Waits are bounded.

The tests then check: the request status was 200; the baseline, the subscription and the unsubscription were all
observed; in the final request, the `APM_TRACING` config ids in `client.state.config_states` are exactly the
remaining ones (none in case 1, the unrelated config in case 2), and every config state is acknowledged.

Write the file at `tests/debugger/test_debugger_rc_unsubscribe.py`. Don't edit manifests and don't run the tests.

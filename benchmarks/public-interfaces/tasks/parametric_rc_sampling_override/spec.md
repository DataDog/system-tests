# Task: remote config sampling rate over the environment

Write a parametric test, run in the **PARAMETRIC** scenario, for dynamic configuration (features
`dynamic_configuration` and `adaptive_sampling`): the sampling rate set through Remote Config overrides the one
set by the environment, and removing it restores the environment's rate.

Run it twice, with `DD_TRACE_SAMPLE_RATE` set to `0.1` and to `1.0`. In both cases, also configure the library
with `DD_SERVICE=test_service`, `DD_ENV=test_env`, `DD_REMOTE_CONFIG_POLL_INTERVAL_SECONDS=0.2`,
`DD_TELEMETRY_HEARTBEAT_INTERVAL=0.2` and `DD_TRACE_STATS_COMPUTATION_ENABLED=false`.

The test steps, each followed by one new trace (a single span, flushed, found among the received traces by its
trace id) whose sampling rate is checked:

1. no remote config: the trace's rate is the environment's rate;
2. an `APM_TRACING` config (`"action": "enable"`, targeting service `test_service` and env `test_env`) sets
   `tracing_sampling_rate` to `0.5`: the rate is `0.5`;
3. the **same** config (same config id, same path) is updated to `0.6`: the rate is `0.6`;
4. the same config is updated with `tracing_sampling_rate` set to null: the rate is the environment's rate again.

Details that matter:

- After each config change, wait until the library acknowledged **that** change (its apply state for that config
  id) before creating the trace. When a config id is reused, an acknowledgement of the previous version must not be
  taken for the new one.
- Libraries read `APM_TRACING` settings in one of two shapes: the legacy `lib_config` object, or the newer
  `sdk_config` one (keyed by environment variable names), depending on the Remote Config capabilities they
  advertise. Send the shape the library asks for.
- The sampling rate of a trace is the `_dd.rule_psr` metric of the first span of the trace payload sent to the
  agent; when absent, the rate is `1.0`.

Write the file at `tests/parametric/test_dynamic_configuration.py` (one test class, one test method). Don't edit
manifests and don't run the tests.

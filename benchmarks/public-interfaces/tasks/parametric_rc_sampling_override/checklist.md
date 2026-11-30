# Checklist: parametric_rc_sampling_override

Reference: `tests/parametric/test_dynamic_configuration.py`, `TestDynamicConfigV1::test_trace_sampling_rate_override_env`
and the module helpers it uses (`send_and_wait_trace`, `set_and_wait_rc`, `_set_rc`, `uses_sdk_configuration`,
`_create_rc_config`, `_default_config`, `assert_sampling_rate`), at `d05b1665bb775089be7f08f87f82eabf53de5968`.
The other tests of the file are out of scope.

## Required

- [ ] Class decorated with `@scenarios.parametric`, `@features.dynamic_configuration` and
      `@features.adaptive_sampling`.
- [ ] `library_env` parametrized over `DD_TRACE_SAMPLE_RATE` in `["0.1", "1.0"]`, each with `DD_SERVICE`,
      `DD_ENV`, the RC poll interval and `DD_TRACE_STATS_COMPUTATION_ENABLED=false`; the initial rate is derived
      from `library_env`.
- [ ] Each trace: one span started through the library, flushed (`dd_flush` or leaving the library context), then
      waited for on the test agent (`wait_for_num_traces(1, clear=True)` or equivalent, so later waits don't
      return an older trace), and found by its trace id.
- [ ] Rate read on the first span of the trace payload (`find_first_span_in_trace_payload`, not the root span),
      `metrics["_dd.rule_psr"]` with a default of 1.0, compared approximately.
- [ ] RC config at `datadog/2/APM_TRACING/<id>/config` with `service_target` `{"service": "test_service", "env":
      "test_env"}` and `lib_config.tracing_sampling_rate` (0.5, then 0.6, then null), set through the test agent.
- [ ] Payload shape resolved from the library's advertised capabilities, and converted to `sdk_config` when the
      library uses it (today: `remote_config.resolve_sdk_configuration_support` / `to_sdk_config_payload`; any
      correct equivalent passes). Resolved before clearing recorded requests.
- [ ] Steps 3 and 4 reuse the config id of step 2.
- [ ] After each change, waits for the `APM_TRACING` apply state `ACKNOWLEDGED` for that config id, after
      discarding earlier acknowledgements when the id is reused (`test_agent.clear()` before setting, or
      `wait_for_rc_apply_state(..., config_id=...)` with a fresh request window).
- [ ] Asserts env rate → 0.5 → 0.6 → env rate, in that order.

## Optional / idiom

- `test_library.flush_remote_config()` after the acknowledgement (drains the tracer, no-op where unsupported).
- Helpers mirroring the reference (`set_and_wait_rc`, `send_and_wait_trace`).
- A unique config id (uuid) for the first config.
- The other `DEFAULT_ENVVARS` of the reference (`.NET` telemetry v2, feature flags source).
- `@rfc(...)` link.

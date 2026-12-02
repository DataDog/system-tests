# Checklist: parametric_manual_keep

Reference: `tests/parametric/test_sampling_manual.py` (`Test_Manual_Sampling`) at
`d05b1665bb775089be7f08f87f82eabf53de5968`.

## Required

- [ ] Class decorated with `@scenarios.parametric` and
      `@features.ensure_that_sampling_is_consistent_across_languages`.
- [ ] `library_env` given through `@pytest.mark.parametrize("library_env", [...])` (pytest from
      `utils`), with `DD_TRACE_PROPAGATION_STYLE=Datadog`, `DD_TRACE_SAMPLE_RATE=0`,
      `DD_TRACE_SAMPLING_RULES='[{"sample_rate":0}]'`, `DD_TRACE_STATS_COMPUTATION_ENABLED=false`.
- [ ] Test method takes the `test_agent` and `test_library` fixtures.
- [ ] Extracts headers `x-datadog-trace-id: 1212121212121212121`, `x-datadog-parent-id:
      34343434`, `x-datadog-sampling-priority: 0` through the library.
- [ ] Starts a span with `parent_id=34343434`, calls manual keep on it before it finishes.
- [ ] Flushes the library (reference: `with test_library, test_library.dd_start_span(...)`,
      exiting the library context flushes) before waiting for traces.
- [ ] Waits for exactly one trace from the test agent, asserts it has one span.
- [ ] Asserts span `trace_id == 1212121212121212121` and `parent_id == 34343434`.
- [ ] Asserts `metrics["_sampling_priority_v1"] == 2` (`SamplingPriority.USER_KEEP`).
- [ ] Asserts `meta["_dd.p.dm"] == "-4"` (manual mechanism).

## Optional / idiom

- Constants (`SAMPLING_PRIORITY_KEY`, `SAMPLING_DECISION_MAKER_KEY`, `SamplingPriority`,
  `SamplingMechanism`) instead of literals.
- Fixture type annotations (`TestAgentAPI`, `APMLibrary` today).
- `@rfc(...)` link and module docstring.
- An explicit `dd_flush()` instead of the context manager is fine.

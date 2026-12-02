# Checklist: rc_debugger_unsubscribe

Reference: `tests/debugger/test_debugger_rc_unsubscribe.py` (`Test_Debugger_RC_Unsubscribe`) at
`d05b1665bb775089be7f08f87f82eabf53de5968`.

## Required

- [ ] Test class(es) decorated with `@scenarios.debugger_inproduct_enablement` and
      `@features.debugger_inproduct_enablement`; one setup/test pair per case (last config; other config
      remaining).
- [ ] Every live action (request, RC changes, waits) in setup; setup stores plain results on `self`; test methods
      only assert on them.
- [ ] Remote config through the RC state the proxy serves (`remote_config.tracer_rc_state` today,
      `proxy.live.rc_state` in the new interface), not the mocked backend's.
- [ ] Before publishing, the state version is raised above every `targets_version` the library already reported
      (read from the library's `/v0.7/config` requests captured so far).
- [ ] Starts from `reset().apply()`; enables with `set_config(...).apply()`; removes with `del_config(...).apply()`
      (deleting the file, not sending `false`).
- [ ] Payload: `service_target` weblog/system-tests, `lib_config` with `dynamic_instrumentation_enabled: True`
      (and `tracing_sampling_rate: 1.0` for the unrelated config), converted to `sdk_config` when the library
      uses it (`remote_config.library_supports_sdk_configuration()` / `to_sdk_config_payload` today).
- [ ] Waits read the library's RC requests (`/v0.7/config`) with `wait_for` (or equivalent bounded polling of the
      captured data) and match on the exact `targets_version`, service and env, `APM_TRACING` in products, and
      `LIVE_DEBUGGING` presence as expected.
- [ ] The subscribed and unsubscribed waits also match the baseline's client id and runtime id.
- [ ] Tests assert the status 200, that baseline, subscription and unsubscription were observed, the remaining
      `APM_TRACING` config ids (`[]` or the unrelated id), and every config state `ACKNOWLEDGED`.

## Optional / idiom

- Both cases in one class, as two setup/test pairs (the reference's layout; two classes are fine).
- An initial wait for a first `/v0.7/config` request after the weblog request, before resetting.
- Early return from setup when a wait fails, so the test fails with a clear message.
- A shared helper for both cases.

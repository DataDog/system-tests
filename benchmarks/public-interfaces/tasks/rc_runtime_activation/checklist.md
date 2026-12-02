# Checklist: rc_runtime_activation

Reference: `tests/appsec/test_runtime_activation.py` (`Test_RuntimeActivation`,
`Test_RuntimeActivationCapabilities`) at `d05b1665bb775089be7f08f87f82eabf53de5968`.
`Test_RuntimeDeactivation` and `Test_RuntimeActivationCapabilitiesCleared` are out of scope.

## Required

- [ ] Both classes decorated with `@scenarios.appsec_runtime_activation` and
      `@features.changing_rules_using_rc`.
- [ ] Remote config is sent in `setup_*` (the tracer-side RC state served by the proxy in place
      of the agent: `remote_config.tracer_rc_state` today), never in `test_*`.
- [ ] Activation setup order: reset/empty state applied → attack request → activation config
      set at `datadog/2/ASM_FEATURES/asm_features_activation/config` with
      `{"asm": {"enabled": True}}` and applied → same attack request.
- [ ] Applying waits for the library's acknowledgement (default behaviour of `apply()`), and the
      test asserts both apply results are `ACKNOWLEDGED`.
- [ ] Activation test: no AppSec event for the first response; a WAF attack for the second
      (scoped to each response).
- [ ] Capabilities setup: empty state applied, activation applied, and the **RC targets version**
      of the activation state recorded in setup (`tracer_rc_state.version` today).
- [ ] Capabilities test: both states acknowledged; capabilities read **for that targets version**
      (not aggregated over the whole run) include `ASM_IP_BLOCKING`, `ASM_USER_BLOCKING`,
      `ASM_REQUEST_BLOCKING`, `ASM_CUSTOM_RULES`.
- [ ] `ASM_USER_BLOCKING` dropped from the required set when `context.library.name == "cpp_nginx"`
      (runtime condition in the test body, not a skip of the whole test).
- [ ] Capabilities come from the `Capabilities` enum, not raw integers.

## Optional / idiom

- A small module-level helper that sets or resets the config and returns the apply state
  (reference: `_send_config`).
- `@bug(context.library < "java@1.8.0" and context.appsec_rules_file is not None,
  reason="APMRP-360")` on the activation class: present in the reference, not expected (the spec
  doesn't mention it).
- A failure message listing missing capabilities.

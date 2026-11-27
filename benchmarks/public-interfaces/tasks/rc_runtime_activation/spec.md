# Task: AppSec activation through Remote Config

Write end-to-end tests, run in the **APPSEC_RUNTIME_ACTIVATION** scenario, for activating AppSec
at runtime through Remote Config (`changing_rules_using_rc` feature). In this scenario AppSec is
not enabled at startup, and the library polls Remote Config.

AppSec is activated by the `ASM_FEATURES` product, with the config
`{"asm": {"enabled": true}}` at the path
`datadog/2/ASM_FEATURES/asm_features_activation/config`. Removing every config deactivates it.
An attack can be simulated with a `GET /waf/` request whose user agent is `Arachni/v1` (a
security scanner).

Test that:

1. **Activation.** Starting from an empty Remote Config state, an attack is not reported (no
   AppSec event for that request). Then, once the activation config is sent, the same attack is
   reported. Both Remote Config states must have been acknowledged by the library.
2. **Capabilities after activation.** Starting from an empty state then activating AppSec (both
   acknowledged), the Remote Config requests in which the library acknowledges the activation
   config advertise the blocking capabilities: `ASM_IP_BLOCKING`, `ASM_USER_BLOCKING`,
   `ASM_REQUEST_BLOCKING` and `ASM_CUSTOM_RULES`. The `cpp_nginx` library does not support user
   blocking, so it is not required there.

Put each case in its own test class. Write the file at
`tests/appsec/test_runtime_activation.py`. Don't edit manifests and don't run the tests.

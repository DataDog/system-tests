# .NET EVP rejection diagnostics

Companion coverage for [dd-trace-dotnet#10117](https://github.com/DataDog/dd-trace-dotnet/pull/10117).
The existing `/ffe/start` and `/ffe/evaluate` endpoints use the real OpenFeature provider and auto-instrumented SDK.
Each parameter starts a fresh SDK and an unpooled test agent. No canonical evaluator fixtures change.

The Agent EVP tests reject both exposure and evaluation uploads with 401, 403 or 407. Two distinct subjects,
separated by an observed upload of both signals, exercise two batches per signal. The tests require one actionable
warning per signal, subsequent debug diagnostics with logging rate limiting disabled, no EVP error telemetry, and
no replay through graceful shutdown. Logging rates 0 and 60 cover the interaction between the warning-once gates
and the SDK log limiter. Rate 60 requires the per-signal warning call-site fix identified during review of #10117.
The 400/413 cases positively require evaluation error telemetry with distinct invalid/too-large classifications on
the same capture path. Every case requires `app-closing` telemetry, so an absent receiver or forced kill cannot
satisfy a negative assertion.

`SYSTEM_TESTS_FFE_INTAKE_STATUS` substitutes the response **after** the test agent records the real SDK request.
It only applies when `SYSTEM_TESTS_FFE_INTAKE=true`; Remote Configuration, traces and telemetry retain their
normal responses. This is deliberate rejection injection. A returned 407 exercises HTTP response classification;
it does not exercise HTTPS CONNECT proxy authentication. Direct-intake routing and the broader native transport
matrix remain in the SDK-local tests.

## Run against the companion SDK build

Install Docker and Python 3.12 as described in the [parametric guide](../../../../docs/understand/scenarios/parametric.md).
Place the Linux tracer monitoring-home `.tar.gz` from the SDK PR pipeline into `binaries/` as described in
[.NET custom binaries](../../../../docs/execute/binaries.md#net-library). Use a build containing both #10117 and its per-signal warning
fix; a standalone `Datadog.Trace.dll` is not the auto-instrumentation distribution. If a custom provider package is
needed, place its `.nupkg` in `binaries/` too (the parametric Dockerfile restores local packages).

```sh
TEST_LIBRARY=dotnet ./run.sh PARAMETRIC tests/parametric/test_ffe/test_evp_rejection.py -F tests/parametric/test_ffe/test_evp_rejection.py
```

The .NET manifest intentionally declares the unreleased dependency instead of guessing a release version.
`-F` exercises that dependency locally. When the SDK containing both fixes releases, replace the declaration with
its verified minimum version to activate continuous coverage. Other SDKs are explicitly irrelevant because this
suite checks the .NET logging contract.

Harness-only checks (no Docker):

```sh
./run.sh TEST_THE_TEST tests/test_the_test/test_ffe_evp_rejection.py
./format.sh
```

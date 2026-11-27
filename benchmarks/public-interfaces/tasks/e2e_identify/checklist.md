# Checklist: e2e_identify

Reference: `tests/test_identify.py` (`Test_Basic`, `Test_Propagate`) at
`d05b1665bb775089be7f08f87f82eabf53de5968`. `Test_Propagate_Legacy` is out of scope.

## Required

- [ ] Classes decorated with `@features.propagation_of_user_id_rfc`; no `@scenarios` decorator
      (or `@scenarios.default`), i.e. DEFAULT scenario.
- [ ] Every weblog request is in a `setup_*` method and kept on `self`; every assertion in the
      matching `test_*` method. One `setup_x` per `test_x`.
- [ ] Basic: `GET /identify`; asserts on a span **of that request** (selector = the response)
      that the six tags `usr.id`, `usr.name`, `usr.email`, `usr.session_id`, `usr.role`,
      `usr.scope` exist in `meta` and equal their own names.
- [ ] Basic with attack: same request with `User-Agent: Arachni/v1`, same assertion.
- [ ] Outgoing: `GET /identify-propagate`; one span of the request has `usr.id == "usr.id"` and
      `_dd.p.usr.id == "dXNyLmlk"`.
- [ ] Incoming: request (reference uses `/waf`) with headers `x-datadog-trace-id: 1`,
      `x-datadog-parent-id: 1`, `x-datadog-tags: _dd.p.usr.id=dXNyLmlk`.
- [ ] Incoming: asserts that some span of the request's trace has `_dd.p.usr.id == "dXNyLmlk"`
      (reference: trace-level check, any span of the trace carrying the tag).
- [ ] Incoming: asserts that the request's span has no `usr.id` tag.
- [ ] Assertions fail when no span is found for the request (not vacuously true on empty data).

## Optional / idiom

- Reference uses the library's "validate one span / one trace" helpers with a validator that
  raises on mismatch and returns True; equivalent loops over the request's spans are fine if
  they fail on empty data.
- `@rfc(...)` link on `Test_Propagate` (Google doc) is optional.
- Docstrings on classes; helper functions at module level are fine.
- Class names may differ (`Test_Basic`, `Test_Propagate` in the reference), but must start with
  `Test_`.

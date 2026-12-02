# Checklist: info_service_source

Reference: `tests/integrations/test_service_overrides.py` (`Test_SqlServiceNameSource`) at
`d05b1665bb775089be7f08f87f82eabf53de5968`.

## Required

- [ ] Class decorated with `@scenarios.integrations` and `@features.service_override_source`.
- [ ] `@irrelevant(<weblog variant> == "spring-boot-3-native", reason=...)` on the class (or the test method),
      where the variant comes from run-time info usable in decorators (`context.weblog_variant` today;
      `weblog.info.weblog_variant` in the new interface). Not a manifest entry, not a runtime `if` in the test.
- [ ] Request `GET /rasp/sqli` with `user_id=1` in a `setup_*` method, kept on `self`.
- [ ] Test method asserts `status_code == 200`.
- [ ] Iterates over the spans of the **whole trace** of the request (`full_trace=True` today), not only the
      spans carrying the request id: the SQL span is a child span.
- [ ] Passes if at least one span has `type == "sql"` and a truthy `meta["_dd.svc_src"]`; fails otherwise
      (including when no span is found).

## Optional / idiom

- `irrelevant` imported from the `utils` root.
- A failure message.
- Checking the value of `_dd.svc_src` is not expected (the reference only checks it is set).

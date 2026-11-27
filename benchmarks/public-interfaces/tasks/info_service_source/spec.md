# Task: service name source on SQL spans

Write an end-to-end test, run in the **INTEGRATIONS** scenario (the weblog talks to real databases), for the
`service_override_source` feature.

When an integration overrides the service name of a span (database integrations set it to the database
engine, e.g. `postgresql`), the library records where the service name came from in the span tag
`_dd.svc_src`.

The weblog endpoint `GET /rasp/sqli` with `user_id=1` runs a SQL query. Test that:

- the request succeeds (status 200);
- at least one span of type `sql` in the trace of that request (not only the spans of the request itself) has a
  non-empty `_dd.svc_src` tag.

The weblog variant `spring-boot-3-native` doesn't implement `/rasp/sqli`: in the test file itself (not in the
manifests), declare the test irrelevant for that variant, with that reason.

Write the file at `tests/integrations/test_service_overrides.py`. Don't edit manifests and don't run the tests.

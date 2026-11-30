# Task: single span ingestion, seen from the agent's output

Write end-to-end tests, run in the **APM_TRACING_E2E_SINGLE_SPAN** scenario, for single span
ingestion control (`single_span_ingestion_control` feature). These tests check what the
**agent** forwards to the backend, not what the library sends to the agent.

In this scenario the library drops every trace (global sample rate `0`), and a span sampling
rule keeps the spans of service `weblog` whose name ends with `single_span_submitted`
(rate `1.0`, at most 50 spans per second).

The weblog endpoint `GET /e2e_single_span` creates a parent span and a child span. Its query
parameters are `shouldIndex=1`, `parentName` and `childName` (the span names).

Test that, for the request:

1. **Parent kept.** With `parentName=parent.span.single_span_submitted` and
   `childName=child.span`, the agent forwards exactly one span: the parent. It has no parent id
   and is top-level (`_dd.top_level` = 1).
2. **Child kept.** With `parentName=parent.span` and
   `childName=child.span.single_span_submitted`, the agent forwards exactly one span: the
   child, which has a parent id.

In both cases the forwarded span carries the single span sampling metrics: sampling priority
`-1` (because of the global rate of 0), rule rate `1.0`, sampling mechanism `8` (single span)
and max per second `50`.

Write the file at `tests/apm_tracing_e2e/test_single_span.py`. Don't edit manifests and don't run
the tests.

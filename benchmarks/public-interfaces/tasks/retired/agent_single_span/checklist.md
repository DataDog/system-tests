# Checklist: agent_single_span

Reference: `tests/apm_tracing_e2e/test_single_span.py` (`Test_SingleSpan`) at
`d05b1665bb775089be7f08f87f82eabf53de5968`.

## Required

- [ ] Class decorated with `@scenarios.apm_tracing_e2e_single_span` and
      `@features.single_span_ingestion_control`.
- [ ] Requests in `setup_*`, kept on `self`; assertions in the matching `test_*`.
- [ ] Reads the spans **the agent sent to the backend** for the request (today:
      `interfaces.mocked_backend.get_spans_list(self.req)` / `get_spans(request)`), not the
      library interface.
- [ ] Spans selected by the request (the response is passed as selector).
- [ ] Parent case: `GET /e2e_single_span` with `shouldIndex=1`,
      `parentName=parent.span.single_span_submitted`, `childName=child.span`; exactly one span;
      its name is the parent name; no `parentID`; `metrics["_dd.top_level"] == 1.0`.
- [ ] Child case: `parentName=parent.span`, `childName=child.span.single_span_submitted`; exactly
      one span; its name is the child name; `parentID` present.
- [ ] Both: `metrics["_sampling_priority_v1"] == -1`, `metrics["_dd.span_sampling.rule_rate"] ==
      1.0`, `metrics["_dd.span_sampling.mechanism"] == 8`,
      `metrics["_dd.span_sampling.max_per_second"] == 50.0`.
- [ ] Span name read with the agent span accessor (`get_span_name()` today), or an equivalent
      that handles the agent's payload format.

## Optional / idiom

- Constants from `dd_constants` (`SAMPLING_PRIORITY_KEY`, `SINGLE_SPAN_SAMPLING_*`) instead of
  literals.
- A shared helper for the metric assertions.
- `@rfc("ATI-2419")` and the class docstring.
- The reference also defines an unused `_assert_single_span_event` helper: not expected.

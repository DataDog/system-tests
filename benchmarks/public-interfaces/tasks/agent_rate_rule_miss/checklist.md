# Checklist: agent_rate_rule_miss

Reference: `tests/test_sampling_rules_agent_rate.py` (`Test_SamplingRulesAgentRate`) at
`d05b1665bb775089be7f08f87f82eabf53de5968`.

## Required

- [ ] Class decorated with `@scenarios.sampling_rules_agent_rate` and
      `@features.ensure_that_sampling_is_consistent_across_languages`.
- [ ] Mocked agent responses set **in setup**, through the proxy (the component that answers the library in the
      agent's place: `send_mocked_tracer_responses` today, `proxy.live.send_mocked_responses` in the new
      interface), not through the mocked backend.
- [ ] One mock per trace path: `/v0.4/traces`, `/v0.5/traces`, `/v1.0/traces`, each answering
      `{"rate_by_service": {"service:,env:": 0.3}}` (a one-element sequential mock or a static JSON mock).
- [ ] Traffic sent in setup only: `GET /sample_rate_route/<n>` with a different `n` per request.
- [ ] Setup doesn't rely on a fixed amount of traffic alone: while generating traffic, it checks what the library
      sent so far (reading the record during setup, or `wait_for` on what the library sent) for a root span with
      `_dd.agent_psr` ≈ 0.3, stops once it is seen, and is bounded (iterations or timeout).
- [ ] No live action (request, mock, `wait_for`) in the test method.
- [ ] Test method reads the **root spans the library sent** (not the spans the agent forwarded to the backend)
      and asserts that at least one has `metrics["_dd.agent_psr"]` within 0.01 of 0.3.
- [ ] Fails when no root span carries the rate (including when there are no spans at all).

## Optional / idiom

- A final bounded wait after the loop (reference: `wait_for(has_agent_rate, timeout=10)`).
- A module-level constant for the rate.
- A failure message listing the observed `_dd.agent_psr` values, and a log line.
- A docstring explaining the rule-miss fallback and the flush/response round trip.

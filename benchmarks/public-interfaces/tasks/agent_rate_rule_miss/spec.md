# Task: agent-published sampling rate on rule-miss spans

Write an end-to-end test, run in the **SAMPLING_RULES_AGENT_RATE** scenario, for the
`ensure_that_sampling_is_consistent_across_languages` feature.

In this scenario the library is configured with a sampling rule (`DD_TRACE_SAMPLING_RULES`) that only matches
a service named `not-the-real-service-xyz`. The weblog's own spans never match it: they fall back to the sampler
driven by the rates the agent publishes. The agent publishes those rates in its responses to trace submissions
(`rate_by_service`). The scenario's agent doesn't publish any particular rate by itself.

Test that the fallback sampler keeps receiving the agent's rates, instead of staying at its default rate of 1.0:

- make the agent's responses to trace submissions publish the rate `0.3` for every service
  (`{"rate_by_service": {"service:,env:": 0.3}}`), on every trace submission endpoint the libraries use
  (`/v0.4/traces`, `/v0.5/traces`, `/v1.0/traces`);
- generate traffic on the weblog with `GET /sample_rate_route/<n>`, a different `<n>` for each request;
- the rate reaches the library only in the response to a trace flush, so spans created before that response
  still carry the old rate. Keep generating traffic in bursts, with pauses, until a root span sent by the library
  carries the published rate, within a bounded time;
- then check that at least one root span sent by the library has the metric `_dd.agent_psr` equal to `0.3`
  (within 0.01).

Write the file at `tests/test_sampling_rules_agent_rate.py`. Don't edit manifests and don't run the tests.

# Results: pass2-sonnet (harder task, Sonnet agent)

Bench files: harness and tasks as of `766f3df93`, overlay as of `dd20ce341`. The task's spec was reworded later (outcome rather than loop); this pass used the earlier text.

One harder task, `agent_rate_rule_miss` (`tests/test_sampling_rules_agent_rate.py`): mocked agent responses
through the proxy, weblog traffic, and polling the library's record during setup until the mocked rate shows up.
1 run per arm. **Agent model `claude-sonnet-5-5`**, reviewer model `claude-opus-5-5` (same judge as pass 1). Same
harness, isolation and prompt as [pass 1](RESULTS-pass1.md).

**Cost: $1.56** ($0.73 for the 2 agent runs, $0.82 for the 2 reviews), plus a $0.09 smoke test of the Sonnet
model on the gateway.

Source SHA `d05b1665bb775089be7f08f87f82eabf53de5968`, agent model `claude-sonnet-5-5`, reviewer model `claude-opus-5-5`.

| Task | Arm | Agent cost ($) | Input / cache read / cache write / output tokens | Turns | Duration (min) | Checklist (required) | Idiom | lint-imports | mypy | Old-API writes | Failed check runs (lint, mypy) | Review cost ($) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| agent_rate_rule_miss | A | 0.40 | 30 / 949980 / 59984 / 6270 | 17 | 1.2 | 8/8 | 4 | pass | pass | n/a (0) | 0, 0 | 0.36 |
| agent_rate_rule_miss | B | 0.34 | 22 / 658932 / 57060 / 4166 | 13 | 0.9 | 8/8 | 5 | pass | pass | 0 | 0, 0 | 0.46 |


## What happened

- **Both correct.** Both arms met all 8 required items and passed `lint-imports` and full-tree `mypy` on the
  first try (no failed check run of their own). Both got the parts that make this task harder: mocks set
  through the proxy (not the mocked backend) on the three trace paths, traffic and polling only in setup, a
  bounded burst loop that reads the spans captured so far, and an assertion on the root spans the library sent
  (not what the agent forwarded).
- **B cheaper and shorter on this run**: $0.34 vs $0.40, 13 vs 17 turns, 0.66 M vs 0.95 M cache reads. A single
  run per arm: noise is likely larger than this gap.
- **Idiom 5 (B) vs 4 (A).** A polled the captured data by hand instead of using `interfaces.library.wait_for`;
  B read `weblog.record` during setup, which the new interface documents as allowed, and scoped the root spans
  to its own requests (stricter than the reference).
- **Shared misses (optional items):** neither added a final bounded wait after the loop (the reference ends with
  `wait_for(..., timeout=10)`), so both may be slightly flakier. Neither listed the observed `_dd.agent_psr`
  values in the failure message.
- B used only the new interface (no old-API write).

## Notes

- The task is close to two examples of the RFC appendix, but the RFC is not in either arm. The only README
  text near it is the general phase rule ("setup methods may read the record, e.g. to poll until data
  arrived"), which is core interface documentation; arm A's docs similarly describe `wait_for` as a setup tool.
- Secrets: a scan of `results/` finds no occurrence of the token or of the gateway headers.

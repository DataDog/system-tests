# Results: pass3-sonnet (three harder tasks, Sonnet agent)

The three tasks added after pass 2, 1 run per arm. **Agent model `claude-sonnet-5-5`**, reviewer model
`claude-opus-5-5` (same judge as passes 1 and 2). Bench files as of `121da77cd` (recorded per run in
`results/pass3-sonnet/**/metrics.json`).

**Cost: $6.29** ($3.09 for the 6 agent runs, $3.20 for the 6 reviews).

Source SHA `d05b1665bb775089be7f08f87f82eabf53de5968`, agent model `claude-sonnet-5-5`, reviewer model `claude-opus-5-5`.

| Task | Arm | Agent cost ($) | Input / cache read / cache write / output tokens | Turns | Duration (min) | Checklist (required) | Idiom | lint-imports | mypy | Old-API writes | Failed check runs (lint, mypy) | Review cost ($) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| agent_client_stats | A | 0.41 | 22 / 611220 / 71691 / 6668 | 14 | 1.1 | 7/8 | 4 | pass | pass | n/a (1) | 0, 0 | 0.51 |
| agent_client_stats | B | 0.37 | 28 / 857797 / 54723 / 6642 | 15 | 1.1 | 7/8 | 3 | pass | pass | 0 | 0, 0 | 0.41 |
| parametric_rc_sampling_override | A | 0.57 | 26 / 921382 / 97201 / 9396 | 14 | 1.4 | 8/9 | 3 | pass | pass | n/a (1) | 0, 0 | 0.64 |
| parametric_rc_sampling_override | B | 0.49 | 20 / 604126 / 89019 / 7805 | 13 | 1.2 | 8/9 | 2 | pass | pass | 0 | 0, 0 | 0.71 |
| rc_debugger_unsubscribe | A | 0.65 | 26 / 930549 / 85523 / 21745 | 16 | 3.0 | 8/9 | 4 | pass | pass | n/a (1) | 0, 0 | 0.40 |
| rc_debugger_unsubscribe | B | 0.59 | 28 / 1018997 / 84221 / 14712 | 18 | 2.3 | 7/9 | 3 | pass | pass | 0 | 0, 0 | 0.53 |


Per arm: A $1.63 for agents, 44 turns, 23/26 required items; B $1.45, 46 turns, 22/26 required items. Idiom:
A 4, 3, 4; B 3, 2, 3.

## What happened

These tasks separate runs, unlike the first six: every run missed at least one required item. Everything still
passed `lint-imports` and full-tree `mypy` on the first try, and B never wrote an old-API import.

- **parametric_rc_sampling_override.** Both arms protected against stale acknowledgements, with their own
  version matching, and both missed the same required item: an exact `==` on `_dd.rule_psr` instead of an
  approximate comparison. Both hand-rolled polling where test agent helpers exist (`wait_for_rc_apply_state`,
  `wait_for_num_traces(clear=True)`). B also re-implemented the capability resolver loop: idiom A 3, B 2.
- **agent_client_stats.** Both read the right sources (agent's forwarded stats, library's `/v0.6/stats`) and
  both added a setup with a 15 s wait to the "disabled by default" test. A put `@scenarios.default` on the method;
  B put it on the class and gated the other tests with `@irrelevant` and `context.scenario` guards, which works
  against the framework (idiom A 4, B 3).
- **rc_debugger_unsubscribe.** A: correct, but its subscribe/unsubscribe waits don't filter on the tracer's
  identity (it checks identity afterwards), and it reaches into a private attribute of a helper base class. B:
  never waits for the subscribed and unsubscribed requests (relies on `apply()`'s acknowledgement, so the
  subscription may not be captured: flaky), built the `sdk_config` payload by hand instead of using
  `to_sdk_config_payload` (at the `utils` root in arm B), and split the cases into two classes.

## Caveats

- **One B failure is the task's fault, not the agent's.** The `rc_debugger_unsubscribe` checklist requires one
  class with two setup/test pairs, but the spec only says "two cases, one test each". B's two classes fail an item
  the spec doesn't ask for: counted as written above, to be fixed in the checklist (or the spec).
- **Discoverability of the `utils` root helpers in B.** As in pass 1 (process tags validators), B missed shared
  helpers that the new interface exports at the root (`to_sdk_config_payload`, `resolve_sdk_configuration_support`).
  The README lists only "constants and enums" at the root: a README gap, still open.
- 1 run per arm: the cost and turn gaps (B 11% cheaper, 2 more turns) are within noise.
- Secrets: a scan of `results/` finds no occurrence of the token or of the gateway headers.

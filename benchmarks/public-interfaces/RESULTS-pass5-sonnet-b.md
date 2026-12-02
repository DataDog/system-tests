# Results: pass5-sonnet-b (arm B with the grouped test agent client, Sonnet agent)

Arm B only, rerun on the three harder tasks, after arm B followed RFC `e4b8ffe28`: `TestAgent` grouped by product
(`traces`, `remote_config`, `telemetry`, `stats`, `otlp`, `llmobs`, `logs`, `flares`), names without the product
prefix, `clear()` only at the top level, helpers attached to their group, no flat methods. 1 run per task. Agent
`claude-sonnet-5-5`, reviewer `claude-opus-5-5` (reading the RFC at `e4b8ffe28`). Bench files as of `3101070f5`,
checklists as of `83748c59f`.

**Cost: $1.89** ($1.15 for the 3 agent runs, $0.74 for the 3 reviews).

## Comparison

| Task | A, pass 3 | B, pass 3 | B, pass 4 (helpers per component) | B, pass 5 (grouped test agent) |
|------|-----------|-----------|-----------------------------------|--------------------------------|
| parametric_rc_sampling_override | $0.57, 14 t, 8/9, idiom 3 | $0.49, 13 t, 8/9, idiom 2 | $0.29, 13 t, 9/9, idiom 3 | $0.33, 11 t, 9/9, idiom 3 |
| agent_client_stats | $0.41, 14 t, 7/8, idiom 4 | $0.37, 15 t, 7/8, idiom 3 | $0.20, 11 t, 7/8, idiom 3 | $0.24, 13 t, 7/8, idiom 2 |
| rc_debugger_unsubscribe | $0.65, 16 t, 8/9, idiom 4 | $0.59, 18 t, 7/9, idiom 3 | $0.52, 18 t, 8/9, idiom 4 | $0.58, 19 t, **9/9**, idiom 4 |
| **Total** | $1.63, 44 t, 23/26 | $1.45, 46 t, 22/26 | $1.01, 42 t, 24/26 | $1.15, 43 t, **25/26** |

Cells: agent cost, turns, required checklist items, idiom (1-5). Every run passed `lint-imports` and full-tree
`mypy`, with no failed check run of its own and no old-API write. Passes 3 and 4 were scored with the checklists
before `83748c59f`; only the debugger task's checklist changed, and its changed item (one class) didn't decide any
of these scores.

## Did B use the test agent waits this time?

**No.** In the parametric task, B used the grouped client throughout (`test_agent.clear()`,
`remote_config.set`, `remote_config.requests`, `remote_config.wait_for_capabilities`,
`remote_config.to_sdk_config_payload`, `remote_config.resolve_sdk_configuration_contract`, `traces.get`,
`traces.find_trace`, `traces.find_first_span_in_trace_payload`) and read the README's test agent section, but:

- instead of `remote_config.wait_for_apply_state(..., config_id=...)`, it polls `remote_config.requests()` itself,
  matching the config id **and the config version** it set (stricter than the reference, which relies on
  `clear()` plus the config id);
- instead of `traces.wait_for_num(1)`, it polls `traces.get()` until `find_trace` finds the span's trace id;
- instead of `resolve_sdk_configuration_support`, it loops over `resolve_sdk_configuration_contract`.

The transcript mentions `wait_for_apply_state` and `wait_for_num` (it saw them), so this is a choice, not
discoverability: it wanted a version-exact acknowledgement and a trace found by id, which the waits don't give
directly. The reviewer counted it against idiom (3), not correctness (9/9).

## Other changes

- **rc_debugger_unsubscribe: 8/9 → 9/9.** Same design as pass 4 (re-exported payload helpers, `weblog.live.wait_for`
  on exact versions, identity checked by grouping in the test), judged to meet every required item this time.
  Unaffected by the test agent change (the task has no test agent).
- **agent_client_stats: unchanged (7/8), idiom 3 → 2.** Third time B puts `@scenarios.default` on the class with
  `@irrelevant` guards instead of on the one method; this run also waits on the agent's stats in setup through
  `mocked_backend.live.wait_for`, adding long timeouts in DEFAULT. Unrelated to the test agent change.

## Caveats

- 1 run per task: the differences between passes 4 and 5 (+1 required item, the debugger task) are within the
  run-to-run and reviewer variance seen so far.
- Pass 5's reviewer read the RFC at `e4b8ffe28`; pass 4's at `cab0d8a0f`; pass 3's before both.
- Costs depend on prompt cache state across runs; compare turns and checklist results first.
- Secrets: a scan of `results/` finds no occurrence of the token or of the gateway headers.

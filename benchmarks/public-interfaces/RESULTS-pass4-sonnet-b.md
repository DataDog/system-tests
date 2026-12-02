# Results: pass4-sonnet-b (arm B after RFC cab0d8a0f, Sonnet agent)

Arm B only, rerun on the three harder tasks of pass 3, after arm B followed RFC `cab0d8a0f`: a minimal `utils`
root, and shared helpers, constants and types re-exported in each component module that uses them. 1 run per
task. Agent `claude-sonnet-5-5`, reviewer `claude-opus-5-5` (the reviewer read the updated RFC). Bench files as of
`5b4b06646`.

**Cost: $1.74** ($1.01 for the 3 agent runs, $0.72 for the 3 reviews).

## Comparison with pass 3

| Task | A, pass 3 | B, pass 3 (helpers at the root) | B, pass 4 (helpers per component) |
|------|-----------|-------------------|--------------------|
| parametric_rc_sampling_override | $0.57, 14 turns, 8/9, idiom 3 | $0.49, 13 turns, 8/9, idiom 2 | $0.29, 13 turns, **9/9**, idiom 3 |
| agent_client_stats | $0.41, 14 turns, 7/8, idiom 4 | $0.37, 15 turns, 7/8, idiom 3 | $0.20, 11 turns, 7/8, idiom 3 |
| rc_debugger_unsubscribe | $0.65, 16 turns, 8/9, idiom 4 | $0.59, 18 turns, 7/9, idiom 3 | $0.52, 18 turns, **8/9**, idiom 4 |
| **Total** | $1.63, 44 turns, 23/26 | $1.45, 46 turns, 22/26 | $1.01, 42 turns, **24/26** |

Cells: agent cost, turns, required checklist items, idiom (1-5). All runs passed `lint-imports` and full-tree
`mypy` on the harness check, with no failed check run of their own and no old-API write in B.

## Did B find the shared helpers this time?

- **`to_sdk_config_payload`: yes, in both tasks that need it.** In pass 3, B built the `sdk_config` payload by hand
  in the debugger task. In pass 4, it imported `to_sdk_config_payload` (and `library_supports_sdk_configuration`)
  from `proxy.live` in the debugger task, and from `test_agent.live` in the parametric task.
- **`resolve_sdk_configuration_support`: partly.** In the parametric task, B used `resolve_sdk_configuration_contract`
  from `test_agent.live` with its own capability wait, instead of re-implementing the resolver as in pass 3.
- **Test agent waits: no.** As in pass 3 (both arms), B parsed `rc_requests()` and polled `traces()` by hand instead
  of `wait_for_rc_apply_state(config_id=...)` and `wait_for_num_traces(clear=True)`, and skipped
  `flush_remote_config`. These are methods of the `TestAgent` class (re-exported unchanged), not shared helpers, so
  the RFC change doesn't touch them.
- **Waits on the library's record: yes.** In the debugger task B now uses `weblog.live.wait_for` for the subscribe
  and unsubscribe steps (it didn't wait at all in pass 3); like A in pass 3, the waits don't filter on the tracer's
  identity (checked afterwards in the test).

## What changed, run by run

- **parametric_rc_sampling_override: 8/9 → 9/9.** It compared the rate with `math.isclose` (pass 3: exact `==`,
  in both arms), and used the re-exported payload helpers. Idiom stays at 3 because of hand-rolled test agent polling.
- **agent_client_stats: unchanged (7/8, idiom 3).** Same mistake as pass 3: `@scenarios.default` on the class and
  `@irrelevant` guards instead of the decorator on the one method. Unrelated to the helpers.
- **rc_debugger_unsubscribe: 7/9 → 8/9, idiom 3 → 4.** Re-exported payload helpers and real waits. It again split
  the two cases into two classes; this time the reviewer didn't count it against the "two setup/test pairs" item
  (pass 3's did). That item isn't in the spec (see pass 3's caveat), and the reviewer's judgement on it varies.

## Caveats

- 1 run per task. Part of the +2 required items is run-to-run variance (the `isclose` fix isn't about helpers).
- **Costs aren't comparable to pass 3.** Pass 4's runs wrote far fewer cache tokens (e.g. 19 k vs 55 k on
  `agent_client_stats`), most likely because the prompt cache was warm from recent runs on the same tree. Turns
  and checklist results are more meaningful than cost here.
- Pass 3's reviewer read the RFC before `cab0d8a0f`; pass 4's read it after.
- Secrets: a scan of `results/` finds no occurrence of the token or of the gateway headers.

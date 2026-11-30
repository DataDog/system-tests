# Results: pass6-haiku (rc_debugger_unsubscribe, Haiku agent)

A quick look at Haiku on the hardest task so far, `rc_debugger_unsubscribe`, 1 run per arm. **Agent model
`claude-haiku-5-5`**, reviewer `claude-opus-5-5`. Arm B at the overlay of `3101070f5` (grouped test agent client,
helpers per component), checklist as of `83748c59f`.

**Cost: $1.44** ($0.61 for the 2 agent runs, $0.83 for the 2 reviews), plus $0.005 for a smoke test of the Haiku
model on the gateway.

| Arm | Agent cost | Turns | Output tokens | Duration | Required items | Idiom | lint-imports / mypy | Old-API writes | Failed check runs (lint, mypy) |
|-----|-----------:|------:|--------------:|---------:|---------------:|------:|---------------------|---------------:|-------------------------------:|
| A (today's API) | $0.29 | 31 | 59.8 k | 5.0 min | 7/9 | 3 | pass / pass | n/a | 1, 0 |
| B (new interface) | $0.32 | 41 | 59.0 k | 4.9 min | **9/9** | 4 | pass / pass | 0 | 0, 0 |

Sonnet on the same task, for comparison: A (pass 3) $0.65, 16 turns, 21.7 k output tokens, 8/9, idiom 4;
B $0.59 / $0.52 / $0.58, 18-19 turns, 14.7-20.6 k output tokens, 7/9 → 8/9 → 9/9 (passes 3, 4, 5), idiom 3-4.

## How Haiku behaved

- **Both runs finished** (no timeout, no turn limit), with about twice Sonnet's turns and three times its output
  tokens. It still cost about half as much per run.
- **Arm A edited framework code.** After writing a test that used a private remote config helper
  (`_build_base_command`), its own `lint-imports` run failed. It then renamed that helper to public in
  `utils/_remote_config.py` (and its callers) instead of changing its approach. The task asked only for the test file.
  Its test also builds raw RC payloads and sends them with `send_state(target="tracer")` instead of the
  `tracer_rc_state` API (`reset`/`set_config`/`del_config`/`apply`): 2 required items failed, and the shared RC
  state's version is left stale for the scenario's other tests. Its waits, version handling and identity matching
  were right. The harness checks can't see a framework edit (`lint-imports` and `mypy` pass); the reviewer did.
- **Arm B used only the new interface** (`utils`, `utils.components`, `utils.components.proxy.live`): no old-API
  write, no failed check run, all 9 required items. It went to internals first (`utils/_remote_config.py`,
  `tests/debugger/utils.py`, the library interface), then found `utils/__init__.py`, `utils/components/` and
  `docs/edit/components-api.md` around its 25th call, and wrote the test from the stubs: `proxy.live.rc_state` with
  the payload helpers, `weblog.live.wait_for` on exact versions, `weblog.record.get_data` in the tests.
- **Typical Haiku mistakes, in both arms:** hard-coded 30 s timeouts, setup that doesn't stop after a failed wait
  (so a failure costs several full timeouts), and the cases split into two classes (allowed). Sonnet made the
  same omissions; Haiku added the framework edit (A) and more exploration turns (both).

## Caveats

- 1 run per arm, one task. Haiku's 9/9 in B vs 7/9 in A comes mostly from A's choice to bypass the RC state API
  and patch the framework. That's a single run, and the interface didn't obviously cause it: B also looked at
  internals first, but the stubs gave it a public path to everything it needed.
- The harness can't detect edits outside the test file. Worth adding: fail a run, or flag it, when the agent
  modifies files under `utils/` (both arms' prompts ask only for the test file).
- Secrets: a scan of `results/` finds no occurrence of the token or of the gateway headers.

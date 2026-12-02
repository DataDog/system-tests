# Results: first pass (1 run per task per arm)

Bench files: harness at `0a9edaabf` (first pair at `d944ddc04` with the same harness fixes, uncommitted then), overlay as of `dd20ce341`. Arm B's reviewer lacked the overlaid `utils/__init__.py` (fixed in `f0fbb2ec3`).

Pass `pass1`: 6 tasks × 2 arms × 1 agent run, each scored by one reviewer run. Model `claude-opus-5-5`, Claude
Code CLI 2.1.303, in Docker (fresh arm copy, clean HOME, WebFetch and WebSearch disabled). Agent prompt: the
task spec, plus "make sure `lint-imports` and full-tree `mypy` pass". Raw data (transcripts, agent output,
reviews, `summary.json`) is under `results/pass1/`, gitignored.

**Total cost of the pass: $13.40** ($8.17 for the 12 agent runs, $5.22 for the 12 reviews). A $0.18 auth smoke
test ran before it.

Source SHA `d05b1665bb775089be7f08f87f82eabf53de5968`, model `claude-opus-5-5`.

| Task | Arm | Agent cost ($) | Input / cache read / cache write / output tokens | Turns | Duration (min) | Checklist (required) | Idiom | lint-imports | mypy | Old-API writes | Failed check runs (lint, mypy) | Review cost ($) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| e2e_identify | A | 0.66 | 28 / 792114 / 48317 / 5812 | 15 | 1.3 | 9/9 | 4 | pass | pass | n/a (1) | 0, 0 | 0.57 |
| e2e_identify | B | 0.77 | 28 / 868355 / 58153 / 6506 | 15 | 1.5 | 9/9 | 4 | pass | pass | 0 | 0, 0 | 0.62 |
| profiling_payloads | A | 0.69 | 28 / 819304 / 52431 / 5262 | 15 | 1.3 | 8/8 | 4 | pass | pass | n/a (1) | 0, 0 | 0.41 |
| profiling_payloads | B | 0.71 | 26 / 790310 / 56734 / 5120 | 13 | 1.1 | 8/8 | 5 | pass | pass | 0 | 0, 0 | 0.47 |
| rc_runtime_activation | A | 0.72 | 26 / 795304 / 55498 / 5939 | 14 | 1.3 | 9/9 | 3 | pass | pass | n/a (1) | 0, 0 | 0.42 |
| rc_runtime_activation | B | 0.78 | 28 / 901192 / 60055 / 5910 | 15 | 1.3 | 9/9 | 3 | pass | pass | 0 | 0, 0 | 0.42 |
| parametric_manual_keep | A | 0.59 | 18 / 497046 / 50618 / 4120 | 10 | 0.9 | 10/10 | 5 | pass | pass | n/a (0) | 0, 0 | 0.39 |
| parametric_manual_keep | B | 0.58 | 18 / 506550 / 49415 / 3933 | 10 | 0.8 | 10/10 | 5 | pass | pass | 0 | 0, 0 | 0.43 |
| agent_single_span | A | 0.74 | 28 / 859858 / 57471 / 5536 | 15 | 1.2 | 8/8 | 5 | pass | pass | n/a (1) | 0, 0 | 0.39 |
| agent_single_span | B | 0.78 | 34 / 1082255 / 56454 / 5573 | 18 | 1.3 | 8/8 | 5 | pass | pass | 0 | 0, 0 | 0.43 |
| info_service_source | A | 0.50 | 20 / 520047 / 41130 / 3355 | 12 | 0.8 | 6/6 | 5 | pass | pass | n/a (1) | 0, 0 | 0.35 |
| info_service_source | B | 0.65 | 32 / 907907 / 47790 / 4531 | 16 | 1.2 | 6/6 | 5 | pass | pass | 0 | 0, 0 | 0.34 |


"Old-API writes" counts Write/Edit calls containing `from utils import weblog/interfaces/remote_config`,
`utils.interfaces` or `utils._weblog`. It's meaningful in arm B only (in A it's today's API, shown as n/a).
"Failed check runs" counts the agent's own `lint-imports` and `mypy` runs that failed.

## Totals per arm

| Arm | Agent cost | Turns | Cache read tokens | Cache write tokens | Output tokens | Duration |
|-----|-----------:|------:|------------------:|-------------------:|--------------:|---------:|
| A (today's API) | $3.90 | 81 | 4.28 M | 0.31 M | 30.0 k | 6.8 min |
| B (new interface) | $4.27 | 87 | 5.06 M | 0.33 M | 31.6 k | 7.2 min |

## What the pass shows

- **No difference in correctness.** All 12 runs met every required checklist item, and passed `lint-imports`
  and full-tree `mypy` on the harness's check. No agent ever had a failing check run of its own. The tasks are
  too easy for this model to separate the arms on correctness at n=1.
- **B cost slightly more**: +9% agent cost, +18% cache reads, 6 more turns over 6 tasks. It reads both the new
  interface (README, stubs) and today's code behind it. With 1 run per task, this is within noise; the
  per-task spread is larger than the gap (from -$0.01 on `parametric_manual_keep` to +$0.15 on
  `info_service_source`).
- **B used only the new interface.** No old-API write in any B run, and no `lint-imports` or mypy failure to
  fix. B found the less obvious parts: `weblog.info.weblog_variant` in a decorator, `agent.record.get_spans_list`,
  `weblog.record.appsec.rules`, the parametric types from `utils.components.*.live`, and the constants at the
  `utils` root.
- **Idiom is equal or better in B**: same score on 5 tasks, 5 vs 4 on `profiling_payloads`.

## Per run

- **e2e_identify.** Both correct; idiom 4 in both, docked for reading raw v1.0 chunk attributes
  (`trace.raw_trace`). B added an unrequested `assert_waf_attack` on the attack request, which ties the test to
  AppSec being enabled in DEFAULT.
- **profiling_payloads.** Both correct; neither reused the process tags validators. A: idiom 4 (manual loops
  where validators exist). B: idiom 5. B's reviewer wrote that the new API doesn't expose the validators. It
  does, at the `utils` root, but the harness gave B's reviewer the stubs without the overlaid root (fixed for
  next passes), and the README lists only "constants and enums" at the root, not data helpers (README gap).
- **rc_runtime_activation.** Both correct; idiom 3 in both. Each agent saw `get_rc_capabilities(targets_version)`
  (A 3 mentions, B 6 in the transcripts) but decoded the capabilities bitfield from raw payloads by hand instead.
- **parametric_manual_keep.** Both correct, idiom 5. Almost identical tests; cheapest task (10 turns each).
- **agent_single_span.** Both correct, idiom 5. A read `interfaces.mocked_backend`, B `agent.record`, with
  the same span accessors. B took 3 more turns (it explored the agent's record and the root constants).
- **info_service_source.** Both correct, idiom 5. A: `@irrelevant(context.weblog_variant == ...)`; B:
  `@irrelevant(weblog.info.weblog_variant == ...)` on the test method. B's run was the most expensive gap
  (+$0.15, 16 vs 12 turns).

## Harness notes

- One harness fix after the first pair: the agent's failed `lint-imports` runs were counted on the word
  "broken" (which matches "0 broken"). Recomputed from the saved transcripts, no rerun.
- Reviewer gap for arm B (above): fixed in `harness/run_pass.py` for future passes. Not rerun: it affects one
  optional item of one run.
- Secrets: a scan of `results/` finds no occurrence of the token or of the gateway headers.

## Next

To make the arms separable: more runs per task (variance), and harder tasks (helper-heavy, multi-component,
or ones where today's API is error-prone, e.g. interleaved setup reads). Add the data helpers at the `utils`
root to the README.

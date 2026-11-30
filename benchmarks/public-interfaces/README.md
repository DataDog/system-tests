# Benchmark: does the proposed public interface help an agent write tests?

Measures the test API proposed by the [public interfaces RFC](https://github.com/DataDog/system-tests/pull/8682)
(`utils.components.<component>.live` / `.record` / `.info`) against today's API.

- **Arm A**: snapshot of `origin/main`, every `tests/**/test_*.py` removed, no `.git`, RFC removed,
  `benchmarks/` removed. `.importlinter` from `tools/importlinter_for_arm.py a`: today's rules, with general
  exceptions for the internal modules that today's tests import.
- **Arm B**: arm A (`benchmarks/` removed too) + [`overlay/`](overlay/) copied on top: interface stubs in
  `utils/components/`, the RFC end state of the `utils` root and of `.importlinter` (tests import only the root
  and `utils.components`), the interface's README in `docs/edit/components-api.md`, and the docs that show
  imports rewritten on it (list in [NOTES.md](NOTES.md)).

Instructions given to the agent in both arms, besides the task's spec: make sure `lint-imports` and `mypy` pass,
with mypy run on the whole tree from the repository root (`mypy`, no file argument). Both are needed:
`lint-imports` doesn't catch `from utils import weblog` in arm B, and `pyproject.toml`'s `follow_imports = "skip"`
makes `mypy <file>` check nothing.

## Tasks

The default set (`tasks` in [`tasks/tasks.json`](tasks/tasks.json)): `profiling_payloads`, `rc_runtime_activation`,
`info_service_source`, `agent_rate_rule_miss`, `parametric_rc_sampling_override`, `agent_client_stats`,
`rc_debugger_unsubscribe`. Retired after pass 1 as too easy: `parametric_manual_keep`, `e2e_identify`,
`agent_single_span`, in [`tasks/retired/`](tasks/retired/) (`retired_tasks` in tasks.json), still runnable by
explicit id.

An exact replay of an earlier pass needs the bench files of that pass, not only its task ids: the overlay, the
harness and some task texts changed since. Each run records them (`provenance` in `metrics.json`: bench commit,
uncommitted changes, overlay, harness and task hashes), and each pass's `provenance.json` and RESULTS file give
the commits. Passes 1 and 2 used the overlay of `dd20ce341`; replay them from a worktree at `f0fbb2ec3` (pass 1)
or `766f3df93` (pass 2).

Both arms remove **every** `tests/**/test_*.py`, not only the references of the current tasks, so retiring a task
doesn't change the arms: its reference stays removed like every other test. Restoring only the retired references
would make the arms differ from pass 1's, and give the agent three full tests to copy from that the other held-out
tests don't get.

An agent gets a task's `spec.md` and writes the test. A reviewer with the full repo, the RFC, the
held-out reference test and the task's `checklist.md` scores it.

| Path | Content |
|------|---------|
| [`tasks/tasks.json`](tasks/tasks.json) | task list: reference test, scope, scenario, source SHA |
| `tasks/<id>/spec.md` | what the agent gets |
| `tasks/<id>/checklist.md` | what the reviewer scores |
| [`overlay/`](overlay/) | files copied into arm B (see [NOTES.md](NOTES.md) for the list) |
| [`NOTES.md`](NOTES.md) | API mapping, RFC gaps and ambiguities, open questions |
| [`tools/`](tools/) | `check_arm.sh` (builds an arm tree, runs `lint-imports` and `mypy`), generators of the overlaid `.importlinter` and helper modules |

The harness (building the arms, running the agents, reviewing) is not written yet.

# Benchmark: does the proposed public interface help an agent write tests?

Measures the test API proposed by the [public interfaces RFC](https://github.com/DataDog/system-tests/pull/8682)
(`utils.components.<component>.live` / `.record` / `.info`) against today's API.

- **Arm A**: snapshot of `origin/main`, every `tests/**/test_*.py` removed, no `.git`, RFC removed.
- **Arm B**: arm A + [`overlay/`](overlay/) copied on top: interface stubs in `utils/components/`,
  their README in `docs/edit/components-api.md`, and links to it from the overlaid docs.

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

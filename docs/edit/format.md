System tests code is in python, and is linted/formated using [mypy](https://mypy.readthedocs.io/en/stable/) and [ruff](https://docs.astral.sh/ruff/). YAML files, manifests, shell scripts and some generated fixtures are checked too.

Ensure you meet the other pre-reqs in [README.md](../../README.md#requirements)
Then, run the linter with:

```bash
./format.sh
```

It fixes everything that can be fixed. `./format.sh --check` only reports the errors, without modifying any file: this is what the CI runs.

It also lints the `express`, `express5`, `fastify` and `express4-otel` Node.js weblogs with eslint (`express4` runs the `express` code), in a Docker container, whose image is pulled from the system-tests mirror when `USE_IMAGE_MIRROR` is enabled. All of them share one eslint setup, in [utils/format/nodejs](../../utils/format/nodejs): its `package.json`, `package-lock.json` and `.eslintrc.json`. To lint another weblog, add its folder, relative to the repository root, to `NODEJS_LINTED_WEBLOGS` in [steps.py](../../utils/format/steps.py). In check mode, the eslint packages are installed with `npm ci`, which fails if `package-lock.json` is not in sync with `package.json`, and no file can be modified. After a change in its `package.json`, run `./format.sh`: in fix mode, `npm install` updates `package-lock.json`. This step is skipped when nothing changed in a linted weblog folder, in `format.sh` or in `utils/format/` since the merge base with `origin/main`, committed or not. When the changes can't be listed (not a git checkout, shallow clone, or no `origin/main`), it runs. Use `./format.sh --force-nodejs-lint` to always run it.

Any library app code (that is, code written in Java, Golang, .NET, etc in weblog or parametric apps) will need to be formatted using that library's formatter.

## How it works

`./format.sh` runs the [utils/format](../../utils/format) package:

* [bootstrap.py](../../utils/format/bootstrap.py) installs, or updates, the runner virtualenv (except in a nix shell, which provides the tools), then runs `python -m utils.format` with it
* [\_\_main\_\_.py](../../utils/format/__main__.py) is the command line interface
* [engine.py](../../utils/format/engine.py) holds the locks and the scheduler
* [steps.py](../../utils/format/steps.py) declares the steps

All steps run in parallel, and always all of them. A status line is printed as soon as each step is done. Once all steps are done, it prints, in declaration order:

* the output of the failed steps
* in fix mode, the output of the steps that modified files, with the list of those files, so you know what was changed

Passing steps print nothing else. The failed steps are listed at the end.

Each step declares the files it reads and writes, as locks: a directory and a file name glob, like `manifests/*.yml`, or `*.py` for all python files of the repository. The glob only applies to file names, in the directory and all its sub directories: `CLAUDE.md` covers every file named `CLAUDE.md` in the repository, and `utils/CLAUDE.md` every one under `utils/`. A step waits only for the steps declared before it that use the same files, where at least one of them writes them:

* in fix mode, `ruff format` and `ruff check --fix` both write `*.py`: `ruff check` waits for `ruff format`. A step running python, like the manifest validation, reads `*.py`: it waits for both. `shellcheck` uses neither: it runs at the same time.
* in check mode nothing is written, so all steps run at the same time.

## Add a step

Append a `Step` to the list returned by `make_steps` in [utils/format/steps.py](../../utils/format/steps.py): it's the only file to edit. Its position only matters relative to the steps using the same files: they run in declaration order.

A step uses the same command in both modes:

```python
Step("yamllint", reads=["manifests/*.yml", ".yamllint"], run=["yamllint", "-s", "manifests/"]),
```

or one command per mode, and a hint printed when it fails:

```python
Step(
    "ruff format",
    writes=["*.py"],
    check=["ruff", "format", "--check", "--diff"],
    fix=["ruff", "format"],
    hint="Run ./format.sh to fix it.",
),
```

A command can also be a function, receiving a `StepContext` and returning `True` on success:

```python
def my_check(context: StepContext) -> bool:
    if context.fix:
        context.log("Fixing things")  # printed in the step output
    return context.run(["my-tool", "--fix" if context.fix else "--check"])  # True if the command succeeded


Step("my check", writes=["utils/build/*.json"], run=my_check),
```

Declare everything the step reads or writes, in both modes: in check mode, `writes` are seen as reads. In fix mode, the files covered by `writes` tell which files the step modified.

A step running a python command (`python ...`) reads `*.py` automatically: python reads the files it imports, which must not be formatted at the same time. A function step running python must declare `reads=["*.py"]` itself.

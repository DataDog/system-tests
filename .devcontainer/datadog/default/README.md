# Workspace dev container

This [dev container](https://containers.dev) is meant for
[Datadog Workspaces](https://datadoghq.atlassian.net/wiki/x/WQjmtg). It uses
Datadog-internal images and features, so it does not build outside Datadog.

## Create a workspace

```sh
workspaces create <name> --repo DataDog/system-tests
```

To work on a tracer at the same time, clone it next to system-tests:

```sh
workspaces create <name> --repo DataDog/system-tests -A dd-trace-py
```

The default instance type is arm64 (`aws:m6gd.4xlarge`). To run end-to-end
scenarios, use amd64, like CI:

```sh
workspaces create <name> --repo DataDog/system-tests --instance-type aws:m5d.4xlarge
```

Some images are amd64 only (e.g. `demisto/fastapi`, used by `internal_server`).
On arm64 they run under QEMU emulation, and start too slowly for the scenario
healthchecks.

## What is installed

- Python 3.12, and the runner virtualenv: `./build.sh -i runner` runs in the
  background once the repository is cloned, see
  `~/.system-tests-runner-setup.log`
- Docker, from the Workspaces base feature
- shellcheck and jq, used by `./format.sh`
- Claude Code

Then follow the [README](../../../README.md) to build and run a scenario:

```sh
./build.sh python
./run.sh
```

## Change the dev container

- `devcontainer.json`: the image and features
- `features/system-tests/install.sh`: runs at image build time, as root
- `features/system-tests/lifecycle/postCreate.sh`: runs once the repository is
  cloned, as `bits`

The workspace creation must finish within 10 minutes: keep slow steps out of
the image build and of `postCreate.sh`, or switch to a
[prebuilt dev container](https://datadoghq.atlassian.net/wiki/spaces/DEVX/pages/4194009834/Creating+Specialized+Dev+Containers+and+Features#How-Can-a-Dev-Container-Launch-Faster).

To test a change, push the branch, then:

```sh
workspaces create <name> --repo DataDog/system-tests --branch <branch>
```

For help, ask in `#workspaces`.

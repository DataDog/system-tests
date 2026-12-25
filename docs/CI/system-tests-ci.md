## CI Workflow: Github Actions

Our System-tests repository uses GitHub Actions to build, execute, and report most test results automatically. Native C end-to-end coverage runs in GitLab CI on DinD runners.

The System-tests repository contains **one main workflow**: `ci.yml`. It is triggered in these cases:

- When a PR is created.
- When pushing a code into an existing PR.
- When a PR or Branch is merged into the main branch.
- Nightly the workflows are launched, executing the tests on the main branch.

### Workflow during a PR

By default, after some basic test/lint jobs, this pipeline build alls weblogs (67!) in their `prod` (last release of all Datadog components) and `dev` (last commit on main of all Datadog components) versions. Then it runs a set of scenarios, based on which files you've modified, on all weblogs. All of this in parallel (so lot of jobs), it can take few dozain of minutes to run.

### Target branch selection
`dev` version uses `main` / `master` branch by default but, in the case of some libraries (cpp, agent, golang, java, nodejs, php, python, ruby, rust, and dotnet), it is possible to configure the CI to use a target branch.

If the PR's title includes `[target_library@branch_name_to_test]` the workflow will use `branch_name_to_test` instead of `main/master` branch. Multiple branch overrides can be specified simultaneously for different libraries:

```
My PR title [java@my-java-branch][dotnet@my-dotnet-branch][ruby@my-ruby-branch]
```

Each library in the CI matrix will use its own specified branch. Libraries without an override continue to use the default branch.

As a security measure, the "Fail if target branch is specified" job always fails if a target branch is selected.

### Scenario detection in CI

When a modification is made in system tests, the CI tries to detect which scenario to run:

1. based on modified files in `tests/`, by extracting scenarios targeted by those files
2. based on any modification in a `tests/**/utils.py`, and applying the logic 1. on any sub file in `tests/**`


## CI Workflow: GitLab end-to-end pipeline

The GitLab end-to-end pipeline (the `system_tests_param` job of `.gitlab-ci.yml`, then the [`utils/ci/gitlab/main.yml`](../../utils/ci/gitlab/main.yml) component) generates its child pipelines with `utils/ci/gitlab/build_pipeline.py`. By default, it tests the `prod` version of all components, or the binaries of upstream jobs given by `binaries_artifacts` (`custom`).

### Dev mode

Like the `dev` version of the GitHub workflow, the dev mode tests the last commit of the main branch of the agent and of the libraries. It is opt-in only: nothing runs it automatically. To use it, set these variables, either as pipeline variables (e.g. when running a pipeline from the GitLab UI), or by exporting them in the `before_script` of the `system_tests_param` job (checked by `utils/ci/gitlab/validate_param_env.py`, like the other variables of this job):

| Variable                             | Value                                                                                       |
| ------------------------------------ | ------------------------------------------------------------------------------------------- |
| `SYSTEM_TESTS_E2E_DEV_MODE`          | `true` to run the dev leg only                                                              |
| `SYSTEM_TESTS_E2E_DEV_LEG`           | `true` to run the dev leg alongside the prod leg, like the prod and dev legs of the GitHub PR CI. `SYSTEM_TESTS_E2E_DEV_MODE` takes precedence |
| `SYSTEM_TESTS_E2E_TARGET_BRANCH_MAP` | Optional. JSON object `{library or "agent": branch}`, e.g. `{"python": "my-branch", "agent": "my-name-my-branch-py3"}`, to use these branches instead of main/master (see [target branch selection](#target-branch-selection) for the libraries supporting it). Branches of libraries that are not run are ignored. The `agent` value is not a branch but a tag of the `datadog/agent-dev` image (`master-py3` by default): the slug of the branch with a flavor suffix, e.g. `my-name-my-branch-py3` for the branch `my.name/my-branch` |

On a pipeline of another branch than main run from the GitLab UI (or the API), no library is selected by default: also set `LIBRARIES` (e.g. `python`), and `SCENARIOS` or `SCENARIO_GROUPS` to choose the scenarios (as pipeline variables, they take precedence over the ones computed from the changes of the branch).

The variables are not `SYSTEM_TESTS_DEV_MODE`: as a pipeline variable, it would also reach the jobs of the parent pipeline that run pytest. The jobs of the dev leg running tests get `SYSTEM_TESTS_DEV_MODE=true` (manifest check of `conftest.py`) and `SYSTEM_TESTS_REPORT_ENVIRONMENT=dev`, as job variables: the jobs of both legs can share a pipeline. The names of the jobs of the dev leg end with `_dev`. Like in the GitHub workflows, the results pushed to Test Optimization are tagged with the CI environment of their job (`test.configuration.ci_environment`: `prod`, `dev`, or `custom` for the binaries of upstream jobs), so that a dev failure next to a prod pass of a test is not taken for a flaky test.

In the dev leg, each library gets a `system_tests_dev_binaries_<library>` job, which runs `utils/scripts/load-binary.sh` for the agent and for the library, like the "Get dev artifacts" step of the GitHub workflow. The build, run and parametric jobs of the dev leg of the library download its artifacts, like they download the binaries of upstream jobs. Each `load-binary.sh` call is killed after 5 minutes, the job after 15 minutes, and the job is retried once if it fails or times out. Both legs share the jobs that don't depend on the binaries: the pipeline generation, the child pipelines and their setup job.

GitLab jobs pull the images of `mirror_images.lock.yaml` from the image mirror (`registry.ddbuild.io/system-tests/mirror`), by digest (`<mirror repository>@sha256:...`), never by tag: weblog and parametric builds get each mirrored `FROM` image as a named build context pinned to its digest. On every branch, the `mirror_images` job copies into the mirror the locked digests it lacks (`utils/scripts/sync_mirror_images.py`), so a lock change can be tested before its merge, without changing what other branches pull. It only checks the mirror: when the lock didn't change, it makes no call to Docker Hub.

The dev agent image (`datadog/agent-dev`) is not in the image mirror: the run jobs pull it from Docker Hub. The mirror can't mirror it yet, as it pins each image to the digest it had when it was added to `mirror_images.lock.yaml`, while `datadog/agent-dev:master-py3` changes with every commit of the agent.

These libraries can't run in dev mode: alone (`SYSTEM_TESTS_E2E_DEV_MODE`), the pipeline generation fails, alongside the prod leg (`SYSTEM_TESTS_E2E_DEV_LEG`), they only get no dev leg:

* libraries that need GitHub credentials the GitLab jobs don't have: `cpp_httpd`, `cpp_nginx`, `python_lambda` and `nodejs_lambda` (artifacts of GitHub workflows of other repositories), and `c` with a `c` or `auto_inject` target branch (internal repositories)
* libraries without a dev version: `java_otel`, `nodejs_otel`, `python_otel` and `otel_collector`

Both are rejected with `binaries_artifacts` or `binaries_artifact_path`: they give the binaries to test too.

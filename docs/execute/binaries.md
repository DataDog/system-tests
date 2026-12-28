By default, system tests will build a [weblog](../edit/weblog.md) image that ships the latest production version of the specified tracer language library.

But we often want to run system tests against unmerged changes. The general approach is to identify the git commit hash that contains your changes and use this commit hash to download a targeted build of the tracer. Note: ensure that the commit is pushed to a remote branch first, and when taking the commit hash, ensure you use the full hash. You can identify the commit hash using `git log` or from the github UI.


## Agent

* Add a file `agent-image` in `binaries/`. The content must be a valid docker image name containing the datadog agent, like `datadog/agent` or `datadog/agent-dev:master-py3`.
* `SECURITY_SMOKE_OTLP` uses `datadog/agent:latest-full` by default. Set `binaries/agent-image-full` to override it with a full image containing the updated `otel-agent`. Replacing only the standalone `trace-agent` binary does not change bundled DDOT conversion.
* `./utils/scripts/load-binary.sh agent` writes both files: `datadog/agent-dev:master-py3` and `datadog/agent-dev:master-py3-full`. With another `AGENT_TARGET_BRANCH`, it writes only `agent-image`.

To check a DDOT conversion fix, use the same weblog image for both runs and change only `binaries/agent-image-full`. For example, with a Java tracer that exports structured reports over OTLP, run the following against the unfixed and fixed images. `--runxfail` makes a broken carrier an ordinary failure instead of an expected failure:

```bash
./run.sh SECURITY_SMOKE_OTLP --runxfail tests/appsec/smoke_tests/test_security_otlp.py::Test_SecuritySmokeOtlp_Rasp
```

### Building an agent image from a local datadog-agent branch

If your datadog-agent changes are limited to `pkg/trace` or `cmd/trace-agent`, you don't need
to wait for a datadog-agent CI image build (or run the slow, Linux-devcontainer-only
`dda inv agent.hacky-dev-image-build`) to test them. `utils/scripts/build-local-agent-image.sh`
compiles just the trace-agent binary from your local checkout/worktree and overlays it onto a
published agent base image:

```bash
./utils/scripts/build-local-agent-image.sh /path/to/datadog-agent datadog/agent-dev:my-branch
echo datadog/agent-dev:my-branch > binaries/agent-image
./build.sh golang
TEST_LIBRARY=golang ./run.sh DEFAULT
```

Run `./utils/scripts/build-local-agent-image.sh --help` for all options (base image, output
image tag/path via flags or env vars, etc). The script builds the trace-agent with `CGO_ENABLED=1`
(required by the zstd dependency, so it can't cross-compile from macOS with `CGO_ENABLED=0`)
inside a `golang` container matching your Docker host's architecture and your agent checkout's
`.go-version`, and sets version ldflags so the resulting binary reports the same agent version as
the base image (otherwise system-tests' agent-version gating sees a generic `6.0.0`).

To confirm the custom binary is actually running once a scenario has executed:
* `logs_<scenario>/docker/agent/stdout.log` -- TRACE-level log lines show `/src/...` source
  paths, since the binary was compiled inside the script's `/src` mount.
* `logs_<scenario>/docker/agent/image.json` -- shows the image tag that was used.

**Limitation**: only the trace-agent binary is replaced, so this only covers changes inside
`pkg/trace`/`cmd/trace-agent`. For changes elsewhere in datadog-agent, build a full agent image
instead, either with `dda inv agent.hacky-dev-image-build` from a Linux devcontainer, or by using
the CI-built `datadog/agent-dev:<branch>` image from your datadog-agent PR.

## C++ library

* Tracer:
There are two ways for running the C++ library tests with a custom tracer:
1. Create a file `cpp-load-from-git` in `binaries/`. Content examples:
    * `https://github.com/DataDog/dd-trace-cpp@main`
    * `https://github.com/DataDog/dd-trace-cpp@<COMMIT HASH>`
2. Clone the dd-trace-cpp repo inside `binaries`

* Profiling: add a ddprof release tar to the binaries folder. Call the `install_ddprof`.

## C++ Kong library (cpp_kong)

There are three ways to run system-tests with a custom Kong plugin:

1. Place a `kong-plugin-ddtrace*.rock` file (`.src.rock` artifact from CI) in `binaries/`. The build will extract the source files from the rock package.
2. Clone the kong-plugin-ddtrace repo inside `binaries/`:
    ```bash
    cd binaries && git clone https://github.com/DataDog/kong-plugin-ddtrace.git
    ```
3. Use `load-binary.sh` to download the latest CI artifact automatically:
    ```bash
    ./utils/scripts/load-binary.sh cpp_kong
    ```

To test with a custom dd-trace-cpp C binding, you can additionally:
* Create a file `cpp-load-from-git` in `binaries/` (e.g. `https://github.com/DataDog/dd-trace-cpp@main`)
* Clone dd-trace-cpp inside `binaries/`
* Place a pre-built `libdd_trace_c.so` in `binaries/`

## .Net library

* Add a file `datadog-dotnet-apm-<VERSION>.tar.gz` in `binaries/`. `<VERSION>` must be a valid version number.
  * One way to get that file is from an Azure pipeline (either a recent one from master if the changes you want to test were merged recently, or the one from your PR if it's open)
<img width="1318" alt="Screenshot 2024-03-04 at 14 13 57" src="https://github.com/DataDog/system-tests/assets/1932410/de78860a-5a48-42a0-98cc-85da5613f645">
<img width="558" alt="Screenshot 2024-03-04 at 14 17 09" src="https://github.com/DataDog/system-tests/assets/1932410/934aa4e2-c8a9-4aea-804b-c222d2e51e93">


## Golang library

Create a file `golang-load-from-go-get` under the `binaries` directory that specifies the target build. The content of this file will be installed by the weblog or parametric app via `go get` when the test image is built.

* Content example:
    * `github.com/DataDog/dd-trace-go/v2@main` Test the main branch
    * `github.com/DataDog/dd-trace-go/v2@v2.0.0` Test the 2.0.0 release
    * `github.com/DataDog/dd-trace-go/v2@<commit_hash>` Test un-merged changes

To change Orchestrion version, create a file `orchestrion-load-from-go-get` under the `binaries` directory that specifies the target build. The content of this file will be installed by the weblog or parametric app via `go get` when the test image is built.
* Content example:
    * `github.com/DataDog/orchestrion@latest` Test the latest release
    * `github.com/DataDog/orchestrion@v1.1.0` Test the 1.1.0 release
    * `github.com/DataDog/orchestrion@<commit_hash>` Test un-merged changes

The `envoy`, `haproxy` and `apim` weblogs test a processor image built by dd-trace-go, the released `:latest` image by default. To test another one, write its name in `golang-service-extensions-callout-image`, `golang-haproxy-spoa-image` or `golang-apim-callout-image` under `binaries`, or add a `docker save` archive of it, with a `.tar` suffix (e.g. `binaries/golang-haproxy-spoa-image.tar`): it's loaded instead of pulled, so it doesn't need to be in a registry, and wins over the name file.

## Java library

Follow these steps to run tests with a custom Java Tracer version:

To run a custom Tracer version from a local branch:

1. Clone the repo and checkout to the branch you'd like to test:
```bash
git clone git@github.com:DataDog/dd-trace-java.git
cd dd-trace-java
```
By default you will be on the `master` branch, but if you'd like to run system-tests on the changes you made to your local branch, `git checkout` to that branch before proceeding.

2. Build Java Tracer artifacts
```
./gradlew :dd-java-agent:shadowJar :dd-trace-api:jar :dd-openfeature:jar
```

3. Copy the artifacts into the `system-tests/binaries/` folder:
  * The Java tracer agent artifact `dd-java-agent-*.jar` from `dd-java-agent/build/libs/`
  * Its public API `dd-trace-api-*.jar` from `dd-trace-api/build/libs/` (optional)
  * The OpenFeature provider `dd-openfeature-*.jar` from `dd-openfeature/build/libs/`

Do not copy sources or Javadoc JARs. Some older SDK revisions build the provider with
`:products:feature-flagging:feature-flagging-api:jar`, in
`products/feature-flagging/feature-flagging-api/build/libs/`.

The OpenFeature provider must have the same version as the agent. For the weblogs and the parametric application
that use it (`spring-boot` and its variants, `parametric`), either `dd-java-agent` and `dd-openfeature` are both in
`binaries/`, or none of them: then, the latest agent release and the `dd-openfeature` release of the same version
are used. If only one of them is present, the build fails. The development artifact loader downloads both
`dd-java-agent.jar` and `dd-openfeature.jar` from the same SDK branch.

4. Build your selected weblog:

```shell
./build.sh java [--weblog-variant spring-boot]
```

5. Run tests from the `system-tests` folder:

```bash
TEST_LIBRARY=java ./run.sh test_span_sampling.py::test_single_rule_match_span_sampling_sss001
```

To run a custom tracer version from a remote branch:

1. Find your remote branch on Github and navigate to the `ci/circleci: build_lib` test.
2. Open the details of the test in CircleCi and click on the `Artifacts` tab.
3. Download the `libs/dd-java-agent-*-SNAPSHOT.jar` and `libs/dd-trace-api-*-SNAPSHOT.jar` and move them into the `system-tests/binaries/` folder.
4. Follow Step 4 from above to run the Parametric tests.

Follow these steps to run the OpenTelemetry drop-in test with a custom drop-in version:

1. Download the custom version from https://repo1.maven.org/maven2/io/opentelemetry/javaagent/instrumentation/opentelemetry-javaagent-r2dbc-1.0/
2. Copy the downloaded `opentelemetry-javaagent-r2dbc-1.0-{version}.jar` into the `system-tests/binaries/` folder

Then run the OpenTelemetry drop-in test from the repo root folder:

- `./build.sh java`
- `TEST_LIBRARY=java ./run.sh INTEGRATIONS -k Test_Otel_Drop_In`

## Node.js library

There are three ways to run system-tests with a custom node tracer.

1. Using a custom tracer existing in a remote branch.
    - Create a file `nodejs-load-from-npm` in `binaries/`
    - In the file, add the path to the branch of the custom tracer. The content will be installed by npm install.
    - Content Examples:
      - `DataDog/dd-trace-js#master`
      - `DataDog/dd-trace-js#<commit-hash>`
    - Run any scenario normally with `./build.sh nodejs` and `./run.sh` and your remote changes will be in effect
2. Using a custom tracer existing in a local branch.
    - Create a file `nodejs-load-from-local` in `binaries/`
    - In the file, add the relative path to the `dd-trace-js` repo.
    - Content Examples:
      - If the `dd-trace-js` repo is in the same directory as the `system-tests` repo, add `../dd-trace-js` to the file.
    - This method will disable installing with npm install dd-trace and will instead get the content of the file, and use it as a location of the `dd-trace-js` repo and then mount it as a volume and npm link to it. This also removes the need to rebuild the weblog image since the code is mounted at runtime.
3. Cloning a custom tracer in `binaries`
    - Clone the `dd-trace-js` repo inside `binaries`.
    - Checkout the remote branch with the custom tracer in the `dd-trace-js` repo that was just cloned.
    - Run any scenario normally with `./build.sh nodejs` and `./run.sh` and your remote changes will be in effect

## PHP library

- Place `datadog-setup.php` and `dd-library-php-[X.Y.Z+commitsha]-*-linux-gnu.tar.gz` in `/binaries` folder
  - You can download the `.tar.gz` from the `package extension: [arm64, aarch64-unknown-linux-gnu]` (or the `amd64` if you're not on ARM) job artifacts (from the `package-trigger` sub-pipeline of dd-trace-php's `gitlab.ddbuild.io`), from a CI run of your branch.
    - **Via the browser:** open the pipeline for your branch, drill into the `package-trigger`
      child pipeline, open the `package extension: [...]` job, and download its artifacts.
    - **Via `glab` (for agents/CLI use):** the one-liners `glab ci artifact`/`glab job artifact`
      only search the *top-level* pipeline's jobs, so they never find `package extension: [...]`
      (it lives in the `package-trigger` **child** pipeline) — they just hang instead of failing
      fast. Walk the GitLab API by hand instead (project is `DataDog/apm-reliability/dd-trace-php`,
      project ID `355`; see [GitLab CLI setup](../ai/ai-tools-integration-guide.md#gitlab-cli-glab)).
      These calls must target `gitlab.ddbuild.io` explicitly via `--hostname`, since `glab`'s
      default host may point elsewhere:
      ```bash
      # 1. Find the top-level pipeline for your commit
      glab api --hostname gitlab.ddbuild.io "/projects/355/pipelines?sha=<commit-sha>"

      # 2. List that pipeline's trigger bridges, find package-trigger's downstream_pipeline.id
      glab api --hostname gitlab.ddbuild.io "/projects/355/pipelines/<pipeline-id>/bridges"

      # 3. Find the job's numeric id in that child pipeline (paginate with &page=N if needed)
      glab api --hostname gitlab.ddbuild.io "/projects/355/pipelines/<child-pipeline-id>/jobs?per_page=100"

      # 4. Download the job's artifacts zip (large; can take a few minutes). `--output` selects
      # glab's own response format (json/ndjson), not a file path, so redirect stdout instead.
      glab api --hostname gitlab.ddbuild.io "/projects/355/jobs/<job-id>/artifacts" > artifacts.zip

      # 5. Pull out just the tarball you need, matching your host/container architecture
      # (<arch> is aarch64 or x86_64, matching `uname -m` inside the PHP weblog container)
      unzip -p artifacts.zip "packages/dd-library-php-<version>-<arch>-linux-gnu.tar.gz" \
        > binaries/dd-library-php-<version>-<arch>-linux-gnu.tar.gz
      ```
  - The `datadog-setup.php` can be copied from the dd-trace-php repository root.

Then run the tests from the repo root folder:

- `./build.sh -i runner`
- `TEST_LIBRARY=php ./run.sh PARAMETRIC` or `TEST_LIBRARY=php ./run.sh PARAMETRIC -k <my_test>`

> :warning: **If you are seeing DNS resolution issues when running the tests locally**, add the following config to the Docker daemon:

```json
  "dns-opts": [
    "single-request"
  ],
```

> :note: **Keep `binaries/` clean between runs**
> Only one PHP tarball should be present in `binaries/` at a time — a stale one left over from an earlier test causes `install_ddtrace.sh`'s "multiple dd-library-php tarballs found" error.
> This can also happen even when `binaries/` on the host is clean: the PHP base image (`apache-mod.base.Dockerfile`, tagged e.g. `datadog/system-tests:apache-mod-8.2.base-v1`) bakes in whatever was in `binaries/` at the time it was built, and it's only rebuilt if the tag is missing locally.
> If a stale tarball was baked into the base image, every later build adds a second tarball on top of it. Fix by removing the base image and letting it rebuild:
> - `docker rmi datadog/system-tests:<variant>.base-v1`

## Python library

Use one of the four options:

- Add a `.tar.gz` or a `.whl` file in `binaries`, pip will install it
  - Wheels of other packages (for example an unreleased `ddtrace_native-*.whl`) can be put next to the `ddtrace` wheel: pip installs them as dependencies of `ddtrace` instead of searching PyPI
- Add a `python-load-from-pip` file in `binaries`, its content will be sent to `pip install`
- Add a `python-load-from-s3` file in `binaries`, with a dd-trace-py commit ID or branch inside, the corresponding wheel will be loaded from S3
- Clone the dd-trace-py repo inside `binaries`: `cd binaries && git clone https://github.com/DataDog/dd-trace-py.git`

For fast local development (for `PARAMETRIC`, `INTEGRATION_FRAMEWORKS`, otel and end-to-end scenarios):
- **Prerequisites (for most use cases, a one-time setup)**: Make sure the native extensions are built for the Python version being used by the scenario you are running. For example, the `PARAMETRIC` and `INTEGRATION_FRAMEWORKS` scenarios require Python 3.11.14 from the `python:3.11-slim` image.
  - If they are not available (for example, if `ddtrace/internal/_encoding.cpython-311-aarch64-linux-gnu.so` does not exist), you will need to build them.
  - Ensure Docker is running. In `dd-trace-py`, run `scripts/ddtest` to start up a shell which is based off of the `testrunner` image.
  - Run `pyenv local [PYTHON_VERSION] && pip install -e .` to install the dd-trace-py package in development mode, which will build the native extensions. You need to replace `[PYTHON_VERSION]` with the appropriate version for the weblog you want to run (for example `3.11` for flask-poc). The required version can be found in the base image docker file of the weblog.
  - Verify the native extensions are built by checking for the existence of `ddtrace/internal/_encoding.cpython-311-aarch64-linux-gnu.so`.
  - For any of these steps, swap out the Python version used/checked and the architecture (e.g. `aarch64-linux-gnu` or `x86_64-linux-gnu`) as needed.
- Add a `python-load-from-local` file in `binaries`, with its contents being the relative path to the dd-trace-py repo on your machine
- Build and run system-tests as normal. The scenarios will add a volume mount for the dd-trace-py repo from the relative path in the `python-load-from-local` file, and also add it to the PYTHONPATH environment variable for the client container.


## Ruby library

You have two ways to run system-tests with a custom Ruby Tracer version:

1. Create `ruby-load-from-bundle-add` in `binaries` directory with the content that should be added to `Gemfile`. Content example:
  * `gem 'datadog', git: 'https://github.com/Datadog/dd-trace-rb', branch: 'master', require: 'datadog/auto_instrument'`. To point to a specific branch, replace `branch: 'master'` with `branch: '<your-branch>'`. If you want to point to a specific commit, delete the `branch: 'master'` entry and replace it with `ref: '<commit-hash>'`.
2. Clone the dd-trace-rb repo inside `binaries` and checkout the branch that you want to test against.

You can also use `utils/scripts/watch.sh` script to sync your local `dd-trace-rb` repo into the `binaries` folder:

```bash
./utils/scripts/watch.sh /path/to/dd-trace-rb
```

## Rust library

You have two ways to run system-tests with a custom Rust Tracer version:

1. Create `rust-load-from-git` in `binaries` directory with the name of the branch or the ref you want to test.
2. Clone the dd-trace-rs repo inside `binaries` and checkout the branch that you want to test against.

*__Note__: You cannot have `rust-load-from-git` and `dd-trace-rs` folder at the same time, else the build will fail with exit code `128`.*

You can also use `utils/scripts/watch.sh` script to sync your local `dd-trace-rs` repo into the `binaries` folder:

```bash
./utils/scripts/watch.sh /path/to/dd-trace-rs
```

## WAF rule set

* copy a file `waf_rule_set` in `binaries/`

#### After Testing with a Custom Tracer:
Most of the ways to run system-tests with a custom tracer version involve modifying the binaries directory. Modifying the binaries will alter the tracer version used across your local computer. Once you're done testing with the custom tracer, ensure you **remove** it. For example for Python:
```bash
rm -rf binaries/python-load-from-pip
```

----

Hint for components who allows to have the repo in `binaries`, use the command `mount --bind src dst` to mount your local repo => any build of system tests will uses it.

## Change Log

All notable changes to this project will be documented in this file.

### 2026-12 (162 PR merged)

* 2026-12-04 [[APMSP-2703] Replace format.sh with a parallel Python step runner](https://github.com/DataDog/system-tests/pull/8765) by @nccatoni
* 2026-12-02 [Add an opt-in dev mode to the GitLab end-to-end pipeline](https://github.com/DataDog/system-tests/pull/8624) by @nccatoni


### 2026-11 (240 PR merged)

* 2026-11-25 [Forbid utils from importing tests with import-linter](https://github.com/DataDog/system-tests/pull/8678) by @nccatoni
* 2026-11-18 [[k8s] Run K8S_LIB_INJECTION_OPERATOR on the mocked backend with kind](https://github.com/DataDog/system-tests/pull/8551) by @nccatoni
* 2026-11-17 [[docker ssi] Store base images in one repository, tagged by content hash](https://github.com/DataDog/system-tests/pull/8530) by @robertomonteromiguel
* 2026-11-17 [Add Node.js 24 and 25 and Python 3.15 to Docker SSI](https://github.com/DataDog/system-tests/pull/8504) by @robertomonteromiguel
* 2026-11-12 [Mine merged pull requests to propose review-rule changes](https://github.com/DataDog/system-tests/pull/8442) by @robertomonteromiguel
* 2026-11-10 [Add a quick start for all SSI test suites](https://github.com/DataDog/system-tests/pull/8433) by @robertomonteromiguel
* 2026-11-11 [Require every GitLab job in the merge gate](https://github.com/DataDog/system-tests/pull/8431) by @robertomonteromiguel
* 2026-11-09 [[java] Use a base image for vertx3 maven dependencies](https://github.com/DataDog/system-tests/pull/8413) by @cbeauchesne
* 2026-11-18 [Add options to the e2e gitlab pipelines to run more than one scenario per job](https://github.com/DataDog/system-tests/pull/8406) by @nccatoni
* 2026-11-10 [Send SSI wizard usage logs to Datadog](https://github.com/DataDog/system-tests/pull/8405) by @robertomonteromiguel
* 2026-11-09 [Use CSI injection for K8s SSI tests](https://github.com/DataDog/system-tests/pull/8397) by @robertomonteromiguel
* 2026-11-09 [Select GitLab SSI languages from changed files](https://github.com/DataDog/system-tests/pull/8386) by @robertomonteromiguel
* 2026-11-04 [Add .NET 9 and 10 to Docker SSI](https://github.com/DataDog/system-tests/pull/8339) by @robertomonteromiguel
* 2026-11-04 [Add PHP 8.4 and 8.5 to Docker SSI](https://github.com/DataDog/system-tests/pull/8338) by @robertomonteromiguel
* 2026-11-05 [Add Node.js 26 to Docker SSI](https://github.com/DataDog/system-tests/pull/8337) by @robertomonteromiguel
* 2026-11-04 [Add Python 3.13 and 3.14 to Docker SSI](https://github.com/DataDog/system-tests/pull/8336) by @robertomonteromiguel
* 2026-11-04 [Add Java 25, 26, and 27 to Docker SSI](https://github.com/DataDog/system-tests/pull/8335) by @robertomonteromiguel
* 2026-11-05 [Add system-tests review skill and repository-specific lenses](https://github.com/DataDog/system-tests/pull/8278) by @robertomonteromiguel
* 2026-11-02 [Mocked backend for SSI](https://github.com/DataDog/system-tests/pull/8071) by @nccatoni


### 2026-10 (237 PR merged)

* 2026-10-30 [Collect HotSpot hs_err logs from Java AWS SSI weblogs](https://github.com/DataDog/system-tests/pull/8249) by @robertomonteromiguel
* 2026-10-29 [Gitlba e2e: let's the user select a list of scenarios to run for each weblogs](https://github.com/DataDog/system-tests/pull/8225) by @nccatoni
* 2026-10-29 [Shorten K8s lib injection GitLab job names](https://github.com/DataDog/system-tests/pull/8195) by @robertomonteromiguel
* 2026-10-26 [Install Docker SSI Node.js dependencies from Depot](https://github.com/DataDog/system-tests/pull/8181) by @robertomonteromiguel
* 2026-10-26 [Fail Docker SSI when the installer leaves the tracer uninstalled](https://github.com/DataDog/system-tests/pull/8176) by @robertomonteromiguel
* 2026-10-26 [Install AWS SSI Node.js dependencies from Depot](https://github.com/DataDog/system-tests/pull/8175) by @robertomonteromiguel
* 2026-10-30 [PHP parametric base image](https://github.com/DataDog/system-tests/pull/8172) by @nccatoni
* 2026-10-26 [Install Docker SSI Python dependencies from Depot](https://github.com/DataDog/system-tests/pull/8171) by @robertomonteromiguel
* 2026-10-26 [Improve CI time : Each scenario is defined in its own module, so the CI stayed limited to it when modified](https://github.com/DataDog/system-tests/pull/8165) by @cbeauchesne
* 2026-10-23 [Use the Depot Maven mirror for Docker SSI Java builds](https://github.com/DataDog/system-tests/pull/8148) by @robertomonteromiguel
* 2026-10-22 [Unify FFE and Mocked backend](https://github.com/DataDog/system-tests/pull/8143) by @cbeauchesne
* 2026-10-22 [AWS SSI: fix CentOS 7 Docker install](https://github.com/DataDog/system-tests/pull/8136) by @robertomonteromiguel
* 2026-10-22 [Harden AWS SSI multicontainer startup](https://github.com/DataDog/system-tests/pull/8134) by @robertomonteromiguel
* 2026-10-19 [AWS SSI: Validate every new cache AMI and delete stale images](https://github.com/DataDog/system-tests/pull/8073) by @robertomonteromiguel
* 2026-10-16 [AWS SSI: Validate a new cache AMI before promoting it](https://github.com/DataDog/system-tests/pull/8065) by @robertomonteromiguel
* 2026-10-21 [Multi arch support for base images](https://github.com/DataDog/system-tests/pull/8028) by @nccatoni
* 2026-10-16 [Migrate SSI CI secrets from AWS SSM to Vault](https://github.com/DataDog/system-tests/pull/7993) by @robertomonteromiguel
* 2026-10-06 [Old images from are no longer retained in the image mirroring list.](https://github.com/DataDog/system-tests/pull/7942) by @nccatoni
* 2026-10-05 [Deprecate OTEL_COLLECTOR_E2E scenario](https://github.com/DataDog/system-tests/pull/7941) by @cbeauchesne
* 2026-10-05 [Stop merging when targetting non main system-tests ref](https://github.com/DataDog/system-tests/pull/7874) by @nccatoni


### 2026-09 (138 PR merged)

* 2026-09-30 [Switching easy win auto merge from opt in to opt out](https://github.com/DataDog/system-tests/pull/7865) by @nccatoni
* 2026-09-28 [Remove any calls to public.ecr.aws on critical path for python lambda](https://github.com/DataDog/system-tests/pull/7838) by @cbeauchesne
* 2026-09-25 [Unify ffe and v2 backend](https://github.com/DataDog/system-tests/pull/7814) by @cbeauchesne
* 2026-09-22 [Automate SSI Agent updates](https://github.com/DataDog/system-tests/pull/7719) by @nccatoni
* 2026-09-09 [Introduce Mocked Backend V2](https://github.com/DataDog/system-tests/pull/7668) by @cbeauchesne
* 2026-09-25 [Import restrictions on test modules](https://github.com/DataDog/system-tests/pull/7408) by @nccatoni
* 2026-09-14 [Reliable and automated base image build process](https://github.com/DataDog/system-tests/pull/7270) by @nccatoni


### 2026-08 (113 PR merged)

* 2026-08-24 [chore: add system-tests-reviewers to CODEOWNERS](https://github.com/DataDog/system-tests/pull/7564) by @brettlangdon
* 2026-08-12 [Ew auto merge per team lang](https://github.com/DataDog/system-tests/pull/7475) by @nccatoni


### 2026-07 (143 PR merged)

* 2026-07-01 [feat: add per-weblog metadata to control CI build requirement](https://github.com/DataDog/system-tests/pull/7130) by @rochdev
* 2026-07-03 [Gitlab pipeline for End to End and parametric scenarios](https://github.com/DataDog/system-tests/pull/6651) by @nccatoni


### 2026-06 (123 PR merged)

* 2026-06-05 [[ruby] Add new Ruby-lang weblog `ruby_lambda`](https://github.com/DataDog/system-tests/pull/7065) by @Strech
* 2026-06-01 [SSI GitLab Test Optimization](https://github.com/DataDog/system-tests/pull/6966) by @robertomonteromiguel


### 2026-05 (142 PR merged)

* 2026-05-20 [SSI: Pin agent version to 7.78.4](https://github.com/DataDog/system-tests/pull/6984) by @robertomonteromiguel
* 2026-05-26 [SSI: Print the content fo the log folder to collapsible section](https://github.com/DataDog/system-tests/pull/6975) by @robertomonteromiguel
* 2026-05-12 [Improve performances by reducing RC poll interval on all E2E scenarios on python and node.js](https://github.com/DataDog/system-tests/pull/6879) by @rochdev
* 2026-05-07 [Add PHP apache base images](https://github.com/DataDog/system-tests/pull/6874) by @cbeauchesne


### 2026-04 (113 PR merged)

* 2026-04-23 [feat(features): resolve test owner to per-repo sub-team in CI](https://github.com/DataDog/system-tests/pull/6796) by @cbeauchesne
* 2026-04-21 [Automatically close stale PRs](https://github.com/DataDog/system-tests/pull/6783) by @cbeauchesne
* 2026-04-21 [Check that declared version are not ahead of tested version in dev mode](https://github.com/DataDog/system-tests/pull/6774) by @cbeauchesne
* 2026-04-13 [Intercept HTTPS CONNECT tunnels in mocked backend mode](https://github.com/DataDog/system-tests/pull/6725) by @cbeauchesne


### 2026-03 (196 PR merged)

* 2026-03-19 [Deprecate force_skip argument](https://github.com/DataDog/system-tests/pull/6515) by @cbeauchesne
* 2026-03-23 [Support multiple lang-branch overrides in PR title](https://github.com/DataDog/system-tests/pull/6468) by @bm1549
* 2026-03-05 [revamp: use a classic test for schema validation](https://github.com/DataDog/system-tests/pull/6437) by @cbeauchesne
* 2026-03-02 [AI devx tools](https://github.com/DataDog/system-tests/pull/6391) by @robertomonteromiguel
* 2026-03-09 [Centralized constant handling: list of all components grouped by use case](https://github.com/DataDog/system-tests/pull/6359) by @nccatoni
* 2026-03-10 [README improvement and restructuration of the documentation](https://github.com/DataDog/system-tests/pull/6290) by @nccatoni


### 2026-02 (156 PR merged)

* 2026-02-26 [Adding the datadog mcp to system-tests cursor configuration](https://github.com/DataDog/system-tests/pull/6380) by @nccatoni
* 2026-02-23 [Support v1 trace format from libraries](https://github.com/DataDog/system-tests/pull/6360) by @cbeauchesne and @ajgajg1134
* 2026-02-19 [[ruby] Use dd-trace-rb version as it is in the library](https://github.com/DataDog/system-tests/pull/6340) by @p-datadog
* 2026-02-10 [codex: pr review rules](https://github.com/DataDog/system-tests/pull/6246) by @robertomonteromiguel
* 2026-02-06 [Activate ANN001 format rules (typings) on K8s utils](https://github.com/DataDog/system-tests/pull/6231) by @robertomonteromiguel
* 2026-02-02 [Update K8s Components github workflow](https://github.com/DataDog/system-tests/pull/6157) by @robertomonteromiguel
* 2026-02-06 [[APMSP-2608] Introduce weblog infra abstraction](https://github.com/DataDog/system-tests/pull/6154) by @cbeauchesne


### 2026-01 (184 PR merged)

* 2026-01-30 [Adds library branch selector in debug harness](https://github.com/DataDog/system-tests/pull/6159) by @cbeauchesne
* 2026-01-27 [AWS SSI: Better exception handler](https://github.com/DataDog/system-tests/pull/6120) by @robertomonteromiguel
* 2026-01-26 [refactor(parametric): implement version-aware RC capability definitions](https://github.com/DataDog/system-tests/pull/6100) by @watson
* 2026-01-29 [Add two new decorators to replace the force skip option](https://github.com/DataDog/system-tests/pull/6091) by @nccatoni
* 2026-01-30 [python: add tornado weblog](https://github.com/DataDog/system-tests/pull/6079) by @florentinl
* 2026-01-21 [Pushing system-tests CI executions to Test Optim  on DataDog prod](https://github.com/DataDog/system-tests/pull/6075) by @nccatoni
* 2026-01-19 [python: improved local development experience for scenarios with a python weblog](https://github.com/DataDog/system-tests/pull/6035) by @florentinl
* 2026-01-27 [[envoy / haproxy] Create new components manifests](https://github.com/DataDog/system-tests/pull/6024) by @e-n-0
* 2026-01-12 [Allow code editors to collect tests](https://github.com/DataDog/system-tests/pull/5997) by @florentinl
* 2026-01-07 [New AWs Account for local develpment](https://github.com/DataDog/system-tests/pull/5913) by @robertomonteromiguel
* 2026-01-28 [K8s: Add cluster agent dev into the job matrix](https://github.com/DataDog/system-tests/pull/5881) by @robertomonteromiguel
* 2026-01-02 [Test auto activation migration](https://github.com/DataDog/system-tests/pull/5740) by @nccatoni


### 2025-12 (109 PR merged)

* 2025-12-30 [allows list of weblogs in weblog declaration keys](https://github.com/DataDog/system-tests/pull/5919) by @christophe-papazian
* 2025-12-18 [Auto sort for manifest files](https://github.com/DataDog/system-tests/pull/5883) by @nccatoni
* 2025-12-16 [Auto complete based on schema for yaml-language-server](https://github.com/DataDog/system-tests/pull/5880) by @nccatoni
* 2025-12-04 [Allow parametric test to set agent env](https://github.com/DataDog/system-tests/pull/5820) by @cbeauchesne
* 2025-12-09 [Manifests migration](https://github.com/DataDog/system-tests/pull/5575) by @nccatoni


### 2025-11 (122 PR merged)

* 2025-11-26 [Clean API to control mocked behavior on proxy](https://github.com/DataDog/system-tests/pull/5775) by @cbeauchesne
* 2025-11-21 [Simplify PARAMETRIC TestClient API](https://github.com/DataDog/system-tests/pull/5753) by @cbeauchesne
* 2025-11-26 [Add OpenAI LLM Observability Tests](https://github.com/DataDog/system-tests/pull/5727) by @sabrenner
* 2025-11-05 [Pushing to test optimization](https://github.com/DataDog/system-tests/pull/5663) by @nccatoni
* 2025-11-04 [Activate ANN001 on all endtoend and parametric scenarios](https://github.com/DataDog/system-tests/pull/5661) by @cbeauchesne
* 2025-11-13 [expand openai integration frameworks tests](https://github.com/DataDog/system-tests/pull/5632) by @sabrenner


### 2025-10 (207 PR merged)

* 2025-10-24 [Allow running php system tests with self-compiled artifact](https://github.com/DataDog/system-tests/pull/5586) by @bwoebi
* 2025-10-21 [Clarification of interface.validate API](https://github.com/DataDog/system-tests/pull/5558) by @cbeauchesne
* 2025-10-21 [Automatic changelog generation](https://github.com/DataDog/system-tests/pull/5540) by @nccatoni
* 2025-10-15 [SSI: Allow use the installer from binaries](https://github.com/DataDog/system-tests/pull/5485) by @robertomonteromiguel
* 2025-10-10 [AWS SSI: Allow to use a custom library version for each language](https://github.com/DataDog/system-tests/pull/5470) by @robertomonteromiguel
* 2025-10-01 [Set good owners (agent, ASM, SDK)](https://github.com/DataDog/system-tests/pull/5391) by @cbeauchesne
* 2025-10-02 [Display code owners of modified files in a PR comment](https://github.com/DataDog/system-tests/pull/5314) by @avara1986
* 2025-10-10 [Add Open Telemetry Collector // Postgres Tests](https://github.com/DataDog/system-tests/pull/5254) by @wantsui


### 2025-09 (171 PR merged)

* 2025-09-15 [Report code owners in junit/test optimization](https://github.com/DataDog/system-tests/pull/5252) by @cbeauchesne
* 2025-09-23 [Automatic easy win activation script](https://github.com/DataDog/system-tests/pull/5247) by @nccatoni
* 2025-09-10 [Reduce parametric logs verbosity](https://github.com/DataDog/system-tests/pull/5228) by @nccatoni
* 2025-09-02 [Add debugger harness to allow on demand flake reproduction](https://github.com/DataDog/system-tests/pull/5183) by @cbeauchesne
* 2025-09-19 [feat: add haproxy stream_processing_offload system tests](https://github.com/DataDog/system-tests/pull/5125) by @e-n-0
* 2025-09-22 [Add scenario deduplication validation with test_minimal_number_of_scenarios](https://github.com/DataDog/system-tests/pull/5090) by @jandro996


### 2025-08 (120 PR merged)

* 2025-08-28 [Using prebuilt wheel for dd-trace-py](https://github.com/DataDog/system-tests/pull/5146) by @nccatoni
* 2025-08-25 [Do not run any scenario/libraries if only documentation is modified.](https://github.com/DataDog/system-tests/pull/5121) by @nccatoni
* 2025-08-28 [Add initial support for v1.0 traces endpoint](https://github.com/DataDog/system-tests/pull/5118) by @ajgajg1134
* 2025-08-07 [Add the dimension of feature owner](https://github.com/DataDog/system-tests/pull/5039) by @cbeauchesne
* 2025-08-06 [Add force-execute input in official workflow](https://github.com/DataDog/system-tests/pull/5032) by @cbeauchesne
* 2025-08-20 [[python_lambda] Add scenario for testing the python tracer for AWS Lambda](https://github.com/DataDog/system-tests/pull/4891) by @florentinl


### 2025-07 (112 PR merged)

* 2025-07-29 [[ruby] Remove excessive Rails versions](https://github.com/DataDog/system-tests/pull/4954) by @Strech
* 2025-07-02 [Allow to use a subset of weblog in official workflow](https://github.com/DataDog/system-tests/pull/4885) by @cbeauchesne
* 2025-07-18 [K8s injector dev first scenario](https://github.com/DataDog/system-tests/pull/4692) by @robertomonteromiguel


### 2025-06 (128 PR merged)

* 2025-06-26 [Check that all declared production version exists for java](https://github.com/DataDog/system-tests/pull/4840) by @cbeauchesne
* 2025-06-25 [Implement AI Testing Framework and Specialized Prompts](https://github.com/DataDog/system-tests/pull/4815) by @robertomonteromiguel
* 2025-06-16 [Use the bare agent image in end-to-end scenario](https://github.com/DataDog/system-tests/pull/4771) by @cbeauchesne
* 2025-06-12 [Add optional inputs ref for system-tests.yml](https://github.com/DataDog/system-tests/pull/4750) by @TonyCTHsu
* 2025-06-09 [Robertomonteromiguel/cursor copilot endtoend scenarios](https://github.com/DataDog/system-tests/pull/4722) by @robertomonteromiguel
* 2025-06-04 [Test that tracer version is reported as semver to RC](https://github.com/DataDog/system-tests/pull/4712) by @smola
* 2025-06-11 [[Nodejs] init fastify weblog](https://github.com/DataDog/system-tests/pull/4708) by @IlyasShabi
* 2025-06-03 [Robertomonteromiguel/GitHub copilot and docs](https://github.com/DataDog/system-tests/pull/4665) by @robertomonteromiguel


### 2025-05 (110 PR merged)

* 2025-05-27 [add a script that adds a label on tickets referenced in system-tests](https://github.com/DataDog/system-tests/pull/4697) by @cbeauchesne
* 2025-05-22 [Allow parametric tests to run against an arbitrary system-tests ref](https://github.com/DataDog/system-tests/pull/4685) by @cbeauchesne
* 2025-05-21 [do not require ca-certificate for agent image #4676](https://github.com/DataDog/system-tests/pull/4677) by @cbeauchesne
* 2025-05-05 [Use ensure-ci-success for all-green gatekeeper](https://github.com/DataDog/system-tests/pull/4573) by @cbeauchesne
* 2025-05-09 [ssi: track ssi configurations via telemetry](https://github.com/DataDog/system-tests/pull/4543) by @mabdinur


### 2025-04 (137 PR merged)

* 2025-04-22 [Add an option to exclude some scenarios in system-tests.yml](https://github.com/DataDog/system-tests/pull/4546) by @cbeauchesne
* 2025-04-04 [Introduce a way to add extra argument to library cmd on parametric scenario](https://github.com/DataDog/system-tests/pull/4470) by @cbeauchesne


### 2025-03 (175 PR merged)

* 2025-03-28 [Add core dump on PHP weblogs](https://github.com/DataDog/system-tests/pull/4411) by @cbeauchesne
* 2025-03-24 [Create cpp_nginx library](https://github.com/DataDog/system-tests/pull/4371) by @cbeauchesne
* 2025-03-20 [onboarding: force the apm instrumentation after install the installer.](https://github.com/DataDog/system-tests/pull/4350) by @robertomonteromiguel
* 2025-03-30 [retry npm install when it fails](https://github.com/DataDog/system-tests/pull/4334) by @rochdev
* 2025-03-18 [Add library cpp_httpd](https://github.com/DataDog/system-tests/pull/4328) by @cbeauchesne
* 2025-03-18 [Allow manifest to declare skips on entire folder](https://github.com/DataDog/system-tests/pull/4325) by @cbeauchesne
* 2025-03-19 [Add order checking to format.sh](https://github.com/DataDog/system-tests/pull/4320) by @bm1549
* 2025-03-10 [support for TARGET_BRANCH load_binary.sh golang](https://github.com/DataDog/system-tests/pull/4236) by @eliottness
* 2025-03-12 [Add parallel mode in CI #4035](https://github.com/DataDog/system-tests/pull/4158) by @cbeauchesne
* 2025-03-04 [Onboarding: gitlab ci](https://github.com/DataDog/system-tests/pull/4132) by @robertomonteromiguel


### 2025-02 (236 PR merged)

* 2025-02-12 [Add yamlfmt + yamllint](https://github.com/DataDog/system-tests/pull/4077) by @bm1549
* 2025-02-10 Green CI policy by @cbeauchesne
* 2025-02-04 [Extend mypy to full project](https://github.com/DataDog/system-tests/pull/3963) by @cbeauchesned
* SSI:
  * Implement retry policies on Gitlab pipeline with the aim of reducing flakiness
  * Improvements in exception handling and messages displayed to the end user
  * Enable all new vm distros and report to feature parity dashboard

### 2025-01 (179 PR merged)

* 2025-01-20 [Deserialize JSON in multipart](https://github.com/DataDog/system-tests/pull/3854) by @cbeauchesne
* 2025-01-14 [[python] add new python weblog: django-py3.13](https://github.com/DataDog/system-tests/pull/3798) by @christophe-papazian
* 2025-01-09 [Removes CircleCI job](https://github.com/DataDog/system-tests/pull/3792) by @cbeauchesne
* 2025-01-03 [Add an option that skip all tests if scenario contains only xfail/skip](https://github.com/DataDog/system-tests/pull/3768) by @cbeauchesne
* 2025-01-27 [Try to get TARGET_BRANCH from PR's title](https://github.com/DataDog/system-tests/pull/3675) by @iunanua
* 2025-01-30 [[golang] new orchestrion go weblog](https://github.com/DataDog/system-tests/pull/3555) by @eliottness
* 2025-01-16 [Add tests for Service Extension (Envoy External Processing)](https://github.com/DataDog/system-tests/pull/3377) by @e-n-0

### 2024-12 (138 PR merged)

* 2024-12-31 [Allow a class to declare several scenarios](https://github.com/DataDog/system-tests/pull/3757) by @cbeauchesne
* 2024-12-17 Optimization of java weblogs [1](https://github.com/DataDog/system-tests/pull/3701), [2](https://github.com/DataDog/system-tests/pull/3697), [3](https://github.com/DataDog/system-tests/pull/3694) and [4](https://github.com/DataDog/system-tests/pull/3693) by @smola
* 2024-12-13 Use ruff instead of black as [formatter](https://github.com/DataDog/system-tests/pull/3656) and [linter](https://github.com/DataDog/system-tests/pull/3631) by @cbeauchesne
* 2024-12-03 Lot ofrevamp of k8 tests by @robertomonteromiguel

### 2024-11 (207 PR merged)

* 2024-11-22 [Docker SSI: report data to FPD](https://github.com/DataDog/system-tests/pull/3525) by @robertomonteromiguel
* 2024-11-21 [adding mypy checks](https://github.com/DataDog/system-tests/pull/3488) by @rachelyangdog
* 2024-11-18 [[ruby] Add Rails 7.2 and Rails 8.0 weblogs](https://github.com/DataDog/system-tests/pull/3471) by @vpellan
* 2024-11-13 [Use a unique way to define scenario groups #3400](https://github.com/DataDog/system-tests/pull/3451) by @cbeauchesne
* 2024-11-18 [Test for zombie processes in crashtracking](https://github.com/DataDog/system-tests/pull/3364) by @kevingosse
* 2024-11-04 [Fix parametric instability at container start](https://github.com/DataDog/system-tests/pull/3359) by @cbeauchesne
* 2024-11-06 [parametric: Adds a feature to track the parity for parametric endpoints](https://github.com/DataDog/system-tests/pull/3345) by @mabdinur
* 2024-11-04 [[golang] Migrate Parametric app from grpc to http](https://github.com/DataDog/system-tests/pull/3332) by @mtoffl01


### 2024-10 (176 PR merged)

* Lot of work done on SSI/onboarding by @robertomonteromiguel and @emmettbutler
* 2024-10-24 [[Ruby] Convert parametric implementation from grpc to http](https://github.com/DataDog/system-tests/pull/3279) by @ZStriker19 and @marcotc
* 2024-10-17 [Onboarding: feature parity dashboard](https://github.com/DataDog/system-tests/pull/3247) by @robertomonteromiguel
* 2024-10-08 [Proxy exports files content in a separated folder in logs](https://github.com/DataDog/system-tests/pull/3179) by @cbeauchesne
* 2024-10-07 [External processing : initial poc](https://github.com/DataDog/system-tests/pull/3097) by @cbeauchesne and @e-n-0

### 2024-09 (157 PR merged)

* 2024-09-23 [Remove legacy check on python 3.9](https://github.com/DataDog/system-tests/pull/3094) by @cbeauchesne
* 2024-09-18 [Enforce JIRA ticket in bug/flaky declarations](https://github.com/DataDog/system-tests/pull/3034) by @cbeauchesne
* 2024-09-12 [[ruby] Increment path in ruby "dev" version, and set a prerelease](https://github.com/DataDog/system-tests/pull/3022) by @cbeauchesne
* 2024-09-12 [Removes system-tests-core form owners of manifests](https://github.com/DataDog/system-tests/pull/3018) by @cbeauchesne
* 2024-09-06 [`-o xfail_strict=True` to force XPASS to fail](https://github.com/DataDog/system-tests/pull/2995) by @cbeauchesne
* 2024-09-10 [Print weblog crash logs](https://github.com/DataDog/system-tests/pull/2912) by @simon-id


### 2024-08 (102 PR merged)

* 2024-08-29 [[java] Enable e2e tests on all spring-boot variants](https://github.com/DataDog/system-tests/pull/2946) by @smola
* 2024-08-22 [[java] Use HTTP interface for parametric test](https://github.com/DataDog/system-tests/pull/2869) by @cbeauchesne
* 2024-08-05 [parametric: adds a consistent interface for retrieving traces and spans](https://github.com/DataDog/system-tests/pull/2789) by @mabdinur
* 2024-08-05 [[nodejs] allow mounting local dd-trace-js as weblog volume](https://github.com/DataDog/system-tests/pull/2777) by @rochdev


### 2024-07 (166 PR merged)

* 2024-07-22 [Ability to change the support state of meta struct of the agent](https://github.com/DataDog/system-tests/pull/2770) by @e-n-0
* 2024-07-18 [Add better support for the new RC API](https://github.com/DataDog/system-tests/pull/2757) by @christophe-papazian
* 2024-07-23 [Start containers in parallel](https://github.com/DataDog/system-tests/pull/2732) by @rochdev
* 2024-07-10 [New Remote Config testing API](https://github.com/DataDog/system-tests/pull/2719) by @cbeauchesne
* 2024-07-02 [OnBoarding: Host and container guardrail testing](https://github.com/DataDog/system-tests/pull/2647) by @robertomonteromiguel


### 2024-06 (92 PR merged)

* 2024-06-26 [add pytest-split to allow splitting test running in groups](https://github.com/DataDog/system-tests/pull/2589) by @rochdev
* 2024-06-24 [Remote config test API](https://github.com/DataDog/system-tests/pull/2586) by @cbeauchesne
* 2024-06-20 [[golang] Enable RASP SSRF tests](https://github.com/DataDog/system-tests/pull/2576) by @eliottness
* 2024-06-24 [RASP SQLi: enhance test & activate for Go](https://github.com/DataDog/system-tests/pull/2574) by @Hellzy
* 2024-06-19 [[go] implement RASP endpoints](https://github.com/DataDog/system-tests/pull/2551) by @eliottness
* 2024-06-03 [[python] RASP sqli tests for python](https://github.com/DataDog/system-tests/pull/2514) by @christophe-papazian


### 2024-05 (90 PR merged)

* 2024-05-27 [Use semver for version parser](https://github.com/DataDog/system-tests/pull/2487) by @cbeauchesne
* 2024-05-07 [[python] decrease the waiting time for python libraries from 25s to 5s](https://github.com/DataDog/system-tests/pull/2431) by @christophe-papazian
* 2024-05-29 [Manifest references + Node.js semver migration](https://github.com/DataDog/system-tests/pull/2416) by @simon-id
* 2024-05-03 [Dynamically compute scenarios to run](https://github.com/DataDog/system-tests/pull/2408) by @cbeauchesne


### 2024-04 (104 PR merged)

* 2024-04-18 [Compute dynamically the matrix to run in CI](https://github.com/DataDog/system-tests/pull/2356) by @cbeauchesne
* 2024-04-18 [Build docker images if there is a label](https://github.com/DataDog/system-tests/pull/2321) by @robertomonteromiguel
* 2024-04-03 [K8s lib injection: new python variants](https://github.com/DataDog/system-tests/pull/2293) by @robertomonteromiguel
* 2024-04-25 [Support semver version ranges for `released` decorator (and manifests)](https://github.com/DataDog/system-tests/pull/2045) by @simon-id


### 2024-03 (85 PR merged)

* 2024-03-27 [Add more ruby variants](https://github.com/DataDog/system-tests/pull/2246) by @lloeki
* 2024-03-20 [New Ruby variant : Rails 7.1](https://github.com/DataDog/system-tests/pull/2242) by @lloeki
* 2024-03-18 [Add OTel Interoperability System tests](https://github.com/DataDog/system-tests/pull/2128) by @PROFeNoM


### 2024-02 (73 PR merged)

* 2024-02-15 [Allow the main workflow to be called in a distant workflow](https://github.com/DataDog/system-tests/pull/2150) by @cbeauchesne
* 2024-02-16 [Conti/add aws kinesis tests](https://github.com/DataDog/system-tests/pull/2143) by @wconti27
* 2024-02-15 [feat: add aws sns context propagation and DSM tests](https://github.com/DataDog/system-tests/pull/2095) by @wconti27
* 2024-02-01 [OnBoarding: new tests for args block list](https://github.com/DataDog/system-tests/pull/2089) by @robertomonteromiguel
* 2024-02-01 [feat: add rabbitmq sample apps](https://github.com/DataDog/system-tests/pull/2066) by @wconti27
* 2024-02-13 [Graphql blocking tests](https://github.com/DataDog/system-tests/pull/1879) by @uurien


### 2024-01 (86 PR merged)

* 2024-01-29 [Check variant names in manifest validation](https://github.com/DataDog/system-tests/pull/2082) by @cbeauchesne
* 2024-01-29 [Generate buddies on merge if needed](https://github.com/DataDog/system-tests/pull/2068) by @robertomonteromiguel
* 2024-01-15 [Support for PHP unified client library](https://github.com/DataDog/system-tests/pull/1998) by @robertomonteromiguel
* 2024-01-08 Parametric: test "dev" version of clienty libraries by @robertomonteromiguel
* 2024-01-04 [parametric: test C++ client library](https://github.com/DataDog/system-tests/pull/1942) by @dmehala

### December 2023 (75 PR merged)

* 2023-12-27 Declare lot of features ID ([1](https://github.com/DataDog/system-tests/pull/1968), [2](https://github.com/DataDog/system-tests/pull/1952), [3](https://github.com/DataDog/system-tests/pull/1967), [4](https://github.com/DataDog/system-tests/pull/1928), [5](https://github.com/DataDog/system-tests/pull/1915), [6](https://github.com/DataDog/system-tests/pull/1910), [7](https://github.com/DataDog/system-tests/pull/1901)) by @cbeauchesne
* 2023-12-01 [Add "features" decorator](https://github.com/DataDog/system-tests/pull/1883), and [ensure in CI that all tests has a features decorator](https://github.com/DataDog/system-tests/pull/1923) by @cbeauchesne
* 2023-12-27 Parametric: allow to test dev version for [python](https://github.com/DataDog/system-tests/pull/1959), [java](https://github.com/DataDog/system-tests/pull/1937), [nodejs](https://github.com/DataDog/system-tests/pull/1941) and [golang](https://github.com/DataDog/system-tests/pull/1948) by @robertomonteromiguel

### November 2023 (78 PR merged)

* 2023-11-23 [[PHP] Support unified package](https://github.com/DataDog/system-tests/pull/1862) by @Anilm3
* 2023-11-07 [Sleep mode for all scenarios](https://github.com/DataDog/system-tests/pull/1794) by @robertomonteromiguel
* 2023-11-07 [[Tracing] Add endpoints to Python Weblog application related to Kafka Producer and Consumer calls](https://github.com/DataDog/system-tests/pull/1783) by @wantsui

### October 2023 (100 PR merged)

* 2023-10-09 [New python/FastAPI variant](https://github.com/DataDog/system-tests/pull/1663) by @christophe-papazian
* 2023-10-27 [New Node.js/NextJS variant](https://github.com/DataDog/system-tests/pull/1662) by @uurien
* 2023-10-01 [New scenario for testing debugger probes](https://github.com/DataDog/system-tests/pull/1632) by @shurivich

### September 2023 (84 PR merged)

* 2023-09-25 [New weblog variant: testing new Python version 3.12](https://github.com/DataDog/system-tests/pull/1617)
* 2023-09-22 [DB Integrations scenario: validate DB query reporting](https://github.com/DataDog/system-tests/pull/1601)
* 2023-09-20 [Parametric tests can use version in decorator/manifest file](https://github.com/DataDog/system-tests/pull/1589)
* 2023-09-08 [Agent version can be used in decorators and manifest file](https://github.com/DataDog/system-tests/pull/1577)
* 2023-09-08 [DB Integrations scenario: validate DB query reporting](https://github.com/DataDog/system-tests/pull/1410)
* All the month: lot of PR to migrate all `released` decorators to manifest files :tada:

### August 2023 (71 PR merged)

* 2023-08-31 [Deserilize appsec tags in deserializer](https://github.com/DataDog/system-tests/pull/1543) ASM data are visible as plain JSON in logs
* 2023-08-18 [Add stdout interface for postgres DB container](https://github.com/DataDog/system-tests/pull/1496) Ability to make assertion on DB containers (like Postgres) logs
* 2023-08-14 [Add pylint](https://github.com/DataDog/system-tests/pull/1486) Code quality for system-tests internales
* 2023-08-16 [Implementation of manifest files](https://github.com/DataDog/system-tests/pull/1481) :tada:


### July 2023 (86 PR merged)

* 2023-07-31 [Add library version detection for parametric tests](https://github.com/DataDog/system-tests/pull/1442) Parametric tests can now use `@released`
* 2023-07-19 [Merge parametric CI inside main CI](https://github.com/DataDog/system-tests/pull/1415) Lot of simplifications in system tests CI
* 2023-07-21 [RFC: manifest file](https://github.com/DataDog/system-tests/pull/1338) Manifest file RFC is validated !
* 2023-07-04 [Live Debugger test scenarios](https://github.com/DataDog/system-tests/pull/1296) New scenario for live debugger features


### June 2023 (77 PR merged)

* 2023-06-12 [VsCode configuration files](https://github.com/DataDog/system-tests/pull/1244): Run and debug your test
* 2023-06-16 [Force a test execution](https://github.com/DataDog/system-tests/pull/1270): Temporary force a test to be executed in your CI ([doc](https://github.com/DataDog/system-tests/blob/main/docs/execute/force-execute.md))
* 2023-06-22 [Migrate parametric tests](https://github.com/DataDog/system-tests/pull/1279): Parametric tests are now a regular scenario of system tests
* 2023-06-07 [New onboarding tests](https://github.com/DataDog/system-tests/pull/1191): Test the APM onboarding experience for customers using lib injection ([doc](https://github.com/DataDog/system-tests/tree/main/tests/onboarding))
* 2023-06-26 [New java weblog: spring-boot-payara](https://github.com/DataDog/system-tests/pull/1287)
* Some performance improvements on build step.


### May 2023 (65 PR merged)

* 2023-05-30 [Each tracer team is owner of its weblog variants](https://github.com/DataDog/system-tests/pull/1216) by @smola
* 2023-05-23 [New java weblog : akka-http](https://github.com/DataDog/system-tests/pull/1064) by @cataphract
* 2023-05-16 [Replay mode :tada:](https://github.com/DataDog/system-tests/pull/1169) by @cbeauchesne
* 2023-05-09 [Ability to run a set of scenario](https://github.com/DataDog/system-tests/pull/1133) by @cbeauchesne
* 2023-05-02 [New java weblog : Vert.x 4.x](https://github.com/DataDog/system-tests/pull/1012) by @manuel-alvarez-alvarez


### April 2023 (85 PR merged)

* 2023-04-28 [Show requests/response in log on failure ](https://github.com/DataDog/system-tests/pull/1128) by @cbeauchesne
* 2023-04-27 [Allow to specify an arbitrary test file in a non-default scenario](https://github.com/DataDog/system-tests/pull/1124) by @cbeauchesne
* 2023-04-25 [Add opentelemetry intake end-to-end system tests](https://github.com/DataDog/system-tests/pull/976) by @songy23
* 2023-04-25 [new onboarding tests](https://github.com/DataDog/system-tests/pull/930) by @robertomonteromiguel
* 2023-04-25 [Update CODEOWNERS : Add @DataDog/appsec-libraries to owmers of tests/appsec folder ](https://github.com/DataDog/system-tests/pull/1090) by @cbeauchesne
* 2023-04-19 [Runner is now in executed on host](https://github.com/DataDog/system-tests/pull/958) by @cbeauchesne
* 2023-04-13 [Add Vert.x support for java IAST](https://github.com/DataDog/system-tests/pull/969) by @manuel-alvarez-alvarez

### March 2023 (76 PR merged)

* ...

### February 2023 (74 PR merged)

* ...

# system-tests dashboards

The Datadog dashboards about system-tests are defined as code in [`utils/scripts/dashboards`](../../utils/scripts/dashboards), rendered to Datadog JSON, and published by a GitLab job (see [Publish](#publish)). Changes made in the Datadog UI are overwritten on the next publish: change the code instead.

## Dashboards

| Key | Dashboard | Audience | Content |
|---|---|---|---|
| `l0-management` | system-tests overview | management | reliability, speed, cost and coverage, KPIs and trends |
| `l1-core-team` | system-tests - Core team | system-tests core team | what to fix in system-tests: slow scenarios and jobs, tests failing on many branches, causes of infra failures. No metric of the overview is repeated |

The core-team dashboard names what to look at: the slowest scenario runs (GitLab runs one scenario per job), the slowest scenarios and the CI time spent per scenario (GitHub `Run <SCENARIO> scenario` steps), weblog builds and GitLab SSI stages, on system-tests PR CI and in tracer CIs, with system-tests job duration per tracer repository; the tests, scenarios and weblogs failing on the most branches (failures on main are rare, a test failing on many unrelated branches is flaky or broken); and infra failures by error cluster and job, in system-tests and in tracer CIs, ranked by the number of branches they hit (a cause hitting a single branch usually comes from that branch's change), with the latest ones to open.

Deeper investigation dashboards (L2) can reuse the same indicators.

The weekly snapshot compares E2E/parametric and SSI health in one chart. It also shows repository health, PR feedback, repository spend, test cases run and unexpected passes. Reliability includes the repository health breakdown. Feedback speed shows pipeline duration, and Queue & execution shows critical-path timing and job queue time. Health chart legends show the latest value. The repository health snapshot adds a grey comparison line for the previous week.

### Definitions

* **Feedback speed** shows daily p50 and p90 elapsed time in minutes. For the system-tests repository, only PR CI counts (branches other than main): nobody waits for its main pipelines. Tracer repositories count all branches. GitHub uses the full duration of successful or failed PR workflows that executed jobs. GitLab measures each completed root pipeline from its start to the end of its last end-to-end (or SSI) child workflow, failed ones included. GitLab charts require the root and its child pipelines to be in the selected window, and no template variable applies to them: they are DDSQL widgets, whose variable binding can't be checked outside the UI.
  The tracer charts show one line per repository, with p50 and p90 on separate charts. Use `tracer_repos` to focus the GitHub charts on specific repositories.

* **Reliability** indicators use the [Green CI](https://github.com/DataDog/ci-checks) definitions, so they reconcile with the [APM - Green CI](https://app.datadoghq.com/dashboard/wfj-m48-tq7) dashboards: default branches only, unit = distinct commit, 7-day rolling window, and the same rule to tell infra failures from test failures. The queries are ported in [`_green_ci.py`](../../utils/scripts/dashboards/_green_ci.py), pinned on a ci-checks commit; `tests/test_the_test/test_dashboards.py` pins the query strings, so a change is always deliberate.
* **KPIs**: health KPIs are 2-week graphs of the Green CI formula. Their legends show the latest value because a query value can't sum daily commit counts. Individual health KPIs show the same formula a week earlier as a grey line. Other KPIs compare the last 7 days with the 7 days before. Cost KPIs end 2 days ago because of the Cloud Cost Management lag. Trends and tables follow the dashboard time frame.
* **Exclusions** are as narrow as possible, so that a new job or pipeline is tracked by default. Housekeeping jobs (stage `system-tests-utils`: `delete_ec2_instances`, `delete_amis`...) and repository maintenance workflows (changelog, stale PRs, updaters...) are left out of system-tests job widgets; aggregator jobs that only report other jobs' status (`all-jobs-are-green`...) are left out of the core-team rankings. Green CI health keeps everything, like Green CI does.
* **Template variables** apply only where they make sense, and each widget description lists the ones it uses. The `branch` variable never applies to Green CI indicators (default branches only). On the core-team dashboard, `scenario` and `library` filter test widgets.
* **Cost**: GitLab dollar cost comes from Cloud Cost Management (allocated cost of the runner pods, about 2 days of lag, a lower bound). GitHub has no dollar figure, only runner hours.

## Edit a dashboard

1. Indicators live in [`_indicators.py`](../../utils/scripts/dashboards/_indicators.py), one function per widget; dashboards compose them in `l0_management.py` and `l1_core_team.py`. A new dashboard is a module with a `build()` function, added to `DASHBOARDS` in `__init__.py` and to `DASHBOARD_IDS` in `_registry.py`.
2. Render the JSON, and check it:

   ```bash
   source venv/bin/activate
   python -m utils.scripts.dashboards render  # writes logs_dashboards/<key>.json
   ./run.sh TEST_THE_TEST tests/test_the_test/test_dashboards.py
   ```

3. To preview a rendered dashboard, import its JSON in Datadog (New dashboard > Import dashboard JSON) under a personal title, and delete it afterwards.

## Publish

The `publish_dashboards` job of the system-tests GitLab pipeline (`.gitlab-ci.yml`, stage `system-tests-utils`) runs `python -m utils.scripts.dashboards publish`. It updates every dashboard that has an id in `_registry.DASHBOARD_IDS`, and skips the others.

For now, it is a **manual job on main pipelines** (push or web). It never runs in merge request or scheduled pipelines. Once the dd-sts policy below exists, it can also run automatically on pushes to main that change `utils/scripts/dashboards/` (the rule is ready, commented out, in `.gitlab-ci.yml`). It then won't be allowed to fail, so that a failed publish fails the main pipeline like any other job of main.

To publish a new dashboard the first time, create it with the `--create-missing` option, using your own keys, then set the printed id in `_registry.DASHBOARD_IDS`:

```bash
DD_API_KEY=... DD_APP_KEY=... python -m utils.scripts.dashboards publish --create-missing l1-core-team
```

### Credentials

The job gets a short-lived API key and application key from [dd-sts](https://datadoghq.atlassian.net/wiki/spaces/SECENG/pages/5769659435/User+guide+dd-sts), like the other system-tests GitLab jobs (`dd-sts exchange`, see `utils/ci/gitlab/templates.yml`). `dd-sts exchange ... -- <command>` only passes the keys to the publish command: they are never exported in the job, written to a file, or printed. The existing `system-tests-gitlab` policy gives no application key, so publishing needs a new policy in dd-source, next to the existing `system-tests*` policies:

```yaml
# domains/seceng/sit/apps/apis/dd-sts/config/policies/us1.ddbuild.io/system-tests-dashboards.yaml
issuer: https://gitlab.ddbuild.io

subject_pattern: "project_path:DataDog/system-tests:ref_type:branch:ref:main"

claim_pattern:
  project_path: "DataDog/system-tests"
  ref: "main"
  ref_type: "branch"
  ref_protected: "true"
  pipeline_source: "(push|web)"
  ci_config_ref_uri: "gitlab\\.ddbuild\\.io/DataDog/system-tests//\\.gitlab-ci\\.yml@refs/heads/main"

application_key:
  ttl: 1h
  permissions:
    - dashboards_read
    - dashboards_write

team: "ecosystems-reliability"
```

GitLab ID tokens carry no job name, so the policy can't be pinned to the `publish_dashboards` job: any job of a main pipeline requesting a `dd-sts` ID token could use it. The `ci_config_ref_uri` claim restricts it to the reviewed `.gitlab-ci.yml` of main.

---

## See also

* [System-tests CI](./system-tests-ci.md) -- the pipelines these dashboards measure
* [Back to CI documentation](./README.md)

# system-tests dashboards

The Datadog dashboards about system-tests are defined as code in [`utils/scripts/dashboards`](../../utils/scripts/dashboards), rendered to Datadog JSON, and published by a GitHub workflow. Changes made in the Datadog UI are overwritten on the next publish: change the code instead.

## Dashboards

| Key | Dashboard | Audience | Content |
|---|---|---|---|
| `l0-management` | system-tests - Management view (L0) | management | reliability, speed, cost and coverage, KPIs and trends |
| `l1-core-team` | system-tests - Core team overview (L1) | system-tests core team | health and duration of the system-tests CI and of its runs in tracer CIs |

Investigation dashboards (L2: failures, duration, tests & ownership, tracer integration) are planned. They reuse the same indicators.

### Definitions

* **Reliability** indicators use the [Green CI](https://github.com/DataDog/ci-checks) definitions, so they reconcile with the [APM - Green CI](https://app.datadoghq.com/dashboard/wfj-m48-tq7) dashboards: default branches only, unit = distinct commit, 7-day rolling window, and the same rule to tell infra failures from test failures. The queries are ported in [`_green_ci.py`](../../utils/scripts/dashboards/_green_ci.py), pinned on a ci-checks commit; `tests/test_the_test/test_dashboards.py` pins the query strings, so a change is always deliberate.
* **KPIs** show the last 7 days, compared with the 7 days before. Trends follow the dashboard time frame.
* **Template variables** apply only where they make sense, and each widget description lists the ones it uses. The `branch` and pipeline-source variables never apply to Green CI indicators (default branches only). Pipeline source is `github_event` on GitHub and `gitlab_source` on GitLab (GitLab child pipelines always have `parent_pipeline`); each one only applies to widgets of its provider.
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

[`publish-dashboards.yml`](../../.github/workflows/publish-dashboards.yml) runs `python -m utils.scripts.dashboards publish` on main. It updates every dashboard that has an id in `_registry.DASHBOARD_IDS`, and skips the others.

To publish a new dashboard the first time, create it with the `--create-missing` option, using your own keys, then set the printed id in `_registry.DASHBOARD_IDS`:

```bash
DD_API_KEY=... DD_APP_KEY=... python -m utils.scripts.dashboards publish --create-missing l1-core-team
```

### Credentials

The workflow gets a short-lived API key and application key from [dd-sts](https://datadoghq.atlassian.net/wiki/spaces/SECENG/pages/5769659435/User+guide+dd-sts), with the `system-tests-dashboards` policy. That policy lives in dd-source, next to the existing `system-tests*` policies:

```yaml
# domains/seceng/sit/apps/apis/dd-sts/config/policies/us1.ddbuild.io/system-tests-dashboards.yaml
issuer: https://token.actions.githubusercontent.com

subject: repo:DataDog/system-tests:ref:refs/heads/main

claim_pattern:
  ref: refs/heads/main
  workflow_ref: DataDog/system-tests/\.github/workflows/publish-dashboards\.yml@refs/heads/main
  job_workflow_ref: DataDog/system-tests/\.github/workflows/publish-dashboards\.yml@refs/heads/main

application_key:
  ttl: 1h
  permissions:
    - dashboards_read
    - dashboards_write

team: "ecosystems-reliability"
```

---

## See also

* [System-tests CI](./system-tests-ci.md) -- the pipelines these dashboards measure
* [Back to CI documentation](./README.md)

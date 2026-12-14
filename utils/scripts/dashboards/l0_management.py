"""L0: management view of system-tests: reliability, speed, cost and coverage.

Standalone, not built around one decision: template variables narrow it down (CI provider, tracer repositories,
branch, pipeline source), and trends follow the dashboard time frame. KPIs always cover the last 7 days.
"""

from . import _indicators as ind
from ._green_ci import Metric
from ._registry import TAGS, dashboard_link
from ._widgets import JSON, dashboard, group, note

TITLE = "system-tests - Management view (L0)"

DESCRIPTION = """\
How reliable, fast and costly system-tests is, and what it covers. Managed as code in DataDog/system-tests \
(utils/scripts/dashboards): edits in the UI are overwritten on the next publish."""

VARIABLES = ("tracer_repos", "provider", "branch", "github_event", "gitlab_source", "library")


def _header() -> JSON:
    return group(
        "About this dashboard",
        [
            note(
                "**system-tests at a glance.** Health KPIs graph the 7-day rolling value over 2 weeks (latest value "
                "in the legend, grey line: a week earlier); other KPIs show the last 7 days compared with the 7 "
                "before (cost: ending 2 days ago, data lag). Trends follow the time frame.\n\n"
                "* **Reliability** uses [Green CI](https://github.com/DataDog/ci-checks) definitions (default "
                "branches, distinct commits, 7-day rolling window, same infra-vs-test rule), so numbers reconcile "
                "with [APM - Green CI](https://app.datadoghq.com/dashboard/wfj-m48-tq7) and its "
                "[breakdown](https://app.datadoghq.com/dashboard/vw3-2kc-y57) when variables keep their defaults\n"
                "* **Variables** apply only where they make sense: `branch` and pipeline-source variables never "
                "apply to Green CI indicators (default branches only); `github_event` and `gitlab_source` apply "
                "only to widgets of their provider. Each widget description lists its variables\n"
                "* End-to-end and parametric come first; SSI is shown as a split\n\n"
                f"Details: {dashboard_link('l1-core-team', 'core-team overview (L1)')}.",
                height=3,
            )
        ],
        background="gray",
    )


def _reliability() -> JSON:
    return group(
        "Reliability: does system-tests block commits?",
        [
            ind.tracer_health_kpi(Metric.SYSTEM_TESTS_E2E, "E2E/parametric health in tracer CIs"),
            ind.tracer_health_kpi(Metric.SYSTEM_TESTS_SSI, "SSI health in tracer CIs"),
            ind.share_of_failed_tracer_commits_kpi(),
            ind.repo_health_kpi(Metric.GLOBAL, "system-tests repo health (main)"),
            ind.tracer_health_trend(),
            ind.repo_health_trend(),
            ind.tracer_health_table(),
            ind.regressions_caught(),
        ],
    )


def _speed() -> JSON:
    return group(
        "Speed: how fast is feedback?",
        [
            ind.testing_the_test_duration_kpi(),
            note(
                "**GitLab end-to-end feedback time is not available**: the upstream pipeline duration excludes "
                "child pipelines. It needs a custom metric (latest child end minus upstream start).",
                width=9,
                background="yellow",
            ),
            ind.testing_the_test_duration(),
            ind.gitlab_upstream_duration(),
            ind.critical_path_split(),
            ind.job_queue_time(),
            ind.tracer_workflow_duration(),
            ind.tracer_job_duration(),
        ],
        background="vivid_purple",
    )


def _cost() -> JSON:
    return group(
        "Cost: how much compute?",
        [
            *ind.gitlab_cost_widgets(),
            ind.repo_runner_hours(),
            ind.tracer_runner_hours(),
        ],
        background="vivid_orange",
    )


def _coverage() -> JSON:
    return group(
        "Coverage: what is tested?",
        [ind.test_cases_kpi(), ind.enabled_share_kpi(), ind.easy_wins_kpi(), ind.enabled_share_trend()],
        background="vivid_green",
    )


def build() -> JSON:
    return dashboard(
        TITLE,
        DESCRIPTION,
        [_header(), _reliability(), _speed(), _cost(), _coverage()],
        [ind.TEMPLATE_VARIABLES[name] for name in VARIABLES],
        tags=TAGS,
    )

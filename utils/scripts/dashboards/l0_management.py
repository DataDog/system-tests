"""L0: management view of system-tests: reliability, speed, cost and coverage.

A weekly snapshot leads into trends and breakdowns. Detailed pipeline diagnostics and definitions come last.
Presentation is local to this dashboard; indicator queries and the core-team dashboard stay shared and unchanged.
"""

from . import _indicators as ind
from ._gitlab_feedback import gitlab_feedback_duration
from ._green_ci import Metric
from ._registry import TAGS, dashboard_link
from ._widgets import JSON, Widget, dashboard, group, note

TITLE = "system-tests overview"

DESCRIPTION = """\
Weekly reliability, feedback speed, compute spend and test coverage. Start with the weekly snapshot; \
trends and breakdowns follow the selected time frame. Managed as code in DataDog/system-tests \
(utils/scripts/dashboards): edits in the UI are overwritten on the next publish."""

VARIABLES = ("tracer_repos", "provider", "branch", "library")


def _present(widget: Widget, title: str, *, width: int = 6, height: int = 4) -> Widget:
    """Apply L0 sizing and quieter legends without changing the indicator's calculations or time window."""
    widget.width, widget.height = width, height
    definition = widget.definition
    definition["title"] = title
    if definition["type"] == "timeseries":
        definition["legend_columns"] = ["value"]
        definition["legend_size"] = "2"
        for request in definition["requests"]:
            grouped = any(query.get("group_by") or " by {" in query.get("query", "") for query in request["queries"])
            request["style"]["palette"] = "semantic" if grouped else "purple"
            # Keep the previous-week comparison grey; match the current value to the main series elsewhere.
            for formula in request["formulas"]:
                if formula.get("style", {}).get("palette") == "dog_classic":
                    formula["style"]["palette"] = "purple"
                elif formula.get("style", {}).get("palette") == "grey":
                    formula["style"]["palette"] = "gray"
    return widget


def _snapshot() -> JSON:
    cost = ind.gitlab_cost_widgets()[0]
    return group(
        "This week",
        [
            note(
                "**SYSTEM-TESTS / WEEKLY SNAPSHOT**  ·  Reliability, feedback speed, spend and coverage.\n"
                "7-day health in chart legends · number cards vs. the previous week · cost: 2-day reporting lag.",
                height=1,
                background="transparent",
            ),
            _present(ind.tracer_health_snapshot(), "Tracer CI health · E2E/parametric & SSI", height=3),
            _present(ind.repo_health_kpi(Metric.GLOBAL, ""), "Repository CI health · main", height=3),
            _present(ind.testing_the_test_duration_kpi(), "GitHub PR workflow · p90 (min)", width=3, height=2),
            _present(cost, "GitLab spend · system-tests repo", width=3, height=2),
            _present(ind.test_cases_kpi(), "Test cases run · main", width=3, height=2),
            _present(ind.easy_wins_kpi(), "Unexpected passes · main", width=3, height=2),
        ],
        background="blue",
        show_title=False,
    )


def _reliability() -> JSON:
    return group(
        "01 / Reliability",
        [
            _present(ind.tracer_health_trend(), "Tracer CI health · E2E, SSI & overall", width=12),
            _present(
                ind.share_of_failed_tracer_commits_kpi(),
                "Failed tracer commits with system-tests infra failures",
            ),
            _present(ind.regressions_caught(), "Tracer commits with failing tests"),
            _present(ind.tracer_health_table(), "Health by tracer repository", width=12, height=5),
            _present(ind.repo_health_trend(), "Repository CI health · overall, infra & tests", width=12),
        ],
        background="gray",
    )


def _speed() -> JSON:
    return group(
        "02 / Feedback speed",
        [
            note(
                "**Elapsed time to feedback** · Daily p50 and p90 in minutes. GitHub measures the full PR workflow. "
                "GitLab measures from the root pipeline start to the end of the last end-to-end or SSI child pipeline.",
                height=1,
                background="transparent",
            ),
            ind.github_feedback_duration(),
            gitlab_feedback_duration(ssi=False),
            gitlab_feedback_duration(ssi=True),
            ind.github_feedback_duration(tracer_percentile="p50"),
            ind.github_feedback_duration(tracer_percentile="p90"),
            gitlab_feedback_duration(ssi=True, tracer_percentile="p50"),
            gitlab_feedback_duration(ssi=True, tracer_percentile="p90"),
        ],
        background="gray",
    )


def _cost() -> JSON:
    _, tracer_cost, vm_cost, github_hours, repo_trend, tracer_trend = ind.gitlab_cost_widgets()
    return group(
        "03 / Compute spend & usage",
        [
            _present(tracer_cost, "GitLab spend · tracer jobs", width=4, height=2),
            _present(vm_cost, "AWS spend · SSI virtual machines", width=4, height=2),
            _present(github_hours, "GitHub runner hours · system-tests repo", width=4, height=2),
            _present(repo_trend, "GitLab spend by stage · system-tests repo"),
            _present(tracer_trend, "GitLab spend by tracer repository"),
            _present(ind.repo_runner_hours(), "Runner hours · system-tests repo"),
            _present(ind.tracer_runner_hours(), "Runner hours · tracer repositories"),
            note(
                "**Cost scope** · GitLab runner allocation is a lower bound; its latest 2 days are incomplete. "
                "AWS SSI VM spend excludes NAT charges. GitHub is measured in runner hours.",
                height=1,
                background="transparent",
            ),
        ],
        background="gray",
    )


def _diagnostics() -> JSON:
    return group(
        "04 / Queue & execution",
        [
            note(
                "**GitLab timing** · Critical-path data covers the upstream pipeline. Queue times may omit "
                "Kubernetes scheduling.",
                height=1,
                background="transparent",
            ),
            _present(ind.critical_path_split(), "Critical path · queue vs. execution, p90"),
            _present(ind.job_queue_time(), "Job queue time · p90 by provider"),
        ],
        background="gray",
    )


def _methodology() -> JSON:
    return group(
        "Definitions & links",
        [
            note(
                "**Reliability**\n\n"
                "[Green CI](https://github.com/DataDog/ci-checks) definitions: default branches, distinct commits, "
                "7-day rolling window and the same infra-vs-test failure rule. Defaults reconcile with "
                "[APM - Green CI](https://app.datadoghq.com/dashboard/wfj-m48-tq7) and its "
                "[breakdown](https://app.datadoghq.com/dashboard/vw3-2kc-y57). Health cards show 2 weeks. "
                "The legend gives the latest rolling value. The repository card includes a grey comparison line.",
                width=4,
                height=3,
                background="transparent",
            ),
            note(
                "**Time windows & filters**\n\n"
                "Number cards cover the last 7 days vs. the 7 before; cost windows end 2 days ago. Other charts "
                "and tables follow the selected time frame. The `branch` filter applies to timing charts that use "
                "branch data. Green CI uses default branches. GitHub workflow duration charts use pull requests. "
                "Widget descriptions list applicable variables.",
                width=4,
                height=3,
                background="transparent",
            ),
            note(
                "**Coverage & investigation**\n\n"
                "Coverage counts distinct test cases on main (test, scenario, weblog, library). "
                "Unexpected passes are cases that passed despite being marked as expected to fail.\n\n"
                f"{dashboard_link('l1-core-team', 'system-tests - Core team (L1)')} · "
                "[Source & definitions](https://github.com/DataDog/system-tests/blob/main/docs/CI/dashboards.md)",
                width=4,
                height=3,
                background="transparent",
            ),
        ],
        background="gray",
    )


def build() -> JSON:
    return dashboard(
        TITLE,
        DESCRIPTION,
        [_snapshot(), _reliability(), _speed(), _cost(), _diagnostics(), _methodology()],
        [ind.TEMPLATE_VARIABLES[name] for name in VARIABLES],
        tags=TAGS,
    )

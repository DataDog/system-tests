"""Indicators shared by system-tests dashboards: one definition per indicator, reused at every level (L0, L1, L2).

Template variables used here are declared by `TEMPLATE_VARIABLES`; a dashboard declares the ones its widgets use.
Each widget description says which variables apply to it.
"""

from typing import Literal

from ._green_ci import (
    DAY_MS,
    METRIC_DESCRIPTIONS,
    SLI_DAYS,
    SYSTEM_TESTS_JOBS,
    SYSTEM_TESTS_REPOSITORY,
    TRACER_REPOSITORIES,
    RUNNER_SYSTEM_FAILURE,
    GreenCiQueries,
    HealthQueries,
    Metric,
    Query,
)
from ._widgets import (
    HOURS,
    JSON,
    LAST_TWO_WEEKS,
    MINUTES,
    NANOSECONDS,
    NS_PER_HOUR,
    PERCENT,
    SECONDS,
    Table,
    Widget,
    commit_count,
    event_query,
    formula,
    health_kpi,
    health_series,
    health_timeseries,
    query_value,
    rolling_kpi,
    template_variable,
    timeseries,
    toplist,
)

TEMPLATE_VARIABLES: dict[str, JSON] = {
    "tracer_repos": template_variable("tracer_repos", "git.repository.id_v2", list(TRACER_REPOSITORIES)),
    "provider": template_variable("provider", "ci.provider.name"),
    "branch": template_variable("branch", "git.branch"),
    "github_event": template_variable("github_event", "github.event"),
    "gitlab_source": template_variable("gitlab_source", "gitlab.pipeline_source"),
    "pipeline": template_variable("pipeline", "ci.pipeline.name"),
    "library": template_variable("library", "systest.suite.context.library.name"),
}

# Green CI scopes: default branches only, so `$branch` and pipeline-source variables never apply to them
TRACERS = GreenCiQueries("$tracer_repos.value", ("$provider",))
SYSTEM_TESTS = GreenCiQueries((SYSTEM_TESTS_REPOSITORY,), ("$provider",))

ST_REPO = f"@git.repository.id_v2:{SYSTEM_TESTS_REPOSITORY}"
NO_DDCI = "-@ci.provider.name:DDCI"
# Exclusions are as narrow as possible: a new job or pipeline must be tracked by default.
NO_HOUSEKEEPING_JOBS = "-@ci.stage.name:system-tests-utils"
"""Housekeeping jobs (delete_amis, delete_ec2_instances, update_*_version, check_merge_labels, image builds...): all
in the `system-tests-utils` stage. Jobs of other stages are tracked, in scheduled pipelines too."""
NO_SCHEDULED_GITLAB_PIPELINES = "-@gitlab.pipeline_source:schedule"
"""Pipeline level only. Most GitLab scheduled pipelines on main only run one housekeeping job (`SCHEDULED_JOB`), and
would skew pipeline counts and durations; this also leaves out the scheduled e2e runs (a minority), which widget
descriptions say. GitHub's Nightly is a schedule too, but has no such tag: it stays."""
NO_MAINTENANCE_WORKFLOWS = (
    '-@ci.pipeline.name:("Changelog Slack Notification" OR "Update changelog" OR Codeowners OR "Daily Tag" OR '
    '"Mirror image to GHCR" OR "Prune Injection images" OR "Close stale PRs and delete stale branches" OR '
    '"Close stale PRs" OR '
    '"Team freeze guard" OR "Update k8s components" OR "Update agent protobuf deserializer" OR "Update FFE fixtures" '
    'OR "Update lambda extension" OR "Dependabot Updates" OR "Dependency Graph" OR "CodeQL - Code Quality" OR '
    "Copilot OR pages-build-deployment)"
)
"""GitHub workflows of system-tests that maintain the repository instead of running tests (.github/workflows), and
GitHub's own workflows (the list Green CI excludes). Former names still in the data are listed too ("Close stale
PRs"). Any other workflow, including a new one, is tracked."""
ST_PIPELINES = f"ci_level:pipeline {ST_REPO} {NO_DDCI} $provider $branch"
ST_MAIN_BRANCH_PIPELINES = (
    f"ci_level:pipeline {ST_REPO} {NO_DDCI} {NO_SCHEDULED_GITLAB_PIPELINES} {NO_MAINTENANCE_WORKFLOWS} "
    "@git.is_default_branch:true -@ci.pipeline.downstream:true $provider"
)
"""Upstream pipelines on main: `$branch` doesn't apply (any other value would empty the widget)."""
_NO_SCHEDULES_NOTE = (
    "GitLab scheduled pipelines are left out: mostly single housekeeping jobs, they would skew the numbers (the few "
    "scheduled e2e runs are left out too)."
)
ST_JOBS = f"ci_level:job {ST_REPO} {NO_DDCI} {NO_HOUSEKEEPING_JOBS} $provider $branch"
GITHUB_ST_JOBS = f"ci_level:job {ST_REPO} @ci.provider.name:github $branch"
TRACER_ST_JOBS = f"ci_level:job {SYSTEM_TESTS_JOBS} {NO_DDCI} @git.repository.id_v2:$tracer_repos.value $provider"
TRACER_ST_WORKFLOWS = (
    'ci_level:pipeline @ci.pipeline.name:("System Tests" OR "Run system tests") @ci.provider.name:github '
    "@git.repository.id_v2:$tracer_repos.value"
)
_TESTING_THE_TEST_WORKFLOW = (
    f'ci_level:pipeline {ST_REPO} @ci.provider.name:github @ci.pipeline.name:"Testing the test" $branch'
)
TESTING_THE_TEST = f"{_TESTING_THE_TEST_WORKFLOW} $github_event"
GITLAB_UPSTREAM = (
    f"ci_level:pipeline {ST_REPO} @ci.provider.name:gitlab -@ci.pipeline.downstream:true "
    f"{NO_SCHEDULED_GITLAB_PIPELINES} $branch $gitlab_source"
)
ST_TESTS = f"test_level:test {ST_REPO} @git.is_default_branch:true $provider $library"

CLOUD_COST = "aws.cost.net.amortized.shared.resources.allocated"
SSI_VMS_AWS_ACCOUNT = "235494822917"
TRACER_GITLAB_PROJECTS = (
    "ci-project-name:dd-trace-* OR ci-project-name:auto_inject OR ci-project-name:agent-linux-install-script"
)
SYSTEM_TESTS_GITLAB_STAGES = (
    "ci-job-stage:*auto_injection* OR ci-job-stage:docker_ssi* OR ci-job-stage:k8s_lib_injection* "
    "OR ci-job-stage:system-tests"
)
DOLLARS = {"unit": {"type": "canonical_unit", "unit_name": "dollar"}}

_GREEN_CI_SCOPE = (
    f"Green CI definition: default branches, distinct commits, {SLI_DAYS}-day window. "
    "Reconciles with [APM - Green CI](https://app.datadoghq.com/dashboard/wfj-m48-tq7) when template variables are "
    "left to their defaults."
)


def _describe(metric: Metric, variables: str) -> str:
    return f"{metric.value}: {METRIC_DESCRIPTIONS[metric]}.\n\n{_GREEN_CI_SCOPE}\n\nVariables: {variables}."


# Reliability ---------------------------------------------------------------------------------------------------------


def tracer_health_kpi(metric: Metric, title: str) -> Widget:
    return health_kpi(title, TRACERS.get(metric), description=_describe(metric, "tracer_repos, provider"))


def tracer_health_snapshot() -> Widget:
    queries, (e2e, ssi) = health_series([TRACERS.get(Metric.SYSTEM_TESTS_E2E), TRACERS.get(Metric.SYSTEM_TESTS_SSI)])
    return timeseries(
        "Tracer CI health · E2E/parametric & SSI",
        queries,
        [
            {**e2e, "alias": "E2E & parametric", "style": {"palette": "blue"}},
            {**ssi, "alias": "SSI", "style": {"palette": "orange"}},
        ],
        description=(
            "Compare Green CI health for E2E and parametric jobs with SSI and auto-injection jobs in tracer "
            "repositories. Each point covers a rolling 7-day window. The legend shows the latest value.\n\n"
            f"{_GREEN_CI_SCOPE}\n\nVariables: tracer_repos, provider."
        ),
        time=LAST_TWO_WEEKS,
        legend_columns=["value"],
    )


def tracer_health_trend() -> Widget:
    return health_timeseries(
        "system-tests health in tracer CIs",
        [TRACERS.get(m) for m in (Metric.SYSTEM_TESTS_E2E, Metric.SYSTEM_TESTS_SSI, Metric.SYSTEM_TESTS)],
        description="\n".join(
            f"* {m.value}: {METRIC_DESCRIPTIONS[m]}"
            for m in (Metric.SYSTEM_TESTS_E2E, Metric.SYSTEM_TESTS_SSI, Metric.SYSTEM_TESTS)
        )
        + f"\n\n{_GREEN_CI_SCOPE}\n\nVariables: tracer_repos, provider.",
    )


def share_of_failed_tracer_commits_kpi() -> Widget:
    """Share of the tracer commits failing Green CI whose failure includes a system-tests infra failure."""
    seconds = SLI_DAYS * 86400 - 1
    return rolling_kpi(
        "Failed tracer commits with a system-tests infra failure",
        [
            commit_count("st_fail", TRACERS.get(Metric.SYSTEM_TESTS).fail_query),
            commit_count("fail", TRACERS.get(Metric.GLOBAL).fail_query),
        ],
        f"100 * moving_rollup(default_zero(st_fail), {seconds}, 'sum') "
        f"/ moving_rollup(default_zero(fail), {seconds}, 'sum')",
        description=(
            "Among tracer commits whose CI failed on default branches, the share with a system-tests infra failure "
            "(System Tests health's failing commits divided by CI health's failing commits, both summed over "
            f"{SLI_DAYS} days like Green CI).\n\n{_GREEN_CI_SCOPE}\n\nVariables: tracer_repos, provider."
        ),
    )


def tracer_health_table() -> Widget:
    table = Table("@git.repository.id_v2")
    commits = table.add_commit_count(Query(TRACERS.jobs, (SYSTEM_TESTS_JOBS,)), "Commits")
    table.add_commit_count(TRACERS.get(Metric.SYSTEM_TESTS).fail_query, "Infra failed commits")
    table.add_commit_count(Query(TRACERS.blocking_failed_jobs, (SYSTEM_TESTS_JOBS,)), "Failed commits, tests included")
    for metric in (Metric.SYSTEM_TESTS_E2E, Metric.SYSTEM_TESTS_SSI, Metric.SYSTEM_TESTS):
        table.add_health(TRACERS.get(metric), 80, 95)
    return table.widget(
        "system-tests health per tracer repository",
        sort_column=commits,
        description=(
            "* Commits: commits running system-tests jobs\n"
            "* Infra failed commits: commits failing System Tests health\n"
            "* Failed commits, tests included: commits where a system-tests job blocked the pipeline, whatever "
            "the cause (not a Green CI metric)\n\n"
            f"{_GREEN_CI_SCOPE} Health columns use distinct commits of the whole time frame.\n\n"
            "Variables: tracer_repos, provider."
        ),
    )


def regressions_caught() -> Widget:
    query = (
        "test_level:test @git.is_default_branch:true @git.repository.id_v2:$tracer_repos.value "
        "@systest.case.outcome:* @test.final_status:fail"
    )
    return timeseries(
        "Tracer commits with a failed system-tests test",
        [commit_count("q", query)],
        [formula("q", "commits")],
        description=(
            "Daily tracer commits on default branches where at least one system-tests test failed: regressions "
            "caught, or broken tests (triage tells them apart).\n\nVariables: tracer_repos."
        ),
        display_type="bars",
    )


_HOUSEKEEPING_IN_SLI = (
    "Like Green CI, it includes housekeeping pipelines (scheduled `delete_ec2_instances`, `delete_amis`...): their "
    "failures count against the repository health."
)


def repo_health_kpi(metric: Metric, title: str, *, target: float | None = 70) -> Widget:
    return health_kpi(
        title,
        SYSTEM_TESTS.get(metric),
        description=f"{_describe(metric, 'provider')}\n\n{_HOUSEKEEPING_IN_SLI}"
        + ("\n\nTarget line: devX guild target (70 %)." if target else ""),
        target=target,
    )


def repo_health_trend() -> Widget:
    metrics = (Metric.GLOBAL, Metric.INFRA, Metric.TESTS)
    return health_timeseries(
        "system-tests repository health (main)",
        [SYSTEM_TESTS.get(m) for m in metrics],
        description="\n".join(f"* {m.value}: {METRIC_DESCRIPTIONS[m]}" for m in metrics)
        + f"\n\n{_GREEN_CI_SCOPE}\n\nThe repository belongs to the devX guild, whose official SLI uses a 14-day "
        "window: values here use the same 7-day window as every other indicator, so they differ slightly from the "
        "guild's. Target line: devX guild target.\n\n" + _HOUSEKEEPING_IN_SLI + "\n\nVariables: provider.",
        target=70,
    )


# Speed ---------------------------------------------------------------------------------------------------------------

_GITHUB_PR_FEEDBACK = "@github.event:pull_request @ci.status:(success OR error) @ci.execution_time:>0"
# GitHub can mark a run as failed a month later without executing any jobs.
_FEEDBACK_SCOPE = (
    "Elapsed workflow time for successful or failed PR runs that executed jobs. "
    "Canceled, running and zero-execution runs are excluded."
)
_NS_PER_MINUTE = 60_000_000_000


def github_feedback_duration(*, tracer_percentile: Literal["p50", "p90"] | None = None) -> Widget:
    """Compare GitHub PR workflow runs at pipeline level, one duration per attempt."""
    tracer = tracer_percentile is not None
    scope = f"{TRACER_ST_WORKFLOWS} -{ST_REPO}" if tracer else _TESTING_THE_TEST_WORKFLOW
    query = f"{scope} {_GITHUB_PR_FEEDBACK} $provider"
    if tracer:
        query += " $branch"
    repository = "tracer repos" if tracer else "system-tests repo"
    workflows = "`System Tests` / `Run system tests`" if tracer else "`Testing the test`"
    variables = "branch, provider, tracer_repos" if tracer else "branch, provider"
    if tracer_percentile:
        queries = [
            event_query(
                tracer_percentile,
                query,
                "median" if tracer_percentile == "p50" else "pc90",
                "@duration",
                interval=DAY_MS,
                group_by=["@git.repository.id_v2"],
                group_limit=len(TRACER_REPOSITORIES),
            )
        ]
        formulas = [formula(f"{tracer_percentile} / {_NS_PER_MINUTE}", tracer_percentile, MINUTES)]
        title = f"E2E & parametric / GitHub / {tracer_percentile} by repo"
        percentiles = f"{tracer_percentile} per repository"
    else:
        queries = [
            event_query("p50", query, "median", "@duration", interval=DAY_MS),
            event_query("p90", query, "pc90", "@duration", interval=DAY_MS),
        ]
        formulas = [
            {**formula(f"p50 / {_NS_PER_MINUTE}", "p50", MINUTES), "style": {"palette": "blue"}},
            {**formula(f"p90 / {_NS_PER_MINUTE}", "p90", MINUTES), "style": {"palette": "orange"}},
        ]
        title = "E2E & parametric / GitHub / system-tests repo"
        percentiles = "p50 and p90"
    widget = timeseries(
        title,
        queries,
        formulas,
        description=(
            f"Daily {percentiles} elapsed duration in minutes of {workflows} in {repository}. {_FEEDBACK_SCOPE} "
            "The workflow duration includes setup, build and any other checks in the same workflow.\n\n"
            f"Variables: {variables}."
        ),
        legend_columns=["value"],
        width=6 if tracer else 4,
        height=4,
    )
    if tracer:
        widget.definition["requests"][0]["style"]["palette"] = "semantic"
    return widget


def duration_percentiles(title: str, query: str, *, description: str, width: int = 6) -> Widget:
    return timeseries(
        title,
        [
            event_query("p50", query, "median", "@duration"),
            event_query("p90", query, "pc90", "@duration"),
        ],
        [formula("p50", "p50", NANOSECONDS), formula("p90", "p90", NANOSECONDS)],
        description=description,
        width=width,
    )


def testing_the_test_duration_kpi() -> Widget:
    return query_value(
        "p90 PR workflow duration, GitHub (Testing the test)",
        [event_query("p90", f"{_TESTING_THE_TEST_WORKFLOW} {_GITHUB_PR_FEEDBACK}", "pc90", "@duration")],
        f"p90 / {_NS_PER_MINUTE}",
        description=(
            f"p90 over the last 7 days for GitHub's `Testing the test` workflow. {_FEEDBACK_SCOPE}\n\n"
            "Variables: branch."
        ),
        number_format=MINUTES,
        directionality="decrease_better",
    )


def testing_the_test_duration() -> Widget:
    query = f"{_TESTING_THE_TEST_WORKFLOW} {_GITHUB_PR_FEEDBACK}"
    return timeseries(
        "PR workflow duration, GitHub (Testing the test)",
        [
            event_query("p50", query, "median", "@duration", interval=DAY_MS),
            event_query("p90", query, "pc90", "@duration", interval=DAY_MS),
        ],
        [formula(f"p50 / {_NS_PER_MINUTE}", "p50", MINUTES), formula(f"p90 / {_NS_PER_MINUTE}", "p90", MINUTES)],
        description=(
            f"Daily p50 and p90 of GitHub's `Testing the test` workflow. {_FEEDBACK_SCOPE}\n\nVariables: branch."
        ),
    )


def gitlab_upstream_duration() -> Widget:
    return duration_percentiles(
        "GitLab pipeline duration (upstream only)",
        GITLAB_UPSTREAM,
        description=(
            "Duration of the upstream GitLab pipeline of system-tests.\n\n"
            "⚠️ It **excludes child pipelines**, where most jobs run: it is not the end-to-end feedback time. "
            "The overview (L0) shows that one, from the root pipeline start to the last test or SSI child "
            "completion.\n\n"
            f"{_NO_SCHEDULES_NOTE}\n\n"
            "Variables: branch, gitlab_source (child pipelines always have `parent_pipeline`)."
        ),
    )


def critical_path_split() -> Widget:
    base = (
        f"{ST_PIPELINES} -@git.is_default_branch:true -@ci.pipeline.downstream:true "
        '@ci.pipeline.name:("Testing the test" OR "DataDog/system-tests")'
    )
    return timeseries(
        "Critical path: queue vs execution (p90)",
        [
            event_query("queue", base, "pc90", "@ci.pipeline.critical_path.queue_time", group_by=["@ci.provider.name"]),
            event_query(
                "execution", base, "pc90", "@ci.pipeline.critical_path.execution_time", group_by=["@ci.provider.name"]
            ),
        ],
        [formula("queue", "queue", SECONDS), formula("execution", "execution", SECONDS)],
        description=(
            "PR feedback: p90 of the time spent queued and running on the critical path of `Testing the test` "
            "(GitHub) and of the upstream GitLab pipeline, on branches other than main (GitLab: upstream only, child "
            "pipelines excluded).\n\n⚠️ GitLab queue values (~1 s) likely exclude Kubernetes pod scheduling.\n\n"
            "Variables: provider, branch."
        ),
        display_type="bars",
    )


def job_queue_time() -> Widget:
    return timeseries(
        "Job queue time (p90)",
        [event_query("queue", ST_JOBS, "pc90", "@ci.queue_time", group_by=["@ci.provider.name"])],
        [formula("queue", "queue", SECONDS)],
        description=(
            "p90 time system-tests jobs wait for a runner.\n\n⚠️ GitLab values likely exclude Kubernetes pod "
            "scheduling.\n\nVariables: provider, branch."
        ),
    )


def tracer_job_duration() -> Widget:
    return timeseries(
        "system-tests job duration in tracer CIs (p90)",
        [event_query("p90", TRACER_ST_JOBS, "pc90", "@duration", group_by=["@ci.provider.name"])],
        [formula("p90", "p90", NANOSECONDS)],
        description=(
            "p90 duration of jobs tagged `ci.framework.name:system-tests` in tracer repositories, all branches.\n\n"
            "Variables: tracer_repos, provider."
        ),
    )


def main_pipeline_duration() -> Widget:
    query = f"{ST_MAIN_BRANCH_PIPELINES} $pipeline"
    return timeseries(
        "Pipeline duration on main (p90)",
        [event_query("p90", query, "pc90", "@duration", group_by=["@ci.pipeline.name"])],
        [formula("p90", "p90", NANOSECONDS)],
        description=(
            "p90 duration of system-tests pipelines on main, per pipeline (GitLab: upstream only; repository "
            f"maintenance workflows left out).\n\n{_NO_SCHEDULES_NOTE}\n\n"
            "Variables: provider, pipeline."
        ),
    )


def slowest_jobs() -> Widget:
    query = f"{ST_JOBS} {NO_MAINTENANCE_WORKFLOWS} $pipeline"
    return toplist(
        "Slowest jobs (p90)",
        [event_query("p90", query, "pc90", "@duration", group_by=["@ci.job.name"], group_limit=15)],
        [formula("p90", "p90", NANOSECONDS)],
        description="p90 duration per job name.\n\nVariables: provider, branch, pipeline.",
    )


def slowest_stages() -> Widget:
    query = f"{ST_JOBS} {NO_MAINTENANCE_WORKFLOWS} @ci.stage.name:* $pipeline"
    return toplist(
        "Slowest stages (p90 job duration)",
        [event_query("p90", query, "pc90", "@duration", group_by=["@ci.stage.name"], group_limit=15)],
        [formula("p90", "p90", NANOSECONDS)],
        description=(
            "p90 job duration per stage (GitLab only: GitHub jobs have no stage). SSI stages are scenario names.\n\n"
            "Variables: provider, branch, pipeline."
        ),
    )


# Cost ----------------------------------------------------------------------------------------------------------------


def _cloud_cost_query(name: str, tags: str, group_by: str | None = None, rollup: str = "daily") -> JSON:
    by = f" by {{{group_by}}}" if group_by else ""
    return {
        "name": name,
        "data_source": "cloud_cost",
        "query": f"sum:{CLOUD_COST}{{{tags}}}{by}.rollup(sum, {rollup})",
    }


CCM_LAG_SECONDS = 2 * 86400
"""Cloud Cost Management data is about 2 days late: cost KPIs end their window (and its comparison) 2 days ago."""


_COST_CAVEATS = (
    "Source: Cloud Cost Management, net amortized cost of the GitLab runner pods (Kubernetes cost allocation on "
    "`ci-project-name` / `ci-job-stage` / `ci-branch` pod labels).\n\n"
    "* About **2 days of lag**: the last two days of trends are always incomplete (KPIs skip them)\n"
    "* A **lower bound**: node capacity left unallocated is not spread over projects\n"
    "* No pipeline-source tag; template variables don't apply"
)

G1_TAGS = "ci-project-name:system-tests"
G2_TAGS = f"({TRACER_GITLAB_PROJECTS}) AND ({SYSTEM_TESTS_GITLAB_STAGES})"
"""Keep the project scope: other projects (datadog-agent...) have `e2e` / `*docker_ssi*` stages of their own."""
G3_TAGS = f"aws_member_account_id:{SSI_VMS_AWS_ACCOUNT} AND ci_pipeline_id:*"


def gitlab_cost_kpi(title: str, tags: str, description: str) -> Widget:
    # hourly rollup: daily buckets straddling the shifted window edges would be counted whole
    return query_value(
        title,
        [{**_cloud_cost_query("cost", tags, rollup="3600"), "aggregator": "sum"}],
        f"timeshift(cost, -{CCM_LAG_SECONDS})",
        description=f"{description} 7 days ending 2 days ago, compared with the 7 days before.\n\n{_COST_CAVEATS}",
        number_format=DOLLARS,
        directionality="decrease_better",
        precision=0,
    )


def gitlab_cost_trend(title: str, tags: str, group_by: str, description: str) -> Widget:
    return timeseries(
        title,
        [_cloud_cost_query("cost", tags, group_by)],
        [formula("cost", "cost", DOLLARS)],
        description=f"{description}\n\n{_COST_CAVEATS}",
        display_type="bars",
    )


def gitlab_cost_widgets() -> list[Widget]:
    g1 = "GitLab cost of the system-tests repository pipelines (G1)."
    g2 = "GitLab cost of system-tests jobs (SSI stages) in tracer and SSI repositories (G2)."
    g3 = (
        f"Cost of the AWS SSI test VMs (EC2 instances tagged `ci_pipeline_id` in account {SSI_VMS_AWS_ACCOUNT}), "
        "all repositories (G3). NAT gateway data processing in this account (~$20k/month) is not included: it has "
        "no CI tag and its attribution is unverified."
    )
    return [
        gitlab_cost_kpi("GitLab cost, system-tests repo", G1_TAGS, g1),
        gitlab_cost_kpi("GitLab cost, system-tests jobs in tracers", G2_TAGS, g2),
        gitlab_cost_kpi("AWS SSI VMs cost", G3_TAGS, g3),
        query_value(
            "GitHub runner hours, system-tests repo",
            [event_query("d", GITHUB_ST_JOBS, "sum", "@duration")],
            f"d / {NS_PER_HOUR}",
            description=(
                "GitHub job hours of the system-tests repository. No dollar figure: standard hosted runners are not "
                "billed on public repositories, the cost is concurrency and queueing.\n\nVariables: branch."
            ),
            number_format=HOURS,
            directionality="decrease_better",
            precision=0,
        ),
        gitlab_cost_trend(
            "GitLab cost per stage, system-tests repo", G1_TAGS, "ci-job-stage", g1 + " SSI stages are scenarios."
        ),
        gitlab_cost_trend("GitLab cost per tracer repository", G2_TAGS, "ci-project-name", g2),
    ]


def runner_hours(title: str, query: str, *, group_by: str, description: str) -> Widget:
    return timeseries(
        title,
        [event_query("d", query, "sum", "@duration", interval=86_400_000, group_by=[group_by])],
        [formula(f"d / {NS_PER_HOUR}", "hours", HOURS)],
        description=description,
        display_type="bars",
    )


def repo_runner_hours() -> Widget:
    return runner_hours(
        "Runner hours, system-tests repo",
        ST_JOBS,
        group_by="@ci.provider.name",
        description=(
            "Daily job hours of the system-tests repository (runner wall time, not money: runner sizes differ "
            "between providers).\n\nVariables: provider, branch."
        ),
    )


def tracer_runner_hours() -> Widget:
    return runner_hours(
        "Runner hours, system-tests jobs in tracer CIs",
        TRACER_ST_JOBS,
        group_by="@ci.provider.name",
        description=(
            "Daily hours of system-tests jobs in tracer repositories, all branches.\n\n"
            "Variables: tracer_repos, provider."
        ),
    )


def retried_jobs() -> Widget:
    query = f"{ST_JOBS} @ci.job.last_retry.status:*"
    return timeseries(
        "Retried jobs, system-tests repo",
        [event_query("n", query, interval=86_400_000, group_by=["@ci.provider.name"])],
        [formula("n", "retried jobs")],
        description=(
            "Daily jobs that needed a retry: wasted runner time and slower feedback.\n\nVariables: provider, branch."
        ),
        display_type="bars",
    )


# Coverage ------------------------------------------------------------------------------------------------------------


def _fingerprints(name: str, outcome: str | None = None) -> JSON:
    query = f"{ST_TESTS} @systest.case.outcome:{outcome}" if outcome else ST_TESTS
    return event_query(name, query, "cardinality", "@test.fingerprint_v2")


_COVERAGE_SCOPE = (
    "Distinct test cases (`@test.fingerprint_v2`: test, scenario, weblog, library) run on system-tests' main branch."
    "\n\nVariables: provider, library."
)


def test_cases_kpi() -> Widget:
    return query_value(
        "Test cases run on main",
        [_fingerprints("cases")],
        "cases",
        description=_COVERAGE_SCOPE,
        directionality="increase_better",
        precision=0,
    )


def easy_wins_kpi() -> Widget:
    return query_value(
        "Easy wins (xpassed test cases)",
        [_fingerprints("xpassed", "xpassed")],
        "xpassed",
        description="Test cases that passed despite being marked as expected to fail.\n\n" + _COVERAGE_SCOPE,
        directionality="decrease_better",
        precision=0,
    )


# Failures (L1) -------------------------------------------------------------------------------------------------------


def failure_classes() -> Widget:
    failed = (
        f"ci_level:job {ST_REPO} {NO_DDCI} {NO_HOUSEKEEPING_JOBS} {NO_MAINTENANCE_WORKFLOWS} "
        "@git.is_default_branch:true $provider $pipeline "
        "@ci.status:error -@ci.allowed_to_fail:true -@ci.job.last_retry.status:*"
    )
    classes = {
        "test": "(@error.subdomain:test OR @_dd.ci.tests.has_failed_runs:true)",
        "timeout": "@error.subdomain:timeout -@_dd.ci.tests.has_failed_runs:true",
        "runner": "@error.type:runner_system_failure",
        "other infra": (
            "-@error.subdomain:(test OR timeout) -@_dd.ci.tests.has_failed_runs:true -@error.type:runner_system_failure"
        ),
    }
    queries = [
        event_query(f"q{i}", f"{failed} {condition}", interval=86_400_000)
        for i, condition in enumerate(classes.values())
    ]
    return timeseries(
        "Failed jobs on main, by cause",
        queries,
        [formula(f"q{i}", alias) for i, alias in enumerate(classes)],
        description=(
            "Daily failed jobs on main (after retries, not allowed to fail), split by cause: test failures, "
            "timeouts, GitLab runner system failures, and other infra failures.\n\nVariables: provider, pipeline."
        ),
        display_type="bars",
    )


def main_pipeline_results() -> Widget:
    query = f"{ST_MAIN_BRANCH_PIPELINES} $pipeline"
    return timeseries(
        "Pipelines on main, by status",
        [event_query("n", query, interval=86_400_000, group_by=["@ci.status"])],
        [formula("n", "pipelines")],
        description=(
            "Daily system-tests pipelines on main (GitLab: upstream only; repository maintenance workflows left out)."
            f"\n\n{_NO_SCHEDULES_NOTE}\n\nVariables: provider, pipeline."
        ),
        display_type="bars",
    )


def testing_the_test_results() -> Widget:
    query = f"{TESTING_THE_TEST} -@git.is_default_branch:true"
    return timeseries(
        "Testing the test on PRs, by status",
        [event_query("n", query, interval=86_400_000, group_by=["@ci.status"])],
        [formula("n", "runs")],
        description=(
            "Daily `Testing the test` runs on pull requests. Failures mix broken PRs and flakiness.\n\n"
            "Variables: branch, github_event."
        ),
        display_type="bars",
    )


def retry_rate() -> Widget:
    return timeseries(
        "Retried job rate",
        [
            event_query(
                "retried", f"{ST_JOBS} @ci.job.last_retry.status:*", interval=86_400_000, group_by=["@ci.provider.name"]
            ),
            event_query("all", ST_JOBS, interval=86_400_000, group_by=["@ci.provider.name"]),
        ],
        [formula("100 * default_zero(retried) / all", "retried", PERCENT)],
        description="Daily share of jobs that needed a retry.\n\nVariables: provider, branch.",
    )


def worst_jobs_on_main() -> Widget:
    table = Table("@ci.job.name")
    jobs = Query(SYSTEM_TESTS.jobs, (NO_HOUSEKEEPING_JOBS,))
    blocking = Query(SYSTEM_TESTS.blocking_failed_jobs, (NO_HOUSEKEEPING_JOBS,))
    table.add_commit_count(jobs, "Commits")
    failed = table.add_commit_count(blocking, "Failed commits")
    table.add_commit_count(
        Query(SYSTEM_TESTS.infra_failed_jobs, (NO_HOUSEKEEPING_JOBS, f"-{RUNNER_SYSTEM_FAILURE}")),
        "Infra failed commits",
    )
    table.add_health(
        HealthQueries(Metric.GLOBAL, jobs, blocking),
        80,
        95,
        alias="Success rate",
    )
    return table.widget(
        "Jobs failing main",
        sort_column=failed,
        description=(
            "Per job name, on main:\n\n"
            "* Commits: commits where it ran\n"
            "* Failed commits: commits where it failed and made the pipeline fail (after retries, not allowed to "
            "fail), whatever the cause\n"
            "* Infra failed commits: same, excluding test failures and runner system failures (Green CI infra rule)\n"
            "* Success rate: share of its commits without failure\n\n"
            "Housekeeping jobs (`system-tests-utils` stage) are left out.\n\n"
            "Variables: provider."
        ),
    )

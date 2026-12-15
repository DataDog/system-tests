"""Widgets that point at problems in system-tests itself: slow scenarios, failing tests, infra failure causes.

Used by the core-team dashboard (L1). Nothing here repeats the overview (L0): no health SLI, feedback time, cost or
queue time, only rankings and breakdowns that name a scenario, a test, a job or an error to look at.
"""

from ._green_ci import AGGREGATOR_JOB_NAMES, Query
from ._indicators import (
    NO_DDCI,
    NO_HOUSEKEEPING_JOBS,
    NO_MAINTENANCE_WORKFLOWS,
    ST_REPO,
    TRACER_ST_JOBS,
)
from ._widgets import (
    NANOSECONDS,
    Table,
    Widget,
    event_query,
    formula,
    list_stream,
    timeseries,
    toplist,
)

DAY_MS = 86_400_000

NO_AGGREGATOR_JOBS = f"-@ci.job.name:({' OR '.join(f'"{name}"' for name in AGGREGATOR_JOB_NAMES)})"
"""Jobs that only report other jobs' status (all-jobs-are-green...): never the cause (Green CI's list)."""
ST_JOBS = (
    f"ci_level:job {ST_REPO} {NO_DDCI} {NO_HOUSEKEEPING_JOBS} {NO_MAINTENANCE_WORKFLOWS} {NO_AGGREGATOR_JOBS} "
    "$provider $branch"
)
"""system-tests jobs, all branches: slowness and infra failures don't depend on the branch."""
TRACER_JOBS = f"{TRACER_ST_JOBS} {NO_AGGREGATOR_JOBS}"

# Tests --------------------------------------------------------------------------------------------------------------

EXECUTED = "@systest.case.outcome:(passed OR failed OR error)"
"""Test runs that executed and reported a result: xfailed, xpassed and skipped ones are declared, not failing."""
FAILED = "@systest.case.outcome:(failed OR error)"
ST_TESTS = f"test_level:test {ST_REPO} $provider $branch $scenario $library"
"""Tests run by system-tests' own CI, all branches: failures on main are rare (a few a week), most come from PRs."""
TRACER_TESTS = "test_level:test @git.repository.id_v2:$tracer_repos.value @systest.case.outcome:* $scenario $library"
"""system-tests tests run by tracer CIs, all branches."""

_FAIL_RATE_HELP = (
    "* Branches: distinct branches where it failed. A failure on one branch usually comes from that branch's "
    "change; a test failing on many unrelated branches is flaky or broken\n"
    "* Failures: failed or error runs\n"
    "* Runs: test runs that executed (passed, failed or error; xfail, xpass and skip are left out)\n"
    "* Fail rate: failures / runs"
)


def _failure_table(title: str, base: str, group_key: str, *, scope: str, variables: str, height: int = 5) -> Widget:
    table = Table(group_key)
    branches = table.add_distinct_count(Query(base, (FAILED,)), "@git.branch", "Branches")
    failures = table.add_count(Query(base, (FAILED,)), "Failures")
    runs = table.add_count(Query(base, (EXECUTED,)), "Runs")
    # higher is worse: red from 5 %, yellow from 1 %
    table.add_formula(
        "Fail rate",
        f"100 * {failures} / {runs}",
        [
            {"comparator": ">=", "value": 5, "palette": "white_on_red"},
            {"comparator": ">=", "value": 1, "palette": "white_on_yellow"},
            {"comparator": "<", "value": 1, "palette": "white_on_green"},
        ],
    )
    return table.widget(
        title,
        sort_column=branches,
        description=f"{scope}\n\n{_FAIL_RATE_HELP}\n\nVariables: {variables}.",
        height=height,
    )


def failing_tests() -> Widget:
    return _failure_table(
        "Tests failing on most branches",
        ST_TESTS,
        "@test.name",
        scope="Per test (name and weblog), in system-tests' own CI, sorted by branches where it failed.",
        variables="provider, branch, scenario, library",
        height=6,
    )


def failures_by_scenario() -> Widget:
    return _failure_table(
        "Failures per scenario",
        ST_TESTS,
        "@systest.suite.context.scenario",
        scope="Per scenario, in system-tests' own CI, sorted by branches with a failure.",
        variables="provider, branch, scenario, library",
    )


def failures_by_weblog() -> Widget:
    return _failure_table(
        "Failures per weblog",
        ST_TESTS,
        "@systest.suite.context.weblog_variant",
        scope="Per weblog, in system-tests' own CI, sorted by branches with a failure.",
        variables="provider, branch, scenario, library",
    )


def failing_tests_in_tracers() -> Widget:
    return _failure_table(
        "Tests failing on most branches in tracer CIs",
        TRACER_TESTS,
        "@test.name",
        scope=(
            "Per test, in tracer CIs, sorted by branches where it failed: tests failing on many tracer branches "
            "block tracer developers, and are likely flaky or broken."
        ),
        variables="tracer_repos, scenario, library",
        height=6,
    )


def failures_per_day_by_scenario() -> Widget:
    return timeseries(
        "Failed test runs per scenario",
        [event_query("n", f"{ST_TESTS} {FAILED}", interval=DAY_MS, group_by=["@systest.suite.context.scenario"])],
        [formula("n", "failed runs")],
        description=(
            "Daily failed test runs in system-tests' own CI, all branches, for the 10 scenarios with most "
            "failures: a spike points at a regression or a flaky scenario.\n\n"
            "Variables: provider, branch, scenario, library."
        ),
        display_type="bars",
        width=12,
    )


# Slowness -----------------------------------------------------------------------------------------------------------

GITLAB_SCENARIO_RUNS = f"{ST_JOBS} @ci.provider.name:gitlab @system-tests.job_type:run $pipeline"
"""GitLab runs one scenario per job, named system_tests_run_<library>_<SCENARIO>_<weblog>."""


def slowest_scenario_runs() -> Widget:
    return toplist(
        "Slowest scenario runs (GitLab)",
        [event_query("p90", GITLAB_SCENARIO_RUNS, "pc90", "@duration", group_by=["@ci.job.name"], group_limit=20)],
        [formula("p90", "p90", NANOSECONDS)],
        description=(
            "p90 duration of GitLab jobs running one scenario, named `system_tests_run_<library>_<SCENARIO>_"
            "<weblog>`. GitHub runs many scenarios per job, so it has no per-scenario duration.\n\n"
            "Variables: provider, branch, pipeline."
        ),
        limit=20,
        width=6,
    )


def slowest_ssi_scenarios() -> Widget:
    query = f"{ST_JOBS} @ci.provider.name:gitlab @ci.stage.name:* $pipeline"
    return toplist(
        "Slowest stages (GitLab, SSI stages are scenarios)",
        [event_query("p90", query, "pc90", "@duration", group_by=["@ci.stage.name"], group_limit=20)],
        [formula("p90", "p90", NANOSECONDS)],
        description=(
            "p90 job duration per GitLab stage. In SSI pipelines, the stage is the scenario.\n\n"
            "Variables: provider, branch, pipeline."
        ),
        limit=20,
        width=6,
    )


def slowest_weblog_builds() -> Widget:
    query = f"{ST_JOBS} @system-tests.job_type:build $pipeline"
    return toplist(
        "Slowest weblog builds (GitLab)",
        [event_query("p90", query, "pc90", "@duration", group_by=["@ci.job.name"], group_limit=20)],
        [formula("p90", "p90", NANOSECONDS)],
        description="p90 duration of GitLab weblog build jobs.\n\nVariables: provider, branch, pipeline.",
        limit=20,
        width=6,
    )


def slowest_github_jobs() -> Widget:
    query = f"{ST_JOBS} @ci.provider.name:github $pipeline"
    return toplist(
        "Slowest GitHub jobs",
        [event_query("p90", query, "pc90", "@duration", group_by=["@ci.job.name"], group_limit=20)],
        [formula("p90", "p90", NANOSECONDS)],
        description=(
            "p90 duration per GitHub job (Nightly, Testing the test...): end-to-end shards run many scenarios.\n\n"
            "Variables: provider, branch, pipeline."
        ),
        limit=20,
        width=6,
    )


def slowest_tracer_jobs() -> Widget:
    return toplist(
        "Slowest system-tests jobs in tracer CIs",
        [event_query("p90", TRACER_JOBS, "pc90", "@duration", group_by=["@ci.job.name"], group_limit=20)],
        [formula("p90", "p90", NANOSECONDS)],
        description=(
            "p90 duration per job tagged `ci.framework.name:system-tests` in tracer repositories, all branches.\n\n"
            "Variables: tracer_repos, provider."
        ),
        limit=20,
        width=12,
    )


# Infra failures -----------------------------------------------------------------------------------------------------

_INFRA = "@ci.status:error -@ci.allowed_to_fail:true -@error.subdomain:test -@_dd.ci.tests.has_failed_runs:true"
"""Failed jobs not caused by a test (Green CI's infra rule, retried attempts included: every failure costs time)."""
ST_INFRA_FAILURES = f"{ST_JOBS} {_INFRA}"
TRACER_INFRA_FAILURES = f"{TRACER_JOBS} {_INFRA}"
ERROR_CLUSTER = "@_dd.ci.job.error_cluster.name"
_CLUSTER_HELP = "Error cluster: Datadog's grouping of similar job error messages."


def infra_failures_by_cause() -> Widget:
    return timeseries(
        "Infra failures per day, by cause (system-tests repo)",
        [event_query("n", ST_INFRA_FAILURES, interval=DAY_MS, group_by=[ERROR_CLUSTER])],
        [formula("n", "failed jobs")],
        description=(
            "Daily system-tests jobs that failed without a test failure, retries included, for the 10 most "
            f"frequent error clusters. {_CLUSTER_HELP}\n\nVariables: provider, branch."
        ),
        display_type="bars",
        width=12,
    )


def _top_causes(title: str, query: str, facet: str, *, description: str, width: int = 4) -> Widget:
    return toplist(
        title,
        [event_query("n", query, group_by=[facet], group_limit=15)],
        [formula("n", "failed jobs")],
        description=description,
        limit=15,
        width=width,
    )


def infra_failure_causes() -> list[Widget]:
    st = "system-tests jobs that failed without a test failure, retries included"
    return [
        _top_causes(
            "Top infra causes · system-tests repo",
            ST_INFRA_FAILURES,
            ERROR_CLUSTER,
            description=f"{st}, per error cluster. {_CLUSTER_HELP}\n\nVariables: provider, branch.",
        ),
        _top_causes(
            "Top infra causes · error subdomain",
            ST_INFRA_FAILURES,
            "@error.subdomain",
            description=f"{st}, per error subdomain (build, dependencies, setup, timeout...).\n\n"
            "Variables: provider, branch.",
        ),
        _top_causes(
            "Jobs failing most on infra · system-tests repo",
            ST_INFRA_FAILURES,
            "@ci.job.name",
            description=f"{st}, per job name.\n\nVariables: provider, branch.",
        ),
        _top_causes(
            "Top infra causes · tracer CIs",
            TRACER_INFRA_FAILURES,
            ERROR_CLUSTER,
            description=(
                "system-tests jobs in tracer CIs that failed without a test failure, retries included, per error "
                f"cluster. {_CLUSTER_HELP}\n\nVariables: tracer_repos, provider."
            ),
            width=6,
        ),
        _top_causes(
            "Jobs failing most on infra · tracer CIs",
            TRACER_INFRA_FAILURES,
            "@ci.job.name",
            description=(
                "system-tests jobs in tracer CIs that failed without a test failure, retries included, per job "
                "name.\n\nVariables: tracer_repos, provider."
            ),
            width=6,
        ),
    ]


def retried_jobs_by_name() -> Widget:
    return _top_causes(
        "Jobs retried most (system-tests repo)",
        f"{ST_JOBS} @ci.job.last_retry.status:*",
        "@ci.job.name",
        description=(
            "system-tests jobs that needed a retry, per job name: flaky infra or flaky jobs.\n\n"
            "Variables: provider, branch."
        ),
        width=6,
    )


def latest_infra_failures() -> Widget:
    return list_stream(
        "Latest infra failures (system-tests repo)",
        ST_INFRA_FAILURES,
        ["@ci.job.name", ERROR_CLUSTER, "@error.message", "@git.branch", "@ci.provider.name"],
        description=(
            "Latest system-tests jobs that failed without a test failure, with their error, to open and "
            "investigate.\n\nVariables: provider, branch."
        ),
        width=6,
        height=5,
    )

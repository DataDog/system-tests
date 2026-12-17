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
    HOURS,
    NANOSECONDS,
    NS_PER_HOUR,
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
ST_RANKED_JOBS = (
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

PR_ONLY = "-@git.is_default_branch:true"
"""Durations of the system-tests repo are measured on PR CI (branches other than main): that's where developers wait.
Pipelines on main (GitLab, Nightly) don't block anyone."""
ST_PR_JOBS = f"{ST_RANKED_JOBS} {PR_ONLY}"
_PR_SCOPE = "On system-tests PR CI (branches other than main)."
_TRACER_SCOPE = "In tracer CIs, all branches."

_STEPS = "ci_level:step @ci.provider.name:github -@ci.status:skipped"
SCENARIO_STEPS = "@ci.step.name:*scenario"
"""The GitHub end-to-end workflow runs one step per scenario, `Run <SCENARIO> scenario`. Steps of scenarios that are
not selected are recorded as skipped, with no duration: they are left out."""
ST_PR_STEPS = f"{_STEPS} {ST_REPO} {PR_ONLY} $branch"
TRACER_STEPS = (
    f'{_STEPS} @git.repository.id_v2:$tracer_repos.value @ci.pipeline.name:("System Tests" OR "Run system tests")'
)
"""Steps carry no `ci.framework.name` tag: tracer workflows running system-tests are found by name."""


def _scenario_steps_p90(title: str, query: str, *, scope: str, variables: str) -> Widget:
    return toplist(
        title,
        [
            event_query(
                "p90", f"{query} {SCENARIO_STEPS}", "pc90", "@duration", group_by=["@ci.step.name"], group_limit=20
            )
        ],
        [formula("p90", "p90", NANOSECONDS)],
        description=(
            f"p90 duration of each scenario (GitHub `Run <SCENARIO> scenario` steps). {scope} GitLab SSI scenarios "
            f"are in the stage widgets below.\n\nVariables: {variables}."
        ),
        limit=20,
        width=6,
    )


def _scenario_steps_total(title: str, query: str, *, scope: str, variables: str) -> Widget:
    return toplist(
        title,
        [event_query("t", f"{query} {SCENARIO_STEPS}", "sum", "@duration", group_by=["@ci.step.name"], group_limit=20)],
        [formula(f"t / {NS_PER_HOUR}", "hours", HOURS)],
        description=(
            "Total runner time spent in each scenario (GitHub `Run <SCENARIO> scenario` steps): duration times runs, "
            f"where speeding up a scenario saves the most CI time. {scope}\n\nVariables: {variables}."
        ),
        limit=20,
        width=6,
    )


def slowest_scenarios_pr() -> Widget:
    return _scenario_steps_p90("Slowest scenarios · system-tests PRs", ST_PR_STEPS, scope=_PR_SCOPE, variables="branch")


def slowest_scenarios_tracers() -> Widget:
    return _scenario_steps_p90(
        "Slowest scenarios · tracer CIs", TRACER_STEPS, scope=_TRACER_SCOPE, variables="tracer_repos"
    )


def scenario_time_pr() -> Widget:
    return _scenario_steps_total(
        "CI time per scenario · system-tests PRs", ST_PR_STEPS, scope=_PR_SCOPE, variables="branch"
    )


def scenario_time_tracers() -> Widget:
    return _scenario_steps_total(
        "CI time per scenario · tracer CIs", TRACER_STEPS, scope=_TRACER_SCOPE, variables="tracer_repos"
    )


def _weblog_builds(title: str, query: str, *, scope: str, variables: str) -> Widget:
    return toplist(
        title,
        [
            event_query(
                "p90",
                f'{query} @ci.step.name:"Build weblog" @ci.job.name:*Build*',
                "pc90",
                "@duration",
                group_by=["@ci.job.name"],
                group_limit=20,
            )
        ],
        [formula("p90", "p90", NANOSECONDS)],
        description=(
            "p90 duration of the GitHub `Build weblog` step of build jobs (`Build end-to-end (<weblog>)`); end-to-end "
            f"jobs, which also have this step, are left out. {scope}\n\n"
            f"Variables: {variables}."
        ),
        limit=20,
        width=6,
    )


def slowest_weblog_builds_pr() -> Widget:
    return _weblog_builds("Slowest weblog builds · system-tests PRs", ST_PR_STEPS, scope=_PR_SCOPE, variables="branch")


def slowest_weblog_builds_tracers() -> Widget:
    return _weblog_builds(
        "Slowest weblog builds · tracer CIs", TRACER_STEPS, scope=_TRACER_SCOPE, variables="tracer_repos"
    )


def slowest_ssi_stages_pr() -> Widget:
    query = f"{ST_PR_JOBS} @ci.provider.name:gitlab @ci.stage.name:*"
    return toplist(
        "Slowest stages · system-tests PRs (GitLab, SSI stages are scenarios)",
        [event_query("p90", query, "pc90", "@duration", group_by=["@ci.stage.name"], group_limit=20)],
        [formula("p90", "p90", NANOSECONDS)],
        description=(
            f"p90 job duration per GitLab stage. In SSI pipelines, the stage is the scenario. {_PR_SCOPE}\n\n"
            "Variables: provider, branch."
        ),
        limit=20,
        width=6,
    )


def slowest_ssi_stages_tracers() -> Widget:
    query = f"{TRACER_JOBS} @ci.provider.name:gitlab @ci.stage.name:*"
    return toplist(
        "Slowest stages · tracer CIs (GitLab, SSI stages are scenarios)",
        [event_query("p90", query, "pc90", "@duration", group_by=["@ci.stage.name"], group_limit=20)],
        [formula("p90", "p90", NANOSECONDS)],
        description=(
            "p90 duration of system-tests jobs per GitLab stage in tracer repositories, all branches. In SSI "
            "pipelines, the stage is the scenario.\n\nVariables: tracer_repos, provider."
        ),
        limit=20,
        width=6,
    )


def tracer_job_duration_by_repo() -> Widget:
    return timeseries(
        "system-tests job duration per tracer repository (p90)",
        [event_query("p90", TRACER_JOBS, "pc90", "@duration", group_by=["@git.repository.id_v2"], group_limit=22)],
        [formula("p90", "p90", NANOSECONDS)],
        description=(
            "Daily p90 duration of jobs tagged `ci.framework.name:system-tests` in tracer repositories, all "
            "branches: a rising line points at a repository whose system-tests jobs got slower.\n\n"
            "Variables: tracer_repos, provider."
        ),
        width=12,
    )


# Infra failures -----------------------------------------------------------------------------------------------------

_PR_CHECKS = '-@ci.job.name:("Fail if target branch is specified" OR "lint / lint")'
"""GitHub PR checks that fail on the PR's content (policy, lint), not on infra."""
_INFRA = (
    "@ci.status:error -@ci.allowed_to_fail:true -@error.subdomain:test -@_dd.ci.tests.has_failed_runs:true "
    f"{_PR_CHECKS}"
)
"""Failed jobs not caused by a test (Green CI's infra rule, retried attempts included: every failure costs time)."""
ST_INFRA_FAILURES = f"{ST_RANKED_JOBS} {_INFRA}"
TRACER_INFRA_FAILURES = f"{TRACER_JOBS} {_INFRA}"
ERROR_CLUSTER = "@_dd.ci.job.error_cluster.name"
_CLUSTER_HELP = "Error cluster: Datadog's grouping of similar job error messages."


_BRANCH_HELP = (
    "* Branches: distinct branches hit. A cause hitting one branch usually comes from that branch's change (a "
    "manifest version, a secret check...); a cause hitting many branches is a real infra problem\n"
    "* Failed jobs: failed jobs (retries included)"
)


def infra_branches_by_cause() -> Widget:
    return timeseries(
        "Branches hit by infra failures per day, by cause (system-tests repo)",
        [event_query("n", ST_INFRA_FAILURES, "cardinality", "@git.branch", interval=DAY_MS, group_by=[ERROR_CLUSTER])],
        [formula("n", "branches")],
        description=(
            "Daily distinct branches with a system-tests job failing without a test failure, per error cluster (top "
            f"10): a cause hitting many branches at once is a real infra problem. {_CLUSTER_HELP}\n\n"
            "Variables: provider, branch."
        ),
        display_type="bars",
        width=12,
    )


def _cause_table(title: str, base: str, group_key: str, *, scope: str, variables: str, width: int = 6) -> Widget:
    table = Table(group_key)
    branches = table.add_distinct_count(Query(base), "@git.branch", "Branches")
    table.add_count(Query(base), "Failed jobs")
    return table.widget(
        title,
        sort_column=branches,
        description=f"{scope}\n\n{_BRANCH_HELP}\n\nVariables: {variables}.",
        width=width,
        height=5,
    )


def infra_failure_causes() -> list[Widget]:
    st = "system-tests jobs failing without a test failure, all branches"
    tracer = "system-tests jobs in tracer CIs failing without a test failure, all branches"
    return [
        _cause_table(
            "Infra causes · system-tests repo",
            ST_INFRA_FAILURES,
            ERROR_CLUSTER,
            scope=f"{st}, per error cluster. {_CLUSTER_HELP}",
            variables="provider, branch",
        ),
        _cause_table(
            "Infra causes · tracer CIs",
            TRACER_INFRA_FAILURES,
            ERROR_CLUSTER,
            scope=f"{tracer}, per error cluster. {_CLUSTER_HELP}",
            variables="tracer_repos, provider",
        ),
        _cause_table(
            "Jobs failing on infra · system-tests repo",
            ST_INFRA_FAILURES,
            "@ci.job.name",
            scope=f"{st}, per job name.",
            variables="provider, branch",
        ),
        _cause_table(
            "Jobs failing on infra · tracer CIs",
            TRACER_INFRA_FAILURES,
            "@ci.job.name",
            scope=f"{tracer}, per job name.",
            variables="tracer_repos, provider",
        ),
    ]


def latest_infra_failures() -> Widget:
    return list_stream(
        "Latest infra failures (system-tests repo)",
        ST_INFRA_FAILURES,
        ["@ci.job.name", ERROR_CLUSTER, "@error.message", "@git.branch", "@ci.provider.name"],
        description=(
            "Latest system-tests jobs that failed without a test failure, with their error, to open and "
            "investigate.\n\nVariables: provider, branch."
        ),
        width=12,
        height=5,
    )

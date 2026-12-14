"""Green CI SLI queries and health formula, so that headline indicators reconcile with Green CI.

Ported from DataDog/ci-checks `ci_checks/utilities/queries.py` (QueryFactory, HealthFormula) at origin/main b8bd9ec
(2026-12-11). Only the metrics used by system-tests dashboards are ported. When Green CI changes a definition, update
this module and the pinned strings in tests/test_the_test/test_dashboards.py together.

Definitions, in short:

* unit: a commit, counted as the daily number of distinct `@git.commit.sha`
* scope: default branches only, without DDCI, PR/workflow_dispatch/dynamic GitHub events, GitHub-owned workflows,
  and jobs excluded with `@green_ci.excluded:true`
* health: share of commits without failure, over a rolling window (7 days for every system-tests dashboard)
* infra failure: a job failing after retries, making its pipeline fail, not allowed to fail and not caused by a test
"""

from dataclasses import dataclass
from enum import StrEnum

DAY_MS = 86_400_000
SLI_DAYS = 7
"""Rolling window of every health indicator: Green CI's headline window (APM - Green CI, breakdown dashboard)."""

TRACER_REPOSITORIES = (
    "*datadog/auto_inject",
    "*datadog/datadog-lambda-go",
    "*datadog/datadog-lambda-js",
    "*datadog/datadog-lambda-python",
    "*datadog/datadog-lambda-rb",
    "*datadog/dd-trace-cpp",
    "*datadog/dd-trace-dotnet",
    "*datadog/dd-trace-dotnet-aws-lambda-layer",
    "*datadog/dd-trace-go",
    "*datadog/dd-trace-java",
    "*datadog/dd-trace-java-docker-build",
    "*datadog/dd-trace-js",
    "*datadog/dd-trace-php",
    "*datadog/dd-trace-py",
    "*datadog/dd-trace-rb",
    "*datadog/dd-trace-rs",
    "*datadog/httpd-datadog",
    "*datadog/kong-plugin-ddtrace",
    "*datadog/libdatadog",
    "*datadog/nginx-datadog",
    "*datadog/orchestrion",
    "*ddoghq/auto_inject",
)
"""Repositories of Green CI's non-framework guilds (`Guild.get_all_repositories_v2()`), its default scope."""

SYSTEM_TESTS_REPOSITORY = "*datadog/system-tests"

AGGREGATOR_JOB_NAMES = (
    "merge-gate",  # dd-trace-php
    "all-green",  # dd-trace-js
    "all-jobs-are-green",  # dd-trace-rb, dd-trace-go
    "system-tests finished",  # dd-trace-py
    "Dynamic Checks Summary",  # dd-trace-go
    "OTelc Integration Tests",  # dd-trace-go
    "Orchestrion Integration Tests",  # dd-trace-go
    "Check system tests success",  # dd-trace-java
)
"""Jobs that only report the status of other jobs: excluded from every job query."""

SSI_STAGE_NAMES = ("*AUTO_INJECTION*", "DOCKER_SSI*", "K8S_LIB_INJECTION*", "SSI_TESTS")
"""Stages running system-tests SSI and auto-injection scenarios"""

SSI_STAGES = f"@ci.stage.name:({' OR '.join(SSI_STAGE_NAMES)})"
SYSTEM_TESTS_JOBS = "@ci.framework.name:system-tests"
RUNNER_SYSTEM_FAILURE = "@error.type:runner_system_failure"


class Metric(StrEnum):
    GLOBAL = "CI health"
    TESTS = "Tests health"
    INFRA = "Infra health"
    SYSTEM_TESTS = "System Tests health"
    SYSTEM_TESTS_E2E = "System Tests E2E health"
    SYSTEM_TESTS_SSI = "System Tests SSI health"


METRIC_DESCRIPTIONS: dict[Metric, str] = {
    Metric.GLOBAL: "share of commits whose pipelines all succeeded",
    Metric.TESTS: "share of commits without any failed test",
    Metric.INFRA: "share of commits without any infra failure",
    Metric.SYSTEM_TESTS: "share of commits running system-tests jobs without a system-tests infra failure",
    Metric.SYSTEM_TESTS_E2E: "same as System Tests health, on end-to-end and parametric jobs only",
    Metric.SYSTEM_TESTS_SSI: "same as System Tests health, on SSI and auto-injection jobs only",
}


@dataclass(frozen=True)
class Query:
    """A search query made of a base and filters, combined on graphs.

    Tables use the base as their query, and filters as a column filter, like Green CI does.
    """

    base: str
    filters: tuple[str, ...] = ()

    def __str__(self) -> str:
        return " ".join((self.base, *self.filters))

    def with_filters(self, *filters: str) -> "Query":
        return Query(self.base, (*self.filters, *filters))


@dataclass(frozen=True)
class HealthQueries:
    metric: Metric
    all_query: Query
    fail_query: Query


class GreenCiQueries:
    """Green CI SLI queries on `repositories`, narrowed by `scope` items (usually template variables).

    `repositories` is either a template variable value (`$tracer_repos.value`) or a list of repository ids.
    """

    def __init__(self, repositories: str | tuple[str, ...], scope: tuple[str, ...] = ()) -> None:
        self._repositories = repositories if isinstance(repositories, str) else f"({' OR '.join(repositories)})"
        self._scope = scope

    @property
    def pipelines(self) -> str:
        return self._ci_level("pipeline")

    @property
    def jobs(self) -> str:
        return self._ci_level("job")

    @property
    def infra_failed_jobs(self) -> str:
        """Jobs failed after retries, making the pipeline fail, not allowed to fail and not caused by a test."""
        return self._ci_level(
            "job",
            "@ci.status:error",
            "@ci.pipeline.status:error",
            "-@ci.allowed_to_fail:true",
            "-@ci.job.last_retry.status:*",
            "-@error.subdomain:test",
            "-@_dd.ci.tests.has_failed_runs:true",
        )

    @property
    def blocking_failed_jobs(self) -> str:
        """Like `infra_failed_jobs`, test failures included: not a Green CI metric, used to rank failing jobs."""
        return self._ci_level(
            "job",
            "@ci.status:error",
            "@ci.pipeline.status:error",
            "-@ci.allowed_to_fail:true",
            "-@ci.job.last_retry.status:*",
        )

    @property
    def tests(self) -> str:
        return " ".join(
            (
                "test_level:test",
                "@git.is_default_branch:true",
                f"@git.repository.id_v2:{self._repositories}",
                *self._scope,
            )
        )

    def get(self, metric: Metric) -> HealthQueries:
        system_tests_errors = (f"-{RUNNER_SYSTEM_FAILURE}",)
        e2e = f"{SYSTEM_TESTS_JOBS} -{SSI_STAGES}"
        ssi = f"{SYSTEM_TESTS_JOBS} {SSI_STAGES}"

        match metric:
            case Metric.GLOBAL:
                return HealthQueries(metric, Query(self.pipelines), Query(self.pipelines, ("@ci.status:error",)))
            case Metric.TESTS:
                return HealthQueries(metric, Query(self.tests), Query(self.tests, ("@test.final_status:fail",)))
            case Metric.INFRA:
                return HealthQueries(metric, Query(self.pipelines), Query(self.infra_failed_jobs))
            case Metric.SYSTEM_TESTS:
                return HealthQueries(
                    metric,
                    Query(self.jobs, (SYSTEM_TESTS_JOBS,)),
                    Query(self.infra_failed_jobs, (SYSTEM_TESTS_JOBS, *system_tests_errors)),
                )
            case Metric.SYSTEM_TESTS_E2E:
                return HealthQueries(
                    metric, Query(self.jobs, (e2e,)), Query(self.infra_failed_jobs, (e2e, *system_tests_errors))
                )
            case Metric.SYSTEM_TESTS_SSI:
                return HealthQueries(
                    metric, Query(self.jobs, (ssi,)), Query(self.infra_failed_jobs, (ssi, *system_tests_errors))
                )

    def _ci_level(self, ci_level: str, *extra_items: str) -> str:
        items = [
            f"ci_level:{ci_level}",
            "-@ci.provider.name:DDCI",
            "@git.is_default_branch:true",
            "-@green_ci.excluded:true",
            "-@github.event:(pull_request OR workflow_dispatch OR dynamic)",
            '-@ci.pipeline.name:("Dependabot Updates" OR "Dependency Graph" OR "CodeQL - Code Quality" '
            "OR Copilot OR pages-build-deployment)",
        ]
        if ci_level == "job":
            items.append(f"-@ci.job.name:({' OR '.join(f'"{name}"' for name in AGGREGATOR_JOB_NAMES)})")

        items.append(f"@git.repository.id_v2:{self._repositories}")
        items.extend(extra_items)
        items.extend(self._scope)
        return " ".join(items)


def health_formula(all_name: str, fail_name: str, days: int = SLI_DAYS) -> str:
    """Green CI's health: share of commits without failure, on daily commit counts summed over `days` days.

    A `days * 86400`-second window covers `days + 1` daily buckets: one second less keeps it at `days` buckets.
    """
    seconds = days * 86400 - 1

    def rollup(name: str) -> str:
        return f"moving_rollup(default_zero({name}), {seconds}, 'sum')"

    return f"100 * ({rollup(all_name)} - {rollup(fail_name)}) / {rollup(all_name)}"

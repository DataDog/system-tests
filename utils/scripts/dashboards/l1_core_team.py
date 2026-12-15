"""L1: system-tests - Core team: find what to fix in system-tests.

Rankings and breakdowns that name a scenario, a test, a job or an error: slow scenarios, failing tests, infra failure
causes. Health, feedback time, cost and queue time are on the overview (L0) and not repeated here.
"""

from . import _indicators as ind
from . import _issues as issues
from ._registry import TAGS, dashboard_link
from ._widgets import JSON, dashboard, group, note

TITLE = "system-tests - Core team"

DESCRIPTION = """\
Find what to fix in system-tests: slow scenarios, failing tests, causes of infra failures. Managed as code in \
DataDog/system-tests (utils/scripts/dashboards): edits in the UI are overwritten on the next publish."""

VARIABLES = ("provider", "branch", "scenario", "library", "tracer_repos")


def _header() -> JSON:
    return group(
        "About this dashboard",
        [
            note(
                "**What to fix in system-tests.** Each widget names a scenario, a test, a job or an error to look "
                "at: slow scenario runs, tests with a high fail rate, the causes of infra failures. Health, "
                f"feedback time, cost and queue time are on the {dashboard_link('l0-management', 'overview (L0)')}."
                "\n\n`scenario` and `library` filter test widgets; `branch` filters system-tests widgets; "
                "`tracer_repos` filters tracer CI widgets. Each widget description lists its variables.",
                height=2,
            )
        ],
        background="gray",
    )


def _failing_tests() -> JSON:
    return group(
        "Failing tests",
        [
            issues.failing_tests(),
            issues.failures_by_scenario(),
            issues.failures_by_weblog(),
            issues.failures_per_day_by_scenario(),
            issues.failing_tests_in_tracers(),
        ],
    )


def _slow() -> JSON:
    return group(
        "Slow scenarios (system-tests PRs and tracer CIs)",
        [
            issues.slowest_scenarios_pr(),
            issues.slowest_scenarios_tracers(),
            issues.scenario_time_pr(),
            issues.scenario_time_tracers(),
            issues.slowest_weblog_builds_pr(),
            issues.slowest_weblog_builds_tracers(),
            issues.slowest_ssi_stages_pr(),
            issues.slowest_ssi_stages_tracers(),
            issues.tracer_job_duration_by_repo(),
        ],
        background="vivid_purple",
    )


def _infra() -> JSON:
    return group(
        "Infra failures",
        [
            issues.infra_branches_by_cause(),
            *issues.infra_failure_causes(),
            issues.latest_infra_failures(),
        ],
        background="vivid_orange",
    )


def build() -> JSON:
    return dashboard(
        TITLE,
        DESCRIPTION,
        [_header(), _failing_tests(), _slow(), _infra()],
        [ind.TEMPLATE_VARIABLES[name] for name in VARIABLES],
        tags=TAGS,
    )

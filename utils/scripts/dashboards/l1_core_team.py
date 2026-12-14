"""L1: system-tests core-team overview: health and duration of the system-tests CI and of its runs in tracer CIs.

Each section links to the L2 investigation dashboards once they exist (failures, duration, tests & ownership,
tracer integration).
"""

from . import _indicators as ind
from ._green_ci import Metric
from ._registry import TAGS, dashboard_link
from ._widgets import JSON, dashboard, group, note

TITLE = "system-tests - Core team overview (L1)"

DESCRIPTION = """\
Health and duration of the system-tests CI, for the system-tests core team. Managed as code in DataDog/system-tests \
(utils/scripts/dashboards): edits in the UI are overwritten on the next publish."""

VARIABLES = ("provider", "branch", "pipeline", "github_event", "gitlab_source", "tracer_repos")

L2_DASHBOARDS = (
    ("Failures", "by library, scenario, weblog and job; error subdomains; timeouts; PR failures"),
    ("Duration", "per scenario; weblog build per language; queue time per runner; ARM vs x86"),
    ("Tests & ownership", "test outcomes, disappearing tests, easy wins, declarations per owner"),
    ("Tracer integration", "per tracer repository: setup and weblog build success and duration"),
)


def _header() -> JSON:
    planned = "\n".join(f"* {name} (planned): {scope}" for name, scope in L2_DASHBOARDS)
    return group(
        "About this dashboard",
        [
            note(
                "**system-tests CI health and duration.** Health KPIs and trends use Green CI definitions (default "
                "branches, distinct commits, 7-day window); other widgets follow the time frame and variables listed "
                "in their description.\n\n"
                f"Up: {dashboard_link('l0-management', 'management view (L0)')}. Investigation dashboards:\n\n"
                f"{planned}",
                height=3,
            )
        ],
        background="gray",
    )


def _health() -> JSON:
    return group(
        "Health",
        [
            ind.repo_health_kpi(Metric.GLOBAL, "Repo CI health (main)"),
            ind.repo_health_kpi(Metric.INFRA, "Repo infra health (main)", red_below=80, green_from=95),
            ind.repo_health_kpi(Metric.TESTS, "Repo tests health (main)", red_below=90, green_from=95),
            ind.tracer_health_kpi(Metric.SYSTEM_TESTS, "system-tests health in tracer CIs"),
            ind.repo_health_trend(),
            ind.failure_classes(),
            ind.main_pipeline_results(),
            ind.testing_the_test_results(),
            ind.worst_jobs_on_main(),
            ind.retry_rate(),
            ind.tracer_health_trend(),
            ind.tracer_health_table(),
        ],
    )


def _duration() -> JSON:
    return group(
        "Duration",
        [
            ind.testing_the_test_duration(),
            ind.gitlab_upstream_duration(),
            ind.main_pipeline_duration(),
            ind.critical_path_split(),
            ind.job_queue_time(),
            ind.tracer_job_duration(),
            ind.slowest_jobs(),
            ind.slowest_stages(),
        ],
        background="vivid_purple",
    )


def build() -> JSON:
    return dashboard(
        TITLE,
        DESCRIPTION,
        [_header(), _health(), _duration()],
        [ind.TEMPLATE_VARIABLES[name] for name in VARIABLES],
        tags=TAGS,
    )

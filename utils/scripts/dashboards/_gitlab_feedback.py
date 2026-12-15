"""Pipeline-level GitLab feedback from the CI Visibility parent and child events."""

from textwrap import dedent
from typing import Literal

from ._green_ci import SYSTEM_TESTS_REPOSITORY, TRACER_REPOSITORIES
from ._widgets import HIDDEN_CUSTOM_LINKS, JSON, MINUTES, Widget


def _daily_percentiles(*, by_repo: bool) -> str:
    repo_column = "repo, " if by_repo else ""
    repo_order = ", repo" if by_repo else ""
    return dedent(f"""\
        SELECT {repo_column}DATE_TRUNC('day', finished_at) AS day,
               APPROX_PERCENTILE(0.5) WITHIN GROUP (ORDER BY minutes) AS p50,
               APPROX_PERCENTILE(0.9) WITHIN GROUP (ORDER BY minutes) AS p90
        FROM runs
        WHERE minutes > 0 AND dd.matches('gitlab', $provider)
        GROUP BY {repo_column}DATE_TRUNC('day', finished_at)
        ORDER BY DATE_TRUNC('day', finished_at){repo_order}
        """).strip()  # noqa: S608


def _pipelines(event_filter: str) -> str:
    # These filter fragments come from the fixed repository list and code below.
    # User-selected dashboard values are bound separately by dd.matches.
    return dedent(f"""\
        SELECT *
        FROM dd.ci_pipelines(
          columns => ARRAY['timestamp', '@ci.pipeline.id', '@gitlab.upstream.pipeline_id',
                           '@git.repository.id_v2', '@git.branch', '@start', '@duration'],
          event_type => 'pipeline',
          filter => '{event_filter}'
        ) AS (finished_at TIMESTAMP, pipeline_id VARCHAR, parent_id VARCHAR, repo VARCHAR,
              branch VARCHAR, start_ns VARCHAR, duration_ns BIGINT)
        """).strip()  # noqa: S608


def _e2e_runs(event_filter: str, *, tracer: bool) -> str:
    # Each child can report the same parent clock across hundreds of jobs. Recover the setup
    # clock from their timestamps and measures, then take the last reported completion per root.
    repo_filter = "AND dd.matches(p.repo, $tracer_repos)" if tracer else ""
    return dedent(f"""\
        measured_children AS (
          SELECT pipeline_id, repo, MAX(finished_at) AS finished_at, MAX(elapsed_s) AS elapsed_s,
                 MIN(EXTRACT(EPOCH FROM finished_at) - elapsed_s) AS setup_epoch
          FROM dd.ci_pipelines(
            columns => ARRAY['timestamp', '@ci.pipeline.id', '@git.repository.id_v2', '@system-tests.total_duration'],
            event_type => 'job',
            filter => '{event_filter} @system-tests.total_duration:>0 @ci.job.name:system_tests_run_*'
          ) AS (finished_at TIMESTAMP, pipeline_id VARCHAR, repo VARCHAR, elapsed_s BIGINT)
          GROUP BY pipeline_id, repo
        ),
        runs AS (
          SELECT p.repo AS repo, MAX(j.finished_at) AS finished_at,
                 MAX(j.elapsed_s + j.setup_epoch - CAST(p.start_ns AS BIGINT) / 1000000000.0) / 60.0 AS minutes
          FROM measured_children j
          JOIN pipelines c ON j.pipeline_id = c.pipeline_id AND j.repo = c.repo
          JOIN pipelines p ON c.parent_id = p.pipeline_id AND c.repo = p.repo
          WHERE p.parent_id IS NULL AND dd.matches(p.branch, $branch)
            {repo_filter}
          GROUP BY p.pipeline_id, p.repo
        )
        """).strip()  # noqa: S608


def _ssi_runs(event_filter: str, *, tracer: bool) -> str:
    # SSI has no elapsed measure. Its named child workflows finish after the triggering
    # bridge, and tracer CI can nest the SSI workflow one level deeper than system-tests.
    repo_filter = "AND dd.matches(p.repo, $tracer_repos)" if tracer else ""
    children = _pipelines(f"{event_filter} @gitlab.workflow.name:*SSI* @gitlab.upstream.pipeline_id:*")
    return dedent(f"""\
        ssi_children AS (
        {children}
        ),
        runs AS (
          SELECT p.repo AS repo, MAX(c.finished_at) AS finished_at,
                 (MAX(CAST(c.start_ns AS BIGINT) + c.duration_ns)
                  - MIN(CAST(COALESCE(g.start_ns, p.start_ns) AS BIGINT))) / 60000000000.0 AS minutes
          FROM ssi_children c
          JOIN pipelines p ON c.parent_id = p.pipeline_id AND c.repo = p.repo
          LEFT JOIN pipelines g ON p.parent_id = g.pipeline_id AND p.repo = g.repo
          WHERE (p.parent_id IS NULL OR (g.pipeline_id IS NOT NULL AND g.parent_id IS NULL))
            AND dd.matches(COALESCE(g.branch, p.branch), $branch)
            {repo_filter}
          GROUP BY COALESCE(g.pipeline_id, p.pipeline_id), p.repo
        )
        """).strip()  # noqa: S608


def gitlab_feedback_duration(*, ssi: bool, tracer_percentile: Literal["p50", "p90"] | None = None) -> Widget:
    """Chart one elapsed duration per completed root pipeline, then take daily percentiles."""
    tracer = tracer_percentile is not None
    repos = f"({' OR '.join(TRACER_REPOSITORIES)})" if tracer else SYSTEM_TESTS_REPOSITORY
    # system-tests repo: PR CI only (nobody waits for main pipelines); tracer repos: all branches
    branches = "" if tracer else " -@git.is_default_branch:true"
    event_filter = f"@ci.provider.name:gitlab @git.repository.id_v2:{repos} @ci.status:(success OR error){branches}"
    rollup = _ssi_runs(event_filter, tracer=tracer) if ssi else _e2e_runs(event_filter, tracer=tracer)
    sql = f"WITH pipelines AS (\n{_pipelines(event_filter)}\n),\n{rollup}\n{_daily_percentiles(by_repo=tracer)}"
    workload = "SSI" if ssi else "E2E & parametric"
    repository = f"{tracer_percentile} by repo" if tracer else "system-tests PRs"
    variables = "branch, provider, tracer_repos" if tracer else "branch, provider"
    percentiles = (tracer_percentile,) if tracer_percentile else ("p50", "p90")
    dimensions: list[JSON] = [{"column": "day", "dimension": "time"}]
    if tracer:
        dimensions.append({"column": "repo", "dimension": "group"})
    dimensions.extend({"column": p, "dimension": "value", "number_format": MINUTES} for p in percentiles)
    method = (
        "From the root pipeline start to the last completed SSI child workflow, including nested SSI workflows."
        if ssi
        else "Uses the last E2E/parametric job's elapsed measure per root, with the time before setup added back."
    )
    scope = "Tracer repositories, all branches." if tracer else "system-tests PR CI only (branches other than main)."
    return Widget(
        {
            "type": "timeseries",
            "title": f"{workload} / GitLab / {repository}",
            "title_size": "16",
            "title_align": "left",
            "show_legend": True,
            "legend_layout": "horizontal",
            "legend_columns": ["value"],
            "description": (
                f"Daily {' and '.join(percentiles)} in minutes, one duration per completed GitLab root pipeline. "
                f"{method} {scope}\n\n"
                f"Variables: {variables}."
            ),
            "requests": [
                {
                    "request_type": "advanced_query",
                    "response_format": "timeseries",
                    "display_type": "line",
                    "style": {"palette": "semantic" if tracer else "dog_classic"},
                    "datasets": [
                        {
                            "name": "feedback",
                            "data_source": "analysis_dataset",
                            "query": {"type": "sql_analysis", "sql_query": sql},
                        }
                    ],
                    "dataset_to_query": "feedback",
                    "projection": {
                        "type": "timeseries",
                        "dimensions": dimensions,
                    },
                }
            ],
            "custom_links": HIDDEN_CUSTOM_LINKS,
        },
        width=6 if tracer else 4,
        height=4,
    )

"""Builders of Datadog dashboard JSON (v1 dashboard API), as plain dicts.

Widgets are built without datadog_api_client: the JSON is what the API accepts and returns, so the rendered files
can be diffed against an exported dashboard, and the runner needs no extra dependency.
"""

from dataclasses import dataclass, field
from typing import Any, Literal

from ._green_ci import DAY_MS, HealthQueries, Query, health_formula

JSON = dict[str, Any]

GRID_WIDTH = 12

PERCENT = {"unit": {"type": "canonical_unit", "unit_name": "percent"}}
NANOSECONDS = {"unit": {"type": "canonical_unit", "unit_name": "nanosecond"}}
SECONDS = {"unit": {"type": "canonical_unit", "unit_name": "second"}}
MINUTES = {"unit": {"type": "canonical_unit", "unit_name": "minute"}, "unit_scale": None}
HOURS = {"unit": {"type": "canonical_unit", "unit_name": "hour"}}

NS_PER_HOUR = 3_600_000_000_000

LAST_WEEK = {"live_span": "1w"}
"""Span of KPI widgets: the 7-day window of indicators, whatever the dashboard time frame."""
LAST_TWO_WEEKS = {"type": "live", "unit": "week", "value": 2}
"""Span of rolling-health KPIs: the last value covers 7 full days, and the series shows the trend."""

HIDDEN_CUSTOM_LINKS = [
    {"override_label": label, "is_hidden": True}
    for label in ("containers", "hosts", "logs", "traces", "profiles", "metrics_summary")
]
"""Context links that make no sense on CI Visibility data."""

Aggregation = Literal["count", "cardinality", "sum", "avg", "median", "pc75", "pc90", "pc95", "max", "min"]


@dataclass
class Widget:
    """A widget definition with its size; groups compute positions of their children."""

    definition: JSON
    width: int = 4
    height: int = 2

    def to_json(self, x: int, y: int) -> JSON:
        return {"definition": self.definition, "layout": {"x": x, "y": y, "width": self.width, "height": self.height}}


def data_source(query: str) -> str:
    if query.startswith("test_level:"):
        return "ci_tests"
    if query.startswith("ci_level:"):
        return "ci_pipelines"
    raise ValueError(f"Not a CI Visibility query, it must start with test_level: or ci_level: {query}")


def event_query(
    name: str,
    query: str | Query,
    aggregation: Aggregation = "count",
    metric: str | None = None,
    *,
    interval: int | None = None,
    group_by: list[str] | None = None,
    group_limit: int = 10,
) -> JSON:
    """Event query on CI Visibility data, split by `group_by` facets (the top `group_limit` values by count)."""
    query = str(query)
    compute: JSON = {"aggregation": aggregation}
    if metric:
        compute["metric"] = metric
    if interval:
        compute["interval"] = interval

    result: JSON = {
        "name": name,
        "data_source": data_source(query),
        "search": {"query": query},
        "indexes": ["*"],
        "storage": "hot",
        "compute": compute,
    }
    if group_by:
        # top values by the computed measure (e.g. the slowest jobs), not by event count
        sort: JSON = {"aggregation": aggregation, "order": "desc"}
        if metric:
            sort["metric"] = metric
        result["group_by"] = [{"facet": facet, "limit": group_limit, "sort": sort} for facet in group_by]
    return result


def commit_count(name: str, query: str | Query, *, daily: bool = True, group_by: list[str] | None = None) -> JSON:
    """Distinct commits matching `query`, per day if `daily` (Green CI unit), else over the whole time frame."""
    return event_query(
        name, query, "cardinality", "@git.commit.sha", interval=DAY_MS if daily else None, group_by=group_by
    )


def formula(expression: str, alias: str | None = None, number_format: JSON | None = None) -> JSON:
    result: JSON = {"formula": expression}
    if alias:
        result["alias"] = alias
    if number_format:
        result["number_format"] = number_format
    return result


def three_colors(red_below: float, green_from: float) -> list[JSON]:
    return [
        {"comparator": "<", "value": red_below, "palette": "white_on_red"},
        {"comparator": "<", "value": green_from, "palette": "white_on_yellow"},
        {"comparator": ">=", "value": green_from, "palette": "white_on_green"},
    ]


def health_series(metrics: list[HealthQueries], *, group_by: list[str] | None = None) -> tuple[list[JSON], list[JSON]]:
    """Queries and formulas of Green CI's rolling health, one formula per metric."""
    queries: dict[str, JSON] = {}

    def add(query: Query) -> str:
        key = str(query)
        if key not in queries:
            queries[key] = commit_count(f"q{len(queries)}", query, group_by=group_by)
        return queries[key]["name"]

    formulas = [formula(health_formula(add(m.all_query), add(m.fail_query)), m.metric.value, PERCENT) for m in metrics]
    return list(queries.values()), formulas


def timeseries(
    title: str,
    queries: list[JSON],
    formulas: list[JSON],
    *,
    description: str = "",
    display_type: Literal["line", "bars", "area"] = "line",
    markers: list[JSON] | None = None,
    yaxis: JSON | None = None,
    time: JSON | None = None,
    legend_columns: list[str] | None = None,
    width: int = 6,
    height: int = 3,
) -> Widget:
    definition: JSON = {
        "type": "timeseries",
        "title": title,
        "title_size": "16",
        "title_align": "left",
        "show_legend": True,
        "legend_layout": "horizontal",
        "legend_columns": legend_columns or ["avg", "min", "max", "value"],
        "requests": [
            {
                "response_format": "timeseries",
                "queries": queries,
                "formulas": formulas,
                "display_type": display_type,
                "style": {"palette": "dog_classic", "line_type": "solid", "line_width": "normal"},
            }
        ],
        "custom_links": HIDDEN_CUSTOM_LINKS,
    }
    if description:
        definition["description"] = description
    if markers:
        definition["markers"] = markers
    if yaxis:
        definition["yaxis"] = yaxis
    if time:
        definition["time"] = time
    return Widget(definition, width, height)


def health_timeseries(
    title: str, metrics: list[HealthQueries], *, description: str, target: float | None = None, width: int = 6
) -> Widget:
    queries, formulas = health_series(metrics)
    return timeseries(
        title,
        queries,
        formulas,
        description=description,
        markers=[{"label": "Target", "value": f"y = {target}", "display_type": "ok bold"}] if target else None,
        yaxis={"include_zero": False, "min": "0", "max": "105"},
        width=width,
    )


def query_value(
    title: str,
    queries: list[JSON],
    expression: str,
    *,
    description: str = "",
    number_format: JSON | None = None,
    conditional_formats: list[JSON] | None = None,
    directionality: Literal["increase_better", "decrease_better", "neutral"] = "neutral",
    precision: int = 1,
    width: int = 3,
) -> Widget:
    """Single value over the last 7 days, compared with the 7 days before."""
    request: JSON = {
        "response_format": "scalar",
        "queries": queries,
        "formulas": [formula(expression, number_format=number_format)],
        "comparison": {
            "type": "absolute",
            "directionality": directionality,
            "duration": {"type": "previous_timeframe"},
        },
    }
    if conditional_formats:
        request["conditional_formats"] = conditional_formats

    definition: JSON = {
        "type": "query_value",
        "title": title,
        "title_size": "16",
        "title_align": "left",
        "autoscale": True,
        "precision": precision,
        "time": LAST_WEEK,
        "requests": [request],
        "custom_links": HIDDEN_CUSTOM_LINKS,
    }
    if description:
        definition["description"] = description
    return Widget(definition, width, 2)


def rolling_kpi(
    title: str,
    queries: list[JSON],
    expression: str,
    *,
    description: str,
    target: float | None = None,
    width: int = 3,
) -> Widget:
    """KPI on a rolling 7-day formula (Green CI's), as a small timeseries: its legend shows the latest value.

    A query value can't show it: scalar requests count distinct commits over the whole window instead of summing
    daily counts (e.g. 51 vs 56 commits on system-tests' main over a week). The grey series is the same formula
    a week earlier, for the week-over-week comparison.
    """
    return timeseries(
        title,
        queries,
        [
            {**formula(expression, "last 7 days", PERCENT), "style": {"palette": "dog_classic", "palette_index": 0}},
            {**formula(f"week_before({expression})", "7 days before", PERCENT), "style": {"palette": "grey"}},
        ],
        description=description,
        markers=[{"label": "Target", "value": f"y = {target}", "display_type": "ok dashed"}] if target else None,
        time=LAST_TWO_WEEKS,
        legend_columns=["value"],
        width=width,
        height=2,
    )


def health_kpi(title: str, metric: HealthQueries, *, description: str, target: float | None = None) -> Widget:
    """Green CI health of `metric` (sum of daily distinct commits over 7 days, moving_rollup), latest value."""
    return rolling_kpi(
        title,
        [commit_count("all", metric.all_query), commit_count("fail", metric.fail_query)],
        health_formula("all", "fail"),
        description=description,
        target=target,
    )


def toplist(
    title: str, queries: list[JSON], formulas: list[JSON], *, description: str = "", limit: int = 15, width: int = 6
) -> Widget:
    definition: JSON = {
        "type": "toplist",
        "title": title,
        "title_size": "16",
        "title_align": "left",
        "requests": [
            {
                "response_format": "scalar",
                "queries": queries,
                "formulas": [{**f, "limit": {"count": limit, "order": "desc"}} for f in formulas],
            }
        ],
        "custom_links": HIDDEN_CUSTOM_LINKS,
    }
    if description:
        definition["description"] = description
    return Widget(definition, width, 4)


def note(content: str, *, width: int = GRID_WIDTH, height: int = 2, background: str = "white") -> Widget:
    return Widget(
        {
            "type": "note",
            "content": content,
            "background_color": background,
            "font_size": "14",
            "text_align": "left",
            "vertical_align": "top",
            "show_tick": False,
            "has_padding": True,
        },
        width,
        height,
    )


def group(title: str, widgets: list[Widget], *, background: str = "vivid_blue", show_title: bool = True) -> JSON:
    """Group widget with its children laid out left to right, wrapping at the grid width."""
    x, y, row_height = 0, 0, 0
    children: list[JSON] = []
    for widget in widgets:
        if widget.width > GRID_WIDTH:
            raise ValueError(f"Widget wider than the grid: {widget.definition.get('title')}")
        if x + widget.width > GRID_WIDTH:
            x, y, row_height = 0, y + row_height, 0
        children.append(widget.to_json(x, y))
        x += widget.width
        row_height = max(row_height, widget.height)

    return {
        "definition": {
            "type": "group",
            "title": title,
            "background_color": background,
            "show_title": show_title,
            "layout_type": "ordered",
            "widgets": children,
        }
    }


def template_variable(name: str, prefix: str, defaults: list[str] | None = None) -> JSON:
    return {"name": name, "prefix": prefix, "available_values": [], "defaults": defaults or ["*"]}


def dashboard(
    title: str, description: str, groups: list[JSON], template_variables: list[JSON], *, tags: list[str]
) -> JSON:
    return {
        "title": title,
        "description": description,
        "layout_type": "ordered",
        "reflow_type": "fixed",
        "template_variables": template_variables,
        "widgets": groups,
        "tags": tags,
        "notify_list": [],
    }


@dataclass
class Table:
    """Query table with the new table editor (`request_type: table`), rows grouped on `group_key`.

    Same model as Green CI's tables: queries carry no compute, each column computes on a query with its own filter.
    """

    group_key: str
    _queries: dict[str, str] = field(default_factory=dict)
    _columns: list[JSON] = field(default_factory=list)

    def _query_name(self, base: str) -> str:
        if base not in self._queries:
            self._queries[base] = f"q{len(self._queries)}"
        return self._queries[base]

    def _add(self, column: JSON) -> str:
        column["name"] = f"column{len(self._columns) + 1}"
        self._columns.append(column)
        return column["name"]

    def add_commit_count(self, query: Query, alias: str | None = None) -> str:
        """Column of distinct commits matching `query`, hidden without `alias`."""
        return self.add_distinct_count(query, "@git.commit.sha", alias)

    def add_distinct_count(self, query: Query, facet: str, alias: str | None = None) -> str:
        """Column of distinct values of `facet` on events matching `query`, hidden without `alias`."""
        compute: JSON = {
            "query": self._query_name(query.base),
            "aggregation": "cardinality",
            "property": facet,
        }
        if query.filters:
            compute["filter"] = " ".join(query.filters)
        column: JSON = {
            "type": "compute",
            "compute": compute,
            "functions": [{"name": "default_zero"}],
            "format": {"mode": "number", "number_format": {"unit": {"type": "canonical_unit"}, "precision": "integer"}},
        }
        if alias:
            column["alias"] = alias
        else:
            column["is_hidden"] = True
        return self._add(column)

    def add_count(self, query: Query, alias: str | None = None) -> str:
        """Column of events matching `query`, hidden without `alias`."""
        compute: JSON = {"query": self._query_name(query.base), "aggregation": "count"}
        if query.filters:
            compute["filter"] = " ".join(query.filters)
        column: JSON = {
            "type": "compute",
            "compute": compute,
            "functions": [{"name": "default_zero"}],
            "format": {"mode": "number", "number_format": {"unit": {"type": "canonical_unit"}, "precision": "integer"}},
        }
        if alias:
            column["alias"] = alias
        else:
            column["is_hidden"] = True
        return self._add(column)

    def add_formula(self, alias: str, expression: str, conditional_formats: list[JSON] | None = None) -> str:
        column_format: JSON = {"mode": "number", "number_format": PERCENT}
        if conditional_formats:
            column_format["conditional_formats"] = conditional_formats
        return self._add({"type": "formula", "alias": alias, "formula": expression, "format": column_format})

    def add_health(self, queries: HealthQueries, red_below: float, green_from: float, alias: str | None = None) -> str:
        count = self.add_commit_count(queries.all_query)
        failed = self.add_commit_count(queries.fail_query)
        return self.add_formula(
            alias or queries.metric.value, f"100 * ({count} - {failed}) / {count}", three_colors(red_below, green_from)
        )

    def widget(self, title: str, *, sort_column: str, description: str, width: int = 12, height: int = 5) -> Widget:
        queries = [
            {
                "name": name,
                "data_source": data_source(base),
                "search": {"query": base},
                "indexes": ["*"],
                "storage": "hot",
            }
            for base, name in self._queries.items()
        ]
        text_formats = [
            {
                "match": {"type": "starts_with", "value": "g"},
                "replace": {"type": "substring", "substring": f"github.com/{org}/", "with": " "},
            }
            for org in ("datadog", "ddoghq")
        ]
        definition: JSON = {
            "type": "query_table",
            "title": title,
            "title_size": "16",
            "title_align": "left",
            "description": description,
            "has_search_bar": "never",
            "requests": [
                {
                    "request_type": "table",
                    "queries": queries,
                    "columns": self._columns,
                    "rows": {
                        "group_by": [
                            {
                                "name": "groupBy1",
                                "group_keys": [{"query": q["name"], "group_key": self.group_key} for q in queries],
                                "format": {"text_formats": text_formats},
                            }
                        ],
                        "sort": {"limit": 1000, "columns": [{"column": sort_column, "order": "desc"}]},
                    },
                }
            ],
            "custom_links": HIDDEN_CUSTOM_LINKS,
        }
        return Widget(definition, width, height)


def list_stream(
    title: str, query: str, columns: list[str], *, description: str, width: int = 12, height: int = 4
) -> Widget:
    """Latest CI events (pipelines/jobs, or tests depending on `query`), one column per field."""
    return Widget(
        {
            "type": "list_stream",
            "title": title,
            "title_size": "16",
            "title_align": "left",
            "description": description,
            "requests": [
                {
                    "columns": [{"field": column, "width": "auto"} for column in columns],
                    "query": {
                        "data_source": "ci_test_stream" if query.startswith("test_level:") else "ci_pipeline_stream",
                        "query_string": query,
                        "indexes": [],
                    },
                    "response_format": "event_list",
                }
            ],
        },
        width,
        height,
    )

"""Datadog ids of published dashboards, used for publishing and for links between dashboards.

A dashboard without id is rendered but not published: create it once (see docs/CI/dashboards.md), then set its id.
"""

DASHBOARD_IDS: dict[str, str | None] = {
    "l0-management": "v4v-f66-64f",
    "l1-core-team": "e4i-fma-3zm",
}


def dashboard_link(key: str, label: str) -> str:
    """Markdown link to the dashboard `key`, or its label alone while it isn't published."""
    dashboard_id = DASHBOARD_IDS.get(key)
    if dashboard_id is None:
        return f"{label} (not published yet)"
    return f"[{label}](https://app.datadoghq.com/dashboard/{dashboard_id})"


TAGS = ["team:ecosystems-reliability"]
"""Dashboard tags (only `team:<handle>` is accepted): team of Green CI dashboards and system-tests dd-sts policies."""

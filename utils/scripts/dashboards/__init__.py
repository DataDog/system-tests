"""system-tests Datadog dashboards, defined as code: see docs/CI/dashboards.md."""

from collections.abc import Callable
from typing import Any

from . import l0_management, l1_core_team

DASHBOARDS: dict[str, Callable[[], dict[str, Any]]] = {
    "l0-management": l0_management.build,
    "l1-core-team": l1_core_team.build,
}
"""Builders of every dashboard, by key (also the key of their id in _registry.DASHBOARD_IDS)."""

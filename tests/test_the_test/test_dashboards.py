"""Tests of utils/scripts/dashboards: system-tests Datadog dashboards defined as code."""

import json
from pathlib import Path
import re
from typing import Any

from utils import pytest
from utils.scripts.dashboards import DASHBOARDS
from utils.scripts.dashboards import __main__ as cli
from utils.scripts.dashboards import _registry
from utils.scripts.dashboards._green_ci import GreenCiQueries, Metric, health_formula
from utils.scripts.dashboards._widgets import GRID_WIDTH

pytestmark = pytest.mark.scenario("TEST_THE_TEST")

JSON = dict[str, Any]

TEMPLATE_VARIABLE = re.compile(r"\$(\w+)")
FORMULA_NAME = re.compile(r"\b([a-z_][a-z0-9_]*)\b(?!\()")
FORMULA_KEYWORDS = {"sum", "default_zero", "moving_rollup"}


def _widgets(dashboard: JSON) -> list[JSON]:
    """Leaf widgets of a dashboard: every child of every group."""
    result = []
    for top in dashboard["widgets"]:
        assert top["definition"]["type"] == "group", "top-level widgets must be groups"
        result.extend(top["definition"]["widgets"])
    return result


def _search_strings(definition: JSON) -> list[str]:
    strings = []
    for request in definition.get("requests", []):
        for dataset in request.get("datasets", []):
            query = dataset["query"]
            if query["type"] == "sql_analysis":
                strings.append(query["sql_query"])
        for query in request.get("queries", []):
            if "search" in query:
                strings.append(query["search"]["query"])
                strings.extend(
                    column["compute"]["filter"]
                    for column in request.get("columns", [])
                    if column["type"] == "compute" and "filter" in column["compute"]
                )
            elif "query" in query:
                strings.append(query["query"])
    return strings


@pytest.fixture(params=list(DASHBOARDS), name="dashboard")
def fixture_dashboard(request: pytest.FixtureRequest) -> JSON:
    return DASHBOARDS[request.param]()


def test_dashboard_is_serializable(dashboard: JSON) -> None:
    assert json.loads(json.dumps(dashboard)) == dashboard
    assert dashboard["layout_type"] == "ordered"
    assert dashboard["title"]


def test_widgets_fit_the_grid(dashboard: JSON) -> None:
    for widget in _widgets(dashboard):
        layout = widget["layout"]
        assert layout["x"] >= 0
        assert layout["x"] + layout["width"] <= GRID_WIDTH, widget["definition"].get("title")


def test_template_variables_are_declared_and_used(dashboard: JSON) -> None:
    declared = {variable["name"] for variable in dashboard["template_variables"]}
    used = {
        name
        for widget in _widgets(dashboard)
        for search in _search_strings(widget["definition"])
        for name in TEMPLATE_VARIABLE.findall(search)
    }
    assert used <= declared, f"undeclared template variables: {used - declared}"
    assert declared <= used, f"unused template variables: {declared - used}"


def test_formulas_reference_existing_queries(dashboard: JSON) -> None:
    for widget in _widgets(dashboard):
        definition = widget["definition"]
        for request in definition.get("requests", []):
            if request.get("request_type") == "table":
                names = {column["name"] for column in request["columns"]}
                expressions = [column["formula"] for column in request["columns"] if column["type"] == "formula"]
                queries = {query["name"] for query in request["queries"]}
                computed = {column["compute"]["query"] for column in request["columns"] if column["type"] == "compute"}
                assert computed <= queries
            else:
                names = {query["name"] for query in request.get("queries", [])}
                assert len(names) == len(request.get("queries", [])), "duplicate query names"
                expressions = [formula["formula"] for formula in request.get("formulas", [])]

            for expression in expressions:
                referenced = set(FORMULA_NAME.findall(re.sub(r"'[^']*'", "", expression))) - FORMULA_KEYWORDS
                assert referenced <= names, f"{definition['title']}: unknown {referenced - names} in {expression}"


def test_data_sources_match_queries(dashboard: JSON) -> None:
    for widget in _widgets(dashboard):
        for request in widget["definition"].get("requests", []):
            for query in request.get("queries", []):
                if "search" not in query:
                    assert query["data_source"] == "cloud_cost"
                    continue
                expected = "ci_tests" if query["search"]["query"].startswith("test_level:") else "ci_pipelines"
                assert query["data_source"] == expected


def test_widgets_are_described(dashboard: JSON) -> None:
    """Every graph explains what it shows and which template variables apply to it."""
    for widget in _widgets(dashboard):
        definition = widget["definition"]
        if definition["type"] == "note":
            continue
        assert definition.get("description"), definition["title"]


def test_green_ci_queries_match_ci_checks() -> None:
    """Pinned on DataDog/ci-checks b8bd9ec: change these strings only to follow a Green CI change."""
    queries = GreenCiQueries("$repositories.value").get(Metric.SYSTEM_TESTS)

    standard = (
        "-@ci.provider.name:DDCI @git.is_default_branch:true -@green_ci.excluded:true "
        "-@github.event:(pull_request OR workflow_dispatch OR dynamic) "
        '-@ci.pipeline.name:("Dependabot Updates" OR "Dependency Graph" OR "CodeQL - Code Quality" OR Copilot '
        "OR pages-build-deployment) "
        '-@ci.job.name:("merge-gate" OR "all-green" OR "all-jobs-are-green" OR "system-tests finished" OR '
        '"Dynamic Checks Summary" OR "OTelc Integration Tests" OR "Orchestrion Integration Tests" OR '
        '"Check system tests success") @git.repository.id_v2:$repositories.value'
    )
    assert str(queries.all_query) == f"ci_level:job {standard} @ci.framework.name:system-tests"
    assert str(queries.fail_query) == (
        f"ci_level:job {standard} @ci.status:error @ci.pipeline.status:error -@ci.allowed_to_fail:true "
        "-@ci.job.last_retry.status:* -@error.subdomain:test -@_dd.ci.tests.has_failed_runs:true "
        "@ci.framework.name:system-tests -@error.type:runner_system_failure"
    )


def test_health_formula_matches_ci_checks() -> None:
    assert health_formula("a", "b") == (
        "100 * (moving_rollup(default_zero(a), 604799, 'sum') - moving_rollup(default_zero(b), 604799, 'sum')) "
        "/ moving_rollup(default_zero(a), 604799, 'sum')"
    )


def test_render(tmp_path: Path) -> None:
    assert cli.main(["render", "--output-dir", str(tmp_path)]) == 0
    assert sorted(path.name for path in tmp_path.iterdir()) == sorted(f"{key}.json" for key in DASHBOARDS)


class _Response:
    def __init__(self, dashboard_id: str) -> None:
        self.ok = True
        self.status_code = 200
        self.text = ""
        self._id = dashboard_id

    def json(self) -> JSON:
        return {"id": self._id}


class _Session:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def put(self, url: str, **_kwargs: Any) -> _Response:  # noqa: ANN401
        self.calls.append(("PUT", url))
        return _Response(url.rsplit("/", 1)[-1])

    def post(self, url: str, **_kwargs: Any) -> _Response:  # noqa: ANN401
        self.calls.append(("POST", url))
        return _Response("new-id")


@pytest.fixture(name="credentials")
def fixture_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DD_API_KEY", "api")
    monkeypatch.setenv("DD_APP_KEY", "app")
    monkeypatch.delenv("DD_SITE", raising=False)


@pytest.mark.usefixtures("credentials")
def test_publish_updates_known_dashboards_and_skips_others(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(_registry.DASHBOARD_IDS, "l0-management", "abc-def-ghi")
    monkeypatch.setitem(_registry.DASHBOARD_IDS, "l1-core-team", None)
    session = _Session()

    errors = cli.publish(["l0-management", "l1-core-team"], create_missing=False, session=session)  # type: ignore[arg-type]

    assert errors == 0
    assert session.calls == [("PUT", "https://api.datadoghq.com/api/v1/dashboard/abc-def-ghi")]


@pytest.mark.usefixtures("credentials")
def test_publish_creates_missing_dashboards_on_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(_registry.DASHBOARD_IDS, "l1-core-team", None)
    session = _Session()

    cli.publish(["l1-core-team"], create_missing=True, session=session)  # type: ignore[arg-type]

    assert session.calls == [("POST", "https://api.datadoghq.com/api/v1/dashboard")]

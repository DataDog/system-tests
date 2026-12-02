import json
from pathlib import Path
import subprocess
import sys

from utils import features, missing_feature, pytest, scenarios, slow
from utils.scenario_reports import collect_scenario_map


FILENAME = "tests/test_the_test/test_collection_reports.py"
CONTROL = f"{FILENAME}::Test_CollectionControl::test_disabled"


@scenarios.mock_the_test
@scenarios.mock_the_test_2
@features.not_reported
@missing_feature(reason="Collection report control")
class Test_CollectionControl:
    @slow
    def test_disabled(self) -> None:
        pytest.fail("Disabled collection control must not execute")


def _collect(scenario: str, *options: str, test_path: str = FILENAME) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-S",
            scenario,
            "--collect-only",
            "--color=no",
            "-p",
            "no:warnings",
            "-q",
            test_path,
            *options,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode in (0, 5), result.stdout + result.stderr
    return result


def _read_report(scenario: str, name: str) -> dict[str, list[str]]:
    log_folder = "logs" if scenario == "DEFAULT" else f"logs_{scenario.lower()}"
    with (Path(log_folder) / name).open(encoding="utf-8") as stream:
        return json.load(stream)


@scenarios.test_the_test
@pytest.mark.parametrize(
    "options",
    [("--scenario-report",), ("--declaration-report",), ("--scenario-report", "--declaration-report")],
)
def test_reports_match_normal_collection(options: tuple[str, ...]) -> None:
    normal = _collect("MOCK_THE_TEST")
    nodeids = {line for line in normal.stdout.splitlines() if line.startswith(f"{FILENAME}::")}
    assert nodeids == {CONTROL}

    _collect("MOCK_THE_TEST", *options)
    if "--scenario-report" in options:
        assert _read_report("MOCK_THE_TEST", "scenarios.json") == {CONTROL: ["MOCK_THE_TEST"]}
    if "--declaration-report" in options:
        declarations = _read_report("MOCK_THE_TEST", "declarations.json")
        assert set(declarations) == nodeids
        # Include both inherited declarations and the skip added for @slow.
        assert any("name='xfail'" in marker for marker in declarations[CONTROL])
        assert any("name='skip'" in marker for marker in declarations[CONTROL])


@scenarios.test_the_test
@pytest.mark.parametrize(
    "options", [("--sleep",), ("--skip-empty-scenario",), ("-k", "no_such_test"), ("-m", "not scenario")]
)
def test_reports_respect_empty_selection(options: tuple[str, ...]) -> None:
    _collect("MOCK_THE_TEST", "--scenario-report", "--declaration-report", *options)
    assert _read_report("MOCK_THE_TEST", "scenarios.json") == {}
    assert _read_report("MOCK_THE_TEST", "declarations.json") == {}


@scenarios.test_the_test
def test_declaration_report_respects_force_execute() -> None:
    _collect("MOCK_THE_TEST", "--declaration-report", "-F", CONTROL)
    assert _read_report("MOCK_THE_TEST", "declarations.json") == {CONTROL: []}


@scenarios.test_the_test
def test_parametric_collection_does_not_require_infrastructure() -> None:
    # Parametric configuration normally requires a library and builds Docker images.
    _collect("PARAMETRIC", "--scenario-report", test_path="tests/parametric")
    report = _read_report("PARAMETRIC", "scenarios.json")
    assert report
    assert all(names == ["PARAMETRIC"] for names in report.values())


@scenarios.test_the_test
def test_scenario_map_merges_selected_memberships() -> None:
    report = collect_scenario_map([scenarios.mock_the_test, scenarios.mock_the_test_2, scenarios.default], [FILENAME])
    # DEFAULT has no matching tests; the shared test must retain both memberships.
    assert report == {CONTROL: ["MOCK_THE_TEST", "MOCK_THE_TEST_2"]}


@scenarios.test_the_test
def test_scenario_map_rejects_collection_errors() -> None:
    with pytest.raises(RuntimeError, match="Collection failed for MOCK_THE_TEST"):
        collect_scenario_map([scenarios.mock_the_test], ["tests/no_such_collection_test.py"])

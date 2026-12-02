"""Build a complete scenario map from ordinary, scenario-filtered collections."""

import argparse
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys

from utils._context._scenarios import Scenario, get_all_scenarios


def collect_scenario_map(
    scenarios: Sequence[Scenario] | None = None,
    test_paths: Sequence[str] = (),
    *,
    workers: int = 4,
) -> dict[str, list[str]]:
    """Collect each scenario in a fresh process, then union memberships by nodeid.

    An empty scenario is valid; collection errors must fail the entire map.
    Separate processes isolate scenario configuration, imported decorators and logs.
    """
    scenarios = get_all_scenarios() if scenarios is None else scenarios

    def collect(scenario: Scenario) -> dict[str, list[str]]:
        command = [
            sys.executable,
            "-m",
            "pytest",
            "-S",
            scenario.name,
            "--collect-only",
            "--scenario-report",
            "-q",
            *test_paths,
        ]
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        # pytest uses 5 when all collected items were deselected.
        if result.returncode not in (0, 5):
            raise RuntimeError(f"Collection failed for {scenario.name}:\n{result.stdout}\n{result.stderr}")
        report = Path(scenario.host_log_folder) / "scenarios.json"
        with report.open(encoding="utf-8") as stream:
            return json.load(stream)

    memberships: dict[str, set[str]] = {}
    with ThreadPoolExecutor(max_workers=workers) as executor:
        for report in executor.map(collect, scenarios):
            for nodeid, names in report.items():
                memberships.setdefault(nodeid, set()).update(names)
    return {nodeid: sorted(names) for nodeid, names in sorted(memberships.items())}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("logs_collection/scenarios.json"))
    args = parser.parse_args()
    scenario_map = collect_scenario_map()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8") as stream:
        json.dump(scenario_map, stream, indent=2)


if __name__ == "__main__":
    main()

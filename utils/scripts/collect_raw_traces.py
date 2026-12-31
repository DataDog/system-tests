"""Collect the trace payloads that tracers send to the agent, as a corpus to send to an agent again.

The proxy saves the request body of each trace payload in logs*/interfaces/<interface>/raw_traces/ (see
utils/proxy/_flow_writer.py). This script copies the bodies to an output folder, and writes manifest.jsonl there: one
line for each body, with the headers to send it with.
"""

import argparse
import json
from pathlib import Path
import shutil
import sys

RAW_TRACES_FOLDER = "raw_traces"

# The proxy removes the Content-Encoding from the body that it saves, so these headers don't apply to it anymore
DROPPED_HEADERS = {"content-encoding", "content-length", "transfer-encoding"}


def _scenario_name(logs_folder: Path) -> str:
    """The scenario of a logs folder: logs_appsec_blocking is APPSEC_BLOCKING, and logs is DEFAULT"""
    name = logs_folder.name.removeprefix("logs").removeprefix("_")
    return name.upper() if name else "DEFAULT"


def collect(logs_folders: list[Path], output: Path, library: str, weblog: str) -> int:
    """Copy the bodies in logs_folders to output, write output/manifest.jsonl, and return the number of bodies"""
    output.mkdir(parents=True, exist_ok=True)
    count = 0

    with (output / "manifest.jsonl").open("w", encoding="utf-8") as manifest:
        for logs_folder in sorted(logs_folders):
            scenario = _scenario_name(logs_folder)

            for body in sorted(logs_folder.glob(f"interfaces/*/{RAW_TRACES_FOLDER}/*.bin")):
                interface_folder = body.parent.parent
                log_file = interface_folder / f"{body.stem}.json"

                try:
                    data = json.loads(log_file.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as e:
                    print(f"Skip {body}: can't read its log file {log_file}: {e}", file=sys.stderr)
                    continue

                headers = [
                    [key, value] for key, value in data["request"]["headers"] if key.lower() not in DROPPED_HEADERS
                ]
                response = data.get("response") or {}

                target = Path(scenario) / interface_folder.name / body.name
                (output / target).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(body, output / target)

                entry = {
                    "file": str(target),
                    "library": library,
                    "weblog": weblog,
                    "scenario": scenario,
                    "interface": interface_folder.name,
                    "method": data["method"],
                    "path": data["path"],
                    "query": data["query"],
                    "headers": headers,
                    "timestamp": data["request"].get("timestamp_start"),
                    "length": body.stat().st_size,
                    "response_status_code": response.get("status_code"),
                }
                manifest.write(json.dumps(entry) + "\n")
                count += 1

    return count


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("logs_folders", nargs="+", type=Path, help="logs folders of the scenarios, e.g. logs*/")
    parser.add_argument("--output", type=Path, required=True, help="folder to write the corpus to")
    parser.add_argument("--library", required=True, help="tested library, e.g. python")
    parser.add_argument("--weblog", required=True, help="tested weblog, e.g. flask-poc")
    args = parser.parse_args()

    count = collect([folder for folder in args.logs_folders if folder.is_dir()], args.output, args.library, args.weblog)
    print(f"Collected {count} trace payloads in {args.output}")


if __name__ == "__main__":
    main()

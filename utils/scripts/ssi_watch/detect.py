"""Detect the Docker SSI runtime gaps.

The detector compares two JSON files and makes no network call:

* the tracer runtime limits (``tracer_runtime_limits.json``): how far each tracer supports a runtime,
  and the latest release/preview of each runtime. Another workflow keeps this file up to date.
* the runtimes tested by Docker SSI (``utils/docker_ssi/docker_ssi_runtimes.json``).

It reports three kinds of gap:

* ``A`` (``runtime-guardrail``): a runtime newer than the tracer supports, not tested yet.
  It must be tested with ``expected_ssi_result: abort``.
* ``B`` (``runtime-coverage``): a released runtime that the tracer supports, not tested yet.
  A language without limit (``max_supported`` null and ``above_max`` instrumented) also gets a ``B`` for
  the newest pre-release of a cycle that is not tested yet, with ``preview`` true.
* ``A_to_B`` (``abort-to-instrumented``): a runtime tested with ``abort`` that the tracer supports now.

Usage:
    python -m utils.scripts.ssi_watch.detect --output gaps.json --report report.md
"""

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Any


SCHEMA_VERSION = 1
DEFAULT_MAX_AGE_DAYS = 14
ABOVE_MAX_VALUES = ("abort", "instrumented", "undecided")
LANGUAGE_KEYS = ("max_supported", "latest_release", "latest_preview", "above_max")

# Number of leading numeric components that identify a release cycle of the runtime
CYCLE_SIZE = {"dotnet": 1, "java": 1, "nodejs": 1, "php": 2, "python": 2, "ruby": 2}

_UTILS_FOLDER = Path(__file__).resolve().parents[2]
DEFAULT_LIMITS = Path(__file__).resolve().parent / "tracer_runtime_limits.json"
DEFAULT_RUNTIMES = _UTILS_FOLDER / "docker_ssi" / "docker_ssi_runtimes.json"

Cycle = tuple[int, ...]


@dataclass(frozen=True)
class Gap:
    id: str
    situation: str  # "A", "B" or "A_to_B"
    language: str
    cycle: str
    action: str  # "add_runtime_abort", "add_runtime" or "flip_to_instrumented"
    candidate_version: str | None
    version_id: str | None  # entry of docker_ssi_runtimes.json to change (A_to_B only)
    summary: str
    preview: bool = False  # the candidate is a pre-release (only for a language without a limit)


@dataclass
class Report:
    checked_at: str
    stale: bool
    gaps: list[Gap]
    notices: list[str]
    warnings: list[str]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_cycle(language: str, version: str) -> Cycle:
    """Return the release cycle of a version: (3, 16) for Python 3.16.0a2, (27,) for Node.js 27.0.0-alpha.0.2.0."""
    if language not in CYCLE_SIZE:
        raise ValueError(f"Unknown language {language!r}, add it to CYCLE_SIZE")

    match = re.match(r"\d+(?:\.\d+)*", version)
    if match is None:
        raise ValueError(f"Cannot read the version {version!r} of {language}")

    numbers = [int(number) for number in match.group(0).split(".")]
    if language == "java" and numbers[0] == 1 and len(numbers) > 1:
        numbers = numbers[1:]  # Java 1.8.0 is Java 8

    size = CYCLE_SIZE[language]
    if len(numbers) < size:
        raise ValueError(f"The version {version!r} of {language} needs {size} numeric components")

    return tuple(numbers[:size])


def _cycle_name(cycle: Cycle) -> str:
    return ".".join(str(number) for number in cycle)


def validate_limits(data: object) -> dict[str, Any]:
    """Check the shape of the limits file, and return it. Raise ValueError with a clear message otherwise."""
    if not isinstance(data, dict):
        raise TypeError("The limits file must contain a JSON object")

    if data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"schema_version must be {SCHEMA_VERSION}")

    try:
        date.fromisoformat(str(data.get("checked_at")))
    except ValueError as e:
        raise ValueError("checked_at must be an ISO date, like 2026-12-03") from e

    languages = data.get("languages")
    if not isinstance(languages, dict) or not languages:
        raise ValueError("languages must be a non-empty object")

    for language, config in languages.items():
        if not isinstance(config, dict) or set(config) != set(LANGUAGE_KEYS):
            raise ValueError(f"{language}: the keys must be exactly {', '.join(LANGUAGE_KEYS)}")

        for key in ("max_supported", "latest_release", "latest_preview"):
            value = config[key]
            if value is not None:
                if not isinstance(value, str):
                    raise TypeError(f"{language}.{key} must be a string or null")
                parse_cycle(language, value)

        if config["above_max"] not in ABOVE_MAX_VALUES:
            raise ValueError(f"{language}.above_max must be one of {', '.join(ABOVE_MAX_VALUES)}")

        if config["above_max"] == "abort" and config["max_supported"] is None:
            raise ValueError(f"{language}: above_max is abort, so max_supported cannot be null")

    return data


def load_limits(path: Path) -> dict[str, Any]:
    return validate_limits(json.loads(path.read_text()))


def load_runtimes(path: Path) -> dict[str, list[dict[str, str]]]:
    runtimes: dict[str, list[dict[str, str]]] = json.loads(path.read_text())["docker_ssi_runtimes"]
    return runtimes


def detect(
    limits: dict[str, Any],
    runtimes: dict[str, list[dict[str, str]]],
    today: date,
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
) -> Report:
    gaps: list[Gap] = []
    notices: list[str] = []
    warnings: list[str] = []

    checked_at = str(limits["checked_at"])
    age = (today - date.fromisoformat(checked_at)).days
    stale = age > max_age_days
    if stale:
        warnings.append(f"The limits file is {age} days old (checked_at {checked_at}): the result can be outdated")

    for language, config in sorted(limits["languages"].items()):
        entries = runtimes.get(language)
        if entries is None:
            warnings.append(f"{language}: it has limits, but no runtimes in docker_ssi_runtimes.json")
            continue

        gaps += _detect_language(language, config, entries, notices, warnings)

    for language in sorted(set(runtimes) - set(limits["languages"])):
        warnings.append(f"{language}: it has runtimes in docker_ssi_runtimes.json, but no limits")

    return Report(checked_at=checked_at, stale=stale, gaps=gaps, notices=notices, warnings=warnings)


def _detect_language(
    language: str,
    config: dict[str, Any],
    entries: list[dict[str, str]],
    notices: list[str],
    warnings: list[str],
) -> list[Gap]:
    above_max = config["above_max"]
    if above_max == "undecided":
        notices.append(
            f"{language}: the behaviour above the maximum supported version is not decided, nothing to check"
        )
        return []

    # No maximum and instrumented: the tracer has no limit, any runtime is supported
    no_limit = config["max_supported"] is None
    max_cycle: Cycle = (sys.maxsize,) if no_limit else parse_cycle(language, config["max_supported"])
    supported = "any version" if no_limit else f"up to {config['max_supported']}"

    tested = [(parse_cycle(language, entry["version"]), entry) for entry in entries]
    abort_cycles = {cycle for cycle, entry in tested if entry.get("expected_ssi_result") == "abort"}
    instrumented_cycles = {cycle for cycle, entry in tested if entry.get("expected_ssi_result") != "abort"}
    tested_cycles = abort_cycles | instrumented_cycles

    for cycle in sorted(instrumented_cycles):
        if cycle > max_cycle:
            warnings.append(
                f"{language}: {_cycle_name(cycle)} is tested as instrumented, but the tracer supports {supported}"
            )

    gaps: list[Gap] = []
    latest_release: str | None = config["latest_release"]
    latest_preview: str | None = config["latest_preview"]

    # A -> B: a runtime tested with abort that the tracer supports now
    for cycle, entry in sorted(tested, key=lambda item: item[0]):
        if entry.get("expected_ssi_result") == "abort" and cycle <= max_cycle:
            replacement = latest_release if latest_release and parse_cycle(language, latest_release) == cycle else None
            gaps.append(
                Gap(
                    id=f"abort-to-instrumented/{language}/{_cycle_name(cycle)}",
                    situation="A_to_B",
                    language=language,
                    cycle=_cycle_name(cycle),
                    action="flip_to_instrumented",
                    candidate_version=replacement,
                    version_id=entry["version_id"],
                    summary=(
                        f"{language} {entry['version']} is tested with abort, and the tracer supports {supported}"
                    ),
                )
            )

    # B: a released runtime that the tracer supports, not tested, and newer than the instrumented ones
    if latest_release is not None:
        release_cycle = parse_cycle(language, latest_release)
        newest_instrumented = max(instrumented_cycles, default=())
        if release_cycle <= max_cycle and release_cycle not in tested_cycles and release_cycle > newest_instrumented:
            gaps.append(
                Gap(
                    id=f"runtime-coverage/{language}/{_cycle_name(release_cycle)}",
                    situation="B",
                    language=language,
                    cycle=_cycle_name(release_cycle),
                    action="add_runtime",
                    candidate_version=latest_release,
                    version_id=None,
                    summary=f"{language} {latest_release} is released and supported, and it is not tested",
                )
            )

    # B (preview): without a limit, a pre-release of a cycle newer than every tested one
    if no_limit and latest_preview is not None:
        preview_cycle = parse_cycle(language, latest_preview)
        known_cycles = set(tested_cycles)
        if latest_release is not None:
            known_cycles.add(parse_cycle(language, latest_release))
        if preview_cycle not in known_cycles and preview_cycle > max(known_cycles, default=()):
            gaps.append(
                Gap(
                    id=f"runtime-coverage/{language}/{_cycle_name(preview_cycle)}",
                    situation="B",
                    language=language,
                    cycle=_cycle_name(preview_cycle),
                    action="add_runtime",
                    candidate_version=latest_preview,
                    version_id=None,
                    summary=f"{language} {latest_preview} is a preview, the tracer has no limit, and it is not tested",
                    preview=True,
                )
            )

    # A: a runtime newer than the tracer supports, not tested
    if above_max == "abort":
        candidates = [version for version in (latest_release, latest_preview) if version is not None]
        if candidates:
            # the release goes first, so it wins over a preview of the same cycle
            newest = max(candidates, key=lambda version: parse_cycle(language, version))
            newest_cycle = parse_cycle(language, newest)
            if newest_cycle > max_cycle and newest_cycle not in tested_cycles:
                gaps.append(
                    Gap(
                        id=f"runtime-guardrail/{language}/{_cycle_name(newest_cycle)}",
                        situation="A",
                        language=language,
                        cycle=_cycle_name(newest_cycle),
                        action="add_runtime_abort",
                        candidate_version=newest,
                        version_id=None,
                        summary=(
                            f"{language} {newest} is newer than the supported {config['max_supported']}, "
                            "and it is not tested with abort"
                        ),
                    )
                )
            elif newest_cycle in abort_cycles:
                tested_versions = [entry["version"] for cycle, entry in tested if cycle == newest_cycle]
                if newest not in tested_versions:
                    notices.append(
                        f"{language}: {newest} is available, and {', '.join(tested_versions)} is tested with abort. "
                        "There is one guardrail per cycle, it is not updated automatically"
                    )

    return gaps


def render_report(report: Report) -> str:
    lines = ["# Docker SSI runtime gaps", "", f"Limits checked at {report.checked_at}.", ""]

    if report.warnings:
        lines += ["## Warnings", ""]
        lines += [f"* {warning}" for warning in report.warnings]
        lines.append("")

    lines += ["## Gaps", ""]
    if report.gaps:
        lines += ["| Id | Situation | Action | Version | Summary |", "| --- | --- | --- | --- | --- |"]
        lines += [
            f"| `{gap.id}` | {gap.situation} | `{gap.action}` | "
            f"{(gap.candidate_version or '-') + (' (preview)' if gap.preview else '')} | {gap.summary} |"
            for gap in report.gaps
        ]
    else:
        lines.append("No gaps.")
    lines.append("")

    if report.notices:
        lines += ["## Notices", ""]
        lines += [f"* {notice}" for notice in report.notices]
        lines.append("")

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Detect the Docker SSI runtime gaps")
    parser.add_argument("--limits", type=Path, default=DEFAULT_LIMITS, help="Tracer runtime limits (JSON)")
    parser.add_argument("--runtimes", type=Path, default=DEFAULT_RUNTIMES, help="Runtimes tested by Docker SSI (JSON)")
    parser.add_argument("--output", type=Path, help="Write the gaps as JSON in this file (default: stdout)")
    parser.add_argument("--report", type=Path, help="Write the report as Markdown in this file")
    parser.add_argument("--today", type=date.fromisoformat, default=None, help="Override today's date, YYYY-MM-DD")
    parser.add_argument("--max-age-days", type=int, default=DEFAULT_MAX_AGE_DAYS, help="Age of the limits file")
    args = parser.parse_args(argv)

    try:
        report = detect(
            load_limits(args.limits),
            load_runtimes(args.runtimes),
            args.today or date.today(),  # noqa: DTZ011
            args.max_age_days,
        )
    except (OSError, ValueError, TypeError, KeyError) as e:
        print(f"Invalid input: {e}", file=sys.stderr)
        return 2

    payload = json.dumps(report.to_dict(), indent=2)
    if args.output:
        args.output.write_text(payload + "\n")
    else:
        print(payload)

    if args.report:
        args.report.write_text(render_report(report))

    return 0


if __name__ == "__main__":
    sys.exit(main())

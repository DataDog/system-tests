#!/usr/bin/env python3
"""Build a (scenario, weblog) coverage map for dd-trace-java from system-tests logs.

Why two channels?
-----------------
When dd-trace-java starts inside a weblog container, the JVM eagerly loads 1-2
descriptor classes (`InstrumenterModule`) for almost every module under
`dd-java-agent/instrumentation/` just to check `isApplicable()`, even when that
framework is not present in the weblog. Similarly, product modules such as
`agent-debugger` load startup/config classes in every scenario.

To avoid that startup noise, this script separates coverage into two channels:
1. `instrumentation_module_to_weblogs` (for `dd-java-agent/instrumentation/**`):
   Built strictly from captured tracer telemetry (`app-integrations-change`,
   `enabled: true`), which only lists integrations that actually applied to the
   weblog. This gives clean weblog selection (e.g. `vertx-4.0` -> `vertx4`).
2. `file_to_targets` and `product_module_to_targets` (for non-instrumentation code):
   Built from JVM `-Xlog:class+load` (`logs_<scenario>/docker/weblog/logs/classes.log`,
   enabled via `SYSTEM_TESTS_COLLECT_TRACER_COVERAGE=1`). File-level resolution
   separates feature execution files (e.g. `LogProbe.java`) from startup classes,
   while `product_module_to_targets` serves as a fallback for non-Java resources
   (e.g. JSON rules or `.properties` files).
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any
import xml.etree.ElementTree as ET

JAVA_TRACER_PREFIXES: tuple[str, ...] = ("datadog.", "com.datadog.")
INSTRUMENTATION_PREFIX = "dd-java-agent/instrumentation/"

_SOURCE_EXTENSIONS: tuple[str, ...] = (".java", ".groovy", ".kt")
_SKIP_REPO_DIRS: frozenset[str] = frozenset(
    {".git", ".gradle", "build", "out", "node_modules", "dd-smoke-tests", "build-logic", "buildSrc"}
)
_SKIP_MAIN_SUBDIRS: frozenset[str] = frozenset({"resources", "docs", "proto", "c", "cpp", "jni"})

_XLOG_CLASS_LOAD_RE = re.compile(r"\[class,load\]\s+([A-Za-z0-9_$.]+)\b")
_VERBOSE_CLASS_RE = re.compile(r"\[Loaded\s+([A-Za-z0-9_$.]+)\s+from\b")
_JAVA_PACKAGE_RE = re.compile(r"^\s*package\s+([A-Za-z0-9_.]+)\s*;", re.MULTILINE)

_MIN_COMPARISON_RUNS = 2
_LOG_ARG_WITH_SCENARIO = 2
_LOG_ARG_WITH_WEBLOG = 3


@dataclass
class JavaRepoIndex:
    """Lookup tables built by scanning a local `dd-trace-java` checkout."""

    fqcn_to_modules: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    fqcn_to_files: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    package_to_modules: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    instrumentation_modules: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    all_modules: set[str] = field(default_factory=set)

    def resolve_class(self, fqcn: str) -> tuple[set[str], set[str]]:
        """Resolve a JVM class name (including inner `$` classes) to (modules, source_files)."""
        top_level = fqcn.split("$", 1)[0]
        if top_level in self.fqcn_to_modules:
            return set(self.fqcn_to_modules[top_level]), set(self.fqcn_to_files[top_level])

        if "." in top_level:
            package = top_level.rsplit(".", 1)[0]
            pkg_modules = self.package_to_modules.get(package)
            if pkg_modules and len(pkg_modules) == 1:
                return set(pkg_modules), set()

        return set(), set()

    def resolve_instrumentation(self, integration_name: str) -> set[str]:
        """Map a telemetry integration name (e.g. `vertx-4.0`) to instrumentation Gradle module(s)."""
        return set(self.instrumentation_modules.get(_normalize_key(integration_name), set()))


@dataclass
class RunExtraction:
    """Extracted coverage data for a single (scenario, weblog) system-tests run."""

    scenario: str
    weblog: str
    library_version: str
    log_dir: Path
    product_modules: set[str]
    product_source_files: set[str]
    instrumentation_modules: set[str]
    applied_instrumentations: set[str]
    class_count: int
    resolved_class_count: int
    unresolved_classes: list[str]


def _normalize_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _git_head_sha(repo_path: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_path), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        )
        return result.stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return "unknown"


def _extract_package_name(source_file: Path, source_root: Path) -> str:
    try:
        head = source_file.read_text(encoding="utf-8", errors="ignore")[:4096]
    except OSError:
        head = ""
    match = _JAVA_PACKAGE_RE.search(head)
    if match:
        return match.group(1)
    rel_parent = source_file.parent.relative_to(source_root)
    return "" if str(rel_parent) == "." else ".".join(rel_parent.parts)


def build_java_repo_index(tracer_repo: Path) -> JavaRepoIndex:
    """Index Gradle modules and `src/main/*` source files in a `dd-trace-java` checkout."""
    index = JavaRepoIndex()
    repo_root = tracer_repo.resolve()

    build_files = sorted(set(repo_root.rglob("build.gradle")) | set(repo_root.rglob("build.gradle.kts")))
    for build_file in build_files:
        module_dir = build_file.parent
        if module_dir == repo_root:
            continue
        rel_parts = module_dir.relative_to(repo_root).parts
        if any(part in _SKIP_REPO_DIRS for part in rel_parts):
            continue

        module_rel = module_dir.relative_to(repo_root).as_posix()
        index.all_modules.add(module_rel)

        if module_rel.startswith(INSTRUMENTATION_PREFIX):
            sub_parts = module_rel.removeprefix(INSTRUMENTATION_PREFIX).split("/")
            for part in sub_parts:
                index.instrumentation_modules[_normalize_key(part)].add(module_rel)

        src_main = module_dir / "src" / "main"
        if not src_main.is_dir():
            continue

        for lang_dir in src_main.iterdir():
            if not lang_dir.is_dir() or lang_dir.name in _SKIP_MAIN_SUBDIRS:
                continue
            for source_file in lang_dir.rglob("*"):
                if not source_file.is_file() or source_file.suffix not in _SOURCE_EXTENSIONS:
                    continue
                if source_file.name in ("package-info.java", "module-info.java"):
                    continue
                pkg = _extract_package_name(source_file, lang_dir)
                if not pkg:
                    continue
                fqcn = f"{pkg}.{source_file.stem}"
                rel_source = source_file.relative_to(repo_root).as_posix()
                index.fqcn_to_modules[fqcn].add(module_rel)
                index.fqcn_to_files[fqcn].add(rel_source)
                index.package_to_modules[pkg].add(module_rel)

    return index


def parse_classes_log(classes_log: Path) -> set[str]:
    """Parse `-Xlog:class+load` or `-verbose:class` output and return tracer class names."""
    classes: set[str] = set()
    if not classes_log.is_file():
        return classes

    with classes_log.open(encoding="utf-8", errors="ignore") as f:
        for line in f:
            match = _XLOG_CLASS_LOAD_RE.search(line) or _VERBOSE_CLASS_RE.search(line)
            if not match:
                continue
            fqcn = match.group(1)
            if fqcn.startswith(JAVA_TRACER_PREFIXES):
                classes.add(fqcn)
    return classes


def parse_applied_instrumentations(log_dir: Path) -> set[str]:
    """Extract enabled integration names from captured `app-integrations-change` telemetry."""
    integrations: set[str] = set()
    lib_dir = log_dir / "interfaces" / "library"
    if not lib_dir.is_dir():
        return integrations

    for json_file in sorted(lib_dir.glob("*telemetry*.json")):
        try:
            data = json.loads(json_file.read_text(encoding="utf-8", errors="ignore"))
        except (OSError, json.JSONDecodeError):
            continue
        content = data.get("request", {}).get("content")
        if not isinstance(content, dict):
            continue

        events: list[dict[str, Any]] = []
        req_type = content.get("request_type")
        if req_type == "app-integrations-change":
            events.append(content)
        elif req_type == "message-batch" and isinstance(content.get("payload"), list):
            events.extend(
                item
                for item in content["payload"]
                if isinstance(item, dict) and item.get("request_type") == "app-integrations-change"
            )

        for event in events:
            payload = event.get("payload", {})
            if not isinstance(payload, dict):
                continue
            for item in payload.get("integrations", []):
                if isinstance(item, dict) and item.get("enabled") is True and isinstance(item.get("name"), str):
                    integrations.add(item["name"])

    return integrations


def detect_run_metadata(
    log_dir: Path,
    override_scenario: str | None = None,
    override_weblog: str | None = None,
) -> tuple[str, str, str]:
    """Detect `(scenario, weblog, library_version)` from `reportJunit.xml` or `feature_parity.json`."""
    scenario = override_scenario
    weblog = override_weblog
    library_version = "unknown"

    fp_path = log_dir / "feature_parity.json"
    if fp_path.is_file():
        try:
            fp = json.loads(fp_path.read_text(encoding="utf-8"))
            scenario = scenario or fp.get("scenario")
            weblog = weblog or fp.get("variant")
            for dep in fp.get("testedDependencies", []):
                if isinstance(dep, dict) and dep.get("name") == "library":
                    library_version = str(dep.get("version", "unknown"))
                    break
        except (OSError, json.JSONDecodeError):
            pass

    junit_path = log_dir / "reportJunit.xml"
    if junit_path.is_file() and (not scenario or not weblog or library_version == "unknown"):
        try:
            root = ET.parse(junit_path).getroot()  # noqa: S314
            props = {
                prop.attrib["name"]: prop.attrib.get("value", "")
                for prop in root.findall("./testsuite/properties/property")
                if "name" in prop.attrib
            }
            scenario = scenario or props.get("dd_tags[systest.suite.context.scenario]") or None
            weblog = weblog or props.get("dd_tags[systest.suite.context.weblog_variant]") or None
            if library_version == "unknown":
                library_version = props.get("dd_tags[systest.suite.context.library.version]") or library_version
        except (OSError, ET.ParseError):
            pass

    return (
        scenario or log_dir.name.removeprefix("logs_").upper(),
        weblog or "unknown",
        library_version,
    )


def extract_run(
    log_dir: Path,
    index: JavaRepoIndex,
    *,
    scenario: str | None = None,
    weblog: str | None = None,
) -> RunExtraction:
    """Extract two-channel coverage data from one `logs_<scenario>/` directory."""
    resolved_scenario, resolved_weblog, library_version = detect_run_metadata(log_dir, scenario, weblog)
    classes_log = log_dir / "docker" / "weblog" / "logs" / "classes.log"
    if not classes_log.is_file():
        raise FileNotFoundError(
            f"Missing {classes_log}. Run the scenario with SYSTEM_TESTS_COLLECT_TRACER_COVERAGE=1 first."
        )

    loaded_classes = parse_classes_log(classes_log)
    product_modules: set[str] = set()
    product_source_files: set[str] = set()
    unresolved: list[str] = []
    resolved_count = 0

    for fqcn in sorted(loaded_classes):
        matched_modules, matched_files = index.resolve_class(fqcn)
        if not matched_modules:
            unresolved.append(fqcn)
            continue
        resolved_count += 1
        # Exclude `dd-java-agent/instrumentation/*` from class+load indexes because
        # `InstrumenterModule` descriptors are eagerly loaded at agent startup.
        for mod in matched_modules:
            if not mod.startswith(INSTRUMENTATION_PREFIX):
                product_modules.add(mod)
        for src in matched_files:
            if not src.startswith(INSTRUMENTATION_PREFIX):
                product_source_files.add(src)

    applied_instrumentations = parse_applied_instrumentations(log_dir)
    instrumentation_modules: set[str] = set()
    for inst_name in applied_instrumentations:
        instrumentation_modules.update(index.resolve_instrumentation(inst_name))

    return RunExtraction(
        scenario=resolved_scenario,
        weblog=resolved_weblog,
        library_version=library_version,
        log_dir=log_dir,
        product_modules=product_modules,
        product_source_files=product_source_files,
        instrumentation_modules=instrumentation_modules,
        applied_instrumentations=applied_instrumentations,
        class_count=len(loaded_classes),
        resolved_class_count=resolved_count,
        unresolved_classes=unresolved,
    )


def build_coverage_map(runs: list[RunExtraction], tracer_repo: Path) -> dict[str, Any]:
    """Assemble the JSON coverage map with separate instrumentation and product indexes."""
    scenarios_map: dict[str, dict[str, Any]] = {}
    instrumentation_to_weblogs: dict[str, set[str]] = defaultdict(set)
    file_to_targets: dict[str, list[dict[str, str]]] = defaultdict(list)
    product_module_to_targets: dict[str, list[dict[str, str]]] = defaultdict(list)

    by_scenario: dict[str, list[RunExtraction]] = defaultdict(list)
    for run in runs:
        by_scenario[run.scenario].append(run)

    for scenario_name, scenario_runs in sorted(by_scenario.items()):
        weblogs_map: dict[str, dict[str, Any]] = {}
        for run in sorted(scenario_runs, key=lambda r: r.weblog):
            target = {"scenario": scenario_name, "weblog": run.weblog}
            weblogs_map[run.weblog] = {
                "library_version": run.library_version,
                "applied_instrumentations": sorted(run.applied_instrumentations),
                "instrumentation_modules": sorted(run.instrumentation_modules),
                "product_modules": sorted(run.product_modules),
                "product_source_file_count": len(run.product_source_files),
                "class_count": run.class_count,
                "resolved_class_count": run.resolved_class_count,
                "unresolved_class_count": len(run.unresolved_classes),
            }
            for inst_mod in run.instrumentation_modules:
                instrumentation_to_weblogs[inst_mod].add(run.weblog)
            for src_file in run.product_source_files:
                file_to_targets[src_file].append(target)
            for prod_mod in run.product_modules:
                product_module_to_targets[prod_mod].append(target)

        scenarios_map[scenario_name] = {"weblogs": weblogs_map}

    for targets in file_to_targets.values():
        targets.sort(key=lambda t: (t["scenario"], t["weblog"]))
    for targets in product_module_to_targets.values():
        targets.sort(key=lambda t: (t["scenario"], t["weblog"]))

    return {
        "schema_version": 2,
        "library": "java",
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tracer_commit_sha": _git_head_sha(tracer_repo),
        "system_tests_sha": _git_head_sha(Path.cwd()),
        "instrumentation_module_to_weblogs": {
            mod: sorted(weblogs) for mod, weblogs in sorted(instrumentation_to_weblogs.items())
        },
        "file_to_targets": dict(sorted(file_to_targets.items())),
        "product_module_to_targets": dict(sorted(product_module_to_targets.items())),
        "scenarios": scenarios_map,
    }


def _find_parent_module(file_path: str, known_modules: set[str]) -> str | None:
    """Return the deepest known Gradle module prefix containing `file_path`."""
    parts = Path(file_path).parts
    for end in range(len(parts) - 1, 0, -1):
        candidate = "/".join(parts[:end])
        if candidate in known_modules:
            return candidate
    return None


def query_changed_files(coverage_map: dict[str, Any], changed_files: list[str]) -> dict[str, Any]:
    """Resolve a list of changed `dd-trace-java` file paths against a coverage map.

    Returns a dictionary with:
    - `selected_weblogs`: weblogs matched by instrumentation changes
    - `selected_targets`: `(scenario, weblog)` pairs matched by product file/module changes
    - `unmapped_files`: files not found in the map (callers should fail-open to full matrix)
    - `file_matches`: per-file explanation of which channel matched
    """
    inst_to_weblogs: dict[str, list[str]] = coverage_map.get("instrumentation_module_to_weblogs", {})
    file_to_targets: dict[str, list[dict[str, str]]] = coverage_map.get("file_to_targets", {})
    mod_to_targets: dict[str, list[dict[str, str]]] = coverage_map.get("product_module_to_targets", {})

    inst_modules = set(inst_to_weblogs)
    prod_modules = set(mod_to_targets)

    selected_weblogs: set[str] = set()
    selected_targets: set[tuple[str, str]] = set()
    unmapped_files: list[str] = []
    file_matches: list[dict[str, Any]] = []

    for path in changed_files:
        if path.startswith(INSTRUMENTATION_PREFIX):
            inst_mod = _find_parent_module(path, inst_modules)
            if inst_mod is not None:
                weblogs = inst_to_weblogs[inst_mod]
                selected_weblogs.update(weblogs)
                file_matches.append(
                    {"path": path, "channel": "telemetry_instrumentation", "module": inst_mod, "weblogs": weblogs}
                )
            else:
                unmapped_files.append(path)
                file_matches.append({"path": path, "channel": "unmapped"})
            continue

        if path in file_to_targets:
            targets = file_to_targets[path]
            for t in targets:
                selected_targets.add((t["scenario"], t["weblog"]))
            file_matches.append({"path": path, "channel": "classload_file", "targets": targets})
            continue

        prod_mod = _find_parent_module(path, prod_modules)
        if prod_mod is not None:
            targets = mod_to_targets[prod_mod]
            for t in targets:
                selected_targets.add((t["scenario"], t["weblog"]))
            file_matches.append(
                {"path": path, "channel": "classload_product_module", "module": prod_mod, "targets": targets}
            )
            continue

        unmapped_files.append(path)
        file_matches.append({"path": path, "channel": "unmapped"})

    return {
        "selected_weblogs": sorted(selected_weblogs),
        "selected_targets": [{"scenario": s, "weblog": w} for s, w in sorted(selected_targets)],
        "unmapped_files": unmapped_files,
        "file_matches": file_matches,
    }


def _parse_log_arg(raw: str) -> tuple[Path, str | None, str | None]:
    parts = raw.split(":")
    if len(parts) == 1:
        return Path(parts[0]), None, None
    if len(parts) == _LOG_ARG_WITH_SCENARIO:
        return Path(parts[0]), parts[1] or None, None
    if len(parts) == _LOG_ARG_WITH_WEBLOG:
        return Path(parts[0]), parts[1] or None, parts[2] or None
    raise ValueError(f"Invalid --logs entry '{raw}'. Expected '<path>' or '<path>:<scenario>:<weblog>'.")


def print_report(runs: list[RunExtraction]) -> None:
    """Print a concise scenario-level and weblog-level differentiation summary."""
    print("\n" + "=" * 84)
    print("JAVA TRACER COVERAGE MAP — DIFFERENTIATION REPORT")
    print("=" * 84)

    print(f"\n{'Scenario':<28} {'Weblog':<18} {'Classes':>8} {'Resolved':>9} {'ProdFiles':>10} {'Inst':>6}")
    print("-" * 84)
    for run in sorted(runs, key=lambda r: (r.scenario, r.weblog)):
        pct = (100.0 * run.resolved_class_count / run.class_count) if run.class_count else 0.0
        print(
            f"{run.scenario:<28} {run.weblog:<18} {run.class_count:>8} "
            f"{pct:>8.1f}% {len(run.product_source_files):>10} {len(run.applied_instrumentations):>6}"
        )

    by_weblog: dict[str, list[RunExtraction]] = defaultdict(list)
    for run in runs:
        by_weblog[run.weblog].append(run)

    print("\nScenario discrimination (product .java files, same weblog):")
    for weblog, w_runs in sorted(by_weblog.items()):
        if len(w_runs) < _MIN_COMPARISON_RUNS:
            continue
        union_files = set().union(*(r.product_source_files for r in w_runs))
        common_files = set.intersection(*(r.product_source_files for r in w_runs)) if union_files else set()
        overlap = (100.0 * len(common_files) / len(union_files)) if union_files else 0.0
        print(f"  {weblog}: {len(union_files)} union | {len(common_files)} common ({overlap:.1f}% overlap)")
        for run in sorted(w_runs, key=lambda r: r.scenario):
            others = set().union(*(r.product_source_files for r in w_runs if r is not run))
            exclusive_count = len(run.product_source_files - others)
            print(f"    * {run.scenario}: {len(run.product_source_files)} files ({exclusive_count} exclusive)")

    by_scenario: dict[str, list[RunExtraction]] = defaultdict(list)
    for run in runs:
        by_scenario[run.scenario].append(run)

    print("\nWeblog discrimination (telemetry instrumentations, same scenario):")
    for scenario, s_runs in sorted(by_scenario.items()):
        if len(s_runs) < _MIN_COMPARISON_RUNS:
            continue
        union_inst = set().union(*(r.applied_instrumentations for r in s_runs))
        common_inst = set.intersection(*(r.applied_instrumentations for r in s_runs)) if union_inst else set()
        overlap = (100.0 * len(common_inst) / len(union_inst)) if union_inst else 0.0
        print(f"  {scenario}: {len(union_inst)} union | {len(common_inst)} common ({overlap:.1f}% overlap)")
        for run in sorted(s_runs, key=lambda r: r.weblog):
            others = set().union(*(r.applied_instrumentations for r in s_runs if r is not run))
            exclusive = sorted(run.applied_instrumentations - others)
            print(f"    * {run.weblog}: {len(run.applied_instrumentations)} inst ({len(exclusive)} exclusive)")
    print()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build a two-channel Java tracer coverage map from system-tests log folders."
    )
    parser.add_argument(
        "--tracer-repo",
        type=Path,
        required=True,
        help="Path to a local dd-trace-java checkout.",
    )
    parser.add_argument(
        "--logs",
        nargs="+",
        required=True,
        help="One or more log folders: '<path>' or '<path>:<scenario>:<weblog>'.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional path to write the JSON coverage map.",
    )
    parser.add_argument(
        "--query-files",
        nargs="+",
        default=None,
        help="Optional list of changed dd-trace-java paths to query against the generated map.",
    )
    parser.add_argument(
        "--no-report",
        action="store_true",
        help="Suppress the differentiation report on stdout.",
    )
    args = parser.parse_args(argv)

    if not args.tracer_repo.is_dir():
        parser.error(f"--tracer-repo does not exist or is not a directory: {args.tracer_repo}")

    index = build_java_repo_index(args.tracer_repo)
    print(
        f"Indexed {len(index.all_modules)} Gradle modules and "
        f"{len(index.fqcn_to_modules)} classes from {args.tracer_repo}",
        file=sys.stderr,
    )

    runs: list[RunExtraction] = []
    for raw_log in args.logs:
        log_dir, override_scenario, override_weblog = _parse_log_arg(raw_log)
        runs.append(extract_run(log_dir, index, scenario=override_scenario, weblog=override_weblog))

    coverage_map = build_coverage_map(runs, args.tracer_repo)

    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(coverage_map, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote coverage map to {args.output}", file=sys.stderr)

    if not args.no_report:
        print_report(runs)

    if args.query_files:
        result = query_changed_files(coverage_map, args.query_files)
        print(json.dumps(result, indent=2))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

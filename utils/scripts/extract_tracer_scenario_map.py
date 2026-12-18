#!/usr/bin/env python3
"""Build a (scenario, weblog) coverage map for dd-trace-java from system-tests logs.

Uses two signals to avoid JVM startup classloading noise:
1. `instrumentation_module_to_weblogs`: built from `app-integrations-change` telemetry
   (`enabled: true`) so `dd-java-agent/instrumentation/**` maps only to weblogs where
   each integration actually applied.
2. `file_to_targets` and `product_module_to_targets`: built from `-Xlog:class+load`
   (`classes.log`, enabled with `SYSTEM_TESTS_COLLECT_TRACER_COVERAGE=true`) for
   non-instrumentation code. File-level resolution separates feature code from startup
   classes; `product_module_to_targets` is the fallback for non-Java resources.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET

TRACER_PREFIXES = ("datadog.", "com.datadog.")
INSTRUMENTATION_PREFIX = "dd-java-agent/instrumentation/"
SOURCE_EXTS = (".java", ".groovy", ".kt")
SKIP_DIRS = {".git", ".gradle", "build", "out", "dd-smoke-tests", "build-logic", "buildSrc"}
SKIP_MAIN_SUBDIRS = {"resources", "docs", "proto", "c", "cpp", "jni"}

CLASS_LOAD_RE = re.compile(r"\[class,load\]\s+([A-Za-z0-9_$.]+)\b")
PACKAGE_RE = re.compile(r"^\s*package\s+([A-Za-z0-9_.]+)\s*;", re.MULTILINE)


def normalize_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def index_java_repo(
    repo_root: Path,
) -> tuple[dict[str, set[str]], dict[str, set[str]], dict[str, set[str]]]:
    """Scan dd-trace-java and return (fqcn_to_files, fqcn_to_modules, integration_to_modules)."""
    repo_root = repo_root.resolve()
    fqcn_to_files: dict[str, set[str]] = defaultdict(set)
    fqcn_to_modules: dict[str, set[str]] = defaultdict(set)
    integration_to_modules: dict[str, set[str]] = defaultdict(set)

    build_files = sorted(set(repo_root.rglob("build.gradle")) | set(repo_root.rglob("build.gradle.kts")))
    for build_file in build_files:
        module_dir = build_file.parent
        if module_dir == repo_root or any(p in SKIP_DIRS for p in module_dir.relative_to(repo_root).parts):
            continue

        module = module_dir.relative_to(repo_root).as_posix()
        if module.startswith(INSTRUMENTATION_PREFIX):
            for part in module.removeprefix(INSTRUMENTATION_PREFIX).split("/"):
                integration_to_modules[normalize_name(part)].add(module)

        src_main = module_dir / "src" / "main"
        if not src_main.is_dir():
            continue

        for lang_dir in src_main.iterdir():
            if not lang_dir.is_dir() or lang_dir.name in SKIP_MAIN_SUBDIRS:
                continue
            for src in lang_dir.rglob("*"):
                if not src.is_file() or src.suffix not in SOURCE_EXTS or src.stem in ("package-info", "module-info"):
                    continue
                head = src.read_text(encoding="utf-8", errors="ignore")[:4096]
                match = PACKAGE_RE.search(head)
                if not match:
                    continue
                fqcn = f"{match.group(1)}.{src.stem}"
                fqcn_to_files[fqcn].add(src.relative_to(repo_root).as_posix())
                fqcn_to_modules[fqcn].add(module)

    return fqcn_to_files, fqcn_to_modules, integration_to_modules


def read_run_metadata(log_dir: Path) -> tuple[str, str]:
    """Read (scenario, weblog) from reportJunit.xml, falling back to folder name."""
    junit_path = log_dir / "reportJunit.xml"
    if junit_path.is_file():
        root = ET.parse(junit_path).getroot()  # noqa: S314
        props = {p.attrib["name"]: p.attrib.get("value", "") for p in root.findall("./testsuite/properties/property")}
        scenario = props.get("dd_tags[systest.suite.context.scenario]")
        weblog = props.get("dd_tags[systest.suite.context.weblog_variant]")
        if scenario and weblog:
            return scenario, weblog
    return log_dir.name.removeprefix("logs_").upper(), "unknown"


def read_loaded_classes(classes_log: Path) -> set[str]:
    """Return top-level dd-trace-java class names from a JVM -Xlog:class+load file."""
    classes: set[str] = set()
    with classes_log.open(encoding="utf-8", errors="ignore") as f:
        for line in f:
            match = CLASS_LOAD_RE.search(line)
            if match and match.group(1).startswith(TRACER_PREFIXES):
                classes.add(match.group(1).split("$", 1)[0])
    return classes


def read_applied_integrations(log_dir: Path) -> set[str]:
    """Return enabled integration names from captured app-integrations-change telemetry."""
    integrations: set[str] = set()
    lib_dir = log_dir / "interfaces" / "library"
    if not lib_dir.is_dir():
        return integrations

    for json_file in sorted(lib_dir.glob("*telemetry*.json")):
        content = json.loads(json_file.read_text(encoding="utf-8", errors="ignore")).get("request", {}).get("content")
        if not isinstance(content, dict):
            continue
        events = content["payload"] if content.get("request_type") == "message-batch" else [content]
        for event in events:
            if not isinstance(event, dict) or event.get("request_type") != "app-integrations-change":
                continue
            for item in event.get("payload", {}).get("integrations", []):
                if item.get("enabled") is True and isinstance(item.get("name"), str):
                    integrations.add(item["name"])
    return integrations


def build_coverage_map(log_dirs: list[Path], tracer_repo: Path) -> dict[str, object]:
    """Build the two-channel coverage map JSON from one or more system-tests log folders."""
    fqcn_to_files, fqcn_to_modules, integration_to_modules = index_java_repo(tracer_repo)

    instrumentation_to_weblogs: dict[str, set[str]] = defaultdict(set)
    file_to_targets: dict[str, list[dict[str, str]]] = defaultdict(list)
    product_module_to_targets: dict[str, list[dict[str, str]]] = defaultdict(list)

    for log_dir in log_dirs:
        scenario, weblog = read_run_metadata(log_dir)
        classes_log = log_dir / "docker" / "weblog" / "logs" / "classes.log"
        if not classes_log.is_file():
            raise FileNotFoundError(f"Missing {classes_log}. Run with SYSTEM_TESTS_COLLECT_TRACER_COVERAGE=true first.")

        target = {"scenario": scenario, "weblog": weblog}

        # Channel 1: instrumentation modules -> weblogs (telemetry only)
        for integration in read_applied_integrations(log_dir):
            for module in integration_to_modules.get(normalize_name(integration), ()):
                instrumentation_to_weblogs[module].add(weblog)

        # Channel 2: product .java files & modules -> (scenario, weblog) (class+load)
        seen_files: set[str] = set()
        seen_modules: set[str] = set()
        for fqcn in read_loaded_classes(classes_log):
            seen_files.update(f for f in fqcn_to_files.get(fqcn, ()) if not f.startswith(INSTRUMENTATION_PREFIX))
            seen_modules.update(m for m in fqcn_to_modules.get(fqcn, ()) if not m.startswith(INSTRUMENTATION_PREFIX))

        for src_file in sorted(seen_files):
            file_to_targets[src_file].append(target)
        for module in sorted(seen_modules):
            product_module_to_targets[module].append(target)

    return {
        "library": "java",
        "instrumentation_module_to_weblogs": {
            mod: sorted(weblogs) for mod, weblogs in sorted(instrumentation_to_weblogs.items())
        },
        "file_to_targets": dict(sorted(file_to_targets.items())),
        "product_module_to_targets": dict(sorted(product_module_to_targets.items())),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Extract Java tracer coverage map from system-tests log folders.")
    parser.add_argument("--tracer-repo", type=Path, required=True, help="Path to local dd-trace-java checkout.")
    parser.add_argument("--logs", type=Path, nargs="+", required=True, help="One or more logs_<scenario> folders.")
    parser.add_argument("--output", type=Path, default=None, help="Write JSON coverage map to this file.")
    args = parser.parse_args(argv)

    coverage_map = build_coverage_map(args.logs, args.tracer_repo)
    serialized = json.dumps(coverage_map, indent=2) + "\n"

    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(serialized, encoding="utf-8")
    else:
        print(serialized, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Compute the `.importlinter` of an arm, from the one of a stripped tree (held-out tests deleted).

Both arms: drop the ignore lines that match no import anymore (those of the deleted `test_*.py` files), since
`unmatched_ignore_imports_alerting = error` would reject them.

Arm A, on top: today's real rules for new tests. The per-file ratchet lines of today's tests are replaced by one
general line per internal module that tests commonly import (ARM_A_GENERAL), so a new test can import them as
today's tests do.

Arm B, on top: tests may import only the `utils` root, `utils.pytest` and `utils.components.*`. The blanket
ignores of today's public submodules (`utils.interfaces`, `utils.waf_rules`) are dropped, and the helper
modules kept from today (they still use today's API) get explicit ratchet lines.

Usage: python tools/importlinter_for_arm.py {a,b} <stripped tree>   (prints the result)
"""

from pathlib import Path
import re
import sys

PUBLIC_CONTRACT = "[importlinter:contract:utils-public-interface]"
BENCH_OVERLAY = Path(__file__).resolve().parent.parent / "overlay"
ARM_B_DROPPED = {"tests.** -> utils.interfaces", "tests.** -> utils.waf_rules"}
ARM_B_ALLOWED = ["utils.pytest", "utils.components"]

# Arm A: internal modules that existing tests on main import for their constants, types and helpers (each by
# 3+ test files, plus utils.waf_rules, a public submodule today). Today each test file has its own ratchet line;
# the stripped tree has none of those files, so arm A gets one general line per module instead.
ARM_A_GENERAL = [
    "utils._weblog",
    "utils.buddies",
    "utils.dd_constants",
    "utils.dd_types",
    "utils.docker_fixtures",
    "utils.docker_fixtures._test_agent",
    "utils.docker_fixtures.parametric",
    "utils.docker_fixtures.spec.trace",
    "utils.docker_fixtures.spec.tracecontext",
    "utils.interfaces._library.miscs",
    "utils.mocked_backend",
    "utils.mocked_backend.ffe",
    "utils.proxy.mocked_response",
    "utils.telemetry",
    "utils.telemetry_utils",
    "utils.waf_rules",
]


def pattern_to_regex(pattern: str) -> re.Pattern[str]:
    parts = []
    for segment in pattern.split("."):
        if segment == "**":
            parts.append(r"[^.]+(\.[^.]+)*")
        elif segment == "*":
            parts.append(r"[^.]+")
        else:
            parts.append(re.escape(segment))
    return re.compile(r"\.".join(parts) + "$")


def build_graph(tree: Path):  # noqa: ANN201
    import grimp  # noqa: PLC0415 (installed with import-linter, only needed here)

    sys.path.insert(0, str(tree))
    return grimp.build_graph("tests", "utils", include_external_packages=True)


def direct_imports(graph) -> list[tuple[str, str]]:  # noqa: ANN001
    return [
        (importer, imported)
        for importer in graph.modules
        for imported in graph.find_modules_directly_imported_by(importer)
    ]


def matches(line: str, imports: list[tuple[str, str]]) -> bool:
    importer, imported = (pattern_to_regex(part.strip()) for part in line.split("->"))
    return any(importer.match(a) and imported.match(b) for a, b in imports)


def strip_unmatched(lines: list[str], imports: list[tuple[str, str]]) -> list[str]:
    result = []
    for line in lines:
        stripped = line.strip()
        if "->" in stripped and not stripped.startswith("#") and line.startswith((" ", "\t")):
            if not matches(stripped, imports):
                continue
        result.append(line)
    return result


def helper_ignores(imports: list[tuple[str, str]], existing: list[str]) -> list[str]:
    needed = set()
    for importer, imported in imports:
        if not importer.startswith("tests.") or importer.startswith("tests.test_the_test"):
            continue
        if not imported.startswith("utils."):
            continue
        if any(imported == allowed or imported.startswith(allowed + ".") for allowed in ARM_B_ALLOWED):
            continue
        if any(matches(line, [(importer, imported)]) for line in existing):
            continue
        needed.add(f"{importer} -> {imported}")
    return sorted(needed)


def public_contract_bounds(lines: list[str]) -> tuple[int, int]:
    start = lines.index(PUBLIC_CONTRACT + "\n")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("[")), len(lines))
    return start, end


def arm_a(lines: list[str]) -> list[str]:
    start, end = public_contract_bounds(lines)
    result = lines[:start]
    for line in lines[start:end]:
        if line.startswith("unmatched_ignore_imports_alerting"):
            # the general lines below may have no importer in the stripped tree
            result.append("unmatched_ignore_imports_alerting = none\n")
            continue
        result.append(line)
        if line.strip() == "# public submodules":
            result.append("    # arm A: internal modules that existing tests import for constants, types and helpers\n")
            result.extend(f"    tests.** -> {module}\n" for module in ARM_A_GENERAL)
    return result + lines[end:]


def arm_b(lines: list[str], imports: list[tuple[str, str]]) -> list[str]:
    start = lines.index(PUBLIC_CONTRACT + "\n")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("[")), len(lines))
    section = lines[start:end]
    # keep the trailing comments/blank lines that belong to the next section
    tail_start = len(section)
    while tail_start > 0 and (not section[tail_start - 1].strip() or section[tail_start - 1].lstrip().startswith("#")):
        tail_start -= 1
    section, tail = section[:tail_start], section[tail_start:]

    new_section = []
    for line in section:
        if line.startswith("name ="):
            new_section.append(
                "name = Tests only import utils through its public interface (utils root, utils.components)\n"
            )
            continue
        if line.strip() in ARM_B_DROPPED:
            continue
        new_section.append(line)
        if line.strip() == "# public submodules":
            new_section.append("    tests.** -> utils.components.**\n")

    existing = [line.strip() for line in new_section if "->" in line and not line.strip().startswith("#")]
    extra = helper_ignores(imports, existing)
    if extra:
        new_section.append("    # arm B: helper modules kept from today still use today's API\n")
        new_section.extend(f"    {line}\n" for line in extra)
    return lines[:start] + new_section + tail + lines[end:] + info_contract()


def info_contract() -> list[str]:
    """RFC enforcement table: a component's `info` never imports its `live` or `record` (or any other's)."""
    components = BENCH_OVERLAY / "utils" / "components"
    info = sorted(f"utils.components.{p.parent.name}.info" for p in components.glob("*/info.py"))
    handles = sorted(
        [f"utils.components.{p.parent.name}.{p.stem}" for p in components.glob("*/live.py")]
        + [f"utils.components.{p.parent.name}.record" for p in components.glob("*/record.py")]
        + [f"utils.components.{p.parent.parent.name}.record" for p in components.glob("*/record/__init__.py")]
    )
    return [
        "\n",
        "[importlinter:contract:info-no-live-record]\n",
        "name = A component's info never imports live or record\n",
        "type = forbidden\n",
        "source_modules =\n",
        *(f"    {m}\n" for m in info),
        "forbidden_modules =\n",
        *(f"    {m}\n" for m in sorted(handles)),
    ]


def main(arm: str, tree: Path) -> None:
    lines = (tree / ".importlinter").read_text(encoding="utf-8").splitlines(keepends=True)
    imports = direct_imports(build_graph(tree))
    lines = strip_unmatched(lines, imports)
    lines = arm_a(lines) if arm == "a" else arm_b(lines, imports)
    sys.stdout.write("".join(lines))


if __name__ == "__main__":
    main(sys.argv[1], Path(sys.argv[2]))

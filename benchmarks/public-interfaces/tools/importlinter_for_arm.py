"""Compute the `.importlinter` of an arm, from the one of a stripped tree (held-out tests deleted).

Both arms: drop the ignore lines whose importer no longer exists (the deleted `test_*.py` files), since
`unmatched_ignore_imports_alerting = error` would reject them.

Arm B, on top: tests may import only the `utils` root, `utils.pytest` and `utils.components.*`. The blanket
ignores of today's public submodules (`utils.interfaces`, `utils.waf_rules`) are dropped, and the helper
modules kept from today (they still use today's API) get explicit ratchet lines.

Usage: python tools/importlinter_for_arm.py {a,b} <stripped tree>   (prints the result)
"""

from pathlib import Path
import re
import sys

PUBLIC_CONTRACT = "[importlinter:contract:utils-public-interface]"
ARM_B_DROPPED = {"tests.** -> utils.interfaces", "tests.** -> utils.waf_rules"}
ARM_B_ALLOWED = ["utils.pytest", "utils.components"]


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
    return lines[:start] + new_section + tail + lines[end:]


def main(arm: str, tree: Path) -> None:
    lines = (tree / ".importlinter").read_text(encoding="utf-8").splitlines(keepends=True)
    imports = direct_imports(build_graph(tree))
    lines = strip_unmatched(lines, imports)
    if arm == "b":
        lines = arm_b(lines, imports)
    sys.stdout.write("".join(lines))


if __name__ == "__main__":
    main(sys.argv[1], Path(sys.argv[2]))

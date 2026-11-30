"""Rewrite the non-test modules under tests/ that import names the arm B root no longer exports.

Arm B's `utils/__init__.py` drops today's handles (`weblog`, `HttpResponse`, `remote_config`). Helper modules
kept in both arms (`tests/**/utils.py`...) still use today's API: only their import lines change, to import
the same objects from where they live. The parametric conftest also takes the parametric app's type from the public
interface (LITERAL_REWRITES). Writes the rewritten copies under overlay/.

Usage: python tools/rewrite_helpers.py <repo root> <overlay dir>
"""

import ast
from pathlib import Path
import sys

# name imported from the utils root -> import line giving the same object
REPLACEMENTS = {
    "weblog": "from utils._weblog import weblog",
    "HttpResponse": "from utils._weblog import HttpResponse",
    "remote_config": "from utils import _remote_config as remote_config",
}


# literal rewrites: modules moved to the public interface, as the RFC's end state has them
LITERAL_REWRITES = {
    "tests/parametric/conftest.py": (
        "from utils.docker_fixtures import TestAgentAPI, ParametricTestClientApi as APMLibrary, "
        "docker_run, new_test_id\n",
        "from utils.components.parametric_app.live import ParametricApp as APMLibrary\n"
        # the fixture builds today's TestAgentAPI; TestAgent, its public form grouped by product, is a stub
        "from utils.docker_fixtures import TestAgentAPI, docker_run, new_test_id\n",
    ),
}


def rewrite(source: str, path: Path) -> str | None:
    """Rewrite every `from utils import ...` of a removed name, at any depth (functions, TYPE_CHECKING blocks).

    `import utils` followed by `utils.weblog` can't be rewritten line by line: it raises instead, so a new
    helper using it gets noticed.
    """
    tree = ast.parse(source)
    lines = source.splitlines(keepends=True)
    edits: list[tuple[int, int, str]] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "utils"
            and node.attr in REPLACEMENTS
        ):
            raise ValueError(f"{path}:{node.lineno}: `utils.{node.attr}` through `import utils`, rewrite it by hand")
        if not (isinstance(node, ast.ImportFrom) and node.module == "utils" and node.level == 0):
            continue
        moved = [a for a in node.names if a.name in REPLACEMENTS]
        if not moved:
            continue
        indent = " " * node.col_offset
        kept = [a for a in node.names if a.name not in REPLACEMENTS]
        new_lines = []
        if kept:
            names = ", ".join(a.name if a.asname is None else f"{a.name} as {a.asname}" for a in kept)
            new_lines.append(f"{indent}from utils import {names}\n")
        for alias in moved:
            line = REPLACEMENTS[alias.name]
            target = alias.asname or alias.name
            if target != alias.name:
                line = line.rsplit(" as ", 1)[0] if " as " in line else line
                line = f"{line} as {target}"
            new_lines.append(f"{indent}{line}\n")
        edits.append((node.lineno - 1, node.end_lineno or node.lineno, "".join(new_lines)))

    if not edits:
        return None
    for start, end, text in sorted(edits, reverse=True):
        lines[start:end] = [text]
    return "".join(lines)


def main(repo: Path, overlay: Path) -> None:
    for path in sorted((repo / "tests").rglob("*.py")):
        if path.name.startswith("test_"):
            continue  # removed from both arms
        source = path.read_text(encoding="utf-8")
        literal = LITERAL_REWRITES.get(str(path.relative_to(repo)))
        if literal:
            assert literal[0] in source, f"{path}: expected import line not found"
            source = source.replace(*literal)
        result = rewrite(source, path)
        if result is None and literal:
            result = source
        if result is None:
            continue
        target = overlay / path.relative_to(repo)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(result, encoding="utf-8")
        print(target.relative_to(overlay))


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))

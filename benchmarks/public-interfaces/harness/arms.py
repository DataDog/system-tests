"""Build the arm trees from the source SHA of tasks.json.

Both arms: `git archive` of the SHA, every `tests/**/test_*.py` removed, no `.git`, no RFC, no `benchmarks/`,
`.importlinter` from tools/importlinter_for_arm.py. Arm B: the overlay on top.
"""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import io

BENCH = Path(__file__).resolve().parent.parent
REPO = Path(subprocess.check_output(["git", "-C", str(BENCH), "rev-parse", "--show-toplevel"], text=True).strip())
TASKS = json.loads((BENCH / "tasks" / "tasks.json").read_text())
SHA = TASKS["source_sha"]


def export_sha(dest: Path, sha: str = SHA) -> None:
    """Extract the tree of a commit into dest (no .git)."""
    dest.mkdir(parents=True, exist_ok=False)
    archive = subprocess.check_output(["git", "-C", str(REPO), "archive", sha])
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(dest, filter="data")


def build_arm(arm: str, dest: Path, python: str = sys.executable) -> None:
    export_sha(dest)
    shutil.rmtree(dest / "benchmarks", ignore_errors=True)
    (dest / "docs" / "RFCs" / "public-interfaces.md").unlink(missing_ok=True)
    for path in (dest / "tests").rglob("test_*.py"):
        path.unlink()
    if arm == "b":
        shutil.copytree(BENCH / "overlay", dest, dirs_exist_ok=True)
        # the generator starts from the source .importlinter; the overlay's must be its output
        (dest / ".importlinter").write_text(
            subprocess.check_output(["git", "-C", str(REPO), "show", f"{SHA}:.importlinter"], text=True)
        )
    generated = subprocess.check_output(
        [python, str(BENCH / "tools" / "importlinter_for_arm.py"), arm, str(dest)], text=True
    )
    if arm == "b" and generated != (BENCH / "overlay" / ".importlinter").read_text():
        raise RuntimeError("overlay/.importlinter is stale: run UPDATE_OVERLAY=1 tools/check_arm.sh b")
    (dest / ".importlinter").write_text(generated)


if __name__ == "__main__":
    build_arm(sys.argv[1], Path(sys.argv[2]))

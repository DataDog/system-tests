"""Entry point of format.sh: install, or update, the runner virtualenv, then run `python -m utils.format` with it.

It is run as a script, before the virtualenv exists: it must only use the standard library, and must not
import anything from utils.
"""

import difflib
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
VENV = ROOT / "venv"


def bootstrap() -> None:
    """Install, or update, the runner virtualenv, and use it for all steps."""

    requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    installed_path = VENV / "requirements.txt"
    installed = installed_path.read_text(encoding="utf-8") if installed_path.exists() else None

    if not VENV.is_dir():
        print("Runner is not installed, installing it (ETA 60s)", flush=True)
    elif installed != requirements:
        print("Runner requirements changed, reinstalling it", flush=True)
        sys.stdout.writelines(
            difflib.unified_diff(
                requirements.splitlines(keepends=True),
                (installed or "").splitlines(keepends=True),
                "requirements.txt",
                "venv/requirements.txt",
            )
        )
        sys.stdout.flush()
    if not VENV.is_dir() or installed != requirements:
        process = subprocess.run(["./build.sh", "-i", "runner"], cwd=ROOT, check=False)
        if process.returncode != 0:
            sys.exit(process.returncode)

    os.environ["VIRTUAL_ENV"] = str(VENV)
    os.environ["PATH"] = f"{VENV / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}"
    os.environ.pop("PYTHONHOME", None)


def main() -> None:
    os.chdir(ROOT)
    if os.environ.get("IN_NIX_SHELL"):
        python = sys.executable  # the nix shell provides the tools, and their python
    else:
        bootstrap()
        python = str(VENV / "bin" / "python")
    os.execv(python, [python, "-m", "utils.format", *sys.argv[1:]])  # noqa: S606 (no shell, fixed executable)


if __name__ == "__main__":
    main()

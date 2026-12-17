"""CLI of format.sh, run with the runner virtualenv by utils/format/bootstrap.py."""

from __future__ import annotations

import argparse
import os
import sys
import time
from typing import TYPE_CHECKING, NoReturn

from utils.format.engine import ROOT, execute_step, format_progress, format_report, run_steps
from utils.format.steps import make_steps

if TYPE_CHECKING:
    from collections.abc import Sequence


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        """Exit 1 on a bad argument, like the former format.sh, rather than argparse's 2."""
        self.print_usage(sys.stderr)
        self.exit(1, f"{self.prog}: error: {message}\n")


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = _ArgumentParser(
        prog="./format.sh",
        description="Try to fix everything that can be fixed to make the system-tests CI happy.",
    )
    parser.add_argument(
        "-c", "--check", action="store_true", help="Only performs checks without modifying files. Used by the CI."
    )
    parser.add_argument(
        "--force-nodejs-lint",
        action="store_true",
        help="Runs the Node.js linters even if no linted Node.js file has changed.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    os.chdir(ROOT)

    fix = not args.check
    steps = make_steps(force_nodejs_lint=args.force_nodejs_lint)
    start = time.monotonic()
    print(f"Running {len(steps)} steps in {'fix' if fix else 'check'} mode...", flush=True)
    results = run_steps(
        steps,
        lambda step: execute_step(step, fix=fix),
        fix=fix,
        on_done=lambda result: print(format_progress(result), end="", flush=True),
    )
    print(format_report(results), end="")

    failures = [result.step.name for result in results if not result.success]
    duration = time.monotonic() - start
    if failures:
        print(
            f"\n{len(failures)} step(s) failed in {duration:.1f}s: {', '.join(failures)}. Please fix the errors above."
        )
        print("See https://github.com/DataDog/system-tests/blob/main/docs/edit/format.md 💥 💔 💥")
        return 1

    print(f"\nAll good in {duration:.1f}s, the system-tests CI will be happy! ✨ 🍰 ✨")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

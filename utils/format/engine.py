"""Lock and scheduler engine of format.sh: run steps in parallel, each one waiting only for conflicting steps.

A step declares the files it reads and writes as locks (a directory and a file glob). A step only waits for
the steps declared before it that hold a conflicting lock. Each step output is buffered, and printed as one
block once the step is done.

Steps are declared in utils/format/steps.py.
"""

from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from functools import cache
from pathlib import Path
import posixpath
import subprocess
import sys
import time
import traceback
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence


type Command = Sequence[str] | Callable[[StepContext], bool]

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Lock:
    """Files of `directory` (recursively) whose name matches `glob`.

    A shared lock only reads the files, an exclusive one writes them.
    """

    directory: str
    glob: str
    exclusive: bool = False

    @classmethod
    def parse(cls, spec: str, *, exclusive: bool) -> Lock:
        """Parse a `directory/glob` spec. A spec without directory, like `*.py`, covers the whole repository."""
        directory, _, glob = spec.rpartition("/")
        directory = posixpath.normpath(directory or ".")
        if any(char in directory for char in "*?["):
            raise ValueError(f"Lock {spec!r}: only the file name can be a glob, not the directory")
        return cls(directory, glob or "*", exclusive=exclusive)

    def conflicts_with(self, other: Lock) -> bool:
        return (
            (self.exclusive or other.exclusive)
            and _directories_overlap(self.directory, other.directory)
            and globs_intersect(self.glob, other.glob)
        )


def _directories_overlap(a: str, b: str) -> bool:
    """One directory contains the other: they share files."""

    def contains(parent: str, child: str) -> bool:
        return parent in (".", child) or child.startswith(parent + "/")

    return contains(a, b) or contains(b, a)


def _glob_tokens(glob: str) -> tuple[str, ...]:
    """Turn a fnmatch glob into tokens: "*" (any string), "?" (any char), or a literal char.

    A [...] set is seen as any char: it may only make two globs look like they intersect, which is safe.
    """
    tokens: list[str] = []
    i = 0
    while i < len(glob):
        char = glob[i]
        if char == "[" and (end := glob.find("]", i + 2)) != -1:
            tokens.append("?")
            i = end + 1
            continue
        if char != "*" or not tokens or tokens[-1] != "*":
            tokens.append(char)
        i += 1
    return tuple(tokens)


@cache
def globs_intersect(a: str, b: str) -> bool:
    """Some file name matches both globs."""
    x, y = _glob_tokens(a), _glob_tokens(b)

    @cache
    def match(i: int, j: int) -> bool:
        if i < len(x) and x[i] == "*":
            return match(i + 1, j) or (j < len(y) and match(i, j + 1))
        if j < len(y) and y[j] == "*":
            return match(i, j + 1) or (i < len(x) and match(i + 1, j))
        if i == len(x) or j == len(y):
            return i == len(x) and j == len(y)
        return (x[i] == y[j] or "?" in (x[i], y[j])) and match(i + 1, j + 1)

    return match(0, 0)


@dataclass(frozen=True)
class Step:
    """A verification, or fix, run by format.sh.

    reads/writes are `directory/glob` lock specs, like "manifests/*.yml", or "*.py" for the whole repository.
    In check mode, nothing is fixed: writes are then shared locks, like reads.

    The command is either `run`, used in both modes, or `check` and `fix`. A command is an argv list, or a
    function receiving a StepContext and returning True on success.
    """

    name: str
    reads: Sequence[str] = ()
    writes: Sequence[str] = ()
    run: Command | None = None
    check: Command | None = None
    fix: Command | None = None
    hint: str = ""  # printed when the step fails

    def __post_init__(self) -> None:
        modes = (self.check is not None, self.fix is not None)
        if modes != ((False, False) if self.run is not None else (True, True)):
            raise ValueError(f"Step {self.name!r}: set either run, or both check and fix")

    def command(self, *, fix: bool) -> Command:
        command = self.run or (self.fix if fix else self.check)
        assert command is not None
        return command

    def locks(self, *, fix: bool) -> list[Lock]:
        return [Lock.parse(spec, exclusive=False) for spec in self.reads] + [
            Lock.parse(spec, exclusive=fix) for spec in self.writes
        ]


def dependencies(steps: Sequence[Step], *, fix: bool) -> list[set[int]]:
    """For each step, the indexes of the steps declared before it that hold a conflicting lock.

    Waiting for those keeps the declaration order among conflicting steps, and only among them.
    """
    locks = [step.locks(fix=fix) for step in steps]
    return [
        {j for j in range(i) if any(a.conflicts_with(b) for a in locks[i] for b in locks[j])} for i in range(len(steps))
    ]


@dataclass
class StepResult:
    step: Step
    success: bool
    output: str
    duration: float


def run_steps(
    steps: Sequence[Step],
    execute: Callable[[Step], StepResult],
    *,
    fix: bool,
    on_done: Callable[[StepResult], None] = lambda _: None,
) -> list[StepResult]:
    """Run all steps in parallel, each one as soon as the conflicting steps declared before it are done.

    on_done is called from the calling thread, one step at a time.
    """
    deps = dependencies(steps, fix=fix)
    results: dict[int, StepResult] = {}
    pending = list(range(len(steps)))
    running: dict[Future[StepResult], int] = {}

    with ThreadPoolExecutor(max_workers=max(len(steps), 1)) as pool:
        while pending or running:
            for i in [i for i in pending if deps[i] <= results.keys()]:
                pending.remove(i)
                running[pool.submit(execute, steps[i])] = i
            finished, _ = wait(running, return_when=FIRST_COMPLETED)
            for future in finished:
                i = running.pop(future)
                results[i] = future.result()
                on_done(results[i])

    return [results[i] for i in range(len(steps))]


# --------------------------------------------------------------------------------------------------------------
# Step execution
# --------------------------------------------------------------------------------------------------------------


class StepContext:
    """What a function step gets: the mode, and helpers writing in the step's buffered output."""

    def __init__(self, *, fix: bool) -> None:
        self.fix = fix
        self.check = not fix
        self._output: list[str] = []

    @property
    def output(self) -> str:
        return "".join(self._output)

    def log(self, message: str) -> None:
        self._output.append(f"{message}\n")

    def capture(self, command: Sequence[str]) -> tuple[bool, str]:
        """Run a command, and return its success and its output, without logging it."""
        try:
            process = subprocess.run(
                command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=False
            )
        except OSError as e:
            return False, f"Can't run {command[0]}: {e}\n"
        return process.returncode == 0, process.stdout

    def run(self, command: Sequence[str]) -> bool:
        """Run a command, logging its output."""
        success, output = self.capture(command)
        self._output.append(output)
        return success


def execute_step(step: Step, *, fix: bool) -> StepResult:
    context = StepContext(fix=fix)
    command = step.command(fix=fix)
    start = time.monotonic()
    try:
        success = command(context) if callable(command) else context.run(command)
    except Exception:  # the failure is reported with all other ones
        context.log(traceback.format_exc())
        success = False
    return StepResult(step, success=success, output=context.output, duration=time.monotonic() - start)


def print_result(result: StepResult) -> None:
    status = "✅" if result.success else "❌"
    output = result.output if not result.output or result.output.endswith("\n") else f"{result.output}\n"
    hint = f"{result.step.hint} 💥 💔 💥\n" if not result.success and result.step.hint else ""
    sys.stdout.write(f"━━━ {status} {result.step.name} ({result.duration:.1f}s)\n{output}{hint}")
    sys.stdout.flush()

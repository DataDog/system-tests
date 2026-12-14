"""Lock and scheduler engine of format.sh: run steps in parallel, each one waiting only for conflicting steps.

A step declares the files it reads and writes as locks (a directory and a file glob). A step only waits for
the steps declared before it that hold a conflicting lock. Each step output is buffered: only the output of
failed steps, and of fixes that modified files, is printed, once all steps are done.

Steps are declared in utils/format/steps.py.
"""

from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from fnmatch import fnmatch
from functools import cache
import hashlib
from pathlib import Path
import posixpath
import subprocess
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

    The glob only applies to the file name: an exact name, like "CLAUDE.md", covers all files with this name,
    in any sub directory.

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

    def matches(self, path: str) -> bool:
        """The lock covers this repository relative file path."""
        directory, _, name = path.rpartition("/")
        return _contains(self.directory, directory or ".") and fnmatch(name, self.glob)


def _contains(parent: str, child: str) -> bool:
    return parent in (".", child) or child.startswith(parent + "/")


def _directories_overlap(a: str, b: str) -> bool:
    """One directory contains the other: they share files."""
    return _contains(a, b) or _contains(b, a)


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

    def runs_python(self) -> bool:
        """One of its commands is a python command, that reads the python files it imports."""
        commands = (self.run, self.check, self.fix)
        return any(isinstance(c, (list, tuple)) and c and Path(c[0]).name.startswith("python") for c in commands)

    def locks(self, *, fix: bool) -> list[Lock]:
        """Its locks. A python command reads all python files: it must not see a half formatted one."""
        reads = [*self.reads, *(["*.py"] if self.runs_python() else [])]
        return [Lock.parse(spec, exclusive=False) for spec in reads] + [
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
    modified: list[str] = field(default_factory=list)  # files the step changed, in fix mode

    @property
    def shown(self) -> bool:
        """The output is only shown for failures, and for fixes that changed files."""
        return not self.success or bool(self.modified)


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

    def __init__(self, *, fix: bool, root: Path = ROOT) -> None:
        self.fix = fix
        self.root = root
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
                command,
                cwd=self.root,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",  # a tool output that is not UTF-8 must not make the step fail
                check=False,
            )
        except OSError as e:
            return False, f"Can't run {command[0]}: {e}\n"
        return process.returncode == 0, process.stdout

    def run(self, command: Sequence[str]) -> bool:
        """Run a command, logging its output."""
        success, output = self.capture(command)
        self._output.append(output)
        return success


def _snapshot(locks: Sequence[Lock], root: Path) -> dict[str, str]:
    """Content hash of the files covered by the locks, among the files git sees (tracked, or untracked and not
    ignored).
    """
    process = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=root,
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    snapshot = {}
    for name in sorted(set(process.stdout.split("\0")) - {""}):
        path = root / name
        if any(lock.matches(name) for lock in locks) and path.is_file() and not path.is_symlink():
            snapshot[name] = hashlib.sha1(path.read_bytes(), usedforsecurity=False).hexdigest()
    return snapshot


def execute_step(step: Step, *, fix: bool, root: Path = ROOT) -> StepResult:
    """Run a step. In fix mode, files covered by its write locks are compared before and after it runs.

    That is correct even if other steps run at the same time: no other step writes those files meanwhile.
    """
    context = StepContext(fix=fix, root=root)
    command = step.command(fix=fix)
    writes = [lock for lock in step.locks(fix=fix) if lock.exclusive]
    before = _snapshot(writes, root) if writes else {}
    start = time.monotonic()
    try:
        success = command(context) if callable(command) else context.run(command)
    except Exception:  # the failure is reported with all other ones
        context.log(traceback.format_exc())
        success = False
    duration = time.monotonic() - start
    after = _snapshot(writes, root) if writes else {}
    modified = sorted(name for name in before.keys() | after.keys() if before.get(name) != after.get(name))
    return StepResult(step, success=success, output=context.output, duration=duration, modified=modified)


def format_progress(result: StepResult) -> str:
    """One line, printed as soon as the step is done."""
    status = "✅" if result.success else "❌"
    modified = f", {len(result.modified)} file(s) modified" if result.modified else ""
    return f"{status} {result.step.name} ({result.duration:.1f}s{modified})\n"


def format_report(results: Sequence[StepResult]) -> str:
    """Output of the shown steps, printed once all steps are done, in declaration order."""
    blocks = []
    for result in results:
        if not result.shown:
            continue
        status = "✅" if result.success else "❌"
        output = result.output if not result.output or result.output.endswith("\n") else f"{result.output}\n"
        modified = "".join(f"  {name}\n" for name in result.modified)
        modified = f"Modified files:\n{modified}" if modified else ""
        hint = f"{result.step.hint} 💥 💔 💥\n" if not result.success and result.step.hint else ""
        blocks.append(f"━━━ {status} {result.step.name}\n{output}{modified}{hint}")
    return "".join(f"\n{block}" for block in blocks)

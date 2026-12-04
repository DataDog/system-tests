"""Fix, or check with --check, everything the system-tests CI lints. Run it through ./format.sh.

Every verification/fix is a Step. A step declares the files it reads and writes as locks (a directory and
a file glob), and all steps run in parallel: a step only waits for the steps declared before it that hold a
conflicting lock. Each step output is buffered, and printed as one block once the step is done.

To add a step, append it to STEPS (see docs/edit/format.md).

This script must only use the standard library: it bootstraps the runner virtualenv the tools run from. It
also keeps a syntax compatible with older python3 versions, which may be the only python3 of a fresh machine.
"""

from __future__ import annotations

import argparse
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
import difflib
from fnmatch import fnmatch
from functools import cache
import hashlib
import os
from pathlib import Path
import platform
import posixpath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import traceback
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    Command = Sequence[str] | Callable[["StepContext"], bool]


ROOT = Path(__file__).resolve().parents[2]
VENV = ROOT / "venv"

# Keep it a literal value on a single line: utils/scripts/update_mirror_images.py reads it, to keep it mirrored
NODEJS_LINT_IMAGE = "node:18-alpine"

YAMLFMT_VERSION = "0.21.0"
YAMLFMT_SHA256 = {
    "Darwin_arm64": "4b417ecb94339d57e4c122ecc948c1a00fe328b5853266de9806e652a92858fa",
    "Darwin_x86_64": "060e943bcb8583c456810eb1ff4721b4f46c4a0c1a4432449d5dc3bbfe29a22b",
    "Linux_arm64": "5b2689c963b177271330c5ce8ca7396751107e5a826be46f03d2cb9b6f0c7784",
    "Linux_i386": "c559e93f2a0d12c063b6c989d612318146cc92ea47f44eba8b265f814e008dcd",
    "Linux_x86_64": "1f300d9257b232bb3b541d7fb1b0e6b3c121bcbab381c86cd38cb8722be8a566",
    "Windows_arm64": "c1e64d1c72ca8986bc5b8c8edd4ec89f0627804e7e08f8de9f4b484cb5cad897",
    "Windows_i386": "3bc1faface507713109a608cf8812d3f46d2d722dda5ab1f9fe99a203985b952",
    "Windows_x86_64": "07f80ce5d741eb4b0a9380ac78a19c7cb5bd44e2a9a47a5a04839e3ba54dd463",
}


# --------------------------------------------------------------------------------------------------------------
# Locks and scheduler
# --------------------------------------------------------------------------------------------------------------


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


# --------------------------------------------------------------------------------------------------------------
# Function steps
# --------------------------------------------------------------------------------------------------------------

TRAILING_WHITESPACE_GLOBS = (
    *("*.md", "*.yml", "*.yaml", "*.sh", "*.cs", "*.Dockerfile"),
    *("*.java", "*.sql", "*.ts", "*.js", "*.php"),
)
TRAILING_WHITESPACE_EXCLUDE = re.compile(r"utils/build/virtual_machine|/node_modules/")
TRAILING_WHITESPACE = re.compile(rb" +$", re.MULTILINE)


def trailing_whitespace(context: StepContext) -> bool:
    success, output = context.capture(["git", "ls-files", "-z"])
    if not success:
        context.log(output)
        return False

    files = [
        ROOT / name
        for name in output.split("\0")
        if any(fnmatch(posixpath.basename(name), glob) for glob in TRAILING_WHITESPACE_GLOBS)
        and not TRAILING_WHITESPACE_EXCLUDE.search(name)
    ]
    found = []
    for path in files:
        if not path.is_file() or path.is_symlink():
            continue
        content = path.read_bytes()
        if TRAILING_WHITESPACE.search(content):
            found.append(path.relative_to(ROOT).as_posix())
            if context.fix:
                context.log(f"Fixing {found[-1]}")
                path.write_bytes(TRAILING_WHITESPACE.sub(b"", content))

    if found and context.check:
        context.log("Some trailing white spaces have been found, please fix them:")
        for name in found:
            context.log(name)
        return False
    return True


def _yamlfmt_platform() -> str:
    system = platform.system()
    os_name = "Windows" if system.startswith(("CYGWIN", "MINGW", "MSYS", "Windows")) else system
    machine = platform.machine().lower()
    arch = {"aarch64": "arm64", "amd64": "x86_64", "i686": "i386"}.get(machine, machine)
    return f"{os_name}_{arch}"


def _yamlfmt_install(context: StepContext, binary: Path) -> bool:
    """Download the pinned yamlfmt into the virtualenv, and verify its checksum."""
    target = _yamlfmt_platform()
    if target not in YAMLFMT_SHA256:
        context.log(f"No known yamlfmt checksum for {target}")
        return False
    context.log("yamlfmt is not installed, installing it (ETA 5s)")
    url = (
        f"https://github.com/google/yamlfmt/releases/download/v{YAMLFMT_VERSION}/"
        f"yamlfmt_{YAMLFMT_VERSION}_{target}.tar.gz"
    )

    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "yamlfmt.tar.gz"
        retry = ["--retry", "3", "--retry-delay", "5", "--retry-connrefused"]
        # --retry-all-errors needs curl 7.71, a developer machine may have an older one
        if context.capture(["curl", "--retry-all-errors", "--version"])[0]:
            retry.append("--retry-all-errors")
        if not context.run(["curl", *retry, "-fsSLo", str(archive), url]):
            return False

        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        if digest != YAMLFMT_SHA256[target]:
            context.log(f"yamlfmt checksum mismatch for {url}: got {digest}, expected {YAMLFMT_SHA256[target]}")
            return False

        with tarfile.open(archive) as tar:
            member = tar.getmember(binary.name)
            source = tar.extractfile(member)
            assert source is not None
            with source, binary.open("wb") as destination:
                shutil.copyfileobj(source, destination)
    binary.chmod(0o755)
    return True


def yamlfmt(context: StepContext) -> bool:
    if os.environ.get("IN_NIX_SHELL"):
        # yamlfmt is provided (and version-pinned) by the nix flake, use it as-is
        binary = Path(shutil.which("yamlfmt") or "yamlfmt")
    else:
        binary = VENV / "bin" / ("yamlfmt.exe" if _yamlfmt_platform().startswith("Windows") else "yamlfmt")
        if binary.exists():
            _, output = context.capture([str(binary), "-version"])
            installed = re.search(r"\d+\.\d+\.\d+", output)
            if not installed or installed.group() != YAMLFMT_VERSION:
                context.log(f"{binary} is version {installed and installed.group()}, expected {YAMLFMT_VERSION}")
                binary.unlink()
        if not binary.exists() and not _yamlfmt_install(context, binary):
            return False

    return context.run([str(binary), "manifests/"] if context.fix else [str(binary), "-lint", "manifests/"])


def _changed_since_main(context: StepContext, paths: Sequence[str]) -> list[str] | None:
    """Files among paths changed since the merge base with origin/main: committed, staged, unstaged and
    untracked. None if they can't be computed (not a git checkout, shallow clone, no origin/main).
    """
    is_shallow = context.capture(["git", "rev-parse", "--is-shallow-repository"])
    merge_base = context.capture(["git", "merge-base", "origin/main", "HEAD"])
    if is_shallow != (True, "false\n") or not merge_base[0]:
        return None
    diff = context.capture(["git", "diff", "--name-only", "--no-renames", merge_base[1].strip(), "--", *paths])
    untracked = context.capture(["git", "ls-files", "--others", "--exclude-standard", "--", *paths])
    if not diff[0] or not untracked[0]:
        return None
    return (diff[1] + untracked[1]).split()


def nodejs_lint(weblog: str, *, force: bool) -> Callable[[StepContext], bool]:
    directory = f"utils/build/docker/nodejs/{weblog}"

    def lint(context: StepContext) -> bool:
        # The linter only needs to run if a linted file, or this script, has changed
        paths = ["format.sh", "utils/scripts/format.py", f"{directory}/"]
        changed = None if force else _changed_since_main(context, paths)
        if changed is None and not force:
            context.log("Can't list the changes since origin/main (e.g. not a git checkout, shallow clone, or no")
            context.log("origin/main): running the linter anyway")
        elif changed == []:
            context.log(f"Skipping: nothing changed in {' '.join(paths)} since origin/main.")
            context.log("Use --force-nodejs-lint to run it anyway.")
            return True

        # with USE_IMAGE_MIRROR, pulled from the mirror, like the scenarios do
        resolve = "import sys; from utils._context._image_mirror import mirror_image; print(mirror_image(sys.argv[1]))"
        success, image = context.capture(["python", "-c", resolve, NODEJS_LINT_IMAGE])
        if not success:
            context.log(image)
            context.log("Can't resolve the Node.js linters image.")
            return False

        script = f"npm install --silent && npm run --silent {'fix' if context.fix else 'check'}_lint"
        docker = ["docker", "run", "--rm", "-w", "/app", "-v", f"{ROOT / directory}:/app", "-e", "NODE_NO_WARNINGS=1"]
        return context.run([*docker, image.strip(), "sh", "-c", script])

    return lint


# --------------------------------------------------------------------------------------------------------------
# Steps
# --------------------------------------------------------------------------------------------------------------

PYTHON = "*.py"  # Running python reads the scripts it imports: it must not see a half formatted file

MANIFESTS = "manifests/*.yml"
REDACTION_CASSETTES = "utils/build/docker/vcr/cassettes/aiguard/*.json"


def make_steps(*, force_nodejs_lint: bool) -> list[Step]:
    """All steps. Among the conflicting ones, the declaration order is the execution order."""
    return [
        Step("mypy", reads=[PYTHON, "*.pyi", "pyproject.toml"], run=["mypy", "--config", "pyproject.toml"]),
        Step("Import policy", reads=[PYTHON, ".importlinter"], run=["lint-imports"]),
        Step(
            "Shared agent instructions",
            reads=[PYTHON, "AGENTS.md"],
            writes=["CLAUDE.md"],
            check=["python", "utils/scripts/check_agent_instructions.py", "--check"],
            fix=["python", "utils/scripts/check_agent_instructions.py", "--fix"],
        ),
        Step(
            "ruff format",
            writes=[PYTHON, "*.pyi"],
            check=["ruff", "format", "--check", "--diff"],
            fix=["ruff", "format"],
        ),
        Step("ruff check", writes=[PYTHON, "*.pyi"], check=["ruff", "check"], fix=["ruff", "check", "--fix"]),
        Step("Trailing whitespaces", writes=TRAILING_WHITESPACE_GLOBS, run=trailing_whitespace),
        Step("yamlfmt", writes=[MANIFESTS, "manifests/*.yaml"], run=yamlfmt),
        Step(
            "yamllint",
            reads=[MANIFESTS, "utils/ci/gitlab/*.yml", ".gitlab-ci.yml", ".yamllint"],
            run=["yamllint", "-s", "manifests/", "utils/ci/gitlab/", ".gitlab-ci.yml"],
            hint="yamllint checks failed.",
        ),
        Step(
            "Manifests",
            reads=[PYTHON],
            writes=[MANIFESTS],
            check=["python", "utils/manifest/validate.py"],
            fix=["python", "utils/manifest/format.py"],
            hint="Manifest parser failed.",
        ),
        # The redaction scenarios and their VCR cassettes are generated together, and the cassettes are
        # addressed by a hash of the request body: editing one side by hand silently stops the mock backend
        # from ever matching the requests the tests send. The generator is deterministic, so it can report
        # drift on its own; --check compares against the files it owns without writing any of them.
        Step(
            "AI Guard redaction fixtures",
            reads=[PYTHON],
            writes=[REDACTION_CASSETTES, "tests/ai_guard/redaction_scenarios.json"],
            check=["python", "utils/scripts/gen_redaction_cassettes.py", "--check"],
            fix=["python", "utils/scripts/gen_redaction_cassettes.py"],
            hint="Regenerate them with python utils/scripts/gen_redaction_cassettes.py",
        ),
        Step(
            "AI Guard extra_tags fixtures",
            reads=[PYTHON, "tests/ai_guard/redaction_scenarios.json"],
            writes=[REDACTION_CASSETTES, "tests/ai_guard/extra_tags_scenarios.json"],
            check=["python", "utils/scripts/gen_extra_tags_cassettes.py", "--check"],
            fix=["python", "utils/scripts/gen_extra_tags_cassettes.py"],
            hint="Regenerate them with python utils/scripts/gen_extra_tags_cassettes.py",
        ),
        # Same as above: the hand-crafted MCP cassettes are addressed by a hash of the request body.
        Step(
            "AI Guard MCP cassettes",
            reads=[PYTHON],
            writes=["tests/integration_frameworks/utils/vcr-cassettes/*.json"],
            check=["python", "utils/scripts/gen_aiguard_mcp_cassettes.py", "--check"],
            fix=["python", "utils/scripts/gen_aiguard_mcp_cassettes.py"],
            hint="Regenerate them with python utils/scripts/gen_aiguard_mcp_cassettes.py",
        ),
        Step("shellcheck", reads=["*.sh", ".shellcheck", ".shellcheckrc"], run=["./utils/scripts/shellcheck.sh"]),
        *[
            # npm install also writes node_modules, in check mode too, but no other step reads it
            Step(
                f"Node.js lint ({weblog})",
                writes=[
                    *(f"utils/build/docker/nodejs/{weblog}/{glob}" for glob in ("*.js", "*.cjs", "*.mjs", "*.ts")),
                    f"utils/build/docker/nodejs/{weblog}/package-lock.json",
                ],
                run=nodejs_lint(weblog, force=force_nodejs_lint),
            )
            for weblog in ("express", "fastify")
        ],
    ]


# --------------------------------------------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------------------------------------------


def bootstrap() -> None:
    """Install, or update, the runner virtualenv, and use it for all steps."""
    if os.environ.get("IN_NIX_SHELL"):
        return  # the nix shell provides the tools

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


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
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
    bootstrap()

    fix = not args.check
    steps = make_steps(force_nodejs_lint=args.force_nodejs_lint)
    start = time.monotonic()
    print(f"Running {len(steps)} steps in {'fix' if fix else 'check'} mode...", flush=True)
    results = run_steps(steps, lambda step: execute_step(step, fix=fix), fix=fix, on_done=print_result)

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

"""The steps run by format.sh. To add one, append it to make_steps (see docs/edit/format.md)."""

from __future__ import annotations

from fnmatch import fnmatch
import hashlib
import os
from pathlib import Path
import platform
import posixpath
import re
import shutil
import tarfile
import tempfile
from typing import TYPE_CHECKING

from utils.format.engine import Step, StepContext

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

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
        context.root / name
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
            found.append(path.relative_to(context.root).as_posix())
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
        binary = (
            context.root / "venv" / "bin" / ("yamlfmt.exe" if _yamlfmt_platform().startswith("Windows") else "yamlfmt")
        )
        if binary.exists():
            _, output = context.capture([str(binary), "-version"])
            installed = re.search(r"\d+\.\d+\.\d+", output)
            if not installed or installed.group() != YAMLFMT_VERSION:
                context.log(f"{binary} is version {installed and installed.group()}, expected {YAMLFMT_VERSION}")
                binary.unlink()
        if not binary.exists() and not _yamlfmt_install(context, binary):
            return False

    # -quiet: on a difference, -lint lists the file names only, rather than whole files side by side
    return context.run([str(binary), "manifests/"] if context.fix else [str(binary), "-lint", "-quiet", "manifests/"])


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


# Folders of the Node.js weblogs linted with the shared eslint setup of NODEJS_LINT_DIR, relative to the repository
# root. To lint another one, add it here. express4 has no source file of its own: its image runs the express code.
NODEJS_LINTED_WEBLOGS = (
    "utils/build/docker/nodejs/express",
    "utils/build/docker/nodejs/express5",
    "utils/build/docker/nodejs/fastify",
    "utils/build/docker/nodejs_otel/express4-otel",
)
NODEJS_LINT_DIR = "utils/format/nodejs"


def _mirrored_image(context: StepContext, image: str) -> str | None:
    """With USE_IMAGE_MIRROR, the image is pulled from the mirror, like the scenarios do."""
    resolve = "import sys; from utils._context._image_mirror import mirror_image; print(mirror_image(sys.argv[1]))"
    success, output = context.capture(["python", "-c", resolve, image])
    if not success:
        context.log(output)
        context.log(f"Can't resolve the {image} image.")
        return None
    return output.strip()


def nodejs_lint_command(root: Path, image: str, *, fix: bool) -> list[str]:
    """The docker command linting the weblogs, mounted in /src at their path in the repository, with the shared
    setup, mounted in /lint.

    The eslint packages are installed in the container, in /deps, from a cache volume: on macOS, installing them
    in a bind mount is much slower. In check mode, `npm ci` fails if package-lock.json is not in sync with
    package.json, and nothing is mounted writable: the CI can't modify any file. In fix mode, `npm install`
    updates package-lock.json after a package.json change, and it is copied back.
    """
    install = "npm install" if fix else "npm ci"
    eslint = [
        # --no-eslintrc: only the shared config applies, and the weblogs' own node_modules, if any, are ignored
        *("/deps/node_modules/.bin/eslint", "--no-eslintrc", "-c", "/deps/.eslintrc.json"),
        *("--resolve-plugins-relative-to", "/deps", "--ignore-pattern", "'**/node_modules/**'"),
        *(["--fix"] if fix else []),
        *NODEJS_LINTED_WEBLOGS,
    ]
    script = [
        # the config extends shared configs: it must be next to the packages
        "mkdir /deps && cp /lint/package.json /lint/package-lock.json /lint/.eslintrc.json /deps",
        f"cd /deps && {install} --loglevel=error --no-audit --no-fund --prefer-offline",
        *(["cp /deps/package-lock.json /lint/package-lock.json"] if fix else []),
        f"cd /src && {' '.join(eslint)}",
    ]
    mode = "rw" if fix else "ro"
    mounts = [
        f"{root / NODEJS_LINT_DIR}:/lint:{mode}",
        *(f"{root / weblog}:/src/{weblog}:{mode}" for weblog in NODEJS_LINTED_WEBLOGS),
        "system-tests-format-npm-cache:/root/.npm",
    ]
    docker = ["docker", "run", "--rm", "-e", "NODE_NO_WARNINGS=1", *(arg for m in mounts for arg in ("-v", m))]
    return [*docker, image, "sh", "-c", " && ".join(script)]


def nodejs_lint(*, force: bool) -> Callable[[StepContext], bool]:
    def lint(context: StepContext) -> bool:
        # The linter only needs to run if a linted file, its setup, or this script, has changed
        paths = ["format.sh", "utils/format/", *(f"{weblog}/" for weblog in NODEJS_LINTED_WEBLOGS)]
        changed = None if force else _changed_since_main(context, paths)
        if changed is None and not force:
            context.log("Can't list the changes since origin/main (e.g. not a git checkout, shallow clone, or no")
            context.log("origin/main): running the linter anyway")
        elif changed == []:
            context.log(f"Skipping: nothing changed in {' '.join(paths)} since origin/main.")
            context.log("Use --force-nodejs-lint to run it anyway.")
            return True

        image = _mirrored_image(context, NODEJS_LINT_IMAGE)
        if image is None:
            return False

        return context.run(nodejs_lint_command(context.root, image, fix=context.fix))

    return lint


PYTHON = "*.py"  # Steps running a python command read it automatically, others must declare it

MANIFESTS = "manifests/*.yml"
REDACTION_CASSETTES = "utils/build/docker/vcr/cassettes/aiguard/*.json"


def make_steps(*, force_nodejs_lint: bool) -> list[Step]:
    """All steps. Among the conflicting ones, the declaration order is the execution order."""
    return [
        Step("mypy", reads=[PYTHON, "*.pyi", "pyproject.toml"], run=["mypy", "--config", "pyproject.toml"]),
        Step("Import policy", reads=[PYTHON, ".importlinter"], run=["lint-imports"]),
        Step(
            "Shared agent instructions",
            reads=["AGENTS.md"],
            writes=["CLAUDE.md"],
            check=["python", "utils/scripts/check_agent_instructions.py", "--check"],
            fix=["python", "utils/scripts/check_agent_instructions.py", "--fix"],
        ),
        Step(
            "End-to-end workflow",
            reads=[".github/workflows/run-end-to-end.template"],
            writes=[".github/workflows/run-end-to-end.yml"],
            check=["python", "utils/scripts/ci_orchestrators/generate_end_to_end_workflow.py", "--check"],
            fix=["python", "utils/scripts/ci_orchestrators/generate_end_to_end_workflow.py"],
            hint="Run ./format.sh to regenerate it.",
        ),
        Step(
            "ruff format",
            writes=[PYTHON, "*.pyi"],
            check=["ruff", "format", "--check", "--diff"],
            fix=["ruff", "format"],
        ),
        Step("ruff check", writes=[PYTHON, "*.pyi"], check=["ruff", "check"], fix=["ruff", "check", "--fix"]),
        Step("Trailing whitespaces", writes=TRAILING_WHITESPACE_GLOBS, run=trailing_whitespace),
        Step("yamlfmt", writes=[MANIFESTS, "manifests/*.yaml"], run=yamlfmt, hint="Run ./format.sh to fix them."),
        Step(
            "yamllint",
            reads=[MANIFESTS, "manifests/*.yaml", "utils/ci/gitlab/*.yml", ".gitlab-ci.yml", ".yamllint"],
            run=["yamllint", "-s", "manifests/", "utils/ci/gitlab/", ".gitlab-ci.yml"],
            hint="yamllint checks failed.",
        ),
        Step(
            "Manifests",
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
            writes=[REDACTION_CASSETTES, "tests/ai_guard/redaction_scenarios.json"],
            check=["python", "utils/scripts/gen_redaction_cassettes.py", "--check"],
            fix=["python", "utils/scripts/gen_redaction_cassettes.py"],
            hint="Regenerate them with python utils/scripts/gen_redaction_cassettes.py",
        ),
        Step(
            "AI Guard extra_tags fixtures",
            reads=["tests/ai_guard/redaction_scenarios.json"],
            writes=[REDACTION_CASSETTES, "tests/ai_guard/extra_tags_scenarios.json"],
            check=["python", "utils/scripts/gen_extra_tags_cassettes.py", "--check"],
            fix=["python", "utils/scripts/gen_extra_tags_cassettes.py"],
            hint="Regenerate them with python utils/scripts/gen_extra_tags_cassettes.py",
        ),
        # Same as above: the hand-crafted MCP cassettes are addressed by a hash of the request body.
        Step(
            "AI Guard MCP cassettes",
            writes=["tests/integration_frameworks/utils/vcr-cassettes/*.json"],
            check=["python", "utils/scripts/gen_aiguard_mcp_cassettes.py", "--check"],
            fix=["python", "utils/scripts/gen_aiguard_mcp_cassettes.py"],
            hint=(
                "Regenerate them with python utils/scripts/gen_aiguard_mcp_cassettes.py,"
                " and record again the recorded tests it reports"
            ),
        ),
        # The SDK MCP scenarios and their cassettes are generated together. The recorded ones are checked
        # against their scenario, and never written.
        Step(
            "AI Guard SDK MCP fixtures",
            writes=[REDACTION_CASSETTES, "tests/ai_guard/mcp_scenarios.json"],
            check=["python", "utils/scripts/gen_aiguard_mcp_sdk_cassettes.py", "--check"],
            fix=["python", "utils/scripts/gen_aiguard_mcp_sdk_cassettes.py"],
            hint=(
                "Regenerate them with python utils/scripts/gen_aiguard_mcp_sdk_cassettes.py,"
                " and record again the recorded scenarios it reports"
            ),
        ),
        Step("shellcheck", reads=["*.sh", ".shellcheck", ".shellcheckrc"], run=["./utils/scripts/shellcheck.sh"]),
        Step(
            "Node.js lint",
            reads=[PYTHON],  # resolves the mirrored image with utils
            # eslint only lints *.js files. In fix mode, npm install may update the lock file
            writes=[
                *(f"{weblog}/*.js" for weblog in NODEJS_LINTED_WEBLOGS),
                f"{NODEJS_LINT_DIR}/package-lock.json",
            ],
            run=nodejs_lint(force=force_nodejs_lint),
            hint=f"After a change in {NODEJS_LINT_DIR}/package.json, run ./format.sh to update its lock file.",
        ),
    ]

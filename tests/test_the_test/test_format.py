# ruff: noqa: SLF001

from __future__ import annotations

from pathlib import Path
import subprocess
import threading
import time

from utils import pytest, scenarios
from utils.format.engine import (
    Lock,
    Step,
    StepContext,
    StepResult,
    dependencies,
    execute_step,
    format_progress,
    format_report,
    globs_intersect,
    run_steps,
)
from utils.format import __main__ as cli, bootstrap, steps as format_steps
from utils.format.steps import make_steps


def _step(name: str, reads: list[str] | None = None, writes: list[str] | None = None) -> Step:
    return Step(name, reads=reads or [], writes=writes or [], run=["true"])


@scenarios.test_the_test
class Test_FormatLocks:
    def test_parse(self):
        assert Lock.parse("*.py", exclusive=False) == Lock(".", "*.py", exclusive=False)
        assert Lock.parse("manifests/*.yml", exclusive=True) == Lock("manifests", "*.yml", exclusive=True)
        assert Lock.parse("./utils//build/", exclusive=False) == Lock("utils/build", "*", exclusive=False)

    def test_parse_rejects_glob_directories(self):
        with pytest.raises(ValueError, match="only the file name can be a glob"):
            Lock.parse("utils/*/build/*.py", exclusive=False)

    @pytest.mark.parametrize(
        ("a", "b", "expected"),
        [
            ("*.py", "*.py", True),
            ("*.py", "*.yml", False),
            ("*.yml", "*.yaml", False),
            ("*", "CLAUDE.md", True),
            ("*.md", "CLAUDE.md", True),
            ("*.md", "AGENTS.txt", False),
            ("a*b", "*c*", True),  # acb
            ("a*", "b*", False),
            ("?.py", "ab.py", False),
            ("?.py", "a.p?", True),
            ("[ab].py", "c.py", True),  # sets are conservatively seen as any char
            ("*.Dockerfile", "Dockerfile", False),
            ("**.js", "*.js", True),
        ],
    )
    def test_globs_intersect(self, a: str, b: str, *, expected: bool):
        assert globs_intersect(a, b) is expected
        assert globs_intersect(b, a) is expected

    @pytest.mark.parametrize(
        ("a", "b", "expected"),
        [
            ("*.py", "*.py", True),  # whole repo, same files
            ("*.py", "utils/*.py", True),  # one directory contains the other
            ("utils/*.py", "*.py", True),
            ("manifests/*.yml", "*.yml", True),
            ("manifests/*.yml", "utils/ci/*.yml", False),  # sibling directories
            ("utils/build/*", "utils/builder/*", False),  # a prefix is not a parent directory
            ("manifests/*.yml", "*.py", False),  # globs never match the same file
            ("AGENTS.md", "*.md", True),
        ],
    )
    def test_conflict_needs_overlapping_files(self, a: str, b: str, *, expected: bool):
        assert Lock.parse(a, exclusive=True).conflicts_with(Lock.parse(b, exclusive=True)) is expected
        assert Lock.parse(a, exclusive=True).conflicts_with(Lock.parse(b, exclusive=False)) is expected
        assert Lock.parse(b, exclusive=False).conflicts_with(Lock.parse(a, exclusive=True)) is expected

    @pytest.mark.parametrize(
        ("spec", "path", "expected"),
        [
            ("*.py", "conftest.py", True),
            ("*.py", "utils/format/engine.py", True),
            ("utils/*.py", "conftest.py", False),
            ("utils/*.py", "utils/format/engine.py", True),
            ("utils/build/*", "utils/builder/x.py", False),
            ("manifests/*.yml", "manifests/python.yaml", False),
        ],
    )
    def test_matches(self, spec: str, path: str, *, expected: bool):
        assert Lock.parse(spec, exclusive=True).matches(path) is expected

    def test_shared_locks_do_not_conflict(self):
        assert not Lock.parse("*.py", exclusive=False).conflicts_with(Lock.parse("*.py", exclusive=False))


@scenarios.test_the_test
class Test_FormatDependencies:
    def test_writes_are_exclusive_in_fix_mode_only(self):
        steps = [_step("ruff format", writes=["*.py"]), _step("ruff check", writes=["*.py"])]

        assert dependencies(steps, fix=True) == [set(), {0}]
        assert dependencies(steps, fix=False) == [set(), set()]

    def test_readers_wait_for_previous_writers_only(self):
        steps = [
            _step("mypy", reads=["*.py"]),
            _step("lint-imports", reads=["*.py"]),
            _step("ruff format", writes=["*.py"]),
            _step("yamlfmt", writes=["manifests/*.yml"]),
            _step("validate", reads=["*.py", "manifests/*.yml"]),
            _step("shellcheck", reads=["*.sh"]),
        ]

        assert dependencies(steps, fix=True) == [set(), set(), {0, 1}, set(), {2, 3}, set()]

    def test_only_earlier_steps_are_waited_for(self):
        """The declaration order is the execution order of conflicting steps."""
        steps = [_step("a", writes=["*.yml"]), _step("b", reads=["manifests/*.yml"]), _step("c", writes=["*"])]

        assert dependencies(steps, fix=True) == [set(), {0}, {0, 1}]

    def test_real_steps(self):
        steps = make_steps(force_nodejs_lint=False)
        names = [step.name for step in steps]
        deps = dependencies(steps, fix=True)

        def waits_for(name: str) -> set[str]:
            return {names[i] for i in deps[names.index(name)]}

        assert dependencies(steps, fix=False) == [set()] * len(steps)
        assert "ruff format" in waits_for("ruff check")
        assert {"ruff check", "yamlfmt", "yamllint"} <= waits_for("Manifests")
        assert "AI Guard redaction fixtures" in waits_for("AI Guard extra_tags fixtures")
        assert waits_for("mypy") == set()
        # writes *.js like trailing whitespaces, and reads *.py to resolve its image
        assert waits_for("Node.js lint") == {"Trailing whitespaces", "ruff format", "ruff check"}


@scenarios.test_the_test
class Test_FormatRunSteps:
    def test_waits_only_on_conflicting_steps(self):
        """While a writer runs, its conflicting followers wait, and other steps run."""
        writer_may_finish = threading.Event()
        events: list[str] = []

        def execute(step: Step) -> StepResult:
            events.append(f"start {step.name}")
            if step.name == "writer":
                # only finishes once the independent step has run, proving they run concurrently
                assert writer_may_finish.wait(timeout=10)
            if step.name == "independent":
                writer_may_finish.set()
            events.append(f"end {step.name}")
            return StepResult(step, success=True, output="", duration=0)

        steps = [
            _step("writer", writes=["*.py"]),
            _step("reader", reads=["utils/*.py"]),
            _step("independent", writes=["manifests/*.yml"]),
        ]
        run_steps(steps, execute, fix=True)

        assert events.index("end writer") < events.index("start reader")
        assert events.index("start independent") < events.index("end writer")

    def test_check_mode_runs_everything_in_parallel(self):
        barrier = threading.Barrier(3, timeout=10)

        def execute(step: Step) -> StepResult:
            barrier.wait()  # breaks if the 3 steps don't run at the same time
            return StepResult(step, success=True, output="", duration=0)

        steps = [_step(name, writes=["*.py"]) for name in ("a", "b", "c")]
        assert all(result.success for result in run_steps(steps, execute, fix=False))

    def test_failures_do_not_stop_other_steps(self):
        done: list[str] = []

        def execute(step: Step) -> StepResult:
            time.sleep(0.01)
            done.append(step.name)
            return StepResult(step, success=step.name != "a", output="", duration=0)

        steps = [_step("a", writes=["*.py"]), _step("b", writes=["*.py"]), _step("c")]
        results = run_steps(steps, execute, fix=True, on_done=lambda result: done.append(f"done {result.step.name}"))

        assert [result.success for result in results] == [False, True, True]  # in declaration order
        assert done.index("done a") < done.index("b")

    def test_execute_step(self):
        def function(context: StepContext) -> bool:
            context.log("fix" if context.fix else "check")
            return context.run(["sh", "-c", "echo out; echo err >&2"])

        result = execute_step(Step("function", run=function), fix=True)
        assert result.success
        assert result.output == "fix\nout\nerr\n"

        result = execute_step(Step("commands", check=["false"], fix=["true"]), fix=False)
        assert not result.success

        result = execute_step(Step("missing", run=["this-command-does-not-exist"]), fix=False)
        assert not result.success
        assert "Can't run this-command-does-not-exist" in result.output

    def test_execute_step_reports_exceptions(self):
        def function(_: StepContext) -> bool:
            raise RuntimeError("boom")

        result = execute_step(Step("function", run=function), fix=True)
        assert not result.success
        assert "RuntimeError: boom" in result.output

    def test_step_needs_one_command_per_mode(self):
        for kwargs in ({}, {"check": ["true"]}, {"run": ["true"], "fix": ["true"]}):
            with pytest.raises(ValueError, match="set either run, or both check and fix"):
                Step("invalid", **kwargs)  # type: ignore[arg-type]


def _result(name: str, *, success: bool, output: str = "", modified: list[str] | None = None) -> StepResult:
    return StepResult(_step(name), success=success, output=output, duration=0.25, modified=modified or [])


@scenarios.test_the_test
class Test_FormatOutput:
    def test_progress_line(self):
        assert format_progress(_result("mypy", success=True, output="Success")) == "✅ mypy (0.2s)\n"
        assert format_progress(_result("ruff", success=False)) == "❌ ruff (0.2s)\n"
        assert format_progress(_result("fix", success=True, modified=["a", "b"])) == (
            "✅ fix (0.2s, 2 file(s) modified)\n"
        )

    def test_report_shows_failures_and_fixes_only(self):
        """Passing steps print nothing, except fixes that modified files."""
        results = [
            _result("passing check", success=True, output="All checks passed!"),
            _result("failing", success=False, output="error: boom"),
            _result("passing fix without change", success=True, output="0 files reformatted"),
            _result("passing fix", success=True, output="1 file reformatted", modified=["a.py"]),
        ]

        assert format_report(results) == (
            "\n━━━ ❌ failing\nerror: boom\n\n━━━ ✅ passing fix\n1 file reformatted\nModified files:\n  a.py\n"
        )

    def test_report_is_empty_when_nothing_to_show(self):
        assert format_report([_result("a", success=True, output="noise")]) == ""

    def test_report_prints_hints_of_failures(self):
        step = Step("gen", run=["true"], hint="Regenerate them")
        result = StepResult(step, success=False, output="drift", duration=0)

        assert format_report([result]) == "\n━━━ ❌ gen\ndrift\nRegenerate them 💥 💔 💥\n"

    def test_execute_step_lists_modified_files(self, tmp_path: Path):
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
        (tmp_path / "manifests").mkdir()
        (tmp_path / "manifests" / "a.yml").write_text("a\n")
        (tmp_path / "manifests" / "b.yml").write_text("b\n")
        (tmp_path / "other.yml").write_text("other\n")

        def fixer(_: StepContext) -> bool:
            (tmp_path / "manifests" / "a.yml").write_text("fixed\n")
            (tmp_path / "manifests" / "b.yml").write_text("b\n")  # rewritten, but unchanged
            (tmp_path / "manifests" / "new.yml").write_text("new\n")
            (tmp_path / "other.yml").write_text("not covered by the lock\n")
            return True

        step = Step("fixer", writes=["manifests/*.yml"], run=fixer)

        assert execute_step(step, fix=True, root=tmp_path).modified == ["manifests/a.yml", "manifests/new.yml"]
        # in check mode, the step is not expected to write anything
        assert execute_step(step, fix=False, root=tmp_path).modified == []


@scenarios.test_the_test
class Test_FormatPythonLock:
    def test_python_commands_read_python_files(self):
        """A forgotten reads=["*.py"] can't make a python command race with ruff format."""
        python = Lock(".", "*.py", exclusive=False)

        assert python in Step("a", run=["python", "script.py"]).locks(fix=True)
        assert python in Step("b", check=["python3.12", "x.py"], fix=["true"]).locks(fix=True)
        assert python in Step("c", run=["/venv/bin/python", "-m", "x"]).locks(fix=True)
        assert python not in Step("d", run=["yamllint", "."]).locks(fix=True)
        assert python not in Step("e", run=lambda _: True).locks(fix=True)

        steps = [Step("ruff format", writes=["*.py"], run=["ruff"]), Step("gen", run=["python", "gen.py"])]
        assert dependencies(steps, fix=True) == [set(), {0}]

    def test_capture_replaces_non_utf8_output(self):
        step = Step("binary output", run=["sh", "-c", "printf 'ok \\377\\n'"])
        result = execute_step(step, fix=False)

        assert result.success
        assert result.output == "ok \ufffd\n"


@pytest.fixture
def git_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hermetic git: no user config, a fixed identity."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for kind in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{kind}_NAME", "test")
        monkeypatch.setenv(f"GIT_{kind}_EMAIL", "test@example.com")


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def _write(root: Path, name: str, content: str = "content\n") -> None:
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(content)


def _origin_and_clone(tmp_path: Path, *, depth: int | None = None) -> Path:
    """An origin repository with two commits on main, and a clone of it."""
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    for i in range(2):
        _write(origin, "utils/build/docker/nodejs/express/app.js", f"v{i}\n")
        _write(origin, "other.txt", f"v{i}\n")
        _git(origin, "add", ".")
        _git(origin, "commit", "-q", "-m", f"commit {i}")
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", *(["--depth", str(depth)] if depth else []), f"file://{origin}", str(clone))
    return clone


@pytest.mark.usefixtures("git_env")
@scenarios.test_the_test
class Test_FormatChangedSinceMain:
    def test_lists_committed_staged_unstaged_and_untracked_changes(self, tmp_path: Path):
        clone = _origin_and_clone(tmp_path)
        _write(clone, "utils/format/committed.py")
        _git(clone, "add", ".")
        _git(clone, "commit", "-q", "-m", "change")
        _write(clone, "utils/format/staged.py")
        _git(clone, "add", "utils/format/staged.py")
        _write(clone, "utils/build/docker/nodejs/express/app.js", "unstaged\n")
        _write(clone, "utils/format/untracked.py")
        _write(clone, "other.txt", "outside of the paths\n")

        changed = format_steps._changed_since_main(StepContext(fix=False, root=clone), ["utils/"])

        assert sorted(changed or []) == [
            "utils/build/docker/nodejs/express/app.js",
            "utils/format/committed.py",
            "utils/format/staged.py",
            "utils/format/untracked.py",
        ]

    def test_nothing_changed(self, tmp_path: Path):
        clone = _origin_and_clone(tmp_path)

        assert format_steps._changed_since_main(StepContext(fix=False, root=clone), ["utils/"]) == []

    def test_shallow_clone(self, tmp_path: Path):
        clone = _origin_and_clone(tmp_path, depth=1)

        assert format_steps._changed_since_main(StepContext(fix=False, root=clone), ["utils/"]) is None

    def test_no_origin_main(self, tmp_path: Path):
        _git(tmp_path, "init", "-q", "-b", "main")
        _write(tmp_path, "a.txt")
        _git(tmp_path, "add", ".")
        _git(tmp_path, "commit", "-q", "-m", "commit")

        assert format_steps._changed_since_main(StepContext(fix=False, root=tmp_path), ["."]) is None

    def test_not_a_git_checkout(self, tmp_path: Path):
        assert format_steps._changed_since_main(StepContext(fix=False, root=tmp_path), ["."]) is None


@pytest.mark.usefixtures("git_env")
@scenarios.test_the_test
class Test_FormatNodejsSkip:
    """The linter itself runs in Docker: these tests stop at the image resolution, to tell whether the step
    was skipped.
    """

    @pytest.fixture(autouse=True)
    def resolved(self, monkeypatch: pytest.MonkeyPatch) -> list[str]:
        resolved: list[str] = []

        def mirrored_image(_: StepContext, image: str) -> None:
            resolved.append(image)

        monkeypatch.setattr(format_steps, "_mirrored_image", mirrored_image)
        return resolved

    def test_skipped_when_nothing_changed(self, tmp_path: Path, resolved: list[str]):
        context = StepContext(fix=False, root=_origin_and_clone(tmp_path))

        assert format_steps.nodejs_lint(force=False)(context)
        assert "Skipping: nothing changed" in context.output
        assert resolved == []

    def test_runs_when_a_linted_weblog_changed(self, tmp_path: Path, resolved: list[str]):
        clone = _origin_and_clone(tmp_path)
        _write(clone, "utils/build/docker/nodejs/express/app.js", "changed\n")
        context = StepContext(fix=False, root=clone)

        assert not format_steps.nodejs_lint(force=False)(context)
        assert "Skipping" not in context.output
        assert resolved == [format_steps.NODEJS_LINT_IMAGE]

    def test_runs_when_the_shared_setup_changed(self, tmp_path: Path, resolved: list[str]):
        clone = _origin_and_clone(tmp_path)
        _write(clone, "utils/format/nodejs/.eslintrc.json", "{}\n")
        context = StepContext(fix=False, root=clone)

        assert not format_steps.nodejs_lint(force=False)(context)
        assert resolved == [format_steps.NODEJS_LINT_IMAGE]

    def test_runs_when_changes_cant_be_listed(self, tmp_path: Path, resolved: list[str]):
        context = StepContext(fix=False, root=_origin_and_clone(tmp_path, depth=1))

        assert not format_steps.nodejs_lint(force=False)(context)
        assert "running the linter anyway" in context.output
        assert resolved == [format_steps.NODEJS_LINT_IMAGE]

    def test_forced(self, tmp_path: Path, resolved: list[str]):
        context = StepContext(fix=False, root=_origin_and_clone(tmp_path))

        assert not format_steps.nodejs_lint(force=True)(context)
        assert "Skipping" not in context.output
        assert "running the linter anyway" not in context.output
        assert resolved == [format_steps.NODEJS_LINT_IMAGE]


@pytest.mark.usefixtures("git_env")
@scenarios.test_the_test
class Test_FormatTrailingWhitespace:
    @staticmethod
    def _repo(root: Path) -> None:
        _git(root, "init", "-q")
        _write(root, "doc.md", "trailing  \nclean\ntab\t\n")
        _write(root, "clean.yml", "a: 1\n")
        _write(root, "script.py", "not checked  \n")
        _write(root, "app/node_modules/lib.js", "excluded  \n")
        _write(root, "utils/build/virtual_machine/vm.yml", "excluded  \n")
        _write(root, "untracked.md", "not tracked  \n")
        _git(root, "add", "-f", "doc.md", "clean.yml", "script.py", "app", "utils")

    def test_check(self, tmp_path: Path):
        self._repo(tmp_path)
        context = StepContext(fix=False, root=tmp_path)

        assert not format_steps.trailing_whitespace(context)
        assert context.output.splitlines()[1:] == ["doc.md"]
        assert (tmp_path / "doc.md").read_text() == "trailing  \nclean\ntab\t\n"

    def test_fix(self, tmp_path: Path):
        self._repo(tmp_path)
        context = StepContext(fix=True, root=tmp_path)

        assert format_steps.trailing_whitespace(context)
        assert context.output == "Fixing doc.md\n"
        assert (tmp_path / "doc.md").read_text() == "trailing\nclean\ntab\t\n"  # only spaces are removed
        assert (tmp_path / "script.py").read_text() == "not checked  \n"
        assert (tmp_path / "app/node_modules/lib.js").read_text() == "excluded  \n"

    def test_clean(self, tmp_path: Path):
        _git(tmp_path, "init", "-q")
        _write(tmp_path, "clean.md")
        _git(tmp_path, "add", ".")

        assert format_steps.trailing_whitespace(StepContext(fix=False, root=tmp_path))


def _fake_yamlfmt(path: Path, version: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\necho "yamlfmt {version} (abc)"; echo "$@" > {path}.args\n')
    path.chmod(0o755)


@scenarios.test_the_test
class Test_FormatYamlfmt:
    @pytest.fixture(autouse=True)
    def _not_in_nix(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("IN_NIX_SHELL", raising=False)
        monkeypatch.setattr(format_steps, "_yamlfmt_platform", lambda: "Linux_x86_64")

    def test_pinned_version_is_used(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        binary = tmp_path / "venv/bin/yamlfmt"
        _fake_yamlfmt(binary, format_steps.YAMLFMT_VERSION)
        monkeypatch.setattr(format_steps, "_yamlfmt_install", lambda *_: pytest.fail("must not reinstall"))

        assert format_steps.yamlfmt(StepContext(fix=False, root=tmp_path))
        # -quiet: only the names of the files to format, not the whole files side by side
        assert binary.with_suffix(".args").read_text().split() == ["-lint", "-quiet", "manifests/"]

    def test_other_version_is_reinstalled(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        binary = tmp_path / "venv/bin/yamlfmt"
        _fake_yamlfmt(binary, "0.1.0")
        installed: list[Path] = []

        def install(_: StepContext, path: Path) -> bool:
            assert not path.exists(), "the old binary must be removed first"
            installed.append(path)
            _fake_yamlfmt(path, format_steps.YAMLFMT_VERSION)
            return True

        monkeypatch.setattr(format_steps, "_yamlfmt_install", install)
        context = StepContext(fix=True, root=tmp_path)

        assert format_steps.yamlfmt(context)
        assert installed == [binary]
        assert f"is version 0.1.0, expected {format_steps.YAMLFMT_VERSION}" in context.output
        assert binary.with_suffix(".args").read_text().split() == ["manifests/"]

    def test_missing_binary_is_installed(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        installed: list[Path] = []

        def install(_: StepContext, path: Path) -> bool:
            installed.append(path)
            return False

        monkeypatch.setattr(format_steps, "_yamlfmt_install", install)

        assert not format_steps.yamlfmt(StepContext(fix=False, root=tmp_path))
        assert installed == [tmp_path / "venv/bin/yamlfmt"]

    def test_unknown_platform_is_not_installed(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(format_steps, "_yamlfmt_platform", lambda: "Plan9_mips")
        context = StepContext(fix=False, root=tmp_path)

        assert not format_steps._yamlfmt_install(context, tmp_path / "yamlfmt")
        assert "No known yamlfmt checksum for Plan9_mips" in context.output


@scenarios.test_the_test
class Test_FormatBootstrap:
    @pytest.fixture
    def builds(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
        """Runs bootstrap in tmp_path, recording the build commands instead of running them."""
        (tmp_path / "requirements.txt").write_text("pytest==1\n")
        monkeypatch.setattr(bootstrap, "ROOT", tmp_path)
        monkeypatch.setattr(bootstrap, "VENV", tmp_path / "venv")
        monkeypatch.setenv("PATH", "/usr/bin")
        monkeypatch.setenv("VIRTUAL_ENV", "")
        monkeypatch.delenv("PYTHONHOME", raising=False)
        calls: list[list[str]] = []

        def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
            calls.append(command)
            return subprocess.CompletedProcess(command, 0)

        monkeypatch.setattr(bootstrap.subprocess, "run", run)
        return calls

    def test_installs_a_missing_venv(self, builds: list[list[str]], tmp_path: Path):
        bootstrap.bootstrap()

        assert builds == [["./build.sh", "-i", "runner"]]
        assert bootstrap.os.environ["VIRTUAL_ENV"] == str(tmp_path / "venv")
        assert bootstrap.os.environ["PATH"] == f"{tmp_path / 'venv/bin'}:/usr/bin"

    def test_up_to_date_venv(self, builds: list[list[str]], tmp_path: Path):
        (tmp_path / "venv").mkdir()
        (tmp_path / "venv/requirements.txt").write_text("pytest==1\n")
        bootstrap.bootstrap()

        assert builds == []

    def test_reinstalls_on_requirements_change(
        self, builds: list[list[str]], tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ):
        (tmp_path / "venv").mkdir()
        (tmp_path / "venv/requirements.txt").write_text("pytest==0\n")
        bootstrap.bootstrap()

        assert builds == [["./build.sh", "-i", "runner"]]
        assert "-pytest==1\n+pytest==0\n" in capsys.readouterr().out

    def test_build_failure_exits(self, builds: list[list[str]], monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(bootstrap.subprocess, "run", lambda command, **_: subprocess.CompletedProcess(command, 3))

        with pytest.raises(SystemExit) as exc_info:
            bootstrap.bootstrap()
        assert exc_info.value.code == 3
        assert builds == []


@scenarios.test_the_test
class Test_FormatMain:
    @pytest.mark.parametrize(("command", "expected"), [(["true"], 0), (["false"], 1)])
    def test_exit_code(self, command: list[str], expected: int, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(cli, "make_steps", lambda **_: [Step("a", run=["true"]), Step("b", run=command)])

        assert cli.main(["--check"]) == expected

    def test_bad_argument_exits_1(self, capsys: pytest.CaptureFixture[str]):
        with pytest.raises(SystemExit) as exc_info:
            cli.main(["--bogus"])
        assert exc_info.value.code == 1
        assert "unrecognized arguments: --bogus" in capsys.readouterr().err


@scenarios.test_the_test
class Test_FormatNodejsCommand:
    def test_linted_weblogs_have_source_files(self):
        """A folder without any file to lint, e.g. a typo, or a weblog without its own code, makes eslint fail."""
        root = Path(__file__).parents[2]
        for weblog in format_steps.NODEJS_LINTED_WEBLOGS:
            assert any((root / weblog).glob("*.js")), weblog

    def test_check_mode_cant_modify_files(self, tmp_path: Path):
        command = format_steps.nodejs_lint_command(tmp_path, "node", fix=False)
        script = command[-1]

        assert "npm ci " in script
        assert "npm install" not in script
        assert "--fix" not in script
        assert "cp /deps/package-lock.json" not in script
        mounts = [command[i + 1] for i, arg in enumerate(command) if arg == "-v"]
        assert all(mount.endswith(":ro") for mount in mounts if mount.startswith(str(tmp_path)))
        assert f"{tmp_path}/utils/format/nodejs:/lint:ro" in mounts
        for weblog in format_steps.NODEJS_LINTED_WEBLOGS:
            assert f"{tmp_path}/{weblog}:/src/{weblog}:ro" in mounts

    def test_fix_mode_updates_the_lock_file(self, tmp_path: Path):
        command = format_steps.nodejs_lint_command(tmp_path, "node", fix=True)
        script = command[-1]

        assert "npm install " in script
        assert "--fix" in script
        assert "cp /deps/package-lock.json /lint/package-lock.json" in script
        assert f"{tmp_path}/utils/format/nodejs:/lint:rw" in command

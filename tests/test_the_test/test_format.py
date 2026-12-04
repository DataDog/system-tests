from __future__ import annotations

import subprocess
import threading
import time
from typing import TYPE_CHECKING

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
from utils.format.steps import make_steps

if TYPE_CHECKING:
    from pathlib import Path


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
        assert waits_for("Node.js lint (express)") == {"Trailing whitespaces"}
        assert waits_for("Node.js lint (fastify)") == {"Trailing whitespaces"}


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

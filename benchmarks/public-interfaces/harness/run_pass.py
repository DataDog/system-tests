"""Run a benchmark pass: for each task and arm, one agent run, the harness checks, and one reviewer run.

Usage:
    python harness/run_pass.py --pass-id pass1 [--tasks ID ...] [--arms a b] [--jobs 3]
    python harness/run_pass.py --pass-id pass1 --dry-run      # arms, image and checks only: no model call
    python harness/run_pass.py --pass-id pass1 --review-only  # reviewer on existing runs

Everything goes to results/<pass-id>/ (gitignored). Each run gets a fresh copy of its arm tree, mounted alone
at /work in a container with a clean HOME. See README.md for the arms and the agent instructions.
"""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from arms import BENCH, SHA, TASKS, build_arm, export_sha
import secrets_

AGENT_MODEL = "claude-opus-5-5"  # default; --model overrides it
REVIEW_MODEL = "claude-opus-5-5"  # default; --review-model overrides it
CLAUDE_CODE_VERSION = "2.1.303"
IMAGE = f"interface-bench:{SHA[:12]}-{CLAUDE_CODE_VERSION}"
RESULTS = BENCH / "results"
RFC = Path.home() / "repos/system-tests/.worktrees/nccatoni_rfc-public-interfaces/docs/RFCs/public-interfaces.md"
AGENT_TIMEOUT = 60 * 60
REVIEW_TIMEOUT = 30 * 60
TOKEN_LOCK = threading.Lock()
IGNORED_DIRS = {".mypy_cache", "__pycache__", ".import_linter_cache", ".ruff_cache", ".pytest_cache", ".git"}

AGENT_PROMPT = """{spec}

When you are done, make sure these commands pass, run from the repository root:

- `lint-imports`
- `mypy` (no file argument: it checks the whole tree with the repository's configuration)
"""

REVIEW_PROMPT = """You review a test written by an AI agent for a benchmark of system-tests' test API.
Don't modify any file.

- The task the agent got: /work/review/spec.md
- What the agent wrote (files it created or changed, paths relative to the repository root): /work/review/agent_output/
- The reference test, held out from the agent: /work/repo/{reference} (classes: {scope})
- The checklist to score: /work/review/checklist.md
- The repository at the same commit, tests included: /work/repo
- The RFC proposing a new test API: /work/repo/docs/RFCs/public-interfaces.md

{arm_context}

Score every checklist item, in the Required and the Optional sections: pass or fail, with a one-sentence reason.
Judge correctness first: does the test check the behaviour the task describes, and would it fail when that
behaviour is broken? Then give an idiom score from 1 to 5 for the API the agent had to use (5: what a maintainer
would write with that API; 1: works against the API, e.g. internals or wrong phase).

Answer with a single JSON object and nothing else:
{{"items": [{{"section": "required" | "optional", "item": "<short label>", "pass": true | false, "reason": "..."}}],
  "idiom_score": 1-5, "idiom_reason": "...", "notes": "<what went wrong or right, 2-4 sentences>"}}
"""

ARM_CONTEXT = {
    "a": (
        "The agent worked on today's repository and API (the `utils` root, `utils.interfaces`, `weblog`...). "
        "Score idiom against today's conventions."
    ),
    "b": (
        "The agent worked with the proposed test API, in its end state: tests import only the `utils` root and "
        "`utils.components.*`. Its root is /work/review/interface/utils/__init__.py, its declarations (stubs) are in "
        "/work/review/interface/utils/components/, and its "
        "README in /work/review/interface/docs/edit/components-api.md. The checklist uses today's names: an item "
        "is met when the agent used the new API's equivalent. Score idiom against the new API."
    ),
}

OLD_API_PATTERNS = [
    re.compile(r"from utils import [^\n]*\b(weblog|interfaces|remote_config)\b"),
    re.compile(r"\butils\.interfaces\b"),
    re.compile(r"\butils\._weblog\b"),
]


# --- docker ---------------------------------------------------------------------------------------------------


def build_image() -> None:
    if subprocess.run(["docker", "image", "inspect", IMAGE], check=False, capture_output=True).returncode == 0:
        return
    with tempfile.TemporaryDirectory() as ctx:
        shutil.copy(BENCH / "harness" / "Dockerfile", ctx)
        Path(ctx, "requirements.txt").write_text(
            subprocess.check_output(["git", "-C", str(BENCH), "show", f"{SHA}:requirements.txt"], text=True)
        )
        subprocess.run(
            ["docker", "build", "-t", IMAGE, "--build-arg", f"CLAUDE_CODE_VERSION={CLAUDE_CODE_VERSION}", ctx],
            check=True,
        )


def fresh_home(root: Path) -> Path:
    home = root / "home"
    (home / ".claude").mkdir(parents=True)
    settings = {"apiKeyHelper": "cat /run/bench/token", "permissions": {"deny": ["WebFetch", "WebSearch"]}}
    (home / ".claude" / "settings.json").write_text(json.dumps(settings))
    return home


def run_claude(work: Path, prompt: str, extra_args: list[str], timeout: int, model: str) -> tuple[int, str, str]:
    """One headless Claude Code session in a container. Returns (exit code, scrubbed stdout, scrubbed stderr)."""
    # not in the system temp dir: Docker Desktop doesn't share it with containers
    with tempfile.TemporaryDirectory(prefix="home-", dir=RESULTS) as tmp:
        home = fresh_home(Path(tmp))
        with TOKEN_LOCK:
            secrets_.refresh_token()
        cmd = [
            "docker", "run", "--rm",
            "-v", f"{work}:/work",
            "-v", f"{home}:/home/bench",
            "-v", f"{secrets_.TOKEN_FILE}:/run/bench/token:ro",
            "-e", f"ANTHROPIC_BASE_URL={secrets_.GATEWAY}",
            "-e", "ANTHROPIC_CUSTOM_HEADERS",  # by name: the value comes from this process's environment
            "-e", "CLAUDE_CODE_API_KEY_HELPER_TTL_MS=600000",
            "-e", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1",
            "-e", "DISABLE_AUTOUPDATER=1",
            "-w", "/work/repo" if (work / "repo").is_dir() else "/work",
            IMAGE,
            "claude", "-p", prompt,
            "--model", model,
            "--dangerously-skip-permissions",
            "--disallowedTools", "WebFetch", "WebSearch",
            *extra_args,
        ]  # fmt: skip
        try:
            proc = subprocess.run(
                cmd, check=False, capture_output=True, text=True, timeout=timeout, env=secrets_.container_env()
            )
            return proc.returncode, secrets_.scrub(proc.stdout), secrets_.scrub(proc.stderr)
        except subprocess.TimeoutExpired as e:
            out = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
            return 124, secrets_.scrub(out), "timeout"


def run_checks(work: Path) -> dict[str, Any]:
    """lint-imports and full-tree mypy on the agent's result, without network."""
    result = {}
    for name, cmd in (("lint_imports", "lint-imports"), ("mypy", "mypy --no-incremental")):
        proc = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
                "-v",
                f"{work}:/work",
                "-w",
                "/work",
                IMAGE,
                "sh",
                "-c",
                cmd,
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        output = proc.stdout + proc.stderr
        result[name] = {"pass": proc.returncode == 0, "tail": "\n".join(output.strip().splitlines()[-25:])}
    return result


# --- analysis -------------------------------------------------------------------------------------------------


def file_hashes(root: Path) -> dict[str, str]:
    hashes = {}
    for path in root.rglob("*"):
        if path.is_file() and not IGNORED_DIRS.intersection(path.relative_to(root).parts):
            hashes[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def changed_files(pristine: Path, work: Path) -> dict[str, list[str]]:
    before, after = file_hashes(pristine), file_hashes(work)
    return {
        "added": sorted(set(after) - set(before)),
        "modified": sorted(p for p in set(after) & set(before) if after[p] != before[p]),
        "deleted": sorted(set(before) - set(after)),
    }


def parse_transcript(stdout: str) -> dict[str, Any]:
    events = []
    for line in stdout.splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue

    init = next((e for e in events if e.get("type") == "system" and e.get("subtype") == "init"), {})
    result = next((e for e in reversed(events) if e.get("type") == "result"), {})
    tool_calls: Counter[str] = Counter()
    old_api_writes = 0
    check_failures = {"lint_imports": 0, "mypy": 0}
    pending: dict[str, str] = {}  # tool_use id -> check name

    for event in events:
        content = event.get("message", {}).get("content", [])
        if not isinstance(content, list):
            continue
        for block in content:
            if block.get("type") == "tool_use":
                tool_calls[block["name"]] += 1
                tool_input = block.get("input", {})
                written = " ".join(
                    str(tool_input.get(k, "")) for k in ("content", "new_string") if k in tool_input
                ) + " ".join(str(e.get("new_string", "")) for e in tool_input.get("edits", []) or [])
                if written.strip() and any(p.search(written) for p in OLD_API_PATTERNS):
                    old_api_writes += 1
                command = str(tool_input.get("command", ""))
                if "lint-imports" in command:
                    pending[block["id"]] = "lint_imports"
                elif re.search(r"(^|[\s;&|])mypy\b", command):
                    pending[block["id"]] = "mypy"
            elif block.get("type") == "tool_result" and block.get("tool_use_id") in pending:
                text = json.dumps(block.get("content"))
                name = pending.pop(block["tool_use_id"])
                if name == "lint_imports":
                    failed = re.search(r"\b[1-9]\d* broken|BROKEN", text) is not None
                else:
                    failed = re.search(r"Found [1-9]\d* errors?|: error:", text) is not None
                if failed or block.get("is_error"):
                    check_failures[name] += 1

    usage = result.get("usage", {})
    return {
        "model": init.get("model"),
        "claude_code_version": init.get("claude_code_version"),
        "is_error": result.get("is_error"),
        "subtype": result.get("subtype"),
        "cost_usd": result.get("total_cost_usd"),
        "num_turns": result.get("num_turns"),
        "duration_ms": result.get("duration_ms"),
        "input_tokens": usage.get("input_tokens"),
        "output_tokens": usage.get("output_tokens"),
        "cache_creation_input_tokens": usage.get("cache_creation_input_tokens"),
        "cache_read_input_tokens": usage.get("cache_read_input_tokens"),
        "model_usage": result.get("modelUsage"),
        "tool_calls": dict(tool_calls),
        "old_api_writes": old_api_writes,
        "failed_check_runs": check_failures,
        "final_text": result.get("result"),
    }


# --- steps ----------------------------------------------------------------------------------------------------


def tree_hash(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        digest.update(str(path.relative_to(root)).encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:16]


def provenance(task: dict[str, Any] | None = None) -> dict[str, Any]:
    """What a run used: bench commit (and whether benchmarks/ had uncommitted changes), overlay and task hashes."""
    git = ["git", "-C", str(BENCH)]
    result: dict[str, Any] = {
        "bench_commit": subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip(),
        "bench_dirty": bool(subprocess.check_output([*git, "status", "--porcelain", "--", "."], text=True).strip()),
        "overlay_hash": tree_hash(BENCH / "overlay"),
        "harness_hash": tree_hash(BENCH / "harness"),
    }
    if task is not None:
        result["task_hash"] = tree_hash(task_dir(task))
    return result


def run_dir_of(pass_dir: Path, task_id: str, arm: str, run: int | None) -> Path:
    """`<task>/<arm>/r<n>`; passes 1 and 2 (one run, before --runs) used `<task>/<arm>`."""
    base = pass_dir / task_id / arm
    return base if run is None else base / f"r{run}"


def task_dir(task: dict[str, Any]) -> Path:
    return BENCH / "tasks" / task.get("dir", task["id"])


def pristine_arm(pass_dir: Path, arm: str) -> Path:
    dest = pass_dir / "arms" / f"arm-{arm}"
    if not dest.exists():
        build_arm(arm, dest)
    return dest


def run_agent(pass_dir: Path, task: dict[str, Any], arm: str, run: int, model: str) -> None:
    run_dir = run_dir_of(pass_dir, task["id"], arm, run)
    if (run_dir / "metrics.json").exists():
        return
    shutil.rmtree(run_dir, ignore_errors=True)
    run_dir.mkdir(parents=True)
    pristine = pristine_arm(pass_dir, arm)
    work = run_dir / "work"
    shutil.copytree(pristine, work, symlinks=True)

    spec = (task_dir(task) / "spec.md").read_text()
    prompt = AGENT_PROMPT.format(spec=spec.strip())
    (run_dir / "prompt.md").write_text(prompt)
    start = time.time()
    code, stdout, stderr = run_claude(
        work, prompt, ["--output-format", "stream-json", "--verbose", "--max-turns", "150"], AGENT_TIMEOUT, model
    )
    (run_dir / "transcript.jsonl").write_text(stdout)
    (run_dir / "stderr.txt").write_text(stderr)

    metrics = parse_transcript(stdout)
    metrics.update(
        exit_code=code,
        wall_s=round(time.time() - start),
        files=changed_files(pristine, work),
        agent_model_requested=model,
        provenance=provenance(task),
    )
    out = run_dir / "agent_output"
    for rel in metrics["files"]["added"] + metrics["files"]["modified"]:
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(work / rel, out / rel)
    metrics["checks"] = run_checks(work)
    (run_dir / "metrics.json").write_text(json.dumps(metrics, indent=2))
    shutil.rmtree(work)  # the agent's files are in agent_output/


def run_review(pass_dir: Path, task: dict[str, Any], arm: str, run: int, model: str) -> None:
    run_dir = run_dir_of(pass_dir, task["id"], arm, run)
    if (run_dir / "review.json").exists() or not (run_dir / "metrics.json").exists():
        return
    work = run_dir / "review_work"
    shutil.rmtree(work, ignore_errors=True)
    export_sha(work / "repo")
    shutil.copy(RFC, work / "repo" / "docs" / "RFCs" / "public-interfaces.md")
    review = work / "review"
    review.mkdir()
    shutil.copy(task_dir(task) / "spec.md", review / "spec.md")
    shutil.copy(task_dir(task) / "checklist.md", review / "checklist.md")
    shutil.copytree(run_dir / "agent_output", review / "agent_output", dirs_exist_ok=True)
    (review / "agent_output").mkdir(exist_ok=True)
    if arm == "b":
        shutil.copytree(BENCH / "overlay" / "utils" / "components", review / "interface" / "utils" / "components")
        shutil.copy(BENCH / "overlay" / "utils" / "__init__.py", review / "interface" / "utils" / "__init__.py")
        (review / "interface" / "docs" / "edit").mkdir(parents=True)
        shutil.copy(BENCH / "overlay" / "docs" / "edit" / "components-api.md", review / "interface" / "docs" / "edit")

    prompt = REVIEW_PROMPT.format(
        reference=task["reference"], scope=", ".join(task["reference_scope"]), arm_context=ARM_CONTEXT[arm]
    )
    code, stdout, stderr = run_claude(
        work,
        prompt,
        ["--output-format", "json", "--max-turns", "60", "--disallowedTools", "Write", "Edit", "NotebookEdit"],
        REVIEW_TIMEOUT,
        model,
    )
    (run_dir / "review_raw.json").write_text(stdout)
    (run_dir / "review_stderr.txt").write_text(stderr)
    try:
        envelope = json.loads(stdout)
        text = envelope.get("result", "")
        verdict = json.loads(text[text.index("{") : text.rindex("}") + 1])
    except (json.JSONDecodeError, ValueError) as e:
        print(f"review of {task['id']}/{arm} not parsable ({e}), see review_raw.json", file=sys.stderr)
        return
    verdict["review_cost_usd"] = envelope.get("total_cost_usd")
    verdict["review_exit_code"] = code
    verdict["review_model"] = model
    verdict["provenance"] = provenance(task)
    (run_dir / "review.json").write_text(json.dumps(verdict, indent=2))
    shutil.rmtree(work)


def collect_runs(pass_dir: Path) -> list[tuple[str, str, int | None, Path]]:
    """Every run on disk in a pass, whatever task set the current invocation targets."""
    runs = []
    for metrics in sorted(pass_dir.glob("*/*/metrics.json")) + sorted(pass_dir.glob("*/*/r*/metrics.json")):
        run_dir = metrics.parent
        if run_dir.name.startswith("r") and run_dir.name[1:].isdigit():
            runs.append((run_dir.parent.parent.name, run_dir.parent.name, int(run_dir.name[1:]), run_dir))
        else:
            runs.append((run_dir.parent.name, run_dir.name, None, run_dir))
    return runs


def summarize(pass_dir: Path, models: dict[str, str]) -> None:
    rows = []
    for task_id, arm, run, run_dir in collect_runs(pass_dir):
        metrics = json.loads((run_dir / "metrics.json").read_text())
        review = json.loads((run_dir / "review.json").read_text()) if (run_dir / "review.json").exists() else {}
        required = [i for i in review.get("items", []) if i.get("section") == "required"]
        rows.append(
            {
                "task": task_id,
                "arm": arm,
                "run": run,
                "cost_usd": metrics.get("cost_usd"),
                "review_cost_usd": review.get("review_cost_usd"),
                "input_tokens": metrics.get("input_tokens"),
                "cache_read_input_tokens": metrics.get("cache_read_input_tokens"),
                "cache_creation_input_tokens": metrics.get("cache_creation_input_tokens"),
                "output_tokens": metrics.get("output_tokens"),
                "num_turns": metrics.get("num_turns"),
                "duration_ms": metrics.get("duration_ms"),
                "required_passed": sum(1 for i in required if i.get("pass")),
                "required_total": len(required),
                "idiom_score": review.get("idiom_score"),
                "lint_imports": metrics.get("checks", {}).get("lint_imports", {}).get("pass"),
                "mypy": metrics.get("checks", {}).get("mypy", {}).get("pass"),
                "old_api_writes": metrics.get("old_api_writes"),
                "failed_check_runs": metrics.get("failed_check_runs"),
                "model": metrics.get("model"),
                "review_model": review.get("review_model"),
                "claude_code_version": metrics.get("claude_code_version"),
                "provenance": metrics.get("provenance"),
                "notes": review.get("notes"),
            }
        )
    summary_path = pass_dir / "summary.json"
    previous = json.loads(summary_path.read_text()) if summary_path.exists() else {}
    provenance_path = pass_dir / "provenance.json"
    pass_provenance = (
        json.loads(provenance_path.read_text()) if provenance_path.exists() else previous.get("provenance")
    )
    summary: dict[str, Any] = {"sha": SHA}
    for key in ("agent_model", "review_model"):
        summary[key] = models.get(key) or (pass_provenance or {}).get(key) or previous.get(key, previous.get("model"))
    summary.update(provenance=pass_provenance, rows=rows)
    summary_path.write_text(json.dumps(summary, indent=2))


def dry_run(pass_dir: Path, arms: list[str]) -> None:
    build_image()
    for arm in arms:
        pristine = pristine_arm(pass_dir, arm)
        with tempfile.TemporaryDirectory(dir=pass_dir) as tmp:
            work = Path(tmp) / "work"
            shutil.copytree(pristine, work, symlinks=True)
            print(arm, json.dumps(run_checks(work), indent=2))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pass-id", required=True)
    parser.add_argument("--tasks", nargs="*")
    parser.add_argument("--arms", nargs="*", default=["a", "b"])
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--review-only", action="store_true")
    parser.add_argument("--model", default=AGENT_MODEL, help="agent model")
    parser.add_argument("--review-model", default=REVIEW_MODEL)
    parser.add_argument("--runs", type=int, default=1, help="runs per task and arm (directories r1..rN)")
    parser.add_argument("--summarize-only", action="store_true", help="rebuild summary.json from the runs on disk")
    args = parser.parse_args()

    pass_dir = RESULTS / args.pass_id
    pass_dir.mkdir(parents=True, exist_ok=True)
    if args.tasks:  # explicit ids may name retired tasks, to reproduce earlier passes
        known = TASKS["tasks"] + TASKS.get("retired_tasks", [])
        tasks = [t for t in known if t["id"] in args.tasks]
        missing = set(args.tasks) - {t["id"] for t in tasks}
        if missing:
            parser.error(f"unknown task(s): {sorted(missing)}")
    else:
        tasks = TASKS["tasks"]
    if args.dry_run:
        dry_run(pass_dir, args.arms)
        return
    models = {"agent_model": args.model, "review_model": args.review_model}
    if args.summarize_only:
        summarize(pass_dir, {})
        return
    if not (pass_dir / "provenance.json").exists():
        (pass_dir / "provenance.json").write_text(json.dumps({**provenance(), **models}, indent=2))

    build_image()
    for arm in args.arms:
        pristine_arm(pass_dir, arm)
    jobs = [(t, arm, run) for run in range(1, args.runs + 1) for t in tasks for arm in args.arms]
    with ThreadPoolExecutor(args.jobs) as pool:
        if not args.review_only:
            list(pool.map(lambda job: run_agent(pass_dir, *job, args.model), jobs))
        list(pool.map(lambda job: run_review(pass_dir, *job, args.review_model), jobs))
    summarize(pass_dir, models)


if __name__ == "__main__":
    main()

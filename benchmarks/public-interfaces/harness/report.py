"""Print the results table of a pass, in markdown, from results/<pass-id>/summary.json.

Usage: python harness/report.py <pass-id>
"""

import json
from pathlib import Path
import sys

RESULTS = Path(__file__).resolve().parent.parent / "results"


def fmt(value: object, digits: int = 2) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    if isinstance(value, bool):
        return "pass" if value else "FAIL"
    return str(value)


def old_api(row: dict) -> str:
    # today's API is the expected one in arm A
    return f"n/a ({fmt(row['old_api_writes'])})" if row["arm"] == "a" else fmt(row["old_api_writes"])


def main(pass_id: str) -> None:
    summary = json.loads((RESULTS / pass_id / "summary.json").read_text())
    rows = summary["rows"]
    agent_model = summary.get("agent_model", summary.get("model"))
    review_model = summary.get("review_model", summary.get("model"))
    print(f"Source SHA `{summary['sha']}`, agent model `{agent_model}`, reviewer model `{review_model}`.\n")
    print(
        "| Task | Arm | Agent cost ($) | Input / cache read / cache write / output tokens | Turns | Duration (min) "
        "| Checklist (required) | Idiom | lint-imports | mypy | Old-API writes | Failed check runs (lint, mypy) "
        "| Review cost ($) |"
    )
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    total_agent = total_review = 0.0
    for r in rows:
        total_agent += r["cost_usd"] or 0
        total_review += r["review_cost_usd"] or 0
        tokens = " / ".join(
            fmt(r[k])
            for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")
        )
        failed = r["failed_check_runs"] or {}
        duration = (r["duration_ms"] or 0) / 60000 if r["duration_ms"] else None
        print(
            f"| {r['task']} | {r['arm'].upper()} | {fmt(r['cost_usd'])} | {tokens} | {fmt(r['num_turns'])} "
            f"| {fmt(duration, 1)} | {r['required_passed']}/{r['required_total']} | {fmt(r['idiom_score'])} "
            f"| {fmt(r['lint_imports'])} | {fmt(r['mypy'])} | {old_api(r)} "
            f"| {failed.get('lint_imports', '-')}, {failed.get('mypy', '-')} | {fmt(r['review_cost_usd'])} |"
        )
    print(f"\nTotal: agents ${total_agent:.2f}, reviews ${total_review:.2f}, all ${total_agent + total_review:.2f}.")


if __name__ == "__main__":
    main(sys.argv[1])

"""Print the results table of a pass, in markdown, from results/<pass-id>/summary.json.

Usage: python harness/report.py <pass-id>              # one row per run
       python harness/report.py <pass-id> --aggregate  # median [min-max] per task and arm, and per arm
"""

import json
from pathlib import Path
from statistics import median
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


def total_tokens(row: dict) -> int:
    keys = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")
    return sum(row[k] or 0 for k in keys)


METRICS = {
    "cost ($)": (lambda r: r["cost_usd"], 2),
    "tokens (k)": (lambda r: total_tokens(r) / 1000, 0),
    "output tokens (k)": (lambda r: (r["output_tokens"] or 0) / 1000, 1),
    "turns": (lambda r: r["num_turns"], 0),
    "checklist (required, %)": (
        lambda r: 100 * r["required_passed"] / r["required_total"] if r["required_total"] else None,
        0,
    ),
    "idiom": (lambda r: r["idiom_score"], 1),
    "old-API writes": (lambda r: r["old_api_writes"], 0),
}


def spread(rows: list[dict], key: str) -> str:
    getter, digits = METRICS[key]
    values = [v for v in (getter(r) for r in rows) if v is not None]
    if not values:
        return "-"
    return f"{median(values):.{digits}f} [{min(values):.{digits}f}-{max(values):.{digits}f}]"


def aggregate(pass_id: str) -> None:
    summary = json.loads((RESULTS / pass_id / "summary.json").read_text())
    rows = summary["rows"]
    print(
        f"Source SHA `{summary['sha']}`, agent model `{summary['agent_model']}`, "
        f"reviewer model `{summary['review_model']}`. Cells: median [min-max] over the runs.\n"
    )
    header = ["Task", "Arm", "Runs", *METRICS, "lint-imports / mypy pass"]
    print("| " + " | ".join(header) + " |")
    print("|" + "---|" * len(header))
    groups: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        groups.setdefault((r["task"], r["arm"]), []).append(r)
    for (task, arm), group in sorted(groups.items()):
        checks = sum(1 for r in group if r["lint_imports"] and r["mypy"])
        old_api = spread(group, "old-API writes") if arm == "b" else "n/a"
        cells = [spread(group, k) if k != "old-API writes" else old_api for k in METRICS]
        print(f"| {task} | {arm.upper()} | {len(group)} | " + " | ".join(cells) + f" | {checks}/{len(group)} |")
    print("\n**Overall, per arm** (median [min-max] over all runs; totals in the last columns):\n")
    print("| Arm | Runs | " + " | ".join(METRICS) + " | Total agent cost ($) | Total review cost ($) |")
    print("|" + "---|" * (len(METRICS) + 4))
    for arm in sorted({r["arm"] for r in rows}):
        group = [r for r in rows if r["arm"] == arm]
        cells = [spread(group, k) if (k != "old-API writes" or arm == "b") else "n/a" for k in METRICS]
        agent_cost = sum(r["cost_usd"] or 0 for r in group)
        review_cost = sum(r["review_cost_usd"] or 0 for r in group)
        print(f"| {arm.upper()} | {len(group)} | " + " | ".join(cells) + f" | {agent_cost:.2f} | {review_cost:.2f} |")
    total = sum((r["cost_usd"] or 0) + (r["review_cost_usd"] or 0) for r in rows)
    print(f"\nTotal cost of the pass: ${total:.2f}.")


if __name__ == "__main__":
    if "--aggregate" in sys.argv[2:]:
        aggregate(sys.argv[1])
    else:
        main(sys.argv[1])

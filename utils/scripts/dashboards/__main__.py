"""Render system-tests dashboards to JSON, or publish them to Datadog: see docs/CI/dashboards.md.

python -m utils.scripts.dashboards render [--output-dir DIR] [KEY ...]
python -m utils.scripts.dashboards publish [--create-missing] [KEY ...]
"""

import argparse
import json
import logging
import os
from pathlib import Path
import sys
from typing import Any

import requests

from . import DASHBOARDS
from ._registry import DASHBOARD_IDS

logger = logging.getLogger("dashboards")

DEFAULT_OUTPUT_DIR = Path("logs_dashboards")


def render(keys: list[str], output_dir: Path) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for key in keys:
        path = output_dir / f"{key}.json"
        path.write_text(json.dumps(DASHBOARDS[key](), indent=2) + "\n")
        logger.info("Rendered %s", path)
        paths.append(path)
    return paths


def _app_key() -> str:
    """Application key: DD_APP_KEY, or DD_APPLICATION_KEY (the name used by Datadog tools such as datadog-ci)."""
    return os.environ.get("DD_APP_KEY") or os.environ.get("DD_APPLICATION_KEY") or ""


def publish(keys: list[str], *, create_missing: bool, session: requests.Session | None = None) -> int:
    """Update dashboards that have an id; create the others only with `create_missing`. Return the error count."""
    site = os.environ.get("DD_SITE", "datadoghq.com")
    headers = {"DD-API-KEY": os.environ["DD_API_KEY"], "DD-APPLICATION-KEY": _app_key()}
    session = session or requests.Session()
    errors = 0

    for key in keys:
        body: dict[str, Any] = DASHBOARDS[key]()
        dashboard_id = DASHBOARD_IDS[key]
        if dashboard_id:
            response = session.put(
                f"https://api.{site}/api/v1/dashboard/{dashboard_id}", json=body, headers=headers, timeout=60
            )
        elif create_missing:
            response = session.post(f"https://api.{site}/api/v1/dashboard", json=body, headers=headers, timeout=60)
        else:
            logger.warning("%s has no id in _registry.DASHBOARD_IDS: skipped (use --create-missing to create it)", key)
            continue

        if not response.ok:
            logger.error("%s: HTTP %s %s", key, response.status_code, response.text[:2000])
            errors += 1
            continue

        published_id = response.json()["id"]
        logger.info("%s: https://app.%s/dashboard/%s", key, site, published_id)
        if not dashboard_id:
            logger.warning("%s created: set DASHBOARD_IDS[%r] = %r in _registry.py", key, key, published_id)

    return errors


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(prog="python -m utils.scripts.dashboards", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)

    render_parser = commands.add_parser("render", help="Write the dashboards JSON")
    render_parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)

    publish_parser = commands.add_parser(
        "publish", help="Update dashboards in Datadog (needs DD_API_KEY and DD_APP_KEY)"
    )
    publish_parser.add_argument("--create-missing", action="store_true", help="Create dashboards that have no id")

    for sub in (render_parser, publish_parser):
        sub.add_argument("keys", nargs="*", help=f"Dashboards to process, among {', '.join(DASHBOARDS)} (default: all)")

    args = parser.parse_args(argv)
    keys = args.keys or list(DASHBOARDS)
    if unknown := sorted(set(keys) - set(DASHBOARDS)):
        parser.error(f"Unknown dashboards: {', '.join(unknown)}")

    if args.command == "render":
        render(keys, args.output_dir)
        return 0
    if not os.environ.get("DD_API_KEY") or not _app_key():
        parser.error("Missing environment variables: DD_API_KEY, and DD_APP_KEY or DD_APPLICATION_KEY")
    return 1 if publish(keys, create_missing=args.create_missing) else 0


if __name__ == "__main__":
    sys.exit(main())

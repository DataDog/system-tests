"""Best-effort transport to the Mosaic Telemetry logs intake. Every error is swallowed."""

from collections.abc import Callable, Mapping
import http.client
import json
import ssl
import subprocess
import sys
import threading
import time
from typing import Any, TextIO
from urllib.parse import urlsplit

from ._payload import GIT_SHA, REPO_ROOT, safe

URL = "https://mosaic-telemetry-logs.us1.ddbuild.io"
CONNECT_TIMEOUT = 0.5
TOTAL_TIMEOUT = 2.0
EXIT_WAIT = 1.0

_CI_VARIABLES = ("CI", "GITLAB_CI", "GITHUB_ACTIONS")


def is_enabled(env: Mapping[str, str]) -> bool:
    """False in CI, or when the user opted out"""
    if any(env.get(name) for name in _CI_VARIABLES):
        return False
    if env.get("DO_NOT_TRACK"):
        return False
    return env.get("SYSTEM_TESTS_TELEMETRY", "").strip().lower() not in ("0", "false")


def is_debug(env: Mapping[str, str]) -> bool:
    return env.get("SYSTEM_TESTS_TELEMETRY_DEBUG", "").strip().lower() in ("1", "true")


def git_sha() -> str | None:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=0.5,
            check=False,
        )
    except Exception:
        return None
    return safe(result.stdout.strip(), GIT_SHA)


def post(body: bytes, url: str = URL) -> None:
    """POST ``body``, with TLS verification, and a short connect and total timeout. May raise."""
    deadline = time.monotonic() + TOTAL_TIMEOUT
    parts = urlsplit(url)
    connection = http.client.HTTPSConnection(
        parts.hostname or "", parts.port or 443, timeout=CONNECT_TIMEOUT, context=ssl.create_default_context()
    )
    try:
        connection.connect()
        if connection.sock is not None:
            connection.sock.settimeout(max(0.05, deadline - time.monotonic()))
        connection.request("POST", parts.path or "/", body=body, headers={"Content-Type": "application/json"})
        connection.getresponse().read(1024)
    finally:
        connection.close()


def _finalize_and_post(payload: dict[str, Any], poster: Callable[[bytes], None]) -> None:
    try:
        payload["git_sha"] = git_sha()
        poster(json.dumps(payload, separators=(",", ":")).encode())
    except Exception:  # noqa: S110
        pass


def send(
    payload: dict[str, Any],
    env: Mapping[str, str],
    *,
    poster: Callable[[bytes], None] = post,
    debug_stream: TextIO | None = None,
    wait: float = EXIT_WAIT,
) -> None:
    """Send ``payload`` in a background thread, waiting at most ``wait`` seconds for it.

    With SYSTEM_TESTS_TELEMETRY_DEBUG=1, print it on stderr instead of sending it.
    """
    try:
        if is_debug(env):
            payload["git_sha"] = git_sha()
            stream = debug_stream or sys.stderr
            stream.write(f"system-tests telemetry (not sent): {json.dumps(payload, sort_keys=False)}\n")
            stream.flush()
            return

        thread = threading.Thread(
            target=_finalize_and_post, args=(payload, poster), name="system-tests-usage-telemetry", daemon=True
        )
        thread.start()
        thread.join(wait)
    except Exception:  # noqa: S110
        pass

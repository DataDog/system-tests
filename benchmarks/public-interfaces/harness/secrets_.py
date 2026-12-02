"""Gateway credentials, kept out of the repository, the results and the logs.

The token comes from `ddtool` on the host and is written to a 0600 file outside the repository, mounted
read-only in the container, where Claude Code reads it through an apiKeyHelper. ANTHROPIC_CUSTOM_HEADERS is
passed by name (docker `-e NAME`), so its value never appears on a command line. `scrub()` removes both from
anything the harness writes.
"""

import os
from pathlib import Path
import subprocess

SECRETS_DIR = Path.home() / ".cache" / "interface-bench-secrets"  # outside the repository, 0700
TOKEN_FILE = SECRETS_DIR / "token"
GATEWAY = "https://ai-gateway.us1.ddbuild.io"
MIN_SECRET_LENGTH = 20  # shorter header values are plain words (e.g. a provider name), not secrets


def refresh_token() -> None:
    token = subprocess.check_output(
        ["ddtool", "auth", "token", "rapid-ai-platform", "--datacenter", "us1.ddbuild.io"], text=True
    ).strip()
    if not token:
        raise RuntimeError("ddtool returned an empty token")
    SECRETS_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    TOKEN_FILE.touch(mode=0o600, exist_ok=True)
    TOKEN_FILE.write_text(token)


def _secret_values() -> list[str]:
    values = []
    if TOKEN_FILE.exists():
        values.append(TOKEN_FILE.read_text().strip())
    headers = os.environ.get("ANTHROPIC_CUSTOM_HEADERS", "")
    values.append(headers)
    for line in headers.splitlines():
        if ":" in line:
            values.append(line.split(":", 1)[1].strip())
    return [v for v in values if len(v) >= MIN_SECRET_LENGTH]


def scrub(text: str) -> str:
    for value in sorted(_secret_values(), key=len, reverse=True):
        text = text.replace(value, "<redacted>")
    return text


def container_env() -> dict[str, str]:
    """Environment of the `docker run` process: the custom headers are inherited by name."""
    if "ANTHROPIC_CUSTOM_HEADERS" not in os.environ:
        raise RuntimeError("ANTHROPIC_CUSTOM_HEADERS is not set on the host")
    return dict(os.environ)

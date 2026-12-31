#!/usr/bin/env python3
"""Wait for a weblog's base images to be available on Docker Hub.

Weblog base images (e.g. `datadog/system-tests:express4.base-<tag>`) are built and
pushed by a dedicated GitLab CI job (see `utils/base_images/build_base_images.py`), not by
GitHub Actions. There is no direct dependency mechanism between the two CI systems, so
this script simply polls `docker manifest inspect` for every base image the weblog's
Dockerfile builds FROM (e.g. a build and a runtime stage) until they all appear, or a
timeout is reached.

It never builds or pushes anything: updating the tag in the weblog's Dockerfile after a
base image dependency changes remains the contributor's responsibility (see
docs/edit/update-docker-images.md).

If `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN` are set, it logs in to Docker Hub first,
to avoid the anonymous rate limit. They are optional: secrets are not available to PRs from forks.

Deliberately depends only on the standard library (no `utils` package, no venv) so it
can run as a plain CI step before the runner virtualenv is built.
"""

import argparse
import importlib.util
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path

# Import the sibling stdlib-only helper without importing the utils package,
# which would initialize unrelated scenarios before the runner venv exists.
_BASE_IMAGE_MODULE = Path(__file__).resolve().parent / "base_image.py"
_BASE_IMAGE_SPEC = importlib.util.spec_from_file_location("base_image", _BASE_IMAGE_MODULE)
if _BASE_IMAGE_SPEC is None or _BASE_IMAGE_SPEC.loader is None:
    raise ImportError(f"Could not load {_BASE_IMAGE_MODULE}")
_BASE_IMAGE = importlib.util.module_from_spec(_BASE_IMAGE_SPEC)
_BASE_IMAGE_SPEC.loader.exec_module(_BASE_IMAGE)

base_image_refs = _BASE_IMAGE.base_image_refs
_LOGGER = logging.getLogger("wait_for_base_image")
_STDERR_HANDLER = logging.StreamHandler(sys.stderr)
_STDERR_HANDLER.setFormatter(logging.Formatter("%(levelname)-8s %(message)s"))
_LOGGER.addHandler(_STDERR_HANDLER)
_LOGGER.setLevel(logging.INFO)
logger = _LOGGER

_MISSING_MANIFEST_ERRORS = ("manifest unknown", "no such manifest")

# Other errors fail fast (e.g. unauthorized), unless they are transient (e.g. Docker Hub CDN): retried a few times
_UNEXPECTED_ERROR_ATTEMPTS = 3
_UNEXPECTED_ERROR_RETRY_DELAY = 10

# Docker Hub's answer to `docker login` with a wrong username/token: a retry can't fix it
_WRONG_CREDENTIALS_ERROR = "incorrect username or password"


def docker_login(
    username_env: str = "DOCKERHUB_USERNAME",
    token_env: str = "DOCKERHUB_TOKEN",  # noqa: S107 - name of the env var holding the token, not a token
) -> None:
    """Log in to Docker Hub if the username and token env vars are set, else do nothing.

    Transient errors (e.g. Cloudflare challenges from Docker Hub) are retried; wrong credentials fail fast.
    """

    username = os.environ.get(username_env, "")
    token = os.environ.get(token_env, "")

    if not username or not token:
        logger.info("No Docker Hub credentials (%s/%s), using the current Docker Hub login", username_env, token_env)
        return

    for attempt in range(1, _UNEXPECTED_ERROR_ATTEMPTS + 1):
        result = subprocess.run(
            ["docker", "login", "--username", username, "--password-stdin"],
            input=token,
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            logger.info("Logged in to Docker Hub")
            return

        error = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part.strip())
        logger.error("Error: failed to log in to Docker Hub")
        if error:
            logger.error("%s", error)

        if _WRONG_CREDENTIALS_ERROR in error.lower() or attempt >= _UNEXPECTED_ERROR_ATTEMPTS:
            sys.exit(1)

        logger.info(
            "Retrying in %ss (%s/%s)...", _UNEXPECTED_ERROR_RETRY_DELAY, attempt, _UNEXPECTED_ERROR_ATTEMPTS - 1
        )
        time.sleep(_UNEXPECTED_ERROR_RETRY_DELAY)


def _metadata_weblogs(metadata_lines: list[str]) -> tuple[set[str], dict[str, set[str]]]:
    weblogs: set[str] = set()
    framework_versions: dict[str, set[str]] = {}
    current_weblog: str | None = None

    for line in metadata_lines:
        if not line or line.startswith("#"):
            continue

        if not line.startswith(" "):
            name = line.split(":", 1)[0]
            if f"{name}:" not in line:
                continue

            current_weblog = name
            weblogs.add(name)
            continue

        match = re.search(r"^\s+framework_versions:\s*\[([^]]*)\]", line)
        if match and current_weblog:
            versions = set(re.findall(r"[\"']([^\"']+)[\"']", match.group(1)))
            framework_versions[current_weblog] = versions

    return weblogs, framework_versions


def _base_image_tags(library: str, weblog: str) -> list[str]:
    """system-tests base images the weblog Dockerfile builds FROM (see base_image.py)."""

    dockerfile: Path

    if weblog == "parametric":
        # the parametric test client is not a weblog, and lives in its own folder
        dockerfile = Path(f"utils/build/docker/{library}/parametric/Dockerfile")
        if not dockerfile.exists():
            logger.error(f"Error: {dockerfile} does not exists")
            sys.exit(1)

        return base_image_refs(dockerfile.read_text())

    metadata = Path(f"utils/build/docker/{library}/weblog_metadata.yml")

    if not metadata.exists():
        logger.error("Error: no library found at utils/build/docker/%s", library)
        sys.exit(1)

    weblogs, framework_versions = _metadata_weblogs(metadata.read_text().splitlines())

    if "@" not in weblog:
        # regular use case

        if weblog not in weblogs:
            logger.error(f"Error: {weblog} not found in {metadata}")
            sys.exit(1)

        dockerfile = Path(f"utils/build/docker/{library}/{weblog}.Dockerfile")
        if not dockerfile.exists():  # some weblog does not have any dockerfiles
            return []
    else:
        # integration-framework weblogs (e.g. openai-py@2.0.0) use the Dockerfile of their unversioned name

        weblog_name, _, version = weblog.partition("@")
        is_known_weblog = weblog_name in weblogs and version in framework_versions.get(weblog_name, set())

        if not is_known_weblog:
            logger.error(f"Error: {weblog} not found in {metadata}")
            sys.exit(1)

        dockerfile = Path(f"utils/build/docker/{library}/{weblog_name}.Dockerfile")

        if not dockerfile.exists():
            logger.error(f"Error: {dockerfile} does not exists")
            sys.exit(1)

    return base_image_refs(dockerfile.read_text())


def _wait_for(image_tag: str, deadline: float, poll_interval: int) -> None:
    """Poll Docker Hub until image_tag exists. Exits the process on timeout or persistent errors."""
    unexpected_errors = 0
    while True:
        result = subprocess.run(
            ["docker", "manifest", "inspect", image_tag],
            check=False,
            capture_output=True,
            text=True,
        )
        error = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part.strip())
        if result.returncode == 0:
            logger.info("%s is available", image_tag)
            return

        if not any(missing_manifest_error in error.lower() for missing_manifest_error in _MISSING_MANIFEST_ERRORS):
            unexpected_errors += 1
            logger.error("Error: failed to inspect %s", image_tag)
            if error:
                logger.error("%s", error)
            if unexpected_errors >= _UNEXPECTED_ERROR_ATTEMPTS:
                sys.exit(1)
            logger.info(
                "Retrying in %ss (%s/%s)...",
                _UNEXPECTED_ERROR_RETRY_DELAY,
                unexpected_errors,
                _UNEXPECTED_ERROR_ATTEMPTS - 1,
            )
            time.sleep(_UNEXPECTED_ERROR_RETRY_DELAY)
            continue

        unexpected_errors = 0

        if time.monotonic() >= deadline:
            logger.error("Error: timed out waiting for %s", image_tag)
            if error:
                logger.error("%s", error)
            sys.exit(1)

        logger.info("%s not found yet, retrying in %ss...", image_tag, poll_interval)
        if error:
            logger.error("%s", error)
        time.sleep(poll_interval)


def main() -> None:
    parser = argparse.ArgumentParser(description="Wait for a weblog's base images to exist on Docker Hub")
    parser.add_argument("library", help="Library name (e.g. nodejs, python)")
    parser.add_argument("weblog", help="Weblog name (e.g. express4, flask-poc)")
    parser.add_argument("--timeout", type=int, default=900, help="Max time to wait, in seconds (default: 900)")
    parser.add_argument("--poll-interval", type=int, default=30, help="Time between polls, in seconds (default: 30)")
    args = parser.parse_args()

    image_tags = _base_image_tags(args.library, args.weblog)

    if not image_tags:
        logger.info("%s has no Dockerfile, nothing to wait for", args.weblog)
        return

    docker_login()

    # One deadline for all images: they are published by the same CI pipeline, so the timeout bounds the whole wait
    deadline = time.monotonic() + args.timeout
    for image_tag in image_tags:
        logger.info("Waiting for %s to be available on Docker Hub (timeout: %ss)", image_tag, args.timeout)
        _wait_for(image_tag, deadline, args.poll_interval)


if __name__ == "__main__":
    main()

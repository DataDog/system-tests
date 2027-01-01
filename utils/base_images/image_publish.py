"""Registry, multi-arch publication and signing helpers shared by the image build scripts.

Used by build_base_images.py and utils/ci/gitlab/build_ci_image.py. Deliberately stdlib-only and compatible with
Python 3.10 (the image-builder image runs build_ci_image.py with it), and free of import-time side effects other
than logging setup, so both scripts can load it before any virtualenv exists.

A multi-arch image is published by building each platform natively as ``<tag>-<arch>`` (``publish_platform``, one
CI job per architecture), then merging them into ``<tag>`` and copying it to a mirror whose copy is signed
(``publish_multiarch``). Callers keep their own tags, registries and build commands.
"""

import json
import logging
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

_LOGGER = logging.getLogger("image_publish")
_STDERR_HANDLER = logging.StreamHandler(sys.stderr)
_STDERR_HANDLER.setFormatter(logging.Formatter("%(levelname)-8s %(message)s"))
_LOGGER.addHandler(_STDERR_HANDLER)
_LOGGER.setLevel(logging.INFO)
logger = _LOGGER

_MANIFEST_INSPECT_ATTEMPTS = 3
_MANIFEST_INSPECT_RETRY_DELAY_SECONDS = 5.0
_MISSING_MANIFEST_ERRORS = ("manifest unknown", "no such manifest")


def _run(cmd: list[str], *, cwd: Path = REPO_ROOT) -> subprocess.CompletedProcess:
    """Run a command and print its output if it fails."""
    result = subprocess.run(cmd, cwd=cwd, check=False, capture_output=True, text=True)
    if result.returncode != 0:
        logger.error("Error: command failed: %s", " ".join(cmd))
        if result.stdout:
            logger.error("%s", result.stdout)
        if result.stderr:
            logger.error("%s", result.stderr)
        result.check_returncode()
    return result


def _run_streaming(cmd: list[str], *, cwd: Path = REPO_ROOT) -> subprocess.CompletedProcess:
    """Run a command while streaming its output to the parent process."""
    result = subprocess.run(cmd, cwd=cwd, check=False)
    if result.returncode != 0:
        logger.error("Error: command failed: %s", " ".join(cmd))
        result.check_returncode()
    return result


def platform_tag(tag: str, platform: str) -> str:
    """Return the intermediate single-platform tag merged into the multi-arch ``tag``."""
    return f"{tag}-{platform.rsplit('/', 1)[-1]}"


def image_exists(
    tag: str,
    *,
    attempts: int = _MANIFEST_INSPECT_ATTEMPTS,
    retry_delay_seconds: float = _MANIFEST_INSPECT_RETRY_DELAY_SECONDS,
) -> bool:
    """Return whether a tag exists, retrying inconclusive registry failures."""
    if attempts < 1:
        raise ValueError("attempts must be at least 1")

    for attempt in range(1, attempts + 1):
        result = subprocess.run(
            ["docker", "manifest", "inspect", tag],
            cwd=REPO_ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            return True

        error = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part.strip())
        if any(missing_error in error.lower() for missing_error in _MISSING_MANIFEST_ERRORS):
            if error:
                logger.info("%s", error)
            return False

        if error:
            logger.info("%s", error)
        if attempt < attempts:
            logger.warning("Warning: failed to inspect %s; retrying in %ss", tag, retry_delay_seconds)
            time.sleep(retry_delay_seconds)
            continue

        raise RuntimeError(f"Could not determine whether {tag} exists after {attempts} attempts")

    raise AssertionError("unreachable")


def create_manifest_list(tags: list[str], sources: list[str]) -> None:
    """Push one manifest list, made of ``sources``, under every tag of ``tags`` (blobs are copied as needed)."""
    logger.info("Creating multi-arch %s from %s", ", ".join(tags), ", ".join(sources))
    tag_args = [arg for tag in tags for arg in ("--tag", tag)]
    _run_streaming(["docker", "buildx", "imagetools", "create", *tag_args, *sources])


def sign(reference: str) -> None:
    """Sign a pushed image, given by digest (``<repository>@sha256:...``), with ddsign.

    Needs the image-integrity DDSIGN_ID_TOKEN in CI.
    """
    _run_streaming(["ddsign", "sign", reference])


def ensure_signed(tag: str) -> None:
    """Sign a pushed image with ddsign (needs the image-integrity DDSIGN_ID_TOKEN), unless already signed.

    Checked on every run, so a mirror copy left unsigned by a failed run (ddsign failure, or a push
    failing after the mirror tag was pushed) gets signed by the next one.
    """
    manifest = _run(["docker", "buildx", "imagetools", "inspect", tag, "--format", "{{json .Manifest}}"])
    repository = tag.rpartition(":")[0]
    reference = f"{repository}@{json.loads(manifest.stdout)['digest']}"

    # `ddsign resolve` prints where the signature of a digest is stored (whether it exists or not)
    signature = _run(["ddsign", "resolve", reference]).stdout.strip()
    if image_exists(signature):
        logger.info("%s is already signed (%s)", reference, signature)
        return

    logger.info("Signing %s", reference)
    sign(reference)


def publish_platform(tag: str, published: Sequence[str], platform: str, build: Callable[[str, str], None]) -> None:
    """Build and push the single-platform image of ``tag`` that ``publish_multiarch`` later merges.

    Skipped when any reference of ``published`` (checked in order) or the single-platform tag already exists.
    ``build`` receives the single-platform tag and the platform.
    """
    for reference in published:
        if image_exists(reference):
            logger.info("%s already exists, skipping", reference)
            return

    single_platform_tag = platform_tag(tag, platform)
    if image_exists(single_platform_tag):
        logger.info("%s already exists, skipping", single_platform_tag)
        return

    build(single_platform_tag, platform)


def publish_multiarch(tag: str, mirror_tag: str, platforms: Sequence[str]) -> None:
    """Publish ``tag`` as a manifest list of its single-platform images, copy it to ``mirror_tag`` and sign the copy.

    ``mirror_tag`` is only written once ``tag`` exists, so when it exists ``tag`` is not checked.
    """
    if image_exists(mirror_tag):
        logger.info("%s already exists, skipping the push", mirror_tag)
    else:
        if not image_exists(tag):
            sources = [platform_tag(tag, platform) for platform in platforms]
            missing = [source for source in sources if not image_exists(source)]
            if missing:
                raise RuntimeError(
                    f"Cannot create {tag}, single-platform image(s) not published: {', '.join(missing)} "
                    "(did every build_base_images_<arch> job succeed?)"
                )
            create_manifest_list([tag], sources)

        # copy the multi-arch image as is, so both registries serve the same digest
        create_manifest_list([mirror_tag], [tag])

    ensure_signed(mirror_tag)

"""Resolve stable weblog base-image aliases through the committed lock.

Deliberately stdlib-only (no ``utils`` package or venv) so CI can import it
before the runner virtualenv exists.
"""

import argparse
import json
import logging
import re
import sys
from pathlib import Path

_LOGGER = logging.getLogger("base_image")
_STDERR_HANDLER = logging.StreamHandler(sys.stderr)
_STDERR_HANDLER.setFormatter(logging.Formatter("%(levelname)-8s %(message)s"))
_LOGGER.addHandler(_STDERR_HANDLER)
_LOGGER.setLevel(logging.INFO)
logger = _LOGGER

LOCK_VERSION = 1
LOCK_PATH = Path(__file__).resolve().parents[1] / "build" / "docker" / "base-images.lock.json"
ALIAS_PREFIX = "system_tests_base_"
# build_base_images.py pushes every base image to Docker Hub and to this mirror. The path must stay where the
# docker.io mirror of utils/build/docker/buildkitd.toml resolves it: <mirror>/datadog/system-tests:<tag>.
MIRROR_REGISTRY = "registry.ddbuild.io/system-tests/mirror"

_FROM_IMAGE = re.compile(r"^\s*FROM\s+(?:--\S+\s+)*(\S+)", re.IGNORECASE | re.MULTILINE)
_LOCKED_IMAGE = re.compile(r"^datadog/system-tests:[a-zA-Z0-9_.-]+\.base-[0-9a-f]{12}$")
_ALIAS = re.compile(rf"^{ALIAS_PREFIX}[a-z0-9_]+$")


class BaseImageLockError(ValueError):
    """The base-image lock or a symbolic Dockerfile reference is invalid."""


def mirror_base_image(image: str) -> str:
    """Return the reference of a base image's copy in the system-tests mirror."""
    return f"{MIRROR_REGISTRY}/{image}"


def load_base_image_lock(lock_path: Path = LOCK_PATH) -> dict[str, str]:
    """Load and strictly validate a version-1 base-image lock."""
    try:
        data = json.loads(lock_path.read_text())
    except FileNotFoundError:
        raise BaseImageLockError(
            f"base-image lock not found at {lock_path}; regenerate it with "
            "python utils/scripts/update-base-images-lock.py"
        ) from None
    except (OSError, json.JSONDecodeError) as exc:
        raise BaseImageLockError(f"could not read base-image lock {lock_path}: {exc}") from None

    if not isinstance(data, dict) or set(data) != {"version", "images"}:
        raise BaseImageLockError(f"{lock_path}: expected exactly 'version' and 'images' keys")
    if data["version"] != LOCK_VERSION:
        raise BaseImageLockError(f"{lock_path}: unsupported version {data['version']!r}; expected {LOCK_VERSION}")
    if not isinstance(data["images"], dict):
        raise BaseImageLockError(f"{lock_path}: 'images' must be an object")

    images: dict[str, str] = {}
    for alias, image in data["images"].items():
        if not isinstance(alias, str) or not _ALIAS.fullmatch(alias):
            raise BaseImageLockError(f"{lock_path}: invalid base-image alias {alias!r}")
        if not isinstance(image, str) or not _LOCKED_IMAGE.fullmatch(image):
            raise BaseImageLockError(f"{lock_path}: invalid locked image for {alias}: {image!r}")
        images[alias] = image
    return images


def base_image_aliases(dockerfile_text: str) -> list[str]:
    """Return unique symbolic base-image aliases used by FROM instructions."""
    aliases: list[str] = []
    for image in _FROM_IMAGE.findall(dockerfile_text):
        if image.startswith(ALIAS_PREFIX) and image not in aliases:
            if not _ALIAS.fullmatch(image):
                raise BaseImageLockError(f"invalid base-image alias in Dockerfile: {image!r}")
            aliases.append(image)
    return aliases


def dockerfile_image_list(dockerfile: Path) -> list[str]:
    """Return the images pulled by the FROM lines of a Dockerfile.

    ARG defaults are substituted, unresolved placeholders are kept as-is. system-tests
    base-image aliases are skipped: they are not pulled by the Dockerfile, build.sh supplies
    them as named build contexts (see base_image_contexts).
    """
    result: list[str] = []
    args: dict[str, str] = {}

    pattern = re.compile(r"^FROM\s+(?:--\S+\s+)*(?P<image_name>\S+)", re.IGNORECASE)
    arg_pattern = re.compile(r"^ARG\s+(?P<arg_name>[^\s]+)\s*=\s*(?P<arg_value>[^\s]+)")
    dockerfile_text = dockerfile.read_text()
    base_aliases = base_image_aliases(dockerfile_text)
    for line in dockerfile_text.splitlines():
        if match := arg_pattern.match(line):
            args[match.group("arg_name")] = match.group("arg_value")

        if match := pattern.match(line):
            image_name = match.group("image_name")
            if image_name in base_aliases:
                continue

            for name, value in args.items():
                image_name = image_name.replace(f"${name}", value)

            result.append(image_name)

    return result


def base_image_contexts(dockerfile_text: str, lock_path: Path = LOCK_PATH) -> dict[str, str]:
    """Return alias-to-locked-image mappings required to build a Dockerfile."""
    aliases = base_image_aliases(dockerfile_text)
    if not aliases:
        return {}

    lock = load_base_image_lock(lock_path)
    missing = [alias for alias in aliases if alias not in lock]
    if missing:
        raise BaseImageLockError(
            f"{lock_path}: missing base-image lock entr{'y' if len(missing) == 1 else 'ies'} for {', '.join(missing)}; "
            "if you just added or renamed a base image, regenerate the lock with "
            "python utils/scripts/update-base-images-lock.py and commit the result"
        )
    return {alias: lock[alias] for alias in aliases}


def base_image_refs(dockerfile_text: str, lock_path: Path = LOCK_PATH) -> list[str]:
    """Return every real system-tests base image used by a Dockerfile, in FROM order."""
    contexts = base_image_contexts(dockerfile_text, lock_path)
    if contexts:
        return list(contexts.values())

    # Backwards-compatible detection makes migration failures visible without
    # forcing unrelated Dockerfiles to load the lock.
    images: list[str] = []
    for image in _FROM_IMAGE.findall(dockerfile_text):
        if image.startswith("datadog/system-tests:") and image not in images:
            images.append(image)
    return images


def base_image_ref(dockerfile_text: str, lock_path: Path = LOCK_PATH) -> str | None:
    """Return the first real system-tests base image used by a Dockerfile."""
    images = base_image_refs(dockerfile_text, lock_path)
    return images[0] if images else None


def main() -> None:
    parser = argparse.ArgumentParser(description="Resolve weblog base-image aliases")
    parser.add_argument(
        "--build-contexts",
        metavar="DOCKERFILE",
        type=Path,
        help="Print alias=docker-image://reference lines for docker buildx",
    )
    args = parser.parse_args()
    if args.build_contexts is None:
        parser.error("--build-contexts is required")

    try:
        contexts = base_image_contexts(args.build_contexts.read_text())
    except (OSError, BaseImageLockError):
        logger.exception("Error resolving base-image contexts")
        sys.exit(1)

    for alias, image in contexts.items():
        # Docker buildx parses this command's stdout as machine-readable context metadata.
        sys.stdout.write(f"{alias}=docker-image://{image}\n")


if __name__ == "__main__":
    main()

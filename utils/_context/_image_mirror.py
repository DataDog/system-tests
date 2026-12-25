"""Rewrite Docker image references to the system-tests mirror, pinned by digest.

When the `USE_IMAGE_MIRROR` env var is truthy, image references that have been
mirrored into `registry.ddbuild.io/system-tests/mirror` (see mirror_images.yaml /
mirror_images.lock.yaml and the `mirror_images` CI job) are rewritten to
`<mirror repository>@<locked digest>`, so CI pulls from the mirror instead of
docker.io / ghcr.io / etc.

The reference is pinned by digest, never by the mirror tag: mirror tags are
shared by every branch, and a branch with another lock must not change what the
others pull. Only the digest of the committed lock is pulled.

It is off by default: with the flag unset (local runs, or any environment where
the mirror is not reachable) every reference is returned unchanged.

The source -> target mapping is read from mirror_images.lock.yaml, which holds
the exact target and digest for each mirrored image, e.g.:

  docker.io official images  -> mirror/<image>           (e.g. mirror/golang, no library/)
  docker.io namespaced       -> mirror/<org>/<image>
  ghcr.io                    -> mirror/ghcr.io/<path>
  mcr.microsoft.com          -> mirror/mcr.microsoft.com/<path>
  public.ecr.aws             -> mirror/public.ecr.aws/<path>

Weblog and parametric builds don't rely on BuildKit's per-registry mirror
(utils/build/docker/buildkitd.toml) for mirrored images: it resolves tags, and it
looks official images up under mirror/library/<image>, where they are not.
`mirror_build_contexts` gives them named build contexts pinning each mirrored FROM
image to its locked digest instead.

Anything not listed in the lock file (locally built `system_tests/*` images,
unmirrored refs) is left untouched.

Run directly, it prints the named build contexts pinning a Dockerfile's mirrored FROM
images, for build.sh (through utils/scripts/resolve-mirror-contexts.py):

    python utils/_context/_image_mirror.py utils/build/docker/<library>/<weblog>.Dockerfile

Only yaml is needed: it doesn't import the `utils` package, so it runs outside the venv.
"""

from collections.abc import Iterable
import functools
import os
from pathlib import Path
import re
import sys

import yaml

# mirror_images.lock.yaml lives at the repo root (this file is utils/_context/).
_LOCK_PATH = Path(__file__).resolve().parents[2] / "mirror_images.lock.yaml"

_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")


def mirror_enabled() -> bool:
    return os.environ.get("USE_IMAGE_MIRROR", "").strip().lower() in ("1", "true", "yes")


def repository(reference: str) -> str:
    """Strip the tag and/or digest of an image reference (the registry port is kept)."""
    name = reference.split("@", 1)[0]
    last_component = name.rsplit("/", 1)[-1]
    if ":" in last_component:
        name = name.rsplit(":", 1)[0]
    return name


def pinned_reference(target: str, digest: str) -> str:
    """`<repository of target>@<digest>`: the immutable reference of a mirrored image."""
    return f"{repository(target)}@{digest}"


@functools.lru_cache(maxsize=1)
def _mapping() -> dict[str, str]:
    """Return {source_ref: pinned_mirror_ref} from the lock file ({} if absent).

    Entries without a valid sha256 digest are skipped: they can't be pinned.
    """
    try:
        with open(_LOCK_PATH, encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except (FileNotFoundError, yaml.YAMLError):
        return {}

    images = data.get("images") if isinstance(data, dict) else None
    if not isinstance(images, dict):
        return {}

    mapping: dict[str, str] = {}
    for source, info in images.items():
        if not isinstance(info, dict):
            continue
        target, digest = info.get("target"), info.get("digest")
        if isinstance(target, str) and isinstance(digest, str) and _DIGEST.fullmatch(digest):
            mapping[source] = pinned_reference(target, digest)
    return mapping


def mirror_image(name: str) -> str:
    """Return the digest-pinned mirror reference for `name` when mirroring is enabled, else `name`.

    Only exact matches in the lock file are rewritten, so unmirrored and
    locally-built references pass through unchanged.
    """
    if not mirror_enabled():
        return name
    return _mapping().get(name, name)


def mirror_build_contexts(images: Iterable[str]) -> dict[str, str]:
    """Named build contexts pinning mirrored FROM images to their locked digest in the mirror.

    `images` are the FROM images of a Dockerfile, as written (see dockerfile_image_list). The result maps each
    mirrored one to `docker-image://<mirror repository>@<digest>`, for `docker buildx build --build-context`.
    BuildKit then never resolves the mutable mirror tag. Empty when the mirror is disabled.
    """
    if not mirror_enabled():
        return {}
    mapping = _mapping()
    return {image: f"docker-image://{mapping[image]}" for image in dict.fromkeys(images) if image in mapping}


def unpinned_images(images: Iterable[str]) -> list[str]:
    """FROM images (see dockerfile_image_list) that mirror_build_contexts can't pin, when the mirror is enabled.

    BuildKit then resolves them by tag through buildkitd.toml: a mutable tag, which falls back to the upstream
    registry (e.g. Docker Hub) when the mirror lacks it. That is the case of an image missing from the lock, or
    written in another form than its lock entry (e.g. `docker.io/library/x`, or with an unresolved `$ARG`).
    Locally built `system_tests/*` images and images already on registry.ddbuild.io are not reported.
    """
    if not mirror_enabled():
        return []
    mapping = _mapping()
    return [
        image
        for image in dict.fromkeys(images)
        if image not in mapping and not image.startswith(("system_tests/", "registry.ddbuild.io/"))
    ]


def main(dockerfile: Path) -> None:
    """Print one `<FROM image>=docker-image://<mirror repository>@sha256:...` line per mirrored FROM image."""
    # base_image.py is stdlib-only: import it by its directory, not through the `utils` package
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "base_images"))
    from base_image import dockerfile_image_list  # noqa: PLC0415

    for image, context in mirror_build_contexts(dockerfile_image_list(dockerfile)).items():
        # docker buildx parses this command's stdout as machine-readable context metadata
        sys.stdout.write(f"{image}={context}\n")


if __name__ == "__main__":
    if len(sys.argv) != 2:  # noqa: PLR2004
        sys.exit(f"usage: {sys.argv[0]} DOCKERFILE")
    main(Path(sys.argv[1]))

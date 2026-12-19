"""The buildx builder that builds images through the system-tests image mirror (USE_IMAGE_MIRROR).

Its buildkitd daemon redirects FROM pulls to the mirror (utils/build/docker/buildkitd.toml), and the
daemon image itself is pulled from the mirror too, pinned by its locked digest like every mirrored
image (see utils/_context/_image_mirror.py): by default, buildx pulls BUILDKIT_IMAGE from
Docker Hub, which CI must not depend on. BUILDKIT_IMAGE is mirrored like the scenario images (see
utils/scripts/update_mirror_images.py).

Deliberately stdlib-only (no ``utils`` package or venv): build.sh runs it with the system python3,
through utils/scripts/ensure-mirror-builder.py. Prints the builder name.
"""

from __future__ import annotations  # `str | None` with the python3.9 of macOS

import re
import subprocess
import sys
from pathlib import Path

BUILDER = "system-tests-mirror"

# The image buildx runs buildkitd from with the docker-container driver, when no image is given
BUILDKIT_IMAGE = "moby/buildkit:buildx-stable-1"

_REPO_ROOT = Path(__file__).resolve().parents[2]
_BUILDKITD_CONFIG = _REPO_ROOT / "utils" / "build" / "docker" / "buildkitd.toml"
_LOCK_PATH = _REPO_ROOT / "mirror_images.lock.yaml"
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def mirrored_buildkit_image(lock: str) -> str | None:
    """`<mirror repository>@<digest>` of BUILDKIT_IMAGE in the content of mirror_images.lock.yaml.

    None if it isn't listed with a target and a sha256 digest. Pinned by digest, never by the mirror tag,
    which other branches can move.
    """
    entry = re.search(rf"^  {re.escape(BUILDKIT_IMAGE)}:\n((?:    .*(?:\n|$))*)", lock, re.MULTILINE)
    if not entry:
        return None
    fields = dict(re.findall(r"^    (\w+): (\S+)$", entry.group(1), re.MULTILINE))
    target, digest = fields.get("target"), fields.get("digest")
    if not target or not digest or not _DIGEST.fullmatch(digest):
        return None
    repository = target.split("@", 1)[0]
    if ":" in repository.rsplit("/", 1)[-1]:
        repository = repository.rsplit(":", 1)[0]
    return f"{repository}@{digest}"


def ensure_mirror_builder(docker_bin: str = "docker") -> str:
    """Create the builder if it doesn't exist, and return its name.

    An existing builder is reused as is, even if it was created without the mirrored buildkit image
    (by an older system-tests version): CI jobs get a fresh docker daemon, and removing it could
    kill a local build running on it. Remove it with `docker buildx rm system-tests-mirror`.
    """
    inspect = subprocess.run([docker_bin, "buildx", "inspect", BUILDER], capture_output=True, check=False)
    if inspect.returncode == 0:
        return BUILDER

    cmd = [docker_bin, "buildx", "create", "--name", BUILDER, "--config", str(_BUILDKITD_CONFIG)]
    image = mirrored_buildkit_image(_LOCK_PATH.read_text(encoding="utf-8"))
    if image is None:
        sys.stderr.write(f"WARNING: {BUILDKIT_IMAGE} is not in {_LOCK_PATH.name}, buildx pulls it from Docker Hub\n")
    else:
        cmd += ["--driver-opt", f"image={image}"]
    # buildx create prints the builder name: keep stdout for the caller
    subprocess.run(cmd, stdout=sys.stderr, check=True)
    return BUILDER


if __name__ == "__main__":
    sys.stdout.write(f"{ensure_mirror_builder()}\n")

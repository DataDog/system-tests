"""The buildx builder that builds images through the system-tests image mirror (USE_IMAGE_MIRROR).

Its buildkitd daemon redirects FROM pulls to the mirror (utils/build/docker/buildkitd.toml), and the
daemon image itself is pulled from the mirror too: by default, buildx pulls BUILDKIT_IMAGE from
Docker Hub, which CI must not depend on. BUILDKIT_IMAGE is mirrored like the scenario images (see
utils/scripts/update_mirror_images.py).

Deliberately stdlib-only (no ``utils`` package or venv): build.sh runs it with the system python3,
through utils/scripts/ensure-mirror-builder.py. Prints the builder name.
"""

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


def mirrored_buildkit_image(lock: str) -> str | None:
    """Mirror target of BUILDKIT_IMAGE in the content of mirror_images.lock.yaml, None if not listed."""
    match = re.search(rf"^  {re.escape(BUILDKIT_IMAGE)}:\n(?:    .*\n)*?    target: (\S+)$", lock, re.MULTILINE)
    return match.group(1) if match else None


def ensure_mirror_builder(docker_bin: str = "docker") -> str:
    """Create the builder, or reuse it if it runs the mirrored buildkit image. Return its name."""
    image = mirrored_buildkit_image(_LOCK_PATH.read_text(encoding="utf-8"))

    inspect = subprocess.run([docker_bin, "buildx", "inspect", BUILDER], capture_output=True, text=True, check=False)
    if inspect.returncode == 0:
        if image is None or f'image="{image}"' in inspect.stdout:
            return BUILDER
        # Created without the mirrored buildkit image (by an older system-tests version, or before it
        # was mirrored): it would pull it from Docker Hub when it starts.
        subprocess.run([docker_bin, "buildx", "rm", BUILDER], stdout=sys.stderr, check=True)

    cmd = [docker_bin, "buildx", "create", "--name", BUILDER, "--config", str(_BUILDKITD_CONFIG)]
    if image is not None:
        cmd += ["--driver-opt", f"image={image}"]
    # buildx create prints the builder name: keep stdout for the caller
    subprocess.run(cmd, stdout=sys.stderr, check=True)
    return BUILDER


if __name__ == "__main__":
    sys.stdout.write(f"{ensure_mirror_builder()}\n")

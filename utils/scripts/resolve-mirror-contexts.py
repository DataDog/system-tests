"""Print the named build contexts pinning a Dockerfile's mirrored FROM images to their locked digest.

    python utils/scripts/resolve-mirror-contexts.py utils/build/docker/<library>/<weblog>.Dockerfile

One `<FROM image>=docker-image://<mirror repository>@sha256:...` line per mirrored image, for
`docker buildx build --build-context`, so BuildKit doesn't resolve the mutable mirror tags. Prints
nothing unless USE_IMAGE_MIRROR is enabled. See utils/_context/_image_mirror.py.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from utils._context._image_mirror import mirror_build_contexts
from utils.base_images.base_image import dockerfile_image_list


def main(dockerfile: Path) -> None:
    for image, context in mirror_build_contexts(dockerfile_image_list(dockerfile)).items():
        # docker buildx parses this command's stdout as machine-readable context metadata
        sys.stdout.write(f"{image}={context}\n")


if __name__ == "__main__":
    if len(sys.argv) != 2:  # noqa: PLR2004
        sys.exit(f"usage: {sys.argv[0]} DOCKERFILE")
    main(Path(sys.argv[1]))

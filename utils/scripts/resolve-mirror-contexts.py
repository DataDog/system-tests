"""Print the named build contexts pinning a Dockerfile's mirrored FROM images to their locked digest.

    python utils/scripts/resolve-mirror-contexts.py utils/build/docker/<library>/<weblog>.Dockerfile

One `<FROM image>=docker-image://<mirror repository>@sha256:...` line per mirrored image, for
`docker buildx build --build-context`, so BuildKit doesn't resolve the mutable mirror tags. Prints
nothing unless USE_IMAGE_MIRROR is enabled. Warns, on stderr, about the FROM images it can't pin.
See utils/_context/_image_mirror.py.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from utils._context._image_mirror import mirror_build_contexts, unpinned_image_warning, unpinned_images
from utils.base_images.base_image import dockerfile_image_list


def main(dockerfile: Path) -> None:
    images = dockerfile_image_list(dockerfile)
    for image in unpinned_images(images):
        # stderr: stdout is parsed by build.sh
        print(unpinned_image_warning(image, str(dockerfile)), file=sys.stderr)
    for image, context in mirror_build_contexts(images).items():
        # docker buildx parses this command's stdout as machine-readable context metadata
        sys.stdout.write(f"{image}={context}\n")


if __name__ == "__main__":
    if len(sys.argv) != 2:  # noqa: PLR2004
        sys.exit(f"usage: {sys.argv[0]} DOCKERFILE")
    main(Path(sys.argv[1]))
